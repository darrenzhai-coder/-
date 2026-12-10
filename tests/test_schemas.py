"""tests/test_schemas.py —— envelope 六字段、枚举、required 键、validate_envelope 正反例。

对应 docs/接口契约.md §2 / §3.1 / §7（AC-3 / AC-4 / AC-5 / AC-6）。
只断言可观察行为：Schema 的 required/enum 声明，以及 validate_envelope 的返回列表。
"""

from __future__ import annotations

import copy
import unittest

from contract_review import constants as C
from contract_review.schemas import (
    ENVELOPE_BASE,
    OUTPUT_SCHEMAS,
    empty_envelope,
    envelope_schema,
    validate_envelope,
)

# 契约 §3.1：envelope 必含六字段
ENVELOPE_FIELDS = ("agent_name", "status", "confidence", "output", "errors", "warnings")

# 每个 Agent 的最小合法 output（正例）。键必须覆盖 constants.ALL_AGENTS。
VALID_OUTPUTS = {
    C.AGENT_PARSER: {
        "clauses": [
            {
                "clause_id": "第1条",
                "title": "标的",
                "content": "甲方向乙方采购服务器一台。",
                "position": "1",
                "cross_references": [],
            }
        ],
        "definitions": {},
        "parse_issues": [],
    },
    C.AGENT_OCR: {
        "cleaned_text": "采购合同 第1条 标的",
        "seals": [],
        "signatures": [],
        "dates": [],
    },
    C.AGENT_CLASSIFIER: {
        "contract_type": "采购合同",
        "candidates": ["采购合同"],
        "evidence": ["标题含“采购”"],
        "uncertain": False,
    },
    C.AGENT_EXTRACTOR: {
        "parties": {"party_a": None, "party_b": None},
        "sign_date": None,
        "amount": None,
        "performance_period": None,
        "dispute_resolution": None,
        "missing_fields": [
            "parties.party_a",
            "parties.party_b",
            "sign_date",
            "amount",
            "performance_period",
            "dispute_resolution",
        ],
    },
    C.AGENT_RISK: {"risks": [], "risk_summary": {"high": 0, "medium": 0, "low": 0}},
    C.AGENT_COMPARATOR: {"comparisons": [], "missing_count": 0, "deviated_count": 0},
    C.AGENT_COMPLIANCE: {
        "compliance_issues": [],
        "overall_compliance": "符合",
        "risk_alert": "无",
    },
    C.AGENT_REPORTER: {
        "report_markdown": "# 合同基本信息\n",
        "report_html": "<h1>合同基本信息</h1>",
        "sections": ["合同基本信息"],
    },
    C.AGENT_VALIDATOR: {
        "pass": True,
        "issues": [],
        "next_action": "DONE",
        "deterministic_checks": [
            {"check_id": "CHK-JSON", "name": "JSON 与 envelope 合法性", "passed": True, "detail": "通过"}
        ],
    },
    C.AGENT_REVISER: {
        "clause_id": None,
        "original_text": None,
        "modified_text": None,
        "reason": "按用户指令调整赔偿上限",
        "conflicts": [],
        "version": 1,
        "need_clarification": False,
    },
    C.AGENT_FEEDBACK: {
        "feedback_summary": {"total": 0, "correct": 0, "wrong": 0},
        "error_patterns": [],
        "rule_updates": [],
        "need_human_review": False,
    },
}


def make_envelope(agent_name: str, output=None, **overrides):
    envelope = {
        "agent_name": agent_name,
        "prompt_version": "v1.1",
        "status": C.STATUS_OK,
        "confidence": 0.9,
        "output": copy.deepcopy(output if output is not None else VALID_OUTPUTS[agent_name]),
        "errors": [],
        "warnings": [],
    }
    envelope.update(overrides)
    return envelope


class EnvelopeDeclarationTests(unittest.TestCase):
    """六字段 / 枚举 / 常量对齐（不依赖任何实现分支）。"""

    def test_every_agent_has_output_schema(self):
        for agent in C.ALL_AGENTS:
            with self.subTest(agent=agent):
                self.assertIn(agent, OUTPUT_SCHEMAS)

    def test_required_is_exactly_the_six_fields(self):
        for agent in C.ALL_AGENTS:
            with self.subTest(agent=agent):
                schema = envelope_schema(agent)
                self.assertEqual(set(schema["required"]), set(ENVELOPE_FIELDS))

    def test_envelope_base_required_is_exactly_the_six_fields(self):
        self.assertEqual(set(ENVELOPE_BASE["required"]), set(ENVELOPE_FIELDS))

    def test_status_enum_matches_constants(self):
        for agent in C.ALL_AGENTS:
            with self.subTest(agent=agent):
                schema = envelope_schema(agent)
                self.assertEqual(list(schema["properties"]["status"]["enum"]), list(C.STATUS_ENUM))

    def test_agent_name_is_constrained_to_the_agent(self):
        for agent in C.ALL_AGENTS:
            with self.subTest(agent=agent):
                schema = envelope_schema(agent)
                self.assertEqual(schema["properties"]["agent_name"].get("const"), agent)

    def test_confidence_is_bounded_0_1(self):
        schema = envelope_schema(C.AGENT_RISK)
        prop = schema["properties"]["confidence"]
        self.assertEqual(prop["minimum"], 0.0)
        self.assertEqual(prop["maximum"], 1.0)

    def test_errors_and_warnings_are_arrays(self):
        schema = envelope_schema(C.AGENT_RISK)
        self.assertEqual(schema["properties"]["errors"]["type"], "array")
        self.assertEqual(schema["properties"]["warnings"]["type"], "array")

    def test_envelope_schema_unknown_agent_raises_keyerror(self):
        with self.assertRaises(KeyError):
            envelope_schema("不存在的Agent")

    def test_valid_outputs_fixture_covers_all_agents(self):
        """测试夹具自身的一致性：每个 Agent 都要有正例。"""
        self.assertEqual(set(VALID_OUTPUTS), set(C.ALL_AGENTS))


class ValidateEnvelopePositiveTests(unittest.TestCase):
    def test_positive_envelope_for_every_agent(self):
        for agent in C.ALL_AGENTS:
            with self.subTest(agent=agent):
                errors = validate_envelope(agent, make_envelope(agent))
                self.assertEqual(errors, [], msg=f"{agent}: {errors}")

    def test_returns_list_of_strings(self):
        errors = validate_envelope(C.AGENT_RISK, make_envelope(C.AGENT_RISK))
        self.assertIsInstance(errors, list)
        self.assertTrue(all(isinstance(item, str) for item in errors))

    def test_null_values_are_allowed_when_keys_present(self):
        """裁决/契约：required 键必须存在，但值可为 null。"""
        envelope = make_envelope(C.AGENT_EXTRACTOR)
        self.assertEqual(validate_envelope(C.AGENT_EXTRACTOR, envelope), [])

    def test_empty_arrays_and_objects_are_allowed(self):
        envelope = make_envelope(C.AGENT_RISK)
        envelope["errors"] = []
        envelope["warnings"] = []
        self.assertEqual(validate_envelope(C.AGENT_RISK, envelope), [])

    def test_message_arrays_accept_structured_items(self):
        envelope = make_envelope(C.AGENT_RISK)
        envelope["errors"] = [{"code": "E1", "message": "上游失败"}]
        envelope["warnings"] = ["降级继续"]
        self.assertEqual(validate_envelope(C.AGENT_RISK, envelope), [])

    def test_empty_envelope_has_six_fields_and_failed_status(self):
        envelope = empty_envelope(C.AGENT_PARSER, "v1.1")
        self.assertEqual(set(ENVELOPE_FIELDS) - set(envelope), set())
        self.assertEqual(envelope["status"], C.STATUS_FAILED)
        self.assertEqual(envelope["agent_name"], C.AGENT_PARSER)
        self.assertEqual(envelope["prompt_version"], "v1.1")


class ValidateEnvelopeNegativeTests(unittest.TestCase):
    def _errors(self, agent, envelope):
        errors = validate_envelope(agent, envelope)
        self.assertNotEqual(errors, [], msg="期望校验失败，但返回了空错误列表")
        return errors

    def test_each_missing_required_key_is_rejected(self):
        for field in ENVELOPE_FIELDS:
            with self.subTest(missing=field):
                envelope = make_envelope(C.AGENT_RISK)
                del envelope[field]
                self._errors(C.AGENT_RISK, envelope)

    def test_unknown_status_rejected(self):
        envelope = make_envelope(C.AGENT_RISK, status="已完成")
        self._errors(C.AGENT_RISK, envelope)

    def test_confidence_above_one_rejected(self):
        envelope = make_envelope(C.AGENT_RISK, confidence=1.5)
        self._errors(C.AGENT_RISK, envelope)

    def test_confidence_below_zero_rejected(self):
        envelope = make_envelope(C.AGENT_RISK, confidence=-0.1)
        self._errors(C.AGENT_RISK, envelope)

    def test_output_must_be_object(self):
        envelope = make_envelope(C.AGENT_RISK, output=[])
        self._errors(C.AGENT_RISK, envelope)

    def test_error_items_must_be_string_or_object(self):
        envelope = make_envelope(C.AGENT_RISK, errors=[123])
        self._errors(C.AGENT_RISK, envelope)

    def test_agent_name_mismatch_rejected(self):
        envelope = make_envelope(C.AGENT_RISK)
        envelope["agent_name"] = C.AGENT_REPORTER
        self._errors(C.AGENT_RISK, envelope)

    def test_missing_output_key_inside_output_rejected(self):
        envelope = make_envelope(C.AGENT_RISK, output={"risks": []})
        self._errors(C.AGENT_RISK, envelope)

    def test_unknown_risk_level_rejected(self):
        output = {
            "risks": [
                {
                    "clause_id": "第1条",
                    "original_text": "乙方承担无限赔偿责任。",
                    "risk_type": "无限责任",
                    "level": "极高",
                    "reason": "涉及无限责任",
                    "legal_basis": "《民法典》第584条",
                    "suggestion": "设置赔偿上限",
                    "confidence": 0.8,
                }
            ],
            "risk_summary": {"high": 1, "medium": 0, "low": 0},
        }
        self._errors(C.AGENT_RISK, make_envelope(C.AGENT_RISK, output=output))

    def test_unknown_risk_type_rejected(self):
        output = {
            "risks": [
                {
                    "clause_id": "第1条",
                    "original_text": "文本",
                    "risk_type": "宇宙风险",
                    "level": "高",
                    "reason": "理由",
                    "legal_basis": "《民法典》第584条",
                    "suggestion": "建议",
                    "confidence": 0.8,
                }
            ],
            "risk_summary": {"high": 1, "medium": 0, "low": 0},
        }
        self._errors(C.AGENT_RISK, make_envelope(C.AGENT_RISK, output=output))

    def test_unknown_contract_type_rejected(self):
        output = {
            "contract_type": "星际合同",
            "candidates": [],
            "evidence": [],
            "uncertain": False,
        }
        self._errors(C.AGENT_CLASSIFIER, make_envelope(C.AGENT_CLASSIFIER, output=output))

    def test_unknown_comparison_status_rejected(self):
        output = {
            "comparisons": [
                {
                    "standard_clause_id": "STD-01",
                    "name": "争议解决",
                    "status": "差不多",
                    "contract_clause": "第1条",
                    "legal_basis": None,
                    "suggestion": None,
                    "confidence": 0.5,
                }
            ],
            "missing_count": 0,
            "deviated_count": 0,
        }
        self._errors(C.AGENT_COMPARATOR, make_envelope(C.AGENT_COMPARATOR, output=output))

    def test_empty_clause_list_rejected_by_min_items(self):
        output = {"clauses": [], "definitions": {}, "parse_issues": []}
        self._errors(C.AGENT_PARSER, make_envelope(C.AGENT_PARSER, output=output))

    def test_reviser_version_must_be_positive_integer(self):
        output = dict(VALID_OUTPUTS[C.AGENT_REVISER])
        output["version"] = 0
        self._errors(C.AGENT_REVISER, make_envelope(C.AGENT_REVISER, output=output))

    def test_feedback_summary_requires_three_counts(self):
        output = {
            "feedback_summary": {"total": 3},
            "error_patterns": [],
            "rule_updates": [],
            "need_human_review": False,
        }
        self._errors(C.AGENT_FEEDBACK, make_envelope(C.AGENT_FEEDBACK, output=output))

    def test_feedback_error_type_enum_rejected(self):
        output = {
            "feedback_summary": {"total": 1, "correct": 0, "wrong": 1},
            "error_patterns": [
                {
                    "risk_type": "无限责任",
                    "issue": "判错了",
                    "suggestion": "重判",
                    "confidence": 0.5,
                }
            ],
            "rule_updates": [],
            "need_human_review": True,
        }
        self._errors(C.AGENT_FEEDBACK, make_envelope(C.AGENT_FEEDBACK, output=output))

    def test_validator_issue_severity_enum_rejected(self):
        output = {
            "pass": False,
            "issues": [
                {
                    "agent": C.AGENT_RISK,
                    "issue": "等级错误",
                    "suggestion": "改等级",
                    "severity": "紧急",
                    "check_id": "CHK-LEVEL",
                }
            ],
            "next_action": "重做",
            "deterministic_checks": [],
        }
        self._errors(C.AGENT_VALIDATOR, make_envelope(C.AGENT_VALIDATOR, output=output))

    def test_negative_examples_report_multiple_defects(self):
        envelope = make_envelope(C.AGENT_RISK, status="未知状态", confidence=2.0)
        errors = self._errors(C.AGENT_RISK, envelope)
        self.assertGreaterEqual(len(errors), 2)


if __name__ == "__main__":
    unittest.main()
