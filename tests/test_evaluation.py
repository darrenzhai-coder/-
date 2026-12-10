"""tests/test_evaluation.py —— 评测口径（AC-38 / AC-39 / AC-40 的可信度基础）。

对应 docs/接口契约.md §10.4。
重点断言三条冻结口径：
(a) 金标 null 字段不计入 F1 分母；
(b) 风险按 (risk_type, clause_id) 匹配；
(c) 既非 must_detect 又非 must_not_detect 的预测记 unlabeled 且不计 FP。
"""

from __future__ import annotations

import unittest

try:
    from contract_review.evaluation import (
        check_thresholds,
        evaluate,
        metrics_markdown,
    )

    HAS_EVALUATION = True
except ImportError:
    HAS_EVALUATION = False

SKIP_REASON = "contract_review.evaluation 未就绪（eval-dev 交付后自动启用）"

SIX_SECTIONS = [
    "合同基本信息",
    "关键要素表",
    "风险条款列表",
    "缺失条款提醒",
    "合规审查结论",
    "总体审核结论",
]

ELEMENT_FIELDS = [
    "party_a",
    "party_b",
    "sign_date",
    "amount",
    "performance_period",
    "dispute_resolution",
]


def sample(name="sample_x.txt", contract_type="采购合同", elements=None, risks=None, sections=None):
    item = {"filename": name}
    if contract_type is not None:
        item["contract_type"] = contract_type
    if elements is not None:
        item["elements"] = elements
    if risks is not None:
        item["risks"] = risks
    if sections is not None:
        item["sections"] = sections
    return item


def gold_entry(contract_type="采购合同", fields=None, must_detect=None, must_not_detect=None):
    return {
        "contract_type": contract_type,
        "fields": fields or {},
        "must_detect": must_detect or [],
        "must_not_detect": must_not_detect or [],
    }


def run_eval(samples, gold, mode="offline", prompt_versions=None):
    return evaluate(samples, gold, prompt_versions or {"风险识别与分级Agent": "v1.1"}, mode)


@unittest.skipUnless(HAS_EVALUATION, SKIP_REASON)
class MetricsStructureTests(unittest.TestCase):
    def test_metrics_structure_matches_contract(self):
        metrics = run_eval([sample()], {"sample_x.txt": gold_entry()})
        for key in ("generated_at", "mode", "prompt_versions", "classification", "elements",
                    "risks", "report", "thresholds", "pass"):
            with self.subTest(key=key):
                self.assertIn(key, metrics)
        for key in ("correct", "total", "accuracy", "per_sample"):
            self.assertIn(key, metrics["classification"])
        for key in ("micro", "macro", "per_field"):
            self.assertIn(key, metrics["elements"])
        for key in ("tp", "fp", "fn", "precision", "recall", "f1"):
            self.assertIn(key, metrics["elements"]["micro"])
        # 契约 §10.4：macro 只冻结 precision/recall/f1 三个键
        for key in ("precision", "recall", "f1"):
            self.assertIn(key, metrics["elements"]["macro"])
        for key in ("tp", "fp", "fn", "unlabeled", "recall", "precision", "f1",
                    "per_type", "per_sample"):
            self.assertIn(key, metrics["risks"])
        for key in ("samples_all_sections", "samples"):
            self.assertIn(key, metrics["report"])

    def test_mode_and_prompt_versions_are_echoed(self):
        versions = {"风险识别与分级Agent": "v1.1"}
        metrics = run_eval([sample()], {"sample_x.txt": gold_entry()}, mode="online",
                           prompt_versions=versions)
        self.assertEqual(metrics["mode"], "online")
        self.assertEqual(metrics["prompt_versions"], versions)

    def test_thresholds_are_frozen(self):
        metrics = run_eval([sample()], {"sample_x.txt": gold_entry()})
        self.assertEqual(
            metrics["thresholds"],
            {
                "classification_accuracy": 0.85,
                "elements_f1": 0.80,
                "risks_recall": 0.75,
                "risks_precision": 0.75,
            },
        )

    def test_check_thresholds_returns_three_flags(self):
        metrics = run_eval([sample()], {"sample_x.txt": gold_entry()})
        result = check_thresholds(metrics)
        for key in ("classification", "elements", "risks"):
            with self.subTest(key=key):
                self.assertIn(key, result)
                self.assertIsInstance(result[key], bool)

    def test_metrics_markdown_is_text(self):
        metrics = run_eval([sample()], {"sample_x.txt": gold_entry()})
        markdown = metrics_markdown(metrics)
        self.assertIsInstance(markdown, str)
        self.assertTrue(markdown.strip())
        keywords = ("准确率", "accuracy", "召回", "recall", "F1", "f1", "精准", "precision")
        self.assertTrue(
            any(keyword in markdown for keyword in keywords),
            f"指标报告未包含任何可识别的指标名：{markdown[:200]!r}",
        )


@unittest.skipUnless(HAS_EVALUATION, SKIP_REASON)
class ClassificationMetricTests(unittest.TestCase):
    def test_accuracy_is_correct_over_total(self):
        samples = [
            sample("a.txt", contract_type="采购合同"),
            sample("b.txt", contract_type="保密协议"),
        ]
        gold = {
            "a.txt": gold_entry(contract_type="采购合同"),
            "b.txt": gold_entry(contract_type="劳动合同"),
        }
        metrics = run_eval(samples, gold)
        self.assertEqual(metrics["classification"]["total"], 2)
        self.assertEqual(metrics["classification"]["correct"], 1)
        self.assertAlmostEqual(metrics["classification"]["accuracy"], 0.5)

    def test_wrong_prediction_is_not_counted_as_correct(self):
        metrics = run_eval(
            [sample(contract_type="劳动合同")],
            {"sample_x.txt": gold_entry(contract_type="采购合同")},
        )
        self.assertEqual(metrics["classification"]["correct"], 0)
        self.assertEqual(metrics["classification"]["accuracy"], 0.0)


@unittest.skipUnless(HAS_EVALUATION, SKIP_REASON)
class ElementMetricTests(unittest.TestCase):
    """口径 (a)：金标 null 字段不计入 F1 分母。"""

    def test_gold_null_fields_are_excluded_from_denominator(self):
        fields = {field: None for field in ELEMENT_FIELDS}
        fields["party_a"] = "甲公司"
        gold = {"sample_x.txt": gold_entry(fields=fields)}
        elements = {
            "parties": {"party_a": {"value": "甲公司"}, "party_b": {"value": "乙公司"}},
            "sign_date": {"value": "2026-01-01"},
            "amount": {"value": "人民币100万元"},
            "performance_period": {"value": "一年"},
            "dispute_resolution": {"value": "诉讼"},
        }
        metrics = run_eval([sample(elements=elements)], gold)
        micro = metrics["elements"]["micro"]
        self.assertEqual(micro["tp"], 1)
        self.assertEqual(micro["fn"], 0)
        self.assertEqual(
            micro["fp"], 0, "金标为 null 的字段不得计入 FP（不惩罚金标未覆盖项）"
        )
        self.assertAlmostEqual(micro["f1"], 1.0)

    def test_uncovered_field_has_zero_denominator(self):
        gold = {"sample_x.txt": gold_entry(fields={"party_a": "甲公司"})}
        metrics = run_eval([sample(elements={})], gold)
        for field in ELEMENT_FIELDS:
            if field == "party_a":
                continue
            with self.subTest(field=field):
                counts = metrics["elements"]["per_field"][field]
                self.assertEqual(counts["tp"] + counts["fp"] + counts["fn"], 0)

    def test_missing_prediction_is_false_negative(self):
        gold = {"sample_x.txt": gold_entry(fields={"party_a": "甲公司"})}
        metrics = run_eval([sample(elements={"parties": {"party_a": None}})], gold)
        micro = metrics["elements"]["micro"]
        self.assertEqual(micro["tp"], 0)
        self.assertEqual(micro["fn"], 1)
        self.assertEqual(micro["recall"], 0.0)

    def test_normalized_containment_is_a_hit(self):
        gold = {"sample_x.txt": gold_entry(fields={"sign_date": "2026-01-01"})}
        metrics = run_eval(
            [sample(elements={"sign_date": {"value": "2026-01-01（签订）"}})], gold
        )
        self.assertEqual(metrics["elements"]["micro"]["tp"], 1)

    def test_unrelated_value_is_false_negative(self):
        gold = {"sample_x.txt": gold_entry(fields={"party_a": "甲公司"})}
        metrics = run_eval([sample(elements={"parties": {"party_a": {"value": "乙公司"}}})], gold)
        self.assertEqual(metrics["elements"]["micro"]["tp"], 0)
        self.assertEqual(metrics["elements"]["micro"]["fn"], 1)


@unittest.skipUnless(HAS_EVALUATION, SKIP_REASON)
class RiskMetricTests(unittest.TestCase):
    """口径 (b)(c)：按 (risk_type, clause_id) 匹配；unlabeled 不计 FP。"""

    def test_exact_type_and_clause_match_is_tp(self):
        gold = {
            "sample_x.txt": gold_entry(
                must_detect=[{"risk_type": "无限责任", "clause_id": "第8条"}]
            )
        }
        risks = [{"risk_type": "无限责任", "clause_id": "第8条", "level": "高"}]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["tp"], 1)
        self.assertEqual(metrics["risks"]["fn"], 0)
        self.assertEqual(metrics["risks"]["fp"], 0)
        self.assertEqual(metrics["risks"]["unlabeled"], 0)

    def test_same_type_wrong_clause_is_not_a_match(self):
        gold = {
            "sample_x.txt": gold_entry(
                must_detect=[{"risk_type": "无限责任", "clause_id": "第8条"}]
            )
        }
        risks = [{"risk_type": "无限责任", "clause_id": "第9条"}]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["tp"], 0, "clause_id 不同不应判为命中")
        self.assertEqual(metrics["risks"]["fn"], 1)
        self.assertEqual(metrics["risks"]["fp"], 0)
        self.assertEqual(metrics["risks"]["unlabeled"], 1)

    def test_prediction_outside_gold_and_must_not_is_unlabeled_not_fp(self):
        gold = {"sample_x.txt": gold_entry(must_detect=[], must_not_detect=[])}
        risks = [{"risk_type": "自动续约", "clause_id": "第3条"}]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["fp"], 0, "金标未穷尽不得计 FP")
        self.assertEqual(metrics["risks"]["unlabeled"], 1)
        self.assertEqual(metrics["risks"]["precision"], 0.0)

    def test_prediction_in_must_not_detect_is_false_positive(self):
        gold = {"sample_x.txt": gold_entry(must_detect=[], must_not_detect=["管辖不利"])}
        risks = [{"risk_type": "管辖不利", "clause_id": "第9条"}]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["fp"], 1)
        self.assertEqual(metrics["risks"]["unlabeled"], 0)

    def test_must_not_detect_only_blocks_listed_types(self):
        gold = {"sample_x.txt": gold_entry(must_detect=[], must_not_detect=["管辖不利"])}
        risks = [{"risk_type": "自动续约", "clause_id": "第3条"}]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["fp"], 0)
        self.assertEqual(metrics["risks"]["unlabeled"], 1)

    def test_duplicate_prediction_counts_once(self):
        gold = {
            "sample_x.txt": gold_entry(
                must_detect=[{"risk_type": "无限责任", "clause_id": "第8条"}]
            )
        }
        risks = [
            {"risk_type": "无限责任", "clause_id": "第8条"},
            {"risk_type": "无限责任", "clause_id": "第8条"},
        ]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["tp"], 1, "同一 (类型, 条款) 重复预测只计 1")
        self.assertEqual(metrics["risks"]["fp"], 0)
        self.assertEqual(metrics["risks"]["unlabeled"], 0)

    def test_missing_gold_risk_is_false_negative(self):
        gold = {
            "sample_x.txt": gold_entry(
                must_detect=[{"risk_type": "无限责任", "clause_id": "第8条"}]
            )
        }
        metrics = run_eval([sample(risks=[])], gold)
        self.assertEqual(metrics["risks"]["fn"], 1)
        self.assertEqual(metrics["risks"]["tp"], 0)

    def test_recall_and_precision_formulas(self):
        gold = {
            "sample_x.txt": gold_entry(
                must_detect=[
                    {"risk_type": "无限责任", "clause_id": "第8条"},
                    {"risk_type": "管辖不利", "clause_id": "第9条"},
                ],
                must_not_detect=["自动续约"],
            )
        }
        risks = [
            {"risk_type": "无限责任", "clause_id": "第8条"},
            {"risk_type": "自动续约", "clause_id": "第3条"},
            {"risk_type": "保密义务过宽", "clause_id": "第4条"},
        ]
        metrics = run_eval([sample(risks=risks)], gold)
        self.assertEqual(metrics["risks"]["tp"], 1)
        self.assertEqual(metrics["risks"]["fn"], 1)
        self.assertEqual(metrics["risks"]["fp"], 1)
        self.assertEqual(metrics["risks"]["unlabeled"], 1)
        self.assertAlmostEqual(metrics["risks"]["recall"], 0.5)
        self.assertAlmostEqual(metrics["risks"]["precision"], 0.5)


@unittest.skipUnless(HAS_EVALUATION, SKIP_REASON)
class ReportMetricTests(unittest.TestCase):
    def test_all_sections_counts_as_complete(self):
        metrics = run_eval([sample(sections=list(SIX_SECTIONS))],
                           {"sample_x.txt": gold_entry()})
        self.assertEqual(metrics["report"]["samples"], 1)
        self.assertEqual(metrics["report"]["samples_all_sections"], 1)

    def test_missing_section_is_incomplete(self):
        metrics = run_eval(
            [sample(sections=SIX_SECTIONS[:-1])], {"sample_x.txt": gold_entry()}
        )
        self.assertEqual(metrics["report"]["samples_all_sections"], 0)

    def test_report_markdown_is_accepted(self):
        sample_item = sample()
        sample_item["report"] = {"report_markdown": "\n".join(SIX_SECTIONS)}
        metrics = run_eval([sample_item], {"sample_x.txt": gold_entry()})
        self.assertEqual(metrics["report"]["samples_all_sections"], 1)


@unittest.skipUnless(HAS_EVALUATION, SKIP_REASON)
class PassFlagTests(unittest.TestCase):
    def test_perfect_run_passes_all_thresholds(self):
        gold = {
            "sample_x.txt": gold_entry(
                fields={"party_a": "甲公司"},
                must_detect=[{"risk_type": "无限责任", "clause_id": "第8条"}],
            )
        }
        elements = {"parties": {"party_a": {"value": "甲公司"}}}
        risks = [{"risk_type": "无限责任", "clause_id": "第8条"}]
        metrics = run_eval(
            [sample(elements=elements, risks=risks, sections=list(SIX_SECTIONS))], gold
        )
        self.assertEqual(metrics["pass"], {"classification": True, "elements": True, "risks": True})

    def test_empty_run_fails_thresholds(self):
        metrics = run_eval([sample(contract_type="劳动合同", risks=[])],
                           {"sample_x.txt": gold_entry()})
        self.assertFalse(metrics["pass"]["classification"])

    def test_split_gold_form_is_accepted(self):
        samples = [sample(contract_type="采购合同", risks=[], elements={})]
        merged = {"sample_x.txt": gold_entry(contract_type="采购合同")}
        split = {"risks": {"sample_x.txt": gold_entry(contract_type="采购合同")},
                 "elements": {"sample_x.txt": {"contract_type": "采购合同", "fields": {}}}}
        from_merged = run_eval(samples, merged)
        from_split = run_eval(samples, split)
        self.assertEqual(
            from_merged["classification"]["accuracy"], from_split["classification"]["accuracy"]
        )
        self.assertEqual(
            from_merged["risks"]["fn"], from_split["risks"]["fn"]
        )


if __name__ == "__main__":
    unittest.main()
