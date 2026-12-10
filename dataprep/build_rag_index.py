#!/usr/bin/env python
"""RAG 知识库构建（法条库 + 标准条款库 + 模板库 + 可选外部语料）。

对应《docs/数据集使用方案.md》§6。产出：

    <out>/corpus.jsonl    检索语料（chunk_id / source / type / title / text / metadata）
    <out>/vectors.jsonl   向量（chunk_id / dim / backend / vector）
    <out>/manifest.json   清单：来源、许可、后端、维度、降级原因、检索自测结果

诚实性约束（本任务硬性要求）：
- **默认后端 `hash` 不是语义向量**，只用于离线冒烟/自测。要拿检索质量结论必须
  `--backend sentence-transformers`（BGE / M3E 等），本脚本不代替模型评测。
- `--backend auto` 会在 `sentence-transformers` 不可用时**降级**到 hash，并在 manifest 写
  `degraded=true` + 原因，stdout 打 `[WARN]`，绝不假装用的是句向量。
- `--vector-store chroma|milvus` 需要对应 SDK 与服务；缺失/连不上时降级为 `none` 并记账。
- 外部语料必须显式给出 `--extra-source` 与 `--extra-license`，否则拒绝入库
  （避免出现"来源不明/许可不明"的知识库条目）。

用法（在仓库根目录运行）：

    # 用仓库自有法条 + 标准条款 + 3 份企业模板建库（离线 hash 后端，可自测）
    python dataprep/build_rag_index.py --templates data/templates \\
        --query "不可抗力" --query "赔偿上限" --top-k 3

    # 生产：句向量后端（需 pip install sentence-transformers）
    python dataprep/build_rag_index.py --templates data/templates \\
        --backend sentence-transformers --model BAAI/bge-large-zh-v1.5 \\
        --vector-store chroma

    # 只查已有索引（不重建）
    python dataprep/build_rag_index.py --query-only --query "保密期限"

退出码：0 正常 / 2 用法或数据错误。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DATAPREP_DIR = Path(__file__).resolve().parent
if str(DATAPREP_DIR) not in sys.path:
    sys.path.insert(0, str(DATAPREP_DIR))

import common as C  # noqa: E402

DEFAULT_OUT = DATAPREP_DIR / "out" / "rag"
DEFAULT_LAWS = C.REPO_ROOT / "data" / "legal_basis.json"
DEFAULT_STD = C.REPO_ROOT / "data" / "standard_clauses.json"
DEFAULT_TEMPLATES = C.REPO_ROOT / "data" / "templates"

DEFAULT_MODEL = "BAAI/bge-large-zh-v1.5"
ALT_MODEL = "moka-ai/m3e-base"

# 向量库默认连接串（仅作默认值，不作为"已核实可用"的声明）
MILVUS_URI_DEFAULT = "http://localhost:19530"

ST_BACKEND = "sentence-transformers"
HASH_BACKEND = "hash"

SOURCE_OWN = "项目自有"


# =============================================================================
# 语料构建
# =============================================================================
def chunks_from_articles(path: Path) -> List[Dict[str, Any]]:
    """法条库：`data/legal_basis.json`（_meta + articles{引用: {summary, keywords}}）。

    一条法条 = 一个 chunk（法条本身就是检索单元，硬切会切碎构成要件）。
    """
    payload = C.read_json(path)
    if not isinstance(payload, dict) or not isinstance(payload.get("articles"), dict):
        raise C.DataprepError(f"{path} 结构不符：期望 {{_meta, articles{{引用: {{summary, keywords}}}}}}")
    chunks: List[Dict[str, Any]] = []
    for citation, item in payload["articles"].items():
        if not isinstance(item, dict):
            raise C.DataprepError(f"{path} 的 articles[{citation!r}] 不是对象")
        text = C.normalize_text(item.get("summary"))
        if not text:
            continue
        chunks.append(
            {
                "chunk_id": f"law::{citation}",
                "source": str(path.relative_to(C.REPO_ROOT)) if path.is_relative_to(C.REPO_ROOT) else str(path),
                "type": "law_article",
                "title": citation,
                "text": text,
                "metadata": {
                    "citation": citation,
                    "keywords": list(item.get("keywords") or []),
                    "license": SOURCE_OWN,
                    "usage": "内部使用（防幻觉白名单同一份数据）",
                },
            }
        )
    return chunks


def chunks_from_clause_file(path: Path, chunk_type: str, id_prefix: str) -> List[Dict[str, Any]]:
    """标准条款 / 企业模板：数组，元素 = standard_clause_id/name/required/standard_text/…"""
    payload = C.read_json(path)
    if not isinstance(payload, list) or not payload:
        raise C.DataprepError(f"{path} 结构不符：期望非空数组（标准条款格式）")
    chunks: List[Dict[str, Any]] = []
    for index, item in enumerate(payload, 1):
        if not isinstance(item, dict):
            raise C.DataprepError(f"{path} 第 {index} 个元素不是对象")
        text = C.normalize_text(item.get("standard_text"))
        clause_id = item.get("standard_clause_id") or f"{id_prefix}-{index:02d}"
        if not text:
            continue
        chunks.append(
            {
                "chunk_id": f"{chunk_type}::{clause_id}",
                "source": str(path.relative_to(C.REPO_ROOT)) if path.is_relative_to(C.REPO_ROOT) else str(path),
                "type": chunk_type,
                "title": item.get("name") or clause_id,
                "text": text,
                "metadata": {
                    "standard_clause_id": clause_id,
                    "required": bool(item.get("required", False)),
                    "keywords": list(item.get("keywords") or []),
                    "key_elements": list(item.get("key_elements") or []),
                    "license": SOURCE_OWN,
                    "usage": "内部使用（标准比对基准）",
                },
            }
        )
    return chunks


def chunks_from_extra(path: Path, source: str, license_note: str, chunk_type: str,
                      max_chars: int, overlap: int) -> List[Dict[str, Any]]:
    """外部语料：JSONL，每条至少要有 `text`；`title`/`chunk_id` 可选。

    来源与许可必须由调用方显式提供（`--extra-source` / `--extra-license`）。
    """
    chunks: List[Dict[str, Any]] = []
    for index, raw in enumerate(C.iter_jsonl(path), 1):
        text = C.normalize_text(raw.get("text"))
        if not text:
            continue
        title = C.normalize_text(raw.get("title")) or f"{path.stem}-{index}"
        pieces = C.chunk_text(text, max_chars=max_chars, overlap_sentences=overlap)
        for piece_index, piece in enumerate(pieces, 1):
            suffix = "" if len(pieces) == 1 else f"#p{piece_index}"
            chunks.append(
                {
                    "chunk_id": f"{chunk_type}::{title}{suffix}",
                    "source": source,
                    "type": chunk_type,
                    "title": title,
                    "text": piece,
                    "metadata": {
                        "license": license_note,
                        "usage": "外部语料（许可由调用方声明，使用前须人工复核）",
                        "part": piece_index,
                        "parts": len(pieces),
                    },
                }
            )
    return chunks


def build_corpus(args: argparse.Namespace) -> Tuple[List[Dict[str, Any]], List[str]]:
    chunks: List[Dict[str, Any]] = []
    warnings: List[str] = []
    if args.extra and not (args.extra_source and args.extra_license):
        raise C.DataprepError(
            "--extra 必须同时给出 --extra-source 与 --extra-license："
            "知识库条目不允许来源不明或许可不明的记录"
        )
    if args.laws:
        chunks.extend(chunks_from_articles(Path(args.laws)))
    if args.std:
        chunks.extend(chunks_from_clause_file(Path(args.std), "standard_clause", "STD"))
    if args.templates:
        directory = Path(args.templates)
        if not directory.is_dir():
            raise C.DataprepError(f"--templates 不是目录：{directory}")
        for path in sorted(directory.glob("*.json")):
            chunks.extend(chunks_from_clause_file(path, "template_clause", "TPL"))
    for item in args.extra or []:
        path = Path(item)
        if not path.is_file():
            raise C.DataprepError(f"--extra 文件不存在：{path}")
        chunks.extend(
            chunks_from_extra(
                path,
                source=args.extra_source or "",
                license_note=args.extra_license or "",
                chunk_type=args.extra_type,
                max_chars=args.max_chars,
                overlap=args.overlap,
            )
        )
    if args.extra and not (args.extra_source and args.extra_license):
        raise C.DataprepError(
            "--extra 必须同时给出 --extra-source 与 --extra-license："
            "知识库条目不允许来源不明或许可不明的记录"
        )

    # chunk_id 唯一性：检索与评估都依赖它，重复必须当场报错
    seen: Dict[str, int] = {}
    for chunk in chunks:
        seen[chunk["chunk_id"]] = seen.get(chunk["chunk_id"], 0) + 1
    duplicates = sorted(key for key, count in seen.items() if count > 1)
    if duplicates:
        raise C.DataprepError(f"chunk_id 重复（前 5 个）：{duplicates[:5]}；请检查来源文件")
    if not chunks:
        warnings.append("语料为空：请检查 --laws / --std / --templates / --extra")
    return chunks, warnings


# =============================================================================
# 向量化
# =============================================================================
def embed_hash(texts: Sequence[str], dim: int) -> List[List[float]]:
    return [C.hash_embed(text, dim=dim) for text in texts]


def embed_sentence_transformers(texts: Sequence[str], model_name: str) -> Tuple[List[List[float]], int, str]:
    """返回 `(vectors, dim, model_name)`；缺依赖时抛 `AdapterUnavailable`（带安装提示）。"""
    try:
        from sentence_transformers import SentenceTransformer  # type: ignore
    except ImportError as exc:
        raise C.AdapterUnavailable(
            "缺少 sentence-transformers：请执行 `pip install sentence-transformers`"
            f"（模型 {model_name}；备选 {ALT_MODEL}）。"
            "未安装时可先用 `--backend hash` 跑通流程，但**不得**用 hash 结果做检索质量结论。"
        ) from exc
    model = SentenceTransformer(model_name)
    vectors = model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
    result = [[float(value) for value in row] for row in vectors]
    dim = len(result[0]) if result else 0
    return result, dim, model_name


def embed_all(
    texts: Sequence[str], backend: str, dim: int, model_name: str
) -> Tuple[List[List[float]], str, int, Optional[str]]:
    """返回 `(vectors, used_backend, dim, degraded_reason)`。"""
    if backend == ST_BACKEND:
        vectors, actual_dim, _ = embed_sentence_transformers(texts, model_name)
        return vectors, ST_BACKEND, actual_dim, None
    if backend == HASH_BACKEND:
        return embed_hash(texts, dim), HASH_BACKEND, dim, None
    # auto：优先真实句向量，不可用则降级（并如实记账）
    try:
        vectors, actual_dim, _ = embed_sentence_transformers(texts, model_name)
        return vectors, ST_BACKEND, actual_dim, None
    except C.AdapterUnavailable as exc:
        return embed_hash(texts, dim), HASH_BACKEND, dim, str(exc)


# =============================================================================
# 向量库（可选）
# =============================================================================
def push_vector_store(
    args: argparse.Namespace,
    chunks: Sequence[Dict[str, Any]],
    vectors: Sequence[Sequence[float]],
    dim: int,
) -> Dict[str, Any]:
    """写入 Chroma / Milvus；失败或未安装 → 降级 none 并记账（不抛异常、不假装成功）。"""
    result: Dict[str, Any] = {"requested": args.vector_store, "used": "none", "detail": None}
    if args.vector_store == "none":
        result["detail"] = "未请求向量库（默认只落盘 corpus/vectors JSONL）"
        return result

    if args.vector_store == "chroma":
        try:
            import chromadb  # type: ignore
        except ImportError:
            result["detail"] = "缺少 chromadb：pip install chromadb → 已降级为 none"
            return result
        try:
            client = chromadb.PersistentClient(path=str(Path(args.out) / "chroma"))
            collection = client.get_or_create_collection(args.collection)
            collection.add(
                ids=[chunk["chunk_id"] for chunk in chunks],
                documents=[chunk["text"] for chunk in chunks],
                embeddings=[list(vector) for vector in vectors],
                metadatas=[
                    {
                        "source": chunk["source"],
                        "type": chunk["type"],
                        "title": chunk["title"],
                        "license": str(chunk["metadata"].get("license", "")),
                    }
                    for chunk in chunks
                ],
            )
            result["used"] = "chroma"
            result["detail"] = f"collection={args.collection} path={Path(args.out) / 'chroma'}"
        except Exception as exc:  # 连接/权限/磁盘等运行期问题：降级而非崩掉整条流水线
            result["detail"] = f"chroma 写入失败（{type(exc).__name__}: {exc}）→ 已降级为 none"
        return result

    if args.vector_store == "milvus":
        try:
            from pymilvus import MilvusClient  # type: ignore
        except ImportError:
            result["detail"] = "缺少 pymilvus：pip install pymilvus → 已降级为 none"
            return result
        try:
            client = MilvusClient(uri=args.milvus_uri)
            if client.has_collection(args.collection):
                client.drop_collection(args.collection)
            client.create_collection(collection_name=args.collection, dimension=dim)
            client.insert(
                collection_name=args.collection,
                data=[
                    {
                        "id": index,
                        "vector": list(vector),
                        "chunk_id": chunk["chunk_id"],
                        "text": chunk["text"],
                        "source": chunk["source"],
                        "type": chunk["type"],
                    }
                    for index, (chunk, vector) in enumerate(zip(chunks, vectors))
                ],
            )
            result["used"] = "milvus"
            result["detail"] = f"collection={args.collection} uri={args.milvus_uri}"
        except Exception as exc:
            result["detail"] = (
                f"milvus 写入失败（{type(exc).__name__}: {exc}）→ 已降级为 none；"
                f"确认服务已启动（默认 {MILVUS_URI_DEFAULT}）"
            )
        return result

    raise C.DataprepError(f"未知 --vector-store：{args.vector_store}")


# =============================================================================
# 检索（自测与人工抽查用）
# =============================================================================
def retrieve(
    query: str,
    chunks: Sequence[Dict[str, Any]],
    vectors: Sequence[Sequence[float]],
    backend: str,
    dim: int,
    model_name: str,
    top_k: int,
) -> List[Dict[str, Any]]:
    if backend == ST_BACKEND:
        query_vectors, _, _ = embed_sentence_transformers([query], model_name)
        query_vector = query_vectors[0]
    else:
        query_vector = C.hash_embed(query, dim=dim)
    scored = [
        {"chunk_id": chunk["chunk_id"], "type": chunk["type"], "title": chunk["title"],
         "score": C.cosine(query_vector, vector), "text": chunk["text"]}
        for chunk, vector in zip(chunks, vectors)
    ]
    scored.sort(key=lambda item: (-item["score"], item["chunk_id"]))
    return scored[: max(1, top_k)]


def load_index(out_dir: Path) -> Tuple[List[Dict[str, Any]], List[List[float]], Dict[str, Any]]:
    corpus_path = out_dir / "corpus.jsonl"
    vectors_path = out_dir / "vectors.jsonl"
    manifest_path = out_dir / "manifest.json"
    for path in (corpus_path, vectors_path, manifest_path):
        if not path.is_file():
            raise C.DataprepError(f"索引不完整，缺少 {path}；先不带 --query-only 跑一次")
    chunks = list(C.iter_jsonl(corpus_path))
    vectors: List[List[float]] = []
    for item in C.iter_jsonl(vectors_path):
        vectors.append([float(value) for value in item.get("vector") or []])
    manifest = C.read_json(manifest_path)
    return chunks, vectors, manifest


# =============================================================================
# CLI
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_rag_index", description="RAG 知识库构建（法条库 + 标准条款库 + 模板库）"
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT), help=f"输出目录（默认 {DEFAULT_OUT}）")
    parser.add_argument("--laws", default=str(DEFAULT_LAWS), help="法条库 JSON（默认 data/legal_basis.json）")
    parser.add_argument("--std", default=str(DEFAULT_STD), help="标准条款 JSON（默认 data/standard_clauses.json）")
    parser.add_argument("--templates", default=None, help="企业模板目录（如 data/templates）")
    parser.add_argument("--extra", action="append", default=None, help="外部语料 JSONL（可重复）")
    parser.add_argument("--extra-type", default="external_clause", help="外部语料 chunk 类型名")
    parser.add_argument("--extra-source", default=None, help="外部语料来源（与 --extra 同用时必填）")
    parser.add_argument("--extra-license", default=None, help="外部语料许可说明（与 --extra 同用时必填）")
    parser.add_argument(
        "--backend",
        default="auto",
        choices=["auto", HASH_BACKEND, ST_BACKEND],
        help="向量后端：auto=优先句向量，不可用则降级 hash",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"句向量模型（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--dim", type=int, default=512, help="hash 后端维度（默认 512）")
    parser.add_argument(
        "--vector-store", default="none", choices=["none", "chroma", "milvus"], help="向量库落库"
    )
    parser.add_argument("--collection", default="contract_review_kb", help="向量库 collection 名")
    parser.add_argument("--milvus-uri", default=MILVUS_URI_DEFAULT, help="Milvus 连接串")
    parser.add_argument("--max-chars", type=int, default=400, help="外部语料切块上限（默认 400）")
    parser.add_argument("--overlap", type=int, default=1, help="外部语料相邻块重叠句数（默认 1）")
    parser.add_argument("--query", action="append", default=None, help="检索自测查询（可重复）")
    parser.add_argument("--top-k", type=int, default=3, help="检索返回条数（默认 3）")
    parser.add_argument("--query-only", action="store_true", help="只查已有索引，不重建")
    parser.add_argument("--json", action="store_true", help="检索结果以 JSON 打印（便于取证）")
    return parser


def run(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    warnings: List[str] = []
    model_name = args.model

    if args.query_only:
        chunks, vectors, manifest = load_index(out_dir)
        backend = manifest.get("backend", {}).get("used", HASH_BACKEND)
        dim = manifest.get("backend", {}).get("dim", args.dim)
        model_name = manifest.get("backend", {}).get("model") or args.model
        print(f"[rag] 读取已有索引：{len(chunks)} chunks，backend={backend} dim={dim}")
    else:
        chunks, build_warnings = build_corpus(args)
        warnings.extend(build_warnings)
        if not chunks:
            C.write_json(out_dir / "manifest.json", {"chunks": 0, "warnings": warnings})
            print("[rag] 错误：语料为空，未生成索引", file=sys.stderr)
            return 3
        vectors, backend, dim, degraded = embed_all(
            [chunk["text"] for chunk in chunks], args.backend, args.dim, args.model
        )
        if degraded:
            warnings.append(f"降级为 hash 后端：{degraded}")
            print(f"[rag][WARN] {C.HASH_VECTOR_WARNING}")
            print(f"[rag][WARN] 降级原因：{degraded}")

        C.write_jsonl(out_dir / "corpus.jsonl", chunks)
        C.write_jsonl(
            out_dir / "vectors.jsonl",
            [
                {"chunk_id": chunk["chunk_id"], "dim": dim, "backend": backend, "vector": vector}
                for chunk, vector in zip(chunks, vectors)
            ],
        )
        store = push_vector_store(args, chunks, vectors, dim)
        if store["requested"] != "none" and store["used"] == "none":
            warnings.append(f"向量库降级：{store['detail']}")
            print(f"[rag][WARN] 向量库降级：{store['detail']}")

        by_type: Dict[str, int] = {}
        by_license: Dict[str, int] = {}
        for chunk in chunks:
            by_type[chunk["type"]] = by_type.get(chunk["type"], 0) + 1
            key = str(chunk["metadata"].get("license", "(未声明)"))
            by_license[key] = by_license.get(key, 0) + 1

        manifest = {
            "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
            "script": "dataprep/build_rag_index.py",
            "chunks": len(chunks),
            "by_type": by_type,
            "by_license": by_license,
            "sources": sorted({chunk["source"] for chunk in chunks}),
            "backend": {
                "requested": args.backend,
                "used": backend,
                "dim": dim,
                "model": args.model if backend == ST_BACKEND else None,
                "degraded": bool(degraded),
                "degraded_reason": degraded,
                "note": C.HASH_VECTOR_WARNING if backend == HASH_BACKEND else "真实句向量",
            },
            "vector_store": store,
            "chunking": {"max_chars": args.max_chars, "overlap_sentences": args.overlap,
                         "note": "法条与标准条款按条切分（不切碎构成要件）；仅外部语料按句切块"},
            "warnings": warnings,
        }
        C.write_json(out_dir / "manifest.json", manifest)
        print(
            f"[rag] chunks={len(chunks)} types={json.dumps(by_type, ensure_ascii=False)} "
            f"backend={backend} dim={dim} store={store['used']}"
        )
        print(f"[rag] 已写入 {out_dir / 'corpus.jsonl'}、{out_dir / 'vectors.jsonl'}、{out_dir / 'manifest.json'}")

    if args.query:
        results: Dict[str, Any] = {}
        for query in args.query:
            hits = retrieve(query, chunks, vectors, backend, dim, model_name, args.top_k)
            results[query] = hits
            print(f"[rag] 查询「{query}」 top{args.top_k}：")
            for rank, hit in enumerate(hits, 1):
                preview = hit["text"][:60].replace("\n", " ")
                print(f"  {rank}. score={hit['score']:.4f} type={hit['type']} "
                      f"title={hit['title']} :: {preview}")
        if backend == HASH_BACKEND:
            print(f"[rag][WARN] {C.HASH_VECTOR_WARNING}")
        if args.json:
            print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    C.ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except C.DataprepError as exc:
        print(f"[rag][错误] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
