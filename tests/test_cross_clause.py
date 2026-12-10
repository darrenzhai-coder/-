"""tests/test_cross_clause.py —— 4 类跨条款冲突检测各至少一例。

对应 docs/接口契约.md §10.5。
(a) 赔偿责任矛盾（无限责任 vs 赔偿上限）
(b) 争议解决冲突（诉讼 vs 仲裁并存）
(c) 期限矛盾（自动续约 vs 固定期限）
(d) 保密与知识产权归属冲突（保密期限 vs 成果归属）
冲突须给法条与建议。
"""

from __future__ import annotations

import unittest

from contract_review import constants as C
from contract_review import legal_basis as LB

try:
    from contract_review.cross_clause import analyze

    HAS_CROSS_CLAUSE = True
except ImportError:
    HAS_CROSS_CLAUSE = False

SKIP_REASON = "contract_review.cross_clause 未就绪（eval-dev 交付后自动启用）"

EDGE_KINDS = {"reference", "risk_conflict"}


def clause(clause_id, title, content):
    return {
        "clause_id": clause_id,
        "title": title,
        "content": content,
        "position": clause_id,
        "cross_references": [],
    }


def risk(clause_id, risk_type, level):
    return {
        "clause_id": clause_id,
        "original_text": "",
        "risk_type": risk_type,
        "level": level,
        "reason": "",
        "legal_basis": "",
        "suggestion": "",
        "confidence": 0.9,
    }


def conflict_text(conflict):
    return " ".join(
        str(conflict.get(key, "")) for key in ("type", "description", "suggestion", "reason")
    )


def clauses_of(conflict):
    return {str(item) for item in (conflict.get("clauses") or [])}


def find_conflict(result, clause_ids, keywords=()):
    for conflict in result.get("conflicts", []):
        ids = clauses_of(conflict)
        if not set(clause_ids).issubset(ids):
            continue
        if keywords and not any(keyword in conflict_text(conflict) for keyword in keywords):
            continue
        return conflict
    return None


@unittest.skipUnless(HAS_CROSS_CLAUSE, SKIP_REASON)
class CrossClauseStructureTests(unittest.TestCase):
    def test_result_structure_is_frozen(self):
        result = analyze([], [], [])
        for key in ("nodes", "edges", "conflicts", "summary"):
            with self.subTest(key=key):
                self.assertIn(key, result)
        self.assertIsInstance(result["nodes"], list)
        self.assertIsInstance(result["edges"], list)
        self.assertIsInstance(result["conflicts"], list)
        for key in ("node_count", "edge_count", "conflict_count"):
            self.assertIn(key, result["summary"])

    def test_summary_counts_match_lists(self):
        result = analyze(*clean_case())
        summary = result["summary"]
        self.assertEqual(summary["node_count"], len(result["nodes"]))
        self.assertEqual(summary["edge_count"], len(result["edges"]))
        self.assertEqual(summary["conflict_count"], len(result["conflicts"]))

    def test_node_shape(self):
        result = analyze(*clean_case())
        self.assertTrue(result["nodes"])
        for node in result["nodes"]:
            with self.subTest(node=node):
                self.assertIn("id", node)
                self.assertIn("label", node)
                self.assertIn("risk_level", node)
                self.assertIn("risk_types", node)
                self.assertIsInstance(node["risk_types"], list)
                self.assertIn(node["risk_level"], list(C.RISK_LEVELS) + [None])

    def test_edge_shape(self):
        clauses = [
            clause("第1条", "定义", "本合同中“交付”指第3条约定的交付行为。"),
            clause("第3条", "交付", "乙方应于 2026 年 6 月 30 日前完成交付。"),
        ]
        result = analyze(clauses, [], [])
        for edge in result["edges"]:
            with self.subTest(edge=edge):
                self.assertIn("source", edge)
                self.assertIn("target", edge)
                self.assertIn("kind", edge)
                self.assertIn(edge["kind"], EDGE_KINDS)
                self.assertIn("reason", edge)

    def test_conflict_shape_includes_legal_basis_and_suggestion(self):
        clauses = [
            clause("第8条", "违约责任", "乙方应承担无限赔偿责任，赔偿甲方全部损失。"),
            clause("第12条", "赔偿限额", "乙方承担的赔偿总额不超过合同金额的20%。"),
        ]
        result = analyze(clauses, [risk("第8条", "无限责任", "高")], [])
        self.assertTrue(result["conflicts"], "构造的冲突样例未检出任何冲突")
        for conflict in result["conflicts"]:
            with self.subTest(conflict=conflict.get("type")):
                self.assertIn("clauses", conflict)
                self.assertIn("type", conflict)
                self.assertIn("description", conflict)
                self.assertIn("severity", conflict)
                self.assertIn("legal_basis", conflict)
                self.assertIn("suggestion", conflict)
                self.assertIn(conflict["severity"], C.RISK_LEVELS)
                self.assertTrue(str(conflict["suggestion"]).strip(), "冲突必须给出修改建议")
                self.assertTrue(
                    LB.format_ok(conflict["legal_basis"]),
                    f"冲突法条格式非法：{conflict['legal_basis']!r}",
                )


def clean_case():
    """无冲突的干净条款集：不应产生误报。"""
    clauses = [
        clause("第1条", "标的", "甲方向乙方采购机架式服务器 10 台。"),
        clause("第2条", "金额", "合同总金额为人民币壹佰万元整，乙方赔偿总额不超过合同金额的20%。"),
        clause("第6条", "争议解决", "因本合同引起的争议，提交甲方所在地人民法院诉讼解决。"),
        clause("第8条", "期限", "本合同期限自 2026-01-01 起至 2026-12-31 止，为固定期限。"),
    ]
    risks = [risk("第2条", "赔偿上限缺失", "低")]
    comparisons = []
    return clauses, risks, comparisons


@unittest.skipUnless(HAS_CROSS_CLAUSE, SKIP_REASON)
class ConflictDetectionTests(unittest.TestCase):
    def test_clean_case_has_no_conflicts(self):
        result = analyze(*clean_case())
        self.assertEqual(
            result["conflicts"], [], msg=f"干净条款集误报冲突：{result['conflicts']}"
        )

    def test_liability_cap_conflict(self):
        """(a) 无限责任 vs 赔偿上限。"""
        clauses = [
            clause("第8条", "违约责任", "乙方应承担无限赔偿责任，赔偿甲方全部损失。"),
            clause("第12条", "赔偿限额", "乙方承担的赔偿总额不超过合同金额的20%。"),
        ]
        risks = [risk("第8条", "无限责任", "高")]
        result = analyze(clauses, risks, [])
        conflict = find_conflict(result, ["第8条", "第12条"]) or find_conflict(
            result, ["第8条", "第12条"], keywords=("赔偿", "上限")
        )
        self.assertIsNotNone(conflict, f"未检出赔偿责任矛盾：{result['conflicts']}")
        # 契约 §10.5 的类目名为"赔偿责任矛盾"，JSON 示例写作"赔偿上限矛盾"，两者都接受
        self.assertIn(
            conflict["type"], {"赔偿责任矛盾", "赔偿上限矛盾"}, msg=str(conflict)
        )
        self.assertIn("赔偿", conflict_text(conflict))
        self.assertEqual(conflict["severity"], "高")

    def test_dispute_resolution_conflict(self):
        """(b) 诉讼 vs 仲裁并存。"""
        clauses = [
            clause("第6条", "争议解决", "因本合同引起的争议，提交甲方所在地人民法院诉讼解决。"),
            clause("第7条", "争议解决", "因本合同引起的争议，提交上海仲裁委员会仲裁解决。"),
        ]
        result = analyze(clauses, [], [])
        conflict = find_conflict(result, ["第6条", "第7条"], keywords=("争议", "仲裁", "诉讼"))
        self.assertIsNotNone(conflict, f"未检出争议解决冲突：{result['conflicts']}")

    def test_term_conflict(self):
        """(c) 自动续约 vs 固定期限。"""
        clauses = [
            clause("第3条", "合同期限", "本合同期限自 2026-01-01 起至 2026-12-31 止，为固定期限。"),
            clause("第10条", "续约", "合同期满后自动续约一年，未提出异议视为续约。"),
        ]
        risks = [risk("第10条", "自动续约", "中")]
        result = analyze(clauses, risks, [])
        conflict = find_conflict(result, ["第3条", "第10条"], keywords=("续约", "期限"))
        self.assertIsNotNone(conflict, f"未检出期限矛盾：{result['conflicts']}")

    def test_confidentiality_and_ip_conflict(self):
        """(d) 保密期限 vs 成果归属。"""
        clauses = [
            clause(
                "第9条",
                "保密",
                "乙方对甲方的保密信息承担保密义务，保密期限为合同终止后二年，期满保密义务即行终止。",
            ),
            clause("第11条", "知识产权", "本合同项下产生的全部知识产权归甲方所有，乙方不得使用。"),
        ]
        risks = [risk("第9条", "保密义务过宽", "中")]
        result = analyze(clauses, risks, [])
        conflict = find_conflict(
            result, ["第9条", "第11条"], keywords=("保密", "知识产权", "归属")
        )
        self.assertIsNotNone(conflict, f"未检出保密/知识产权冲突：{result['conflicts']}")

    def test_conflicts_are_deduplicated(self):
        clauses = [
            clause("第8条", "违约责任", "乙方应承担无限赔偿责任，赔偿甲方全部损失。"),
            clause("第12条", "赔偿限额", "乙方承担的赔偿总额不超过合同金额的20%。"),
        ]
        result = analyze(clauses, [risk("第8条", "无限责任", "高")], [])
        keys = [tuple(sorted(clauses_of(item))) + (item.get("type"),) for item in result["conflicts"]]
        self.assertEqual(len(keys), len(set(keys)), "同一冲突不应重复输出")

    def test_all_four_categories_in_one_document(self):
        clauses = [
            clause("第3条", "合同期限", "本合同期限自 2026-01-01 起至 2026-12-31 止，为固定期限。"),
            clause("第6条", "争议解决", "因本合同引起的争议，提交甲方所在地人民法院诉讼解决。"),
            clause("第7条", "争议解决", "因本合同引起的争议，提交上海仲裁委员会仲裁解决。"),
            clause("第8条", "违约责任", "乙方应承担无限赔偿责任，赔偿甲方全部损失。"),
            clause("第9条", "保密",
                   "乙方对甲方的保密信息承担保密义务，保密期限为合同终止后二年，期满保密义务即行终止。"),
            clause("第10条", "续约", "合同期满后自动续约一年，未提出异议视为续约。"),
            clause("第11条", "知识产权", "本合同项下产生的全部知识产权归甲方所有，乙方不得使用。"),
            clause("第12条", "赔偿限额", "乙方承担的赔偿总额不超过合同金额的20%。"),
        ]
        risks = [
            risk("第8条", "无限责任", "高"),
            risk("第9条", "保密义务过宽", "中"),
            risk("第10条", "自动续约", "中"),
        ]
        result = analyze(clauses, risks, [])
        self.assertEqual(
            result["summary"]["conflict_count"],
            len(result["conflicts"]),
        )
        self.assertGreaterEqual(
            len(result["conflicts"]), 4, f"4 类冲突应至少检出 4 条：{result['conflicts']}"
        )


if __name__ == "__main__":
    unittest.main()
