"""tests/test_settings.py —— 设置面板回归（契约 §11，覆盖 §11.5 的 10 条）。

三条安全/功能红线（写死断言）：
  ① `GET /api/settings` 绝不泄露 api_key 明文（含环境变量里的 key）；
  ② `PUT` 的合法值必须**真的进入下一次审核**（设置不能只停在 UI 上）；
  ③ 不传 `api_key` 必须保持原值（前端每次回填密钥的常见误清空）。

分层 guard：`Store` 设置方法 / HTTP 接口 / UI 三者由 io-dev 与 web-dev 并行交付，
缺哪层只跳过该层，已交付的那层必须真实通过；接口可用性用**运行时探测**判定（GET 返回 200）。

纪律：不改 `webapp/` 与 `contract_review/`；实现有问题如实报失败并给出复现命令。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# --- 可选依赖：store 设置方法 -------------------------------------------------
try:
    from contract_review.store import Store

    STORE_IMPORTED = True
except ImportError:
    Store = None  # type: ignore[assignment]
    STORE_IMPORTED = False

STORE_SETTINGS_READY = STORE_IMPORTED and all(
    hasattr(Store, name)
    for name in ("save_setting", "list_settings", "delete_setting", "clear_settings")
)

SETTINGS_STORE_METHODS = ("save_setting", "list_settings", "delete_setting", "clear_settings")

# --- 可选依赖：离线引擎（第 2 条要真跑一次流水线） -----------------------------
try:
    from contract_review.offline_engine import OfflineEngine  # noqa: F401

    HAS_ENGINE = True
except ImportError:
    HAS_ENGINE = False

# --- 可选依赖：webapp.api + 设置接口运行时探测 --------------------------------
try:
    from webapp import api as webapp_api

    HAS_WEBAPP = True
except ImportError:
    webapp_api = None  # type: ignore[assignment]
    HAS_WEBAPP = False

from tests._dom_stub import HTML_PATH, JS_PATH, NODE, read_text, run_scenario

HTML_TEXT = read_text(HTML_PATH)
JS_TEXT = read_text(JS_PATH)

UI_DOM_READY = 'id="settings-panel"' in HTML_TEXT
UI_JS_READY = "__settings" in JS_TEXT

# 契约 §11.4 冻结的控件/按钮/状态位 id
SETTINGS_CONTROL_IDS = [
    "set-mode",
    "set-api-key",
    "set-base-url",
    "set-model",
    "set-temperature",
    "set-max-tokens",
    "set-timeout",
    "set-timeout-retries",
    "set-redo-retries",
    "set-parallel",
    "set-workers",
    "set-ocr",
    "set-compliance",
    "set-prompt-version",
]
SETTINGS_BUTTON_IDS = ["settings-save", "settings-reset", "settings-test", "settings-close"]
SETTINGS_ALL_IDS = (
    ["settings-btn", "settings-panel", "settings-status"]
    + SETTINGS_CONTROL_IDS
    + SETTINGS_BUTTON_IDS
)
SETTINGS_HOOKS = ["open", "close", "load", "save", "reset", "test", "isOpen"]

# 契约 §11.1 只读项
READONLY_KEYS = ["db_path", "store_kind", "version"]

# 契约 §11.1 冻结默认值（用于 reset 断言）
FROZEN_DEFAULTS = {
    "temperature": 0.2,
    "max_tokens": 3000,
    "agent_timeout": 60,
    "timeout_retries": 1,
    "redo_max_retries": 2,
    "parallel": True,
    "max_workers": 4,
    "enable_ocr": "auto",
    "enable_compliance": True,
    "default_prompt_version": "v1.1",
}

SECRET_KEY = "sk-live-SECRETKEY1234567890abcd"

CONTRACT_TEXT = """采购合同

甲方：杭州示例科技有限公司
乙方：宁波样板服务器有限公司

第1条 标的：甲方向乙方采购机架式服务器 10 台。
第2条 合同金额：本合同总金额为人民币壹佰万元整。
第3条 履行期限：乙方应于 2026 年 6 月 30 日前完成交付。
第4条 违约责任：乙方逾期交付的，应承担无限赔偿责任。
第5条 争议解决：因本合同引起的争议，提交甲方所在地人民法院诉讼解决。
"""


def probe_api_settings() -> bool:
    """运行时探测 GET /api/settings 是否已落地（避免依赖源码文本格式）。"""
    if not HAS_WEBAPP:
        return False
    workdir = tempfile.mkdtemp(prefix="settings_probe_")
    try:
        webapp_api.configure(db_path=str(Path(workdir) / "probe.db"), offline=True)
        status, _headers, _body = webapp_api.handle("GET", "/api/settings")
        return status == 200
    except Exception:
        return False
    finally:
        try:
            webapp_api.reset()
        except Exception:
            pass


API_SETTINGS_READY = probe_api_settings()

MEMORY_SETTINGS_READY = HAS_WEBAPP and all(
    callable(getattr(webapp_api.MemoryStore, name, None)) for name in SETTINGS_STORE_METHODS
)
MEMORY_SKIP = (
    "MemoryStore 尚未提供设置方法（契约 §11.3 要求 save_setting/list_settings/"
    "delete_setting/clear_settings 同签名同语义；交付后本组自动启用）"
)

API_SKIP = (
    "设置接口尚未落地：GET /api/settings 未返回 200（web-dev 交付后本组自动启用）"
)
STORE_SKIP = (
    "store.py 尚未提供设置方法（save_setting/list_settings/delete_setting/clear_settings）"
    "（io-dev 交付后本组自动启用）"
)
UI_DOM_SKIP = "设置面板 DOM 尚未落地：index.html 无 #settings-panel（web-dev 交付后自动启用）"
UI_JS_SKIP = "设置面板 JS 尚未落地：app.js 无 window.__settings（web-dev 交付后自动启用）"


# ---------------------------------------------------------------------------
# 测试基类：每个用例独立临时库，避免相互污染
# ---------------------------------------------------------------------------
@unittest.skipUnless(API_SETTINGS_READY, API_SKIP)
class SettingsApiTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="settings_api_")
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "app.db")
        webapp_api.configure(db_path=self.db_path, offline=True)
        self.addCleanup(webapp_api.reset)

    def call(self, method, path, payload=None, query=None):
        body = None
        headers = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json"}
        status, _headers, raw = webapp_api.handle(method, path, query, headers, body)
        text = raw.decode("utf-8", "replace") if raw else ""
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        return status, data, text

    def get_settings(self):
        status, data, text = self.call("GET", "/api/settings")
        self.assertEqual(status, 200, msg=f"GET /api/settings 非 200：{status} {text[:400]}")
        self.assertIsInstance(data, dict)
        return data

    def put(self, payload):
        return self.call("PUT", "/api/settings", payload)

    def effective(self, key):
        """读取当前生效设置值。"""
        return (self.get_settings().get("settings") or {}).get(key)


class ApiKeySecurityTests(SettingsApiTestBase):
    """红线 ①：GET 绝不泄露 api_key 明文。"""

    def test_get_never_leaks_api_key(self):
        status, _data, _text = self.put({"api_key": SECRET_KEY})
        self.assertEqual(status, 200)
        payload = self.get_settings()
        raw = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(SECRET_KEY, raw, "GET /api/settings 泄露了 api_key 明文")
        self.assertNotIn("SECRETKEY", raw, "GET /api/settings 泄露了 api_key 片段")
        self.assertIs(payload.get("api_key_set"), True)
        hint = payload.get("api_key_hint")
        self.assertIsInstance(hint, str)
        self.assertTrue(hint.strip(), "api_key_set 为 true 时必须给出掩码提示")
        self.assertNotIn("SECRETKEY", hint, "掩码不得包含密钥中间片段")
        self.assertNotEqual(hint, SECRET_KEY)

    def test_get_never_leaks_environment_key(self):
        """默认来源是环境变量（§11.1），GET 的 defaults 等字段同样不得回显明文。"""
        with mock.patch.dict(os.environ, {"CONTRACT_LLM_API_KEY": SECRET_KEY}, clear=False):
            webapp_api.configure(db_path=self.db_path, offline=True)
            status, _data, text = self.call("GET", "/api/settings")
        self.assertEqual(status, 200, msg=text[:300])
        self.assertNotIn(SECRET_KEY, text, "GET /api/settings 泄露了环境变量里的 api_key")
        self.assertNotIn("SECRETKEY", text, "GET /api/settings 泄露了环境变量密钥片段")

    def test_settings_payload_shape(self):
        payload = self.get_settings()
        for key in (
            "settings",
            "readonly",
            "defaults",
            "overridable",
            "prompt_versions_available",
            "api_key_set",
            "api_key_hint",
        ):
            with self.subTest(key=key):
                self.assertIn(key, payload, f"GET /api/settings 缺少契约 §11.2 冻结字段：{key}")
        self.assertIsInstance(payload["overridable"], list)
        for key in READONLY_KEYS:
            with self.subTest(readonly=key):
                self.assertIn(key, payload["readonly"], f"readonly 缺少 {key}")


class ApiKeyLifecycleTests(SettingsApiTestBase):
    """红线 ③：空串清除；不传保持。"""

    def test_empty_string_clears_api_key(self):
        self.assertEqual(self.put({"api_key": SECRET_KEY})[0], 200)
        self.assertIs(self.get_settings().get("api_key_set"), True)
        status, _data, text = self.put({"api_key": ""})
        self.assertEqual(status, 200, msg=f"清除 api_key 失败：{text[:300]}")
        self.assertIs(
            self.get_settings().get("api_key_set"), False, "api_key=\"\" 未清除密钥"
        )

    def test_omitting_api_key_keeps_previous_value(self):
        """最容易实现错的一条：前端回填时不传 api_key，不得被误清空。"""
        self.assertEqual(self.put({"api_key": SECRET_KEY})[0], 200)
        hint_before = self.get_settings().get("api_key_hint")
        status, _data, text = self.put({"temperature": 1.1})
        self.assertEqual(status, 200, msg=f"更新其它字段失败：{text[:300]}")
        payload = self.get_settings()
        self.assertIs(
            payload.get("api_key_set"),
            True,
            "PUT 未包含 api_key 时密钥被误清空（应保持原值）",
        )
        self.assertEqual(
            payload.get("api_key_hint"),
            hint_before,
            "不传 api_key 时掩码发生变化，说明密钥本身被改写（应原值保持）",
        )
        self.assertAlmostEqual(self.effective("temperature"), 1.1)

    def test_other_fields_survive_unrelated_update(self):
        self.assertEqual(self.put({"max_tokens": 4096, "enable_ocr": "always"})[0], 200)
        self.assertEqual(self.put({"temperature": 0.5})[0], 200)
        self.assertEqual(self.effective("max_tokens"), 4096)
        self.assertEqual(self.effective("enable_ocr"), "always")


class ValidationTests(SettingsApiTestBase):
    """红线：越界值必须 400 且 fields 指名到具体字段。"""

    CASES = [
        ({"temperature": 9}, "temperature"),
        ({"max_workers": 99}, "max_workers"),
        ({"enable_ocr": "x"}, "enable_ocr"),
        ({"default_prompt_version": "v9.9"}, "default_prompt_version"),
        ({"redo_max_retries": -1}, "redo_max_retries"),
        ({"base_url": "ftp://x"}, "base_url"),
    ]

    def test_out_of_range_values_return_400_with_field_errors(self):
        for payload, field in self.CASES:
            with self.subTest(field=field, payload=payload):
                status, data, text = self.put(payload)
                self.assertEqual(
                    status, 400, msg=f"{payload} 应被拒绝，实际 {status}：{text[:200]}"
                )
                self.assertIsInstance(data, dict)
                fields = data.get("fields")
                self.assertIsInstance(fields, dict, f"400 响应缺少 fields：{data}")
                self.assertIn(
                    field, fields, f"fields 未指名到具体字段 {field}：{fields}"
                )
                self.assertTrue(str(fields[field]).strip(), f"{field} 的错误文案为空")

    def test_extra_validation_cases(self):
        for payload, field in [
            ({"max_tokens": 10}, "max_tokens"),
            ({"agent_timeout": 0}, "agent_timeout"),
            ({"timeout_retries": 9}, "timeout_retries"),
            ({"mode": "hybrid"}, "mode"),
            ({"model": ""}, "model"),
        ]:
            with self.subTest(field=field):
                status, data, _text = self.put(payload)
                self.assertEqual(status, 400, msg=f"{payload} 应被拒绝")
                self.assertIn(field, (data or {}).get("fields") or {})

    def test_invalid_value_does_not_change_effective_settings(self):
        before = self.effective("temperature")
        self.put({"temperature": 9})
        self.assertEqual(self.effective("temperature"), before, "非法写入污染了生效配置")

    def test_boundary_values_are_accepted(self):
        for payload in [
            {"temperature": 0},
            {"temperature": 2},
            {"max_tokens": 256},
            {"max_tokens": 32000},
            {"agent_timeout": 1},
            {"agent_timeout": 600},
            {"timeout_retries": 0},
            {"timeout_retries": 5},
            {"redo_max_retries": 0},
            {"redo_max_retries": 5},
            {"max_workers": 1},
            {"max_workers": 16},
        ]:
            with self.subTest(payload=payload):
                status, data, text = self.put(payload)
                self.assertEqual(
                    status, 200, msg=f"边界值 {payload} 应被接受，实际 {status}：{text[:200]}"
                )


class ReadonlyFieldTests(SettingsApiTestBase):
    """第 5 条：db_path / store_kind 只读。"""

    def test_writing_readonly_fields_returns_400(self):
        for payload, field in [
            ({"db_path": "/tmp/evil.db"}, "db_path"),
            ({"store_kind": "memory"}, "store_kind"),
        ]:
            with self.subTest(field=field):
                status, data, text = self.put(payload)
                self.assertEqual(status, 400, msg=f"只读字段 {field} 写入应 400：{text[:200]}")
                blob = json.dumps(data, ensure_ascii=False)
                self.assertIn(field, blob, f"错误信息未指明只读字段 {field}：{blob[:200]}")

    def test_readonly_values_are_still_reported(self):
        payload = self.get_settings()
        self.assertTrue(payload["readonly"].get("db_path"), "readonly.db_path 不应为空")
        self.assertTrue(payload["readonly"].get("store_kind"), "readonly.store_kind 不应为空")


class ResetTests(SettingsApiTestBase):
    """第 6 条：reset 恢复默认。"""

    def test_reset_restores_frozen_defaults(self):
        self.assertEqual(
            self.put(
                {
                    "temperature": 1.7,
                    "max_tokens": 8192,
                    "max_workers": 12,
                    "enable_ocr": "never",
                    "parallel": False,
                    "redo_max_retries": 4,
                    "api_key": SECRET_KEY,
                }
            )[0],
            200,
        )
        self.assertAlmostEqual(self.effective("temperature"), 1.7)
        status, _data, text = self.call("POST", "/api/settings/reset")
        self.assertEqual(status, 200, msg=f"reset 失败：{text[:300]}")
        settings = self.get_settings().get("settings") or {}
        for key, expected in FROZEN_DEFAULTS.items():
            with self.subTest(key=key):
                self.assertEqual(
                    settings.get(key), expected, f"reset 后 {key} 未回到默认值 {expected!r}"
                )
        self.assertIs(self.get_settings().get("api_key_set"), False, "reset 未清除密钥覆盖")

    def test_reset_is_idempotent(self):
        self.call("POST", "/api/settings/reset")
        status, _data, _text = self.call("POST", "/api/settings/reset")
        self.assertEqual(status, 200)


@unittest.skipUnless(API_SETTINGS_READY, API_SKIP)
@unittest.skipUnless(HAS_ENGINE, "离线引擎未就绪，无法验证设置是否真的进入流水线")
class SettingsTakeEffectTests(SettingsApiTestBase):
    """红线 ②：PUT 的合法值必须真的被下一次审核使用（最重要的回归）。"""

    def test_config_object_carries_persisted_settings(self):
        self.assertEqual(
            self.put(
                {
                    "mode": "offline",
                    "temperature": 1.3,
                    "max_workers": 2,
                    "parallel": False,
                    "prompt_versions": {"风险识别与分级Agent": "v1.0"},
                    "default_prompt_version": "v1.0",
                }
            )[0],
            200,
        )
        config = webapp_api.get_context().config()
        self.assertAlmostEqual(config.temperature, 1.3, msg="temperature 未进入 Config")
        self.assertEqual(config.max_workers, 2, msg="max_workers 未进入 Config")
        self.assertIs(config.parallel, False, msg="parallel 未进入 Config")
        self.assertEqual(
            config.version_for("风险识别与分级Agent"), "v1.0", "prompt_versions 未进入 Config"
        )
        self.assertIs(config.offline, True, "mode=offline 必须等价于 Config.offline=True")

    def test_next_pipeline_run_uses_new_settings(self):
        from contract_review.orchestrator import Orchestrator

        self.assertEqual(
            self.put(
                {
                    "mode": "offline",
                    "temperature": 1.3,
                    "parallel": False,
                    "max_workers": 2,
                    "prompt_versions": {"风险识别与分级Agent": "v1.0"},
                    "default_prompt_version": "v1.0",
                }
            )[0],
            200,
        )
        config = webapp_api.get_context().config()
        out_dir = Path(self._tmp.name) / "run_out"
        result = Orchestrator(config).run(
            CONTRACT_TEXT, filename="settings_effect.txt", out_dir=str(out_dir)
        )
        summary_path = out_dir / "run_summary.json"
        self.assertTrue(summary_path.exists(), "run_summary.json 未落盘")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))

        self.assertAlmostEqual(
            summary["config"]["temperature"], 1.3, msg="run_summary.config.temperature 未生效"
        )
        self.assertEqual(
            summary["config"]["max_workers"], 2, msg="run_summary.config.max_workers 未生效"
        )
        self.assertIs(
            summary["config"]["parallel"], False, msg="run_summary.config.parallel 未生效"
        )
        self.assertIs(summary["config"]["offline"], True)
        self.assertEqual(
            summary["prompt_versions"].get("风险识别与分级Agent"),
            "v1.0",
            msg="run_summary.prompt_versions 未生效",
        )

        risk_path = out_dir / "05_risk.json"
        self.assertTrue(risk_path.exists(), "05_risk.json 未落盘（RISK 未执行）")
        risk_envelope = json.loads(risk_path.read_text(encoding="utf-8"))
        self.assertEqual(
            risk_envelope.get("prompt_version"),
            "v1.0",
            msg="风险 Agent 实际使用的提示词版本不是设置里的 v1.0 —— 设置没进流水线",
        )

    def test_api_review_uses_new_settings(self):
        """走 HTTP 路径复核一次：API 也必须用新配置。"""
        self.assertEqual(
            self.put(
                {
                    "mode": "offline",
                    "prompt_versions": {"风险识别与分级Agent": "v1.0"},
                    "default_prompt_version": "v1.0",
                }
            )[0],
            200,
        )
        status, created, text = self.call(
            "POST", "/api/review", {"text": CONTRACT_TEXT, "filename": "api_settings.txt"}
        )
        self.assertEqual(status, 200, msg=f"POST /api/review 失败：{text[:300]}")
        review_id = created["review_id"]
        status, record, text = self.call("GET", f"/api/review/{review_id}")
        self.assertEqual(status, 200, msg=text[:300])
        self.assertEqual(
            record.get("prompt_versions", {}).get("风险识别与分级Agent"),
            "v1.0",
            "API 审核记录里的 prompt_versions 未反映设置",
        )
        risk_envelope = (record.get("envelopes") or {}).get("风险识别与分级Agent") or {}
        self.assertEqual(
            risk_envelope.get("prompt_version"),
            "v1.0",
            "API 审核时风险 Agent 使用的版本不是设置值 —— 设置未进入流水线",
        )

    def test_reset_makes_next_run_use_defaults_again(self):
        from contract_review.orchestrator import Orchestrator

        self.put({"default_prompt_version": "v1.0", "temperature": 1.9})
        self.call("POST", "/api/settings/reset")
        config = webapp_api.get_context().config()
        self.assertAlmostEqual(config.temperature, 0.2, msg="reset 后 Config 未回到默认 temperature")
        out_dir = Path(self._tmp.name) / "run_after_reset"
        Orchestrator(config).run(CONTRACT_TEXT, filename="after_reset.txt", out_dir=str(out_dir))
        summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(summary["config"]["temperature"], 0.2)


class PersistenceTests(SettingsApiTestBase):
    """第 7 条：持久化跨 Store 重开仍生效。"""

    def test_settings_survive_context_reopen(self):
        self.assertEqual(self.put({"temperature": 1.4, "max_workers": 7})[0], 200)
        # 重新配置同一个库路径 = 新建 WebContext + 新 Store（跨重开）
        webapp_api.configure(db_path=self.db_path, offline=True)
        payload = self.get_settings()
        self.assertAlmostEqual(
            (payload.get("settings") or {}).get("temperature"),
            1.4,
            msg="重开 Store 后 temperature 丢失",
        )
        self.assertEqual((payload.get("settings") or {}).get("max_workers"), 7)

    def test_api_key_set_flag_survives_reopen(self):
        self.assertEqual(self.put({"api_key": SECRET_KEY})[0], 200)
        webapp_api.configure(db_path=self.db_path, offline=True)
        self.assertIs(self.get_settings().get("api_key_set"), True, "重开后 api_key_set 丢失")

    def test_setting_is_really_written_to_sqlite(self):
        """机制级校验：设置必须落在 SQLite settings 表，而不是只存在进程内。

        否则「跨重开仍生效」可能因为进程内兜底而假过。
        """
        if not STORE_SETTINGS_READY:
            self.skipTest("Store 设置方法未就绪，无法直接校验落库")
        self.assertEqual(self.put({"max_workers": 9, "enable_ocr": "never"})[0], 200)
        store = Store(self.db_path)
        self.addCleanup(store.close)
        stored = store.list_settings()
        self.assertEqual(
            stored.get("max_workers"), 9, "设置未写入 SQLite settings 表（可能只存在进程内）"
        )
        self.assertEqual(stored.get("enable_ocr"), "never")

    def test_reset_clears_sqlite_rows(self):
        if not STORE_SETTINGS_READY:
            self.skipTest("Store 设置方法未就绪，无法直接校验落库")
        self.assertEqual(self.put({"max_workers": 9})[0], 200)
        self.call("POST", "/api/settings/reset")
        store = Store(self.db_path)
        self.addCleanup(store.close)
        self.assertEqual(store.list_settings(), {}, "reset 未清空 SQLite 里的设置行")


@unittest.skipUnless(STORE_SETTINGS_READY, STORE_SKIP)
class StoreSettingsTests(unittest.TestCase):
    """第 7 条（Store 层）：冻结签名的行为。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="settings_store_")
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "app.db")

    def test_save_list_delete_clear_round_trip(self):
        store = Store(self.db_path)
        self.addCleanup(store.close)
        self.assertEqual(store.list_settings(), {})
        store.save_setting("temperature", 1.5)
        store.save_setting("parallel", False)
        store.save_setting("prompt_versions", {"风险识别与分级Agent": "v1.0"})
        stored = store.list_settings()
        self.assertAlmostEqual(stored["temperature"], 1.5)
        self.assertIs(stored["parallel"], False)
        self.assertEqual(stored["prompt_versions"], {"风险识别与分级Agent": "v1.0"})

        store.delete_setting("parallel")
        self.assertNotIn("parallel", store.list_settings())
        store.delete_setting("不存在的键")  # 不存在不报错

        removed = store.clear_settings()
        self.assertIsInstance(removed, int)
        self.assertEqual(store.list_settings(), {})

    def test_save_setting_overwrites(self):
        store = Store(self.db_path)
        self.addCleanup(store.close)
        store.save_setting("max_tokens", 1000)
        store.save_setting("max_tokens", 2000)
        self.assertEqual(store.list_settings()["max_tokens"], 2000)

    def test_settings_survive_store_reopen(self):
        first = Store(self.db_path)
        first.save_setting("temperature", 1.25)
        first.close()
        second = Store(self.db_path)
        self.addCleanup(second.close)
        self.assertAlmostEqual(second.list_settings()["temperature"], 1.25)

    def test_settings_table_is_in_schema(self):
        import contract_review.store as store_module

        ddl = store_module.schema_sql()
        self.assertIn("settings", ddl, "schema_sql() 未包含 settings 表")
        notes = getattr(store_module, "MIGRATION_NOTES", "") or ""
        self.assertIn("settings", notes, "migration_notes 未增补 settings 表")


@unittest.skipUnless(STORE_SETTINGS_READY and MEMORY_SETTINGS_READY, MEMORY_SKIP)
class MemoryStoreSettingsTests(unittest.TestCase):
    """第 8 条（Store 层）：MemoryStore 与 Store 同签名同语义（契约 §11.3）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="settings_memory_")
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "app.db")

    @staticmethod
    def _sequence(store):
        observed = [store.list_settings()]
        store.save_setting("temperature", 1.5)
        store.save_setting("prompt_versions", {"风险识别与分级Agent": "v1.0"})
        observed.append(store.list_settings())
        store.delete_setting("temperature")
        observed.append(store.list_settings())
        observed.append(store.clear_settings())
        observed.append(store.list_settings())
        return observed

    def test_memory_store_matches_sqlite_semantics(self):
        sqlite_store = Store(self.db_path)
        self.addCleanup(sqlite_store.close)
        memory_store = webapp_api.MemoryStore()
        self.assertEqual(
            self._sequence(sqlite_store),
            self._sequence(memory_store),
            "MemoryStore 与 Store 的设置语义不一致",
        )

    def test_memory_store_prompt_versions_is_json_round_tripped(self):
        memory_store = webapp_api.MemoryStore()
        payload = {"风险识别与分级Agent": "v1.0", "报告生成Agent": "v1.1"}
        memory_store.save_setting("prompt_versions", payload)
        self.assertEqual(memory_store.list_settings()["prompt_versions"], payload)


@unittest.skipUnless(API_SETTINGS_READY, API_SKIP)
class BackendParityTests(SettingsApiTestBase):
    """第 8 条（HTTP 层）：MemoryStore 与 Store 行为一致。"""

    SEQUENCE = [
        ("GET", "/api/settings", None),
        ("PUT", "/api/settings", {"temperature": 1.5, "max_workers": 6}),
        ("GET", "/api/settings", None),
        ("PUT", "/api/settings", {"temperature": 9}),
        ("PUT", "/api/settings", {"db_path": "/tmp/x.db"}),
        ("POST", "/api/settings/reset", None),
        ("GET", "/api/settings", None),
    ]

    def _run_sequence(self):
        observed = []
        for method, path, payload in self.SEQUENCE:
            status, data, _text = self.call(method, path, payload)
            entry = {"status": status}
            if isinstance(data, dict):
                if "fields" in data:
                    entry["fields"] = sorted((data.get("fields") or {}).keys())
                settings = data.get("settings")
                if isinstance(settings, dict):
                    entry["temperature"] = settings.get("temperature")
                    entry["max_workers"] = settings.get("max_workers")
                if "api_key_set" in data:
                    entry["api_key_set"] = data.get("api_key_set")
            observed.append(entry)
        return observed

    def test_memory_store_matches_sqlite_store(self):
        if not STORE_IMPORTED:
            self.skipTest("MemoryStore 对比需要 contract_review.store 可用（用于判定 sqlite 路径）")
        sqlite_observed = self._run_sequence()

        memory_store = webapp_api.MemoryStore()
        webapp_api.configure(db_path=self.db_path, offline=True, store=memory_store)
        memory_observed = self._run_sequence()

        self.assertEqual(
            sqlite_observed, memory_observed, "MemoryStore 与 Store 的设置行为不一致"
        )

    def test_memory_store_reports_memory_kind(self):
        memory_store = webapp_api.MemoryStore()
        webapp_api.configure(db_path=self.db_path, offline=True, store=memory_store)
        payload = self.get_settings()
        self.assertEqual(payload["readonly"].get("store_kind"), "memory")


@unittest.skipUnless(API_SETTINGS_READY, API_SKIP)
class TestLlmEndpointTests(SettingsApiTestBase):
    """第 9 条：离线模式 test-llm 返回 ok=true + note，且零网络请求。"""

    def test_offline_test_llm_returns_ok_and_note(self):
        self.assertEqual(self.put({"mode": "offline"})[0], 200)
        with mock.patch(
            "urllib.request.urlopen", side_effect=AssertionError("不应发起网络请求")
        ) as urlopen_spy:
            status, data, text = self.call("POST", "/api/settings/test-llm")
        self.assertEqual(status, 200, msg=f"test-llm 失败：{text[:300]}")
        self.assertIsInstance(data, dict)
        for key in ("ok", "mode", "model", "latency_ms", "error", "note"):
            with self.subTest(key=key):
                self.assertIn(key, data, f"test-llm 响应缺少冻结字段 {key}")
        self.assertIs(data["ok"], True, f"离线模式 test-llm 应返回 ok=true：{data}")
        self.assertTrue(
            (data.get("note") or "").strip(), "离线模式必须给出 note 说明未调用外部服务"
        )
        self.assertIn("离线", data["note"])
        self.assertFalse(urlopen_spy.called, "离线模式 test-llm 发起了网络请求")

    def test_offline_test_llm_does_not_construct_online_client(self):
        self.assertEqual(self.put({"mode": "offline"})[0], 200)
        with mock.patch(
            "contract_review.llm.OpenAICompatibleClient.generate",
            side_effect=AssertionError("离线模式不得调用在线客户端"),
        ) as generate_spy:
            status, _data, text = self.call("POST", "/api/settings/test-llm")
        self.assertEqual(status, 200, msg=text[:300])
        self.assertFalse(generate_spy.called, "离线模式 test-llm 调用了在线 LLM 客户端")

    def test_offline_test_llm_stays_offline_even_with_key(self):
        """契约 §11.1：mode=offline 时即使有 key 也强制离线。"""
        self.assertEqual(self.put({"mode": "offline", "api_key": SECRET_KEY})[0], 200)
        with mock.patch(
            "urllib.request.urlopen", side_effect=AssertionError("不应发起网络请求")
        ) as urlopen_spy:
            status, data, _text = self.call("POST", "/api/settings/test-llm")
        self.assertEqual(status, 200)
        self.assertIs(data["ok"], True)
        self.assertFalse(urlopen_spy.called)


# ---------------------------------------------------------------------------
# 第 10 条：UI 钩子与控件 id（DOM 桩）
# ---------------------------------------------------------------------------
SETTINGS_UI_SCENARIO = r"""
loadApp();
const ids = CONFIG.settingsIds || [];
setFetch((url) => {
  if (url.includes('/api/settings')) {
    return makeResponse(200, {
      settings: {}, readonly: { db_path: 'out/app.db', store_kind: 'sqlite', version: '1.0.0' },
      defaults: {}, overridable: [], prompt_versions_available: {},
      api_key_set: false, api_key_hint: '',
    });
  }
  return makeResponse(200, {});
});
fireEvent(doc, 'DOMContentLoaded');
await sleep(200);

const s = winObj.__settings;
const panel = doc.getElementById('settings-panel');
const present = {};
ids.forEach((id) => { present[id] = !!doc.getElementById(id); });

const report = {
  hasSettings: !!s,
  hookTypes: s ? Object.fromEntries(Object.entries(s).map(([k, v]) => [k, typeof v])) : {},
  present,
  panelFound: !!panel,
  panelHiddenInitially: panel ? panel.classList.contains('hidden') : null,
  isOpenInitially: s && s.isOpen ? s.isOpen() : null,
};

if (s && s.open) s.open();
await sleep(100);
report.afterOpen = {
  isOpen: s.isOpen ? s.isOpen() : null,
  panelHidden: panel ? panel.classList.contains('hidden') : null,
  ariaHidden: panel ? panel.getAttribute('aria-hidden') : null,
};

fireEvent(doc, 'keydown', { key: 'Escape' });
await sleep(100);
report.afterEscape = {
  isOpen: s.isOpen ? s.isOpen() : null,
  panelHidden: panel ? panel.classList.contains('hidden') : null,
};

if (s && s.open) s.open();
await sleep(60);
if (s && s.close) s.close();
await sleep(60);
report.afterClose = {
  isOpen: s.isOpen ? s.isOpen() : null,
  panelHidden: panel ? panel.classList.contains('hidden') : null,
};

if (s && s.load) {
  try { await s.load(); report.loadResolved = true; }
  catch (e) { report.loadResolved = false; report.loadError = String(e); }
}
report.errors = errors.slice();
emit(report);
"""


@unittest.skipUnless(UI_DOM_READY, UI_DOM_SKIP)
class SettingsDomStructureTests(unittest.TestCase):
    """第 10 条（静态部分）：控件 id 与入口必须存在。"""

    def test_all_frozen_ids_exist(self):
        for element_id in SETTINGS_ALL_IDS:
            with self.subTest(id=element_id):
                self.assertIn(
                    f'id="{element_id}"',
                    HTML_TEXT,
                    msg=f"index.html 缺少契约 §11.4 冻结的控件 id：{element_id}",
                )

    def test_settings_button_mentions_settings(self):
        import re as _re

        match = _re.search(r'id="settings-btn"[^>]*>([^<]*)<', HTML_TEXT)
        self.assertIsNotNone(match, "找不到 #settings-btn 的标签文本")
        self.assertIn("设置", match.group(1) or "", "#settings-btn 文案应含「设置」")

    def test_panel_is_hidden_by_default(self):
        import re as _re

        match = _re.search(r'<[^>]*id="settings-panel"[^>]*>', HTML_TEXT)
        self.assertIsNotNone(match, "找不到 #settings-panel 标签")
        self.assertIn("hidden", match.group(0), "#settings-panel 默认应带 hidden")

    def test_existing_ids_not_removed(self):
        for element_id in ["submit-btn", "file-input", "text-input", "result-root", "history-table"]:
            with self.subTest(id=element_id):
                self.assertIn(f'id="{element_id}"', HTML_TEXT, f"设置改造误删了 {element_id}")


@unittest.skipUnless(UI_DOM_READY and UI_JS_READY, UI_JS_SKIP)
@unittest.skipUnless(NODE, "未检测到 node，无法运行 DOM 桩行为测试")
class SettingsUiHookTests(unittest.TestCase):
    """第 10 条（行为部分）：__settings 钩子与开闭/aria 行为。"""

    @classmethod
    def setUpClass(cls):
        cls.result = run_scenario(
            SETTINGS_UI_SCENARIO, extra_config={"settingsIds": SETTINGS_ALL_IDS}
        )

    def test_app_js_runs_without_errors(self):
        self.assertEqual(self.result["errors"], [], msg=f"运行期异常：{self.result['errors']}")

    def test_hooks_are_complete(self):
        self.assertTrue(self.result["hasSettings"], "window.__settings 未暴露")
        for hook in SETTINGS_HOOKS:
            with self.subTest(hook=hook):
                self.assertEqual(
                    self.result["hookTypes"].get(hook),
                    "function",
                    msg=f"__settings.{hook} 不是函数（keys={sorted(self.result['hookTypes'])}）",
                )

    def test_all_control_ids_present_in_dom(self):
        present = self.result["present"]
        for element_id in SETTINGS_ALL_IDS:
            with self.subTest(id=element_id):
                self.assertTrue(present.get(element_id), f"DOM 中找不到 #{element_id}")

    def test_panel_opens_and_closes(self):
        self.assertIs(self.result["isOpenInitially"], False, "面板初始应为关闭")
        self.assertIs(self.result["afterOpen"]["isOpen"], True, "open() 后面板未打开")
        self.assertIs(self.result["afterOpen"]["panelHidden"], False, "open() 后仍带 hidden 类")
        self.assertEqual(
            self.result["afterOpen"]["ariaHidden"], "false", "面板打开时 aria-hidden 应为 false"
        )
        self.assertIs(self.result["afterClose"]["isOpen"], False, "close() 后面板未关闭")

    def test_escape_closes_panel(self):
        self.assertIs(self.result["afterEscape"]["isOpen"], False, "Esc 未关闭设置面板")
        self.assertIs(self.result["afterEscape"]["panelHidden"], True, "Esc 后面板未隐藏")

    def test_load_hook_resolves(self):
        self.assertIs(self.result.get("loadResolved"), True, f"load() 失败：{self.result.get('loadError')}")


if __name__ == "__main__":
    unittest.main()
