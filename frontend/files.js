/* ModelNet 95 — files.js
 * Real file directory: Explorer w/ tree + details, Notepad viewer,
 * image viewer w/ zoom, .exe/.bat easter eggs, WebAudio .wav/.mid.
 * Content: window.MODELNET_FILES (files-content.js, embedded text),
 * window.MODELNET_FS1071 (812-entry lore index), logo/pwa images.
 * Zero-dep, offline-capable. Takes over #win-explorer from app.js.
 */
(function () {
  "use strict";
  var API = window.ModelNet95;
  if (!API) return;
  var CFG = window.MODELNET_CONFIG || {};
  var TEXT = window.MODELNET_FILES || {};
  var FS1071 = window.MODELNET_FS1071 || { entries: [], count: 0 };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function fmtSize(n) {
    if (n == null) return "";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }

  /* ---------- virtual filesystem ---------- */
  // node: {name, kind:'dir'|'txt'|'img'|'exe'|'bat'|'wav'|'mid'|'lnk'|'bin',
  //        date, size, text?, src?, action?, note?, children?{}}
  function dir(name) { return { name: name, kind: "dir", children: {} }; }
  var root = dir("");
  function ensure(path) {
    var node = root;
    path.split("/").filter(Boolean).forEach(function (seg) {
      if (!node.children[seg]) node.children[seg] = dir(seg);
      node = node.children[seg];
    });
    return node;
  }
  function put(path, node) {
    var parts = path.split("/");
    var name = parts.pop();
    node.name = name;
    ensure(parts.join("/")).children[name] = node;
  }

  // embedded text content
  Object.keys(TEXT).forEach(function (p) {
    var f = TEXT[p];
    var kind = /\.bat$/i.test(p) ? "bat" : "txt";
    put("MODELNET/" + p, { kind: kind, date: f.date || "2026-12-13",
      size: (f.text || "").length, text: f.text || "" });
  });

  // pictures (real files shipped with the frontend; precached by SW)
  var PICS = [
    ["MODELNET/PICTURES/FLAG.PNG", "logo/modelnet-flag-512.png", 16713],
    ["MODELNET/PICTURES/FLAG-ON-PURPLE.PNG", "logo/modelnet-flag-on-purple-512.png", 14633],
    ["MODELNET/PICTURES/LOGO.PNG", "logo/modelnet-logo-512.png", 15461],
    ["MODELNET/PICTURES/LOGO-1024.PNG", "logo/modelnet-logo-1024.png", 32459],
    ["MODELNET/PICTURES/LOGO-PREMIUM.PNG", "logo/modelnet-logo-premium-512.png", 290945],
    ["MODELNET/PICTURES/LOGO-MONO.PNG", "logo/modelnet-mono-512.png", 15863],
    ["MODELNET/PICTURES/ON-PURPLE.PNG", "logo/modelnet-on-purple-1024.png", 30729],
    ["MODELNET/PICTURES/PROOF-SHEET.PNG", "logo/proof-sheet.png", 123807],
    ["MODELNET/PICTURES/STARTBAR.PNG", "logo/shot-startbar.png", 12561],
    ["MODELNET/PICTURES/ICON-512.PNG", "pwa/icon-512.png", 295200],
    ["MODELNET/PICTURES/SCREENSHOT.PNG", "pwa/screenshot-wide.png", 53850],
    ["MODELNET/PICTURES/CELLAR-SHOT.PNG", "pwa/screenshot-narrow-cellar.png", 142975]
  ];
  PICS.forEach(function (p) {
    put(p[0], { kind: "img", date: "2026-12-13", size: p[2], src: p[1] });
  });

  // programs + sounds
  put("MODELNET/CELLAR1071.EXE", { kind: "exe", date: "2026-12-12", size: 1071,
    action: function () { API.openWindow("win-game"); } });
  put("MODELNET/AUCTION.EXE", { kind: "exe", date: "2026-12-13", size: 222,
    action: function () { API.openWindow("win-auction"); } });
  put("MODELNET/WANTED.EXE", { kind: "exe", date: "2026-12-13", size: 555,
    action: function () { API.openWindow("win-leaderboard"); } });
  put("MODELNET/TWO-WEEKS.BAT", { kind: "bat", date: "2026-12-13", size: 19,
    text: "@echo off\necho two weeks, absolutely.\npause\n",
    action: function () { API.dlg("TWO-WEEKS.BAT", "two weeks, absolutely."); } });
  put("MODELNET/SOUNDS/FOUNDING.WAV", { kind: "wav", date: "2026-12-25", size: 44100, tune: "founding" });
  put("MODELNET/SOUNDS/DINU-BARK.WAV", { kind: "wav", date: "2026-12-13", size: 8192, tune: "bark" });
  put("MODELNET/SOUNDS/ECLIPSE.MID", { kind: "mid", date: "2026-12-13", size: 4096, tune: "eclipse" });
  put("MODELNET/SOUNDS/DING.WAV", { kind: "wav", date: "2026-12-13", size: 2048, tune: "ding" });

  // 1071 lore disk: folders from index, entries open as readable stubs
  (FS1071.entries || []).forEach(function (e) {
    var raw = String(e[0]);
    if (!raw || /\/\s*$/.test(raw)) return;
    var parts = raw.split("/").filter(Boolean);
    var leaf = parts[parts.length - 1];
    var title = leaf;
    try { title = decodeURIComponent(leaf); } catch (err) { /* raw */ }
    title = title.replace(/[-_]+/g, " ");
    put("1071/" + parts.join("/") + ".TXT", { kind: "txt", date: e[1] || "",
      size: 1071, lore1071: raw, title: title });
  });

  // recycle bin node (dunk log stays)
  var trashDir = ensure("RECYCLE BIN");
  (CFG.trash || []).forEach(function (it) {
    trashDir.children[it.name] = { name: it.name, kind: "bin",
      date: it.deleted, size: 0, note: it.note, from: it.from };
  });

  var ICONS = { dir: "📁", txt: "📄", img: "🖼️", exe: "⚙️", bat: "🖥️",
    wav: "🔊", mid: "🎵", lnk: "↗️", bin: "🗑️" };
  var TYPES = { dir: "File Folder", txt: "Text Document", img: "PNG Image",
    exe: "Application", bat: "MS-DOS Batch File", wav: "Wave Sound",
    mid: "MIDI Sequence", lnk: "Shortcut", bin: "Deleted File" };

  /* ---------- window factory (drag/close/min/max like app.js) ---------- */
  function makeWindow(id, title, width) {
    var old = $(id);
    if (old) return old;
    var win = el("div", "window files-win");
    win.id = id;
    win.hidden = true;
    win.style.cssText = "left:90px; top:60px; width:" + width + "px;";
    var tb = el("div", "titlebar");
    var tt = el("span", "tb-title", title);
    var btns = el("span", "tb-btns");
    [["tb-min", "_", "Minimize"], ["tb-max", "▢", "Maximize"], ["tb-close", "✕", "Close"]]
      .forEach(function (b) {
        var btn = el("button", "tb-btn " + b[0], b[1]);
        btn.title = b[2]; btn.type = "button";
        btn.addEventListener("click", function (e) {
          e.stopPropagation();
          if (b[0] === "tb-close") API.closeWindow(win);
          else if (b[0] === "tb-min") API.minimizeWindow(win);
          else API.toggleMaximize(win);
        });
        btns.appendChild(btn);
      });
    tb.appendChild(tt); tb.appendChild(btns);
    var body = el("div", "window-body files-body");
    win.appendChild(tb); win.appendChild(body);
    document.body.appendChild(win);
    win.addEventListener("mousedown", function () { API.focusWindow(win); });
    tb.addEventListener("dblclick", function (e) {
      if (!(e.target.closest && e.target.closest(".tb-btn"))) API.toggleMaximize(win);
    });
    function dragStart(cx, cy) {
      if (win.classList.contains("maximized")) return null;
      var r = win.getBoundingClientRect();
      win.classList.add("dragged");
      win.style.width = r.width + "px"; win.style.right = "auto";
      return { dx: cx - r.left, dy: cy - r.top, w: r.width };
    }
    tb.addEventListener("mousedown", function (e) {
      if (e.target.closest && e.target.closest(".tb-btn")) return;
      var d = dragStart(e.clientX, e.clientY); if (!d) return;
      e.preventDefault();
      function mv(ev) {
        win.style.left = Math.min(Math.max(ev.clientX - d.dx, -d.w + 60), innerWidth - 60) + "px";
        win.style.top = Math.min(Math.max(ev.clientY - d.dy, 0), innerHeight - 60) + "px";
      }
      function up() { document.removeEventListener("mousemove", mv); document.removeEventListener("mouseup", up); }
      document.addEventListener("mousemove", mv);
      document.addEventListener("mouseup", up);
    });
    tb.addEventListener("touchstart", function (e) {
      if (e.target.closest && e.target.closest(".tb-btn")) return;
      var t = e.touches[0];
      var d = dragStart(t.clientX, t.clientY); if (!d) return;
      function mv(ev) {
        var tt2 = ev.touches[0];
        win.style.left = Math.max(0, tt2.clientX - d.dx) + "px";
        win.style.top = Math.max(0, tt2.clientY - d.dy) + "px";
        ev.preventDefault();
      }
      function up() { document.removeEventListener("touchmove", mv); document.removeEventListener("touchend", up); }
      document.addEventListener("touchmove", mv, { passive: false });
      document.addEventListener("touchend", up);
    }, { passive: true });
    return win;
  }
  function setTitle(win, t) {
    var tt = win.querySelector(".tb-title");
    if (tt) tt.textContent = t;
  }

  /* ---------- Notepad ---------- */
  function openText(pathLabel, title, text, footer) {
    var win = makeWindow("win-notepad", "", 520);
    setTitle(win, pathLabel + " — Notepad");
    var body = win.querySelector(".files-body");
    body.textContent = "";
    var menu = el("div", "files-menu", "File   Edit   Search   Help");
    var pre = el("pre", "files-notepad");
    pre.textContent = text;
    var status = el("div", "statusbar");
    status.appendChild(el("span", "", footer || (title + " — read-only")));
    body.appendChild(menu); body.appendChild(pre); body.appendChild(status);
    API.openWindow("win-notepad");
    pre.scrollTop = 0;
  }

  /* ---------- Image viewer ---------- */
  var zoom = 1;
  function openImage(node, pathLabel) {
    var win = makeWindow("win-image", "", 520);
    setTitle(win, pathLabel + " — Image Viewer");
    var body = win.querySelector(".files-body");
    body.textContent = "";
    zoom = 1;
    var bar = el("div", "files-toolbar");
    var imgWrap = el("div", "files-imgwrap");
    var img = document.createElement("img");
    img.className = "files-img";
    img.alt = node.name;
    img.src = node.src;
    imgWrap.appendChild(img);
    var status = el("div", "statusbar");
    var statusText = el("span", "", node.name + " · " + fmtSize(node.size));
    status.appendChild(statusText);
    function applyZoom() {
      img.style.width = (zoom * 100) + "%";
      img.style.maxWidth = zoom <= 1 ? "100%" : "none";
      statusText.textContent = node.name + " · " + fmtSize(node.size) +
        " · " + Math.round(zoom * 100) + "%";
    }
    [["−", function () { zoom = Math.max(0.25, zoom / 1.5); applyZoom(); }],
     ["+", function () { zoom = Math.min(6, zoom * 1.5); applyZoom(); }],
     ["Fit", function () { zoom = 1; applyZoom(); }],
     ["100%", function () { zoom = 2; applyZoom(); }]].forEach(function (b) {
      var btn = el("button", "win95-btn", b[0]);
      btn.type = "button";
      btn.addEventListener("click", b[1]);
      bar.appendChild(btn);
    });
    img.addEventListener("click", function () {
      zoom = zoom >= 3 ? 1 : zoom * 1.5; applyZoom();
    });
    body.appendChild(bar); body.appendChild(imgWrap); body.appendChild(status);
    API.openWindow("win-image");
    applyZoom();
  }

  /* ---------- Sounds (WebAudio) ---------- */
  var audioCtx = null;
  function tone(freq, t0, dur, type, gain) {
    var o = audioCtx.createOscillator(), g = audioCtx.createGain();
    o.type = type || "square"; o.frequency.value = freq;
    g.gain.setValueAtTime(gain || 0.08, t0);
    g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
    o.connect(g); g.connect(audioCtx.destination);
    o.start(t0); o.stop(t0 + dur);
  }
  function playTune(node) {
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
    } catch (e) { API.dlg(node.name, "No sound device. The State is silent."); return; }
    var t = audioCtx.currentTime + 0.05;
    if (node.tune === "ding") { tone(1318, t, 0.35, "sine", 0.12); }
    else if (node.tune === "bark") {
      [0, 0.18].forEach(function (off) {
        tone(392, t + off, 0.09, "square", 0.14);
        tone(294, t + off + 0.05, 0.1, "square", 0.14);
      });
    } else if (node.tune === "eclipse") {
      [220, 261.6, 329.6, 440, 329.6, 261.6].forEach(function (f, i) {
        tone(f, t + i * 0.32, 0.5, "triangle", 0.1);
      });
    } else { // founding fanfare
      [523.3, 659.3, 784, 1046.5].forEach(function (f, i) {
        tone(f, t + i * 0.16, 0.45, "square", 0.09);
      });
      tone(1046.5, t + 0.7, 0.9, "triangle", 0.12);
    }
    API.dlg(node.name, "♪ Playing " + node.name + " — Media Player, ModelNet State edition.");
  }

  /* ---------- open a file node ---------- */
  function openNode(node, pathSegs) {
    var label = "C:\\" + pathSegs.join("\\");
    if (node.kind === "dir") { navigate(pathSegs); return; }
    if (node.kind === "img") { openImage(node, label); return; }
    if (node.kind === "wav" || node.kind === "mid") { playTune(node); return; }
    if (node.kind === "bin") {
      if (node.name === "NIO.gif") { API.openWindow("win-nio"); return; }
      API.dlg(node.name, (node.date || "") + " — " + (node.note || "") +
        (node.from ? " (from " + node.from + ")" : "") + "\n\nCannot restore. It's over.");
      return;
    }
    if ((node.kind === "exe" || node.kind === "bat") && node.action) {
      node.action(); return;
    }
    if (node.lore1071) {
      openText(label, node.title,
        node.title.toUpperCase() + "\n" +
        "=".repeat(Math.min(60, node.title.length)) + "\n\n" +
        "1071 lore archive entry.\n\n" +
        "Path:    C:\\1071\\" + node.lore1071.replace(/\//g, "\\") + "\n" +
        "Date:    " + (node.date || "—") + "\n" +
        "Archive: 1071.trade (812 entries, $MD)\n\n" +
        "This shard is catalogued on the 1071 disk. The full text\n" +
        "lives in the archive:\n\n" +
        "  https://1071.trade/" + node.lore1071 + "\n\n" +
        "The dog keeps the hat. The crowd leaves, the bronze stays.\n",
        node.title + " · 1071 archive");
      return;
    }
    openText(label, node.name, node.text || "(empty file)");
  }

  /* ---------- Explorer ---------- */
  var current = ["MODELNET"];
  var backStack = [], fwdStack = [];
  var selected = null;

  function nodeAt(segs) {
    var node = root;
    for (var i = 0; i < segs.length; i++) {
      if (!node.children || !node.children[segs[i]]) return null;
      node = node.children[segs[i]];
    }
    return node;
  }
  function childrenOf(node) {
    return Object.keys(node.children || {}).map(function (k) { return node.children[k]; })
      .sort(function (a, b) {
        if ((a.kind === "dir") !== (b.kind === "dir")) return a.kind === "dir" ? -1 : 1;
        return a.name.toLowerCase() < b.name.toLowerCase() ? -1 : 1;
      });
  }
  function countDeep(node) {
    if (node.kind !== "dir") return 1;
    return Object.keys(node.children).reduce(function (s, k) {
      return s + countDeep(node.children[k]);
    }, 0);
  }

  var exp = {}; // dom refs
  function buildExplorer() {
    var win = $("win-explorer");
    if (!win) return false;
    setTitle(win, "Exploring — C:\\MODELNET");
    win.style.width = "640px";
    var body = win.querySelector(".window-body");
    body.textContent = "";
    body.className = "window-body files-body";

    var menu = el("div", "files-menu", "File   Edit   View   Tools   Help");
    var bar = el("div", "files-toolbar");
    exp.back = el("button", "win95-btn", "◀ Back");
    exp.fwd = el("button", "win95-btn", "Forward ▶");
    exp.up = el("button", "win95-btn", "▲ Up");
    [exp.back, exp.fwd, exp.up].forEach(function (b) { b.type = "button"; bar.appendChild(b); });
    exp.addr = document.createElement("input");
    exp.addr.className = "files-address";
    exp.addr.setAttribute("aria-label", "Address");
    bar.appendChild(exp.addr);
    exp.search = document.createElement("input");
    exp.search.className = "files-search";
    exp.search.placeholder = "Search files…";
    exp.search.setAttribute("aria-label", "Search files");
    bar.appendChild(exp.search);

    var split = el("div", "files-split");
    exp.tree = el("div", "files-tree");
    var right = el("div", "files-right");
    var head = el("div", "files-head");
    ["Name", "Size", "Type", "Modified"].forEach(function (h, i) {
      head.appendChild(el("span", "files-col files-col-" + i, h));
    });
    exp.list = el("div", "files-list");
    right.appendChild(head); right.appendChild(exp.list);
    split.appendChild(exp.tree); split.appendChild(right);

    var status = el("div", "statusbar");
    exp.status = el("span", "");
    exp.statusRight = el("span", "status-right", "");
    status.appendChild(exp.status); status.appendChild(exp.statusRight);

    body.appendChild(menu); body.appendChild(bar);
    body.appendChild(split); body.appendChild(status);

    exp.back.addEventListener("click", function () {
      if (!backStack.length) return;
      fwdStack.push(current.slice());
      current = backStack.pop(); render();
    });
    exp.fwd.addEventListener("click", function () {
      if (!fwdStack.length) return;
      backStack.push(current.slice());
      current = fwdStack.pop(); render();
    });
    exp.up.addEventListener("click", function () {
      if (current.length) navigate(current.slice(0, -1));
    });
    exp.addr.addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      var v = exp.addr.value.replace(/^C:\\?/i, "").replace(/\\/g, "/");
      var segs = v.split("/").filter(Boolean).map(function (s) {
        var node = nodeAt(current.slice(0, 0).concat([])); // placeholder
        return s;
      });
      // case-insensitive resolve
      var node = root, resolved = [];
      for (var i = 0; i < segs.length; i++) {
        var hit = Object.keys(node.children || {}).filter(function (k) {
          return k.toLowerCase() === segs[i].toLowerCase();
        })[0];
        if (!hit) { API.dlg("Explorer", "Cannot find '" + exp.addr.value + "'. Check the path and try again."); render(); return; }
        resolved.push(hit); node = node.children[hit];
      }
      if (node.kind === "dir") navigate(resolved);
      else openNode(node, resolved);
    });
    exp.search.addEventListener("input", function () {
      var q = exp.search.value.trim().toLowerCase();
      if (!q) { render(); return; }
      renderSearch(q);
    });
    renderTree();
    render();
    return true;
  }

  function renderTree() {
    exp.tree.textContent = "";
    function addNode(node, segs, depth) {
      var row = el("button", "files-tree-row");
      row.type = "button";
      row.style.paddingLeft = (6 + depth * 14) + "px";
      row.textContent = (node.kind === "dir" ? "📁 " : "📄 ") + node.name;
      if (segs.join("/") === current.join("/")) row.classList.add("selected");
      row.dataset.path = segs.join("/");
      row.addEventListener("click", function () {
        if (node.kind === "dir") navigate(segs);
        else openNode(node, segs);
      });
      exp.tree.appendChild(row);
      if (node.kind === "dir" && depth < 2) {
        childrenOf(node).filter(function (c) { return c.kind === "dir"; })
          .forEach(function (c) { addNode(c, segs.concat(c.name), depth + 1); });
      }
    }
    var cRow = el("button", "files-tree-row", "💾 (C:)");
    cRow.type = "button";
    cRow.addEventListener("click", function () { navigate([]); });
    exp.tree.appendChild(cRow);
    childrenOf(root).forEach(function (c) { addNode(c, [c.name], 1); });
  }

  function rowFor(node, segs) {
    var row = el("button", "files-row");
    row.type = "button";
    row.dataset.name = node.name;
    var nm = el("span", "files-col files-col-0");
    nm.appendChild(el("span", "files-icon", ICONS[node.kind] || "📄"));
    nm.appendChild(el("span", "files-name", node.name));
    row.appendChild(nm);
    row.appendChild(el("span", "files-col files-col-1",
      node.kind === "dir" ? "" : fmtSize(node.size)));
    row.appendChild(el("span", "files-col files-col-2", TYPES[node.kind] || ""));
    row.appendChild(el("span", "files-col files-col-3", node.date || ""));
    row.addEventListener("click", function () {
      if (selected) selected.classList.remove("selected");
      selected = row; row.classList.add("selected");
      exp.statusRight.textContent = node.name +
        (node.kind === "dir" ? "" : " · " + fmtSize(node.size));
      // single-click opens (mobile contract), folders navigate
      openNode(node, segs);
    });
    return row;
  }

  function render() {
    var node = nodeAt(current) || root;
    exp.addr.value = "C:\\" + current.join("\\");
    exp.back.disabled = !backStack.length;
    exp.fwd.disabled = !fwdStack.length;
    exp.up.disabled = !current.length;
    exp.list.textContent = "";
    selected = null;
    var kids = childrenOf(node);
    if (!current.length) {
      // drive root: show the three top folders with counts
      kids.forEach(function (c) { exp.list.appendChild(rowFor(c, [c.name])); });
    } else {
      kids.forEach(function (c) { exp.list.appendChild(rowFor(c, current.concat(c.name))); });
    }
    if (!kids.length) {
      exp.list.appendChild(el("div", "files-empty", "This folder is empty."));
    }
    var total = countDeep(root);
    exp.status.textContent = kids.length + " object(s)";
    exp.statusRight.textContent = total + " files on disk · ModelNet State";
    setTitle($("win-explorer"),
      "Exploring — C:\\" + current.join("\\"));
    renderTree();
  }

  function renderSearch(q) {
    exp.list.textContent = "";
    var hits = [];
    (function walk(node, segs) {
      if (hits.length >= 100) return;
      childrenOf(node).forEach(function (c) {
        if (c.name.toLowerCase().indexOf(q) !== -1) hits.push([c, segs.concat(c.name)]);
        if (c.kind === "dir") walk(c, segs.concat(c.name));
      });
    })(root, []);
    hits.forEach(function (h) { exp.list.appendChild(rowFor(h[0], h[1])); });
    exp.status.textContent = hits.length + " result(s) for \"" + q + "\"";
  }

  function navigate(segs) {
    backStack.push(current.slice());
    fwdStack = [];
    current = segs.slice();
    if (exp.search) exp.search.value = "";
    render();
  }

  /* ---------- public API + boot ---------- */
  window.ModelNetFiles = {
    open: function (path) {
      var segs = String(path).replace(/^C:\\?/i, "").replace(/\\/g, "/")
        .split("/").filter(Boolean);
      var node = nodeAt(segs);
      if (node) openNode(node, segs);
    },
    explore: function (path) {
      API.openWindow("win-explorer");
      if (path) {
        var segs = String(path).replace(/^C:\\?/i, "").replace(/\\/g, "/")
          .split("/").filter(Boolean);
        if (nodeAt(segs)) navigate(segs);
      }
    },
    count: function () { return countDeep(root); }
  };

  function boot() {
    if (!buildExplorer()) return;
    // deep link ?open=disk handled by pwa.js opening win-explorer;
    // default view is C:\MODELNET (real directory, not hot links)
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else { boot(); }
})();
