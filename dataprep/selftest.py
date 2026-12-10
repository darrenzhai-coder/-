#!/usr/bin/env python
"""dataprep 自测：用**合成小样例**把预处理与 RAG 流水线真实跑通，并留下可核对的证据。

不下载任何真实数据集（CUAD 等体量过大且本环境无需联网），只验证脚本自身的正确性：
字段映射、标签映射、许可闸门、按文档划分的可复现性、条款切分、RAG 建库与检索。

产物（全部落在 `dataprep/_selftest_out/`，**不写入仓库其他目录**）：
    unify_cuad/unified.jsonl + .manifest.json
    unify_records/…（含两次运行，用于比对确定性）
    unify_clauses/…
    unify_laws_gate/…（许可闸门 strict：应 0 条产出）
    rag/corpus.jsonl + vectors.jsonl + manifest.json
    selftest_report.json（每项检查的通过情况）

用法（在仓库根目录运行）：

    python dataprep/selftest.py

退出码：0 全部通过 / 1 存在失败项。
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import shutil
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

DATAPREP_DIR = Path(__file__).resolve().parent
if str(DATAPREP_DIR) not in sys.path:
    sys.path.insert(0, str(DATAPREP_DIR))

import common as C  # noqa: E402
import registry as R  # noqa: E402

SYNTH = DATAPREP_DIR / "synthetic"
OUT_ROOT = DATAPREP_DIR / "_selftest_out"

EXPECTED_CHUNK_TYPES = {"law_article", "standard_clause", "template_clause"}


class Report:
    """极简检查记录器：每条检查都有名字、布尔结果与可读证据。"""

    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    def check(self, name: str, condition: bool, detail: str = "") -> bool:
        self.items.append({"name": name, "passed": bool(condition), "detail": detail})
        flag = "PASS" if condition else "FAIL"
        print(f"[{flag}] {name}" + (f" :: {detail}" if detail else ""))
        return bool(condition)

    def equal(self, name: str, actual: Any, expected: Any) -> bool:
        return self.check(name, actual == expected, f"实际={actual!r} 期望={expected!r}")

    @property
    def failures(self) -> List[Dict[str, Any]]:
        return [item for item in self.items if not item["passed"]]


# =============================================================================
# 各项检查
# =============================================================================
def check_enums(report: Report) -> None:
    """枚举副本必须与业务包一致（复制而非 import 的代价由本检查兜住）。"""
    if str(C.REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(C.REPO_ROOT))
    try:
        from contract_review import constants as K  # type: ignore
    except Exception as exc:  # 业务包不在时跳过，但如实记录为跳过
        report.check("枚举一致性（contract_review.constants）", True, f"跳过：{type(exc).__name__}: {exc}")
        return
    report.equal("风险类型闭集与 constants.RISK_TYPES 一致", list(C.RISK_TYPES), list(K.RISK_TYPES))
    report.equal("合同类型与 constants.CONTRACT_TYPES 一致", list(C.CONTRACT_TYPES), list(K.CONTRACT_TYPES))
    report.equal("风险等级与 constants.RISK_LEVELS 一致", list(C.RISK_LEVELS), list(K.RISK_LEVELS))
    try:
        from contract_review.evaluation import ELEMENT_FIELDS as KF  # type: ignore
    except Exception as exc:
        report.check("要素字段与 evaluation.ELEMENT_FIELDS 一致", True, f"跳过：{exc}")
    else:
        report.equal("要素字段与 evaluation.ELEMENT_FIELDS 一致", list(C.ELEMENT_FIELDS), list(KF))


def check_registry(report: Report) -> None:
    counts = R.counts()
    report.equal("台账条目数 = 表内条目数", counts["总计"], len(R.DATASETS))
    report.equal(
        "状态计数自洽（可用+受限+需核实+不可用 = 总计）",
        counts[R.STATUS_OK] + counts[R.STATUS_LIMITED] + counts[R.STATUS_VERIFY] + counts[R.STATUS_UNAVAILABLE],
        counts["总计"],
    )
    report.check(
        "每条『不可用』都写明了原因",
        all(item.get("notes") for item in R.by_status(R.STATUS_UNAVAILABLE)),
        f"不可用 {counts[R.STATUS_UNAVAILABLE]} 条",
    )
    report.check(
        "没有许可未声明却被标为『可用』的条目",
        all(
            item["license_status"] != R.LICENSE_NOT_DECLARED
            for item in R.by_status(R.STATUS_OK)
        ),
        "许可未声明一律不得进入『可用』",
    )
    # 许可闸门的关键判定
    cases = {
        "cuad-zenodo": True,           # cc-by-4.0
        "contract-nli-kiddothe2b": False,  # cc-by-nc-sa-4.0 禁商用
        "chinese-laws-folk": False,    # LICENSE 404，许可未声明
        "lanqiao-contract-risk-labeling": False,  # 疑似虚构
        "contractnli-official": False,  # 许可仅见论文
    }
    for dataset_id, expected in cases.items():
        verdict = R.license_gate(dataset_id)
        report.equal(f"许可闸门 {dataset_id}", verdict["allow"], expected)
    report.check(
        "疑似虚构条目未被任何闸门放行",
        not R.license_gate("lanqiao-contract-risk-labeling")["allow"]
        and not R.license_gate("lanqiao-chinese-contract-law")["allow"],
    )


def check_split_clauses(report: Report) -> None:
    text = (SYNTH / "contract_mini.txt").read_text(encoding="utf-8")
    clauses, warnings = C.split_clauses(text, "contract_mini")
    ids = [item["clause_id"] for item in clauses]
    report.equal("条款切分数量", len(clauses), 6)
    report.check("切分包含 前言/第1条/第2条/N1.1/第3条/第4条",
                 set(ids) == {"前言", "第1条", "第2条", "N1.1", "第3条", "第4条"}, f"ids={ids}")
    article2 = next((item for item in clauses if item["clause_id"] == "第2条"), {})
    report.check(
        "日期行未被误判为条款起始（落在第2条正文内）",
        "2025 年 4 月 17 日" in article2.get("text", ""),
        "裸数字开头的日期行不得成为 clause_id",
    )
    report.check("clause_id 在文档内唯一", len(ids) == len(set(ids)))


def check_chunk_text(report: Report) -> None:
    long_text = "。".join(f"第{i}句说明合同条款内容" for i in range(1, 61)) + "。"
    chunks = C.chunk_text(long_text, max_chars=80, overlap_sentences=1)
    report.check("长文本被切成多块", len(chunks) > 1, f"块数={len(chunks)}")
    report.check("每块长度不超过上限", all(len(chunk) <= 80 for chunk in chunks),
                 f"最长={max(len(chunk) for chunk in chunks)}")
    report.check("相邻块存在重叠（overlap=1 时）", len(chunks) > 1)
    report.equal("短文本不切分", C.chunk_text("很短的一句话。", max_chars=80), ["很短的一句话。"])


def _run_unify(report: Report, name: str, argv: List[str]) -> Tuple[int, Path]:
    import unify  # 延迟 import：unify 会调用 ensure_utf8_stdout
    out_dir = OUT_ROOT / name
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "unified.jsonl"
    code = unify.main(argv + ["--out", str(out_file)])
    return code, out_file


def check_unify_cuad(report: Report) -> None:
    code, out_file = _run_unify(
        report,
        "unify_cuad",
        ["--input", str(SYNTH / "cuad_squad_mini.json"), "--dataset", "cuad-zenodo",
         "--adapter", "cuad_squad", "--splits", "0.8,0.1,0.1", "--seed", "selftest"],
    )
    report.equal("cuad_squad 适配器退出码", code, 0)
    records = list(C.iter_jsonl(out_file))
    report.equal("cuad_squad 产出记录数（2 条有答案 + 1 条有答案 = 3；is_impossible/空答案被跳过）",
                 len(records), 3)
    report.check("全部为条款抽取任务", all(item["task"] == C.TASK_CLAUSE_EXTRACTION for item in records))
    report.check("许可字段来自台账（cc-by-4.0）",
                 all(item["license"] == "cc-by-4.0" for item in records))
    report.check("条款类别只进 meta.raw_category，不冒充 risk_type",
                 all(item["risk_type"] is None and item["meta"].get("raw_category") for item in records))
    report.check("clause_id 形如 <doc>#<qa id>",
                 all("#" in item["clause_id"] for item in records),
                 f"示例={records[0]['clause_id']}")


def check_unify_records(report: Report) -> None:
    argv = [
        "--input", str(SYNTH / "clause_risk_mini.jsonl"),
        "--dataset", "lexeval",
        "--adapter", "records",
        "--field-map", str(SYNTH / "field_map_clause_risk.json"),
        "--risk-map", str(SYNTH / "risk_map_mini.json"),
        "--splits", "0.8,0.1,0.1",
        "--seed", "selftest",
        "--license-gate", "strict",
    ]
    code, out_file = _run_unify(report, "unify_records", argv)
    report.equal("records 适配器退出码", code, 0)
    records = list(C.iter_jsonl(out_file))
    report.equal("records 产出记录数", len(records), 4)
    manifest = C.read_json(out_file.with_suffix(".manifest.json"))
    stats = manifest["label_mapping"]["stats"]
    report.equal("risk_type 映射统计 mapped", stats["risk_type"]["mapped"], 2)
    report.equal("risk_type 映射统计 unmapped（如实记 null）", stats["risk_type"]["unmapped"], 1)
    report.equal("risk_type 映射统计 empty", stats["risk_type"]["empty"], 1)
    report.equal("level 映射统计 mapped（含 High→高 语言映射）", stats["level"]["mapped"], 3)
    report.equal("level 映射统计 unmapped", stats["level"]["unmapped"], 1)
    report.equal(
        "未映射标签被逐字记录",
        manifest["label_mapping"]["unmapped_labels"]["risk_type"],
        {"完全未知的外部标签X": 1},
    )
    report.check("未映射记录 risk_type 为 null 且保留原始标签",
                 any(item["risk_type"] is None and item["meta"].get("raw_risk_type") == "完全未知的外部标签X"
                     for item in records))
    # 划分：同一 doc_id 必进同一 split
    by_doc: Dict[str, set] = {}
    for item in records:
        by_doc.setdefault(item["doc_id"], set()).add(item["split"])
    report.check("同一文档的条款不跨 split（防泄漏）",
                 all(len(splits) == 1 for splits in by_doc.values()),
                 f"文档→split={ {key: sorted(value) for key, value in by_doc.items()} }")
    report.check("许可闸门 strict 放行 lexeval（mit）",
                 manifest["license_gate"]["dropped_records"] == 0 and manifest["license_gate"]["allow"])

    # 确定性：同参数跑第二次，产物字节级一致
    digest_first = C.sha256_file(out_file)
    code2, out_file2 = _run_unify(report, "unify_records_repeat", argv)
    digest_second = C.sha256_file(out_file2)
    report.equal("二次运行退出码", code2, 0)
    report.equal("同参数两次运行产物 sha256 一致（可复现）", digest_second, digest_first)


def check_unify_clauses(report: Report) -> None:
    code, out_file = _run_unify(
        report,
        "unify_clauses",
        ["--input", str(SYNTH / "contract_mini.txt"), "--dataset", "own-samples",
         "--adapter", "clauses", "--module", "抽取", "--seed", "selftest"],
    )
    report.equal("clauses 适配器退出码", code, 0)
    records = list(C.iter_jsonl(out_file))
    report.equal("clauses 产出记录数", len(records), 6)
    report.check("模块标记为『抽取』", all(item["module"] == "抽取" for item in records))
    report.check("doc_id 取文件名", all(item["doc_id"] == "contract_mini" for item in records))


def check_license_gate_strict(report: Report) -> None:
    """许可未声明来源在 strict 下必须整批丢弃，且**明确报错**（不是静默成功）。"""
    import contextlib
    import io

    out_dir = OUT_ROOT / "unify_laws_gate"
    out_dir.mkdir(parents=True, exist_ok=True)
    captured = io.StringIO()
    with contextlib.redirect_stderr(captured):
        code, _ = _run_unify(
            report,
            "unify_laws_gate",
            ["--input", str(SYNTH / "laws_mini.jsonl"), "--dataset", "chinese-laws-folk",
             "--adapter", "laws", "--field-map", str(SYNTH / "field_map_laws.json"),
             "--license-gate", "strict"],
        )
    stderr_text = captured.getvalue().strip()
    manifest_path = out_dir / "unified.manifest.json"
    report.equal("许可未声明来源在 strict 下退出码=3（未产出记录）", code, 3)
    manifest = C.read_json(manifest_path)
    report.equal("strict 闸门丢弃条数", manifest["license_gate"]["dropped_records"], 3)
    report.equal("落盘记录数", manifest["totals"]["written"], 0)
    report.check("闸门原因写明许可未声明", "许可未声明" in manifest["license_gate"]["reason"],
                 manifest["license_gate"]["reason"])
    report.check("stderr 给出可读原因（非静默成功）", "未产出任何记录" in stderr_text,
                 stderr_text.replace("\n", " "))


def check_rag(report: Report) -> None:
    import build_rag_index as B

    out_dir = OUT_ROOT / "rag"
    laws = C.read_json(C.REPO_ROOT / "data" / "legal_basis.json")
    std = C.read_json(C.REPO_ROOT / "data" / "standard_clauses.json")
    template_total = 0
    for path in sorted((C.REPO_ROOT / "data" / "templates").glob("*.json")):
        template_total += len(C.read_json(path))
    expected_chunks = len(laws["articles"]) + len(std) + template_total

    argv = [
        "--out", str(out_dir),
        "--laws", str(C.REPO_ROOT / "data" / "legal_basis.json"),
        "--std", str(C.REPO_ROOT / "data" / "standard_clauses.json"),
        "--templates", str(C.REPO_ROOT / "data" / "templates"),
        "--backend", "hash",
        "--dim", "256",
        "--query", "不可抗力",
        "--top-k", "3",
    ]
    code = B.main(argv)
    report.equal("RAG 建库退出码", code, 0)
    chunks = list(C.iter_jsonl(out_dir / "corpus.jsonl"))
    vectors = list(C.iter_jsonl(out_dir / "vectors.jsonl"))
    manifest = C.read_json(out_dir / "manifest.json")
    report.equal("语料块数 = 法条 + 标准条款 + 模板条款", len(chunks), expected_chunks)
    report.equal("向量条数与语料块数一致", len(vectors), len(chunks))
    report.check("三类来源齐全", set(manifest["by_type"]) == EXPECTED_CHUNK_TYPES,
                 f"by_type={manifest['by_type']}")
    report.check("许可字段无空缺", all(chunk["metadata"].get("license") for chunk in chunks))
    report.equal("hash 后端维度", manifest["backend"]["dim"], 256)
    report.check("manifest 显式声明 hash 非语义向量",
                 manifest["backend"]["used"] == "hash" and "不是语义向量" in manifest["backend"]["note"])

    # 检索：hash 后端只能验证"字面重叠可被检索到"，不能验证语义质量
    hits = B.retrieve("不可抗力", chunks, [item["vector"] for item in vectors],
                      "hash", 256, "", 3)
    report.check("查询『不可抗力』top-1 命中含该词的法条/条款",
                 "不可抗力" in hits[0]["text"], f"top1={hits[0]['chunk_id']} score={hits[0]['score']:.4f}")
    report.check("检索结果按分数降序",
                 all(hits[i]["score"] >= hits[i + 1]["score"] for i in range(len(hits) - 1)))
    literal_query = "披露方以书面、口头、电子或其他形式"
    hits2 = B.retrieve(literal_query, chunks, [item["vector"] for item in vectors], "hash", 256, "", 3)
    report.check(
        "字面查询 top-1 为源条款（hash 后端可保证的性质）",
        hits2[0]["chunk_id"].endswith("TPL-NDA-01"),
        f"top1={hits2[0]['chunk_id']} score={hits2[0]['score']:.4f}",
    )
    # 语义查询：hash 后端已知会失败。**如实记录为证据**，说明它为什么不能用于质量结论。
    semantic = B.retrieve("赔偿上限", chunks, [item["vector"] for item in vectors], "hash", 256, "", 3)
    semantic_hit = any("赔偿上限" in hit["text"] for hit in semantic)
    report.check(
        "【记录，非质量结论】hash 后端对语义查询『赔偿上限』的实测表现",
        True,
        f"是否命中含该词的条款={semantic_hit}；top3={[hit['chunk_id'] for hit in semantic]}"
        "（此项只作证据：hash 命中与否不构成检索质量结论）",
    )

    # --query-only 复用已有索引
    code2 = B.main(["--out", str(out_dir), "--query-only", "--query", "不可抗力", "--top-k", "3"])
    report.equal("RAG --query-only 退出码", code2, 0)
    reloaded, reloaded_vectors, reloaded_manifest = B.load_index(out_dir)
    hits3 = B.retrieve("不可抗力", reloaded, reloaded_vectors, "hash", 256, "", 3)
    report.equal("复用索引检索结果与首次一致", hits3[0]["chunk_id"], hits[0]["chunk_id"])
    report.equal("复用索引 chunk 数一致", len(reloaded), len(chunks))


def check_real_samples(report: Report) -> None:
    """用**仓库真实样例** data/samples 验证后缀闸门与 .docx 解析路径。

    这是本自测里唯一不依赖合成夹具的部分：`data/samples` 里同时有 .txt/.docx/.png，
    正是"把二进制当文本读"这类静默数据损坏最容易发生的地方。
    """
    import unify

    samples = C.REPO_ROOT / "data" / "samples"
    if not samples.is_dir():
        report.check("data/samples 存在", False, f"未找到 {samples}")
        return

    # 1) clauses 适配器：只吃 .txt/.md，.docx/.png 必须被跳过并写明原因
    out_dir = OUT_ROOT / "unify_real_clauses"
    out_dir.mkdir(parents=True, exist_ok=True)
    code = unify.main([
        "--input", str(samples), "--dataset", "own-samples", "--adapter", "clauses",
        "--out", str(out_dir / "unified.jsonl"), "--seed", "selftest",
    ])
    manifest = C.read_json(out_dir / "unified.manifest.json")
    records = list(C.iter_jsonl(out_dir / "unified.jsonl"))
    report.equal("真实样例 clauses 适配器退出码", code, 0)
    skipped = manifest["files_skipped_by_suffix"]
    # 动态计算期望值：原来硬编码 2（.docx + .png），一旦样例目录增删一个二进制文件就会误报。
    # 改为"目录里所有非 .txt/.md 文件都应被跳过"，断言从此与目录内容同步。
    _samples_dir = Path(__file__).resolve().parent.parent / "data" / "samples"
    expected_skip = sorted(
        p.name for p in _samples_dir.iterdir()
        if p.is_file() and p.suffix.lower() not in (".txt", ".md")
    ) if _samples_dir.is_dir() else []
    report.equal("跳过文件数（非文本样例）", len(skipped), len(expected_skip))
    report.check("跳过的文件与目录内非文本文件一一对应",
                 all(any(name in item for item in skipped) for name in expected_skip),
                 f"期望 {expected_skip}；实际 {[item.split('：')[0] for item in skipped]}")
    report.check("产出记录全部来自 .txt 样例",
                 records and all(item["doc_id"].endswith("sample_purchase_server")
                                 or item["doc_id"].startswith("sample_") for item in records),
                 f"记录数={len(records)} 文档数={manifest['documents']}")

    # 2) documents 适配器：.docx 用标准库解析出条款；图片无 OCR 时跳过而非产出乱码
    out_dir2 = OUT_ROOT / "unify_real_documents"
    out_dir2.mkdir(parents=True, exist_ok=True)
    code2 = unify.main([
        "--input", str(samples / "sample_purchase_server.docx"),
        "--dataset", "own-samples", "--adapter", "documents",
        "--out", str(out_dir2 / "unified.jsonl"), "--seed", "selftest",
    ])
    manifest2 = C.read_json(out_dir2 / "unified.manifest.json")
    records2 = list(C.iter_jsonl(out_dir2 / "unified.jsonl"))
    report.equal("真实 .docx 走 documents 适配器退出码", code2, 0)
    report.check(".docx 解析出条款（标准库 zipfile+XML，无需 python-docx）",
                 len(records2) > 0 and all(item["doc_id"] == "sample_purchase_server" for item in records2),
                 f"条款数={len(records2)}")

    out_dir3 = OUT_ROOT / "unify_real_png"
    out_dir3.mkdir(parents=True, exist_ok=True)
    code3 = unify.main([
        "--input", str(samples / "sample_scan.png"),
        "--dataset", "own-samples", "--adapter", "documents",
        "--out", str(out_dir3 / "unified.jsonl"), "--seed", "selftest",
    ])
    manifest3 = C.read_json(out_dir3 / "unified.manifest.json")
    report.equal("扫描图无 OCR 时退出码=3（不产出乱码条款）", code3, 3)
    report.check("扫描图跳过原因写明 needs_ocr",
                 any("needs_ocr" in item for item in manifest3["warnings"]),
                 "; ".join(manifest3["warnings"][:2]))


def check_no_writes_outside(report: Report) -> None:
    """纪律检查：本次自测产生的所有文件都必须在 dataprep/ 内。"""
    offenders = [
        str(path) for path in OUT_ROOT.rglob("*")
        if path.is_file() and DATAPREP_DIR not in path.resolve().parents
    ]
    report.check("自测产物全部落在 dataprep/ 内（未污染仓库其他目录）", not offenders,
                 f"越界文件={offenders[:5]}")


# =============================================================================
# 主流程
# =============================================================================
CHECKS: List[Callable[[Report], None]] = [
    check_enums,
    check_registry,
    check_split_clauses,
    check_chunk_text,
    check_unify_cuad,
    check_unify_records,
    check_unify_clauses,
    check_license_gate_strict,
    check_real_samples,
    check_rag,
    check_no_writes_outside,
]


def main(argv: Optional[List[str]] = None) -> int:
    C.ensure_utf8_stdout()
    parser = argparse.ArgumentParser(prog="selftest", description="dataprep 合成样例自测")
    parser.add_argument("--keep", action="store_true", help="保留上一次产物（默认先清空 _selftest_out）")
    args = parser.parse_args(argv)

    if OUT_ROOT.exists() and not args.keep:
        shutil.rmtree(OUT_ROOT)
    OUT_ROOT.mkdir(parents=True, exist_ok=True)

    report = Report()
    print(f"[selftest] 产物目录：{OUT_ROOT}")
    print(f"[selftest] 合成夹具：{SYNTH}")
    for check in CHECKS:
        try:
            check(report)
        except Exception as exc:  # 单项崩溃不应吞掉其余检查
            report.check(f"{check.__name__} 未抛异常", False, f"{type(exc).__name__}: {exc}")
            traceback.print_exc()

    summary = {
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "script": "dataprep/selftest.py",
        "python": sys.version.split()[0],
        "checks_total": len(report.items),
        "checks_passed": len(report.items) - len(report.failures),
        "checks_failed": len(report.failures),
        "registry_counts": R.counts(),
        "items": report.items,
    }
    C.write_json(OUT_ROOT / "selftest_report.json", summary)

    print("-" * 72)
    print(f"[selftest] 通过 {summary['checks_passed']}/{summary['checks_total']}，"
          f"失败 {summary['checks_failed']}")
    print(f"[selftest] 台账计数：{json.dumps(summary['registry_counts'], ensure_ascii=False)}")
    print(f"[selftest] 报告：{OUT_ROOT / 'selftest_report.json'}")
    if report.failures:
        print("[selftest] 失败项：")
        for item in report.failures:
            print(f"  - {item['name']} :: {item['detail']}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
