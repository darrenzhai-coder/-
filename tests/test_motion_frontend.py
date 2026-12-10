"""tests/test_motion_frontend.py —— Web 动效回归（重点：动画绝不能把内容藏起来）。

对应 Lead 冻结的动效接口：
  CSS：`.fade-up` / `.reveal`+`.is-revealed` / `.scroll-progress`+`.scroll-progress-fill` /
       `.topbar.is-scrolled` / `.hover-lift` / `.ripple` / `.tab-indicator` / `.count-up` / `.blur-in`
  JS ：`app.js` 末尾自包含 IIFE 暴露 `window.__motion = { init, prefersReduced, revealAll }`

断言分三层：
  1. 静态（读 CSS/JS 文本）：媒体查询、类名、关键帧、**隐藏态必须被 reduced-motion 包裹/还原**；
  2. 行为（Node + 极简 DOM 桩，不启动浏览器、不装依赖）：init 注入进度条、reduced 模式下
     revealAll 后内容可见、按钮点击出 ripple、prefersReduced 跟随 matchMedia；
  3. 兼容（读 index.html）：动效改造不得删掉 SPA 关键 DOM id。

分层 skip：CSS 层与 JS 层各自 guard（web-dev 分两次提交时，已提交的那层必须真实通过，
不允许用整体 skip 掩盖半成品）；兼容性一组与动效无关，始终生效。

纪律：不为了变绿放宽断言；发现实现缺陷如实报失败，不修改 webapp/。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "webapp" / "static"
CSS_PATH = STATIC_DIR / "style.css"
JS_PATH = STATIC_DIR / "app.js"
HTML_PATH = STATIC_DIR / "index.html"

NODE = shutil.which("node")

# 动效是否已开始落地：任一新标记出现即视为"已开始"，此后所有断言都必须真实通过
def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


CSS_TEXT = _read(CSS_PATH)
JS_TEXT = _read(JS_PATH)
HTML_TEXT = _read(HTML_PATH)

STATIC_PRESENT = CSS_PATH.exists() and JS_PATH.exists() and HTML_PATH.exists()

# 分层 guard：CSS 与 JS 由 web-dev 分两次提交，任何一层缺失只跳过该层，
# 已提交的那一层必须真实通过（不允许用整体 skip 掩盖半成品）。
CSS_MOTION_READY = ("prefers-reduced-motion" in CSS_TEXT) or (".reveal" in CSS_TEXT)
JS_MOTION_READY = "__motion" in JS_TEXT
CSS_SKIP = (
    "动效 CSS 尚未提交：style.css 无 prefers-reduced-motion/.reveal"
    "（web-dev 提交后本组自动启用）"
)
JS_SKIP = (
    "动效 JS 尚未提交：app.js 无 window.__motion / IntersectionObserver"
    "（web-dev 提交后本组自动启用）"
)

# 冻结的动效类名/选择器（逐条断言，缺哪个报哪个名）
MOTION_CLASS_TOKENS = [
    ".fade-up",
    ".reveal",
    ".is-revealed",
    ".scroll-progress",
    ".scroll-progress-fill",
    ".is-scrolled",
    ".hover-lift",
    ".ripple",
    ".tab-indicator",
    ".count-up",
    ".blur-in",
]

# 需要"先隐藏、再显现"的类：它们的隐藏规则是本次最危险的缺陷来源
HIDE_TARGET_TOKENS = (".reveal", ".fade-up", ".blur-in", ".count-up")

# test_web_api.py / SPA 依赖的关键 DOM id（动效改造不得误删）
CRITICAL_IDS = [
    "submit-btn",
    "file-input",
    "text-input",
    "revise-btn",
    "refresh-metrics",
]

NODE_STUB = r"""
import fs from 'node:fs';
import vm from 'node:vm';

const [, , appPath, domPath, reducedArg] = process.argv;
const reduced = reducedArg === 'true';
const source = fs.readFileSync(appPath, 'utf8');
const domSpec = JSON.parse(fs.readFileSync(domPath, 'utf8'));
const errors = [];
let winObj = null;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function makeStyle() {
  const store = {};
  return new Proxy(store, {
    get(t, k) {
      if (k === 'setProperty') return (n, v) => { t[n] = String(v); };
      if (k === 'removeProperty') return (n) => { delete t[n]; };
      if (k === 'getPropertyValue') return (n) => (n in t ? t[n] : '');
      if (k === 'cssText') return Object.entries(t).map(([a, b]) => a + ': ' + b).join('; ');
      if (typeof k === 'symbol') return undefined;
      return k in t ? t[k] : '';
    },
    set(t, k, v) { t[k] = String(v); return true; },
  });
}

function descendants(el) {
  const out = [];
  const walk = (node) => {
    for (const child of node.children || []) {
      if (!child || child.nodeType !== 1) continue;
      out.push(child);
      walk(child);
    }
  };
  walk(el);
  return out;
}

function matchCompound(el, sel) {
  sel = sel.trim();
  if (!sel) return false;
  if (sel.includes(':')) {
    const nots = [];
    sel = sel.replace(/:not\(([^)]*)\)/g, (_, inner) => { nots.push(inner); return ''; });
    sel = sel.replace(/::?[a-zA-Z-]+(\([^)]*\))?/g, '');
    for (const inner of nots) if (matchesSelector(el, inner)) return false;
    sel = sel.trim();
    if (!sel) return true;
  }
  const attrRe = /\[([\w-]+)(?:([~^$*|]?=)"?([^"\]]*)"?)?\]/g;
  const attrs = [];
  let m;
  while ((m = attrRe.exec(sel))) attrs.push([m[1], m[3]]);
  sel = sel.replace(attrRe, '');
  const classes = [...sel.matchAll(/\.([\w-]+)/g)].map((x) => x[1]);
  const idMatch = sel.match(/#([\w-]+)/);
  const tag = (sel.match(/^[a-zA-Z][\w-]*/) || [null])[0];
  if (idMatch && el.id !== idMatch[1]) return false;
  if (tag && el.tagName !== tag.toUpperCase()) return false;
  for (const c of classes) if (!el.classList.contains(c)) return false;
  for (const [name, value] of attrs) {
    const actual = el.getAttribute(name);
    if (actual === null) return false;
    if (value !== undefined && value !== '' && actual !== value) return false;
  }
  return true;
}

/** 支持后代（空格）与子代（>）组合符的选择器匹配（从右往左回溯祖先）。 */
function matchTokens(el, tokens) {
  if (!tokens.length) return false;
  const last = tokens[tokens.length - 1];
  if (last === '>') return false;
  if (!matchCompound(el, last)) return false;
  let rest = tokens.slice(0, -1);
  if (!rest.length) return true;
  if (rest[rest.length - 1] === '>') {
    rest = rest.slice(0, -1);
    if (!rest.length) return true;
    return el.parentNode && el.parentNode.nodeType === 1 ? matchTokens(el.parentNode, rest) : false;
  }
  let node = el.parentNode;
  while (node) {
    if (node.nodeType === 1 && matchTokens(node, rest)) return true;
    node = node.parentNode;
  }
  return false;
}

function matchesComplex(el, selector) {
  const tokens = String(selector)
    .replace(/\s*>\s*/g, ' > ')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  return matchTokens(el, tokens);
}

function matchesSelector(el, selector) {
  return String(selector || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
    .some((part) => matchesComplex(el, part));
}

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(...names) {
    names.forEach((n) => String(n).split(/\s+/).filter(Boolean).forEach((x) => this.set.add(x)));
  }
  remove(...names) { names.forEach((n) => this.set.delete(n)); }
  contains(n) { return this.set.has(n); }
  toggle(n, force) {
    const on = force === undefined ? !this.set.has(n) : !!force;
    if (on) this.set.add(n); else this.set.delete(n);
    return on;
  }
  get length() { return this.set.size; }
  item(i) { return [...this.set][i] || null; }
  toString() { return [...this.set].join(' '); }
  forEach(fn) { [...this.set].forEach(fn); }
  [Symbol.iterator]() { return this.set[Symbol.iterator](); }
}

class El {
  constructor(tag, attrs) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.nodeType = 1;
    this.attributes = {};
    for (const [k, v] of Object.entries(attrs || {})) this.attributes[String(k).toLowerCase()] = String(v);
    this.classList = new ClassList(this);
    if (this.attributes.class) {
      String(this.attributes.class).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c));
    }
    this.dataset = {};
    for (const [k, v] of Object.entries(this.attributes)) {
      if (k.startsWith('data-')) this.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = v;
    }
    this.style = makeStyle();
    this.children = [];
    this.parentNode = null;
    this._listeners = Object.create(null);
    this.textContent = '';
    this.scrollTop = 0;
    this.scrollHeight = 2000;
    this.offsetWidth = 120;
    this.offsetHeight = 24;
    this.offsetTop = 0;
    this.offsetLeft = 0;
    this.clientWidth = 1200;
    this.clientHeight = 800;
  }
  get id() { return this.attributes.id || ''; }
  set id(v) { this.attributes.id = String(v); }
  get className() { return this.classList.toString(); }
  set className(v) { this.classList.set = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get innerHTML() { return ''; }
  set innerHTML(_v) { this.children = []; }
  appendChild(node) {
    if (!node) return node;
    if (node.__fragment) { node.children.slice().forEach((c) => this.appendChild(c)); return node; }
    node.parentNode = this;
    this.children.push(node);
    return node;
  }
  append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
  prepend(node) { node.parentNode = this; this.children.unshift(node); return node; }
  insertBefore(node, ref) {
    const i = ref ? this.children.indexOf(ref) : -1;
    node.parentNode = this;
    if (i < 0) this.children.push(node); else this.children.splice(i, 0, node);
    return node;
  }
  removeChild(node) {
    const i = this.children.indexOf(node);
    if (i >= 0) this.children.splice(i, 1);
    node.parentNode = null;
    return node;
  }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  replaceChildren(...nodes) { this.children = []; nodes.forEach((n) => this.appendChild(n)); }
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) {
    const list = this._listeners[type];
    if (list) this._listeners[type] = list.filter((x) => x !== fn);
  }
  dispatchEvent(ev) {
    let node = this;
    while (node) {
      const list = node._listeners && node._listeners[ev.type];
      if (list) {
        list.slice().forEach((fn) => {
          try { fn.call(node, ev); } catch (e) { errors.push('listener@' + ev.type + ': ' + (e && e.stack || e)); }
        });
      }
      node = node.parentNode;
    }
    if (winObj && winObj._listeners && winObj._listeners[ev.type]) {
      winObj._listeners[ev.type].slice().forEach((fn) => {
        try { fn.call(winObj, ev); } catch (e) { errors.push('window@' + ev.type + ': ' + (e && e.stack || e)); }
      });
    }
    return true;
  }
  click() {
    return this.dispatchEvent({
      type: 'click', target: this, currentTarget: this, bubbles: true,
      preventDefault() {}, stopPropagation() {},
    });
  }
  getBoundingClientRect() {
    return { top: 0, left: 0, right: 120, bottom: 24, width: 120, height: 24, x: 0, y: 0 };
  }
  setAttribute(k, v) { this.attributes[String(k).toLowerCase()] = String(v); }
  getAttribute(k) {
    const key = String(k).toLowerCase();
    return key in this.attributes ? this.attributes[key] : null;
  }
  hasAttribute(k) { return String(k).toLowerCase() in this.attributes; }
  removeAttribute(k) { delete this.attributes[String(k).toLowerCase()]; }
  matches(sel) { return matchesSelector(this, sel); }
  closest(sel) {
    let n = this;
    while (n) { if (n.nodeType === 1 && matchesSelector(n, sel)) return n; n = n.parentNode; }
    return null;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) { return descendants(this).filter((n) => matchesSelector(n, sel)); }
  getElementsByClassName(c) { return this.querySelectorAll('.' + c); }
  getElementsByTagName(t) { return this.querySelectorAll(t); }
  contains(node) { return node === this || descendants(this).includes(node); }
  scrollIntoView() {}
  focus() {}
  blur() {}
  get firstChild() { return this.children[0] || null; }
  get lastChild() { return this.children[this.children.length - 1] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get parentElement() { return this.parentNode; }
  get nextElementSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return this.parentNode.children[i + 1] || null;
  }
  get previousElementSibling() {
    if (!this.parentNode) return null;
    const i = this.parentNode.children.indexOf(this);
    return i > 0 ? this.parentNode.children[i - 1] : null;
  }
}

function hydrate(spec) {
  const el = new El(spec.tag, spec.attrs);
  if (spec.text) el.textContent = spec.text;
  (spec.children || []).forEach((c) => el.appendChild(hydrate(c)));
  return el;
}

const doc = new El('#document', {});
doc.nodeType = 9;
doc.readyState = 'complete';
doc.createElement = (tag) => new El(tag, {});
doc.createTextNode = (t) => ({ nodeType: 3, textContent: String(t) });
doc.createDocumentFragment = () => { const f = new El('#fragment', {}); f.__fragment = true; return f; };
doc.getElementById = (id) => descendants(doc).find((n) => n.id === id) || null;
doc.head = new El('head', {});
doc.body = new El('body', {});
doc.documentElement = new El('html', {});
doc.documentElement.parentNode = doc;
doc.documentElement.appendChild(doc.head);
doc.documentElement.appendChild(doc.body);
doc.children = [doc.documentElement];

const htmlSpec = (domSpec.children || []).find((c) => c.tag === 'html');
if (htmlSpec) {
  const htmlEl = hydrate(htmlSpec);
  htmlEl.parentNode = doc;
  doc.documentElement = htmlEl;
  doc.children = [htmlEl];
  doc.head = descendants(htmlEl).find((n) => n.tagName === 'HEAD') || doc.head;
  doc.body = descendants(htmlEl).find((n) => n.tagName === 'BODY') || doc.body;
}

function inject(className, tag, attrs) {
  const el = new El(tag || 'div', Object.assign({ class: className }, attrs || {}));
  doc.body.appendChild(el);
  return el;
}

// 合成动效测试节点（真实 index.html 可能还没有这些类）：必须在 init() 之前注入，
// 这样"逐按钮绑定"和"document 委托"两种实现都能被覆盖。
const syntheticReveals = [inject('reveal'), inject('reveal'), inject('fade-up'), inject('blur-in')];
inject('count-up', 'span', { 'data-count': '42' });
inject('hover-lift');
inject('tab-indicator');
const motionButton = inject('hover-lift', 'button', { id: 'motion-test-btn' });

const storage = () => {
  const map = new Map();
  return {
    getItem: (k) => (map.has(String(k)) ? map.get(String(k)) : null),
    setItem: (k, v) => map.set(String(k), String(v)),
    removeItem: (k) => map.delete(String(k)),
    clear: () => map.clear(),
    key: (i) => [...map.keys()][i] || null,
    get length() { return map.size; },
  };
};

winObj = {
  document: doc,
  innerWidth: 1280,
  innerHeight: 900,
  scrollY: 0,
  pageYOffset: 0,
  devicePixelRatio: 1,
  _listeners: Object.create(null),
  addEventListener(type, fn) { (this._listeners[type] ||= []).push(fn); },
  removeEventListener(type, fn) {
    const list = this._listeners[type];
    if (list) this._listeners[type] = list.filter((x) => x !== fn);
  },
  dispatchEvent(ev) {
    (this._listeners[ev.type] || []).slice().forEach((fn) => fn.call(this, ev));
    return true;
  },
  matchMedia(query) {
    const q = String(query);
    let matches = false;
    if (q.includes('prefers-reduced-motion')) {
      matches = q.includes('no-preference') ? !reduced : reduced;
    }
    return {
      media: q, matches,
      addEventListener() {}, removeEventListener() {},
      addListener() {}, removeListener() {}, onchange: null,
    };
  },
  requestAnimationFrame(fn) { return setTimeout(() => fn(Date.now()), 0); },
  cancelAnimationFrame(id) { clearTimeout(id); },
  getComputedStyle(el) {
    return {
      opacity: el.style.opacity === '' ? '1' : el.style.opacity,
      visibility: el.style.visibility === '' ? 'visible' : el.style.visibility,
      display: el.style.display === '' ? 'block' : el.style.display,
      transform: el.style.transform === '' ? 'none' : el.style.transform,
      getPropertyValue(n) { return el.style[n] || ''; },
    };
  },
  performance: { now: () => Date.now() },
  navigator: { userAgent: 'node-dom-stub' },
  location: { href: 'http://127.0.0.1:8000/', pathname: '/', search: '', hash: '' },
  localStorage: storage(),
  sessionStorage: storage(),
  scrollTo() {},
  alert() {},
  setTimeout, clearTimeout, setInterval, clearInterval,
  fetch: () => new Promise(() => {}),
  console,
  Math, Date, JSON, Promise, Object, Array, String, Number, Boolean, RegExp, Error,
  Map, Set, Symbol, isNaN, parseInt, parseFloat,
  URL, URLSearchParams,
  Element: El, Node: El, HTMLElement: El,
  Event: class Event { constructor(type, init) { this.type = type; Object.assign(this, init || {}); } },
  CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; Object.assign(this, init || {}); } },
  MutationObserver: class MutationObserver { observe() {} disconnect() {} takeRecords() { return []; } },
  IntersectionObserver: class IntersectionObserver {
    constructor(cb, opts) { this.cb = cb; this.options = opts || {}; this.elements = []; }
    observe(el) { this.elements.push(el); }
    unobserve(el) { this.elements = this.elements.filter((x) => x !== el); }
    disconnect() { this.elements = []; }
    takeRecords() { return []; }
  },
  requestIdleCallback(fn) { return setTimeout(() => fn({ didTimeout: false, timeRemaining: () => 5 }), 0); },
  cancelIdleCallback(id) { clearTimeout(id); },
  CSS: { supports: () => true },
  Blob: class Blob {}, FormData: class FormData { append() {} },
};
winObj.window = winObj;
winObj.self = winObj;
winObj.globalThis = winObj;
winObj.top = winObj;
winObj.parent = winObj;

const out = { ok: true, errors: [], reduced };
const sandbox = Object.assign(Object.create(null), winObj, {
  window: winObj,
  self: winObj,
  document: doc,
  globalThis: winObj,
  console,
  setTimeout, clearTimeout, setInterval, clearInterval,
  requestAnimationFrame: winObj.requestAnimationFrame,
  cancelAnimationFrame: winObj.cancelAnimationFrame,
  getComputedStyle: winObj.getComputedStyle,
  matchMedia: winObj.matchMedia,
  IntersectionObserver: winObj.IntersectionObserver,
  MutationObserver: winObj.MutationObserver,
  requestIdleCallback: winObj.requestIdleCallback,
  localStorage: winObj.localStorage,
  sessionStorage: winObj.sessionStorage,
  navigator: winObj.navigator,
  location: winObj.location,
  performance: winObj.performance,
  fetch: winObj.fetch,
  alert: winObj.alert,
  URL, URLSearchParams,
});

try {
  const context = vm.createContext(sandbox);
  vm.runInContext(source, context, { filename: 'app.js' });
} catch (e) {
  out.ok = false;
  out.errors.push('load: ' + (e && e.stack || e));
}

const motion = winObj.__motion;
out.hasMotion = !!motion;
out.motionKeys = motion ? Object.keys(motion) : [];
out.motionTypes = motion
  ? Object.fromEntries(Object.entries(motion).map(([k, v]) => [k, typeof v]))
  : {};

// 先给出默认值：即使行为阶段抛异常，也要输出完整 JSON，让 Python 侧得到清晰的失败信息
out.scrollProgressCount = 0;
out.scrollProgressFillCount = 0;
out.revealsAfterInit = [];
out.revealsAfterRevealAll = [];
out.fadeUpsAfterRevealAll = [];
out.prefersReduced = null;
out.rippleAfterSyntheticClick = 0;
out.rippleTotal = 0;
out.rippleOnButton = 0;
out.criticalNodes = [];

const snapshot = (sel) => doc.querySelectorAll(sel).map((el) => ({
  classes: el.className,
  isRevealed: el.classList.contains('is-revealed'),
  inlineOpacity: el.style.opacity === '' ? '' : el.style.opacity,
  inlineVisibility: el.style.visibility === '' ? '' : el.style.visibility,
  inlineDisplay: el.style.display === '' ? '' : el.style.display,
}));

try {
  if (motion && typeof motion.init === 'function') motion.init();
  doc.dispatchEvent({ type: 'DOMContentLoaded', target: doc });
  winObj.dispatchEvent({ type: 'DOMContentLoaded', target: winObj });
  await sleep(40);

  out.scrollProgressCount = doc.querySelectorAll('.scroll-progress').length;
  out.scrollProgressFillCount = doc.querySelectorAll('.scroll-progress-fill').length;
  out.revealsAfterInit = snapshot('.reveal');

  if (motion && typeof motion.prefersReduced === 'function') {
    out.prefersReduced = motion.prefersReduced();
  } else {
    out.prefersReduced = null;
  }

  if (motion && typeof motion.revealAll === 'function') motion.revealAll();
  await sleep(30);
  out.revealsAfterRevealAll = snapshot('.reveal');
  out.fadeUpsAfterRevealAll = snapshot('.fade-up');

  motionButton.click();
  await sleep(60);
  out.rippleAfterSyntheticClick = doc.querySelectorAll('.ripple').length;

  const submit = doc.getElementById('submit-btn');
  if (submit) {
    submit.click();
    await sleep(60);
  }
  out.rippleTotal = doc.querySelectorAll('.ripple').length;
  out.rippleOnButton = doc.querySelectorAll('button .ripple, button.ripple').length;

  // 真实 SPA 关键控件快照：动效不得给它们加隐藏样式/隐藏类
  const criticalIds = ['submit-btn', 'file-input', 'text-input', 'revise-btn', 'refresh-metrics'];
  out.criticalNodes = criticalIds.map((id) => {
    const el = doc.getElementById(id);
    if (!el) return { id, present: false };
    return {
      id,
      present: true,
      classes: el.className,
      inlineOpacity: el.style.opacity === '' ? '' : el.style.opacity,
      inlineVisibility: el.style.visibility === '' ? '' : el.style.visibility,
      inlineDisplay: el.style.display === '' ? '' : el.style.display,
    };
  });
} catch (e) {
  out.ok = false;
  out.errors.push('behavior: ' + (e && e.stack || e));
}

out.errors = out.errors.concat(errors);
out.syntheticRevealCount = syntheticReveals.length;
console.log(JSON.stringify(out));
"""


# ---------------------------------------------------------------------------
# 静态分析工具
# ---------------------------------------------------------------------------
def strip_css_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def media_blocks(css: str):
    """返回所有 @media 块：header（条件串）与 body（花括号配平后的内容）。"""
    blocks = []
    for match in re.finditer(r"@media\s*([^{]+)\{", css):
        depth = 1
        index = match.end()
        while index < len(css) and depth:
            char = css[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
            index += 1
        blocks.append(
            {
                "header": match.group(1).strip(),
                "body": css[match.end() : index - 1],
                "start": match.start(),
                "end": index,
            }
        )
    return blocks


def enclosing_selector(css: str, offset: int) -> str:
    """取声明所在规则的选择器文本（向前找最近的 { ，再向前找 } 或 ; ）。"""
    open_index = css.rfind("{", 0, offset)
    if open_index < 0:
        return ""
    boundary = max(css.rfind("}", 0, open_index), css.rfind(";", 0, open_index))
    return css[boundary + 1 : open_index].strip()


def css_analysis(css_text: str):
    """判定"隐藏态是否只在不要求 reduced-motion 时才生效"。

    判定依据（可判定的文本形式，二选一即认为安全）：
      P1：所有针对 reveal 类（.reveal/.fade-up/.blur-in/.count-up）的隐藏声明
          （opacity:0 / visibility:hidden）都位于 @media (prefers-reduced-motion: no-preference) 块内；
      P2：存在 @media (prefers-reduced-motion: reduce) 块，且其中对同一批类还原了可见性
          （opacity:1 或 visibility:visible）。
    只要存在"既不在 no-preference 内、又没有 reduce 还原"的隐藏声明，就判定不安全。
    """
    css = strip_css_comments(css_text)
    blocks = media_blocks(css)
    nopref = [b for b in blocks if "no-preference" in b["header"]]
    reduce_blocks = [
        b for b in blocks if "reduce" in b["header"] and "no-preference" not in b["header"]
    ]

    hidden_re = re.compile(r"(?:opacity\s*:\s*0(?![\d.])|visibility\s*:\s*hidden)", re.I)
    unguarded = []
    for match in hidden_re.finditer(css):
        selector = enclosing_selector(css, match.start())
        if not any(token in selector for token in HIDE_TARGET_TOKENS):
            continue
        inside_nopref = any(b["start"] <= match.start() < b["end"] for b in nopref)
        if not inside_nopref:
            unguarded.append(
                {"selector": selector, "declaration": match.group(0).strip()}
            )

    reduce_restores = False
    for block in reduce_blocks:
        if re.search(r"opacity\s*:\s*1(?![\d.])", block["body"], re.I) or re.search(
            r"visibility\s*:\s*visible", block["body"], re.I
        ):
            reduce_restores = True

    revealed_visible = bool(
        re.search(
            r"\.is-revealed[^{}]*\{[^{}]*opacity\s*:\s*1(?![\d.])",
            css,
            re.S | re.I,
        )
    )
    return {
        "has_reduced_motion_query": "prefers-reduced-motion" in css,
        "nopreference_blocks": len(nopref),
        "reduce_blocks": len(reduce_blocks),
        "unguarded_hidden": unguarded,
        "reduce_restores": reduce_restores,
        "hidden_guard_ok": (not unguarded) or reduce_restores,
        "revealed_sets_opacity_one": revealed_visible,
        "keyframes": re.findall(r"@keyframes\s+([\w-]+)", css),
    }


# ---------------------------------------------------------------------------
# HTML 极简解析（供 Node DOM 桩还原真实结构）
# ---------------------------------------------------------------------------
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
TAG_RE = re.compile(r"<(/?)([a-zA-Z][\w-]*)((?:\s+[^<>]*?)?)(/?)>", re.S)
ATTR_RE = re.compile(r"([\w:.-]+)\s*=\s*\"([^\"]*)\"|([\w:.-]+)\s*=\s*'([^']*)'|([\w:.-]+)")


def parse_attrs(raw: str) -> dict:
    attrs = {}
    for match in ATTR_RE.finditer(raw or ""):
        if match.group(1) is not None:
            attrs[match.group(1)] = match.group(2)
        elif match.group(3) is not None:
            attrs[match.group(3)] = match.group(4)
        else:
            attrs[match.group(5)] = ""
    return attrs


def parse_html(text: str) -> dict:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", text, flags=re.S | re.I)
    root = {"tag": "#root", "attrs": {}, "children": [], "text": ""}
    stack = [root]
    pos = 0
    for match in TAG_RE.finditer(text):
        chunk = text[pos : match.start()]
        if chunk.strip():
            stack[-1]["text"] = (stack[-1]["text"] + " " + re.sub(r"\s+", " ", chunk)).strip()
        pos = match.end()
        closing, tag, attrs_raw, self_closing = (
            match.group(1),
            match.group(2).lower(),
            match.group(3) or "",
            match.group(4),
        )
        if closing:
            for index in range(len(stack) - 1, 0, -1):
                if stack[index]["tag"] == tag:
                    del stack[index:]
                    break
            continue
        node = {"tag": tag, "attrs": parse_attrs(attrs_raw), "children": [], "text": ""}
        stack[-1]["children"].append(node)
        if tag not in VOID_TAGS and not self_closing:
            stack.append(node)
    return root


_RUNS: dict = {}


def motion_run(reduced: bool) -> dict:
    """在 Node + DOM 桩里跑一次 app.js，返回结果字典（按模式缓存）。"""
    if reduced in _RUNS:
        return _RUNS[reduced]
    tmp = Path(tempfile.mkdtemp(prefix="motion_stub_"))
    stub = tmp / "stub.mjs"
    stub.write_text(NODE_STUB, encoding="utf-8")
    dom = tmp / "dom.json"
    dom.write_text(json.dumps(parse_html(HTML_TEXT), ensure_ascii=False), encoding="utf-8")
    completed = subprocess.run(
        [NODE, str(stub), str(JS_PATH), str(dom), "true" if reduced else "false"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"Node DOM 桩执行失败（returncode={completed.returncode}）：\n"
            f"{completed.stdout[-2000:]}\n{completed.stderr[-3000:]}"
        )
    payload = None
    for line in reversed((completed.stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            payload = json.loads(line)
            break
    if payload is None:
        raise AssertionError(
            f"Node DOM 桩未输出 JSON：\n{completed.stdout[-2000:]}\n{completed.stderr[-3000:]}"
        )
    _RUNS[reduced] = payload
    return payload


# ---------------------------------------------------------------------------
# 3. 兼容性断言（与动效是否落地无关，始终生效）
# ---------------------------------------------------------------------------
@unittest.skipUnless(STATIC_PRESENT, f"静态资源缺失：{STATIC_DIR}")
class IndexCompatibilityTests(unittest.TestCase):
    def test_critical_ids_still_present(self):
        for element_id in CRITICAL_IDS:
            with self.subTest(id=element_id):
                self.assertIn(
                    f'id="{element_id}"',
                    HTML_TEXT,
                    msg=f"动效改造误删了 SPA 关键 DOM id：{element_id}",
                )

    def test_static_assets_are_linked(self):
        self.assertIn("style.css", HTML_TEXT)
        self.assertIn("app.js", HTML_TEXT)

    def test_app_js_referenced_exactly_once(self):
        self.assertEqual(HTML_TEXT.count("app.js"), 1)

    def test_parsed_dom_contains_critical_ids(self):
        """解析器自检：确认上面的文本断言确实对应真实 DOM 结构。"""
        root = parse_html(HTML_TEXT)
        ids = set()

        def walk(node):
            if node.get("attrs", {}).get("id"):
                ids.add(node["attrs"]["id"])
            for child in node.get("children", []):
                walk(child)

        walk(root)
        for element_id in CRITICAL_IDS:
            with self.subTest(id=element_id):
                self.assertIn(element_id, ids)


# ---------------------------------------------------------------------------
# 1. 静态断言（CSS / JS 文本）
# ---------------------------------------------------------------------------
@unittest.skipUnless(CSS_MOTION_READY, CSS_SKIP)
class MotionCssStaticTests(unittest.TestCase):
    def setUp(self):
        self.css = strip_css_comments(CSS_TEXT)
        self.analysis = css_analysis(CSS_TEXT)

    def test_reduced_motion_media_query_exists(self):
        self.assertTrue(
            self.analysis["has_reduced_motion_query"],
            "style.css 必须包含 prefers-reduced-motion 媒体查询",
        )
        self.assertGreater(
            self.analysis["nopreference_blocks"] + self.analysis["reduce_blocks"],
            0,
            "prefers-reduced-motion 必须作为媒体查询条件使用（no-preference 或 reduce 块）",
        )

    def test_motion_classes_are_defined(self):
        for token in MOTION_CLASS_TOKENS:
            with self.subTest(token=token):
                self.assertIn(token, self.css, msg=f"style.css 缺少动效类名/选择器：{token}")

    def test_keyframes_are_defined(self):
        self.assertTrue(
            self.analysis["keyframes"], "style.css 未定义任何 @keyframes 关键帧动画"
        )

    def test_revealed_state_sets_opacity_one(self):
        """`.is-revealed` 必须真正把内容显出来（否则"显现"是空操作）。"""
        self.assertTrue(
            self.analysis["revealed_sets_opacity_one"],
            "style.css 中找不到 .is-revealed 规则里的 opacity: 1（显现态未生效）",
        )

    def test_hidden_state_is_guarded_by_reduced_motion(self):
        """核心回归：动画被禁用时，隐藏态绝不能生效（判定依据见 css_analysis 注释）。"""
        analysis = self.analysis
        self.assertTrue(
            analysis["hidden_guard_ok"],
            "发现未被 prefers-reduced-motion 保护的隐藏声明："
            f"{analysis['unguarded_hidden']}；"
            "要求 P1（opacity:0/visibility:hidden 位于 no-preference 块内）"
            "或 P2（reduce 块中还原 opacity:1 / visibility:visible）至少满足一条",
        )


@unittest.skipUnless(JS_MOTION_READY, JS_SKIP)
class MotionJsStaticTests(unittest.TestCase):
    def test_app_js_exposes_motion_api(self):
        self.assertIn("__motion", JS_TEXT, "app.js 必须暴露 window.__motion")
        for method in ("init", "prefersReduced", "revealAll"):
            with self.subTest(method=method):
                self.assertIn(method, JS_TEXT, f"app.js 的 __motion 缺少 {method}")

    def test_app_js_uses_intersection_observer(self):
        self.assertIn(
            "IntersectionObserver",
            JS_TEXT,
            "滚动显现必须用 IntersectionObserver 实现",
        )

    def test_motion_script_is_self_contained(self):
        """自包含 IIFE：不得引入外部脚本/模块加载（无 CDN、无 import 远程地址）。"""
        self.assertNotIn("cdn.", JS_TEXT)
        self.assertNotIn("unpkg.com", JS_TEXT)
        self.assertNotIn("jsdelivr", JS_TEXT)


# ---------------------------------------------------------------------------
# 2. 行为断言（Node + DOM 桩）
# ---------------------------------------------------------------------------
@unittest.skipUnless(JS_MOTION_READY, JS_SKIP)
@unittest.skipUnless(NODE, "未检测到 node，无法运行 DOM 桩行为测试")
class MotionBehaviorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.normal = motion_run(False)
        cls.reduced = motion_run(True)

    def test_app_js_loads_without_errors(self):
        for label, result in (("normal", self.normal), ("reduced", self.reduced)):
            with self.subTest(mode=label):
                self.assertTrue(result["ok"], msg=f"{label} 模式加载/执行出错：{result['errors']}")
                self.assertEqual(result["errors"], [], msg=f"{label} 模式运行期错误")

    def test_motion_api_is_complete(self):
        for label, result in (("normal", self.normal), ("reduced", self.reduced)):
            with self.subTest(mode=label):
                self.assertTrue(result["hasMotion"], "window.__motion 未暴露")
                for method in ("init", "prefersReduced", "revealAll"):
                    self.assertEqual(
                        result["motionTypes"].get(method),
                        "function",
                        msg=f"__motion.{method} 不是函数（keys={result['motionKeys']}）",
                    )

    def test_init_creates_scroll_progress(self):
        self.assertGreater(
            self.normal["scrollProgressCount"],
            0,
            "init() 后 DOM 中未出现 .scroll-progress",
        )

    def test_prefers_reduced_follows_match_media(self):
        self.assertIs(
            self.reduced["prefersReduced"], True,
            "matchMedia(prefers-reduced-motion: reduce).matches=true 时 prefersReduced() 必须为 true",
        )
        self.assertIs(
            self.normal["prefersReduced"], False,
            "matchMedia 返回 false 时 prefersReduced() 必须为 false",
        )

    def test_reduced_motion_reveal_all_makes_content_visible(self):
        """本次最重要的回归：reduced-motion 下 revealAll() 后内容必须可见。"""
        reveals = self.reduced["revealsAfterRevealAll"]
        self.assertGreater(len(reveals), 0, "DOM 桩中没有 .reveal 元素，用例失效")
        for item in reveals:
            with self.subTest(element=item["classes"]):
                self.assertTrue(
                    item["isRevealed"],
                    f"reduced-motion 下 revealAll() 未给 .reveal 加 .is-revealed：{item}",
                )
                self.assertNotIn(
                    item["inlineOpacity"], ("0", "0.0"),
                    f"reduced-motion 下元素被内联 opacity:0 藏起来：{item}",
                )
                self.assertNotEqual(
                    item["inlineVisibility"], "hidden",
                    f"reduced-motion 下元素被 visibility:hidden 藏起来：{item}",
                )
                self.assertNotEqual(
                    item["inlineDisplay"], "none",
                    f"reduced-motion 下元素被 display:none 藏起来：{item}",
                )

    def test_reduced_motion_content_visible_even_before_reveal_all(self):
        """init 之后、revealAll 之前：要么已显现，要么 CSS 层保证了 reduce 模式可见。"""
        analysis = css_analysis(CSS_TEXT)
        reveals = self.reduced["revealsAfterInit"]
        self.assertGreater(len(reveals), 0, "DOM 桩中没有 .reveal 元素，用例失效")
        all_revealed = all(item["isRevealed"] for item in reveals)
        inline_hidden = [
            item
            for item in reveals
            if item["inlineOpacity"] in ("0", "0.0")
            or item["inlineVisibility"] == "hidden"
            or item["inlineDisplay"] == "none"
        ]
        self.assertEqual(inline_hidden, [], f"init() 给元素加了内联隐藏样式：{inline_hidden}")
        self.assertTrue(
            all_revealed or analysis["hidden_guard_ok"],
            "reduced-motion 下 init() 后内容既未显现，CSS 也未保证 reduce 模式可见："
            f"reveals={reveals}, unguarded_hidden={analysis['unguarded_hidden']}, "
            f"reduce_restores={analysis['reduce_restores']}",
        )

    def test_button_click_creates_ripple(self):
        self.assertGreater(
            self.normal["rippleTotal"],
            0,
            "按钮点击后未出现 .ripple 元素"
            f"（合成按钮={self.normal['rippleAfterSyntheticClick']}）",
        )

    def test_motion_does_not_hide_real_spa_controls(self):
        """动效不得给真实 SPA 关键控件加隐藏样式或隐藏类（本次最危险的回归）。"""
        for label, result in (("normal", self.normal), ("reduced", self.reduced)):
            nodes = result.get("criticalNodes") or []
            self.assertTrue(nodes, "DOM 桩未回传关键节点快照，用例失效")
            for node in nodes:
                with self.subTest(mode=label, id=node["id"]):
                    self.assertTrue(
                        node["present"], f"动效改造后关键节点在 DOM 中消失：{node['id']}"
                    )
                    self.assertNotIn(
                        node["inlineOpacity"], ("0", "0.0"),
                        f"关键控件被内联 opacity:0 隐藏：{node}",
                    )
                    self.assertNotEqual(
                        node["inlineVisibility"], "hidden",
                        f"关键控件被 visibility:hidden 隐藏：{node}",
                    )
                    self.assertNotEqual(
                        node["inlineDisplay"], "none",
                        f"关键控件被 display:none 隐藏：{node}",
                    )
                    self.assertNotIn(
                        "hidden", node["classes"].split(),
                        f"关键控件被加上 hidden 类：{node}",
                    )


if __name__ == "__main__":
    unittest.main()
