/* shell95.js — ModelNet95 shell canon (Lane C). See UX95_AUDIT.md.
 * Start menu completion, Run/Find/Help, Alt-Tab, keyboard shell,
 * shutdown/restart/logoff/standby, BSOD, Ctrl+Alt+Del, tray, shade/snap,
 * minimize ghost, boot splash, tooltips, hourglass.
 * Lane B (Control Panel/sounds) is called only if present, guarded if absent.
 * Zero dependencies. Injects its own style. */
(function () {
  "use strict";
  var API = window.ModelNet95;
  if (!API) return;
  var CFG = window.MODELNET_CONFIG || {};
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function ding(type) {
    try { if (typeof API.ding === "function") API.ding(type); } catch (e) { /* silent */ }
  }
  function openCP(tab) {
    if (typeof API.openControlPanel === "function") { API.openControlPanel(tab); return true; }
    API.dlg("Control Panel",
      "Control Panel is still being installed. Check back in two weeks. (The rest of the shell works fine.)");
    return false;
  }
  var reducedMotion = !!(window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  /* ================= style ================= */
  var css = [
    ".window.maximized{height:100%!important}",
    ".window.sh95-shaded{height:auto!important}",
    ".window.sh95-shaded .window-body,.window.sh95-shaded .statusbar{display:none!important}",
    ".window.sh95-snapped .window-body{max-height:none}",
    "@media (max-width:700px){.sh95-win{left:76px!important;top:4px!important;right:4px!important;width:auto!important;max-width:calc(100vw - 80px)!important}}",
    ".sh95-subwrap{position:relative}",
    ".sh95-subwrap>.sm-item{width:100%}",
    ".sh95-flyout{position:absolute;left:100%;top:0;min-width:210px;background:var(--gray);padding:2px;z-index:10002;border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black);box-shadow:2px 2px 0 rgba(0,0,0,.35)}",
    ".sh95-flyout .sm-item{width:100%}",
    ".sh95-arrow{float:right;margin-left:18px}",
    "@media (max-width:700px),(max-height:560px){.sh95-flyout{position:static;min-width:0;margin:0 0 2px 14px;box-shadow:none;border-top:1px solid var(--gray-dark);border-left:1px solid var(--gray-dark)}#start-menu{max-height:calc(100vh - 34px)}.sm-items{overflow-y:auto}}",
    ".sh95-tray{background:none;border:none;cursor:pointer;font-size:13px;line-height:1;padding:2px 1px;color:var(--purple)}",
    ".sh95-tray:hover{background:#dfdfdf}",
    "@media (max-width:700px){.sh95-tray{font-size:12px;padding:2px 0}}",
    "#sh95-tip{position:fixed;z-index:30000;background:#ffffe1;border:1px solid #000;padding:2px 6px;font-size:11px;pointer-events:none;max-width:260px;box-shadow:2px 2px 0 rgba(0,0,0,.3)}",
    ".sh95-ghost{position:fixed;z-index:25000;pointer-events:none;border:2px solid #fff;outline:1px dotted #000;background:rgba(255,255,255,.08)}",
    "body.sh95-wait,body.sh95-wait *{cursor:wait!important}",
    ".sh95-list{background:#fff;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white);overflow:auto}",
    ".sh95-row{display:block;width:100%;text-align:left;background:none;border:none;font-family:var(--font);font-size:11px;padding:3px 6px;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    ".sh95-row:hover{background:var(--purple);color:#fff}",
    ".sh95-row.sel{background:var(--purple);color:#fff}",
    ".sh95-btnrow{display:flex;gap:6px;justify-content:center;padding:6px 0 2px;flex-wrap:wrap}",
    ".sh95-field{display:flex;align-items:center;gap:6px;margin:6px 0}",
    ".sh95-field label{flex:none}",
    ".sh95-field input{flex:1;min-width:0}",
    ".sh95-radio{display:flex;align-items:center;gap:6px;padding:3px 2px;cursor:pointer}",
    ".sh95-help{display:flex;gap:6px;min-height:260px}",
    ".sh95-help-tree{flex:0 0 150px}",
    ".sh95-help-body{flex:1;background:#fff;padding:8px;overflow:auto;user-select:text;line-height:1.45;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    ".sh95-help-body h3{margin-bottom:6px;color:var(--purple)}",
    ".sh95-help-body p{margin-bottom:6px}",
    ".sh95-help-body ul{margin:0 0 6px 16px}",
    "@media (max-width:700px){.sh95-help{flex-direction:column}.sh95-help-tree{flex:none;max-height:120px}}",
    "#sh95-alttab{position:fixed;left:50%;top:42%;transform:translate(-50%,-50%);z-index:26000;background:var(--gray);padding:10px;border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black);box-shadow:3px 3px 0 rgba(0,0,0,.4);max-width:92vw}",
    ".sh95-at-row{display:flex;gap:6px;flex-wrap:wrap;justify-content:center}",
    ".sh95-at-item{width:76px;text-align:center;padding:6px 2px;font-size:10px;cursor:pointer}",
    ".sh95-at-item .g{font-size:26px;line-height:1.15}",
    ".sh95-at-item.sel{outline:1px dotted #000;background:#dfdfdf}",
    ".sh95-at-title{text-align:center;font-weight:bold;margin-top:8px;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
    "#sh95-screen{position:fixed;inset:0;z-index:40000;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:24px}",
    "#sh95-screen.boot{background:linear-gradient(180deg,#1a0533,#2a0850 55%,#0a0018);color:#fff;pointer-events:none}",
    "#sh95-screen.wait,#sh95-screen.safe{background:#000;color:#ff8000;font-family:'Courier New',monospace}",
    "#sh95-screen.standby{background:#000;color:#333}",
    "#sh95-screen.bsod{background:#0000aa;color:#fff;font-family:'Courier New',monospace;align-items:flex-start;text-align:left;justify-content:flex-start;padding:8vh 10vw;font-size:14px;line-height:1.55;white-space:pre-wrap;user-select:text}",
    ".sh95-logo{font-size:44px;font-weight:bold;letter-spacing:1px}",
    ".sh95-logo span{color:#c88aff;font-weight:normal}",
    ".sh95-bootbar{width:min(320px,80vw);height:16px;margin:22px auto 10px;background:#000;border:2px solid #c0c0c0;padding:2px}",
    ".sh95-bootfill{height:100%;width:0;background:repeating-linear-gradient(90deg,#8a2be2 0 12px,transparent 12px 15px)}",
    ".sh95-screen-big{font-size:clamp(18px,4.5vw,30px);font-weight:bold}",
    ".sh95-screen-hint{margin-top:26px;font-size:12px;opacity:.75}"
  ].join("\n");
  var style = el("style"); style.textContent = css; document.head.appendChild(style);

  /* ================= window factory (shell-owned windows) ================= */
  var desktop = $("desktop") || document.body;
  function makeWindow(id, title, bodyHTML, opts) {
    opts = opts || {};
    var win = el("div", "window sh95-win dragged" + (opts.dialog ? " win-dialog" : ""));
    win.id = id; win.hidden = true;
    win.style.left = (opts.left || 190) + "px";
    win.style.top = (opts.top || 90) + "px";
    win.style.width = (opts.width || 440) + "px";
    if (opts.dialog) win.style.zIndex = 9100;
    var tb = el("div", "titlebar");
    var tt = el("span", "tb-title", title);
    var btns = el("span", "tb-btns");
    function tbBtn(cls, label, glyph, fn) {
      var b = el("button", "tb-btn " + cls, glyph); b.title = label;
      b.addEventListener("click", function (e) { e.stopPropagation(); fn(); });
      btns.appendChild(b); return b;
    }
    if (!opts.dialog) {
      tbBtn("tb-min", "Minimize", "_", function () { API.minimizeWindow(win); });
      tbBtn("tb-max", "Maximize", "▢", function () { API.toggleMaximize(win); });
    }
    tbBtn("tb-close", "Close", "✕", function () { API.closeWindow(win); });
    tb.appendChild(tt); tb.appendChild(btns);
    var body = el("div", "window-body"); body.innerHTML = bodyHTML;
    win.appendChild(tb); win.appendChild(body);
    win.addEventListener("mousedown", function () { API.focusWindow(win); });
    tb.addEventListener("dblclick", function (e) {
      if (e.target.closest && e.target.closest(".tb-btn")) return;
      if (!opts.dialog) API.toggleMaximize(win);
    });
    tb.addEventListener("mousedown", function (e) {
      if (e.button !== 0 || (e.target.closest && e.target.closest(".tb-btn"))) return;
      if (win.classList.contains("maximized")) return;
      e.preventDefault();
      var rect = win.getBoundingClientRect();
      win.style.width = rect.width + "px"; win.style.right = "auto";
      var dx = e.clientX - rect.left, dy = e.clientY - rect.top;
      function move(ev) {
        win.style.left = Math.min(Math.max(ev.clientX - dx, -rect.width + 60), window.innerWidth - 60) + "px";
        win.style.top = Math.min(Math.max(ev.clientY - dy, 0), window.innerHeight - 60) + "px";
      }
      function up() {
        document.removeEventListener("mousemove", move);
        document.removeEventListener("mouseup", up);
      }
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
    });
    desktop.appendChild(win);
    return win;
  }
  function winTitle(win) {
    var t = win.querySelector(".tb-title");
    return t ? t.textContent.trim() : win.id;
  }
  var GLYPHS = {
    "win-manifesto": "📄", "win-auction": "💰", "win-leaderboard": "⭐",
    "win-treasury": "🏦", "win-addresses": "🔑", "win-constitution": "⚖",
    "win-game": "🕯", "win-shard": "💎", "win-explorer": "📁",
    "win-trash": "🗑", "win-file": "📄", "win-nio": "🖼",
    "win-find": "🔍", "win-help": "❓", "win-run": "▶", "win-dialog": "⚠",
    "win-dex": "⇄"
  };
  function glyphFor(win) { return GLYPHS[win.id] || "▦"; }
  function openWindows(includeDialogs) {
    return Array.prototype.slice.call(document.querySelectorAll(".window"))
      .filter(function (w) {
        if (w.hidden && !w.dataset.minimized) return false;
        if (!includeDialogs && w.classList.contains("win-dialog")) return false;
        return true;
      })
      .sort(function (a, b) {
        return (parseInt(b.style.zIndex, 10) || 0) - (parseInt(a.style.zIndex, 10) || 0);
      });
  }
  function focusedWindow() {
    var f = document.querySelector(".window.focused:not([hidden])");
    return f || openWindows(true).filter(function (w) { return !w.hidden; })[0] || null;
  }
  function hourglass() {
    document.body.classList.add("sh95-wait");
    setTimeout(function () { document.body.classList.remove("sh95-wait"); }, 320);
  }

  /* ================= tooltip ================= */
  var tip = el("div"); tip.id = "sh95-tip"; tip.hidden = true;
  document.body.appendChild(tip);
  var tipTimer = null;
  function showTip(x, y, text) {
    tip.textContent = text; tip.hidden = false;
    tip.style.left = Math.min(x + 12, Math.max(4, window.innerWidth - 270)) + "px";
    tip.style.top = Math.max(4, y - 34) + "px";
  }
  function hideTip() { tip.hidden = true; if (tipTimer) { clearTimeout(tipTimer); tipTimer = null; } }
  function attachTip(elm, textFn) {
    elm.removeAttribute("title");
    elm.addEventListener("mouseenter", function (e) {
      tipTimer = setTimeout(function () { showTip(e.clientX, e.clientY, textFn()); }, 550);
    });
    elm.addEventListener("mouseleave", hideTip);
    elm.addEventListener("mousedown", hideTip);
    var press = null;
    elm.addEventListener("touchstart", function (e) {
      var t = e.touches[0];
      press = setTimeout(function () { showTip(t.clientX, t.clientY, textFn()); }, 500);
    }, { passive: true });
    elm.addEventListener("touchend", function () {
      if (press) clearTimeout(press);
      setTimeout(hideTip, 1400);
    }, { passive: true });
  }

  /* ================= full-screen sequences ================= */
  var screen = el("div"); screen.id = "sh95-screen"; screen.hidden = true;
  document.body.appendChild(screen);
  var screenMode = null;      // boot | wait | safe | standby | bsod
  var screenTimer = null;
  function clearScreen() {
    screen.hidden = true; screenMode = null; screen.className = "";
    if (screenTimer) { clearTimeout(screenTimer); screenTimer = null; }
  }
  function showScreen(mode, html) {
    if (screenTimer) { clearTimeout(screenTimer); screenTimer = null; }
    screenMode = mode; screen.className = mode; screen.innerHTML = html;
    screen.hidden = false;
  }
  function bootSplash(ms) {
    showScreen("boot",
      '<div class="sh95-logo">ModelNet<span>95</span></div>' +
      '<div style="margin-top:6px;letter-spacing:2px;font-size:11px">THE FIRST COORDINATED VIRTUAL EVM NATION STATE</div>' +
      '<div class="sh95-bootbar"><div class="sh95-bootfill" id="sh95-bootfill"></div></div>' +
      '<div>Starting ModelNet95...</div>');
    var fill = $("sh95-bootfill");
    if (fill && fill.animate && !reducedMotion) {
      fill.animate([{ width: "0%" }, { width: "100%" }],
        { duration: ms || 1000, easing: "steps(14)", fill: "forwards" });
    } else if (fill) { fill.style.width = "100%"; }
    screenTimer = setTimeout(clearScreen, ms || 1000);
  }
  function bsod() {
    ding("error");
    showScreen("bsod",
      "A problem has been detected and ModelNet95 has been shut down to prevent\n" +
      "damage to your conviction.\n\n" +
      "MODELNET_STATE_EXCEPTION\n\n" +
      "If this is the first time you've seen this screen, congratulations: you\n" +
      "found the easter egg. Nothing is lost. Your seats, your shard, and your\n" +
      "dignity are exactly where you left them.\n\n" +
      "Technical information:\n\n" +
      "*** STOP: 0x00001071 (0x00000095, 0x0000MNST, 0xTWO_WEEKS, 0x00000000)\n\n" +
      "Press any key to continue _");
  }
  function shutdownSequence() {
    showScreen("wait",
      '<div class="sh95-screen-big">Please wait while your computer shuts down.</div>');
    screenTimer = setTimeout(function () {
      showScreen("safe",
        '<div class="sh95-screen-big">It\'s now safe to turn off<br>your ModelNet.</div>' +
        '<div class="sh95-screen-hint">click, tap, or press any key to start again</div>');
    }, 1000);
  }
  function standbyScreen() {
    showScreen("standby",
      '<div style="font-size:12px">ModelNet95 is standing by.<br>tap or press any key to wake.</div>');
  }
  // screen input: boot dismisses and lets the input through; the rest swallow it
  document.addEventListener("pointerdown", function (e) {
    if (!screenMode) return;
    if (screenMode === "boot") { clearScreen(); return; }
    if (screenMode === "wait") return;
    e.preventDefault(); e.stopPropagation();
    if (screenMode === "safe") bootSplash(1000);
    else clearScreen(); // standby, bsod
  }, true);
  function screenKey(e) {
    if (!screenMode) return false;
    if (screenMode === "boot") { clearScreen(); return false; }
    if (screenMode === "wait") return true;
    if (screenMode === "safe") bootSplash(1000);
    else clearScreen();
    return true;
  }

  /* ================= login + security dialogs ================= */
  var loginWin = makeWindow("win-login", "Welcome to ModelNet95",
    '<div class="dlg-body"><span class="dlg-icon">🔑</span>' +
    '<span>Type a user name and password to log on to ModelNet95.<br>' +
    '<span class="hint">Any password works. No password also works. This is a nation state, not a bank vault — your wallet is the vault.</span></span></div>' +
    '<div class="sh95-field"><label for="sh95-login-user">User name:</label>' +
    '<input id="sh95-login-user" class="win-input" value="Wolf" autocomplete="off"></div>' +
    '<div class="sh95-field"><label for="sh95-login-pass">Password:</label>' +
    '<input id="sh95-login-pass" class="win-input" type="password" autocomplete="off"></div>' +
    '<div class="sh95-btnrow"><button class="win95-btn win95-btn-primary" id="sh95-login-ok">OK</button>' +
    '<button class="win95-btn" id="sh95-login-cancel">Cancel</button></div>',
    { dialog: true, width: 400, left: 240, top: 170 });
  function openLogin() {
    API.openWindow("win-login");
    var p = $("sh95-login-pass"); if (p) { p.value = ""; p.focus(); }
  }
  $("sh95-login-ok").addEventListener("click", function () {
    API.closeWindow(loginWin); ding("startup"); hourglass();
  });
  $("sh95-login-cancel").addEventListener("click", function () { API.closeWindow(loginWin); });
  $("sh95-login-pass").addEventListener("keydown", function (e) {
    if (e.key === "Enter") $("sh95-login-ok").click();
  });

  var secWin = makeWindow("win-security", "Close Program",
    '<p style="margin-bottom:6px">Select a program, then click End Task.<br>' +
    '<span class="hint">Pressing Ctrl+Alt+Del again will restart your computer. (It will not. It does something bluer.)</span></p>' +
    '<div class="sh95-list" id="sh95-sec-list" style="max-height:180px"></div>' +
    '<div class="sh95-btnrow"><button class="win95-btn" id="sh95-sec-end">End Task</button>' +
    '<button class="win95-btn" id="sh95-sec-shutdown">Shut Down...</button>' +
    '<button class="win95-btn win95-btn-primary" id="sh95-sec-cancel">Cancel</button></div>',
    { dialog: true, width: 400, left: 240, top: 150 });
  var secSelected = null;
  function refreshSecurity() {
    var list = $("sh95-sec-list"); list.innerHTML = ""; secSelected = null;
    var wins = openWindows(false);
    if (!wins.length) {
      list.appendChild(el("div", "sh95-row", "(no programs running — the desktop abides)"));
      return;
    }
    wins.forEach(function (w, i) {
      var r = el("button", "sh95-row" + (i === 0 ? " sel" : ""),
        glyphFor(w) + "  " + winTitle(w) + (w.hidden ? "  (minimized)" : ""));
      if (i === 0) secSelected = w;
      r.addEventListener("click", function () {
        list.querySelectorAll(".sh95-row").forEach(function (x) { x.classList.remove("sel"); });
        r.classList.add("sel"); secSelected = w;
      });
      r.addEventListener("dblclick", function () { secSelected = w; $("sh95-sec-end").click(); });
      list.appendChild(r);
    });
  }
  function openSecurity() { refreshSecurity(); API.openWindow("win-security"); }
  $("sh95-sec-end").addEventListener("click", function () {
    if (secSelected) { API.closeWindow(secSelected); ding("click"); }
    refreshSecurity();
  });
  $("sh95-sec-shutdown").addEventListener("click", function () {
    API.closeWindow(secWin); openShutdown();
  });
  $("sh95-sec-cancel").addEventListener("click", function () { API.closeWindow(secWin); });

  /* ================= shutdown dialog ================= */
  var shutWin = makeWindow("win-shutdown", "Shut Down ModelNet95",
    '<div class="dlg-body"><span class="dlg-icon">⏻</span>' +
    '<span>What do you want the computer to do?</span></div>' +
    ["shutdown|Shut down the computer?", "restart|Restart the computer?",
     "logoff|Close all programs and log on as a different user?",
     "standby|Stand by?"].map(function (s, i) {
      var p = s.split("|");
      return '<label class="sh95-radio"><input type="radio" name="sh95-shut" value="' +
        p[0] + '"' + (i === 0 ? " checked" : "") + "> " + p[1] + "</label>";
    }).join("") +
    '<div class="sh95-btnrow"><button class="win95-btn win95-btn-primary" id="sh95-shut-ok">OK</button>' +
    '<button class="win95-btn" id="sh95-shut-cancel">Cancel</button></div>',
    { dialog: true, width: 380, left: 250, top: 180 });
  function openShutdown() { API.toggleStartMenu(false); API.openWindow("win-shutdown"); }
  $("sh95-shut-cancel").addEventListener("click", function () { API.closeWindow(shutWin); });
  $("sh95-shut-ok").addEventListener("click", function () {
    var v = (document.querySelector('input[name="sh95-shut"]:checked') || {}).value || "shutdown";
    API.closeWindow(shutWin);
    if (v === "shutdown") shutdownSequence();
    else if (v === "restart") { ding("startup"); bootSplash(1100); }
    else if (v === "logoff") openLogin();
    else standbyScreen();
  });

  /* ================= Run dialog ================= */
  var runWin = makeWindow("win-run", "Run",
    '<div class="dlg-body"><span class="dlg-icon">▶</span>' +
    '<span>Type the name of a program, folder, or document, and ModelNet95 will open it for you.</span></div>' +
    '<div class="sh95-field" style="position:relative"><label for="sh95-run-input">Open:</label>' +
    '<input id="sh95-run-input" class="win-input" autocomplete="off" spellcheck="false">' +
    '<button class="win95-btn" id="sh95-run-hist-btn" title="History" style="padding:2px 7px">▾</button>' +
    '<div class="sh95-list" id="sh95-run-hist" hidden style="position:absolute;left:44px;right:34px;top:100%;z-index:5;max-height:150px"></div></div>' +
    '<div class="sh95-btnrow"><button class="win95-btn win95-btn-primary" id="sh95-run-ok">OK</button>' +
    '<button class="win95-btn" id="sh95-run-cancel">Cancel</button>' +
    '<button class="win95-btn" disabled title="There is nowhere to browse. Everything is already here.">Browse...</button></div>',
    { dialog: true, width: 400, left: 230, top: 200 });
  var RUN_MAP = {
    auction: "win-auction", seats: "win-auction", treasury: "win-treasury",
    cellar: "win-game", game: "win-game", explorer: "win-explorer", disk: "win-explorer",
    notepad: "win-manifesto", founding: "win-manifesto", manifesto: "win-manifesto",
    wanted: "win-leaderboard", leaderboard: "win-leaderboard",
    addresses: "win-addresses", constitution: "win-constitution",
    shard: "win-shard", "1071": "win-shard", trash: "win-trash", recycle: "win-trash",
    dex: "win-dex", exchange: "win-dex", trade: "win-dex", swap: "win-dex",
    mnst: "win-dex",
    find: "win-find", help: "win-help", run: "win-run"
  };
  function runHistory() {
    try { return JSON.parse(localStorage.getItem("mn95-run-history") || "[]"); }
    catch (e) { return []; }
  }
  function pushHistory(cmd) {
    var h = runHistory().filter(function (x) { return x !== cmd; });
    h.unshift(cmd); h = h.slice(0, 12);
    try { localStorage.setItem("mn95-run-history", JSON.stringify(h)); } catch (e) { /* private mode */ }
  }
  function openRun() {
    API.toggleStartMenu(false); API.openWindow("win-run");
    var inp = $("sh95-run-input"); inp.select(); inp.focus();
  }
  function execRun(raw) {
    var cmd = (raw || "").trim();
    if (!cmd) return;
    pushHistory(cmd);
    var key = cmd.toLowerCase().replace(/\.exe$/, "");
    API.closeWindow(runWin);
    if (RUN_MAP[key]) { hourglass(); API.openWindow(RUN_MAP[key]); return; }
    if (key === "control" || key === "control panel") { openCP(); return; }
    if (key === "display" || key === "mouse" || key === "sounds" ||
        key === "datetime" || key === "system") { openCP(key); return; }
    if (key === "two weeks") { API.dlg("ModelNet95", "two weeks, absolutely."); return; }
    if (key === "bsod") { bsod(); return; }
    if (key === "solitaire" || key === "winmine" || key === "minesweeper") {
      API.dlg("Solitaire",
        "Solitaire is not installed. The CELLAR OF THE 1071 is. It has a snail. Play that instead.");
      return;
    }
    if (key === "winver" || key === "about") {
      API.dlg("About ModelNet95",
        "ModelNet95 — the first coordinated virtual EVM nation state.\n" +
        "1,071 seats. 5 a day. Launches December 25, 2026.\n" +
        "Pre-launch: nothing is for sale and anything trading is fake.");
      return;
    }
    if (key === "shutdown") { openShutdown(); return; }
    ding("error");
    API.dlg("Run",
      "Cannot find the file '" + cmd + "' (or one of its components). " +
      "Make sure the path and filename are correct and that all required libraries are available.\n\n" +
      "Try: auction, dex, treasury, cellar, explorer, control, notepad, wanted, addresses, constitution, shard, trash, help.");
  }
  $("sh95-run-ok").addEventListener("click", function () { execRun($("sh95-run-input").value); });
  $("sh95-run-cancel").addEventListener("click", function () { API.closeWindow(runWin); });
  $("sh95-run-input").addEventListener("keydown", function (e) {
    if (e.key === "Enter") execRun(e.target.value);
  });
  $("sh95-run-hist-btn").addEventListener("click", function () {
    var box = $("sh95-run-hist");
    if (!box.hidden) { box.hidden = true; return; }
    box.innerHTML = "";
    var h = runHistory();
    if (!h.length) box.appendChild(el("div", "sh95-row", "(no history yet)"));
    h.forEach(function (cmd) {
      var r = el("button", "sh95-row", cmd);
      r.addEventListener("click", function () {
        $("sh95-run-input").value = cmd; box.hidden = true; $("sh95-run-input").focus();
      });
      box.appendChild(r);
    });
    box.hidden = false;
  });

  /* ================= Find window ================= */
  var findWin = makeWindow("win-find", "Find: All Files",
    '<div class="sh95-field"><label for="sh95-find-input">Named:</label>' +
    '<input id="sh95-find-input" class="win-input" autocomplete="off" spellcheck="false" placeholder="window or 1071 file...">' +
    '<button class="win95-btn win95-btn-primary" id="sh95-find-go">Find Now</button></div>' +
    '<div class="sh95-list" id="sh95-find-results" style="height:240px"></div>' +
    '<div class="statusbar" style="margin-top:4px"><span id="sh95-find-status">Type a name, or Find Now to list everything.</span></div>',
    { width: 520, left: 170, top: 70 });
  function runFind() {
    var q = $("sh95-find-input").value.trim().toLowerCase();
    var box = $("sh95-find-results"); box.innerHTML = "";
    var count = 0;
    Array.prototype.slice.call(document.querySelectorAll(".window"))
      .filter(function (w) { return !w.classList.contains("win-dialog"); })
      .forEach(function (w) {
        var t = winTitle(w);
        if (q && t.toLowerCase().indexOf(q) < 0 && w.id.indexOf(q) < 0) return;
        count++;
        var r = el("button", "sh95-row", glyphFor(w) + "  " + t + "   —   window");
        r.addEventListener("click", function () { hourglass(); API.openWindow(w.id); });
        box.appendChild(r);
      });
    var fs = window.MODELNET_FS1071;
    if (fs && fs.entries) {
      var shown = 0;
      for (var i = 0; i < fs.entries.length && shown < 60; i++) {
        var path = fs.entries[i][0];
        if (q && path.toLowerCase().indexOf(q) < 0) continue;
        shown++; count++;
        (function (p) {
          var r = el("button", "sh95-row", "📄  C:\\1071\\" + p.replace(/\//g, "\\"));
          r.title = p;
          r.addEventListener("click", function () {
            hourglass(); API.openWindow("win-explorer");
            var s = $("exp-search");
            if (s) {
              s.value = p.split("/").pop();
              s.dispatchEvent(new Event("input", { bubbles: true }));
            }
          });
          box.appendChild(r);
        })(path);
      }
      if (shown === 60) box.appendChild(el("div", "sh95-row", "… first 60 files shown — keep typing to narrow it down"));
    }
    $("sh95-find-status").textContent = count
      ? count + " item(s) found. Click one to open it."
      : "No items found. The shard keeps its secrets.";
  }
  function openFind() {
    API.toggleStartMenu(false); API.openWindow("win-find"); runFind();
    $("sh95-find-input").focus();
  }
  $("sh95-find-go").addEventListener("click", runFind);
  $("sh95-find-input").addEventListener("input", runFind);
  $("sh95-find-input").addEventListener("keydown", function (e) {
    if (e.key === "Enter") runFind();
  });

  /* ================= Help window ================= */
  var auc = CFG.auction || {}, spon = CFG.sponsorship || {};
  var HELP = [
    ["Getting Started",
      "<h3>Getting Started</h3>" +
      "<p>ModelNet is a permissionless, ETH-native network for distributing AI models peer to peer — presented, correctly, as a 1995 desktop.</p>" +
      "<p><b>Before anything else:</b> ModelNet launches <b>December 25, 2026</b>. Until then nothing is for sale, no contract is deployed, and anything trading under this name is fake. The only canonical addresses will be published in the Canonical Addresses window and the canonical repo.</p>" +
      "<ul><li>Single-click an icon to open its window.</li>" +
      "<li>Drag titlebars to move windows; drag to a screen edge to snap.</li>" +
      "<li>The Start menu holds Programs, Settings, Find, Help, Run, and Shut Down.</li>" +
      "<li>Alt-Tab switches windows. Ctrl+Esc opens Start. Alt+F4 closes.</li></ul>" +
      "<p>Start with FOUNDING.TXT, then the Constitution. Then, if you still want a seat, read the Seats topic all the way through.</p>"],
    ["Seats (MNST)",
      "<h3>Seats — the MNST auction</h3>" +
      "<p>There are <b>" + (auc.supply || 1071) + " seats</b>, total, forever. " +
      (auc.auctionInventory || 742) + " are sold through a VRGDA auction at a target pace of " +
      (auc.emissionPerDay || 5) + " seats per day around a target price of " +
      (auc.targetPriceEth || 0.222) + " ETH. Buy faster than schedule and the price rises; buy slower and it falls. Nobody can mint more.</p>" +
      "<p>A seat is transferable citizenship: forum gating now and a future host-pay multiplier when the audited Stage 1 seeding-pay stage ships. Pure staking earns zero in genesis: no fee share and no ETH distribution. It is not a promise of profit. Seats can lose value. Only spend ETH you can afford to watch go to zero.</p>" +
      "<p><b>Pre-launch, the auction window is a monitor and a mock.</b> The Buy button explains itself instead of taking money. When the auction is live, verify the contract address in Canonical Addresses before sending anything, and never grant a token approval to buy — buying takes ETH directly, no approval, ever.</p>"],
    ["Sponsoring a Model",
      "<h3>Sponsoring a model</h3>" +
      "<p>Sponsorship escrows ETH behind a model artifact — an escrowed bounty for future (Stage 1) replication — Stage 0 pays no providers yet. Terms: <b>" +
      (spon.lockDays || 111) + "-day lock</b>, <b>" + ((spon.feeBps || 300) / 100) +
      "% fee</b>, minimum <b>" + (spon.minEth || 0.005) + " ETH</b>.</p>" +
      "<p>Your ETH is locked for the full term. There is no early exit button, because there is no early exit. Sponsor only what you can leave untouched for " +
      (spon.lockDays || 111) + " days.</p>" +
      "<p>The MOST WANTED board shows delisted and at-risk models. Pre-launch rows carry zero escrow and are labeled as such; a row with real ETH behind it will say so on-chain, not just on this desktop.</p>"],
    ["Verifying Addresses",
      "<h3>Verifying addresses</h3>" +
      "<p>This is the whole security model, so it is short:</p>" +
      "<ul><li>Contract addresses come from <b>one place</b>: the Canonical Addresses window, which reads the same config as the canonical repo. If an address appears anywhere else first — a DM, a reply, a lookalike site — it is fake.</li>" +
      "<li>Pre-launch, every address is the zero address. Anything trading before December 25, 2026 is an impersonator.</li>" +
      "<li>Buying a seat or sponsoring never requires a token approval. Staking asks for one exact-amount approval. If a site asks for an unlimited approval, close the tab.</li>" +
      "<li>Check the chain: Ethereum mainnet (chain ID 1). A correct address on the wrong chain is still the wrong place to send money.</li></ul>" +
      "<p>When in doubt, do nothing. The auction runs for months; a scammer needs you to hurry.</p>"],
    ["Keyboard Shortcuts",
      "<h3>Keyboard shortcuts</h3><ul>" +
      "<li><b>Alt-Tab</b> — switch windows (hold Alt, tap Tab, release)</li>" +
      "<li><b>Ctrl+Esc</b> or <b>Win</b> — Start menu</li>" +
      "<li><b>Esc</b> — close menu or dialog</li>" +
      "<li><b>Alt+F4</b> — close the focused window</li>" +
      "<li><b>Ctrl+Alt+Del</b> — Close Program dialog</li>" +
      "<li><b>Alt+click / middle-click titlebar</b> — window shade</li>" +
      "<li><b>Double-click titlebar</b> — maximize / restore</li>" +
      "<li><b>Drag to top/left/right edge</b> — maximize / half-tile (desktop)</li>" +
      "<li><b>Run commands</b> — auction, treasury, cellar, explorer, control, display, mouse, notepad, wanted, addresses, constitution, shard, trash… and a few undocumented ones.</li></ul>"],
    ["About ModelNet95",
      "<h3>About ModelNet95</h3>" +
      "<p>The first coordinated virtual EVM nation state. Stage 0: seat auction, sponsorship escrow, leaderboard. Peer-to-peer replication is Stage 1: v0.6 prototype shipped Dec 17, NAT unmeasured, not a live paid mesh yet.</p>" +
      "<p>ETH-native — no proprietary gas token. Contracts are Huff-first, immutable after deployment, and published for anyone to checksum. The founder share is disclosed, vested, and decays on a hardcoded schedule; it can never be raised.</p>" +
      "<p>Two weeks.</p>"]
  ];
  var helpWin = makeWindow("win-help", "ModelNet95 Help",
    '<div class="sh95-help"><div class="sh95-list sh95-help-tree" id="sh95-help-tree"></div>' +
    '<div class="sh95-help-body" id="sh95-help-body"></div></div>',
    { width: 600, left: 140, top: 50 });
  (function buildHelp() {
    var tree = $("sh95-help-tree"), body = $("sh95-help-body");
    HELP.forEach(function (topic, i) {
      var r = el("button", "sh95-row" + (i === 0 ? " sel" : ""), "📖 " + topic[0]);
      r.addEventListener("click", function () {
        tree.querySelectorAll(".sh95-row").forEach(function (x) { x.classList.remove("sel"); });
        r.classList.add("sel"); body.innerHTML = topic[1]; body.scrollTop = 0;
      });
      tree.appendChild(r);
    });
    body.innerHTML = HELP[0][1];
  })();
  function openHelp() { API.toggleStartMenu(false); API.openWindow("win-help"); }

  /* ================= Start menu completion ================= */
  var PROGRAMS = [
    ["📄 FOUNDING.TXT", "win-manifesto"], ["💰 Seat Auction", "win-auction"],
    ["⇄ MNST DEX", "win-dex"],
    ["⭐ MOST WANTED", "win-leaderboard"], ["🏦 Treasury", "win-treasury"],
    ["🔑 Canonical Addresses", "win-addresses"], ["⚖ Constitution", "win-constitution"],
    ["🕯 CELLAR OF THE 1071", "win-game"], ["💎 1071", "win-shard"],
    ["📁 1071 Disk", "win-explorer"], ["🗑 Recycle Bin", "win-trash"],
    ["🔍 Find", "win-find"], ["❓ Help", "win-help"], ["▶ Run...", "win-run"]
  ];
  function smItem(label, fn) {
    var b = el("button", "sm-item", label);
    b.setAttribute("data-shell", "1");
    b.addEventListener("click", function () { fn(); });
    return b;
  }
  function smSubmenu(label, items) {
    var wrap = el("div", "sh95-subwrap");
    var btn = el("button", "sm-item");
    btn.setAttribute("data-shell", "1");
    btn.appendChild(document.createTextNode(label));
    btn.appendChild(el("span", "sh95-arrow", "▶"));
    var fly = el("div", "sh95-flyout"); fly.hidden = true;
    items.forEach(function (it) { fly.appendChild(it); });
    wrap.appendChild(btn); wrap.appendChild(fly);
    var hideTimer = null;
    function show() {
      document.querySelectorAll(".sh95-flyout").forEach(function (f) {
        if (f !== fly) f.hidden = true;
      });
      fly.hidden = false;
      // clamp flyout inside the viewport (Programs is tall)
      var r = wrap.getBoundingClientRect(), fh = fly.offsetHeight;
      var top = Math.min(0, window.innerHeight - 34 - (r.top + fh));
      if (r.top + top < 4) top = 4 - r.top;
      fly.style.top = top + "px";
    }
    var canHover = !!(window.matchMedia &&
      window.matchMedia("(hover: hover)").matches);
    wrap.addEventListener("mouseenter", function () {
      if (!canHover) return;
      if (hideTimer) clearTimeout(hideTimer);
      hideTimer = setTimeout(show, 180);
    });
    wrap.addEventListener("mouseleave", function () {
      if (!canHover) return;
      if (hideTimer) clearTimeout(hideTimer);
      hideTimer = setTimeout(function () { fly.hidden = true; }, 250);
    });
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      if (hideTimer) clearTimeout(hideTimer);
      if (fly.hidden) show(); else fly.hidden = true;
    });
    return wrap;
  }
  (function buildStartMenu() {
    var items = document.querySelector("#start-menu .sm-items");
    if (!items) return;
    var progItems = PROGRAMS.map(function (p) {
      return smItem(p[0], function () {
        API.toggleStartMenu(false); hourglass();
        if (p[1] === "win-run") openRun();
        else if (p[1] === "win-find") openFind();
        else if (p[1] === "win-help") openHelp();
        else API.openWindow(p[1]);
      });
    });
    progItems.push(smItem("🖥 Control Panel", function () {
      API.toggleStartMenu(false); openCP();
    }));
    var setItems = [["Control Panel", undefined], ["Display", "display"],
      ["Mouse", "mouse"], ["Sounds", "sounds"], ["Date/Time", "datetime"],
      ["System", "system"]].map(function (s) {
      return smItem(s[0], function () { API.toggleStartMenu(false); openCP(s[1]); });
    });
    var head = [
      smSubmenu("📂 Programs", progItems),
      smSubmenu("⚙ Settings", setItems),
      smItem("🔍 Find", openFind),
      smItem("❓ Help", openHelp),
      smItem("▶ Run...", openRun),
      document.createElement("hr")
    ];
    var first = items.firstChild;
    head.forEach(function (n) { items.insertBefore(n, first); });
    items.appendChild(document.createElement("hr"));
    items.appendChild(smItem("⏻ Shut Down...", openShutdown));
  })();

  /* ================= tray ================= */
  (function buildTray() {
    var right = $("taskbar-right"), clock = $("taskbar-clock");
    if (!right || !clock) return;
    function trayBtn(glyph, tipText, fn) {
      var b = el("button", "sh95-tray", glyph);
      b.addEventListener("click", fn);
      attachTip(b, function () { return tipText; });
      right.insertBefore(b, clock);
      return b;
    }
    trayBtn("🔊", "Volume — Sounds", function () { openCP("sounds"); });
    trayBtn("🌐", "Network — chain status", function () {
      var contracts = CFG.contracts || {};
      var zero = Object.keys(contracts).filter(function (k) {
        return /^0x0+$/.test(contracts[k] || "");
      }).length;
      API.dlg("Network",
        (CFG.chainName || "Ethereum Mainnet") + " (chain ID " + (CFG.chainId || 1) + ")\n" +
        (CFG.launched
          ? "Status: LIVE. Verify every address before sending."
          : "Status: PRE-LAUNCH. " + zero + " of " + Object.keys(contracts).length +
            " contracts still at the zero address — nothing deployed, nothing to connect to yet.") +
        "\nLaunch: December 25, 2026.");
    });
    trayBtn("◆", "1071 shard", function () { hourglass(); API.openWindow("win-shard"); });
    attachTip(clock, function () {
      return new Date().toLocaleDateString(undefined,
        { weekday: "long", year: "numeric", month: "long", day: "numeric" }) +
        " — click for FOUNDING.TXT";
    });
    clock.addEventListener("dblclick", function () {
      if (typeof API.openControlPanel === "function") API.openControlPanel("datetime");
    });
  })();

  /* ================= desktop icon tooltips + hourglass ================= */
  var ICON_TIPS = {
    "win-manifesto": "FOUNDING.TXT — read this first",
    "win-auction": "Seat Auction — 1,071 seats, 5 a day (pre-launch monitor)",
    "win-leaderboard": "MOST WANTED — replication bounty board",
    "win-treasury": "Treasury — fee split transparency",
    "win-addresses": "Canonical Addresses — the only addresses to trust",
    "win-constitution": "Constitution — about ModelNet",
    "win-shard": "1071 — the shard",
    "win-explorer": "1071 Disk — browse C:\\1071",
    "win-trash": "Recycle Bin — it's over",
    "win-game": "CELLAR OF THE 1071 — mind the snail",
    "win-dex": "MNST DEX — State Exchange (pre-genesis read-only until AMM seed)"
  };
  document.querySelectorAll(".desktop-icon[data-open]").forEach(function (icon) {
    var id = icon.getAttribute("data-open");
    var label = icon.querySelector(".icon-label");
    attachTip(icon, function () {
      return ICON_TIPS[id] || (label ? label.textContent.trim() : id);
    });
  });
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest("[data-open]")) hourglass();
  }, true);

  /* ================= minimize / restore ghost ================= */
  var lastRect = {};
  function ghost(from, to) {
    if (reducedMotion || !from || !to || !document.body.animate) return;
    var g = el("div", "sh95-ghost");
    g.style.left = from.left + "px"; g.style.top = from.top + "px";
    g.style.width = Math.max(from.width, 40) + "px";
    g.style.height = Math.max(from.height, 20) + "px";
    document.body.appendChild(g);
    var dx = to.left + to.width / 2 - (from.left + from.width / 2);
    var dy = to.top + to.height / 2 - (from.top + from.height / 2);
    var anim = g.animate([
      { transform: "translate(0,0) scale(1,1)", opacity: 1 },
      { transform: "translate(" + dx + "px," + dy + "px) scale(" +
          Math.max(to.width / Math.max(from.width, 1), 0.08) + "," +
          Math.max(to.height / Math.max(from.height, 1), 0.04) + ")", opacity: 0.55 }
    ], { duration: 230, easing: "ease-in" });
    anim.onfinish = function () { g.remove(); };
    setTimeout(function () { if (g.parentNode) g.remove(); }, 400);
  }
  function taskbarRect() {
    var tb = $("taskbar");
    return tb ? tb.getBoundingClientRect()
      : { left: 0, top: window.innerHeight - 30, width: 160, height: 30 };
  }
  document.addEventListener("click", function (e) {
    var min = e.target.closest && e.target.closest(".tb-min");
    if (min) {
      var win = min.closest(".window");
      if (win && !win.hidden) {
        var r = win.getBoundingClientRect();
        lastRect[win.id] = r;
        ghost(r, taskbarRect());
      }
      return;
    }
    var task = e.target.closest && e.target.closest(".task-btn");
    if (task) {
      var name = task.textContent.trim().toLowerCase();
      var target = openWindows(true).filter(function (w) {
        return w.hidden && winTitle(w).toLowerCase().indexOf(name) === 0;
      })[0];
      if (target && lastRect[target.id]) {
        ghost(task.getBoundingClientRect(), lastRect[target.id]);
      }
    }
  }, true);
  var origMin = API.minimizeWindow, origRestore = API.restoreWindow, origOpen = API.openWindow;
  API.minimizeWindow = function (win) {
    if (win && !win.hidden) {
      var r = win.getBoundingClientRect();
      lastRect[win.id] = r; ghost(r, taskbarRect());
    }
    origMin(win);
  };
  API.restoreWindow = function (win) {
    if (win && lastRect[win.id]) ghost(taskbarRect(), lastRect[win.id]);
    origRestore(win);
  };
  API.openWindow = function (id) { hourglass(); origOpen(id); };

  /* ================= shade + snap ================= */
  document.addEventListener("mousedown", function (e) {
    var tb = e.target.closest && e.target.closest(".titlebar");
    if (!tb || (e.target.closest && e.target.closest(".tb-btn"))) return;
    if (e.button === 1 || (e.button === 0 && e.altKey)) {
      var win = tb.closest(".window");
      if (win) {
        e.preventDefault(); e.stopPropagation();
        win.classList.toggle("sh95-shaded");
        API.focusWindow(win);
      }
    }
  }, true);
  var dragTrack = null;
  document.addEventListener("mousedown", function (e) {
    if (e.button !== 0 || window.innerWidth <= 700) { dragTrack = null; return; }
    var tb = e.target.closest && e.target.closest(".titlebar");
    if (!tb || (e.target.closest && e.target.closest(".tb-btn"))) { dragTrack = null; return; }
    var win = tb.closest(".window");
    if (!win || win.classList.contains("maximized")) { dragTrack = null; return; }
    dragTrack = { win: win, x: e.clientX, y: e.clientY, moved: false };
  }, true);
  document.addEventListener("mousemove", function (e) {
    if (dragTrack && Math.hypot(e.clientX - dragTrack.x, e.clientY - dragTrack.y) > 10) {
      dragTrack.moved = true;
    }
  }, true);
  document.addEventListener("mouseup", function (e) {
    if (!dragTrack || !dragTrack.moved) { dragTrack = null; return; }
    var win = dragTrack.win; dragTrack = null;
    if (window.innerWidth <= 700) return;
    if (e.clientY <= 2) {
      win.classList.remove("sh95-snapped", "sh95-shaded");
      if (!win.classList.contains("maximized")) API.toggleMaximize(win);
    } else if (e.clientX <= 2 || e.clientX >= window.innerWidth - 3) {
      var leftHalf = e.clientX <= 2;
      win.classList.remove("maximized", "sh95-shaded");
      win.classList.add("dragged", "sh95-snapped");
      win.style.left = leftHalf ? "0px" : "50vw";
      win.style.top = "0px";
      win.style.width = "50vw";
      win.style.height = "calc(100vh - 30px)";
      win.style.right = "auto";
      API.focusWindow(win);
    }
  }, true);

  /* ================= Alt-Tab ================= */
  var atBox = null, atList = [], atIndex = 0;
  function renderAltTab() {
    if (!atBox) { atBox = el("div"); atBox.id = "sh95-alttab"; document.body.appendChild(atBox); }
    atBox.innerHTML = "";
    var row = el("div", "sh95-at-row");
    atList.forEach(function (w, i) {
      var item = el("div", "sh95-at-item" + (i === atIndex ? " sel" : ""));
      item.appendChild(el("div", "g", glyphFor(w)));
      item.appendChild(el("div", null, winTitle(w).split("—")[0].trim().slice(0, 18)));
      item.addEventListener("click", function () { atIndex = i; commitAltTab(); });
      row.appendChild(item);
    });
    atBox.appendChild(row);
    atBox.appendChild(el("div", "sh95-at-title", atList[atIndex] ? winTitle(atList[atIndex]) : ""));
    atBox.hidden = false;
  }
  function hideAltTab() { if (atBox) atBox.hidden = true; atList = []; }
  function commitAltTab() {
    var w = atList[atIndex];
    hideAltTab();
    if (!w) return;
    if (w.hidden) API.restoreWindow(w); else API.focusWindow(w);
  }
  function cycleAltTab(backwards) {
    if (!atList.length) {
      atList = openWindows(true);
      if (atList.length < 2) { atList = []; return; }
      atIndex = backwards ? atList.length - 1 : 1;
    } else {
      atIndex = (atIndex + (backwards ? -1 : 1) + atList.length) % atList.length;
    }
    renderAltTab();
  }

  /* ================= keyboard shell ================= */
  var KONAMI = ["arrowup", "arrowup", "arrowdown", "arrowdown",
    "arrowleft", "arrowright", "arrowleft", "arrowright", "b", "a"];
  var konamiAt = 0;
  function inField(e) {
    var t = e.target;
    return t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" ||
      t.tagName === "SELECT" || t.isContentEditable);
  }
  document.addEventListener("keydown", function (e) {
    if (screenKey(e)) { e.preventDefault(); return; }
    var key = (e.key || "").toLowerCase();
    if (key === "escape" && e.ctrlKey) {
      e.preventDefault(); API.toggleStartMenu(); return;
    }
    if (key === "escape") {
      hideTip();
      if (atList.length) { hideAltTab(); e.preventDefault(); return; }
      var menu = $("start-menu");
      if (menu && !menu.hidden) { API.toggleStartMenu(false); e.preventDefault(); return; }
      var dlgWin = openWindows(true).filter(function (w) {
        return !w.hidden && w.classList.contains("win-dialog");
      })[0];
      if (dlgWin) { API.closeWindow(dlgWin); e.preventDefault(); }
      return;
    }
    if (inField(e)) return; // never hijack typing
    if (e.ctrlKey && e.altKey && key === "delete") {
      e.preventDefault();
      if (!secWin.hidden) { API.closeWindow(secWin); bsod(); }
      else openSecurity();
      return;
    }
    if (e.altKey && key === "tab") {
      e.preventDefault(); cycleAltTab(e.shiftKey); return;
    }
    if (e.altKey && key === "f4") {
      var f = focusedWindow();
      if (f) { e.preventDefault(); API.closeWindow(f); }
      return;
    }
    if ((e.ctrlKey && key === "escape") || key === "meta") {
      e.preventDefault(); API.toggleStartMenu(); return;
    }
    konamiAt = (key === KONAMI[konamiAt]) ? konamiAt + 1 : (key === KONAMI[0] ? 1 : 0);
    if (konamiAt === KONAMI.length) { konamiAt = 0; bsod(); }
  });
  document.addEventListener("keyup", function (e) {
    if ((e.key || "").toLowerCase() === "alt" && atList.length) commitAltTab();
  });
  window.addEventListener("blur", function () { if (atList.length) hideAltTab(); });

  /* ================= boot splash (first load, once per session) ================= */
  try {
    if (!sessionStorage.getItem("mn95-booted")) {
      sessionStorage.setItem("mn95-booted", "1");
      bootSplash(1100);
      ding("startup");
    }
  } catch (e) { /* storage unavailable: no splash, no problem */ }

  /* ================= expose ================= */
  API.openRun = openRun;
  API.openFind = openFind;
  API.openHelp = openHelp;
  API.openShutdown = openShutdown;
  API.openSecurity = openSecurity;
  API.bsod = bsod;
  API.bootSplash = bootSplash;
})();
