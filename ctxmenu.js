/* ctxmenu.js — ModelNet95 context menus (lane A).
   Right-click everywhere like real Win95; long-press = right-click on touch.
   Owns only this file; injects its own styles; talks to the shell through
   window.ModelNet95 (lazily, so load order vs controlpanel/shell95 is safe).
   Persistence: localStorage 'modelnet95.icons' (positions/order/labels/user
   icons + auto-arrange + show-clock prefs). Settings key stays lane B's. */
(function () {
  "use strict";

  /* ---------------- helpers ---------------- */
  function $(s, r) { return (r || document).querySelector(s); }
  function $$(s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); }
  function api() { return window.ModelNet95 || {}; }
  function isMobile() { return window.innerWidth <= 700; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function uid() { return "u" + Date.now().toString(36) + Math.floor(Math.random() * 1e6).toString(36); }

  var ICONS_KEY = "modelnet95.icons";
  var store = { v: 1, autoArrange: false, showClock: true, order: [], pos: {}, labels: {}, user: [] };
  try {
    var raw = localStorage.getItem(ICONS_KEY);
    if (raw) { var p = JSON.parse(raw); if (p && typeof p === "object") store = Object.assign(store, p); }
  } catch (e) { /* private mode etc: run unpersisted */ }
  function save() { try { localStorage.setItem(ICONS_KEY, JSON.stringify(store)); } catch (e) {} }

  function showDlg(title, msg) {
    var a = api();
    if (typeof a.dlg === "function") {
      try { a.dlg(title, msg); return; } catch (e) { /* fall through to own dialog */ }
    }
    ownDialog(title, msg);
  }
  function openWindow(id) {
    var a = api(), el = document.getElementById(id);
    if (typeof a.openWindow === "function") { try { a.openWindow(id); return !!el; } catch (e) {} }
    if (el) { el.hidden = false; el.classList.remove("minimized"); focusWindow(el); syncTaskbar(); return true; }
    return false;
  }
  function focusWindow(el) {
    var a = api();
    if (typeof a.focusWindow === "function") { try { a.focusWindow(el); return; } catch (e) {} }
    $$(".window.focused").forEach(function (w) { w.classList.remove("focused"); });
    el.classList.add("focused");
    el.style.zIndex = String(100 + (++focusWindow.z));
  }
  focusWindow.z = 0;
  function syncTaskbar() {
    var a = api();
    if (typeof a.syncTaskbar === "function") { try { a.syncTaskbar(); } catch (e) {} }
  }

  /* ---------------- injected styles ---------------- */
  var css = [
    ".mn95-ctx{position:fixed;z-index:20000;background:#c0c0c0;color:#000;",
    "font-family:Tahoma,'MS Sans Serif',Geneva,Verdana,sans-serif;font-size:11px;",
    "min-width:184px;max-width:min(288px,calc(100vw - 8px));max-height:calc(100vh - 36px);overflow-y:auto;",
    "padding:2px;border-top:2px solid #fff;border-left:2px solid #fff;",
    "border-right:2px solid #000;border-bottom:2px solid #000;",
    "box-shadow:inset 1px 1px 0 #dfdfdf,inset -1px -1px 0 #808080,2px 2px 0 rgba(0,0,0,.35);",
    "-webkit-touch-callout:none;user-select:none;-webkit-user-select:none}",
    ".mn95-ctx-item{display:flex;align-items:center;gap:2px;padding:3px 6px 3px 2px;",
    "cursor:default;white-space:nowrap;line-height:1.25}",
    ".mn95-ctx-item .mn95-check{flex:0 0 16px;text-align:center;font-size:10px}",
    ".mn95-ctx-item .mn95-label{flex:1;overflow:hidden;text-overflow:ellipsis}",
    ".mn95-ctx-item .mn95-accel{flex:none;padding-left:18px;font-size:10px}",
    ".mn95-ctx-item .mn95-arrow{flex:none;padding-left:14px;font-size:9px}",
    ".mn95-ctx-item.mn95-bold .mn95-label{font-weight:bold}",
    ".mn95-ctx-item.active{background:#4b0082;color:#fff}",
    ".mn95-ctx-item.disabled{color:#808080;text-shadow:1px 1px 0 #fff}",
    ".mn95-ctx-item.disabled.active{background:transparent;color:#808080}",
    ".mn95-ctx-sep{border-top:1px solid #808080;border-bottom:1px solid #fff;margin:3px 2px}",
    "@media (pointer:coarse){.mn95-ctx-item{min-height:32px;padding-top:5px;padding-bottom:5px}}",
    "@media (max-width:700px){.mn95-ctx-item{min-height:32px}}",
    ".mn95-marquee{position:fixed;z-index:15000;pointer-events:none;",
    "border:1px dotted #fff;outline:1px dotted #4b0082;background:rgba(75,0,130,.28)}",
    ".mn95-rename{width:78px;font-family:inherit;font-size:11px;text-align:center;",
    "padding:1px;background:#fff;color:#000;user-select:text;-webkit-user-select:text;",
    "border-top:1px solid #808080;border-left:1px solid #808080;",
    "border-right:1px solid #fff;border-bottom:1px solid #fff}",
    ".desktop-icon.mn95-flicker{opacity:.08}",
    ".desktop-icon .icon-glyph img{max-width:34px;max-height:34px}",
    "#desktop,.desktop-icon,#taskbar,.titlebar{-webkit-touch-callout:none}",
    ".mn95-props{position:fixed;z-index:19000;left:50%;top:50%;transform:translate(-50%,-50%);",
    "width:min(340px,calc(100vw - 16px));background:#c0c0c0;color:#000;",
    "font-family:Tahoma,'MS Sans Serif',Geneva,Verdana,sans-serif;font-size:12px;",
    "border-top:2px solid #fff;border-left:2px solid #fff;border-right:2px solid #000;",
    "border-bottom:2px solid #000;box-shadow:inset 1px 1px 0 #dfdfdf,inset -1px -1px 0 #808080;padding:2px}",
    ".mn95-props .mn95-props-title{background:linear-gradient(90deg,#4b0082,#8a2be2);color:#fff;",
    "font-weight:bold;font-size:11px;padding:3px 6px;display:flex;justify-content:space-between;align-items:center}",
    ".mn95-props .mn95-props-body{padding:10px 12px;line-height:1.5;white-space:pre-line;user-select:text}",
    ".mn95-props label{display:flex;align-items:center;gap:7px;padding:5px 0;cursor:pointer;min-height:28px}",
    ".mn95-props label.disabled{color:#808080;text-shadow:1px 1px 0 #fff;cursor:default}",
    ".mn95-props .mn95-props-btns{display:flex;justify-content:center;gap:8px;padding:6px 0 8px}",
    ".mn95-kb-hint{position:fixed;z-index:19500;left:50%;bottom:38px;transform:translateX(-50%);",
    "background:#ffffe1;border:1px solid #000;color:#000;font-size:11px;padding:3px 10px;",
    "font-family:Tahoma,'MS Sans Serif',sans-serif;pointer-events:none;white-space:nowrap}",
    ".window.mn95-kbmove{outline:2px dotted #4b0082;outline-offset:2px}",
    ".window.mn95-sized .window-body{max-height:none;min-height:0}"
  ].join("\n");
  var styleEl = document.createElement("style");
  styleEl.id = "mn95-ctxmenu-style";
  styleEl.textContent = css;
  (document.head || document.documentElement).appendChild(styleEl);

  /* ---------------- menu engine ---------------- */
  var rootMenu = null, subMenu = null, subParentItem = null, subTimer = null;

  function closeSub() {
    if (subMenu) { subMenu.remove(); subMenu = null; subParentItem = null; }
  }
  function closeMenu() {
    closeSub();
    if (rootMenu) { rootMenu.remove(); rootMenu = null; }
    if (subTimer) { clearTimeout(subTimer); subTimer = null; }
  }
  function menuOpen() { return !!rootMenu; }

  function buildMenu(items) {
    var menu = document.createElement("div");
    menu.className = "mn95-ctx";
    menu.setAttribute("role", "menu");
    menu._items = items;
    menu._active = -1;
    items.forEach(function (it, i) {
      if (it.sep) {
        var s = document.createElement("div");
        s.className = "mn95-ctx-sep";
        menu.appendChild(s);
        return;
      }
      var row = document.createElement("div");
      row.className = "mn95-ctx-item" + (it.bold ? " mn95-bold" : "") + (it.disabled ? " disabled" : "");
      row.setAttribute("role", "menuitem");
      row.dataset.idx = String(i);
      if (it.disabled) row.setAttribute("aria-disabled", "true");
      if (it.submenu) row.setAttribute("aria-haspopup", "true");
      var check = document.createElement("span");
      check.className = "mn95-check";
      check.textContent = it.checked ? "✓" : "";
      var label = document.createElement("span");
      label.className = "mn95-label";
      label.textContent = it.label;
      row.appendChild(check);
      row.appendChild(label);
      if (it.submenu) {
        var ar = document.createElement("span");
        ar.className = "mn95-arrow";
        ar.textContent = "▶";
        row.appendChild(ar);
      } else if (it.shortcut) {
        var ac = document.createElement("span");
        ac.className = "mn95-accel";
        ac.textContent = it.shortcut;
        row.appendChild(ac);
      }
      menu.appendChild(row);
    });
    menu.addEventListener("pointerover", function (e) {
      var row = e.target.closest ? e.target.closest(".mn95-ctx-item") : null;
      if (!row || row.parentNode !== menu) return;
      var idx = +row.dataset.idx;
      setActive(menu, idx);
      if (e.pointerType === "touch") return; /* tap opens via click, not hover */
      var it = items[idx];
      if (menu === rootMenu) {
        if (it.submenu && !it.disabled) {
          if (subParentItem !== row) {
            if (subTimer) clearTimeout(subTimer);
            subTimer = setTimeout(function () { openSub(row, it); }, e.pointerType === "touch" ? 0 : 160);
          }
        } else {
          if (subTimer) clearTimeout(subTimer);
          subTimer = setTimeout(closeSub, 260);
        }
      }
    });
    menu.addEventListener("click", function (e) {
      var row = e.target.closest ? e.target.closest(".mn95-ctx-item") : null;
      if (!row || row.parentNode !== menu) return;
      e.preventDefault();
      e.stopPropagation();
      activate(menu, +row.dataset.idx);
    });
    menu.addEventListener("contextmenu", function (e) { e.preventDefault(); e.stopPropagation(); });
    return menu;
  }

  function setActive(menu, idx) {
    menu._active = idx;
    $$(".mn95-ctx-item", menu).forEach(function (r) {
      r.classList.toggle("active", +r.dataset.idx === idx);
    });
  }
  function enabledIdx(menu) {
    var out = [];
    menu._items.forEach(function (it, i) { if (!it.sep && !it.disabled) out.push(i); });
    return out;
  }
  function activate(menu, idx) {
    var it = menu._items[idx];
    if (!it || it.sep || it.disabled) return;
    if (it.submenu) {
      var row = menu.querySelector('.mn95-ctx-item[data-idx="' + idx + '"]');
      openSub(row, it);
      if (subMenu) { var en = enabledIdx(subMenu); if (en.length) setActive(subMenu, en[0]); }
      return;
    }
    closeMenu();
    if (typeof it.action === "function") it.action();
  }
  function place(menu, x, y) {
    menu.style.visibility = "hidden";
    menu.style.left = "0px";
    menu.style.top = "0px";
    document.body.appendChild(menu);
    var w = menu.offsetWidth, h = menu.offsetHeight;
    var vw = window.innerWidth, vh = window.innerHeight;
    var left = clamp(x, 2, Math.max(2, vw - w - 2));
    var top = y;
    if (top + h > vh - 2) top = (y - h >= 2) ? y - h : Math.max(2, vh - h - 2);
    menu.style.left = left + "px";
    menu.style.top = top + "px";
    menu.style.visibility = "";
  }
  function openSub(row, it) {
    closeSub();
    subMenu = buildMenu(it.submenu);
    subParentItem = row;
    var r = row.getBoundingClientRect();
    place(subMenu, r.right - 2, r.top - 2);
    /* flip to the left of the parent when it would overflow */
    var w = subMenu.offsetWidth;
    if (parseFloat(subMenu.style.left) + w > window.innerWidth - 2 || r.right + w > window.innerWidth) {
      if (r.left - w + 2 >= 2) subMenu.style.left = (r.left - w + 2) + "px";
    }
  }
  function openMenu(items, x, y) {
    closeMenu();
    rootMenu = buildMenu(items);
    place(rootMenu, x, y);
    var en = enabledIdx(rootMenu);
    if (en.length) setActive(rootMenu, en[0]);
  }

  document.addEventListener("pointerdown", function (e) {
    if (!rootMenu) return;
    if (e.target.closest && e.target.closest(".mn95-ctx")) return;
    closeMenu();
  }, true);
  document.addEventListener("scroll", function (e) {
    if (!rootMenu) return;
    if (e.target && e.target.closest && e.target.closest(".mn95-ctx")) return;
    closeMenu();
  }, true);
  window.addEventListener("resize", closeMenu);
  window.addEventListener("blur", closeMenu);

  document.addEventListener("keydown", function (e) {
    if (!rootMenu) return;
    var menu = subMenu || rootMenu;
    var en = enabledIdx(menu);
    if (e.key === "Escape") {
      e.preventDefault(); e.stopPropagation();
      if (subMenu) closeSub(); else closeMenu();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); e.stopPropagation();
      if (!en.length) return;
      var cur = en.indexOf(menu._active);
      var nxt = e.key === "ArrowDown"
        ? en[(cur + 1) % en.length]
        : en[(cur - 1 + en.length) % en.length];
      setActive(menu, nxt);
      var row = menu.querySelector('.mn95-ctx-item[data-idx="' + nxt + '"]');
      if (row) row.scrollIntoView({ block: "nearest" });
      if (menu === rootMenu) {
        var it = menu._items[nxt];
        if (it.submenu && !it.disabled) openSub(row, it); else closeSub();
      }
    } else if (e.key === "ArrowRight") {
      e.preventDefault(); e.stopPropagation();
      if (menu === rootMenu && menu._active >= 0) activate(menu, menu._active);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault(); e.stopPropagation();
      if (subMenu) closeSub();
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault(); e.stopPropagation();
      if (menu._active >= 0) activate(menu, menu._active);
    } else if (e.key === "Home" || e.key === "End") {
      e.preventDefault(); e.stopPropagation();
      if (en.length) setActive(menu, e.key === "Home" ? en[0] : en[en.length - 1]);
    } else if (e.key && e.key.length === 1) {
      /* type-ahead */
      var k = e.key.toLowerCase();
      for (var i = 0; i < menu._items.length; i++) {
        var it2 = menu._items[i];
        if (!it2.sep && !it2.disabled && it2.label.toLowerCase().indexOf(k) === 0) {
          setActive(menu, i);
          break;
        }
      }
    }
  }, true);

  /* ---------------- own fallback dialog ---------------- */
  function ownDialog(title, msg, bodyNode, buttons) {
    var old = $(".mn95-props");
    if (old) old.remove();
    var box = document.createElement("div");
    box.className = "mn95-props";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", title);
    var bar = document.createElement("div");
    bar.className = "mn95-props-title";
    var t = document.createElement("span");
    t.textContent = title;
    var x = document.createElement("button");
    x.className = "tb-btn";
    x.textContent = "✕";
    x.title = "Close";
    bar.appendChild(t); bar.appendChild(x);
    var body = document.createElement("div");
    body.className = "mn95-props-body";
    if (bodyNode) body.appendChild(bodyNode); else body.textContent = msg || "";
    var btns = document.createElement("div");
    btns.className = "mn95-props-btns";
    box.appendChild(bar); box.appendChild(body); box.appendChild(btns);
    function done() { box.remove(); document.removeEventListener("keydown", onKey, true); }
    function onKey(e) { if (e.key === "Escape") { e.preventDefault(); done(); } }
    document.addEventListener("keydown", onKey, true);
    x.addEventListener("click", done);
    (buttons && buttons.length ? buttons : [{ label: "OK" }]).forEach(function (b) {
      var btn = document.createElement("button");
      btn.className = "win95-btn";
      btn.textContent = b.label;
      btn.addEventListener("click", function () { done(); if (b.action) b.action(); });
      btns.appendChild(btn);
    });
    document.body.appendChild(box);
    var first = btns.querySelector("button");
    if (first) first.focus();
    return box;
  }

  /* ---------------- icons ---------------- */
  function desktopEl() { return document.getElementById("desktop"); }
  function icons() { return $$(".desktop-icon", desktopEl()).filter(function (el) { return !el.hidden; }); }
  function iconLabel(el) {
    var l = $(".icon-label", el);
    return l ? l.textContent.replace(/\s+/g, " ").trim() : "";
  }
  function iconKey(el) {
    return el.dataset.ctxId || el.id || el.dataset.open ||
      ("icon:" + iconLabel(el).toLowerCase().replace(/[^a-z0-9]+/g, "-"));
  }
  function isUserIcon(el) { return !!el.dataset.ctxId; }
  function iconType(el) {
    var kind = el.dataset.kind || "";
    var label = iconLabel(el);
    if (kind === "folder") return "File Folder";
    if (kind === "text") return "Text Document";
    if (kind === "shortcut") return "Shortcut";
    if (/\.txt$/i.test(label)) return "Text Document";
    if (/recycle bin/i.test(label)) return "System Folder";
    if (/disk/i.test(label)) return "Local Disk";
    if (el.dataset.open) return "Application";
    return "System Icon";
  }
  function insertIcon(el, beforeEl) {
    var d = desktopEl();
    var firstWin = $(".window", d);
    if (beforeEl && beforeEl.parentNode === d) d.insertBefore(el, beforeEl);
    else if (firstWin) d.insertBefore(el, firstWin);
    else d.appendChild(el);
  }
  function captureIconState() {
    var list = icons();
    store.order = list.map(iconKey);
    if (!isMobile()) {
      list.forEach(function (el) {
        if (el.style.left || el.style.top) {
          store.pos[iconKey(el)] = { x: parseFloat(el.style.left) || 0, y: parseFloat(el.style.top) || 0 };
        }
      });
    }
    syncUserRecords();
    save();
  }
  function syncUserRecords() {
    store.user = $$(".desktop-icon[data-ctx-id]", desktopEl()).map(function (el) {
      var g = $(".icon-glyph", el);
      return {
        id: el.dataset.ctxId,
        label: iconLabel(el),
        glyph: g ? g.innerHTML : "📄",
        open: el.dataset.open || "",
        kind: el.dataset.kind || "",
        x: parseFloat(el.style.left) || 0,
        y: parseFloat(el.style.top) || 0
      };
    });
  }
  function makeUserIcon(rec) {
    var el = document.createElement("div");
    el.className = "desktop-icon";
    el.dataset.ctxId = rec.id;
    if (rec.open) el.dataset.open = rec.open;
    if (rec.kind) el.dataset.kind = rec.kind;
    el.style.left = (rec.x || 12) + "px";
    el.style.top = (rec.y || 10) + "px";
    var g = document.createElement("div");
    g.className = "icon-glyph";
    g.innerHTML = rec.glyph || "📄";
    var l = document.createElement("div");
    l.className = "icon-label";
    l.textContent = rec.label || "New Icon";
    el.appendChild(g); el.appendChild(l);
    bindUserIcon(el);
    return el;
  }
  function openIcon(el) {
    var target = el.dataset.open;
    if (target) { openWindow(target); return; }
    var kind = el.dataset.kind, label = iconLabel(el);
    if (kind === "folder") {
      showDlg(label, "This folder is empty.\n\n0 object(s). The state has not yet moved in.");
    } else if (kind === "text") {
      showDlg(label + " — Notepad",
        "(blank document)\n\nType your founding words somewhere safer.\nThis one lives only on the desktop.");
    } else {
      showDlg(label, "Nothing is associated with this icon yet.");
    }
  }
  function selectOnly(el) {
    icons().forEach(function (i) { i.classList.toggle("selected", i === el); });
  }

  /* user-icon drag + click (system icons keep app.js handlers) */
  function bindUserIcon(el) {
    el.addEventListener("pointerdown", function (e) {
      if (e.button !== undefined && e.button !== 0) return;
      if (e.target.closest && e.target.closest(".mn95-rename")) return;
      var sx = e.clientX, sy = e.clientY, dragging = false;
      var d = desktopEl(), dr = d.getBoundingClientRect(), r = el.getBoundingClientRect();
      var offX = sx - r.left, offY = sy - r.top;
      var origLeft = el.style.left, origTop = el.style.top, origNext = el.nextSibling;
      function move(ev) {
        if (menuOpen() && Date.now() < suppressContextUntil) { cleanup(true); return; }
        if (!dragging && Math.hypot(ev.clientX - sx, ev.clientY - sy) < 8) return;
        if (!dragging) { dragging = true; el.classList.add("dragging", "selected"); }
        el.style.left = clamp(ev.clientX - dr.left - offX, 0, Math.max(0, d.clientWidth - 84)) + "px";
        el.style.top = clamp(ev.clientY - dr.top - offY, 0, Math.max(0, d.clientHeight - 60)) + "px";
        ev.preventDefault();
      }
      function cleanup(revert) {
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", up);
        document.removeEventListener("pointercancel", cancel);
        el.classList.remove("dragging");
        if (revert) {
          el.style.left = origLeft; el.style.top = origTop;
          if (origNext && origNext.parentNode === d) d.insertBefore(el, origNext);
        }
      }
      function cancel() { cleanup(true); }
      function up(ev) {
        var wasDragging = dragging;
        cleanup(false);
        if (!wasDragging) return;
        el.dataset.suppressClick = "1";
        setTimeout(function () { delete el.dataset.suppressClick; }, 350);
        if (isMobile()) {
          /* drop back into the rail at the nearest slot */
          var others = icons().filter(function (i) { return i !== el; });
          var before = null;
          for (var i = 0; i < others.length; i++) {
            var or = others[i].getBoundingClientRect();
            if (ev.clientY < or.top + or.height / 2) { before = others[i]; break; }
          }
          el.style.left = ""; el.style.top = "";
          insertIcon(el, before);
        }
        if (store.autoArrange && !isMobile()) lineUpIcons();
        captureIconState();
      }
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
      document.addEventListener("pointercancel", cancel);
    });
    el.addEventListener("click", function (e) {
      if (el.dataset.suppressClick) return;
      if (e.target.closest && e.target.closest(".mn95-rename")) return;
      selectOnly(el);
      openIcon(el);
    });
  }

  /* ---------------- arrange / line up / refresh ---------------- */
  function gridPlace(list) {
    var d = desktopEl();
    var rows = Math.max(1, Math.floor((d.clientHeight - 16) / 88));
    list.forEach(function (el, i) {
      var col = Math.floor(i / rows), row = i % rows;
      el.style.left = (12 + col * 90) + "px";
      el.style.top = (10 + row * 88) + "px";
    });
  }
  function reorderDom(list) {
    var d = desktopEl();
    var firstWin = $(".window", d);
    list.forEach(function (el) {
      if (firstWin) d.insertBefore(el, firstWin); else d.appendChild(el);
    });
  }
  function arrangeIcons(mode) {
    var list = icons().slice();
    list.sort(function (a, b) {
      if (mode === "type") {
        var t = iconType(a).localeCompare(iconType(b));
        if (t) return t;
      }
      return iconLabel(a).localeCompare(iconLabel(b), undefined, { numeric: true });
    });
    reorderDom(list);
    if (!isMobile()) gridPlace(list);
    captureIconState();
  }
  function lineUpIcons() {
    var list = icons();
    if (!isMobile()) gridPlace(list);
    captureIconState();
  }
  function refreshDesktop() {
    var list = icons();
    list.forEach(function (el) { el.classList.add("mn95-flicker"); });
    setTimeout(function () {
      list.forEach(function (el) { el.classList.remove("mn95-flicker"); });
      setTimeout(function () {
        list.forEach(function (el) { el.classList.add("mn95-flicker"); });
        setTimeout(function () {
          list.forEach(function (el) { el.classList.remove("mn95-flicker"); });
        }, 90);
      }, 90);
    }, 120);
  }
  function freeGridSpot() {
    var d = desktopEl();
    var rows = Math.max(1, Math.floor((d.clientHeight - 16) / 88));
    var taken = icons().map(function (el) { return el.getBoundingClientRect(); });
    for (var col = 0; col < 12; col++) {
      for (var row = 0; row < rows; row++) {
        var x = 12 + col * 90, y = 10 + row * 88;
        var dr = d.getBoundingClientRect();
        var clash = taken.some(function (r) {
          return Math.abs((r.left - dr.left) - x) < 60 && Math.abs((r.top - dr.top) - y) < 60;
        });
        if (!clash) return { x: x, y: y };
      }
    }
    return { x: 12, y: 10 };
  }
  function uniqueLabel(base) {
    var names = icons().map(function (el) { return iconLabel(el).toLowerCase(); });
    if (names.indexOf(base.toLowerCase()) < 0) return base;
    for (var n = 2; ; n++) {
      var cand = base + " (" + n + ")";
      if (names.indexOf(cand.toLowerCase()) < 0) return cand;
    }
  }
  function newDesktopItem(kind) {
    var spot = freeGridSpot();
    var rec = {
      id: uid(),
      label: uniqueLabel(kind === "folder" ? "New Folder" : "New Text Document.txt"),
      glyph: kind === "folder" ? "📁" : "📄",
      open: "", kind: kind, x: spot.x, y: spot.y
    };
    var el = makeUserIcon(rec);
    insertIcon(el);
    selectOnly(el);
    captureIconState();
    if (store.autoArrange && !isMobile()) lineUpIcons();
    renameIcon(el);
  }
  function createShortcut(src) {
    var g = $(".icon-glyph", src);
    var spot = freeGridSpot();
    var rec = {
      id: uid(),
      label: uniqueLabel("Shortcut to " + iconLabel(src)),
      glyph: g ? g.innerHTML : "📄",
      open: src.dataset.open || "",
      kind: src.dataset.open ? "shortcut" : (src.dataset.kind || "shortcut"),
      x: spot.x, y: spot.y
    };
    var el = makeUserIcon(rec);
    insertIcon(el, src.nextSibling && src.nextSibling.classList &&
      src.nextSibling.classList.contains("desktop-icon") ? src.nextSibling : null);
    selectOnly(el);
    captureIconState();
    if (store.autoArrange && !isMobile()) lineUpIcons();
  }
  function renameIcon(el) {
    var labelEl = $(".icon-label", el);
    if (!labelEl || $(".mn95-rename", el)) return;
    var old = iconLabel(el);
    var input = document.createElement("input");
    input.className = "mn95-rename";
    input.value = old;
    input.setAttribute("aria-label", "Rename " + old);
    labelEl.textContent = "";
    labelEl.appendChild(input);
    input.focus();
    input.select();
    var done = false;
    function finish(commit) {
      if (done) return;
      done = true;
      var name = commit ? input.value.replace(/\s+/g, " ").trim() : old;
      if (!name) name = old;
      labelEl.textContent = name;
      store.labels[iconKey(el)] = name;
      captureIconState();
    }
    input.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    input.addEventListener("blur", function () { finish(true); });
    ["pointerdown", "click", "dblclick", "contextmenu"].forEach(function (t) {
      input.addEventListener(t, function (e) { e.stopPropagation(); });
    });
  }
  function deleteIcon(el) {
    if (!isUserIcon(el)) {
      showDlg("Delete", "Cannot delete system icon '" + iconLabel(el) + "'.\n\n" +
        "It is load-bearing. The state insists.");
      return;
    }
    var label = iconLabel(el);
    el.remove();
    delete store.pos[iconKey(el)];
    delete store.labels[iconKey(el)];
    captureIconState();
    if (store.autoArrange && !isMobile()) lineUpIcons();
    showDlg("Delete", "'" + label + "' was moved to the Recycle Bin in spirit.\n" +
      "(User icons are simply gone. No undo in 1995.)");
  }
  function iconProperties(el) {
    var label = iconLabel(el);
    var target = el.dataset.open
      ? "C:\\MODELNET\\" + el.dataset.open.replace(/^win-/, "").toUpperCase() + ".EXE"
      : (el.dataset.kind === "folder" ? "C:\\MODELNET\\DESKTOP\\" + label.toUpperCase()
        : "C:\\MODELNET\\DESKTOP\\" + label.toUpperCase());
    var size = (label.length * 1071 + 95).toLocaleString("en-US");
    showDlg(label + " Properties",
      "Name: " + label + "\n" +
      "Type: " + iconType(el) + "\n" +
      "Target: " + target + "\n" +
      "Size: " + size + " bytes (1,071 shards, compressed)\n" +
      "Created: Dec 25, 2026 — genesis, retroactively.");
  }

  /* ---------------- windows ---------------- */
  function winTitle(el) {
    var t = $(".tb-title", el);
    return t ? t.textContent.replace(/\s+/g, " ").trim() : (el.id || "");
  }
  function taskBtnFor(win) {
    var title = winTitle(win);
    var btns = $$("#taskbar-windows .task-btn");
    for (var i = 0; i < btns.length; i++) {
      var b = btns[i];
      if ((b.dataset.window && b.dataset.window === win.id) ||
          (b.dataset.open && b.dataset.open === win.id)) return b;
    }
    for (var j = 0; j < btns.length; j++) {
      if (btns[j].textContent.replace(/\s+/g, " ").trim() === title) return btns[j];
    }
    for (var k = 0; k < btns.length; k++) {
      var bt = btns[k].textContent.replace(/\s+/g, " ").trim();
      if (bt && (title.indexOf(bt) === 0 || bt.indexOf(title) === 0)) return btns[k];
    }
    return null;
  }
  function windowForTaskBtn(btn) {
    var id = btn.dataset.window || btn.dataset.open;
    if (id && document.getElementById(id)) return document.getElementById(id);
    var bt = btn.textContent.replace(/\s+/g, " ").trim();
    var wins = $$(".window");
    for (var i = 0; i < wins.length; i++) if (winTitle(wins[i]) === bt) return wins[i];
    for (var j = 0; j < wins.length; j++) {
      var t = winTitle(wins[j]);
      if (bt && (t.indexOf(bt) === 0 || bt.indexOf(t) === 0)) return wins[j];
    }
    return null;
  }
  function winState(el) {
    var max = el.classList.contains("maximized");
    var min = el.classList.contains("minimized") || el.dataset.minimized === "1" ||
      (el.hidden && !!taskBtnFor(el));
    return { max: max, min: min, hidden: el.hidden };
  }
  function restoreWin(el) {
    var a = api(), st = winState(el);
    if (st.min && typeof a.restoreWindow === "function") { try { a.restoreWindow(el); } catch (e) {} }
    else if (st.max && typeof a.toggleMaximize === "function") { try { a.toggleMaximize(el); } catch (e) {} }
    else {
      el.hidden = false;
      el.classList.remove("minimized", "maximized");
      delete el.dataset.minimized;
    }
    focusWindow(el);
    syncTaskbar();
  }
  function minimizeWin(el) {
    var a = api();
    if (typeof a.minimizeWindow === "function") { try { a.minimizeWindow(el); syncTaskbar(); return; } catch (e) {} }
    el.classList.add("minimized");
    el.hidden = true;
    syncTaskbar();
  }
  function setWinSize(el, w, h) {
    /* !important so mobile width/height:auto rules yield to explicit sizing;
       cleared again on maximize so .maximized can take over */
    el.classList.add("mn95-sized");
    el.style.setProperty("width", w + "px", "important");
    el.style.setProperty("height", h + "px", "important");
  }
  function clearWinSize(el) {
    el.classList.remove("mn95-sized");
    el.style.removeProperty("width");
    el.style.removeProperty("height");
  }
  function maximizeWin(el) {
    var a = api();
    el.hidden = false;
    el.classList.remove("minimized");
    clearWinSize(el);
    if (typeof a.toggleMaximize === "function") { try { a.toggleMaximize(el); } catch (e) {} }
    else el.classList.toggle("maximized");
    focusWindow(el);
    syncTaskbar();
  }
  function closeWin(el) {
    var a = api();
    if (typeof a.closeWindow === "function") { try { a.closeWindow(el); syncTaskbar(); return; } catch (e) {} }
    el.hidden = true;
    el.classList.remove("minimized", "maximized");
    syncTaskbar();
  }
  function visibleWindows() {
    return $$(".window").filter(function (w) {
      return !w.hidden && w.id !== "win-dialog" && !w.classList.contains("minimized");
    });
  }
  function kbMoveSize(el, mode) {
    el.classList.add("dragged", "mn95-kbmove");
    focusWindow(el);
    var d = desktopEl(), dr = d.getBoundingClientRect(), r = el.getBoundingClientRect();
    var start = {
      left: r.left - dr.left, top: r.top - dr.top,
      width: r.width, height: r.height
    };
    el.style.left = start.left + "px";
    el.style.top = start.top + "px";
    el.style.right = "auto";
    if (mode === "size") setWinSize(el, start.width, start.height);
    var hint = document.createElement("div");
    hint.className = "mn95-kb-hint";
    hint.textContent = (mode === "move" ? "Move" : "Size") +
      ": arrow keys · Enter to drop · Esc to cancel";
    document.body.appendChild(hint);
    function end(revert) {
      document.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onPtr, true);
      el.classList.remove("mn95-kbmove");
      hint.remove();
      if (revert) {
        el.style.left = start.left + "px";
        el.style.top = start.top + "px";
        if (mode === "size") setWinSize(el, start.width, start.height);
      }
    }
    function onPtr() { end(false); }
    function onKey(e) {
      var step = e.shiftKey ? 24 : 8;
      var handled = true;
      if (e.key === "Enter") end(false);
      else if (e.key === "Escape") end(true);
      else if (e.key.indexOf("Arrow") === 0) {
        var dx = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
        var dy = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
        if (mode === "move") {
          el.style.left = clamp(parseFloat(el.style.left) + dx, -el.offsetWidth + 60, d.clientWidth - 40) + "px";
          el.style.top = clamp(parseFloat(el.style.top) + dy, 0, d.clientHeight - 24) + "px";
        } else {
          setWinSize(el,
            Math.max(280, parseFloat(el.style.width) + dx),
            Math.max(120, parseFloat(el.style.height) + dy));
        }
      } else handled = false;
      if (handled) { e.preventDefault(); e.stopPropagation(); }
    }
    document.addEventListener("keydown", onKey, true);
    setTimeout(function () { document.addEventListener("pointerdown", onPtr, true); }, 0);
  }
  function cascadeWindows() {
    var wins = visibleWindows(), d = desktopEl();
    if (!wins.length) return;
    var w = Math.min(560, Math.max(280, d.clientWidth - 80));
    var h = Math.min(440, Math.max(200, d.clientHeight - 80));
    wins.forEach(function (el, i) {
      var off = (i * 26) % 160;
      el.classList.add("dragged");
      el.classList.remove("maximized");
      el.style.left = (20 + off) + "px";
      el.style.top = (12 + off) + "px";
      el.style.right = "auto";
      setWinSize(el, w, h);
      focusWindow(el);
    });
    syncTaskbar();
  }
  function tileWindows(horizontal) {
    var wins = visibleWindows(), d = desktopEl();
    if (!wins.length) return;
    var W = d.clientWidth, H = d.clientHeight, n = wins.length;
    wins.forEach(function (el, i) {
      el.classList.add("dragged");
      el.classList.remove("maximized");
      el.style.right = "auto";
      if (horizontal) {
        el.style.left = "2px"; el.style.top = Math.floor(i * H / n) + "px";
        setWinSize(el, W - 4, Math.floor(H / n - 2));
      } else {
        el.style.left = Math.floor(i * W / n) + "px"; el.style.top = "2px";
        setWinSize(el, Math.floor(W / n - 2), H - 4);
      }
    });
    focusWindow(wins[wins.length - 1]);
    syncTaskbar();
  }
  function minimizeAll() {
    visibleWindows().forEach(minimizeWin);
    syncTaskbar();
  }

  /* ---------------- taskbar properties / clock ---------------- */
  function applyClock() {
    var clock = document.getElementById("taskbar-clock");
    if (clock) clock.style.display = store.showClock === false ? "none" : "";
  }
  function taskbarProperties() {
    var wrap = document.createElement("div");
    var l1 = document.createElement("label");
    l1.className = "disabled";
    var c1 = document.createElement("input");
    c1.type = "checkbox"; c1.checked = true; c1.disabled = true;
    l1.appendChild(c1);
    l1.appendChild(document.createTextNode("Always on top"));
    var l2 = document.createElement("label");
    var c2 = document.createElement("input");
    c2.type = "checkbox";
    c2.checked = store.showClock !== false;
    l2.appendChild(c2);
    l2.appendChild(document.createTextNode("Show clock"));
    wrap.appendChild(l1);
    wrap.appendChild(l2);
    ownDialog("Taskbar Properties", "", wrap, [
      { label: "OK", action: function () { store.showClock = c2.checked; save(); applyClock(); } },
      { label: "Cancel" }
    ]);
  }
  function displayProperties() {
    var a = api();
    if (typeof a.openControlPanel === "function") {
      try { a.openControlPanel("display"); return; } catch (e) {}
    }
    if (document.getElementById("win-controlpanel")) { openWindow("win-controlpanel"); return; }
    showDlg("Display Properties",
      "The Control Panel has not been installed yet.\n\n" +
      "Wallpaper: ModelNet purple. Resolution: whatever you brought. Color depth: 1,071.");
  }

  /* ---------------- menus ---------------- */
  function desktopMenu() {
    return [
      { label: "Arrange Icons", submenu: [
        { label: "by Name", action: function () { arrangeIcons("name"); } },
        { label: "by Type", action: function () { arrangeIcons("type"); } },
        { sep: true },
        { label: "Auto Arrange", checked: !!store.autoArrange, action: function () {
            store.autoArrange = !store.autoArrange;
            save();
            if (store.autoArrange) lineUpIcons();
          } }
      ] },
      { label: "Line up Icons", action: lineUpIcons },
      { label: "Refresh", action: refreshDesktop },
      { sep: true },
      { label: "Paste", disabled: true },
      { label: "Paste Shortcut", disabled: true },
      { sep: true },
      { label: "New", submenu: [
        { label: "Folder", action: function () { newDesktopItem("folder"); } },
        { label: "Text Document", action: function () { newDesktopItem("text"); } }
      ] },
      { sep: true },
      { label: "Properties", action: displayProperties }
    ];
  }
  function iconMenu(el) {
    return [
      { label: "Open", bold: true, action: function () { openIcon(el); } },
      { sep: true },
      { label: "Create Shortcut", action: function () { createShortcut(el); } },
      { label: "Rename", action: function () { renameIcon(el); } },
      { label: "Delete", action: function () { deleteIcon(el); } },
      { sep: true },
      { label: "Properties", action: function () { iconProperties(el); } }
    ];
  }
  function windowMenu(el) {
    var st = winState(el);
    return [
      { label: "Restore", disabled: !(st.max || st.min), action: function () { restoreWin(el); } },
      { label: "Move", disabled: st.max || st.min, action: function () { kbMoveSize(el, "move"); } },
      { label: "Size", disabled: st.max || st.min, action: function () { kbMoveSize(el, "size"); } },
      { label: "Minimize", disabled: st.min, action: function () { minimizeWin(el); } },
      { label: "Maximize", disabled: st.max, action: function () { maximizeWin(el); } },
      { sep: true },
      { label: "Close", bold: true, shortcut: "Alt+F4", action: function () { closeWin(el); } }
    ];
  }
  function taskbarMenu() {
    var none = visibleWindows().length === 0;
    return [
      { label: "Cascade Windows", disabled: none, action: cascadeWindows },
      { label: "Tile Windows Horizontally", disabled: none, action: function () { tileWindows(true); } },
      { label: "Tile Windows Vertically", disabled: none, action: function () { tileWindows(false); } },
      { sep: true },
      { label: "Minimize All Windows", disabled: none, action: minimizeAll },
      { sep: true },
      { label: "Properties", action: taskbarProperties }
    ];
  }
  function startMenu() {
    return [
      { label: "Open", bold: true, action: function () {
          var a = api();
          if (typeof a.toggleStartMenu === "function") { try { a.toggleStartMenu(true); return; } catch (e) {} }
          var m = document.getElementById("start-menu");
          if (m) m.hidden = false;
          var b = document.getElementById("start-btn");
          if (b) b.classList.add("open");
        } },
      { label: "Explore", action: function () { openWindow("win-explorer"); } },
      { label: "Find", action: function () {
          openWindow("win-explorer");
          setTimeout(function () {
            var s = document.getElementById("exp-search");
            if (s) { s.focus(); s.select(); }
          }, 60);
        } },
      { sep: true },
      { label: "Properties", action: taskbarProperties }
    ];
  }
  function taskBtnMenu(btn) {
    var win = windowForTaskBtn(btn);
    if (!win) {
      return [{ label: "Close", bold: true, action: function () { btn.remove(); syncTaskbar(); } }];
    }
    var st = winState(win);
    return [
      { label: "Restore", disabled: !(st.max || st.min), action: function () { restoreWin(win); } },
      { label: "Minimize", disabled: st.min, action: function () { minimizeWin(win); } },
      { label: "Maximize", disabled: st.max, action: function () { maximizeWin(win); } },
      { sep: true },
      { label: "Close", bold: true, shortcut: "Alt+F4", action: function () { closeWin(win); } }
    ];
  }

  /* ---------------- surface classification ---------------- */
  function surfaceOf(t) {
    if (!t || !t.closest) return null;
    if (t.closest(".mn95-ctx,.mn95-props,.mn95-rename")) return null;
    var icon = t.closest(".desktop-icon");
    if (icon) return { type: "icon", el: icon };
    if (t.closest("#start-menu")) return null;
    var sb = t.closest("#start-btn");
    if (sb) return { type: "start", el: sb };
    var tb = t.closest(".task-btn");
    if (tb) return { type: "taskbtn", el: tb };
    var bar = t.closest("#taskbar");
    if (bar) {
      if (t.closest("input,textarea,select")) return null;
      return { type: "taskbar", el: bar };
    }
    var title = t.closest(".titlebar");
    if (title) {
      var win = title.closest(".window");
      if (win) return { type: "titlebar", el: win, title: title };
      return null;
    }
    /* inside a window body: native menu (inputs, links, game canvas, text) */
    if (t.closest(".window")) return null;
    if (t.closest("#desktop") || t === document.body || t === document.documentElement) {
      return { type: "desktop", el: desktopEl() };
    }
    return null;
  }
  function menuFor(surface) {
    switch (surface.type) {
      case "icon": selectOnly(surface.el); return iconMenu(surface.el);
      case "start": return startMenu();
      case "taskbtn": return taskBtnMenu(surface.el);
      case "taskbar": return taskbarMenu();
      case "titlebar": focusWindow(surface.el); return windowMenu(surface.el);
      default: return desktopMenu();
    }
  }

  /* ---------------- right-click ---------------- */
  var suppressContextUntil = 0, suppressClickUntil = 0;
  document.addEventListener("contextmenu", function (e) {
    if (Date.now() < suppressContextUntil) { e.preventDefault(); e.stopPropagation(); return; }
    var surface = surfaceOf(e.target);
    if (!surface) return; /* native menu on non-shell surfaces */
    e.preventDefault();
    e.stopPropagation();
    openMenu(menuFor(surface), e.clientX, e.clientY);
  }, true);

  /* titlebar system-icon click (if/when a lane adds one) opens the system menu */
  document.addEventListener("click", function (e) {
    var sys = e.target.closest ? e.target.closest(".tb-icon,.titlebar-icon,[data-sysmenu]") : null;
    if (!sys) return;
    var win = sys.closest(".window");
    if (!win) return;
    e.preventDefault();
    e.stopPropagation();
    var r = sys.getBoundingClientRect();
    focusWindow(win);
    openMenu(windowMenu(win), r.left, r.bottom + 1);
  }, true);

  /* ---------------- long-press = right-click ---------------- */
  var lp = null;
  document.addEventListener("pointerdown", function (e) {
    if (e.pointerType === "mouse") return;
    var surface = surfaceOf(e.target);
    if (!surface) return;
    if (lp) clearTimeout(lp.timer);
    lp = {
      id: e.pointerId, x: e.clientX, y: e.clientY,
      surface: surface, target: e.target, fired: false, timer: null
    };
    lp.timer = setTimeout(function () {
      if (!lp) return;
      lp.fired = true;
      suppressContextUntil = Date.now() + 900;
      /* end any icon/window drag the shell started under the finger */
      try {
        lp.target.dispatchEvent(new PointerEvent("pointercancel", {
          bubbles: true, cancelable: true, pointerId: lp.id, pointerType: "touch"
        }));
      } catch (err) {}
      openMenu(menuFor(lp.surface), lp.x, lp.y);
      if (navigator.vibrate) { try { navigator.vibrate(10); } catch (err) {} }
    }, 500);
  }, true);
  document.addEventListener("pointermove", function (e) {
    if (!lp || e.pointerId !== lp.id) return;
    if (lp.fired) { e.preventDefault(); e.stopPropagation(); return; }
    if (Math.hypot(e.clientX - lp.x, e.clientY - lp.y) > 10) {
      clearTimeout(lp.timer);
      lp = null;
    }
  }, true);
  function lpEnd(e) {
    if (!lp || e.pointerId !== lp.id) return;
    clearTimeout(lp.timer);
    if (lp.fired) suppressClickUntil = Date.now() + 900;
    lp = null;
  }
  document.addEventListener("pointerup", lpEnd, true);
  document.addEventListener("pointercancel", function (e) {
    /* ignore our own synthetic cancel (isTrusted false) */
    if (!e.isTrusted) return;
    lpEnd(e);
  }, true);
  document.addEventListener("click", function (e) {
    if (Date.now() >= suppressClickUntil) return;
    if (e.target.closest && e.target.closest(".mn95-ctx,.mn95-props")) return;
    e.preventDefault();
    e.stopPropagation();
    suppressClickUntil = 0;
  }, true);
  document.addEventListener("dblclick", function (e) {
    if (Date.now() >= suppressClickUntil) return;
    e.preventDefault();
    e.stopPropagation();
  }, true);
  /* keep touch scrolling from stealing long-press / marquee gestures */
  document.addEventListener("touchmove", function (e) {
    if (lp || (mq && mq.active)) e.preventDefault();
  }, { capture: true, passive: false });

  /* ---------------- marquee selection ---------------- */
  var mq = null, mqJustEnded = 0;
  document.addEventListener("pointerdown", function (e) {
    if (e.button !== undefined && e.button !== 0) return;
    if (menuOpen()) return;
    var d = desktopEl();
    if (e.target !== d && e.target !== document.body) return;
    mq = { id: e.pointerId, x0: e.clientX, y0: e.clientY, active: false, el: null, additive: e.shiftKey };
  });
  document.addEventListener("pointermove", function (e) {
    if (!mq || e.pointerId !== mq.id) return;
    if (!mq.active && Math.hypot(e.clientX - mq.x0, e.clientY - mq.y0) < 4) return;
    if (!mq.active) {
      mq.active = true;
      mq.el = document.createElement("div");
      mq.el.className = "mn95-marquee";
      document.body.appendChild(mq.el);
      if (!mq.additive) icons().forEach(function (i) { i.classList.remove("selected"); });
    }
    var x = Math.min(mq.x0, e.clientX), y = Math.min(mq.y0, e.clientY);
    var w = Math.abs(e.clientX - mq.x0), h = Math.abs(e.clientY - mq.y0);
    mq.el.style.left = x + "px";
    mq.el.style.top = y + "px";
    mq.el.style.width = w + "px";
    mq.el.style.height = h + "px";
    icons().forEach(function (icon) {
      var r = icon.getBoundingClientRect();
      var hit = r.left < x + w && r.right > x && r.top < y + h && r.bottom > y;
      if (hit) icon.classList.add("selected");
      else if (!mq.additive) icon.classList.remove("selected");
    });
    e.preventDefault();
  });
  function mqEnd(e) {
    if (!mq || e.pointerId !== mq.id) return;
    var wasActive = mq.active;
    if (mq.el) mq.el.remove();
    mq = null;
    if (wasActive) mqJustEnded = Date.now();
    else if (e.type === "pointerup" && Date.now() >= suppressClickUntil && !menuOpen()) {
      /* plain click on empty desktop clears selection */
      icons().forEach(function (i) { i.classList.remove("selected"); });
    }
  }
  document.addEventListener("pointerup", mqEnd);
  document.addEventListener("pointercancel", mqEnd);

  /* persist system-icon drags done by app.js */
  document.addEventListener("pointerup", function (e) {
    if (e.target.closest && e.target.closest(".desktop-icon")) {
      setTimeout(captureIconState, 0);
    }
  });

  /* ---------------- restore persisted state ---------------- */
  function init() {
    /* user icons first so order/labels/positions can include them */
    (store.user || []).forEach(function (rec) {
      if (rec && rec.id && !document.querySelector('[data-ctx-id="' + rec.id + '"]')) {
        insertIcon(makeUserIcon(rec));
      }
    });
    /* labels */
    icons().forEach(function (el) {
      var saved = store.labels[iconKey(el)];
      if (saved) {
        var l = $(".icon-label", el);
        if (l) l.textContent = saved;
      }
    });
    /* order */
    if (store.order && store.order.length) {
      var rank = {};
      store.order.forEach(function (k, i) { rank[k] = i; });
      var list = icons().slice().sort(function (a, b) {
        var ra = rank[iconKey(a)], rb = rank[iconKey(b)];
        return (ra === undefined ? 9999 : ra) - (rb === undefined ? 9999 : rb);
      });
      reorderDom(list);
    }
    /* positions (desktop grid only; mobile is a static rail) */
    if (!isMobile()) {
      icons().forEach(function (el) {
        var pos = store.pos[iconKey(el)];
        if (pos) { el.style.left = pos.x + "px"; el.style.top = pos.y + "px"; }
      });
      if (store.autoArrange) lineUpIcons();
    }
    applyClock();
    /* if the shell maximizes a window we sized (titlebar button / dblclick),
       drop our !important size so .maximized rules win */
    if (window.MutationObserver) {
      new MutationObserver(function (muts) {
        muts.forEach(function (m) {
          var el = m.target;
          if (el.classList && el.classList.contains("window") &&
              el.classList.contains("maximized") && el.classList.contains("mn95-sized")) {
            clearWinSize(el);
          }
        });
      }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["class"] });
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  /* small surface for other lanes / tests */
  window.ModelNet95Ctx = {
    openMenu: openMenu,
    closeMenu: closeMenu,
    arrangeIcons: arrangeIcons,
    lineUpIcons: lineUpIcons,
    refreshDesktop: refreshDesktop,
    taskbarProperties: taskbarProperties,
    displayProperties: displayProperties
  };
})();
