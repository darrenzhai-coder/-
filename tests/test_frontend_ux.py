"""tests/test_frontend_ux.py —— 前端用户逻辑修复的回归（防止"能打开但回不去"）。

对应 Lead 冻结的接口：
- DOM：`#result-toolbar`（含 `#result-back-btn`、`#result-origin`、`#result-top-link`）、`#history-error`
- JS ：`window.__ui = { closeResult, isResultVisible, origin, setOrigin }`；`openReview(id, origin)`，
       origin ∈ {'history','upload'}
- CSS：`#result-root` 与 `#result-root > .card` 含 `scroll-margin-top`（顶栏 sticky 会遮挡锚点）

断言分层（web-dev 分文件提交，任何一层缺失只跳过该层，已提交的那层必须真实通过）：
  1. 结构（index.html）：新增工具条/错误位存在、且在 `#result-root` 内；既有 id 一个不丢
  2. CSS：sticky 顶栏是"为什么需要 scroll-margin-top"的依据；scroll-margin-top 存在且 ≥60px；
          `.busy-bar` 不得靠 opacity:0 隐藏
  3. 行为（内嵌 Node DOM 桩，真实执行 app.js + 真实审核记录）：历史查看→可见+来源=history、
         关闭→隐藏、Escape→关闭、历史加载失败可见、提交加载态与恢复、reduced-motion 兜底
  4. 负向对照：证明"关闭"断言不是恒真（未调用 closeResult 时必须为可见）

纪律：不改 webapp/；实现有问题如实报失败并给出复现命令。
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from tests._dom_stub import (
    CSS_PATH,
    HTML_PATH,
    JS_PATH,
    NODE,
    css_rules,
    parse_html,
    read_text,
    run_scenario,
)

CSS_TEXT = read_text(CSS_PATH)
JS_TEXT = read_text(JS_PATH)
HTML_TEXT = read_text(HTML_PATH)

# 分层 guard
DOM_READY = "result-toolbar" in HTML_TEXT
CSS_READY = "scroll-margin-top" in CSS_TEXT
JS_READY = "__ui" in JS_TEXT
DOM_SKIP = "工具条 DOM 尚未提交：index.html 无 #result-toolbar（web-dev 提交后本组自动启用）"
CSS_SKIP = "scroll-margin-top 尚未提交（web-dev 提交后本组自动启用）"
JS_SKIP = "前端修复 JS 尚未提交：app.js 无 window.__ui（web-dev 提交后本组自动启用）"

# 既有 API/SPA 测试依赖的 id，动效与本次改造都不得删除
LEGACY_IDS = [
    "submit-btn",
    "file-input",
    "text-input",
    "revise-btn",
    "refresh-metrics",
    "refresh-history",
    "history-table",
    "result-root",
]

NEW_TOOLBAR_IDS = ["result-toolbar", "result-back-btn", "result-origin", "history-error"]

CONTRACT_TEXT = """采购合同

甲方：杭州示例科技有限公司
乙方：宁波样板服务器有限公司

第1条 标的：甲方向乙方采购机架式服务器 10 台。
第2条 合同金额：本合同总金额为人民币壹佰万元整。
第3条 履行期限：乙方应于 2026 年 6 月 30 日前完成交付。
第4条 违约责任：乙方逾期交付的，应承担无限赔偿责任。
第5条 争议解决：因本合同引起的争议，提交甲方所在地人民法院诉讼解决。
"""


# ---------------------------------------------------------------------------
# HTML 结构工具
# ---------------------------------------------------------------------------
def dom_index() -> dict:
    return parse_html(HTML_TEXT)


def find_nodes(root: dict, predicate):
    found = []

    def walk(node):
        if predicate(node):
            found.append(node)
        for child in node.get("children", []):
            walk(child)

    walk(root)
    return found


def node_by_id(root: dict, element_id: str):
    matches = find_nodes(root, lambda n: n.get("attrs", {}).get("id") == element_id)
    return matches[0] if matches else None


def is_descendant_of(root: dict, child_id: str, ancestor_id: str) -> bool:
    """child_id 是否位于 ancestor_id 子树内。"""
    ancestors = find_nodes(root, lambda n: n.get("attrs", {}).get("id") == ancestor_id)
    if not ancestors:
        return False
    return bool(find_nodes(ancestors[0], lambda n: n.get("attrs", {}).get("id") == child_id))


def rule_bodies(selector_needles, *, all_needles=True):
    """返回选择器命中 needle 的规则体列表。all_needles=True 时要求全部命中。"""
    bodies = []
    for selector, body in css_rules(CSS_TEXT):
        parts = [part.strip() for part in selector.split(",")]
        for part in parts:
            hits = [needle in part for needle in selector_needles]
            if (all(hits) if all_needles else any(hits)):
                bodies.append((part, body))
    return bodies


def scroll_margin_px(selector_needles, *, all_needles=True):
    """返回匹配规则里的 scroll-margin-top 像素值（取最大值），无则 None。"""
    values = []
    for _selector, body in rule_bodies(selector_needles, all_needles=all_needles):
        for match in re.finditer(r"scroll-margin-top\s*:\s*([\d.]+)px", body):
            values.append(float(match.group(1)))
    return max(values) if values else None


# ---------------------------------------------------------------------------
# 1. 结构断言
# ---------------------------------------------------------------------------
@unittest.skipUnless(DOM_READY, DOM_SKIP)
class ResultToolbarStructureTests(unittest.TestCase):
    def test_new_elements_exist(self):
        for element_id in NEW_TOOLBAR_IDS:
            with self.subTest(id=element_id):
                self.assertIn(
                    f'id="{element_id}"',
                    HTML_TEXT,
                    msg=f"index.html 缺少本次修复要求的新增元素：{element_id}",
                )

    def test_new_elements_are_in_parsed_dom(self):
        root = dom_index()
        for element_id in NEW_TOOLBAR_IDS:
            with self.subTest(id=element_id):
                self.assertIsNotNone(
                    node_by_id(root, element_id), f"解析后 DOM 中找不到 #{element_id}"
                )

    def test_toolbar_sits_inside_result_root(self):
        """工具条必须在结果区内，否则"打开结果后返回"无从点击。"""
        root = dom_index()
        self.assertTrue(
            is_descendant_of(root, "result-toolbar", "result-root"),
            "#result-toolbar 不在 #result-root 内",
        )

    def test_back_button_and_origin_are_inside_toolbar(self):
        root = dom_index()
        for element_id in ("result-back-btn", "result-origin", "result-top-link"):
            with self.subTest(id=element_id):
                self.assertTrue(
                    is_descendant_of(root, element_id, "result-toolbar"),
                    f"#{element_id} 不在 #result-toolbar 内",
                )

    def test_back_button_has_visible_label(self):
        match = re.search(r'id="result-back-btn"[^>]*>([^<]*)<', HTML_TEXT)
        self.assertIsNotNone(match, "找不到 #result-back-btn 的标签文本")
        self.assertTrue(
            (match.group(1) or "").strip(), "#result-back-btn 没有可见文案（用户不知道能返回）"
        )

    def test_history_error_placeholder_exists(self):
        self.assertIn('id="history-error"', HTML_TEXT)
        self.assertIn('id="history-empty"', HTML_TEXT)


class LegacyIdCompatibilityTests(unittest.TestCase):
    """本次改造不得删掉既有 SPA/API 测试依赖的 id（与是否已修复无关，始终生效）。"""

    def test_legacy_ids_still_present_in_text(self):
        for element_id in LEGACY_IDS:
            with self.subTest(id=element_id):
                self.assertIn(
                    f'id="{element_id}"', HTML_TEXT, msg=f"改造误删了关键 DOM id：{element_id}"
                )

    def test_legacy_ids_still_present_in_parsed_dom(self):
        root = dom_index()
        for element_id in LEGACY_IDS:
            with self.subTest(id=element_id):
                self.assertIsNotNone(node_by_id(root, element_id), f"#{element_id} 不在 DOM 中")


# ---------------------------------------------------------------------------
# 2. CSS 断言
# ---------------------------------------------------------------------------
class TopbarStickyBasisTests(unittest.TestCase):
    def test_topbar_is_sticky(self):
        """因果依据：顶栏 sticky 会遮挡 scrollIntoView(block:'start') 的目标，
        因此结果区/卡片必须设置 scroll-margin-top 让锚点落在顶栏之下。"""
        bodies = rule_bodies([".topbar"])
        sticky = [
            body for _selector, body in bodies if re.search(r"position\s*:\s*sticky", body)
        ]
        self.assertTrue(
            sticky, "顶栏不是 position: sticky —— 若不再是 sticky，scroll-margin-top 的依据需重新评估"
        )


@unittest.skipUnless(CSS_READY, CSS_SKIP)
class ScrollAnchorTests(unittest.TestCase):
    def test_result_root_has_effective_scroll_margin(self):
        value = scroll_margin_px(["#result-root"])
        self.assertIsNotNone(value, "#result-root 缺少 scroll-margin-top")
        self.assertGreaterEqual(
            value, 60.0, f"#result-root 的 scroll-margin-top={value}px 不足以避开 sticky 顶栏"
        )

    def test_result_root_cards_have_scroll_margin(self):
        value = scroll_margin_px(["#result-root", ".card"])
        self.assertIsNotNone(value, "#result-root > .card 缺少 scroll-margin-top")
        self.assertGreaterEqual(value, 60.0, f"#result-root > .card 的 scroll-margin-top={value}px 过小")


@unittest.skipUnless(CSS_READY, CSS_SKIP)
class BusyBarCssTests(unittest.TestCase):
    def test_busy_bar_is_defined(self):
        self.assertTrue(rule_bodies([".busy-bar"]), "style.css 未定义 .busy-bar")

    def test_busy_bar_is_not_hidden_by_opacity(self):
        """加载态指示器不得靠 opacity:0 隐藏（reduce 下会变成完全看不见）。"""
        offenders = []
        for selector, body in rule_bodies([".busy-bar"], all_needles=False):
            if re.search(r"opacity\s*:\s*0(?![\d.])", body):
                offenders.append((selector, body.strip()))
        self.assertEqual(offenders, [], f".busy-bar 规则里出现 opacity:0：{offenders}")

    def test_busy_bar_has_static_text_fallback(self):
        """reduce 下动画关闭时，必须有静态文案说明"正在审核"。"""
        self.assertTrue(
            rule_bodies([".busy-text"]) or rule_bodies([".busy-bar-fill"]),
            ".busy-bar 缺少静态文案/静态填充兜底",
        )


# ---------------------------------------------------------------------------
# 3. 行为断言（Node DOM 桩）
# ---------------------------------------------------------------------------
UX_SCENARIO = r"""
loadApp();
const ui = winObj.__ui;
const RECORD = CONFIG.record || {};
const byId = (id) => doc.getElementById(id);
const textOf = (id) => { const el = byId(id); return el ? String(el.textContent || '') : null; };
const classesOf = (id) => { const el = byId(id); return el ? String(el.className || '') : null; };
const hasHidden = (id) => { const el = byId(id); return !!(el && el.classList.contains('hidden')); };
const barCount = () => doc.querySelectorAll('.busy-bar').length;
const styleOf = (id, prop) => { const el = byId(id); return el ? String(el.style[prop] || '') : null; };

const report = {
  hasUi: !!ui,
  uiKeys: ui ? Object.keys(ui) : [],
  uiTypes: ui ? Object.fromEntries(Object.entries(ui).map(([k, v]) => [k, typeof v])) : {},
  recordId: RECORD.review_id || null,
};

let historyMode = 'empty';
setFetch((url, options) => {
  const method = String((options && options.method) || 'GET').toUpperCase();
  if (url.includes('/api/reviews')) {
    if (historyMode === 'error') return makeResponse(500, { error: '加载失败', detail: '数据库不可用' });
    if (historyMode === 'empty') return makeResponse(200, { reviews: [] });
    return makeResponse(200, { reviews: [RECORD] });
  }
  if (url.includes('/api/review/') && method === 'GET') return makeResponse(200, RECORD);
  if (url.includes('/api/review') && method === 'POST') return new Promise(() => {});
  return makeResponse(200, {});
});

// app.js 在 DOMContentLoaded 时绑定全部监听器（含 __ui 钩子所依赖的状态）
fireEvent(doc, 'DOMContentLoaded');
await sleep(150);
report.domReady = doc.readyState;

// A) 历史为空 → "暂无审核记录"
const refresh = byId('refresh-history');
if (refresh) fireEvent(refresh, 'click');
await sleep(150);
report.emptyStateText = textOf('history-empty');

// B) 历史加载 500 → 错误必须可见，且不能再谎称"暂无审核记录"
historyMode = 'error';
if (refresh) fireEvent(refresh, 'click');
await sleep(150);
report.errorText = textOf('history-error');
report.emptyAfterError = {
  text: textOf('history-empty'),
  classes: classesOf('history-empty'),
  inlineDisplay: styleOf('history-empty', 'display'),
  inlineVisibility: styleOf('history-empty', 'visibility'),
};

// C) 历史有 1 行 → 点"查看" → 结果区可见 + 来源=history
historyMode = 'ok';
if (refresh) fireEvent(refresh, 'click');
await sleep(150);
report.historyRows = doc.querySelectorAll('#history-table tbody tr').length;
const viewBtn = doc.querySelector('#history-table button[data-open]');
report.viewButtonFound = !!viewBtn;
if (viewBtn) fireEvent(viewBtn, 'click');
await sleep(400);
report.afterView = {
  visible: ui && ui.isResultVisible ? ui.isResultVisible() : null,
  origin: ui && ui.origin ? ui.origin() : null,
  originText: textOf('result-origin'),
  rootHidden: hasHidden('result-root'),
  rootClasses: classesOf('result-root'),
};
report.visibleBeforeClose = report.afterView.visible;

// D) closeResult() → 结果区隐藏
if (ui && ui.closeResult) ui.closeResult();
await sleep(80);
report.afterClose = {
  visible: ui && ui.isResultVisible ? ui.isResultVisible() : null,
  rootHidden: hasHidden('result-root'),
  rootClasses: classesOf('result-root'),
};

// E) 重新打开 → Escape → 结果区隐藏
if (viewBtn) fireEvent(viewBtn, 'click');
await sleep(400);
report.reopenedVisible = ui && ui.isResultVisible ? ui.isResultVisible() : null;
fireEvent(doc, 'keydown', { key: 'Escape' });
await sleep(80);
report.afterEscape = {
  visible: ui && ui.isResultVisible ? ui.isResultVisible() : null,
  rootHidden: hasHidden('result-root'),
};

// F) setOrigin 钩子
if (ui && ui.setOrigin && ui.origin) {
  ui.setOrigin('upload');
  report.originAfterSet = ui.origin();
}

// G) 加载态：提交挂起 → 按钮文案/进度条；settle 后恢复
const textTab = doc.querySelector('.tab[data-tab="text"]');
if (textTab) fireEvent(textTab, 'click');
const textInput = byId('text-input');
if (textInput) textInput.value = '第1条 标的：甲方向乙方采购服务器一台。';
let releaseSubmit = null;
setFetch((url, options) => {
  const method = String((options && options.method) || 'GET').toUpperCase();
  if (url.includes('/api/review') && method === 'POST') {
    return new Promise((resolve) => {
      releaseSubmit = () => resolve(makeResponse(200, { review_id: RECORD.review_id || 'r-2', state: 'DONE', warnings: [] }));
    });
  }
  if (url.includes('/api/review/') && method === 'GET') return makeResponse(200, RECORD);
  if (url.includes('/api/reviews')) return makeResponse(200, { reviews: [RECORD] });
  return makeResponse(200, {});
});
const submitBtn = byId('submit-btn');
report.submitLabelBefore = submitBtn ? String(submitBtn.textContent || '') : null;
fireEvent(submitBtn, 'click');
await sleep(150);
report.busy = {
  buttonText: submitBtn ? String(submitBtn.textContent || '') : null,
  disabled: !!(submitBtn && submitBtn.disabled),
  busyBars: barCount(),
  statusText: textOf('upload-status'),
  busyText: (doc.querySelector('.busy-text') || { textContent: '' }).textContent,
};
if (releaseSubmit) releaseSubmit();
await sleep(500);
report.afterSettle = {
  buttonText: submitBtn ? String(submitBtn.textContent || '') : null,
  disabled: !!(submitBtn && submitBtn.disabled),
  busyBars: barCount(),
  origin: ui && ui.origin ? ui.origin() : null,
  originText: textOf('result-origin'),
};
emit(report);
"""

UX_SCENARIO_REDUCED = r"""
loadApp();
const ui = winObj.__ui;
const RECORD = CONFIG.record || {};
const byId = (id) => doc.getElementById(id);

setFetch((url, options) => {
  const method = String((options && options.method) || 'GET').toUpperCase();
  if (url.includes('/api/review') && method === 'POST') return new Promise(() => {});
  if (url.includes('/api/reviews')) return makeResponse(200, { reviews: [RECORD] });
  if (url.includes('/api/review/') && method === 'GET') return makeResponse(200, RECORD);
  return makeResponse(200, {});
});

fireEvent(doc, 'DOMContentLoaded');
await sleep(150);

const textTab = doc.querySelector('.tab[data-tab="text"]');
if (textTab) fireEvent(textTab, 'click');
const textInput = byId('text-input');
if (textInput) textInput.value = '第1条 标的：甲方向乙方采购服务器一台。';

const submitBtn = byId('submit-btn');
fireEvent(submitBtn, 'click');
await sleep(150);

const bar = doc.querySelector('.busy-bar');
emit({
  reducedMatch: winObj.matchMedia('(prefers-reduced-motion: reduce)').matches,
  hasUi: !!ui,
  busyBars: doc.querySelectorAll('.busy-bar').length,
  buttonText: submitBtn ? String(submitBtn.textContent || '') : null,
  barClasses: bar ? String(bar.className || '') : null,
  barText: bar ? String(bar.textContent || '') : '',
  inlineOpacity: bar ? String(bar.style.opacity || '') : null,
  inlineVisibility: bar ? String(bar.style.visibility || '') : null,
  inlineDisplay: bar ? String(bar.style.display || '') : null,
  inlineAnimation: bar ? String(bar.style.animation || '') : null,
  busyText: (doc.querySelector('.busy-text') || { textContent: '' }).textContent,
  statusText: (byId('upload-status') || { textContent: '' }).textContent,
});
"""


def build_real_record():
    """用真实离线引擎生成一条审核记录（前端要消费的真实形状）。"""
    if _RUNS.get("record"):
        return _RUNS["record"]
    try:
        from webapp import api
    except ImportError:
        return None
    workdir = tempfile.mkdtemp(prefix="ux_record_")
    try:
        api.configure(db_path=str(Path(workdir) / "app.db"), offline=True)
        status, _headers, body = api.handle(
            "POST",
            "/api/review",
            None,
            {"Content-Type": "application/json"},
            json.dumps({"text": CONTRACT_TEXT}),
        )
        if status != 200:
            return None
        review_id = json.loads(body.decode("utf-8"))["review_id"]
        status, _headers, body = api.handle("GET", f"/api/review/{review_id}")
        if status != 200:
            return None
        return json.loads(body.decode("utf-8"))
    except Exception:
        return None
    finally:
        api.reset()


_RUNS: dict = {}


def ux_run(*, reduced: bool = False) -> dict:
    if reduced not in _RUNS:
        _RUNS[reduced] = run_scenario(
            UX_SCENARIO_REDUCED if reduced else UX_SCENARIO,
            reduced=reduced,
            extra_config={"record": _RUNS.get("record") or {}},
        )
    return _RUNS[reduced]


@unittest.skipUnless(JS_READY, JS_SKIP)
@unittest.skipUnless(NODE, "未检测到 node，无法运行 DOM 桩行为测试")
class UxBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        record = build_real_record()
        if record is None:
            raise unittest.SkipTest(
                "无法用 webapp.api 生成真实审核记录（离线引擎/存储未就绪），行为用例暂不可判定"
            )
        _RUNS["record"] = record
        cls.record = record
        cls.result = ux_run(reduced=False)
        cls.reduced = ux_run(reduced=True)

    def test_app_js_runs_without_errors(self):
        self.assertTrue(self.result["ok"], msg=f"app.js 执行出错：{self.result['errors']}")
        self.assertEqual(self.result["errors"], [], msg="运行期出现未捕获异常")

    def test_ui_hooks_are_complete(self):
        self.assertTrue(self.result["hasUi"], "window.__ui 未暴露")
        for hook in ("closeResult", "isResultVisible", "origin", "setOrigin"):
            with self.subTest(hook=hook):
                self.assertEqual(
                    self.result["uiTypes"].get(hook),
                    "function",
                    msg=f"__ui.{hook} 不是函数（keys={self.result['uiKeys']}）",
                )

    def test_history_view_opens_result_with_history_origin(self):
        """用户反馈的主路径：点历史行的"查看"必须打开结果区，并标明来源=历史记录。"""
        self.assertTrue(self.result["viewButtonFound"], "历史表格里没有 data-open 查看按钮")
        after_view = self.result["afterView"]
        self.assertIs(
            after_view["visible"], True, f"点查看后结果区不可见：{after_view}"
        )
        self.assertEqual(after_view["origin"], "history", f"来源未标记为 history：{after_view}")
        self.assertIn(
            "历史记录", after_view["originText"] or "", f"#result-origin 未显示历史来源：{after_view}"
        )
        self.assertIs(after_view["rootHidden"], False, "#result-root 仍带 hidden 类")

    def test_close_result_hides_panel(self):
        after_close = self.result["afterClose"]
        self.assertIs(after_close["visible"], False, f"closeResult() 后仍判定为可见：{after_close}")
        self.assertIs(
            after_close["rootHidden"], True, f"closeResult() 后 #result-root 未带 hidden 类：{after_close}"
        )

    def test_escape_closes_result(self):
        self.assertIs(
            self.result["reopenedVisible"], True, "重新打开失败，Escape 用例前提不成立"
        )
        after_escape = self.result["afterEscape"]
        self.assertIs(after_escape["visible"], False, f"Escape 未关闭结果区：{after_escape}")
        self.assertIs(after_escape["rootHidden"], True, f"Escape 后 #result-root 未隐藏：{after_escape}")

    def test_set_origin_hook_works(self):
        self.assertEqual(
            self.result["originAfterSet"], "upload", "__ui.setOrigin('upload') 后 origin() 未同步"
        )

    def test_history_load_failure_is_visible(self):
        """修复点：历史加载失败必须可见，且不能继续显示「暂无审核记录」。"""
        self.assertEqual(
            self.result["emptyStateText"],
            "暂无审核记录",
            "空列表时未显示「暂无审核记录」，用例前提不成立",
        )
        error_text = (self.result["errorText"] or "").strip()
        self.assertTrue(error_text, "历史加载返回 500 时 #history-error 仍为空（失败被静默吞掉）")
        self.assertNotIn("暂无审核记录", error_text)
        empty_after = self.result["emptyAfterError"]
        still_displayed = "暂无审核记录" in (empty_after["text"] or "") and not (
            "hidden" in (empty_after["classes"] or "").split()
            or empty_after["inlineDisplay"] == "none"
            or empty_after["inlineVisibility"] == "hidden"
        )
        self.assertFalse(
            still_displayed,
            "加载失败后仍向用户显示「暂无审核记录」，会误导用户"
            f"（应清空该文案或隐藏该元素）：{empty_after}",
        )

    def test_submit_shows_loading_state_and_restores(self):
        busy = self.result["busy"]
        settled = self.result["afterSettle"]
        self.assertIn("审核中", busy["buttonText"] or "", f"提交后按钮未显示审核中：{busy}")
        self.assertGreater(busy["busyBars"], 0, "提交挂起期间没有 .busy-bar")
        self.assertTrue(busy["disabled"], "提交挂起期间按钮未禁用")
        self.assertIn("开始审核", settled["buttonText"] or "", f"请求结束后按钮文案未恢复：{settled}")
        self.assertEqual(settled["busyBars"], 0, f"请求结束后 .busy-bar 未移除：{settled}")
        self.assertFalse(settled["disabled"], "请求结束后按钮仍处于禁用状态")

    def test_upload_flow_marks_origin_as_upload(self):
        settled = self.result["afterSettle"]
        self.assertEqual(settled["origin"], "upload", f"上传审核路径来源未标记为 upload：{settled}")
        self.assertNotIn("历史记录", settled["originText"] or "", "上传路径不应显示历史来源")


@unittest.skipUnless(JS_READY, JS_SKIP)
@unittest.skipUnless(NODE, "未检测到 node，无法运行 DOM 桩行为测试")
class ReducedMotionBusyBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        record = build_real_record()
        if record is None:
            raise unittest.SkipTest("无法生成真实审核记录，reduced-motion 用例暂不可判定")
        _RUNS["record"] = record
        cls.result = ux_run(reduced=True)

    def test_reduced_motion_flag_is_observed(self):
        self.assertIs(self.result["reducedMatch"], True, "matchMedia 桩未按 reduce 生效，用例失效")

    def test_busy_bar_is_visible_without_animation(self):
        """reduce 下动画关闭，加载指示仍必须看得见（静态文案或静态填充兜底）。"""
        result = self.result
        self.assertGreater(result["busyBars"], 0, "reduced-motion 下没有 .busy-bar")
        self.assertNotIn(result["inlineOpacity"], ("0", "0.0"), "加载条被内联 opacity:0 隐藏")
        self.assertNotEqual(result["inlineVisibility"], "hidden", "加载条被 visibility:hidden 隐藏")
        self.assertNotEqual(result["inlineDisplay"], "none", "加载条被 display:none 隐藏")
        static_fallback = (
            not (result["inlineAnimation"] or "")
            or "审核中" in (result["buttonText"] or "")
            or bool((result["busyText"] or "").strip())
        )
        self.assertTrue(
            static_fallback,
            f"reduced-motion 下加载条依赖动画且无静态文案兜底：{result}",
        )


@unittest.skipUnless(JS_READY, JS_SKIP)
@unittest.skipUnless(NODE, "未检测到 node，无法运行 DOM 桩行为测试")
class NegativeControlTests(unittest.TestCase):
    """证明"关闭结果区"的断言有牙：未调用 closeResult 时必须仍为可见。"""

    @classmethod
    def setUpClass(cls):
        record = build_real_record()
        if record is None:
            raise unittest.SkipTest("无法生成真实审核记录，负向对照暂不可判定")
        _RUNS["record"] = record
        cls.result = ux_run(reduced=False)

    def test_is_result_visible_discriminates_state(self):
        result = self.result
        self.assertIs(
            result["visibleBeforeClose"],
            True,
            "未调用 closeResult 时 isResultVisible() 已为 false —— 断言恒真，用例无判别力",
        )
        self.assertIs(result["afterClose"]["visible"], False, "closeResult() 未生效")
        self.assertIs(result["reopenedVisible"], True, "重新打开后未恢复可见")
        self.assertIs(result["afterEscape"]["visible"], False, "Escape 未生效")

    def test_control_sequence_is_not_constant(self):
        """状态序列必须是 可见→隐藏→可见→隐藏；恒为单一值即说明钩子/断言失效。"""
        sequence = [
            self.result["visibleBeforeClose"],
            self.result["afterClose"]["visible"],
            self.result["reopenedVisible"],
            self.result["afterEscape"]["visible"],
        ]
        self.assertEqual(
            sequence, [True, False, True, False], f"可见性状态序列不符合预期：{sequence}"
        )


if __name__ == "__main__":
    unittest.main()
