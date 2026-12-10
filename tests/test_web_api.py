"""tests/test_web_api.py —— 直接调用 webapp.api.handle(...)，覆盖契约 §10.6 接口表。

不启动真实服务器；每个用例用临时 SQLite 库隔离，避免污染 out/app.db。
含 404 与非法输入分支。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

try:
    from webapp import api

    HAS_WEBAPP = True
except ImportError:
    HAS_WEBAPP = False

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
    from contract_review.loaders import load_document  # noqa: F401

    HAS_LOADERS = True
except ImportError:
    HAS_LOADERS = False

HAS_PIPELINE = HAS_AGENTS and HAS_ENGINE
SKIP_REASON = "webapp.api 未就绪（web-dev 交付后自动启用）"
PIPELINE_SKIP = (
    "离线流水线未就绪（需 agents + offline_engine，"
    f"agents={HAS_AGENTS}, offline_engine={HAS_ENGINE}）"
)

ROOT = Path(__file__).resolve().parent.parent
METRICS_PATH = ROOT / "out" / "eval" / "metrics.json"
DOCX_SAMPLE = ROOT / "data" / "samples" / "sample_purchase_server.docx"

CONTRACT_TEXT = """采购合同

甲方：杭州示例科技有限公司
乙方：宁波样板服务器有限公司

第1条 标的：甲方向乙方采购机架式服务器 10 台。
第2条 合同金额：本合同总金额为人民币壹佰万元整。
第3条 履行期限：乙方应于 2026 年 6 月 30 日前完成交付。
第4条 违约责任：乙方逾期交付的，应承担无限赔偿责任。
第5条 争议解决：因本合同引起的争议，提交甲方所在地人民法院诉讼解决。
"""


def multipart_body(filename, content, field="file", boundary="----dsh-test-boundary"):
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    if isinstance(content, str):
        content = content.encode("utf-8")
    return head + content + tail, f"multipart/form-data; boundary={boundary}"


def as_json(result):
    status, headers, body = result
    return status, headers, json.loads(body.decode("utf-8"))


@unittest.skipUnless(HAS_WEBAPP, SKIP_REASON)
class WebApiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="webapi_")
        cls.db_path = str(Path(cls._tmp.name) / "app.db")

    @classmethod
    def tearDownClass(cls):
        api.reset()
        cls._tmp.cleanup()

    def setUp(self):
        api.configure(db_path=self.db_path, offline=True)

    def tearDown(self):
        api.reset()

    def call(self, method, path, query=None, headers=None, body=None):
        return api.handle(method, path, query, headers, body)


class HealthAndStaticTests(WebApiTestBase):
    def test_spa_index_is_served(self):
        status, headers, body = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertTrue(body, "SPA 首页为空")
        self.assertIn("html", headers.get("Content-Type", "").lower())

    def test_health_endpoint(self):
        status, headers, body = self.call("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertIn("json", headers.get("Content-Type", "").lower())
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["status"], "ok")
        self.assertIn("mode", payload)
        self.assertIn("version", payload)

    def test_options_preflight(self):
        status, headers, body = self.call("OPTIONS", "/api/review")
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")

    def test_handle_never_raises_on_garbage_input(self):
        for method, path in ((None, None), ("GET", ""), ("BOGUS", "///"), ("GET", "/api/")):
            with self.subTest(method=method, path=path):
                result = self.call(method, path)
                self.assertIsInstance(result, tuple)
                self.assertEqual(len(result), 3)
                status, headers, body = result
                self.assertIsInstance(status, int)
                self.assertGreaterEqual(status, 100)
                self.assertLessEqual(status, 599)
                self.assertIsInstance(body, bytes)
                self.assertIsInstance(headers, dict)


class NotFoundAndValidationTests(WebApiTestBase):
    def test_unknown_api_path_returns_404(self):
        status, _headers, body = self.call("GET", "/api/不存在")
        self.assertEqual(status, 404)
        self.assertTrue(body)

    def test_unknown_review_returns_404(self):
        status, _headers, body = self.call("GET", "/api/review/不存在")
        self.assertEqual(status, 404)
        self.assertIn("不存在", json.loads(body.decode("utf-8")).get("error", ""))

    def test_unknown_review_report_returns_404(self):
        status, _headers, _body = self.call("GET", "/api/review/不存在/report")
        self.assertEqual(status, 404)

    def test_feedback_on_unknown_review_returns_404(self):
        status, _headers, _body = self.call(
            "POST", "/api/review/不存在/feedback",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"risk_key": "第1条", "risk_type": "无限责任",
                             "level": "高", "verdict": "correct"}),
        )
        self.assertEqual(status, 404)

    def test_review_post_without_text_or_file_returns_400(self):
        status, _headers, body = self.call(
            "POST", "/api/review",
            headers={"Content-Type": "application/json"},
            body=json.dumps({}),
        )
        self.assertEqual(status, 400)
        self.assertTrue(body)

    def test_review_post_with_malformed_json_returns_400(self):
        status, _headers, _body = self.call(
            "POST", "/api/review",
            headers={"Content-Type": "application/json"},
            body=b"{ this is not json",
        )
        self.assertEqual(status, 400)

    def test_review_post_with_wrong_method_returns_405(self):
        status, _headers, _body = self.call("GET", "/api/review")
        self.assertEqual(status, 405)

    def test_revise_without_review_id_returns_400(self):
        status, _headers, _body = self.call(
            "POST", "/api/revise",
            headers={"Content-Type": "application/json"},
            body=json.dumps({}),
        )
        self.assertEqual(status, 400)

    def test_unknown_template_returns_404(self):
        status, _headers, _body = self.call("GET", "/api/templates/不存在")
        self.assertEqual(status, 404)

    def test_metrics_returns_404_when_not_generated(self):
        status, _headers, body = self.call("GET", "/api/metrics")
        if METRICS_PATH.exists():
            self.assertEqual(status, 200)
            self.assertTrue(body)
        else:
            self.assertEqual(status, 404)
            self.assertIn("evaluate", body.decode("utf-8"))


class ListAndTemplateTests(WebApiTestBase):
    def test_reviews_list(self):
        status, _headers, body = self.call("GET", "/api/reviews")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertIn("reviews", payload)
        self.assertIsInstance(payload["reviews"], list)

    def test_templates_list(self):
        status, _headers, body = self.call("GET", "/api/templates")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertTrue(
            "templates" in payload or "items" in payload,
            f"模板列表响应缺少模板数组：{list(payload)}",
        )

    def test_builtin_default_template(self):
        status, _headers, body = self.call("GET", "/api/templates/default")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload.get("template_id"), "default")
        self.assertTrue(payload.get("clauses"))

    def test_template_upload_and_fetch(self):
        clauses = [
            {
                "standard_clause_id": "STD-01",
                "name": "争议解决",
                "required": True,
                "standard_text": "提交甲方所在地人民法院诉讼解决。",
                "keywords": ["诉讼", "人民法院"],
                "key_elements": ["甲方所在地", "人民法院"],
            }
        ]
        status, _headers, body = self.call(
            "POST", "/api/templates",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"template_id": "tpl-web-1", "name": "Web 模板", "clauses": clauses}),
        )
        self.assertIn(status, (200, 201), msg=body.decode("utf-8", errors="replace"))
        status, _headers, body = self.call("GET", "/api/templates/tpl-web-1")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["template_id"], "tpl-web-1")
        self.assertEqual(len(payload["clauses"]), 1)


@unittest.skipUnless(HAS_PIPELINE, PIPELINE_SKIP)
class ReviewFlowTests(WebApiTestBase):
    def create_review(self):
        status, _headers, body = self.call(
            "POST", "/api/review",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"text": CONTRACT_TEXT}),
        )
        self.assertEqual(status, 200, msg=body.decode("utf-8", errors="replace"))
        payload = json.loads(body.decode("utf-8"))
        for key in ("review_id", "state", "contract_type", "risk_summary", "report_url"):
            with self.subTest(key=key):
                self.assertIn(key, payload)
        return payload

    def test_json_review_creates_record(self):
        payload = self.create_review()
        self.assertTrue(payload["review_id"])
        self.assertEqual(payload["state"], "DONE", msg=payload)
        self.assertTrue(str(payload["report_url"]).startswith("/api/review/"))

    def test_review_detail_contains_full_result(self):
        review_id = self.create_review()["review_id"]
        status, _headers, body = self.call("GET", f"/api/review/{review_id}")
        self.assertEqual(status, 200)
        record = json.loads(body.decode("utf-8"))
        for key in ("envelopes", "issues", "cross_clause", "trace"):
            with self.subTest(key=key):
                self.assertIn(key, record, f"GET /api/review/{{id}} 缺少 {key}")

    def test_review_report_html_and_markdown(self):
        review_id = self.create_review()["review_id"]
        status, headers, body = self.call(
            "GET", f"/api/review/{review_id}/report", query={"format": "html"}
        )
        self.assertEqual(status, 200)
        self.assertIn("html", headers.get("Content-Type", "").lower())
        self.assertTrue(body)
        status, headers, body = self.call(
            "GET", f"/api/review/{review_id}/report", query={"format": "md"}
        )
        self.assertEqual(status, 200)
        self.assertIn("markdown", headers.get("Content-Type", "").lower())
        self.assertTrue(body)

    def test_feedback_round_trip(self):
        review_id = self.create_review()["review_id"]
        status, _headers, body = self.call(
            "POST", f"/api/review/{review_id}/feedback",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {
                    "risk_key": "第4条/无限责任",
                    "risk_type": "无限责任",
                    "level": "高",
                    "verdict": "correct",
                    "note": "",
                }
            ),
        )
        self.assertEqual(status, 200, msg=body.decode("utf-8", errors="replace"))
        status, _headers, body = self.call("GET", f"/api/review/{review_id}/feedback")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload.get("total"), 1)
        self.assertEqual(payload["items"][0]["verdict"], "correct")

    def test_feedback_with_invalid_verdict_returns_400(self):
        review_id = self.create_review()["review_id"]
        status, _headers, _body = self.call(
            "POST", f"/api/review/{review_id}/feedback",
            headers={"Content-Type": "application/json"},
            body=json.dumps(
                {
                    "risk_key": "第4条/无限责任",
                    "risk_type": "无限责任",
                    "level": "高",
                    "verdict": "也许",
                }
            ),
        )
        self.assertEqual(status, 400)

    def test_multipart_text_upload(self):
        body, content_type = multipart_body("合同.txt", CONTRACT_TEXT)
        status, _headers, raw = self.call(
            "POST", "/api/review", headers={"Content-Type": content_type}, body=body
        )
        self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))
        payload = json.loads(raw.decode("utf-8"))
        self.assertTrue(payload["review_id"])
        self.assertEqual(payload["state"], "DONE")

    @unittest.skipUnless(HAS_LOADERS, "contract_review.loaders 未就绪")
    @unittest.skipUnless(DOCX_SAMPLE.exists(), f"docx 样例未就绪：{DOCX_SAMPLE}")
    def test_multipart_docx_upload(self):
        body, content_type = multipart_body("sample_purchase_server.docx", DOCX_SAMPLE.read_bytes())
        status, _headers, raw = self.call(
            "POST", "/api/review", headers={"Content-Type": content_type}, body=body
        )
        self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["state"], "DONE")
        self.assertTrue(payload["review_id"])

    def test_revise_returns_reviser_output(self):
        review_id = self.create_review()["review_id"]
        status, _headers, raw = self.call(
            "POST", "/api/revise",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"review_id": review_id, "request": "将违约责任上限改为合同金额的20%"}),
        )
        self.assertEqual(status, 200, msg=raw.decode("utf-8", errors="replace"))
        payload = json.loads(raw.decode("utf-8"))
        self.assertTrue(payload)

    def test_review_is_persisted_and_listed(self):
        review_id = self.create_review()["review_id"]
        status, _headers, body = self.call("GET", "/api/reviews")
        self.assertEqual(status, 200)
        rows = json.loads(body.decode("utf-8"))["reviews"]
        self.assertIn(review_id, [row.get("review_id") for row in rows])


if __name__ == "__main__":
    unittest.main()
