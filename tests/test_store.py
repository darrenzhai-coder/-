"""tests/test_store.py —— SQLite 全流程 + export_feedback_json 符合契约 §5.4 格式。

对应 docs/接口契约.md §5.4 / §10.3（AC-51）。
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from contract_review import store as store_module
    from contract_review.store import Store, schema_sql

    HAS_STORE = True
except ImportError:
    HAS_STORE = False

SKIP_REASON = "contract_review.store 未就绪（io-dev 交付后自动启用）"

FEEDBACK_KEYS = {
    "risk_type",
    "verdict",
    "error_type",
    "sample",
    "clause_id",
    "note",
    "suggested_keywords",
}
ERROR_TYPES = {"漏报", "误报", "等级错误", "建议不合适"}


@unittest.skipUnless(HAS_STORE, SKIP_REASON)
class ReviewStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "app.db")
        self.store = Store(self.db)
        self.addCleanup(self.store.close)

    def save(self, review_id="r-1", filename="sample_purchase_server.txt", created_at="2026-01-01T10:00:00"):
        self.store.save_review(
            review_id,
            filename,
            "采购合同",
            "offline",
            {"风险识别与分级Agent": "v1.1"},
            {"high": 2, "medium": 1, "low": 0},
            "# 报告正文\n",
            "<h1>报告正文</h1>",
            {"clauses": [{"clause_id": "第1条"}]},
            "DONE",
            created_at,
        )

    def test_save_and_get_round_trip(self):
        self.save()
        record = self.store.get_review("r-1")
        self.assertIsNotNone(record)
        self.assertEqual(record["review_id"], "r-1")
        self.assertEqual(record["filename"], "sample_purchase_server.txt")
        self.assertEqual(record["contract_type"], "采购合同")
        self.assertEqual(record["mode"], "offline")
        self.assertEqual(record["state"], "DONE")
        self.assertEqual(record["report_md"], "# 报告正文\n")
        self.assertEqual(record["report_html"], "<h1>报告正文</h1>")
        self.assertEqual(record["risk_summary"], {"high": 2, "medium": 1, "low": 0})
        self.assertEqual(record["prompt_versions"], {"风险识别与分级Agent": "v1.1"})
        self.assertEqual(record["payload"], {"clauses": [{"clause_id": "第1条"}]})
        self.assertEqual(record["created_at"], "2026-01-01T10:00:00")

    def test_get_unknown_review_returns_none(self):
        self.assertIsNone(self.store.get_review("不存在"))

    def test_save_is_idempotent_for_same_review_id(self):
        self.save()
        self.save(created_at="2026-01-02T10:00:00")
        self.assertEqual(len(self.store.list_reviews()), 1)
        self.assertEqual(self.store.get_review("r-1")["created_at"], "2026-01-02T10:00:00")

    def test_list_reviews_is_newest_first_and_respects_limit(self):
        self.save("r-1", created_at="2026-01-01T10:00:00")
        self.save("r-2", created_at="2026-01-02T10:00:00")
        self.save("r-3", created_at="2026-01-03T10:00:00")
        ids = [item["review_id"] for item in self.store.list_reviews()]
        self.assertEqual(ids, ["r-3", "r-2", "r-1"])
        limited = self.store.list_reviews(limit=2)
        self.assertEqual(len(limited), 2)
        self.assertEqual([item["review_id"] for item in limited], ["r-3", "r-2"])

    def test_list_reviews_empty_store(self):
        self.assertEqual(self.store.list_reviews(), [])

    def test_store_survives_reopen(self):
        self.save()
        reopened = Store(self.db)
        self.addCleanup(reopened.close)
        self.assertIsNotNone(reopened.get_review("r-1"))


@unittest.skipUnless(HAS_STORE, SKIP_REASON)
class FeedbackStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "app.db")
        self.store = Store(self.db)
        self.addCleanup(self.store.close)
        self.store.save_review(
            "r-1", "sample_purchase_server.txt", "采购合同", "offline",
            {}, {}, "md", "html", {}, "DONE", "2026-01-01T10:00:00",
        )

    def test_add_feedback_returns_row_id_and_lists(self):
        first = self.store.add_feedback("r-1", "第9条/管辖不利", "管辖不利", "高", "wrong",
                                        note="漏报：约定乙方所在地仲裁委员会")
        second = self.store.add_feedback("r-1", "第8条/无限责任", "无限责任", "高", "correct")
        self.assertIsInstance(first, int)
        self.assertGreater(second, first)
        rows = self.store.list_feedback("r-1")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["risk_type"], "管辖不利")
        self.assertEqual(rows[0]["verdict"], "wrong")

    def test_list_feedback_filters_by_review_id(self):
        self.store.save_review(
            "r-2", "sample_nda.txt", "保密协议", "offline", {}, {}, "md", "html", {},
            "DONE", "2026-01-02T10:00:00",
        )
        self.store.add_feedback("r-1", "第9条", "管辖不利", "高", "correct")
        self.store.add_feedback("r-2", "第3条", "保密义务过宽", "中", "wrong", note="误报")
        self.assertEqual(len(self.store.list_feedback("r-1")), 1)
        self.assertEqual(len(self.store.list_feedback("r-2")), 1)
        self.assertEqual(len(self.store.list_feedback()), 2)

    def test_invalid_verdict_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add_feedback("r-1", "第9条", "管辖不利", "高", "maybe")

    def test_wrong_without_reason_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add_feedback("r-1", "", "管辖不利", "高", "wrong", note="")

    def test_wrong_with_note_is_accepted(self):
        row_id = self.store.add_feedback("r-1", "", "管辖不利", "高", "wrong", note="漏报")
        self.assertGreater(row_id, 0)

    def test_chinese_verdict_alias_is_accepted(self):
        self.store.add_feedback("r-1", "第9条", "管辖不利", "高", "错误", note="误报")
        self.assertEqual(self.store.list_feedback("r-1")[0]["verdict"], "wrong")

    def test_export_feedback_json_matches_contract_54(self):
        self.store.add_feedback(
            "r-1", "第9条/管辖不利", "管辖不利", "高", "wrong",
            note="漏报：约定乙方所在地仲裁委员会｜关键词: 乙方所在地仲裁、仲裁委员会",
        )
        self.store.add_feedback("r-1", "第8条/无限责任", "无限责任", "高", "correct")
        target = Path(self._tmp.name) / "feedback" / "export.json"
        returned = self.store.export_feedback_json(str(target))
        self.assertEqual(Path(returned), target)
        self.assertTrue(target.exists())

        data = json.loads(target.read_text(encoding="utf-8"))
        self.assertIn("items", data)
        items = data["items"]
        self.assertEqual(len(items), 2)
        for item in items:
            with self.subTest(item=item):
                self.assertEqual(set(item), FEEDBACK_KEYS)
                self.assertIsInstance(item["suggested_keywords"], list)
                self.assertTrue(all(isinstance(kw, str) for kw in item["suggested_keywords"]))
                self.assertIn(item["verdict"], {"正确", "错误"})
                if item["error_type"]:
                    self.assertIn(item["error_type"], ERROR_TYPES)

        wrong = items[0]
        self.assertEqual(wrong["risk_type"], "管辖不利")
        self.assertEqual(wrong["verdict"], "错误")
        self.assertEqual(wrong["sample"], "sample_purchase_server.txt")
        self.assertEqual(wrong["clause_id"], "第9条")
        self.assertEqual(wrong["error_type"], "漏报")
        self.assertEqual(wrong["suggested_keywords"], ["乙方所在地仲裁", "仲裁委员会"])

        correct = items[1]
        self.assertEqual(correct["verdict"], "正确")
        self.assertEqual(correct["clause_id"], "第8条")

    def test_export_feedback_json_with_no_rows(self):
        target = Path(self._tmp.name) / "empty.json"
        self.store.export_feedback_json(str(target))
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"items": []})

    def test_concurrent_writes_do_not_lose_rows(self):
        """契约 §10.3：Web 端多线程访问，需 check_same_thread=False + 独立连接或加锁。"""
        errors = []

        def worker(index):
            try:
                for round_index in range(5):
                    self.store.add_feedback(
                        "r-1", f"第{index}条", "管辖不利", "高", "correct",
                        note=f"线程 {index} 第 {round_index} 次",
                    )
            except Exception as exc:  # pragma: no cover - 失败时由断言暴露
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [], msg=f"并发写入报错：{errors}")
        self.assertEqual(len(self.store.list_feedback("r-1")), 20)


@unittest.skipUnless(HAS_STORE, SKIP_REASON)
class TemplateStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(str(Path(self._tmp.name) / "app.db"))
        self.addCleanup(self.store.close)
        self.clauses = [
            {
                "standard_clause_id": "STD-01",
                "name": "争议解决",
                "required": True,
                "standard_text": "因本合同引起的争议，应提交甲方所在地人民法院诉讼解决。",
                "keywords": ["争议", "诉讼"],
                "key_elements": ["甲方所在地", "人民法院"],
            }
        ]

    def test_save_get_list_template(self):
        self.store.save_template("tpl-1", "通用商事模板", self.clauses)
        record = self.store.get_template("tpl-1")
        self.assertIsNotNone(record)
        self.assertEqual(record["template_id"], "tpl-1")
        self.assertEqual(record["name"], "通用商事模板")
        self.assertEqual(record["clauses"], self.clauses)
        templates = self.store.list_templates()
        self.assertEqual([item["template_id"] for item in templates], ["tpl-1"])

    def test_get_unknown_template_returns_none(self):
        self.assertIsNone(self.store.get_template("不存在"))

    def test_save_template_overwrites(self):
        self.store.save_template("tpl-1", "旧名", self.clauses)
        self.store.save_template("tpl-1", "新名", [])
        self.assertEqual(self.store.get_template("tpl-1")["name"], "新名")
        self.assertEqual(len(self.store.list_templates()), 1)

    def test_store_context_manager(self):
        with Store(str(Path(self._tmp.name) / "ctx.db")) as store:
            store.save_template("tpl-2", "上下文模板", self.clauses)
            self.assertIsNotNone(store.get_template("tpl-2"))


@unittest.skipUnless(HAS_STORE, SKIP_REASON)
class SchemaSqlTests(unittest.TestCase):
    def test_schema_sql_contains_three_tables(self):
        ddl = schema_sql()
        self.assertIsInstance(ddl, str)
        self.assertIn("CREATE TABLE", ddl.upper())
        for table in ("reviews", "feedbacks", "templates"):
            with self.subTest(table=table):
                self.assertIn(table, ddl)

    def test_store_exposes_schema_sql(self):
        ddl = Store.schema_sql()
        self.assertIn("reviews", ddl)

    def test_migration_notes_cover_mysql_and_postgres(self):
        """契约 §10.3 / AC-51：除 SQLite DDL 外必须附 MySQL / PostgreSQL 迁移说明。"""
        text = ""
        notes = getattr(store_module, "MIGRATION_NOTES", None)
        if isinstance(notes, str):
            text = notes
        elif callable(getattr(store_module, "migration_notes", None)):
            text = store_module.migration_notes()
        self.assertTrue(text.strip(), "缺少 MySQL/PostgreSQL 迁移说明（AC-51）")
        for dialect in ("MySQL", "PostgreSQL"):
            with self.subTest(dialect=dialect):
                self.assertIn(dialect, text)


if __name__ == "__main__":
    unittest.main()
