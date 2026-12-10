"""tests/test_end_to_end.py —— 6 份样例离线跑通、envelope 全通过 Schema、报告 6 章节、trace 顺序。

对应 docs/接口契约.md §3.4 / §5.2 / §7 / §10.8，以及 AC-36 / AC-52（docx 端到端）。
依赖未就绪时显式 skip。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from contract_review import constants as C
from contract_review.config import Config
from contract_review.schemas import validate_envelope

try:
    from contract_review.agents import build_agent  # noqa: F401

    HAS_AGENTS = True
except ImportError:
    HAS_AGENTS = False

try:
    from contract_review.offline_engine import OfflineEngine  # noqa: F401

    HAS_ENGINE = True
except ImportError:
    HAS_ENGINE = False

try:
    from contract_review.orchestrator import Orchestrator

    HAS_ORCHESTRATOR = True
except ImportError:
    HAS_ORCHESTRATOR = False

try:
    from contract_review.loaders import load_document  # noqa: F401

    HAS_LOADERS = True
except ImportError:
    HAS_LOADERS = False

HAS_PIPELINE = HAS_AGENTS and HAS_ENGINE and HAS_ORCHESTRATOR
SKIP_REASON = (
    "依赖未就绪（需 agents + offline_engine + orchestrator，"
    f"agents={HAS_AGENTS}, offline_engine={HAS_ENGINE}, orchestrator={HAS_ORCHESTRATOR}）"
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "data" / "samples"
DOCX_SAMPLE = SAMPLES_DIR / "sample_purchase_server.docx"

# 契约 §5.2 冻结的 6 份样例
SAMPLE_FILES = [
    "sample_purchase_server.txt",
    "sample_nda.txt",
    "sample_outsourcing.txt",
    "sample_labor.txt",
    "sample_sales_clean.txt",
    "sample_ocr_dirty.txt",
]

# 契约 §3.3 CHK-REPORT 冻结的六章节
REPORT_SECTIONS = [
    "基本信息",
    "关键要素表",
    "风险条款列表",
    "缺失条款提醒",
    "合规审查结论",
    "总体审核结论",
]

MISSING_SAMPLES = [name for name in SAMPLE_FILES if not (SAMPLES_DIR / name).exists()]
HAS_ALL_SAMPLES = not MISSING_SAMPLES


def stage_of(state):
    """裁决 D-9 阶段序号：OCR=0、PARSING=1、并行组=2、COMPLIANCE=3、REPORTING=4、VALIDATING=5。"""
    if state == C.STATE_OCR:
        return 0
    if state == C.STATE_PARSING:
        return 1
    if state in C.PARALLEL_GROUP:
        return 2
    if state == C.STATE_COMPLIANCE:
        return 3
    if state == C.STATE_REPORTING:
        return 4
    if state == C.STATE_VALIDATING:
        return 5
    return None


def order_violations(trace):
    """按裁决 D-9 校验 trace 顺序（两种合法路径都覆盖）。

    - OCR 触发：OCR → PARSING → …（OCR 必须在 PARSING 之前）
    - 未触发：首步必须是 PARSING
    - 两种路径下，PARSING 之后的阶段必须单调（并行组视为同一阶段）
    """
    states = [item["state"] for item in trace]
    problems = []
    if C.STATE_PARSING not in states:
        return [f"trace 缺少 PARSING：{states}"]
    parse_index = states.index(C.STATE_PARSING)
    if C.STATE_OCR in states:
        if states.index(C.STATE_OCR) > parse_index:
            problems.append("OCR 触发时 OCR 必须出现在 PARSING 之前（裁决 D-9）")
    elif parse_index != 0:
        problems.append(f"未触发 OCR 时首步必须是 PARSING，实际 {states[0]}")
    if C.STATE_VALIDATING in states:
        end = states.index(C.STATE_VALIDATING) + 1
        stages = [stage_of(state) for state in states[parse_index:end]]
        if any(stage is None for stage in stages):
            problems.append(f"PARSING 之后出现未知状态：{states[parse_index:end]}")
        elif stages != sorted(stages):
            problems.append(f"PARSING 之后阶段顺序错误：{stages}")
    return problems


def run_text(text, *, filename, out_dir=None, enable_ocr="auto"):
    config = Config(offline=True, enable_ocr=enable_ocr, parallel=True, max_workers=4)
    orchestrator = Orchestrator(config)
    return orchestrator.run(text, filename=filename, out_dir=out_dir)


@unittest.skipUnless(HAS_PIPELINE, SKIP_REASON)
class SampleEndToEndTests(unittest.TestCase):
    @unittest.skipUnless(
        HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}），data-dev2 交付后自动启用"
    )
    def test_all_six_samples_reach_done(self):
        results = {}
        for name in SAMPLE_FILES:
            path = SAMPLES_DIR / name
            text = path.read_text(encoding="utf-8")
            with self.subTest(sample=name):
                result = run_text(text, filename=name)
                results[name] = result
                self.assertEqual(result.state, C.STATE_DONE, msg=f"{name}: {result.warnings}")
                self.assertTrue(result.envelopes)
        self.assertEqual(len(results), 6)

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_every_envelope_passes_schema(self):
        for name in SAMPLE_FILES:
            text = (SAMPLES_DIR / name).read_text(encoding="utf-8")
            result = run_text(text, filename=name)
            for agent, envelope in result.envelopes.items():
                with self.subTest(sample=name, agent=agent):
                    self.assertIn(agent, C.ALL_AGENTS)
                    for field in (
                        "agent_name",
                        "status",
                        "confidence",
                        "output",
                        "errors",
                        "warnings",
                    ):
                        self.assertIn(field, envelope)
                    errors = validate_envelope(agent, envelope)
                    self.assertEqual(errors, [], msg=f"{name}/{agent}: {errors}")

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_reports_contain_six_sections(self):
        for name in SAMPLE_FILES:
            text = (SAMPLES_DIR / name).read_text(encoding="utf-8")
            result = run_text(text, filename=name)
            output = result.envelopes[C.AGENT_REPORTER]["output"]
            markdown = output["report_markdown"]
            sections = output["sections"]
            for section in REPORT_SECTIONS:
                with self.subTest(sample=name, section=section):
                    self.assertIn(section, markdown, msg=f"{name} 报告正文缺少章节：{section}")
                    self.assertTrue(
                        any(section in declared for declared in sections),
                        msg=f"{name} 的 sections 未声明章节：{section}",
                    )

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_trace_order_per_sample(self):
        for name in SAMPLE_FILES:
            text = (SAMPLES_DIR / name).read_text(encoding="utf-8")
            result = run_text(text, filename=name)
            with self.subTest(sample=name):
                self.assertTrue(result.trace)
                self.assertEqual(
                    order_violations(result.trace), [], msg=f"{name} trace 顺序违反裁决 D-9"
                )

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_contract_type_is_frozen_enum(self):
        allowed = set(C.CONTRACT_TYPES) | {C.CONTRACT_TYPE_UNKNOWN, C.UNRECOGNIZED}
        for name in SAMPLE_FILES:
            text = (SAMPLES_DIR / name).read_text(encoding="utf-8")
            result = run_text(text, filename=name)
            with self.subTest(sample=name):
                self.assertIn(result.contract_type, allowed)

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_ocr_sample_triggers_ocr_state(self):
        text = (SAMPLES_DIR / "sample_ocr_dirty.txt").read_text(encoding="utf-8")
        result = run_text(text, filename="sample_ocr_dirty.txt")
        states = [item["state"] for item in result.trace]
        self.assertIn(
            C.STATE_OCR, states, "OCR 脏文本样例应触发 OCR 后处理状态（enable_ocr=auto）"
        )
        self.assertEqual(
            states.index(C.STATE_OCR), 0, "裁决 D-9：OCR 触发时状态顺序为 OCR → PARSING → …"
        )

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_ocr_sample_detects_ocr_poisoned_risks(self):
        """裁决 D-9 回归：OCR 先于解析后，脏文本样例必须命中这两项金标风险。

        防止将来有人把状态顺序改回"先解析"，而测试仍然全绿。
        """
        text = (SAMPLES_DIR / "sample_ocr_dirty.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            result = run_text(text, filename="sample_ocr_dirty.txt", out_dir=tmp)
            self.assertEqual(result.state, C.STATE_DONE, msg=result.warnings)
            written = json.loads((Path(tmp) / "05_risk.json").read_text(encoding="utf-8"))
            risks = written["output"]["risks"]
            pairs = {(risk.get("risk_type"), risk.get("clause_id")) for risk in risks}
            for expected in (("单方解约权", "第8条"), ("管辖不利", "第11条")):
                with self.subTest(expected=expected):
                    self.assertIn(
                        expected,
                        pairs,
                        f"OCR 样例未命中金标风险 {expected}；实际 {sorted(pairs)}",
                    )

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_report_embeds_svg_without_external_assets(self):
        """契约 §10.8：报告内嵌 SVG 图表，且不依赖外部 JS/CDN。"""
        text = (SAMPLES_DIR / "sample_purchase_server.txt").read_text(encoding="utf-8")
        result = run_text(text, filename="sample_purchase_server.txt")
        output = result.envelopes[C.AGENT_REPORTER]["output"]
        markdown = output["report_markdown"]
        html = output.get("report_html", "")
        combined = f"{markdown}\n{html}"
        self.assertIn("<svg", combined, "报告未内嵌 SVG 图表（§10.8）")
        for forbidden in ("cdn.", "unpkg.com", "jsdelivr", "<script src="):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, combined, f"报告引用了外部资源：{forbidden}")

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_report_contains_cross_clause_section(self):
        """契约 §10.8：报告需增加"跨条款冲突"章节。"""
        text = (SAMPLES_DIR / "sample_purchase_server.txt").read_text(encoding="utf-8")
        result = run_text(text, filename="sample_purchase_server.txt")
        markdown = result.envelopes[C.AGENT_REPORTER]["output"]["report_markdown"]
        self.assertIn("跨条款冲突", markdown)


@unittest.skipUnless(HAS_PIPELINE, SKIP_REASON)
class OutputArtifactTests(unittest.TestCase):
    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_run_writes_all_contract_files(self):
        text = (SAMPLES_DIR / "sample_purchase_server.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            result = run_text(text, filename="sample_purchase_server.txt", out_dir=tmp,
                              enable_ocr="always")
            self.assertEqual(result.state, C.STATE_DONE)
            self.assertTrue(result.out_dir)
            for name in (
                "01_parse.json",
                "02_ocr.json",
                "03_classify.json",
                "04_extract.json",
                "05_risk.json",
                "06_compare.json",
                "07_compliance.json",
                "08_report.json",
                "09_validate.json",
                "report.md",
                "report.html",
                "trace.json",
                "run_summary.json",
            ):
                with self.subTest(file=name):
                    path = Path(tmp) / name
                    self.assertTrue(path.exists(), f"落盘文件缺失：{name}")
                    self.assertGreater(path.stat().st_size, 0)

    @unittest.skipUnless(HAS_ALL_SAMPLES, f"样例未就绪（缺 {MISSING_SAMPLES}）")
    def test_ocr_file_skipped_when_ocr_disabled(self):
        text = (SAMPLES_DIR / "sample_purchase_server.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            run_text(text, filename="sample_purchase_server.txt", out_dir=tmp,
                     enable_ocr="never")
            self.assertFalse((Path(tmp) / "02_ocr.json").exists())


@unittest.skipUnless(HAS_PIPELINE, SKIP_REASON)
class DocxEndToEndTests(unittest.TestCase):
    """AC-36 / AC-52：用 .docx 样例跑完整流程。"""

    @unittest.skipUnless(HAS_LOADERS, "contract_review.loaders 未就绪（io-dev 交付后自动启用）")
    @unittest.skipUnless(DOCX_SAMPLE.exists(), f"docx 样例未就绪：{DOCX_SAMPLE}")
    def test_docx_sample_full_pipeline(self):
        loaded = load_document(DOCX_SAMPLE)
        self.assertEqual(list(loaded.errors), [], msg=f"docx 解析报错：{loaded.errors}")
        self.assertTrue(loaded.text.strip(), "docx 解析结果为空")
        self.assertTrue(loaded.paragraphs, "docx 未切分段落")
        self.assertEqual(loaded.suffix.lower(), ".docx")

        result = run_text(loaded.text, filename=DOCX_SAMPLE.name, enable_ocr="never")
        self.assertEqual(result.state, C.STATE_DONE, msg=result.warnings)
        self.assertTrue(result.envelopes[C.AGENT_PARSER]["output"]["clauses"])
        for agent, envelope in result.envelopes.items():
            with self.subTest(agent=agent):
                self.assertEqual(validate_envelope(agent, envelope), [])
        markdown = result.envelopes[C.AGENT_REPORTER]["output"]["report_markdown"]
        for section in REPORT_SECTIONS:
            with self.subTest(section=section):
                self.assertIn(section, markdown)


if __name__ == "__main__":
    unittest.main()
