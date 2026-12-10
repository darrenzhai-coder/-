#!/usr/bin/env python
"""把外部数据集 / 自有语料统一成 **统一 JSONL**（clause_id / text / risk_type / level …）。

对应《docs/数据集使用方案.md》§5。核心纪律：

- **不猜字段名**：`text` 必须由 `--field-map` 显式声明，或由结构探测**明确命中**
  （仅 CUAD/SQuAD 风格与 .txt/.csv/.parquet 这几条已实现路径）；探测不到就报错退出，
  并把实际可用键名打印出来供人写映射表。
- **不猜标签**：外部风险标签只经 `--risk-map` / `--level-map` 映射到本项目闭集
  （12 类风险 / 高·中·低）；映射不上的如实写 `null` 并计入 `label_mapping.unmapped`，
  原始标签保留在 `meta.raw_risk_type` / `meta.raw_level`。绝不"挑一个最接近的"。
- **许可闸门**：许可未声明 / 禁商用 / gated 的来源，在 `--license-gate strict` 下
  **整批丢弃**并记账；默认 `warn` 只标注不丢弃。台账来自 `registry.py`，不在这里另写一份。
- **按文档划分**：同一 `doc_id` 的条款必进同一 split，防止同合同泄漏导致指标虚高。

用法（在仓库根目录运行）：

    # 自有样例 → 统一 JSONL（切条款）
    python dataprep/unify.py --input data/samples --dataset own-samples --adapter clauses

    # CUAD（SQuAD 风格 JSON）
    python dataprep/unify.py --input CUAD_v1.json --dataset cuad-zenodo --adapter cuad_squad

    # 任意 JSONL（字段名用映射表声明）
    python dataprep/unify.py --input lexeval_ner.jsonl --dataset lexeval \\
        --field-map dataprep/field_maps/lexeval.example.json

    # 法条库（给 RAG 用）
    python dataprep/unify.py --input laws.jsonl --dataset chinese-laws-folk --adapter laws \\
        --license-gate strict

退出码：0 正常 / 2 用法或数据错误 / 3 未产出任何记录。
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

DATAPREP_DIR = Path(__file__).resolve().parent
if str(DATAPREP_DIR) not in sys.path:
    sys.path.insert(0, str(DATAPREP_DIR))

import common as C  # noqa: E402  (需先补 sys.path)
import registry as R  # noqa: E402

DEFAULT_OUT = DATAPREP_DIR / "out" / "unified.jsonl"
SUPPORTED_TEXT_SUFFIXES = (".txt", ".md")
_RECORD_SUFFIXES = (".jsonl", ".json")
_MAX_WARNINGS = 50


# =============================================================================
# 数据源读取（每个适配器返回"原始记录"迭代器）
# =============================================================================
def looks_like_squad(obj: Any) -> bool:
    """结构探测：SQuAD 风格（`data[].paragraphs[].qas[]`）。

    只做结构判定，**不假定任何具体字段名以外的内容**（question/answers 缺失时该条会被跳过并计数）。
    """
    if not isinstance(obj, dict):
        return False
    data = obj.get("data")
    if not isinstance(data, list) or not data:
        return False
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("paragraphs"), list):
            return True
    return False


def _iter_squad(path: Path) -> Iterator[Dict[str, Any]]:
    """CUAD / SQuAD 风格：一条 answer 一个条款片段。"""
    payload = C.read_json(path)
    if not looks_like_squad(payload):
        raise C.DataprepError(
            f"{path} 不是 SQuAD 风格结构（期望 data[].paragraphs[].qas[]）。"
            "若这是别种格式，请用 --adapter records 并写 --field-map 声明字段名。"
        )
    for doc in payload["data"]:
        title = doc.get("title") or path.stem
        for para in doc.get("paragraphs") or []:
            context = para.get("context") or ""
            for qa in para.get("qas") or []:
                answers = qa.get("answers") or []
                if qa.get("is_impossible") or not answers:
                    continue
                first = answers[0] if isinstance(answers[0], dict) else {}
                answer_text = first.get("text")
                if not isinstance(answer_text, str) or not answer_text.strip():
                    continue
                yield {
                    "clause_id": f"{title}#{qa.get('id') or len(context)}",
                    "doc_id": str(title),
                    "text": answer_text,
                    "raw_category": qa.get("question"),
                    "answer_start": first.get("answer_start"),
                    "context_chars": len(context),
                }


def _iter_records(path: Path) -> Iterator[Dict[str, Any]]:
    """JSONL 或 JSON 数组 / 单对象。"""
    if path.suffix.lower() == ".jsonl":
        yield from C.iter_jsonl(path)
        return
    payload = C.read_json(path)
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                yield item
            else:
                raise C.DataprepError(f"{path} 数组元素必须是 JSON 对象，收到 {type(item).__name__}")
        return
    if isinstance(payload, dict):
        if looks_like_squad(payload):
            raise C.DataprepError(
                f"{path} 是 SQuAD 风格，请改用 --adapter cuad_squad（或 auto）"
            )
        # 常见包装：{"data": [...]} / {"samples": [...]}
        for key in ("data", "samples", "records"):
            value = payload.get(key)
            if isinstance(value, list) and value and isinstance(value[0], dict):
                yield from (item for item in value if isinstance(item, dict))
                return
        yield payload
        return
    raise C.DataprepError(f"{path} 不是 JSONL / JSON 数组 / JSON 对象")


def _iter_csv(path: Path) -> Iterator[Dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise C.DataprepError(f"{path} 没有表头，无法作为 CSV 读取")
        for row in reader:
            yield dict(row)


def _iter_parquet(path: Path) -> Iterator[Dict[str, Any]]:
    """Parquet：优先 pandas，其次 pyarrow；都没有则给出安装提示（不静默失败）。"""
    try:
        import pandas as pd  # type: ignore
    except ImportError:
        pd = None  # type: ignore
    if pd is not None:
        frame = pd.read_parquet(path)
        for row in frame.to_dict(orient="records"):
            yield row
        return
    try:
        import pyarrow.parquet as pq  # type: ignore
    except ImportError as exc:
        raise C.AdapterUnavailable(
            f"{path} 需要 parquet 读取器：请执行 `pip install pyarrow`（或 `pip install pandas`）"
        ) from exc
    table = pq.read_table(str(path))
    for row in table.to_pylist():
        yield row


def _iter_clauses(path: Path) -> Iterator[Dict[str, Any]]:
    """整篇文本 → 按条款切分（clause_id 由 common.split_clauses 生成）。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    clauses, warnings = C.split_clauses(text, path.stem)
    for warning in warnings:
        yield {"_warning": warning}
    for item in clauses:
        yield {
            "clause_id": item["clause_id"],
            "doc_id": path.stem,
            "text": item["text"],
        }


def _iter_laws(path: Path) -> Iterator[Dict[str, Any]]:
    """法条语料：JSONL/JSON，字段名用 --field-map 声明（title/text）。"""
    yield from _iter_records(path)


def _project_loader():
    """取本仓库的文档加载器（.docx 用标准库 zipfile+XML；.pdf 需 pypdf/pdfplumber）。

    依赖方向是"dataprep 可选调用业务包"，不是反过来 —— 业务包缺失时给出可执行提示。
    """
    root = str(C.REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from contract_review.loaders import load_document  # type: ignore
    except ImportError as exc:
        raise C.AdapterUnavailable(
            "documents 适配器需要本仓库的 contract_review.loaders（用于 .docx/.pdf/图片）。"
            "若只处理纯文本，请改用 `--adapter clauses`（仅接受 .txt/.md）。"
        ) from exc
    return load_document


def _iter_documents(path: Path) -> Iterator[Dict[str, Any]]:
    """`.docx/.pdf/图片/.txt/.md` → 统一加载后切条款。

    - `.docx` 走标准库解析，无需第三方依赖；
    - `.pdf` 需要 pypdf 或 pdfplumber，缺失时 loader 会把安装提示写进 `errors`；
    - 图片需要 PIL + pytesseract + tesseract 引擎；缺失时 `needs_ocr=True` 且文本为空，
      这里**跳过并告警**，绝不把二进制字节当成合同文本切条款。
    """
    load_document = _project_loader()
    result = load_document(path)
    for error in result.errors:
        yield {"_warning": f"{path.name}: {error}"}
    if not result.text.strip():
        yield {
            "_warning": (
                f"{path.name}: 无可用文本，已跳过"
                f"（needs_ocr={result.needs_ocr}，ocr_used={result.ocr_used}）"
            )
        }
        return
    for warning in result.warnings:
        yield {"_warning": f"{path.name}: {warning}"}
    clauses, warnings = C.split_clauses(result.text, path.stem)
    for warning in warnings:
        yield {"_warning": warning}
    for item in clauses:
        yield {"clause_id": item["clause_id"], "doc_id": path.stem, "text": item["text"]}


ADAPTERS = {
    "cuad_squad": _iter_squad,
    "records": _iter_records,
    "csv": _iter_csv,
    "parquet": _iter_parquet,
    "clauses": _iter_clauses,
    "laws": _iter_laws,
    "documents": _iter_documents,
}

# 每个适配器接受的后缀。**必须显式列出**：否则 `--input data/samples` 会把 .docx/.png
# 当纯文本读，产出乱码条款（这是必须避免的静默数据损坏）。
SUFFIXES_BY_ADAPTER: Dict[str, Tuple[str, ...]] = {
    "cuad_squad": (".json",),
    "records": (".jsonl", ".json"),
    "csv": (".csv",),
    "parquet": (".parquet",),
    "clauses": (".txt", ".md"),
    "laws": (".jsonl", ".json"),
    "documents": (".docx", ".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".txt", ".md"),
}

_ADAPTER_BY_SUFFIX = {
    ".jsonl": "records",
    ".json": "records",
    ".csv": "csv",
    ".parquet": "parquet",
    ".txt": "clauses",
    ".md": "clauses",
    ".docx": "documents",
    ".pdf": "documents",
    ".png": "documents",
    ".jpg": "documents",
    ".jpeg": "documents",
    ".bmp": "documents",
    ".tif": "documents",
    ".tiff": "documents",
}


def detect_adapter(path: Path) -> str:
    """按后缀 + 结构探测选适配器；探测不出就报错（不猜）。"""
    suffix = path.suffix.lower()
    if suffix == ".json":
        payload = C.read_json(path)
        if looks_like_squad(payload):
            return "cuad_squad"
        return "records"
    adapter = _ADAPTER_BY_SUFFIX.get(suffix)
    if adapter is None:
        raise C.DataprepError(
            f"无法自动判定 {path.name} 的适配器（后缀 {suffix or '(无)'}）。"
            "请显式指定 --adapter records|clauses|documents|csv|parquet|cuad_squad|laws。"
        )
    return adapter


def collect_inputs(inputs: Sequence[Path]) -> List[Path]:
    """展开目录为文件列表（排序稳定，保证可复现）；跳过隐藏文件。"""
    files: List[Path] = []
    for item in inputs:
        if item.is_dir():
            for child in sorted(item.rglob("*")):
                if child.is_file() and not child.name.startswith("."):
                    files.append(child)
        elif item.is_file():
            files.append(item)
        else:
            raise C.DataprepError(f"输入不存在：{item}")
    return files


# =============================================================================
# 字段映射与记录构造
# =============================================================================
def _strip_comment_keys(payload: Dict[str, Any]) -> Dict[str, Any]:
    """去掉以 `_` 开头的键：JSON 没有注释语法，约定用 `_note`/`_synthetic` 写说明。"""
    return {key: value for key, value in payload.items() if not str(key).startswith("_")}


class FieldMap:
    """字段映射表。声明式，缺项就报错（`text` 例外：允许由适配器直接产出）。"""

    def __init__(self, raw: Optional[Dict[str, Any]], path: Optional[Path] = None) -> None:
        self.raw: Dict[str, Any] = raw or {}
        self.path = path

    @property
    def text(self) -> Optional[str]:
        return self.raw.get("text")

    @property
    def clause_id(self) -> Optional[str]:
        return self.raw.get("clause_id")

    @property
    def doc_id(self) -> Optional[str]:
        return self.raw.get("doc_id")

    @property
    def risk_type(self) -> Optional[str]:
        return self.raw.get("risk_type")

    @property
    def level(self) -> Optional[str]:
        return self.raw.get("level")

    @property
    def contract_type(self) -> Optional[str]:
        return self.raw.get("contract_type")

    @property
    def elements(self) -> Dict[str, str]:
        value = self.raw.get("elements")
        return value if isinstance(value, dict) else {}

    @classmethod
    def load(cls, path: Optional[Path]) -> "FieldMap":
        if path is None:
            return cls({})
        payload = C.read_json(path)
        if not isinstance(payload, dict):
            raise C.DataprepError(f"字段映射表必须是 JSON 对象：{path}")
        payload = _strip_comment_keys(payload)
        allowed = {"text", "clause_id", "doc_id", "risk_type", "level", "contract_type", "elements"}
        unknown = set(payload) - allowed
        if unknown:
            raise C.DataprepError(f"字段映射表含未知键 {sorted(unknown)}；允许：{sorted(allowed)}")
        return cls(payload, path)


def _load_label_map(path: Optional[Path], kind: str) -> Dict[str, Any]:
    if path is None:
        return {}
    payload = C.read_json(path)
    if not isinstance(payload, dict):
        raise C.DataprepError(f"{kind} 映射表必须是 JSON 对象（外部标签 → 本项目标签/null）：{path}")
    return _strip_comment_keys(payload)


def _extract_elements(raw: Dict[str, Any], field_map: FieldMap) -> Dict[str, Any]:
    """抽取要素：优先用映射表声明；否则从记录里的 elements/fields 子对象**按已知键名**取值。

    注意：这里只按 `ELEMENT_FIELDS` 已知键名取值，不做同义猜测。
    """
    result: Dict[str, Any] = {}
    declared = field_map.elements
    if declared:
        for key, dotted in declared.items():
            if key not in C.ELEMENT_FIELDS:
                raise C.DataprepError(f"elements 映射含未知字段 {key!r}；允许 {list(C.ELEMENT_FIELDS)}")
            value = C.get_path(raw, dotted)
            if value is not None and str(value).strip():
                result[key] = C.normalize_text(value)
        return result
    for container in ("elements", "fields"):
        nested = raw.get(container)
        if isinstance(nested, dict):
            for key in C.ELEMENT_FIELDS:
                value = nested.get(key)
                if value is None:
                    continue
                if isinstance(value, dict):  # {"value": "..."} 包装
                    value = value.get("value")
                if value is not None and str(value).strip():
                    result[key] = C.normalize_text(value)
            if result:
                return result
    return result


def _default_task(adapter: str, field_map: FieldMap) -> str:
    """未显式给 --task 时的推导（规则写死、可预期，不做语义猜测）。"""
    if adapter == "laws":
        return C.TASK_LAW_CORPUS
    if adapter == "cuad_squad":
        return C.TASK_CLAUSE_EXTRACTION
    if adapter == "clauses":
        return C.TASK_CLAUSE_EXTRACTION
    if field_map.risk_type:
        return C.TASK_RISK_CLASSIFICATION
    if field_map.elements:
        return C.TASK_ELEMENT_EXTRACTION
    return C.TASK_SFT


def build_record(
    raw: Dict[str, Any],
    *,
    dataset_id: str,
    adapter: str,
    field_map: FieldMap,
    risk_map: Dict[str, Any],
    level_map: Dict[str, Any],
    task: str,
    module: str,
    facts: Dict[str, Any],
    fallback_doc_id: str,
    contract_type_override: Optional[str],
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """原始记录 → 统一记录。返回 `(record_or_None, stats)`。"""
    stats: Dict[str, Any] = {"unmapped": {}, "skipped": None}

    # --- text ---
    if "text" in raw and isinstance(raw.get("text"), str):
        text_value = raw.get("text")
    elif field_map.text:
        text_value = C.get_path(raw, field_map.text)
    else:
        available = ", ".join(sorted(raw)) or "(空记录)"
        raise C.DataprepError(
            "记录里没有 text 字段，且 --field-map 未声明 text。"
            f"该记录可用键名：{available}。请写映射表，例如 "
            '{"text": "<上面的某个键>"}。'
        )
    text = C.normalize_text(text_value)
    if not text:
        stats["skipped"] = "text 为空"
        return None, stats

    # --- doc_id / clause_id ---
    doc_id = C.normalize_text(C.get_path(raw, field_map.doc_id)) if field_map.doc_id else ""
    if not doc_id:
        doc_id = C.normalize_text(raw.get("doc_id")) or fallback_doc_id
    clause_id = C.normalize_text(C.get_path(raw, field_map.clause_id)) if field_map.clause_id else ""
    if not clause_id:
        clause_id = C.normalize_text(raw.get("clause_id")) or f"{doc_id}#{C.sha256_text(text)[:12]}"

    # --- 标签映射 ---
    # 注意：**只有** field_map 显式声明的字段才会被当成风险标签。CUAD 的 question 是
    # "条款类别"而不是本项目 12 类风险，因此它只进 meta.raw_category，绝不冒充 risk_type
    # （否则"未映射标签"统计会被条款类别淹没，看不出真正的映射缺口）。
    raw_risk = C.get_path(raw, field_map.risk_type) if field_map.risk_type else None
    risk_type, risk_status = C.map_risk_type(raw_risk, risk_map)
    raw_level = C.get_path(raw, field_map.level) if field_map.level else None
    level, level_status = C.map_level(raw_level, level_map)

    # --- 合同类型 ---
    contract_type = contract_type_override
    if contract_type is None and field_map.contract_type:
        candidate = C.normalize_text(C.get_path(raw, field_map.contract_type))
        if candidate in C.CONTRACT_TYPES:
            contract_type = candidate
    if contract_type is not None and contract_type not in C.CONTRACT_TYPES:
        contract_type = C.CONTRACT_TYPE_UNKNOWN

    meta: Dict[str, Any] = {
        "adapter": adapter,
        "risk_label_status": risk_status,
        "level_label_status": level_status,
    }
    if raw_risk is not None and str(raw_risk).strip():
        meta["raw_risk_type"] = C.normalize_text(raw_risk)
    if raw_level is not None and str(raw_level).strip():
        meta["raw_level"] = C.normalize_text(raw_level)
    for key in ("answer_start", "context_chars", "_warning"):
        if key in raw:
            meta[key.lstrip("_")] = raw[key]
    if raw.get("raw_category") is not None:
        meta["raw_category"] = C.normalize_text(raw["raw_category"])

    record = C.make_record(
        clause_id=clause_id,
        doc_id=doc_id,
        text=text,
        dataset_id=dataset_id,
        task=task,
        module=module,
        risk_type=risk_type,
        level=level,
        contract_type=contract_type,
        elements=_extract_elements(raw, field_map),
        meta=meta,
    )
    record["source_url"] = facts.get("url")
    record["license"] = facts.get("license")
    record["license_status"] = facts.get("license_status")
    record["commercial_ok"] = facts.get("commercial_ok")
    record["meta"]["dataset_status"] = facts.get("status")

    if risk_status == "unmapped":
        stats["unmapped"]["risk_type"] = meta.get("raw_risk_type")
    if level_status == "unmapped":
        stats["unmapped"]["level"] = meta.get("raw_level")
    return record, stats


# =============================================================================
# 主流程
# =============================================================================
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unify",
        description="外部数据集/自有语料 → 统一 JSONL（clause_id/text/risk_type/level）",
    )
    parser.add_argument("--input", action="append", required=True, help="输入文件或目录（可重复）")
    parser.add_argument("--dataset", required=True, help="台账 id（见 dataprep/registry.py）")
    parser.add_argument(
        "--adapter",
        default="auto",
        choices=["auto", "records", "clauses", "documents", "csv", "parquet", "cuad_squad", "laws"],
    )
    parser.add_argument("--field-map", default=None, help="字段映射表 JSON")
    parser.add_argument("--risk-map", default=None, help="外部风险标签 → 本项目 12 类（或 null）")
    parser.add_argument("--level-map", default=None, help="外部等级 → 高/中/低（或 null）")
    parser.add_argument("--task", default=None, choices=list(C.TASKS))
    parser.add_argument("--module", default=None, help="模块名（默认取台账 modules[0]）")
    parser.add_argument("--contract-type", default=None, help="给整批记录打合同类型（须在 5 类枚举内）")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help=f"输出 JSONL（默认 {DEFAULT_OUT}）")
    parser.add_argument("--manifest", default=None, help="清单 JSON（默认 <out>.manifest.json）")
    parser.add_argument("--splits", default="0.8,0.1,0.1", help="train,val,test 比例")
    parser.add_argument("--seed", default="a24-dataprep", help="划分随机种子（字符串，决定哈希）")
    parser.add_argument(
        "--license-gate",
        default="warn",
        choices=["off", "warn", "strict"],
        help="off=不管 / warn=标注 / strict=丢弃不放行来源",
    )
    parser.add_argument("--max-records", type=int, default=None, help="最多输出多少条（冒烟用）")
    parser.add_argument("--print-sample", type=int, default=0, help="在 stdout 打印前 N 条记录")
    return parser


def run(args: argparse.Namespace) -> int:
    facts = R.get(args.dataset)
    gate = R.license_gate(args.dataset)
    field_map = FieldMap.load(Path(args.field_map) if args.field_map else None)
    risk_map = _load_label_map(Path(args.risk_map) if args.risk_map else None, "risk-map")
    level_map = _load_label_map(Path(args.level_map) if args.level_map else None, "level-map")
    ratios = C.parse_ratios(args.splits)

    module = args.module or (facts["modules"][0] if facts["modules"] else "抽取")
    if module not in (R.M_CLS, R.M_EXT, R.M_RISK, R.M_CMP, R.M_REP, R.M_RAG):
        raise C.DataprepError(f"未知模块 {module!r}；允许：分类/抽取/风险/比对/报告/RAG")

    inputs = collect_inputs([Path(item) for item in args.input])
    if not inputs:
        raise C.DataprepError(f"--input 未匹配到任何文件：{args.input}")

    warnings: List[str] = []
    input_stats: List[Dict[str, Any]] = []
    skipped_files: List[str] = []
    records: List[Dict[str, Any]] = []
    label_stats = {"risk_type": {"mapped": 0, "unmapped": 0, "empty": 0},
                   "level": {"mapped": 0, "unmapped": 0, "empty": 0}}
    unmapped_seen: Dict[str, Dict[str, int]] = {"risk_type": {}, "level": {}}
    skipped = {"text 为空": 0, "无效记录": 0}
    gate_dropped = 0
    raw_count = 0
    invalid: List[str] = []

    for path in inputs:
        adapter = args.adapter if args.adapter != "auto" else detect_adapter(path)
        if adapter not in ADAPTERS:
            raise C.DataprepError(f"未知适配器 {adapter!r}")
        allowed = SUFFIXES_BY_ADAPTER.get(adapter, ())
        if path.suffix.lower() not in allowed:
            message = (
                f"跳过 {path.name}：adapter={adapter} 只接受 {'/'.join(allowed)}，"
                f"收到 {path.suffix.lower() or '(无后缀)'}"
                "（不把二进制/异种文件当文本读，避免产出乱码条款）"
            )
            skipped_files.append(message)
            if len(warnings) < _MAX_WARNINGS:
                warnings.append(message)
            continue
        count = 0
        for raw in ADAPTERS[adapter](path):
            if "_warning" in raw:
                if len(warnings) < _MAX_WARNINGS:
                    warnings.append(str(raw["_warning"]))
                continue
            raw_count += 1
            count += 1
            task = args.task or _default_task(adapter, field_map)
            record, stats = build_record(
                raw,
                dataset_id=args.dataset,
                adapter=adapter,
                field_map=field_map,
                risk_map=risk_map,
                level_map=level_map,
                task=task,
                module=module,
                facts=facts,
                fallback_doc_id=path.stem,
                contract_type_override=args.contract_type,
            )
            if stats["skipped"]:
                skipped[stats["skipped"]] = skipped.get(stats["skipped"], 0) + 1
                continue
            if record is None:
                skipped["无效记录"] += 1
                continue

            for kind, status in (("risk_type", record["meta"]["risk_label_status"]),
                                 ("level", record["meta"]["level_label_status"])):
                label_stats[kind][status] = label_stats[kind].get(status, 0) + 1

            for kind, raw_label in stats["unmapped"].items():
                if raw_label is None:
                    continue
                bucket = unmapped_seen[kind]
                bucket[raw_label] = bucket.get(raw_label, 0) + 1

            if args.license_gate == "strict" and not gate["allow"]:
                gate_dropped += 1
                continue
            if args.license_gate == "warn" and not gate["allow"]:
                record["meta"]["license_gate_warning"] = gate["reason"]

            problems = C.validate_record(record)
            if problems:
                if len(invalid) < _MAX_WARNINGS:
                    invalid.append(f"{path.name} / {record.get('clause_id')}: {'; '.join(problems)}")
                skipped["无效记录"] += 1
                continue

            record["split"] = C.assign_split(record["doc_id"], args.seed, ratios)
            records.append(record)

        input_stats.append(
            {
                "path": str(path),
                "adapter": adapter,
                "sha256": C.sha256_file(path),
                "bytes": path.stat().st_size,
                "raw_records": count,
            }
        )
        if args.max_records is not None and len(records) >= args.max_records:
            break

    if args.max_records is not None:
        records = records[: args.max_records]

    out_path = Path(args.out)
    manifest_path = Path(args.manifest) if args.manifest else out_path.with_suffix(".manifest.json")
    if records:
        C.write_jsonl(out_path, records)

    by_split = {key: 0 for key in ("train", "val", "test")}
    by_risk: Dict[str, int] = {}
    by_level: Dict[str, int] = {}
    by_module: Dict[str, int] = {}
    by_task: Dict[str, int] = {}
    by_doc: Dict[str, int] = {}
    for record in records:
        by_split[record["split"]] = by_split.get(record["split"], 0) + 1
        key = record["risk_type"] or "(未标注)"
        by_risk[key] = by_risk.get(key, 0) + 1
        key = record["level"] or "(未标注)"
        by_level[key] = by_level.get(key, 0) + 1
        by_module[record["module"]] = by_module.get(record["module"], 0) + 1
        by_task[record["task"]] = by_task.get(record["task"], 0) + 1
        by_doc[record["doc_id"]] = by_doc.get(record["doc_id"], 0) + 1

    manifest = {
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "script": "dataprep/unify.py",
        "dataset": args.dataset,
        "dataset_facts": {
            "name": facts["name"],
            "url": facts["url"],
            "license": facts["license"],
            "license_status": facts["license_status"],
            "commercial_ok": facts["commercial_ok"],
            "status": facts["status"],
            "access": facts["access"],
        },
        "license_gate": {"mode": args.license_gate, "allow": gate["allow"], "reason": gate["reason"],
                         "dropped_records": gate_dropped},
        "adapter": args.adapter,
        "module": module,
        "task": args.task or "(按适配器/映射推导)",
        "seed": args.seed,
        "ratios": list(ratios),
        "inputs": input_stats,
        "totals": {
            "raw_records": raw_count,
            "written": len(records),
            "skipped": skipped,
            "dropped_by_license_gate": gate_dropped,
            "invalid": len(invalid),
        },
        "files_skipped_by_suffix": skipped_files,
        "by_split": by_split,
        "by_risk_type": by_risk,
        "by_level": by_level,
        "by_module": by_module,
        "by_task": by_task,
        "documents": len(by_doc),
        "label_mapping": {
            "stats": label_stats,
            "unmapped_labels": {kind: dict(sorted(bucket.items())) for kind, bucket in unmapped_seen.items()},
        },
        "warnings": warnings,
        "invalid_records": invalid,
        "output": str(out_path),
    }
    C.write_json(manifest_path, manifest)

    print(
        f"[unify] dataset={args.dataset} adapter={args.adapter} 原始={raw_count} "
        f"写出={len(records)} 跳过={sum(skipped.values())} 许可闸门丢弃={gate_dropped}"
        + (f" 后缀不符跳过文件={len(skipped_files)}" if skipped_files else "")
    )
    print(
        f"[unify] split: train={by_split.get('train', 0)} val={by_split.get('val', 0)} "
        f"test={by_split.get('test', 0)}；文档数={len(by_doc)}"
    )
    print(
        f"[unify] 标签映射 risk_type: mapped={label_stats['risk_type']['mapped']} "
        f"unmapped={label_stats['risk_type']['unmapped']} empty={label_stats['risk_type']['empty']}；"
        f"level: mapped={label_stats['level']['mapped']} unmapped={label_stats['level']['unmapped']} "
        f"empty={label_stats['level']['empty']}"
    )
    if unmapped_seen["risk_type"] or unmapped_seen["level"]:
        print(f"[unify] 未映射的外部标签（如实记 null）：{json.dumps(manifest['label_mapping']['unmapped_labels'], ensure_ascii=False)}")
    if args.license_gate != "off" and not gate["allow"]:
        print(f"[unify][许可] dataset={args.dataset} 不放行：{gate['reason']}（mode={args.license_gate}）")
    for warning in warnings[:10]:
        print(f"[unify][warn] {warning}")
    print(f"[unify] 已写入 {out_path} 与 {manifest_path}")

    if args.print_sample:
        for record in records[: args.print_sample]:
            print(json.dumps(record, ensure_ascii=False))

    if not records:
        print("[unify] 错误：未产出任何记录（检查输入内容、字段映射与许可闸门）", file=sys.stderr)
        return 3
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    C.ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return run(args)
    except C.DataprepError as exc:
        print(f"[unify][错误] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
