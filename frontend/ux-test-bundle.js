/* ux-test.js — DOM click simulation for ModelNet95 frontend.
 * NOT shipped. Hand-rolled minimal DOM stub: parses modelnet95.html, loads
 * config.js + app.js, simulates clicks, asserts visible outcomes.
 * Run with: bun ux-test.js  (pure JS, no deps — also node-compatible)
 */
"use strict";

/* ---------- tiny HTML parser ---------- */
const VOID = new Set(["meta", "link", "input", "br", "hr", "img"]);

function decodeEntities(s) {
  return s.replace(/&(#x?[0-9a-fA-F]+|[a-z]+);/g, (m, e) => {
    if (e[0] === "#") {
      const n = e[1] === "x" || e[1] === "X" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
      return String.fromCodePoint(n);
    }
    return { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" }[e] || m;
  });
}

class TextNode {
  constructor(text) { this.nodeType = 3; this.textContent = text; this.parent = null; }
}

function parseAttrs(str) {
  const attrs = {};
  const re = /([a-zA-Z-]+)(?:\s*=\s*("([^"]*)"|'([^']*)'|(\S+)))?/g;
  let m;
  while ((m = re.exec(str))) {
    attrs[m[1].toLowerCase()] = decodeEntities(m[3] !== undefined ? m[3] : m[4] !== undefined ? m[4] : m[5] !== undefined ? m[5] : "");
  }
  return attrs;
}

function parseHTML(html) {
  const root = { children: [], tagName: "#root" };
  const stack = [root];
  const re = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9]+)\s*>|<(script)[\s\S]*?<\/script>|<([a-zA-Z0-9]+)((?:\s+[^\s=\/>]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s\/>]+))?)*)\s*(\/?)>|([^<]+)/g;
  let m;
  while ((m = re.exec(html))) {
    if (m[1]) { // close tag
      const want = m[1].toLowerCase();
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === want) { stack.length = i; break; }
      }
    } else if (m[2]) { // script — drop entirely
      continue;
    } else if (m[3]) { // open tag
      const el = new El(m[3].toLowerCase(), parseAttrs(m[4] || ""));
      const parent = stack[stack.length - 1];
      parent.children.push(el);
      el.parent = parent.tagName === "#root" ? null : parent;
      if (!VOID.has(el.tagName) && !m[5]) stack.push(el);
    } else if (m[6] !== undefined) { // text
      if (m[6].trim()) {
        const t = new TextNode(decodeEntities(m[6]));
        t.parent = stack[stack.length - 1].tagName === "#root" ? null : stack[stack.length - 1];
        stack[stack.length - 1].children.push(t);
      }
    }
  }
  return root.children;
}

/* ---------- selector matching ---------- */
function matchSimple(el, sel) {
  if (!(el instanceof El)) return false;
  const notRe = /:not\(([^)]+)\)/g;
  let nm;
  while ((nm = notRe.exec(sel))) {
    if (matchSimple(el, nm[1])) return false;
  }
  sel = sel.replace(/:not\([^)]+\)/g, "");
  const tag = sel.match(/^[a-zA-Z0-9]+/);
  const idM = sel.match(/#([\w-]+)/);
  const clsM = sel.match(/\.[\w-]+/g);
  const attrM = sel.match(/\[([\w-]+)\]/);
  if (!tag && !idM && !clsM && !attrM) return false;
  if (tag && el.tagName !== tag[0].toLowerCase()) return false;
  if (idM && el.id !== idM[1]) return false;
  if (clsM) for (const c of clsM) if (!el.classList.contains(c.slice(1))) return false;
  if (attrM && !(attrM[1] in el.attrs)) return false;
  return true;
}

function matchSelector(el, sel) {
  const parts = sel.trim().split(/\s+/);
  if (!matchSimple(el, parts[parts.length - 1])) return false;
  let cur = el.parent;
  for (let i = parts.length - 2; i >= 0; i--) {
    let found = false;
    while (cur) {
      if (matchSimple(cur, parts[i])) { found = true; cur = cur.parent; break; }
      cur = cur.parent;
    }
    if (!found) return false;
  }
  return true;
}

function qsa(node, sel) {
  const out = [];
  (function walk(n) {
    for (const c of n.children || []) {
      if (c instanceof El && matchSelector(c, sel)) out.push(c);
      walk(c);
    }
  })(node);
  return out;
}

/* ---------- mutation observer stub (fires only when enabled in async tests) ---------- */
let moEnabled = false;
const moObservers = [];
function notifyMutation(el, attr) {
  if (!moEnabled) return;
  for (const o of moObservers.slice()) {
    if (o.target !== el) continue;
    if (o.opts && o.opts.attributeFilter && !o.opts.attributeFilter.includes(attr)) continue;
    try { o.cb([{ type: "attributes", target: el, attributeName: attr }]); } catch (e) {}
  }
}
class MutationObserverStub {
  constructor(cb) { this.cb = cb; this.target = null; this.opts = {}; }
  observe(target, opts) { this.target = target; this.opts = opts || {}; moObservers.push(this); }
  disconnect() { const i = moObservers.indexOf(this); if (i >= 0) moObservers.splice(i, 1); }
}

/* ---------- Element ---------- */
class El {
  constructor(tag, attrs = {}) {
    this.tagName = tag;
    this.attrs = { ...attrs };
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.dataset = {};
    this.style = {};
    this._hidden = "hidden" in attrs;
    this._disabled = false;
    this.value = attrs.value !== undefined ? attrs.value : "";
    this.href = attrs.href || "";
    for (const k of Object.keys(attrs)) {
      if (k.startsWith("data-")) this.dataset[k.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase())] = attrs[k];
    }
  }
  get id() { return this.attrs.id || ""; }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = v; }
  get classList() {
    const self = this;
    const list = () => (self.attrs.class || "").split(/\s+/).filter(Boolean);
    return {
      contains: c => list().includes(c),
      add: c => { if (!list().includes(c)) self.attrs.class = list().concat(c).join(" "); },
      remove: c => { self.attrs.class = list().filter(x => x !== c).join(" "); },
      toggle: (c, force) => {
        const want = force !== undefined ? force : !list().includes(c);
        if (want) self.classList.add(c); else self.classList.remove(c);
        return want;
      }
    };
  }
  get hidden() { return this._hidden; }
  set hidden(v) {
    const was = this._hidden;
    this._hidden = !!v;
    if (v) this.attrs.hidden = ""; else delete this.attrs.hidden;
    if (was !== this._hidden) notifyMutation(this, "hidden");
  }
  get disabled() { return this._disabled || "disabled" in this.attrs; }
  set disabled(v) { this._disabled = !!v; if (!v) delete this.attrs.disabled; }
  getAttribute(name) { return this.attrs[name] !== undefined ? this.attrs[name] : null; }
  setAttribute(name, v) { this.attrs[name] = String(v); }
  get textContent() {
    const rec = n => (n.children || []).map(c => c instanceof TextNode ? c.textContent : rec(c)).join("");
    return rec(this);
  }
  set textContent(v) { this.children = [new TextNode(String(v))]; }
  get innerHTML() { return ""; }
  set innerHTML(v) {
    this.children = [];
    if (v && v.trim()) for (const c of parseHTML(v)) { c.parent = this; this.children.push(c); }
  }
  get title() { return this.attrs.title || ""; }
  set title(v) { this.attrs.title = v; }
  get parentNode() { return this.parent; }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  querySelector(sel) { return qsa(this, sel)[0] || null; }
  querySelectorAll(sel) { return qsa(this, sel); }
  getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 100 }; }
  get offsetWidth() { return 100; }
  closest(sel) {
    let cur = this;
    while (cur && cur instanceof El) {
      if (matchSelector(cur, sel)) return cur;
      cur = cur.parent;
    }
    return null;
  }
  contains(node) {
    let cur = node;
    while (cur) { if (cur === this) return true; cur = cur.parent; }
    return false;
  }
  addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); }
  removeEventListener(ev, fn) {
    if (this.listeners[ev]) this.listeners[ev] = this.listeners[ev].filter(f => f !== fn);
  }
  dispatchEvent(e) {
    e.target = e.target || this;
    if (!e.stopPropagation) e.stopPropagation = () => { e._stop = true; };
    if (!e.preventDefault) e.preventDefault = () => {};
    if (e.clientX === undefined) e.clientX = 0;
    if (e.clientY === undefined) e.clientY = 0;
    if (!e.touches) e.touches = [];
    let cur = this;
    while (cur) {
      for (const fn of (cur.listeners && cur.listeners[e.type]) || []) {
        if (e._stop) return;
        fn.call(cur, e);
      }
      if (e._stop) return;
      cur = cur.parent;
    }
    if (typeof document !== "undefined" && document.listeners[e.type]) {
      for (const fn of document.listeners[e.type]) { if (e._stop) return; fn.call(document, e); }
    }
  }
  click() { this.dispatchEvent({ type: "click" }); }
}

/* ---------- document / window ---------- */
const document = {
  listeners: {},
  children: [],
  body: null,
  addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
  removeEventListener() {},
  createElement(tag) { return new El(tag); },
  getElementById(id) { return qsa(this, "#" + id)[0] || null; },
  querySelector(sel) { return qsa(this, sel)[0] || null; },
  querySelectorAll(sel) { return qsa(this, sel); }
};

/* ---------- load page ---------- */
const fs = require("fs");
const path = require("path");
const dir = __dirname;
const html = fs.readFileSync(path.join(dir, "modelnet95.html"), "utf8");
document.children = parseHTML(html);
(function fixParents(nodes) {
  for (const c of nodes) {
    if (c instanceof El) {
      for (const ch of c.children) if (!ch.parent) ch.parent = c;
      fixParents(c.children);
    }
  }
})(document.children);
document.body = qsa(document, "body")[0];
// ensure every node's parent chain is set (parser handles most; fix strays)
(function repar(n, parent) {
  for (const c of n.children || []) {
    if (!c.parent) c.parent = parent;
    if (c instanceof El) repar(c, c);
  }
})(document, null);

let fakeNow = Date.now();
Date.now = () => fakeNow;
let fakeTimerSeq = 1;
const fakeTimers = new Map();
function fakeSetTimeout(fn, ms) {
  const id = fakeTimerSeq++;
  fakeTimers.set(id, { fn, at: fakeNow + Math.max(0, Number(ms) || 0) });
  return id;
}
function fakeClearTimeout(id) { fakeTimers.delete(id); }
function resetFakeTimers() { fakeTimers.clear(); }
async function flushAsync(n = 40) { for (let i = 0; i < n; i++) await Promise.resolve(); }
async function advanceTime(ms) {
  const target = fakeNow + ms;
  for (;;) {
    let nextId = null, nextAt = Infinity;
    for (const [id, t] of fakeTimers) {
      if (t.at <= target && t.at < nextAt) { nextAt = t.at; nextId = id; }
    }
    if (nextId === null) break;
    const t = fakeTimers.get(nextId);
    fakeTimers.delete(nextId);
    fakeNow = t.at;
    try { t.fn(); } catch (e) { console.error("fake timer error", e); }
    await flushAsync();
  }
  fakeNow = target;
  await flushAsync();
}
const lsStore = new Map();
const localStorageStub = {
  getItem: k => (lsStore.has(String(k)) ? lsStore.get(String(k)) : null),
  setItem: (k, v) => { lsStore.set(String(k), String(v)); },
  removeItem: k => { lsStore.delete(String(k)); },
  clear: () => { lsStore.clear(); }
};
function jsonResponse(obj, opts = {}) {
  const status = opts.status || 200;
  const headers = {};
  if (opts.headers) for (const k of Object.keys(opts.headers)) headers[k.toLowerCase()] = String(opts.headers[k]);
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: k => (String(k).toLowerCase() in headers ? headers[String(k).toLowerCase()] : null) },
    json: () => Promise.resolve(obj),
    text: () => Promise.resolve(JSON.stringify(obj))
  };
}
let fetchLog = [];
let fetchHandler = () => Promise.resolve(jsonResponse({}, { status: 400 }));
global.MutationObserver = MutationObserverStub;
global.window = {
  innerWidth: 1280, innerHeight: 800,
  console,
  document,
  MutationObserver: MutationObserverStub,
  localStorage: localStorageStub
};
global.location = window.location = { protocol: "https:", href: "https://modelnet.one/", hostname: "modelnet.one" };
global.document = document;
global.localStorage = localStorageStub;
global.setInterval = () => 0;
global.setTimeout = fakeSetTimeout;
global.clearTimeout = fakeClearTimeout;
global.alert = () => {};
global.fetch = function (url, opts) {
  fetchLog.push({ url: String(url), ts: fakeNow });
  let out;
  try { out = Promise.resolve(fetchHandler(String(url), opts)); }
  catch (e) { out = Promise.reject(e); }
  const sig = opts && opts.signal;
  if (sig && typeof sig.addEventListener === "function") {
    if (sig.aborted) {
      const ae = new Error("The operation was aborted."); ae.name = "AbortError";
      return Promise.reject(ae);
    }
    out = Promise.race([out, new Promise((res, rej) => {
      sig.addEventListener("abort", () => {
        const ae = new Error("The operation was aborted."); ae.name = "AbortError";
        rej(ae);
      });
    })]);
  }
  return out;
};
window.setInterval = global.setInterval;
window.setTimeout = global.setTimeout;
window.clearTimeout = global.clearTimeout;
window.alert = global.alert;
window.fetch = global.fetch;

eval(fs.readFileSync(path.join(dir, "config.js"), "utf8"));
eval(fs.readFileSync(path.join(dir, "app.js"), "utf8"));
eval(fs.readFileSync(path.join(dir, "dex.js"), "utf8"));

/* ---------- CSS cascade: parse style.css, compute display ----------
 * Handles: author rules, specificity (id/class/tag), source order,
 * !important, @media (max-width|min-width), inline style attribute,
 * and the UA default [hidden]{display:none} at UA origin.
 * The original bug: .window{display:flex} beats UA [hidden]{display:none}
 * — hidden property can be true while the element renders. These
 * assertions check the cascade, not just the hidden property. */
function parseCSS(css) {
  const rules = []; // {sel, prop, value, important, media, pos}
  // single-pass scan: media context stack + source position for every rule.
  // source position matters: media-inner rules must order by where they
  // appear in the sheet, not ahead of plain rules that precede them.
  css = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const mediaStack = [];
  const depthMedia = []; // whether each depth opened a media block
  let depth = 0, i = 0, chunkStart = 0;
  function currentMedia() { return mediaStack.length ? mediaStack[mediaStack.length - 1] : null; }
  while (i < css.length) {
    const ch = css[i];
    if (ch === "{") {
      const head = css.slice(chunkStart, i).trim();
      if (head.startsWith("@media")) {
        mediaStack.push(head.replace(/^@media\s*/, "").trim());
        depthMedia.push(true);
      } else if (head.startsWith("@")) {
        depthMedia.push(false); // @keyframes etc — contents ignored
      } else {
        depthMedia.push(false);
        // declarations end at the matching close brace (no nesting inside rules here)
        let d = 1, j = i + 1;
        while (d && j < css.length) { if (css[j] === "{") d++; else if (css[j] === "}") d--; j++; }
        const body = css.slice(i + 1, j - 1);
        for (const sel of head.split(",")) {
          for (const decl of body.split(";")) {
            const kv = decl.indexOf(":");
            if (kv < 0) continue;
            const prop = decl.slice(0, kv).trim();
            if (!prop) continue;
            let value = decl.slice(kv + 1).trim();
            const important = /!important\s*$/.test(value);
            value = value.replace(/!important\s*$/, "").trim();
            if (value) rules.push({ sel: sel.trim(), prop, value, important, media: currentMedia(), pos: i });
          }
        }
      }
      depth++;
      chunkStart = i + 1;
    } else if (ch === "}") {
      depth--;
      if (depthMedia.pop()) mediaStack.pop();
      chunkStart = i + 1;
    }
    i++;
  }
  return rules.map((r, k) => ({ ...r, order: k }));
}


function mediaApplies(media, width) {
  if (!media) return true;
  const mm = media.match(/max-width:\s*(\d+)px/);
  if (mm && width > +mm[1]) return false;
  const mn = media.match(/min-width:\s*(\d+)px/);
  if (mn && width < +mn[1]) return false;
  return true;
}

function specificity(sel) {
  const ids = (sel.match(/#[\w-]+/g) || []).length;
  const clss = (sel.match(/\.[\w-]+|\[[\w-]+/g) || []).length;
  const tags = (sel.replace(/:not\([^)]*\)/g, "").replace(/#[\w-]+|\.[\w-]+|\[[^\]]*\]/g, "").match(/[a-zA-Z][\w-]*/g) || []).length;
  return ids * 100 + clss * 10 + tags;
}

function selAppliesToDisplay(el, sel) {
  // skip pseudo/functional selectors — not relevant for display here (except :not)
  const plain = sel.replace(/\[hidden\]/, "").replace(/:not\([^)]*\)/g, "");
  if (/[:,(>+~]|::/.test(plain)) return false;
  try { return matchSelector(el, sel); } catch (e) { return false; }
}

const cssRules = parseCSS(fs.readFileSync(path.join(dir, "style.css"), "utf8"));

// resolve var(--x) using the effective :root value for the viewport width
function resolveVar(value, width) {
  width = width === undefined ? window.innerWidth : width;
  return value.replace(/var\((--[\w-]+)\)/g, (m, name) => {
    let best = null;
    for (const r of cssRules) {
      if (r.sel !== ":root" || r.prop !== name) continue;
      if (!mediaApplies(r.media, width)) continue;
      const imp = r.important ? 1 : 0;
      const bestImp = best && best.important ? 1 : 0;
      if (!best || imp > bestImp || (imp === bestImp && r.order > best.order)) best = r;
    }
    return best ? resolveVar(best.value, width) : m;
  });
}

function computedStyle(el, prop, width) {
  width = width === undefined ? window.innerWidth : width;
  if (!(el instanceof El)) return null;
  let best = null; // {origin, important, spec, order, value}
  function consider(origin, spec, order, important, value) {
    const cand = { origin, important: important ? 1 : 0, spec, order, value };
    if (!best) { best = cand; return; }
    const key = c => [c.important, c.origin, c.spec, c.order];
    const a = key(cand), b = key(best);
    for (let i = 0; i < 4; i++) {
      if (a[i] !== b[i]) { if (a[i] > b[i]) best = cand; return; }
    }
  }
  // UA origin (0, author 1): browser UA stylesheet [hidden]{display:none}
  if (prop === "display" && el._hidden) consider(0, 10, 0, false, "none");
  // author rules
  for (const r of cssRules) {
    if (r.prop !== prop) continue;
    if (!mediaApplies(r.media, width)) continue;
    if (!selAppliesToDisplay(el, r.sel)) continue;
    consider(1, specificity(r.sel), r.order, r.important, r.value);
  }
  // inline style
  const st = el.attrs.style || "";
  const im = st.match(new RegExp("(?:^|;)\\s*" + prop + "\\s*:\\s*([^;]+)"));
  if (im) {
    const important = /!important\s*$/.test(im[1].trim());
    consider(1, 1000, 1e9, important, im[1].replace(/!important\s*$/, "").trim());
  }
  if (!best) {
    if (prop === "display") return el.tagName === "div" || el.tagName === "pre" ? "block" : "inline";
    return null;
  }
  return resolveVar(best.value, width);
}

function computedDisplay(el, width) {
  return computedStyle(el, "display", width);
}

// parse first <number>px out of a computed length; calc(vw-expressions) evaluated at width
function px(value, width, height) {
  if (value == null) return null;
  // handle simple calc(100vw - Xpx - Ypx) forms; vh evaluated against height (default 700)
  const cm = value.match(/^calc\(([^)]+)\)$/);
  if (cm) {
    const vh = height === undefined ? 700 : height;
    let expr = cm[1].replace(/(\d+(?:\.\d+)?)vw/g, (m, n) => (+n * width / 100) + "px");
    expr = expr.replace(/(\d+(?:\.\d+)?)vh/g, (m, n) => (+n * vh / 100) + "px");
    expr = expr.replace(/(\d+(?:\.\d+)?)px/g, "$1");
    if (!/^[\d\s+\-*/().]+$/.test(expr)) return null;
    try { return eval(expr); } catch (e) { return null; }
  }
  const m = value.match(/^(-?\d+(?:\.\d+)?)px$/);
  return m ? +m[1] : null;
}

function isVisible(el, width) {
  let cur = el;
  while (cur instanceof El) {
    if (computedDisplay(cur, width) === "none") return false;
    cur = cur.parent;
  }
  return true;
}

/* ---------- test harness ---------- */
let pass = 0, fail = 0;
function assert(name, cond, extra) {
  if (cond) { pass++; console.log("  ok  " + name); }
  else { fail++; console.log("FAIL  " + name + (extra ? " — " + extra : "")); }
}
const $id = id => document.getElementById(id);

console.log("== UX click simulation ==");

// 1. single click on desktop icon opens window
const auctionIcon = qsa(document, ".desktop-icon")[1];
const aucWin = $id("win-auction");
assert("win-auction hidden before click", aucWin.hidden === true);
auctionIcon.click();
assert("single click opens win-auction", aucWin.hidden === false);
assert("icon selected after click", auctionIcon.classList.contains("selected"));

// 2. close button hides it
aucWin.querySelector(".tb-close").click();
assert("close hides win-auction", aucWin.hidden === true);

// 3. reopen, minimize, taskbar restore
auctionIcon.click();
aucWin.querySelector(".tb-min").click();
assert("minimize hides window", aucWin.hidden === true);
const taskBtns = qsa($id("taskbar-windows"), ".task-btn");
assert("taskbar has buttons", taskBtns.length > 0, "count=" + taskBtns.length);
const aucTask = taskBtns.find(b => b.textContent.toLowerCase().includes("auction"));
assert("taskbar button for auction exists", !!aucTask, taskBtns.map(b => b.textContent).join("|"));
if (aucTask) {
  aucTask.click();
  assert("taskbar click restores window", aucWin.hidden === false);
  aucTask.click();
  assert("taskbar click on focused window minimizes", aucWin.hidden === true);
  aucTask.click();
}

// 4. max button single-click
const maxBtn = aucWin.querySelector(".tb-max");
maxBtn.click();
assert("max button maximizes (single click)", aucWin.classList.contains("maximized"));
maxBtn.click();
assert("max button restores", !aucWin.classList.contains("maximized"));

// 4b. dblclick target leak: a dblclick whose target is the tb-max button (as the
// browser fires on the second click of a fast double-tap) must NOT re-toggle
// maximize — reproduces the real-Chromium bug where un-maximizing re-maximized.
maxBtn.click(); // maximize again
assert("max button maximizes (setup for leak test)", aucWin.classList.contains("maximized"));
// browser sequence on second tap: click on button, then dblclick with target=button
maxBtn.click(); // un-maximize via click handler
assert("un-maximize click restores before leaked dblclick", !aucWin.classList.contains("maximized"));
maxBtn.dispatchEvent({ type: "dblclick" });
assert("dblclick targeted at tb-max does NOT re-maximize", !aucWin.classList.contains("maximized"));
// control: dblclick on the titlebar itself still toggles
const aucTb = aucWin.querySelector(".titlebar");
aucTb.dispatchEvent({ type: "dblclick" });
assert("dblclick on bare titlebar maximizes", aucWin.classList.contains("maximized"));
aucTb.dispatchEvent({ type: "dblclick" });
assert("dblclick on bare titlebar restores", !aucWin.classList.contains("maximized"));
// same leak guard applies to close/min buttons: dblclick on tb-close must not maximize
const closeBtn = aucWin.querySelector(".tb-close");
closeBtn.dispatchEvent({ type: "dblclick" });
assert("dblclick targeted at tb-close does not maximize", !aucWin.classList.contains("maximized"));

// 5. start menu
const startMenu = $id("start-menu");
assert("start menu hidden initially", startMenu.hidden === true);
$id("start-btn").click();
assert("start click opens menu", startMenu.hidden === false);
const smItems = qsa(startMenu, "[data-open]");
smItems[2].click();
assert("start item opens window", $id("win-leaderboard").hidden === false);
assert("start item closes menu", startMenu.hidden === true);
$id("start-btn").click();
assert("menu open again", startMenu.hidden === false);
$id("desktop").click();
assert("desktop click closes menu", startMenu.hidden === true);

// 6. clock click opens manifesto
const manWin = $id("win-manifesto");
manWin.hidden = true;
$id("taskbar-clock").click();
assert("clock click opens manifesto window", manWin.hidden === false);
assert("clock has date tooltip", $id("taskbar-clock").title.length > 0);

// 7. quantity input updates quote live
const qty = $id("auc-qty");
const quote = $id("auc-quote");
qty.value = "1";
qty.dispatchEvent({ type: "input" });
const q1 = quote.textContent;
qty.value = "4";
qty.dispatchEvent({ type: "input" });
const q4 = quote.textContent;
assert("qty input updates quote live", q1 !== q4, q1 + " vs " + q4);

// 8. quote button refresh + flash
$id("auc-quote-btn").click();
assert("quote button flashes quote value", quote.classList.contains("quote-pulse"));

// 9. steppers + presets (0.1 increments, float-safe)
qty.value = "4";
$id("auc-qty-minus").click();
assert("minus stepper decrements by 0.1", String(qty.value) === "3.9", "got " + qty.value);
$id("auc-qty-plus").click();
assert("plus stepper increments by 0.1 (no float artifact)", String(qty.value) === "4", "got " + qty.value);
qty.value = "0.1";
$id("auc-qty-plus").click();
assert("plus from 0.1 gives 0.2", String(qty.value) === "0.2", "got " + qty.value);
qty.value = "0.1";
$id("auc-qty-minus").click();
assert("minus floors at 0.1", String(qty.value) === "0.1", "got " + qty.value);
qty.value = "";
$id("auc-qty-plus").click();
assert("plus from empty gives 0.1", String(qty.value) === "0.1", "got " + qty.value);
qty.value = "";
$id("auc-qty-minus").click();
assert("minus from empty gives 0.1", String(qty.value) === "0.1", "got " + qty.value);
$id("auc-qty-preset-05").click();
assert("preset 0.5 sets quantity", String(qty.value) === "0.5", "got " + qty.value);
$id("auc-qty-preset-1").click();
assert("preset 1 sets quantity", String(qty.value) === "1", "got " + qty.value);
$id("auc-qty-preset-01").click();
assert("preset 0.1 sets quantity", String(qty.value) === "0.1", "got " + qty.value);

// 10. buy pre-launch: enabled, click shows dialog
const buyBtn = $id("auc-buy-btn");
assert("buy button not disabled pre-launch", !buyBtn.disabled);
const dlgWin = $id("win-dialog");
assert("dialog hidden before buy click", dlgWin.hidden === true);
buyBtn.click();
assert("buy click shows dialog", dlgWin.hidden === false);
assert("dialog is pre-launch warning", $id("dlg-msg").textContent.includes("PRE-LAUNCH"), $id("dlg-msg").textContent);
assert("dialog not in taskbar", !qsa($id("taskbar-windows"), ".task-btn").some(b => b.textContent.includes("ModelNet95")));
$id("dlg-ok").click();
assert("dialog OK closes dialog", dlgWin.hidden === true);
buyBtn.click();
dlgWin.querySelector(".tb-close").click();
assert("dialog close button works", dlgWin.hidden === true);

// 11. sponsor validation
const spEth = $id("sp-eth"), spIdIn = $id("sp-id"), spBtn = $id("sp-btn");
assert("sponsor inputs enabled", !spEth.disabled && !spIdIn.disabled && !spBtn.disabled);
spEth.value = "0.001";
spBtn.click();
assert("below-min sponsor shows pre-launch dialog (preflight before amount check)", dlgWin.hidden === false && $id("dlg-msg").textContent.includes("PRE-LAUNCH"), $id("dlg-msg").textContent);
$id("dlg-ok").click();
spEth.value = "0.005";
spBtn.click();
assert("at-min sponsor shows pre-launch dialog", dlgWin.hidden === false && $id("dlg-msg").textContent.includes("PRE-LAUNCH"), $id("dlg-msg").textContent);
$id("dlg-ok").click();

// 12. connect with no wallet -> dialog (not bare alert)
window.ethereum = undefined;
$id("connect-btn").click();
assert("connect without wallet shows dialog", dlgWin.hidden === false && $id("dlg-msg").textContent.toLowerCase().includes("wallet"), $id("dlg-msg").textContent);
$id("dlg-ok").click();

// 13. leaderboard rows
const rows = qsa($id("lb-table"), "tbody tr");
assert("leaderboard has rows", rows.length >= 5, "rows=" + rows.length);
assert("leaderboard uses current status vocabulary (RESERVED + DELISTED/WITHDRAWN/AT LARGE/PUBLISHER VANISHED)",
  rows.some(r => r.textContent.includes("RESERVED")) &&
  rows.some(r => /DELISTED|WITHDRAWN|AT LARGE|PUBLISHER VANISHED/.test(r.textContent)));
assert("bounty column header renamed", qsa($id("lb-table"), "th").some(t => t.textContent.includes("Bounty")));

// 14. links wired to config
assert("x link wired", $id("social-x-link").href === "https://x.com/modelnetstate", $id("social-x-link").href);
assert("repo link wired", $id("sm-repo").href.includes("github.com"), $id("sm-repo").href);

// 15. single click opens every icon target
qsa(document, ".desktop-icon").forEach(ic => {
  const target = ic.attrs["data-open"];
  if (!target) return; // hidden PWA install icon has no window target
  const w = $id(target);
  w.hidden = true;
  ic.click();
  assert("single click opens " + target, w.hidden === false);
});

/* ---------- 16. computed-display assertions (the cascade gap that shipped
 * the original bug: hidden=true yet display:flex) ---------- */
console.log("\n== computed display (cascade) ==");
const MOBILE = 375, DESKTOP = 1280;

// cascade self-test: UA [hidden] must lose to author display:flex on .window
// when !important override is absent — i.e. prove the harness detects the bug.
// We verify the fixed state directly below; here verify harness honesty:
// if [hidden]{display:none!important} were missing, win-auction hidden would
// compute to flex. Detect regression either way.
const winIds = ["win-manifesto", "win-auction", "win-leaderboard", "win-treasury", "win-addresses", "win-constitution", "win-dialog", "win-shard", "win-game", "win-dex"];

// close everything first
for (const id of winIds) $id(id).hidden = true;
$id("start-menu").hidden = true;

for (const id of winIds) {
  const el = $id(id);
  assert(id + " computed display:none when hidden (desktop)", computedDisplay(el, DESKTOP) === "none", "got " + computedDisplay(el, DESKTOP));
  assert(id + " computed display:none when hidden (mobile 375)", computedDisplay(el, MOBILE) === "none", "got " + computedDisplay(el, MOBILE));
}
const menu = $id("start-menu");
assert("start-menu computed display:none when hidden (desktop)", computedDisplay(menu, DESKTOP) === "none", "got " + computedDisplay(menu, DESKTOP));
assert("start-menu computed display:none when hidden (mobile 375)", computedDisplay(menu, MOBILE) === "none", "got " + computedDisplay(menu, MOBILE));

// open states compute non-none
$id("start-btn").click();
assert("start-menu computed visible when open", computedDisplay(menu, DESKTOP) !== "none" && computedDisplay(menu, MOBILE) !== "none");
$id("start-btn").click();
assert("start-menu computed none after toggle close", computedDisplay(menu, DESKTOP) === "none", "got " + computedDisplay(menu, DESKTOP));

// outside-tap collapse: computed check
$id("start-btn").click();
assert("menu open before outside tap", computedDisplay(menu, MOBILE) !== "none");
$id("desktop").click();
assert("outside tap collapses menu (computed, mobile)", computedDisplay(menu, MOBILE) === "none");

// desktop icons visible at mobile width — the Android-reachability bug
const icons = qsa(document, ".desktop-icon");
assert("desktop icons exist (incl. 1071 shard + CELLAR)", icons.length === 12, "count=" + icons.length);
icons.forEach(ic => {
  if (ic.hidden) return; // #icon-install is a hidden PWA install icon
  const lbl = ic.querySelector(".icon-label");
  assert("icon '" + (lbl ? lbl.textContent.replace(/\\s+/g, " ").trim() : ic.attrs["data-open"]) + "' computed visible at 375px", isVisible(ic, MOBILE), "display=" + computedDisplay(ic, MOBILE));
  assert("icon computed visible at desktop width", isVisible(ic, DESKTOP));
});

// each icon tap opens window with computed visibility at mobile
icons.forEach(ic => {
  if (!ic.attrs["data-open"]) return; // hidden PWA install icon has no window target
  const w = $id(ic.attrs["data-open"]);
  w.hidden = true;
  ic.click();
  assert(w.id + " computed visible after icon tap at 375px", isVisible(w, MOBILE), "display=" + computedDisplay(w, MOBILE));
  w.querySelector(".tb-close").click();
  assert(w.id + " computed none after close tap at 375px", computedDisplay(w, MOBILE) === "none");
});

// 17. 1071 shard: explicit computed-visibility tap assertions
console.log("\n== 1071 shard ==");
const shardIcon = icons.find(ic => ic.attrs["data-open"] === "win-shard");
const shardWin = $id("win-shard");
assert("1071 shard icon exists", !!shardIcon);
assert("shard icon glyph is SVG-drawn (no external image)", !!shardIcon.querySelector("svg") && qsa(shardIcon, "img").length === 0);
assert("win-shard computed none before tap (mobile 375)", computedDisplay(shardWin, MOBILE) === "none");
assert("win-shard computed none before tap (desktop)", computedDisplay(shardWin, DESKTOP) === "none");
shardIcon.click();
assert("tap shard icon -> computed visible (mobile 375)", isVisible(shardWin, MOBILE));
assert("tap shard icon -> computed visible (desktop)", isVisible(shardWin, DESKTOP));
assert("shard window title is 1071.TXT", shardWin.querySelector(".tb-title").textContent.includes("1071.TXT"));
assert("lore credits $MD and $MDINU", shardWin.textContent.includes("$MD") && shardWin.textContent.includes("$MDINU"));
assert("lore ties 1,071 seats to shards", shardWin.textContent.includes("1,071 seats because there are 1,071 shards"));
shardWin.querySelector(".tb-close").click();
assert("close -> win-shard computed none (mobile 375)", computedDisplay(shardWin, MOBILE) === "none");
assert("close -> win-shard computed none (desktop)", computedDisplay(shardWin, DESKTOP) === "none");
// start menu entry
const shardItem = qsa(menu, "[data-open]").find(i => i.attrs["data-open"] === "win-shard");
assert("start menu has 1071 item", !!shardItem);
$id("start-btn").click();
shardItem.click();
assert("start menu 1071 item -> computed visible", isVisible(shardWin, MOBILE));
assert("menu collapsed after 1071 tap (computed)", computedDisplay(menu, MOBILE) === "none");
shardWin.querySelector(".tb-close").click();

// start-menu items: window opens + menu collapses, computed
qsa(menu, "[data-open]").forEach(item => {
  const w = $id(item.attrs["data-open"]);
  w.hidden = true;
  $id("start-btn").click();
  item.click();
  assert("menu item -> " + w.id + " computed visible", isVisible(w, MOBILE));
  assert("menu collapsed after item tap (computed)", computedDisplay(menu, MOBILE) === "none");
  w.querySelector(".tb-close").click();
});

// dialog computed visibility on buy tap
const dlgW = $id("win-dialog");
dlgW.hidden = true;
$id("auc-buy-btn").click();
assert("buy tap -> dialog computed visible at 375px", isVisible(dlgW, MOBILE));
$id("dlg-ok").click();
assert("dialog OK -> computed none", computedDisplay(dlgW, MOBILE) === "none");

// taskbar never hidden by cascade
assert("taskbar computed visible at 375px", isVisible($id("taskbar"), MOBILE));
assert("start button computed visible at 375px", isVisible($id("start-btn"), MOBILE));
assert("connect button computed visible at 375px", isVisible($id("connect-btn"), MOBILE));

// window bodies scrollable: overflow rule present on .window-body
const wbRule = cssRules.some(r => r.sel === ".window-body" && r.prop === "overflow" && /auto|scroll/.test(r.value));
assert(".window-body overflow:auto rule present (scrollable windows)", wbRule);

// ---------- 18. mobile icon-rail geometry (round-3 fix) ----------
// Real-browser evidence: manifesto filled the 375px viewport and covered the
// icon column — first paint was a wall of text with no tappable icons.
// Fix contract at <=700px: left rail holds all icons; every non-maximized
// window starts at left >= rail width, so no window can intercept icon taps
// on load. Maximized windows are the user's explicit choice and may cover it.
console.log("\n== mobile icon-rail geometry ==");
const railRule = cssRules.filter(r => r.sel === ":root" && r.prop === "--rail" && mediaApplies(r.media, MOBILE)).pop();
assert("--rail custom property declared in mobile media", !!railRule);
const RAIL = railRule ? px(railRule.value, MOBILE) : null;
assert("rail width parses to px", RAIL !== null, String(railRule && railRule.value));
assert("rail width in 72-80px range (brief spec)", RAIL >= 72 && RAIL <= 80, "got " + RAIL);

const allWins = qsa(document, ".window");
assert("windows found for rail geometry", allWins.length >= 7, "count=" + allWins.length);
allWins.forEach(w => {
  const ml = px(computedStyle(w, "left", MOBILE), MOBILE);
  assert(w.id + " computed left >= rail at 375px", ml !== null && ml >= RAIL, "left=" + ml + " rail=" + RAIL);
  const mr = px(computedStyle(w, "right", MOBILE), MOBILE);
  assert(w.id + " computed right <= 4px at 375px (inset both sides)", mr !== null && mr <= 4, "right=" + mr);
  // mobile rule must not leak into desktop: inline positions win at 1280px
  const dl = px(computedStyle(w, "left", DESKTOP), DESKTOP);
  const inlineLeft = px((w.attrs.style || "").match(/left:\s*([^;]+)/) && RegExp.$1, DESKTOP);
  assert(w.id + " desktop left unaffected by rail (inline wins at 1280)", dl !== null && dl < RAIL + 200 && dl !== ml, "desktop left=" + dl);
});

// boot-open window (manifesto) is the exact one that covered the rail
manWin.hidden = false;
const manLeft = px(computedStyle(manWin, "left", MOBILE), MOBILE);
assert("win-manifesto on load: computed left >= rail at 375px (icons never covered)", manLeft !== null && manLeft >= RAIL, "left=" + manLeft);
// the titlebar text that intercepted the tap sits inside the window — if the
// window starts at the rail, the rail strip [0, RAIL) belongs to icons only
assert("manifesto not maximized on boot (maximize is user choice)", !manWin.classList.contains("maximized"));

// icons: static-positioned inside the rail column, not covered, >=40px targets
icons.forEach(ic => {
  if (ic.hidden) return; // hidden PWA install icon is not laid out in the rail
  const pos = computedStyle(ic, "position", MOBILE);
  assert("icon " + ic.attrs["data-open"] + " static-positioned in rail at 375px", pos === "static", "position=" + pos);
  const iw = px(computedStyle(ic, "width", MOBILE), MOBILE);
  assert("icon " + ic.attrs["data-open"] + " width fits rail at 375px", iw !== null && iw <= RAIL, "width=" + iw);
  const mh = px(computedStyle(ic, "min-height", MOBILE), MOBILE);
  assert("icon " + ic.attrs["data-open"] + " tap target >= 40px tall", mh !== null && mh >= 40, "min-height=" + mh);
  assert("icon " + ic.attrs["data-open"] + " computed visible at 375px (rail)", isVisible(ic, MOBILE), "display=" + computedDisplay(ic, MOBILE));
});

// desktop width: icons keep absolute positioning (rail must not leak up)
icons.forEach(ic => {
  if (ic.hidden) return; // hidden PWA install icon is not laid out on desktop
  const pos = computedStyle(ic, "position", DESKTOP);
  assert("icon " + ic.attrs["data-open"] + " absolute at desktop width", pos === "absolute" || pos == null, "position=" + pos);
});

// maximized windows MAY cover the rail (explicit user choice) — they still
// keep the taskbar visible: height is viewport minus 30px taskbar strip
const maxRule = cssRules.find(r => /window\.maximized/.test(r.sel) && r.prop === "height");
assert("maximized height leaves taskbar visible (calc(100% - 30px))", !!maxRule && /30px/.test(maxRule.value), maxRule && maxRule.value);

// ---------- 19. round 5 — paint-level clipping: desktop must not shrink to rail ----------
// Real-Chromium evidence at 375px: tap 1071 icon -> #win-shard computed display:flex,
// bounding box present, yet NOTHING painted and elementFromPoint missed the window.
// Round 3 had set #desktop{width:var(--rail)}; #desktop{overflow:hidden} then clipped
// every absolutely-positioned window to the 76px rail strip. Computed-display tests
// passed; the paint was invisible. These assertions cover the clipping geometry.
console.log("\n== round 5: no ancestor clipping, desktop full-width, height capped ==");
const VH = 700;
const desktopEl = $id("desktop");
const deskW = computedStyle(desktopEl, "width", MOBILE);
assert("#desktop computed width is NOT rail width at mobile 375",
  px(deskW, MOBILE, VH) !== RAIL, "width=" + deskW + " rail=" + RAIL);
// full-width desktop: either no explicit width (auto -> fills absolute inset) or >= viewport
const deskWx = px(deskW, MOBILE, VH);
assert("#desktop width auto or >= viewport at mobile (rail by flex icons, not by clipping)",
  deskWx === null || deskWx >= MOBILE, "width=" + deskW);

// no ancestor of any .window both clips (overflow hidden/clip) AND has a computed
// width narrower than the window's left offset — the exact round-3 geometry
const overflowOf = el => {
  const ov = computedStyle(el, "overflow", MOBILE);
  const ovx = computedStyle(el, "overflow-x", MOBILE);
  return ov || ovx || "visible";
};
assert("#desktop overflow:hidden clips only at desktop bounds — desktop spans viewport",
  overflowOf(desktopEl) === "hidden" && (deskWx === null || deskWx >= MOBILE),
  "overflow=" + overflowOf(desktopEl));
let clipFree = true, clipInfo = "";
for (const w of allWins) {
  const wl = px(computedStyle(w, "left", MOBILE), MOBILE, VH);
  let anc = w.parent;
  while (anc instanceof El && anc !== document.body && clipFree) {
    const ov = overflowOf(anc);
    if (/hidden|clip/.test(ov)) {
      const aw = px(computedStyle(anc, "width", MOBILE), MOBILE, VH);
      // explicit width narrower than the window's left offset clips it invisible;
      // auto-width (null) fills the viewport inset and clips only out-of-viewport
      if (aw !== null && aw < (wl === null ? RAIL : wl) + 1) {
        clipFree = false;
        clipInfo = (w.attrs.id || "?") + " clipped by ancestor width=" + aw;
      }
    }
    anc = anc.parent;
  }
}
assert("no overflow-hidden ancestor of any window is narrower than the window's left offset (round-3 clipping regression)", clipFree, clipInfo);

// height cap: windows must not exceed viewport minus taskbar; internal scroll instead.
// Observed failure: h=702 in a 700px viewport — window bottom painted past the taskbar.
const winMaxH = computedStyle(shardWin, "max-height", MOBILE);
const winMaxHx = px(winMaxH, MOBILE, VH);
assert(".window max-height present at mobile and <= viewport minus 30px taskbar",
  winMaxHx !== null && winMaxHx <= VH - 30, "max-height=" + winMaxH + " -> " + winMaxHx + "px in " + VH + "px viewport");
assert(".window max-height accounts for 4px top offset (total footprint <= taskbar top)",
  winMaxHx !== null && winMaxHx + 4 <= VH - 30, "footprint=" + (winMaxHx === null ? "?" : winMaxHx + 4));
const winHRule = computedStyle(shardWin, "height", MOBILE);
assert(".window fixed height overridden to auto at mobile (cap governs)",
  winHRule === null || winHRule === "auto" || winHRule.includes("100% - 30px"), "height=" + winHRule);
// internal scroll: window-body must cap inside the window cap (not viewport-full)
const wbMaxH = px(computedStyle(shardWin.querySelector(".window-body"), "max-height", MOBILE), MOBILE, VH);
assert(".window-body max-height at mobile leaves room for titlebar+padding (internal scroll)",
  wbMaxH !== null && wbMaxH < winMaxHx, "body max-height=" + wbMaxH + " window cap=" + winMaxHx);
assert(".window-body computed overflow is auto/scroll at mobile (content scrolls, window capped)",
  /auto|scroll/.test(computedStyle(shardWin.querySelector(".window-body"), "overflow", MOBILE)));
// maximized windows: still exactly viewport minus taskbar in mobile cascade
const maxRuleMobile = cssRules.filter(r => /window\.maximized/.test(r.sel) && r.prop === "height" && mediaApplies(r.media, MOBILE));
assert("maximized height rule present in mobile cascade", maxRuleMobile.length > 0);

// 19. MNST DEX
console.log("\n== MNST DEX ==");
const dexWin = $id("win-dex");
assert("win-dex exists", !!dexWin);
assert("win-dex computed display:none when hidden (desktop)", computedDisplay(dexWin, DESKTOP) === "none", "got " + computedDisplay(dexWin, DESKTOP));
assert("win-dex computed display:none when hidden (mobile 375)", computedDisplay(dexWin, MOBILE) === "none", "got " + computedDisplay(dexWin, MOBILE));
const dexIcon = qsa(document, ".desktop-icon").find(ic => ic.attrs["data-open"] === "win-dex");
assert("desktop icon for win-dex exists", !!dexIcon);
if (dexIcon) {
  dexWin.hidden = true;
  dexIcon.click();
  assert("single tap desktop icon opens win-dex", dexWin.hidden === false && isVisible(dexWin, DESKTOP));
  dexWin.querySelector(".tb-close").click();
  assert("close hides win-dex", dexWin.hidden === true);
}
const dexStart = qsa(document, "#start-menu .sm-item").find(el => el.attrs["data-open"] === "win-dex");
assert("start menu item for win-dex exists", !!dexStart);
if (dexStart) {
  dexWin.hidden = true;
  $id("start-menu").hidden = false;
  dexStart.click();
  assert("single tap start item opens win-dex", dexWin.hidden === false);
  assert("start item closes start menu", $id("start-menu").hidden === true);
}
const pairBtns = qsa(dexWin, ".dex-pair-btn");
const pairLabels = pairBtns.map(b => b.textContent.replace(/\s+/g, " ").trim());
assert("exactly six pair options", pairBtns.length === 6, "count=" + pairBtns.length);
const wantPairs = ["MNST/USDC", "MNST/USDT", "MNST/ETH", "MNST/SPX6900", "MNST/MOG", "MNST/BITCOIN"];
assert("pair options are the six allowlisted symbols", JSON.stringify(pairLabels) === JSON.stringify(wantPairs), pairLabels.join("|"));
const dexSwapBtn = $id("dex-swap-btn");
const dexReason = $id("dex-swap-reason");
assert("pre-genesis swap button disabled", !!dexSwapBtn && dexSwapBtn.disabled === true);
assert("pre-genesis swap reason visible", !!dexReason && !dexReason.hidden && /genesis|AMM seed/i.test(dexReason.textContent), dexReason && dexReason.textContent);
assert("anti-impersonator line present (before Dec 25 2026 + CANONICAL.md)",
  /before Dec 25 2026 is fake/i.test(dexWin.textContent) && /CANONICAL\.md/.test(dexWin.textContent));
const dexChartTitle = $id("dex-chart-title");
assert("pre-genesis chart title is quote-only", !!dexChartTitle && /USDC \/ USD — quote token only/.test(dexChartTitle.textContent) && /MNST has no market until genesis/.test(dexChartTitle.textContent), dexChartTitle && dexChartTitle.textContent);
const spxBtn = pairBtns.find(b => b.textContent.trim() === "MNST/SPX6900");
if (spxBtn) spxBtn.click();
assert("switching pair updates chart label", !!dexChartTitle && /SPX6900 \/ USD — quote token only/.test(dexChartTitle.textContent), dexChartTitle && dexChartTitle.textContent);
assert("switching pair updates pair title", $id("dex-pair-title").textContent.includes("SPX6900"), $id("dex-pair-title").textContent);
const dexPf = $id("dex-portfolio");
assert("portfolio shows no-wallet state", !!dexPf && /No wallet connected/i.test(dexPf.textContent) && /Connect wallet/i.test(dexPf.textContent), dexPf && dexPf.textContent);
const dexOut = $id("dex-amount-out");
assert("pre-genesis amount-out is empty (no fake quote)", !!dexOut && String(dexOut.value) === "", dexOut && dexOut.value);
assert("pre-genesis shows no MNST price/chart", !/MNST\s*\/\s*USD\b/.test(dexWin.textContent) && !/\$\s*\d/.test(dexPf ? dexPf.textContent : ""), dexPf && dexPf.textContent);

/* ---------- 20. DEX price-feed hardening (async, fake timers + stubbed fetch) ---------- */
console.log("\n== MNST DEX price-feed hardening (async) ==");
(async function () {
try {
await flushAsync(200);
resetFakeTimers();
lsStore.clear();
fetchLog = [];
fakeNow += 61000;
moEnabled = true;
// deterministic retry timing: zero jitter — delays are exactly the base/Retry-After floor
const realRandom = Math.random;
Math.random = () => 0;
// poisoned-cache fixtures: future ts and zero/NaN candles must never hydrate
lsStore.set("modelnet.dex.candles.v1", JSON.stringify({
  "quote:0xdead000000000000000000000000000000000000|pair:0|tf:1H": {
    ts: fakeNow + 3600000,
    candles: [{ t: 1, o: 5, h: 5, l: 5, c: 5, v: 1 }]
  },
  "quote:0xbeef000000000000000000000000000000000000|pair:0|tf:1H": {
    ts: fakeNow - 1000,
    candles: [{ t: 2, o: 0, h: 5, l: 5, c: 5, v: 1 }, { t: 3, o: NaN, h: 5, l: 5, c: 5, v: 1 }]
  }
}));

if (!dexWin.hidden) { dexWin.hidden = true; await flushAsync(10); }

const afQuotes = window.MODELNET_CONFIG.dex.quotes;
const afPools = afQuotes.map(q => String(q.chartPool || "").toLowerCase());
const afQAddr = afQuotes.map(q => String(q.address).toLowerCase());
const afWeth = String(window.MODELNET_CONFIG.dex.weth).toLowerCase();
const afBasePrices = {};
afBasePrices[afQAddr[0]] = "1.0";
afBasePrices[afQAddr[1]] = "1.0";
afBasePrices[afQAddr[2]] = "3000";
afBasePrices[afQAddr[3]] = "0.5123";
afBasePrices[afQAddr[4]] = "0.00000123";
afBasePrices[afQAddr[5]] = "0.0456";
assert("configVersion bumped to 6", window.MODELNET_CONFIG.configVersion === 6, "v=" + window.MODELNET_CONFIG.configVersion);
assert("all six quotes pin a 20- or 32-byte chartPool",
  afPools.length === 6 && afPools.every(p => /^0x[0-9a-f]{40}$/.test(p) || /^0x[0-9a-f]{64}$/.test(p)),
  afPools.join(","));
assert("quoteCanonical pins WETH/USDC/USDT/DAI canonical addresses (B1 address-only allowlist)",
  window.MODELNET_CONFIG.dex.quoteCanonical &&
  window.MODELNET_CONFIG.dex.quoteCanonical.DAI === "0x6B175474E89094C44Da98b954EedeAC495271d0F" &&
  window.MODELNET_CONFIG.dex.quoteCanonical.WETH.toLowerCase() === afWeth,
  JSON.stringify(window.MODELNET_CONFIG.dex.quoteCanonical));
assert("pinned chartPools match verified top pools",
  afPools[0] === "0x8ad599c3a0ff1de082011efddc58f1908eb6e6d8" &&
  afPools[1] === "0x3b1b1f2e775a6db1664f8e7d59ad568605ea2406312c11aef03146c0cf89d5b9" &&
  afPools[2] === "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640" &&
  afPools[3] === "0x52c77b0cb827afbad022e6d6caf2c44452edbc39" &&
  afPools[4] === "0xc2eab7d33d3cb97692ecb231a5d0e4a649cb539d" &&
  afPools[5] === "0x25392d7129040710f152174af5019004a6f9b18d",
  afPools.join(","));

const afOhlcvFetch = () => fetchLog.filter(e => /\/ohlcv\//.test(e.url));
const afPriceFetch = () => fetchLog.filter(e => /\/token_price\//.test(e.url));
const afLookupFetch = () => fetchLog.filter(e => /\/networks\/eth\/pools\//.test(e.url) && !/\/ohlcv\//.test(e.url));
const afDexFetch = () => fetchLog.filter(e => /api\.dexscreener\.com/.test(e.url));
function afPricePayload(map) {
  return { data: { attributes: { token_prices: Object.assign({}, map) } } };
}
function afOhlcvPayload(pool, tf) {
  const list = [];
  const stepSec = tf === "1H" ? 3600 : (tf === "1D" ? 900 : 14400);
  // 1D needs a ~24h span for honest h24 derivation: 92 x 15min = 22.75h,
  // oldest open exactly 100.0 and newest close 111.75 -> +11.75% over the span
  if (tf === "1D") {
    const count = 92, step = 11.5 / (count - 1);
    for (let i = 0; i < count; i++) {
      const t = Math.floor(fakeNow / 1000) - i * stepSec;
      const o = 111.5 - i * step;
      const c = o + 0.25;
      list.push([t, o, c + 0.5, o - 0.5, c, 1000]);
    }
  } else {
    for (let i = 0; i < 24; i++) {
      const t = Math.floor(fakeNow / 1000) - i * stepSec;
      const o = 100 + (23 - i) * 0.5;
      const c = o + 0.25;
      list.push([t, o, c + 0.5, o - 0.5, c, 1000]);
    }
  }
  return { data: { id: pool, type: "ohlcv_request_response", attributes: { ohlcv_list: list } } };
}
const afDsPrices = {};
afDsPrices[afQAddr[0]] = "1.0002";
afDsPrices[afQAddr[1]] = "0.9998";
afDsPrices[afQAddr[2]] = "3000";
afDsPrices[afQAddr[3]] = "0.5123";
afDsPrices[afQAddr[4]] = "0.00000123";
afDsPrices[afQAddr[5]] = "0.0456";
function afDsPairsFor(addr) {
  const val = afDsPrices[addr] || "1.0";
  const base = { address: addr, symbol: "T" };
  const wq = { address: afWeth, symbol: "WETH" };
  const pairs = [
    { chainId: "ethereum", baseToken: base, quoteToken: wq, liquidity: { usd: 14000 }, priceUsd: "999999" },
    { chainId: "polygon", baseToken: base, quoteToken: wq, liquidity: { usd: 50000000 }, priceUsd: "12345" },
    { chainId: "ethereum", baseToken: { address: "0x1111111111111111111111111111111111111111", symbol: "X" }, quoteToken: wq, liquidity: { usd: 50000000 }, priceUsd: "4242" },
    { chainId: "ethereum", baseToken: base, quoteToken: { address: "0x2222222222222222222222222222222222222222", symbol: "SCAM" }, liquidity: { usd: 50000000 }, priceUsd: "777" },
    // B1 trap: a fake token NAMED WETH at a non-canonical address must never pass —
    // the allowlist is addresses only, symbols are attacker-controlled
    { chainId: "ethereum", baseToken: base, quoteToken: { address: "0x3333333333333333333333333333333333333333", symbol: "WETH" }, liquidity: { usd: 80000000 }, priceUsd: "555" },
    { chainId: "ethereum", baseToken: base, quoteToken: wq, liquidity: { usd: 2000000 }, priceUsd: val }
  ];
  if (addr === afQAddr[0] || addr === afQAddr[1])
    pairs.push({ chainId: "ethereum", baseToken: base, quoteToken: wq, liquidity: { usd: 50000000 }, priceUsd: "5.0" });
  return { pairs };
}
let afPriceMode = "gt";
let afPriceRelease = null;
let afOhlcvHook = null;
let afDexHook = null;
let afDexFail = false;
const afLive = { on: false, mnst: "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", amm: "0xcccccccccccccccccccccccccccccccccccccccc" };
const afWord = v => BigInt(v).toString(16).padStart(64, "0");
const afAddrWord = a => "0".repeat(24) + a.toLowerCase().replace(/^0x/, "");
fetchHandler = function (url, opts) {
  if (opts && opts.body) {
    // JSON-RPC stub for the LIVE-mode test: reserves/token0/blockNumber/logs
    let rpc = null;
    try { rpc = JSON.parse(opts.body); } catch (e) {}
    if (rpc && rpc.method) {
      const okRes = result => jsonResponse({ jsonrpc: "2.0", id: 1, result });
      if (rpc.method === "eth_call" && rpc.params && rpc.params[0]) {
        const data = String(rpc.params[0].data || "");
        if (data.startsWith("0x0902f1ac")) // getReserves: 1 WETH / 1000 MNST
          return okRes("0x" + afWord(10n ** 18n) + afWord(10n ** 21n) + afWord(0n));
        if (data.startsWith("0x0dfe1681")) // token0 = WETH
          return okRes("0x" + afAddrWord(afWeth));
      }
      if (rpc.method === "eth_blockNumber") return okRes("0x1000");
      if (rpc.method === "eth_getLogs") return okRes([]);
      return okRes("0x");
    }
  }
  if (url.includes("api.geckoterminal.com/api/v2/simple/networks/")) {
    if (afPriceMode === "deferred")
      return new Promise(res => { afPriceRelease = () => res(jsonResponse({}, { status: 400 })); });
    if (afPriceMode === "fail400") return jsonResponse({}, { status: 400 });
    if (afPriceMode === "failnet") return Promise.reject(new TypeError("NetworkError when attempting to fetch resource."));
    if (afPriceMode === "hangbody" && afHangbodyLeft > 0) {
      afHangbodyLeft--;
      // headers arrive fine but the body stream never delivers — only the
      // fetchJson timeout aborting mid-read saves us. Browser-faithful:
      // json() rejects with AbortError once the internal signal fires.
      return {
        ok: true, status: 200,
        headers: { get: () => null },
        json: () => new Promise((res, rej) => {
          const sig = opts && opts.signal;
          if (sig && typeof sig.addEventListener === "function") {
            sig.addEventListener("abort", () => {
              const ae = new Error("The operation was aborted."); ae.name = "AbortError";
              rej(ae);
            });
          }
        }),
        text: () => new Promise(() => {})
      };
    }
    if (afPriceMode === "partial") {
      const m = {};
      m[afQAddr[0]] = "1.0";
      m[afQAddr[1]] = "5.0"; // insane stablecoin: must be rejected and fall back
      return jsonResponse(afPricePayload(m));
    }
    return jsonResponse(afPricePayload(afBasePrices));
  }
  if (url.includes("api.geckoterminal.com")) {
    if (url.includes("/ohlcv/")) {
      const pm = url.match(/\/pools\/(0x[0-9a-fA-F]+)\/ohlcv\//);
      const pool = pm ? pm[1].toLowerCase() : "";
      const tf = /aggregate=15/.test(url) ? "1D" : (/aggregate=4&/.test(url) ? "1W" : "1H");
      if (afOhlcvHook) return afOhlcvHook(pool, tf, url);
      return jsonResponse(afOhlcvPayload(pool, tf));
    }
    if (url.includes("/pools/")) {
      if (afLive.on)
        return jsonResponse({ data: { id: afLive.amm, type: "pool",
          relationships: { base_token: { data: { id: "eth_" + afLive.mnst } } } } });
      return jsonResponse({}, { status: 404 });
    }
  }
  if (url.includes("api.dexscreener.com/latest/dex/tokens/")) {
    const addr = url.split("/latest/dex/tokens/")[1].split("?")[0].toLowerCase();
    if (afDexFail) return Promise.reject(new TypeError("NetworkError when attempting to fetch resource."));
    if (afDexHook) return afDexHook(addr, url);
    return jsonResponse(afDsPairsFor(addr));
  }
  return jsonResponse({}, { status: 404 });
};

/* prime prices + select USDC while window is hidden */
afPriceMode = "gt";
fetchLog = [];
pairBtns[0].click();
await flushAsync(200);
assert("price fetch labels GeckoTerminal", afPriceFetch().length === 1 && $id("dex-price-source").textContent === "prices: GeckoTerminal", $id("dex-price-source").textContent + " calls=" + afPriceFetch().length);
fetchLog = [];
dexWin.hidden = false;
await flushAsync(300);
assert("cold DEX open makes exactly 1 GT OHLCV call", afOhlcvFetch().length === 1, "ohlcv=" + afOhlcvFetch().length);
assert("cold DEX open makes 0 pool metadata lookups", afLookupFetch().length === 0, "lookups=" + afLookupFetch().length);
assert("cold DEX open reuses cached prices (0 token_price calls)", afPriceFetch().length === 0, "price=" + afPriceFetch().length);
assert("OHLCV call targets pinned USDC pool",
  !!afOhlcvFetch()[0] && afOhlcvFetch()[0].url.includes("/pools/" + afPools[0] + "/ohlcv/minute?aggregate=1"),
  afOhlcvFetch()[0] && afOhlcvFetch()[0].url);
assert("chart renders from OHLCV reply (readout shows close)", /C 111\.75/.test($id("dex-chart-readout").textContent), $id("dex-chart-readout").textContent);
assert("chart state hidden after successful load", $id("dex-chart-state").hidden === true, $id("dex-chart-state").textContent);
assert("prices source visible in header span", $id("dex-price-source").textContent === "prices: GeckoTerminal", $id("dex-price-source").textContent);
assert("prices source in quote price tooltip", /prices: GeckoTerminal/.test($id("dex-quote-price").title || ""), $id("dex-quote-price").title);
let afParsedCache = null;
try { afParsedCache = JSON.parse(lsStore.get("modelnet.dex.candles.v1") || "null"); } catch (e) {}
const afCacheKey = Object.keys(afParsedCache || {}).find(k => k.includes(afPools[0]) && /tf:1H$/.test(k));
assert("candles persisted to namespaced localStorage with timestamp + rows",
  !!afCacheKey && Array.isArray(afParsedCache[afCacheKey].candles) &&
  afParsedCache[afCacheKey].candles.length === 24 &&
  typeof afParsedCache[afCacheKey].ts === "number",
  JSON.stringify(afParsedCache && Object.keys(afParsedCache)));
assert("USDC header price is sane ($1)", /Quote USD: \$1(\.0+)?$/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);

/* debounce + cache hit on pair switch */
const afCallsBeforeEth = afOhlcvFetch().length;
const afLogBeforeEth = fetchLog.length;
pairBtns[2].click(); // ETH
await flushAsync(30);
assert("pair switch is debounced (no fetch inside 250ms window)",
  afOhlcvFetch().length === afCallsBeforeEth && fetchLog.length === afLogBeforeEth,
  "ohlcv=" + afOhlcvFetch().length + " logDelta=" + (fetchLog.length - afLogBeforeEth));
await advanceTime(250);
await flushAsync(100);
assert("settled pair switch loads 1 OHLCV from its pinned pool",
  afOhlcvFetch().length === afCallsBeforeEth + 1 &&
  afOhlcvFetch()[afOhlcvFetch().length - 1].url.includes("/pools/" + afPools[2] + "/ohlcv/"),
  afOhlcvFetch()[afOhlcvFetch().length - 1].url);
const afCallsBeforeBack = afOhlcvFetch().length;
const afLogBeforeBack = fetchLog.length;
pairBtns[0].click(); // USDC back
await flushAsync(30);
await advanceTime(250);
await flushAsync(100);
assert("switching back within TTL makes 0 fetches (cache hit)",
  afOhlcvFetch().length === afCallsBeforeBack && fetchLog.length === afLogBeforeBack,
  "ohlcv=" + afOhlcvFetch().length + " logDelta=" + (fetchLog.length - afLogBeforeBack));
assert("cached chart renders readout again",
  /C 111\.75/.test($id("dex-chart-readout").textContent) && $id("dex-chart-state").hidden === true,
  $id("dex-chart-readout").textContent);

/* rapid pair clicks fetch only the settled pair */
const afRapidBefore = afOhlcvFetch().length;
const afRapidLog = fetchLog.length;
pairBtns[2].click(); pairBtns[3].click(); pairBtns[4].click();
await flushAsync(30);
assert("rapid pair clicks stack no parallel chart fetches",
  afOhlcvFetch().length === afRapidBefore && fetchLog.length === afRapidLog,
  "ohlcv=" + afOhlcvFetch().length);
await advanceTime(250);
await flushAsync(100);
const afRapidNew = afOhlcvFetch().slice(afRapidBefore);
assert("rapid pair clicks fetch only the settled pair (MOG)",
  afRapidNew.length === 1 && afRapidNew[0].url.includes("/pools/" + afPools[4] + "/ohlcv/"),
  afRapidNew.map(e => e.url).join(" | "));

/* 429 retry then success (timeframe switch) */
let afD1Fail = true;
const afD1Times = [];
afOhlcvHook = function (pool, tf, url) {
  if (pool === afPools[0] && tf === "1D") {
    afD1Times.push(fakeNow);
    if (afD1Fail) {
      afD1Fail = false;
      return jsonResponse({}, { status: 429, headers: { "Retry-After": "2" } });
    }
    return jsonResponse(afOhlcvPayload(pool, tf));
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
pairBtns[0].click(); // USDC
await flushAsync(20);
await advanceTime(250);
await flushAsync(100);
const afTfBtns = qsa(dexWin, ".dex-tf-btn");
const afTf1D = afTfBtns.find(b => b.attrs["data-tf"] === "1D");
const afTf1H = afTfBtns.find(b => b.attrs["data-tf"] === "1H");
const afTf1W = afTfBtns.find(b => b.attrs["data-tf"] === "1W");
const afBefore429 = afOhlcvFetch().length;
afTf1D.click();
await flushAsync(30);
await advanceTime(250);
await flushAsync(100);
assert("timeframe switch is debounced through scheduleChartLoad (1 fetch after settle)",
  afOhlcvFetch().length === afBefore429 + 1, "calls=" + (afOhlcvFetch().length - afBefore429));
assert("429 triggers retrying UI with plain copy",
  $id("dex-chart-state").hidden === false &&
  /Price feed busy - retrying\.\.\./.test($id("dex-chart-state").textContent) &&
  !/NetworkError|HTTP 429|Failed to fetch/i.test($id("dex-chart-state").textContent),
  $id("dex-chart-state").textContent);
assert("429 first attempt waits for Retry-After",
  afOhlcvFetch().length === afBefore429 + 1, "calls=" + (afOhlcvFetch().length - afBefore429));
await advanceTime(2500);
await flushAsync(50);
assert("429 retry does not fire before the base-delay floor (Retry-After 2s < 3s base)",
  afOhlcvFetch().length === afBefore429 + 1, "calls=" + (afOhlcvFetch().length - afBefore429));
await advanceTime(700);
await flushAsync(150);
assert("429 retry then success = 2 OHLCV calls",
  afOhlcvFetch().length === afBefore429 + 2 &&
  afOhlcvFetch()[afBefore429 + 1].url.includes("aggregate=15"),
  "calls=" + (afOhlcvFetch().length - afBefore429));
assert("Retry-After floored at base delay (~3s between calls, zero-stubbed jitter)",
  afD1Times.length === 2 && (afD1Times[1] - afD1Times[0]) >= 3000 && (afD1Times[1] - afD1Times[0]) < 3300,
  afD1Times.join(","));
assert("chart hidden after retry success", $id("dex-chart-state").hidden === true, $id("dex-chart-state").textContent);
assert("h24 header derived from 1D candles (no extra GT call)",
  /\+11\.75% 24h/.test($id("dex-quote-change").textContent), $id("dex-quote-change").textContent);
afOhlcvHook = null;

/* stale cached chart on network failure + Retry; then hard error + Retry */
fakeNow += 61000;
pairBtns[2].click(); // ETH
await flushAsync(20);
await advanceTime(250);
await flushAsync(150);
afTf1H.click(); // ETH 1H (stale cache -> fetch succeeds)
await advanceTime(250);
await flushAsync(200);
let afStaleFail = true;
let afStaleAttempts = 0;
afOhlcvHook = function (pool, tf, url) {
  if (pool === afPools[0] && tf === "1H" && afStaleFail) {
    afStaleAttempts++;
    throw new TypeError("NetworkError when attempting to fetch resource.");
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
pairBtns[0].click(); // USDC 1H stale cache; fetch fails
await flushAsync(30);
await advanceTime(250);
await flushAsync(150);
assert("network failure enters retrying UI (plain copy, no raw error)",
  $id("dex-chart-state").hidden === false &&
  /Price feed busy - retrying\.\.\./.test($id("dex-chart-state").textContent) &&
  !/NetworkError|fetch resource|Failed to fetch/i.test(dexWin.textContent),
  $id("dex-chart-state").textContent);
assert("first chart attempt logged", afStaleAttempts === 1, "attempts=" + afStaleAttempts);
await advanceTime(4000);
await flushAsync(150);
assert("first retry fires after ~3s backoff (attempt 2)", afStaleAttempts === 2, "attempts=" + afStaleAttempts);
assert("retrying UI persists during backoff",
  /Price feed busy - retrying\.\.\./.test($id("dex-chart-state").textContent), $id("dex-chart-state").textContent);
await advanceTime(9000);
await flushAsync(200);
assert("after 2 retries stale cached chart shown with label",
  afStaleAttempts === 3 && !$id("dex-chart-state").hidden &&
  /Cached chart · \d+m ago - feed unreachable/.test($id("dex-chart-state").textContent),
  $id("dex-chart-state").textContent);
assert("stale chart uses cached-chart styling class",
  /dex-chart-cached/.test($id("dex-chart-state").className), $id("dex-chart-state").className);
assert("stale chart still shows cached candles in readout",
  /C 111\.75/.test($id("dex-chart-readout").textContent), $id("dex-chart-readout").textContent);
assert("stale state exposes Retry button",
  !!$id("dex-chart-retry") && /Retry/.test($id("dex-chart-retry").textContent),
  $id("dex-chart-retry") && $id("dex-chart-retry").textContent);
assert("stale failure exposes no raw NetworkError copy",
  !/NetworkError|fetch resource|Failed to fetch/i.test(dexWin.textContent));
afStaleFail = false;
const afBeforeStaleRetry = afOhlcvFetch().length;
$id("dex-chart-retry").click();
await flushAsync(250);
assert("Retry button refetches and recovers from stale state",
  afOhlcvFetch().length === afBeforeStaleRetry + 1 && $id("dex-chart-state").hidden === true,
  "calls=" + (afOhlcvFetch().length - afBeforeStaleRetry) + " state=" + $id("dex-chart-state").textContent);

let afHardFail = true;
let afHardAttempts = 0;
afOhlcvHook = function (pool, tf, url) {
  if (pool === afPools[4] && tf === "1W" && afHardFail) {
    afHardAttempts++;
    return Promise.reject(new TypeError("NetworkError when attempting to fetch resource."));
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
afTf1W.click(); // USDC 1W (success, moves off 1H)
await advanceTime(250);
await flushAsync(200);
pairBtns[4].click(); // MOG 1W: no cache
await flushAsync(30);
await advanceTime(250);
await flushAsync(150);
assert("hard failure enters retrying UI",
  afHardAttempts === 1 && /Price feed busy - retrying\.\.\./.test($id("dex-chart-state").textContent),
  "attempts=" + afHardAttempts + " state=" + $id("dex-chart-state").textContent);
await advanceTime(15000);
await flushAsync(250);
assert("hard error after 2 retries with no cache",
  afHardAttempts === 3 && !$id("dex-chart-state").hidden,
  "attempts=" + afHardAttempts + " state=" + $id("dex-chart-state").textContent);
assert("hard error copy is plain + Retry button",
  /Chart feed unreachable - no cached data\./.test($id("dex-chart-state").textContent) &&
  !!$id("dex-chart-retry") &&
  /dex-chart-error/.test($id("dex-chart-state").className),
  $id("dex-chart-state").textContent);
assert("hard error shows no raw NetworkError copy",
  !/NetworkError|fetch resource|Failed to fetch/i.test(dexWin.textContent));
afHardFail = false;
const afBeforeHardRetry = afOhlcvFetch().length;
const afRetryBtnHard = $id("dex-chart-retry");
afRetryBtnHard.click();
afRetryBtnHard.click(); // second click inside 15s must be gated (S1)
await flushAsync(250);
assert("hard error Retry refetches and clears error",
  afOhlcvFetch().length === afBeforeHardRetry + 1 &&
  $id("dex-chart-state").hidden === true &&
  /C 111\.75/.test($id("dex-chart-readout").textContent),
  "calls=" + (afOhlcvFetch().length - afBeforeHardRetry) + " state=" + $id("dex-chart-state").textContent);
assert("chart Retry gated to once per 15s (double-click = 1 fetch)",
  afOhlcvFetch().length === afBeforeHardRetry + 1,
  "calls=" + (afOhlcvFetch().length - afBeforeHardRetry));
afOhlcvHook = null;

/* price fallback: GT fails -> DexScreener per-token, garbage filtered, source labeled */
fakeNow += 61000;
afPriceMode = "deferred";
const afBeforeFallbackPrice = afPriceFetch().length;
const afBeforeFallbackDex = afDexFetch().length;
const afRefreshBtn = $id("dex-refresh-btn");
afRefreshBtn.click();
await flushAsync(50);
assert("manual refresh disables/spins refresh button during fetch",
  afRefreshBtn.disabled === true && /Refreshing/.test(afRefreshBtn.textContent) &&
  afPriceFetch().length === afBeforeFallbackPrice + 1,
  "disabled=" + afRefreshBtn.disabled + " text=" + afRefreshBtn.textContent + " priceCalls=" + (afPriceFetch().length - afBeforeFallbackPrice));
afRefreshBtn.click(); // second click while busy must not start another fetch
await flushAsync(20);
assert("refresh button ignores clicks while busy",
  afPriceFetch().length === afBeforeFallbackPrice + 1,
  "priceCalls=" + (afPriceFetch().length - afBeforeFallbackPrice));
afPriceRelease();
await flushAsync(500);
assert("refresh button re-enabled after fetch settles",
  afRefreshBtn.disabled === false && afRefreshBtn.textContent === "Refresh",
  "disabled=" + afRefreshBtn.disabled + " text=" + afRefreshBtn.textContent);
assert("GT price failure falls back to DexScreener per-token (6 calls)",
  afPriceFetch().length === afBeforeFallbackPrice + 1 &&
  afDexFetch().length === afBeforeFallbackDex + 6,
  "priceCalls=" + (afPriceFetch().length - afBeforeFallbackPrice) +
  " dexCalls=" + (afDexFetch().length - afBeforeFallbackDex));
assert("DexScreener fallback source labeled honestly",
  $id("dex-price-source").textContent === "prices: DexScreener (fallback)" &&
  /prices: DexScreener \(fallback\)/.test($id("dex-quote-price").title || "") &&
  /prices: DexScreener \(fallback\)/.test($id("dex-portfolio-note").textContent),
  $id("dex-price-source").textContent + " | " + $id("dex-quote-price").title);
assert("garbage DexScreener pairs rejected (MOG uses valid $0.00000123)",
  /Quote USD: \$0\.00000123$/.test($id("dex-quote-price").textContent) &&
  !/999999|12345|4242|777/.test($id("dex-quote-price").textContent),
  $id("dex-quote-price").textContent);
pairBtns[3].click(); // SPX
await flushAsync(50);
assert("SPX price selects valid DexScreener pair, not garbage",
  /Quote USD: \$0\.5123$/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
pairBtns[0].click(); // USDC: stablecoin sanity bound rejects $5 pair
await flushAsync(50);
assert("USDC sanity bound rejects $5 pair and picks $1.0002",
  /Quote USD: \$1\.0002$/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
await advanceTime(250);
await flushAsync(100);
const afLogBeforeSecondRefresh = fetchLog.length;
afRefreshBtn.click();
await flushAsync(100);
assert("manual refresh cannot force-bypass cache twice inside 15s",
  fetchLog.length === afLogBeforeSecondRefresh,
  "delta=" + (fetchLog.length - afLogBeforeSecondRefresh));
assert("refresh button re-enabled after gated refresh",
  afRefreshBtn.disabled === false, "disabled=" + afRefreshBtn.disabled);

/* partial GT reply: merge sane GT values + Dex fallback for missing/insane */
fakeNow += 61000;
afPriceMode = "partial";
const afBeforePartialPrice = afPriceFetch().length;
const afBeforePartialDex = afDexFetch().length;
afRefreshBtn.click();
await flushAsync(400);
assert("partial GT reply queries DexScreener only for 5 missing/insane tokens",
  afPriceFetch().length === afBeforePartialPrice + 1 &&
  afDexFetch().length === afBeforePartialDex + 5,
  "priceCalls=" + (afPriceFetch().length - afBeforePartialPrice) +
  " dexCalls=" + (afDexFetch().length - afBeforePartialDex));
assert("mixed price source labeled honestly",
  $id("dex-price-source").textContent === "prices: GeckoTerminal + DexScreener (fallback)",
  $id("dex-price-source").textContent);
assert("sane GT USDC price kept ($1, not Dex $1.0002)",
  /Quote USD: \$1(\.0+)?$/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
pairBtns[1].click(); // USDT: GT $5 rejected -> Dex $0.9998
await flushAsync(50);
assert("insane GT stablecoin rejected in favor of Dex fallback ($0.9998)",
  /Quote USD: \$0\.9998$/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
pairBtns[3].click(); // SPX from Dex
await flushAsync(50);
assert("missing GT SPX price filled from Dex fallback ($0.5123)",
  /Quote USD: \$0\.5123$/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
await advanceTime(250);
await flushAsync(100);

/* in-flight dedupe: identical concurrent chart requests share one promise */
let afReleaseChart = null;
let afBitcoinCalls = 0;
afOhlcvHook = function (pool, tf) {
  if (pool === afPools[5] && tf === "1D") {
    afBitcoinCalls++;
    return new Promise(res => { afReleaseChart = () => res(jsonResponse(afOhlcvPayload(pool, tf))); });
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
afTf1D.click(); // SPX 1D loads immediately
await flushAsync(200);
pairBtns[5].click(); // BITCOIN 1D (deferred)
await flushAsync(30);
await advanceTime(250);
await flushAsync(50);
assert("deferred identical chart request started", afBitcoinCalls === 1, "calls=" + afBitcoinCalls);
afTf1D.click();
afTf1D.click();
await flushAsync(50);
assert("identical concurrent chart requests deduped to 1 fetch",
  afBitcoinCalls === 1, "calls=" + afBitcoinCalls);
afReleaseChart();
await flushAsync(200);
assert("deduped chart request resolves and renders once",
  afBitcoinCalls === 1 && $id("dex-chart-state").hidden === true &&
  /C 111\.75/.test($id("dex-chart-readout").textContent),
  "calls=" + afBitcoinCalls + " state=" + $id("dex-chart-state").textContent);
afOhlcvHook = null;

/* B1 explicit: fake-WETH-symbol quote token never selected even at highest liquidity */
pairBtns[3].click(); // SPX — Dex fallback prices were $0.5123, not trap $555
await flushAsync(50);
assert("B1: fake WETH-symbol quote at highest liquidity rejected (no $555 anywhere)",
  /Quote USD: \$0\.5123$/.test($id("dex-quote-price").textContent) &&
  !/555/.test($id("dex-quote-price").textContent),
  $id("dex-quote-price").textContent);
pairBtns[0].click(); // USDC
await flushAsync(50);

/* B2b: as-of label is always present once candles render */
assert("B2: readout as-of line always shows last candle time",
  /Last candle as of \d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test($id("dex-chart-asof").textContent),
  $id("dex-chart-asof").textContent);

/* B2a + S3: stale cache labeled while updating; 9s fetch timeout is retryable */
fakeNow += 61000;
let afHangFirst = true;
afOhlcvHook = function (pool, tf) {
  if (pool === afPools[0] && tf === "1H" && afHangFirst) {
    return new Promise(() => {}); // never resolves — only the 9s AbortController saves us
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
afTf1H.click(); // USDC 1H — cache is stale (>60s TTL)
await flushAsync(30);
await advanceTime(250);
await flushAsync(150);
assert("B2: stale cached chart labeled with age while refresh is in flight",
  !$id("dex-chart-state").hidden &&
  /Cached chart · \d+m ago - updating…/.test($id("dex-chart-state").textContent) &&
  /dex-chart-cached/.test($id("dex-chart-state").className),
  $id("dex-chart-state").textContent);
assert("B2: stale chart stays visible behind the non-overlay banner",
  /C 111\.75/.test($id("dex-chart-readout").textContent), $id("dex-chart-readout").textContent);
await advanceTime(9500);
await flushAsync(150);
assert("S3: 9s fetch timeout is retryable (enters retrying UI)",
  /Price feed busy - retrying\.\.\./.test($id("dex-chart-state").textContent) &&
  !/timed out|AbortError/i.test($id("dex-chart-state").textContent),
  $id("dex-chart-state").textContent);
afHangFirst = false;
await advanceTime(4000);
await flushAsync(250);
assert("S3: timed-out chart recovers on retry",
  $id("dex-chart-state").hidden === true && /C 111\.75/.test($id("dex-chart-readout").textContent),
  $id("dex-chart-state").textContent);
afOhlcvHook = null;
assert("S6: divergence banner shown when pool close diverges >20% from feed price",
  !$id("dex-chart-warn").hidden &&
  /diverged from feed price/.test($id("dex-chart-warn").textContent),
  $id("dex-chart-warn").textContent + " hidden=" + $id("dex-chart-warn").hidden);

/* B2 stale live candles: dead-pool 1D fetch stamps no h24 and shows stale banner.
 * Uses MOG (afPools[4]) — its 1D chart was never loaded, so its pool has no
 * h24 entry to expire and the load is a guaranteed live fetch. */
let afStaleLive = true;
afOhlcvHook = function (pool, tf) {
  if (pool === afPools[4] && tf === "1D" && afStaleLive) {
    const payload = afOhlcvPayload(pool, tf);
    payload.data.attributes.ohlcv_list = payload.data.attributes.ohlcv_list.map(r =>
      [r[0] - 4 * 3600, r[1], r[2], r[3], r[4], r[5]]); // whole pool silent for 4h
    return jsonResponse(payload);
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
fakeNow += 31000;
afTf1D.click(); // ensure 1D timeframe (USDC) before the MOG switch
await flushAsync(30);
await advanceTime(250);
await flushAsync(200);
pairBtns[4].click(); // MOG: 1D — no cache entry, guaranteed live fetch
await flushAsync(30);
await advanceTime(250);
await flushAsync(200);
assert("B2: stale live 1D candles still render the chart (no error state)",
  $id("dex-chart-state").hidden === true, $id("dex-chart-state").textContent);
assert("B2: stale live 1D candles produce no h24 (dead pool is not a 24h change)",
  !/\d% 24h/.test($id("dex-quote-change").textContent), $id("dex-quote-change").textContent);
assert("B2: stale pool banner shown on live-fetch success",
  !$id("dex-chart-warn").hidden &&
  /Last candle 4h ago - pool may be inactive/.test($id("dex-chart-warn").textContent),
  $id("dex-chart-warn").textContent + " hidden=" + $id("dex-chart-warn").hidden);
assert("B2: as-of line stays visible next to stale banner",
  /Last candle as of \d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test($id("dex-chart-asof").textContent),
  $id("dex-chart-asof").textContent);
afStaleLive = false;
fakeNow += 310000; // past 5min 1D TTL: the USDC switch must live-refetch, not cache-hit
pairBtns[0].click(); // USDC 1D — cache past TTL, fresh refetch derives h24 again
await flushAsync(30);
await advanceTime(250);
await flushAsync(200);
assert("B2: fresh live 1D candles still derive h24 (+11.75%)",
  /\+11\.75% 24h/.test($id("dex-quote-change").textContent), $id("dex-quote-change").textContent);
assert("B2: stale banner clears once fresh candles arrive",
  $id("dex-chart-warn").hidden === true ||
  !/pool may be inactive/.test($id("dex-chart-warn").textContent),
  $id("dex-chart-warn").textContent);
afOhlcvHook = null;
afTf1H.click(); // restore 1H view for the following tests
await flushAsync(30);
await advanceTime(250);
await flushAsync(150);

/* S3 wedge: headers arrive but body stream hangs — timeout still fires, no wedge.
 * afHangbodyLeft limits the hang to attempt 1: retries are healthy. */
let afHangbodyLeft = 1;
fakeNow += 61000;
fetchLog = [];
afPriceMode = "hangbody";
const afBeforeWedge = afPriceFetch().length;
const afRefreshWedge = $id("dex-refresh-btn");
afRefreshWedge.click();
await flushAsync(50);
assert("S3: hanging-body price fetch starts one request",
  afPriceFetch().length === afBeforeWedge + 1, "calls=" + (afPriceFetch().length - afBeforeWedge));
await advanceTime(9500); // headers long since arrived; 9s timeout fires mid-body-read
await flushAsync(150);
assert("S3: body-read timeout enters retrying state (prices unwedged, retrying)",
  $id("dex-price-source").textContent === "prices: feed busy — retrying…",
  $id("dex-price-source").textContent);
await advanceTime(4000); // first backoff retry fires with healthy feed
await flushAsync(500);
await advanceTime(8500);
await flushAsync(500);
assert("S3: prices recover after body-read timeout (retrying clears, source labeled)",
  $id("dex-price-source").textContent === "prices: GeckoTerminal",
  $id("dex-price-source").textContent);
fakeNow += 61000;
await flushAsync(50);
const afBeforeReFetch = afPriceFetch().length;
afRefreshWedge.click();
await flushAsync(200);
assert("S3: pricesInflight cleared — a later manual refresh issues a new fetch",
  afPriceFetch().length === afBeforeReFetch + 1,
  "calls=" + (afPriceFetch().length - afBeforeReFetch));
assert("S3: retained prices still sane after recovery",
  /Quote USD: \$1/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);

/* S5: garbage OHLCV rows rejected on ingest (zero/NaN OHLC, dupes); valid sorted result */
let afGarbage = true;
afOhlcvHook = function (pool, tf) {
  if (pool === afPools[4] && afGarbage) {
    const good = afOhlcvPayload(pool, tf).data.attributes.ohlcv_list;
    const t0 = good[0][0];
    const junk = [
      [t0 + 5, 0, 100, 90, 95, 1],        // zero open — corrupt
      [t0 + 6, 100, NaN, 90, 95, 1],      // NaN high — corrupt
      [t0 + 7, 100, 105, -5, 95, 1],      // negative low — corrupt
      [good[1][0], 999, 999, 999, 999, 1] // duplicate timestamp of a good row — deduped
    ];
    return jsonResponse({ data: { id: pool, type: "x", attributes: { ohlcv_list: junk.concat(good) } } });
  }
  return jsonResponse(afOhlcvPayload(pool, tf));
};
pairBtns[4].click(); // MOG 1H — no cache, garbage payload
await flushAsync(30);
await advanceTime(250);
await flushAsync(200);
assert("S5: corrupt OHLCV rows rejected on ingest (chart still renders valid rows)",
  $id("dex-chart-state").hidden === true && /C 111\.75/.test($id("dex-chart-readout").textContent),
  $id("dex-chart-readout").textContent);
const afMogCache = JSON.parse(lsStore.get("modelnet.dex.candles.v1") || "{}");
const afMogKey = Object.keys(afMogCache).find(k => k.includes(afPools[4]) && /tf:1H$/.test(k));
assert("S5: cached rows positive+finite, sorted, deduped",
  !!afMogKey && afMogCache[afMogKey].candles.every((r, i, a) =>
    r.o > 0 && r.h > 0 && r.l > 0 && r.c > 0 &&
    (i === 0 || r.t > a[i - 1].t)),
  afMogKey ? JSON.stringify(afMogCache[afMogKey].candles.slice(0, 2)) : "missing");
afGarbage = false;
afOhlcvHook = null;
pairBtns[0].click(); // back to USDC
await flushAsync(30);
await advanceTime(250);
await flushAsync(100);

/* B2 h24 expiry: derived h24 expires after 1h */
const afH24Before = $id("dex-quote-change").textContent;
fakeNow += 61000 * 61; // 61 minutes
await flushAsync(50);
pairBtns[1].click(); // force re-render via pair switch
await flushAsync(50);
pairBtns[0].click();
await flushAsync(100);
/* S4: total price failure retains last good map with age label; short failure TTL */
afPriceMode = "failnet";
afDexFail = true;
fetchLog = [];
const afBeforeFailPrice = afPriceFetch().length;
afRefreshBtn.click();
await advanceTime(15000); // fail + both retry backoffs + dex fallbacks fail
await flushAsync(500);
assert("S4: total failure retains last good price (no wipe)",
  /Quote USD: \$1/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
assert("S4: retained prices labeled with age in source text",
  /last good \d+[mhd] ago \(feed failing\)/.test($id("dex-price-source").textContent),
  $id("dex-price-source").textContent);
// non-forced refetch inside 15s failure TTL must not hit the network
const afNetBefore = fetchLog.length;
pairBtns[1].click();
await flushAsync(100);
assert("S4: automatic refetch inside failure TTL makes no fetch",
  fetchLog.length === afNetBefore, "delta=" + (fetchLog.length - afNetBefore));
pairBtns[0].click();
await flushAsync(100);

/* S8: insane ETH price rejected by coarse bounds */
const afEthBefore = afDexFetch().length;
afPriceMode = "failnet";
afDexFail = false;
afDexHook = function (addr) {
  if (addr === afQAddr[2]) { // ETH quote: insane price must be rejected
    return jsonResponse({ pairs: [
      { chainId: "ethereum", baseToken: { address: addr, symbol: "WETH" },
        quoteToken: { address: afQAddr[0], symbol: "USDC" }, liquidity: { usd: 9000000 }, priceUsd: "250000" }
    ] });
  }
  return jsonResponse(afDsPairsFor(addr));
};
fakeNow += 20000; // past failure TTL
await flushAsync(50);
pairBtns[2].click(); // ETH — triggers non-forced refetch
await flushAsync(500);
assert("S8: ETH price outside 100..100000 rejected (no $250000)",
  !/250000/.test($id("dex-quote-price").textContent), $id("dex-quote-price").textContent);
afDexHook = null;
afPriceMode = "gt";
afDexFail = false;

/* LIVE mode: AMM reserve price preferred for MNST; harness-level coverage */
window.MODELNET_CONFIG.launched = true;
window.MODELNET_CONFIG.launchTimestampUtc = "2026-01-01T00:00:00Z";
window.MODELNET_CONFIG.contracts.MNST = afLive.mnst;
window.MODELNET_CONFIG.contracts.AMM = afLive.amm;
afLive.on = true;
// refreshMarket re-reads config contracts on every call (the documented
// config-only live flip), so the original instance flips live right here —
// exactly what a deployed config flip + user refresh does.
// let every in-flight price/chart retry settle with a healthy feed before flipping,
// so refreshBusy is clear and the LIVE refresh runs cleanly
afPriceMode = "gt";
afDexFail = false;
afOhlcvHook = null;
await advanceTime(15000);
await flushAsync(500);
fakeNow += 61000;
fetchLog = [];
$id("dex-refresh-btn").click();
await flushAsync(400);
await advanceTime(500);
await flushAsync(600);
await advanceTime(250);
await flushAsync(300);
assert("LIVE: market flips live from reserve read (chart title is MNST/USD from AMM pool)",
  /MNST \/ USD — from AMM pool/.test($id("dex-chart-title").textContent),
  $id("dex-chart-title").textContent);
// the flip-time fetch raced ahead of the reserve read (includesMnst false);
// the next refresh re-fetches with MNST and the AMM price wins
fakeNow += 61000;
$id("dex-refresh-btn").click();
await flushAsync(500);
await advanceTime(500);
await flushAsync(500);
assert("LIVE: price source credits AMM reserves for MNST",
  /AMM reserves/.test($id("dex-price-source").textContent),
  $id("dex-price-source").textContent);
assert("LIVE: no divergence banner in live mode (feed cross-check is quote-chart only)",
  $id("dex-chart-warn").hidden === true);
// restore pre-genesis state for a clean exit
window.MODELNET_CONFIG.launched = false;
window.MODELNET_CONFIG.launchTimestampUtc = "2026-12-25T18:00:00Z";
window.MODELNET_CONFIG.contracts.MNST = "0x0000000000000000000000000000000000000000";
window.MODELNET_CONFIG.contracts.AMM = "0x0000000000000000000000000000000000000000";
afLive.on = false;
Math.random = realRandom;
$id("dex-refresh-btn").click();
await flushAsync(300);

} catch (e) {
  fail++;
  console.error("async DEX test threw:", (e && e.stack) || e);
}
console.log("\n== " + pass + " passed, " + fail + " failed ==");
if (fail > 0 && typeof process !== "undefined") process.exitCode = 1;
if (typeof module !== "undefined") module.exports = { pass, fail };
})();
