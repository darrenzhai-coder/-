"""tests/test_legal_basis.py —— format_ok / lookup / relevance（白名单外返回 -1.0）。

对应 docs/接口契约.md §2 / §3.3 / §7（AC-6 / AC-33）。
断言只针对可观察行为：布尔/浮点返回值与白名单数据本身。
"""

from __future__ import annotations

import unittest

from contract_review import legal_basis as LB

WELL_FORMED = [
    "《民法典》第584条",
    "《民法典》第7条",
    "《劳动合同法》第19条",
    "《民法典》第五百八十四条",
    "《民法典》第584条之一",
    " 《民法典》 第584条 ",  # 归一化应去除空格
]

MALFORMED = [
    "民法典第584条",          # 缺书名号
    "《民法典》584条",        # 缺"第"
    "《民法典》第584",        # 缺"条"
    "《民法典》第584条第二款",  # 带款项后缀
    "第584条",
    "",
    None,
]

# 格式合法但刻意不存在的条号（不得出现在白名单里）
UNKNOWN_BUT_WELL_FORMED = "《民法典》第99999条"


class FormatOkTests(unittest.TestCase):
    def test_well_formed_citations(self):
        for citation in WELL_FORMED:
            with self.subTest(citation=citation):
                self.assertTrue(LB.format_ok(citation))

    def test_malformed_citations(self):
        for citation in MALFORMED:
            with self.subTest(citation=citation):
                self.assertFalse(LB.format_ok(citation))

    def test_format_ok_does_not_require_whitelist_membership(self):
        self.assertTrue(LB.format_ok(UNKNOWN_BUT_WELL_FORMED))


class LookupTests(unittest.TestCase):
    def test_whitelist_is_not_empty(self):
        self.assertTrue(LB.all_articles(), "法条白名单为空，幻觉检测将失效")

    def test_every_whitelisted_citation_is_well_formed(self):
        for citation in LB.all_articles():
            with self.subTest(citation=citation):
                self.assertTrue(LB.format_ok(citation))

    def test_lookup_returns_article_with_summary_and_keywords(self):
        for citation, article in LB.all_articles().items():
            with self.subTest(citation=citation):
                found = LB.lookup(citation)
                self.assertIsNotNone(found)
                self.assertEqual(found.citation, citation)
                self.assertIsInstance(found.summary, str)
                self.assertTrue(found.summary.strip())
                self.assertIsInstance(found.keywords, list)

    def test_lookup_is_whitespace_insensitive(self):
        citation = next(iter(LB.all_articles()))
        spaced = " " + citation.replace("第", " 第 ") + " "
        self.assertIsNotNone(LB.lookup(spaced))

    def test_lookup_unknown_citation_returns_none(self):
        self.assertIsNone(LB.lookup(UNKNOWN_BUT_WELL_FORMED))

    def test_lookup_malformed_citation_returns_none(self):
        self.assertIsNone(LB.lookup("民法典第584条"))

    def test_lookup_empty_returns_none(self):
        self.assertIsNone(LB.lookup(""))


class RelevanceTests(unittest.TestCase):
    def test_whitelist_miss_returns_minus_one(self):
        for text in ["", "赔偿损失", "完全无关的论述"]:
            with self.subTest(text=text):
                self.assertEqual(LB.relevance(UNKNOWN_BUT_WELL_FORMED, text), -1.0)

    def test_malformed_citation_returns_minus_one(self):
        self.assertEqual(LB.relevance("民法典第584条", "赔偿损失"), -1.0)

    def test_all_keywords_hit_scores_one(self):
        for citation, article in LB.all_articles().items():
            keywords = [kw for kw in article.keywords if kw]
            if not keywords:
                continue
            with self.subTest(citation=citation):
                self.assertEqual(LB.relevance(citation, "、".join(keywords)), 1.0)

    def test_no_keyword_hit_scores_zero(self):
        for citation, article in LB.all_articles().items():
            if not article.keywords or any(kw == "" for kw in article.keywords):
                continue
            with self.subTest(citation=citation):
                self.assertEqual(LB.relevance(citation, "\u0000\u0001\u0002"), 0.0)

    def test_partial_hit_is_strictly_between(self):
        for citation, article in LB.all_articles().items():
            keywords = [kw for kw in article.keywords if kw]
            if len(keywords) < 2:
                continue
            head = keywords[0]
            if any(other in head for other in keywords[1:]):
                continue  # 无法构造"恰好命中一个关键词"的文本，跳过该样本
            value = LB.relevance(citation, head)
            with self.subTest(citation=citation, text=head):
                self.assertGreater(value, 0.0)
                self.assertLess(value, 1.0)
            return
        self.skipTest("白名单中没有可构造部分命中的样本")

    def test_score_range_for_whitelisted_citation(self):
        for citation in LB.all_articles():
            with self.subTest(citation=citation):
                value = LB.relevance(citation, "合同 赔偿 损失 期限")
                self.assertIsInstance(value, float)
                self.assertGreaterEqual(value, 0.0)
                self.assertLessEqual(value, 1.0)

    def test_relevance_handles_none_text(self):
        citation = next(iter(LB.all_articles()))
        self.assertIsInstance(LB.relevance(citation, None), float)


if __name__ == "__main__":
    unittest.main()
