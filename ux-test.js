/* ux-test.js — DOM click simulation for ModelNet95 frontend.
 * NOT shipped. Hand-rolled minimal DOM stub: parses index.html, loads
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
  set hidden(v) { this._hidden = !!v; if (v) this.attrs.hidden = ""; else delete this.attrs.hidden; }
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
const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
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

global.window = {
  innerWidth: 1280, innerHeight: 800,
  console,
  document
};
global.document = document;
global.setInterval = () => 0;
global.setTimeout = () => 0;
global.alert = () => {};
global.fetch = () => Promise.reject(new Error("offline"));
window.setInterval = global.setInterval;
window.setTimeout = global.setTimeout;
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

console.log("\n== " + pass + " passed, " + fail + " failed ==");
if (typeof module !== "undefined") module.exports = { pass, fail };
