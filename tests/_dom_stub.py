"""tests/_dom_stub.py —— 前端测试共用的极简 DOM 桩（node:vm + 自包含 shim，仅标准库）。

设计：把"纯 DOM shim"与"场景脚本"分离。
- `DOM_SHIM_JS`：构造 document/window/matchMedia/IntersectionObserver/fetch/存储 等全局，
  并暴露给场景脚本使用：`doc` `winObj` `errors` `sleep` `inject` `snapshot` `makeResponse`
  `setFetch` `loadApp` `fireEvent` `out` `emit`；
- `run_scenario(scenario_js, ...)`：把 shim 与场景脚本拼成一个 .mjs 交给 node 执行，
  场景脚本最后调用 `emit({...})` 输出一行 JSON，Python 侧解析。

用途：在无浏览器、无第三方依赖（jsdom 等）的前提下，真实执行 `webapp/static/app.js`，
对 DOM 结构、事件流与 fetch 交互做可判定的回归断言。
node 不可用时由调用方 `skipUnless`。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "webapp" / "static"
CSS_PATH = STATIC_DIR / "style.css"
JS_PATH = STATIC_DIR / "app.js"
HTML_PATH = STATIC_DIR / "index.html"

NODE = shutil.which("node")

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
TAG_RE = re.compile(r"<(/?)([a-zA-Z][\w-]*)((?:\s+[^<>]*?)?)(/?)>", re.S)
ATTR_RE = re.compile(r"([\w:.-]+)\s*=\s*\"([^\"]*)\"|([\w:.-]+)\s*=\s*'([^']*)'|([\w:.-]+)")


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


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
    """极简 HTML 解析：够用于 index.html（无自闭合歧义、无模板语法）。"""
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


def strip_css_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def css_rules(css_text: str):
    """返回 [(selector, body)]；跳过 @media/@keyframes 的外层包裹（取内层规则）。"""
    css = strip_css_comments(css_text)
    rules = []
    for match in re.finditer(r"([^{}@]+)\{([^{}]*)\}", css):
        selector = match.group(1).strip()
        if selector:
            rules.append((selector, match.group(2)))
    return rules


DOM_SHIM_JS = r"""
import fs from 'node:fs';
import vm from 'node:vm';

const CONFIG = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const reduced = !!CONFIG.reduced;
const source = fs.readFileSync(CONFIG.app, 'utf8');
const domSpec = JSON.parse(fs.readFileSync(CONFIG.dom, 'utf8'));
const errors = [];
let winObj = null;
let sandbox = null;
let fetchHandler = null;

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
    this.value = '';
    this.disabled = false;
    this.scrollTop = 0;
    this.scrollHeight = 2000;
    this.offsetWidth = 120;
    this.offsetHeight = 24;
    this.offsetTop = 0;
    this.offsetLeft = 0;
    this.clientWidth = 1200;
    this.clientHeight = 800;
    this.files = null;
  }
  get id() { return this.attributes.id || ''; }
  set id(v) { this.attributes.id = String(v); }
  get className() { return this.classList.toString(); }
  set className(v) { this.classList.set = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get innerHTML() { return this._innerHTML || ''; }
  set innerHTML(v) {
    this._innerHTML = String(v);
    this.children = [];
    if (String(v).trim()) {
      // 极简 innerHTML：仅解析元素/按钮/表格等标签，用于 app.js 的动态渲染
      const spec = parseFragment(String(v));
      spec.forEach((child) => this.appendChild(hydrate(child)));
    }
  }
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

/** 解析 innerHTML 片段（复用同一个极简解析器，返回子节点 spec 列表）。 */
function parseFragment(html) {
  const spec = parseHtmlLike(html);
  return spec.children || [];
}

function parseHtmlLike(html) {
  const root = { tag: '#root', attrs: {}, children: [], text: '' };
  const stack = [root];
  const tagRe = /<(\/?)([a-zA-Z][\w-]*)((?:\s+[^<>]*?)?)(\/?)>/g;
  const attrRe = /([\w:.-]+)\s*=\s*"([^"]*)"|([\w:.-]+)\s*=\s*'([^']*)'|([\w:.-]+)/g;
  const voidTags = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr']);
  let pos = 0;
  let m;
  while ((m = tagRe.exec(html))) {
    const chunk = html.slice(pos, m.index);
    if (chunk.trim()) stack[stack.length - 1].text = (stack[stack.length - 1].text + ' ' + chunk.trim()).trim();
    pos = m.index + m[0].length;
    const closing = m[1];
    const tag = m[2].toLowerCase();
    const attrs = {};
    let a;
    const raw = m[3] || '';
    while ((a = attrRe.exec(raw))) {
      if (a[1] !== undefined) attrs[a[1]] = a[2];
      else if (a[3] !== undefined) attrs[a[3]] = a[4];
      else attrs[a[5]] = '';
    }
    attrRe.lastIndex = 0;
    if (closing) {
      for (let i = stack.length - 1; i > 0; i -= 1) {
        if (stack[i].tag === tag) { stack.length = i; break; }
      }
      continue;
    }
    const node = { tag, attrs, children: [], text: '' };
    stack[stack.length - 1].children.push(node);
    if (!voidTags.has(tag) && !m[4]) stack.push(node);
  }
  return root;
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

function makeResponse(status, body) {
  const payload = typeof body === 'string' ? body : JSON.stringify(body === undefined ? {} : body);
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: String(status),
    headers: { get: () => 'application/json' },
    async json() { return JSON.parse(payload); },
    async text() { return payload; },
    async blob() { return { size: payload.length, type: 'application/json' }; },
    clone() { return makeResponse(status, payload); },
  };
}

const fetchStub = (url, options) => {
  if (fetchHandler) return Promise.resolve(fetchHandler(String(url), options || {}));
  return new Promise(() => {});
};

function setFetch(handler) { fetchHandler = handler; }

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
      animation: el.style.animation === '' ? 'none' : el.style.animation,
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
  fetch: fetchStub,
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

sandbox = Object.assign(Object.create(null), winObj, {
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
  fetch: fetchStub,
  alert: winObj.alert,
  URL, URLSearchParams,
});

const out = { ok: true, errors, reduced };

function loadApp() {
  try {
    vm.runInContext(source, vm.createContext(sandbox), { filename: 'app.js' });
    return true;
  } catch (e) {
    out.ok = false;
    errors.push('load: ' + (e && e.stack || e));
    return false;
  }
}

function fireEvent(target, type, init) {
  const ev = Object.assign(
    { type, target, currentTarget: target, bubbles: true, preventDefault() {}, stopPropagation() {} },
    init || {}
  );
  return target.dispatchEvent(ev);
}

function snapshot(selector) {
  return doc.querySelectorAll(selector).map((el) => ({
    classes: el.className,
    isRevealed: el.classList.contains('is-revealed'),
    inlineOpacity: el.style.opacity === '' ? '' : el.style.opacity,
    inlineVisibility: el.style.visibility === '' ? '' : el.style.visibility,
    inlineDisplay: el.style.display === '' ? '' : el.style.display,
    inlineAnimation: el.style.animation === '' ? '' : el.style.animation,
    text: String(el.textContent || ''),
  }));
}

function emit(extra) {
  const payload = Object.assign({}, out, extra || {});
  payload.errors = errors;
  console.log(JSON.stringify(payload));
}
"""


def run_scenario(
    scenario_js: str,
    *,
    reduced: bool = False,
    extra_config: dict | None = None,
    timeout: int = 120,
) -> dict:
    """执行 shim + 场景脚本，返回场景 `emit()` 的 JSON。

    `extra_config` 会并入 node 侧 `CONFIG`（例如注入真实审核记录 `{"record": {...}}`）。
    """
    if not NODE:
        raise RuntimeError("未检测到 node")
    workdir = Path(tempfile.mkdtemp(prefix="dom_stub_"))
    module_path = workdir / "scenario.mjs"
    module_path.write_text(DOM_SHIM_JS + "\n" + scenario_js, encoding="utf-8")
    dom_path = workdir / "dom.json"
    dom_path.write_text(
        json.dumps(parse_html(read_text(HTML_PATH)), ensure_ascii=False), encoding="utf-8"
    )
    config = {"app": str(JS_PATH), "dom": str(dom_path), "reduced": bool(reduced)}
    config.update(extra_config or {})
    config_path = workdir / "config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    completed = subprocess.run(
        [NODE, str(module_path), str(config_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"DOM 桩执行失败（returncode={completed.returncode}）：\n"
            f"{completed.stdout[-2000:]}\n{completed.stderr[-3000:]}"
        )
    for line in reversed((completed.stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(
        f"DOM 桩未输出 JSON：\n{completed.stdout[-2000:]}\n{completed.stderr[-3000:]}"
    )
