"""tests/test_quality.py —— 注入缺陷后对应 CHK-* 必须失败（含裁决 D-2 / D-3 回归）。

对应 docs/接口契约.md §3.3 / §7 与裁决 D-2 / D-3。
基线 payload 必须零未通过项；每个用例只注入一处缺陷，断言对应 check_id 失败、
严重度符合契约、且不误伤其它检查。
"""

from __future__ import annotations

import copy
import unittest

from contract_review import constants as C
from contract_review import legal_basis as LB
from contract_review.quality import (
    CHECK_IDS,
    checks_report,
    high_severity_issues,
    run_checks,
)

# 白名单内的合法法条（数据驱动，避免硬编码失效）
WHITELISTED = next(iter(LB.all_articles()))
# 格式合法但不在白名单（用于"待人工复核"分支）
OUT_OF_WHITELIST = "《民法典》第99999条"
# 格式非法（用于幻觉分支）
MALFORMED_BASIS = "民法典第584条"

SIX_SECTIONS = [
    "合同基本信息",
    "关键要素表",
    "风险条款列表",
    "缺失条款提醒",
    "合规审查结论",
    "总体审核结论",
]

MISSING_PATHS = [
    "parties.party_a",
    "parties.party_b",
    "sign_date",
    "amount",
    "performance_period",
    "dispute_resolution",
]


def envelope(agent_name, output, status=C.STATUS_OK):
    return {
        "agent_name": agent_name,
        "prompt_version": "v1.1",
        "status": status,
        "confidence": 0.9,
        "output": copy.deepcopy(output),
        "errors": [],
        "warnings": [],
    }


def risk_item(risk_type="无限责任", level="高", clause_id="第8条", **overrides):
    item = {
        "clause_id": clause_id,
        "original_text": "乙方应承担无限赔偿责任。",
        "risk_type": risk_type,
        "level": level,
        "reason": "该条约定涉及无限责任。",
        "legal_basis": WHITELISTED,
        "suggestion": "约定赔偿总额不超过合同金额。",
        "confidence": 0.9,
    }
    item.update(overrides)
    return item


def element(value, position="1", confidence=0.9):
    return {"value": value, "position": position, "confidence": confidence}


def clean_payload():
    """契约 §3.3 的 payload 基线：run_checks 必须返回空列表。"""
    clauses = [
        {
            "clause_id": "第1条",
            "title": "标的",
            "content": "甲方向乙方采购服务器一台。",
            "position": "1",
            "cross_references": [],
        },
        {
            "clause_id": "第8条",
            "title": "违约责任",
            "content": "乙方应承担无限赔偿责任。",
            "position": "8",
            "cross_references": [],
        },
    ]
    extractor_output = {
        "parties": {"party_a": element("甲公司"), "party_b": element("乙公司")},
        "sign_date": element("2026-01-01"),
        "amount": element("人民币100万元"),
        "performance_period": element("2026-01-01 至 2026-12-31"),
        "dispute_resolution": element("提交甲方所在地人民法院诉讼解决"),
        "missing_fields": [],
    }
    risk_output = {
        "risks": [risk_item()],
        "risk_summary": {"high": 1, "medium": 0, "low": 0},
    }
    comparator_output = {
        "comparisons": [
            {
                "standard_clause_id": "STD-01",
                "name": "争议解决",
                "status": "一致",
                "contract_clause": "第1条",
                "legal_basis": WHITELISTED,
                "suggestion": None,
                "confidence": 0.9,
            }
        ],
        "missing_count": 0,
        "deviated_count": 0,
    }
    compliance_output = {
        "compliance_issues": [],
        "overall_compliance": "符合",
        "risk_alert": "无",
    }
    markdown = (
        "# 合同基本信息\n\n"
        "## 关键要素表\n\n"
        "## 风险条款列表\n\n"
        "## 缺失条款提醒\n\n"
        "## 合规审查结论\n\n"
        "## 总体审核结论\n\n"
        "第8条 无限责任（高）：建议约定赔偿总额不超过合同金额。\n"
    )
    reporter_output = {
        "report_markdown": markdown,
        "report_html": "<h1>合同基本信息</h1>",
        "sections": list(SIX_SECTIONS),
    }
    return {
        "agent_outputs": {
            C.AGENT_PARSER: envelope(
                C.AGENT_PARSER,
                {"clauses": clauses, "definitions": {}, "parse_issues": []},
            ),
            C.AGENT_CLASSIFIER: envelope(
                C.AGENT_CLASSIFIER,
                {
                    "contract_type": "采购合同",
                    "candidates": ["采购合同"],
                    "evidence": ["标题含“采购”"],
                    "uncertain": False,
                },
            ),
            C.AGENT_EXTRACTOR: envelope(C.AGENT_EXTRACTOR, extractor_output),
            C.AGENT_RISK: envelope(C.AGENT_RISK, risk_output),
            C.AGENT_COMPARATOR: envelope(C.AGENT_COMPARATOR, comparator_output),
            C.AGENT_COMPLIANCE: envelope(C.AGENT_COMPLIANCE, compliance_output),
            C.AGENT_REPORTER: envelope(C.AGENT_REPORTER, reporter_output),
        },
        "clauses": clauses,
        "contract_text": "采购合同\n第1条 标的：甲方向乙方采购服务器一台。\n第8条 违约责任：乙方应承担无限赔偿责任。\n",
        "contract_type": "采购合同",
        "standard_clauses": [{"standard_clause_id": "STD-01", "name": "争议解决"}],
        "filename": "test_quality.txt",
    }


def failed_ids(payload):
    return [item["check_id"] for item in run_checks(payload)]


def issues_of(payload, check_id):
    return [item for item in run_checks(payload) if item["check_id"] == check_id]


def set_path(data, path, value):
    parts = path.split(".")
    cursor = data
    for part in parts[:-1]:
        cursor = cursor[part]
    cursor[parts[-1]] = value


class BaselineTests(unittest.TestCase):
    def test_clean_payload_has_no_failed_checks(self):
        issues = run_checks(clean_payload())
        self.assertEqual(issues, [], msg=f"基线不应有未通过项，实际：{failed_ids(clean_payload())}")

    def test_checks_report_returns_six_items(self):
        report = checks_report(clean_payload())
        self.assertEqual([item["check_id"] for item in report], list(CHECK_IDS))
        for item in report:
            with self.subTest(check_id=item["check_id"]):
                self.assertIsInstance(item["name"], str)
                self.assertIs(item["passed"], True)
                self.assertIsInstance(item["detail"], str)

    def test_check_ids_are_frozen(self):
        self.assertEqual(
            list(CHECK_IDS),
            ["CHK-JSON", "CHK-FIELD", "CHK-LEVEL", "CHK-HALLUC", "CHK-REPORT", "CHK-CONSIST"],
        )

    def test_issue_item_keys(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0]["level"] = "低"
        issues = run_checks(payload)
        self.assertTrue(issues)
        for item in issues:
            with self.subTest(check_id=item["check_id"]):
                for key in (
                    "check_id",
                    "check_name",
                    "passed",
                    "agent",
                    "severity",
                    "issue",
                    "suggestion",
                    "detail",
                ):
                    self.assertIn(key, item)
                self.assertIs(item["passed"], False)
                self.assertIn(item["severity"], C.RISK_LEVELS)

    def test_validator_output_is_ignored(self):
        """契约 §3.3：run_checks 必须忽略 agent_outputs[VALIDATOR]（校验器不校验自己）。"""
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_VALIDATOR] = {"完全不合法的输出": True}
        self.assertEqual(run_checks(payload), [])

    def test_checks_report_marks_only_injected_check_failed(self):
        payload = clean_payload()
        risk_output = payload["agent_outputs"][C.AGENT_RISK]["output"]
        risk_output["risks"][0]["level"] = "低"
        # 只注入"等级错误"一处缺陷：汇总计数同步为实际值，避免同时触发 CHK-CONSIST
        risk_output["risk_summary"] = {"high": 0, "medium": 0, "low": 1}
        report = {item["check_id"]: item["passed"] for item in checks_report(payload)}
        self.assertIs(report["CHK-LEVEL"], False)
        for check_id in CHECK_IDS:
            if check_id == "CHK-LEVEL":
                continue
            with self.subTest(check_id=check_id):
                self.assertIs(report[check_id], True)


class LevelCheckTests(unittest.TestCase):
    def test_wrong_level_fails_chk_level_with_high_severity(self):
        payload = clean_payload()
        # 无限责任按 RISK_LEVEL_STANDARD 应为"高"，注入"低"
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0]["level"] = "低"
        issues = issues_of(payload, "CHK-LEVEL")
        self.assertTrue(issues, "等级错误未被 CHK-LEVEL 检出")
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_RISK)
        self.assertNotIn("CHK-LEVEL", failed_ids(clean_payload()))

    def test_correct_level_passes(self):
        self.assertEqual(issues_of(clean_payload(), "CHK-LEVEL"), [])

    def test_level_escalation_from_text_is_detected(self):
        """低风险类型但正文含"无限责任"判据 → 应为高，报"低"即失败。"""
        payload = clean_payload()
        output = payload["agent_outputs"][C.AGENT_RISK]["output"]
        output["risks"] = [
            risk_item(
                risk_type="验收标准模糊",
                level="中",
                original_text="验收标准以甲方满意为准，且乙方承担无限赔偿责任。",
            )
        ]
        output["risk_summary"] = {"high": 0, "medium": 1, "low": 0}
        issues = issues_of(payload, "CHK-LEVEL")
        self.assertTrue(issues, "文本判据命中高等级却报中等级，CHK-LEVEL 未检出")
        self.assertEqual(issues[0]["severity"], "高")


class HallucinationCheckTests(unittest.TestCase):
    def test_fabricated_clause_id_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0]["clause_id"] = "第99条"
        issues = issues_of(payload, "CHK-HALLUC")
        self.assertTrue(issues, "编造 clause_id 未被 CHK-HALLUC 检出")
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_RISK)

    def test_fabricated_compliance_clause_id_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_COMPLIANCE]["output"]["compliance_issues"] = [
            {
                "clause_id": "第999条",
                "issue": "编造的合规问题",
                "legal_basis": WHITELISTED,
                "suggestion": "删除",
            }
        ]
        issues = issues_of(payload, "CHK-HALLUC")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_COMPLIANCE)

    def test_fabricated_standard_clause_id_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_COMPARATOR]["output"]["comparisons"][0][
            "standard_clause_id"
        ] = "STD-99"
        issues = issues_of(payload, "CHK-HALLUC")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_COMPARATOR)

    def test_malformed_legal_basis_fails_with_high_severity(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0][
            "legal_basis"
        ] = MALFORMED_BASIS
        issues = issues_of(payload, "CHK-HALLUC")
        self.assertTrue(issues, "编造/格式非法法条未被 CHK-HALLUC 检出")
        self.assertEqual(issues[0]["severity"], "高")
        self.assertIn("格式非法", issues[0]["issue"])
        self.assertIn(issues[0], high_severity_issues(payload))

    def test_out_of_whitelist_legal_basis_is_medium_not_error(self):
        """AC-33：格式合法但白名单外 → severity=中、"待人工复核"、不打回。"""
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0][
            "legal_basis"
        ] = OUT_OF_WHITELIST
        issues = issues_of(payload, "CHK-HALLUC")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["severity"], "中")
        self.assertIn("人工复核", issues[0]["issue"])
        self.assertNotIn(issues[0], high_severity_issues(payload))

    def test_empty_legal_basis_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0]["legal_basis"] = ""
        issues = issues_of(payload, "CHK-HALLUC")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["severity"], "高")

    def test_explicit_human_review_marker_is_accepted(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0][
            "legal_basis"
        ] = "需人工复核"
        self.assertEqual(issues_of(payload, "CHK-HALLUC"), [])


class AbsenceClauseIdTests(unittest.TestCase):
    """裁决 D-2 回归：(a) 非缺席风险用"全文"必须判幻觉；(b) 三类缺席风险用"全文"必须放行。"""

    ABSENCE_TYPES = [
        ("赔偿上限缺失", "高"),
        ("不可抗力缺失", "低"),
        ("争议解决缺失", "低"),
    ]
    NON_ABSENCE_TYPES = [
        ("无限责任", "高"),
        ("管辖不利", "高"),
        ("违约金过高", "中"),
    ]

    def _payload_with(self, risk_type, level):
        payload = clean_payload()
        item = risk_item(risk_type=risk_type, level=level, clause_id="全文")
        if risk_type == "不可抗力缺失":
            item["original_text"] = "本合同未约定不可抗力条款。"
            item["reason"] = "缺少不可抗力条款。"
            item["suggestion"] = "补充不可抗力条款。"
        elif risk_type == "争议解决缺失":
            item["original_text"] = "本合同未约定争议解决方式。"
            item["reason"] = "缺少争议解决条款。"
            item["suggestion"] = "补充争议解决条款，明确管辖机构。"
        elif risk_type == "赔偿上限缺失":
            item["original_text"] = "乙方赔偿甲方全部损失。"
            item["reason"] = "有赔偿约定但无赔偿上限。"
            item["suggestion"] = "约定赔偿总额不超过合同金额。"
        else:
            item["original_text"] = "相关条款文本。"
            item["reason"] = "命中该类风险判据。"
            item["suggestion"] = "调整条款表述。"
        output = payload["agent_outputs"][C.AGENT_RISK]["output"]
        output["risks"] = [item]
        output["risk_summary"] = {
            "high": 1 if level == "高" else 0,
            "medium": 1 if level == "中" else 0,
            "low": 1 if level == "低" else 0,
        }
        payload["agent_outputs"][C.AGENT_REPORTER]["output"]["report_markdown"] += (
            f"\n{risk_type}（{level}）：条款 全文。\n"
        )
        return payload

    def test_full_text_is_not_a_real_clause_id(self):
        """确保"放行"来自 D-2 例外，而不是"全文"恰好是真实条款编号。"""
        clause_ids = {clause["clause_id"] for clause in clean_payload()["clauses"]}
        self.assertNotIn("全文", clause_ids)

    def test_absence_risks_with_full_text_pass(self):
        for risk_type, level in self.ABSENCE_TYPES:
            with self.subTest(risk_type=risk_type):
                payload = self._payload_with(risk_type, level)
                issues = issues_of(payload, "CHK-HALLUC")
                self.assertEqual(issues, [], msg=f"{risk_type} 用“全文”被误判为幻觉：{issues}")

    def test_non_absence_risks_with_full_text_fail(self):
        for risk_type, level in self.NON_ABSENCE_TYPES:
            with self.subTest(risk_type=risk_type):
                payload = self._payload_with(risk_type, level)
                issues = issues_of(payload, "CHK-HALLUC")
                self.assertTrue(issues, f"{risk_type} 用“全文”未被判为幻觉")
                self.assertEqual(issues[0]["severity"], "高")
                self.assertIn("全文", issues[0]["detail"])


class FieldCheckTests(unittest.TestCase):
    """裁决 D-3：missing_fields 只能是 6 个冻结点号路径，且与 null 双向一致。"""

    def _extractor(self, payload):
        return payload["agent_outputs"][C.AGENT_EXTRACTOR]["output"]

    def test_paths_outside_the_frozen_six_are_rejected(self):
        """点号路径是闭集：6 个冻结路径之外的取值（含形似路径）必须判失败。"""
        for illegal in [
            "parties.party_c",
            "parties",
            "missing_fields.amount",
            "performance.period",
            "合同金额",
        ]:
            with self.subTest(value=illegal):
                payload = clean_payload()
                self._extractor(payload)["missing_fields"] = [illegal]
                issues = issues_of(payload, "CHK-FIELD")
                self.assertTrue(issues, f"非法取值 {illegal!r} 未被 CHK-FIELD 检出")

    def test_null_without_registration_fails_for_each_path(self):
        for path in MISSING_PATHS:
            with self.subTest(path=path):
                payload = clean_payload()
                output = self._extractor(payload)
                set_path(output, path, None)
                output["missing_fields"] = []
                issues = issues_of(payload, "CHK-FIELD")
                self.assertTrue(issues, f"{path} 为 null 却未登记，CHK-FIELD 未检出")
                self.assertEqual(issues[0]["severity"], "高")
                self.assertIn(path, issues[0]["detail"])

    def test_registered_without_null_fails_for_each_path(self):
        for path in MISSING_PATHS:
            with self.subTest(path=path):
                payload = clean_payload()
                output = self._extractor(payload)
                set_path(output, path, None)
                output["missing_fields"] = [path]
                self.assertEqual(issues_of(payload, "CHK-FIELD"), [])
                # 有值却仍登记 → 失败
                set_path(output, path, element("已识别值"))
                issues = issues_of(payload, "CHK-FIELD")
                self.assertTrue(issues, f"{path} 已有取值却仍登记，CHK-FIELD 未检出")
                self.assertIn(path, issues[0]["detail"])

    def test_illegal_missing_field_value_fails(self):
        for illegal in ["金额", "合同金额", "party_a", "parties.partyA"]:
            with self.subTest(value=illegal):
                payload = clean_payload()
                self._extractor(payload)["missing_fields"] = [illegal]
                issues = issues_of(payload, "CHK-FIELD")
                self.assertTrue(issues, f"非法取值 {illegal!r} 未被 CHK-FIELD 检出")
                self.assertIn("非法取值", issues[0]["issue"])

    def test_all_six_registered_correctly_passes(self):
        payload = clean_payload()
        output = self._extractor(payload)
        for path in MISSING_PATHS:
            set_path(output, path, None)
        output["missing_fields"] = list(MISSING_PATHS)
        self.assertEqual(issues_of(payload, "CHK-FIELD"), [])

    def test_field_check_skipped_when_extractor_failed(self):
        payload = clean_payload()
        output = self._extractor(payload)
        set_path(output, "amount", None)
        output["missing_fields"] = []
        payload["agent_outputs"][C.AGENT_EXTRACTOR]["status"] = C.STATUS_FAILED
        self.assertEqual(issues_of(payload, "CHK-FIELD"), [])


class ReportCheckTests(unittest.TestCase):
    def _reporter(self, payload):
        return payload["agent_outputs"][C.AGENT_REPORTER]["output"]

    def test_missing_high_severity_section_fails(self):
        for section in ["合同基本信息", "关键要素表", "风险条款列表", "总体审核结论"]:
            with self.subTest(section=section):
                payload = clean_payload()
                output = self._reporter(payload)
                output["sections"] = [s for s in output["sections"] if s != section]
                output["report_markdown"] = output["report_markdown"].replace(
                    f"## {section}", ""
                ).replace(f"# {section}", "")
                issues = issues_of(payload, "CHK-REPORT")
                self.assertTrue(issues, f"缺章节 {section} 未被 CHK-REPORT 检出")
                self.assertEqual(issues[0]["severity"], "高")

    def test_missing_medium_severity_section_fails_with_medium(self):
        for section in ["缺失条款提醒", "合规审查结论"]:
            with self.subTest(section=section):
                payload = clean_payload()
                output = self._reporter(payload)
                output["sections"] = [s for s in output["sections"] if s != section]
                output["report_markdown"] = output["report_markdown"].replace(
                    f"## {section}", ""
                ).replace(f"# {section}", "")
                issues = issues_of(payload, "CHK-REPORT")
                self.assertTrue(issues, f"缺章节 {section} 未被 CHK-REPORT 检出")
                self.assertEqual(issues[0]["severity"], "中")
                self.assertNotIn(issues[0], high_severity_issues(payload))

    def test_sections_metadata_mismatch_is_reported(self):
        payload = clean_payload()
        self._reporter(payload)["sections"] = ["合同基本信息"]
        issues = issues_of(payload, "CHK-REPORT")
        self.assertTrue(issues, "sections 元数据与正文不一致未被检出")

    def test_complete_report_passes(self):
        self.assertEqual(issues_of(clean_payload(), "CHK-REPORT"), [])


class ConsistencyCheckTests(unittest.TestCase):
    def test_risk_summary_count_mismatch_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risk_summary"]["high"] = 99
        issues = issues_of(payload, "CHK-CONSIST")
        self.assertTrue(issues, "risk_summary 计数不符未被 CHK-CONSIST 检出")
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_RISK)

    def test_missing_count_mismatch_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_COMPARATOR]["output"]["missing_count"] = 3
        issues = issues_of(payload, "CHK-CONSIST")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_COMPARATOR)

    def test_deviated_count_mismatch_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_COMPARATOR]["output"]["deviated_count"] = 1
        issues = issues_of(payload, "CHK-CONSIST")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["agent"], C.AGENT_COMPARATOR)

    def test_report_not_covering_high_risk_fails(self):
        payload = clean_payload()
        reporter = payload["agent_outputs"][C.AGENT_REPORTER]["output"]
        reporter["report_markdown"] = reporter["report_markdown"].replace("第8条", "").replace(
            "无限责任", ""
        )
        issues = issues_of(payload, "CHK-CONSIST")
        self.assertTrue(issues, "报告未覆盖高危风险未被 CHK-CONSIST 检出")
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_REPORTER)

    def test_empty_report_markdown_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_REPORTER]["output"]["report_markdown"] = "  "
        self.assertTrue(issues_of(payload, "CHK-CONSIST"))

    def test_consistent_payload_passes(self):
        self.assertEqual(issues_of(clean_payload(), "CHK-CONSIST"), [])


class JsonCheckTests(unittest.TestCase):
    def test_failed_upstream_status_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_COMPLIANCE]["status"] = C.STATUS_FAILED
        issues = issues_of(payload, "CHK-JSON")
        self.assertTrue(issues, "上游 envelope 状态非成功未被 CHK-JSON 检出")
        self.assertEqual(issues[0]["severity"], "高")
        self.assertEqual(issues[0]["agent"], C.AGENT_COMPLIANCE)

    def test_redo_upstream_status_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["status"] = C.STATUS_REDO
        self.assertTrue(issues_of(payload, "CHK-JSON"))

    def test_missing_required_envelope_key_fails(self):
        payload = clean_payload()
        del payload["agent_outputs"][C.AGENT_CLASSIFIER]["warnings"]
        issues = issues_of(payload, "CHK-JSON")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["agent"], C.AGENT_CLASSIFIER)

    def test_non_dict_envelope_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_CLASSIFIER] = "不是 JSON 对象"
        issues = issues_of(payload, "CHK-JSON")
        self.assertTrue(issues)
        self.assertEqual(issues[0]["agent"], C.AGENT_CLASSIFIER)

    def test_invalid_output_schema_fails(self):
        payload = clean_payload()
        payload["agent_outputs"][C.AGENT_RISK]["output"]["risks"][0]["level"] = "极高"
        self.assertTrue(issues_of(payload, "CHK-JSON"))

    def test_clean_payload_passes_json_check(self):
        self.assertEqual(issues_of(clean_payload(), "CHK-JSON"), [])


if __name__ == "__main__":
    unittest.main()
