/* ModelNet 95 — app.js
 * Vanilla JS. Zero dependencies. All deployment values read from
 * window.MODELNET_CONFIG (config.js).
 *
 * Approval doctrine (precise — F3): buy/sponsor request NO approval,
 * ever. Staking requests exactly one approval: exact amount, to the
 * staking contract in config.js / CANONICAL.md. This page never asks
 * for a message signature, a permit, or an unlimited approval. If a
 * page claiming to be ModelNet asks for any of those, it is fake.
 *
 * UX contract: every clickable does something visible. Single click opens.
 * Nothing is dead-disabled pre-launch; actions explain themselves in a
 * Win95 dialog instead. Boot ordering: window manager wires FIRST inside
 * its own try/catch, so clicks work even if later code throws.
 */
(function () {
  "use strict";
  var CFG = window.MODELNET_CONFIG;
  if (!CFG) { document.body.innerHTML = "<h1 style='color:#fff;padding:40px'>config.js missing or invalid — do not trust this deployment.</h1>"; return; }

  var ZERO = "0x0000000000000000000000000000000000000000";
  // Terminal shell version. config.js minAppVersion is the handshake:
  // shell < minAppVersion browses but refuses to send (F6). Keep in
  // step with sw.js VERSION (modelnet-v5) on shell-changing deploys.
  var APP_VERSION = 5;
  var CANONICAL_REPO = "https://github.com/greywolf42069/CNetAI.modelnet";
  var CANONICAL_X = "https://x.com/modelnetstate";
  var DOCTRINE = CFG.approvalDoctrine ||
    "Buy/sponsor: no approval, ever. Staking: exactly one approval, exact amount, to the staking contract. DEX: exact-amount approval to the canonical Uniswap V2 router only, and only when allowance is short (ETH-in needs no approval). Never a message signature, permit, or unlimited approval.";
  function $(id) { return document.getElementById(id); }
  function isZero(a) { return !a || String(a).toLowerCase() === ZERO; }
  function genesisMs() { return Date.parse(CFG.launchTimestampUtc); }
  function launched() {
    var g = genesisMs();
    return CFG.launched === true && isFinite(g) && Date.now() >= g;
  }
  // Offline-config age (F6): sw.js stamps the cached config copy and
  // appends __offlineCachedAt when it serves that copy offline. A fresh
  // network config has no stamp (age 0). Txs refuse on config >1h old.
  function configAgeMs() {
    return CFG.__offlineCachedAt ? Math.max(0, Date.now() - CFG.__offlineCachedAt) : 0;
  }
  function shellOutdated() {
    return typeof CFG.minAppVersion === "number" && APP_VERSION < CFG.minAppVersion;
  }
  function updateWaiting() { return window.MODELNET_UPDATE_WAITING === true; }
  // guarded wiring — a missing node can never kill init
  function on(id, ev, fn) { var el = $(id); if (el) el.addEventListener(ev, fn); }
  function step(name, fn) { try { fn(); } catch (e) { if (window.console) console.error("boot step failed: " + name, e); } }


  /* ================= CONFIG BOOT VALIDATION (F7) =================
   * All-or-nothing: either pre-launch (every contract zero,
   * launched:false) or deployed (every required contract nonzero,
   * distinct, well-formed; AMM pair may lag until the seeder fills it).
   * A half-filled / substituted config refuses txs — browsing stays up
   * so the inconsistency is visible instead of silently trusted. */
  var REQUIRED_CONTRACTS = ["MNST", "VRGDA_AUCTION", "SPONSOR_VAULT",
    "FEE_SPLITTER", "BOUNTY_RESERVE", "SEAT_STAKING", "FOUNDER_VESTING",
    "LIQUIDITY_SEEDER"]; // AMM intentionally optional (post-seed pair)
  function isAddr(a) { return typeof a === "string" && /^0x[0-9a-fA-F]{40}$/.test(a); }
  function checksumOk(a) {
    // EIP-55: all-lower / all-upper carry no checksum and are accepted;
    // mixed case must match the checksum exactly.
    var hex = a.slice(2);
    if (hex === hex.toLowerCase() || hex === hex.toUpperCase()) return true;
    var lower = hex.toLowerCase();
    var hash = keccak256Hex(Array.from(new TextEncoder().encode(lower)));
    for (var i = 0; i < 40; i++) {
      var c = lower[i];
      if (c >= "a" && c <= "f") {
        var shouldUpper = parseInt(hash[i], 16) >= 8;
        if (shouldUpper !== (hex[i] === hex[i].toUpperCase())) return false;
      }
    }
    return true;
  }
  var CONFIG_ERRORS = (function validateConfig() {
    var errs = [];
    if (!isFinite(genesisMs())) errs.push("launchTimestampUtc does not parse");
    if (!Number.isInteger(CFG.chainId) || CFG.chainId <= 0)
      errs.push("chainId is not a positive integer");
    if (CFG.configVersion != null &&
        (!Number.isInteger(CFG.configVersion) || CFG.configVersion < 1))
      errs.push("configVersion is not a positive integer");
    if (CFG.minAppVersion != null &&
        (!Number.isInteger(CFG.minAppVersion) || CFG.minAppVersion < 1))
      errs.push("minAppVersion is not a positive integer");
    var eps = CFG.rpcEndpoints;
    if (!Array.isArray(eps) || !eps.length) errs.push("rpcEndpoints is empty");
    else eps.forEach(function (u) {
      var ok = typeof u === "string" &&
        (/^https:\/\//.test(u) || /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/.test(u));
      if (!ok) errs.push("rpc endpoint is not https (or local http): " + u);
    });
    var lb = CFG.leaderboardUrl || (CFG.indexer && CFG.indexer.leaderboardUrl);
    if (lb != null && !(/^(https:\/\/|\/|\.\/)?[A-Za-z0-9._~\/-]+$/.test(lb) &&
        !/^(javascript|data):/i.test(lb)))
      errs.push("leaderboardUrl has a disallowed scheme");
    var contracts = CFG.contracts || {};
    var seen = {}, nonzero = 0;
    Object.keys(contracts).forEach(function (k) {
      var a = contracts[k];
      if (!isAddr(a)) { errs.push(k + " is not a 20-byte address"); return; }
      if (!checksumOk(a)) errs.push(k + " fails its EIP-55 checksum");
      if (!isZero(a)) {
        nonzero++;
        var key = a.toLowerCase();
        if (seen[key]) errs.push(k + " duplicates " + seen[key]);
        seen[key] = k;
      }
    });
    var missing = REQUIRED_CONTRACTS.filter(function (k) { return isZero(contracts[k]); });
    if (nonzero === 0) {
      if (CFG.launched === true)
        errs.push("launched:true but every contract address is zero");
    } else if (missing.length) {
      errs.push("partial deployment config — still zero: " + missing.join(", "));
    }
    return errs;
  })();
  // Why txs are currently refused for config/shell reasons, or null.
  // Browsing is never blocked by any of these (F6).
  function txConfigBlock() {
    if (CONFIG_ERRORS.length)
      return { title: "Config inconsistent — transactions refused",
        msg: "This page's config.js failed validation, so nothing will be sent:\n\n- " +
          CONFIG_ERRORS.join("\n- ") +
          "\n\nVerify config.js against the canonical repo before trusting this deployment." };
    if (shellOutdated())
      return { title: "Terminal outdated — restart",
        msg: "This terminal shell (v" + APP_VERSION + ") is older than config.js requires " +
          "(minAppVersion " + CFG.minAppVersion + "). Browsing still works; transactions are " +
          "paused so a stale shell never signs against a newer config.\n\nRestart / reload the " +
          "terminal to update, then try again." };
    if (updateWaiting())
      return { title: "Update waiting — restart to transact",
        msg: "A new version of the state terminal is downloaded and waiting. Browsing still " +
          "works; transactions are paused until you restart so shell and config never mix " +
          "generations mid-send.\n\nRestart the terminal, then try again." };
    if (configAgeMs() > 60 * 60 * 1000)
      return { title: "Offline config too old — transactions refused",
        msg: "You are offline and this page is running on a cached config.js from over an " +
          "hour ago. Addresses or launch state may have changed since.\n\nReconnect so a fresh " +
          "config loads, then try again. Browsing still works." };
    return null;
  }
  function configVersionLine() {
    var src = CFG.__offlineCachedAt
      ? "offline cached config (" + Math.round(configAgeMs() / 60000) + " min old)"
      : (location.protocol === "file:"
          ? "single-file bundle — config frozen at build time, verify before trusting"
          : "fresh config");
    return "Terminal v" + APP_VERSION + " · config v" + (CFG.configVersion || "?") +
      " · genesis " + CFG.launchTimestampUtc +
      (CFG.launchTimestampUtc === "2026-12-25T18:00:00Z" ? " (Dec 25 2026 12:00 CST)" : "") +
      " · chain " + CFG.chainId + " · " + src +
      (CONFIG_ERRORS.length ? " · CONFIG INCONSISTENT: " + CONFIG_ERRORS.join("; ") : "");
  }

  /* ================= WIN95 DIALOG ================= */
  // dlg(title, msg) = plain OK. dlg(title, msg, [{label, fn, primary}])
  // = confirm/action dialog. Buttons are rebuilt every call.
  var suppressDlgCloseHook = false;
  function dlg(title, msg, buttons) {
    var d = $("win-dialog");
    if (!d) { return; }
    var t = $("dlg-title"), m = $("dlg-msg"), holder = $("dlg-btns");
    if (t) t.textContent = title;
    if (m) m.textContent = msg;
    if (holder) {
      holder.innerHTML = "";
      (buttons && buttons.length ? buttons : [{ id: "dlg-ok", label: "OK" }]).forEach(function (b) {
        var btn = document.createElement("button");
        btn.className = "win95-btn" + (b.primary ? " win95-btn-primary" : "");
        if (b.id) btn.setAttribute("id", b.id);
        btn.textContent = b.label;
        btn.addEventListener("click", function () {
          suppressDlgCloseHook = true;
          closeWindow(d);
          suppressDlgCloseHook = false;
          if (b.fn) b.fn();
        });
        holder.appendChild(btn);
      });
    }
    openWindow("win-dialog");
  }
  function closeDlg() { var d = $("win-dialog"); if (d) closeWindow(d); }
  // F9: closing the dialog via its X during a pre-send stage cancels the
  // tx flow (handleTxDialogClosed is defined with the tx engine below;
  // function declarations hoist). Button clicks are suppressed above —
  // they carry their own semantics. Pending/waiting stages treat X as
  // "hide" only, so a receipt result dialog can still appear.
  function onDialogClosed() {
    if (!suppressDlgCloseHook) handleTxDialogClosed();
  }
  var liveAuctionState = { sold: null, remaining: null, spotWei: null, rpcDown: false };
  var PRELAUNCH_MSG = "PRE-LAUNCH — nothing is for sale until genesis, Dec 25, 2026 12:00 CST (18:00 UTC). Anything trading before then is fake.";

  /* ================= DESKTOP / WINDOW MANAGER ================= */
  var zTop = 10;
  var openOrder = [];

  function focusWindow(win) {
    document.querySelectorAll(".window").forEach(function (w) { w.classList.remove("focused"); });
    win.classList.add("focused");
    win.style.zIndex = ++zTop;
    openOrder = openOrder.filter(function (w) { return w !== win; });
    openOrder.push(win);
    syncTaskbar();
  }

  function openWindow(id) {
    var win = $(id);
    if (!win) return;
    win.hidden = false;
    win.dataset.openedOnce = "1";
    focusWindow(win);
    syncTaskbar();
  }

  function closeWindow(win) {
    win.hidden = true;
    openOrder = openOrder.filter(function (w) { return w !== win; });
    var next = openOrder[openOrder.length - 1];
    if (next && !next.hidden) focusWindow(next); else syncTaskbar();
  }

  function minimizeWindow(win) {
    win.dataset.minimized = "1";
    win.hidden = true;
    openOrder = openOrder.filter(function (w) { return w !== win; });
    var next = openOrder[openOrder.length - 1];
    if (next && !next.hidden) focusWindow(next); else syncTaskbar();
  }

  function restoreWindow(win) {
    delete win.dataset.minimized;
    win.hidden = false;
    focusWindow(win);
  }

  function toggleMaximize(win) {
    win.classList.toggle("maximized");
  }

  // taskbar buttons
  function syncTaskbar() {
    var holder = $("taskbar-windows");
    if (!holder) return;
    holder.innerHTML = "";
    document.querySelectorAll(".window").forEach(function (win) {
      if (win.classList.contains("win-dialog")) return; // dialogs never taskbar
      if (!win.dataset.openedOnce && win.hidden) return;
      if (win.hidden && !win.dataset.minimized) return;
      var b = document.createElement("button");
      b.className = "task-btn" + ((!win.hidden && win.classList.contains("focused")) ? " active" : "");
      var tt = win.querySelector(".tb-title");
      b.textContent = tt ? tt.textContent.split("—")[0].trim() : win.id;
      b.addEventListener("click", function () {
        if (win.hidden) restoreWindow(win);
        else if (win.classList.contains("focused")) minimizeWindow(win);
        else focusWindow(win);
      });
      holder.appendChild(b);
    });
  }

  step("window-manager", function () {
    // wire each window — buttons guarded individually so one odd window can't kill the rest
    document.querySelectorAll(".window").forEach(function (win) {
      var tb = win.querySelector(".titlebar");
      var bc = win.querySelector(".tb-close");
      var bm = win.querySelector(".tb-min");
      var bx = win.querySelector(".tb-max");
      if (bc) bc.addEventListener("click", function (e) {
        e.stopPropagation(); closeWindow(win);
        if (win.id === "win-dialog") onDialogClosed();
      });
      if (bm) bm.addEventListener("click", function (e) { e.stopPropagation(); minimizeWindow(win); });
      if (bx) bx.addEventListener("click", function (e) { e.stopPropagation(); toggleMaximize(win); });
      win.addEventListener("mousedown", function () { focusWindow(win); });
      if (!tb) return;

      // bonus: titlebar double-click maximizes (single-click max button also works)
      // target leak guard: taps/dblclicks landing on the tb buttons must not count —
      // otherwise the second click of a tb-max double-tap re-toggles maximize.
      tb.addEventListener("dblclick", function (e) {
        if (e.target && e.target.closest && e.target.closest(".tb-btn")) return;
        toggleMaximize(win);
      });

      // drag
      tb.addEventListener("mousedown", function (e) {
        if ((window.matchMedia && window.matchMedia("(max-width: 700px)").matches)) return; // mobile: maximized, no drag trap
        if (e.target && e.target.closest && e.target.closest(".tb-btn")) return;
        if (win.classList.contains("maximized")) return;
        e.preventDefault();
        var rect = win.getBoundingClientRect();
        win.classList.add("dragged"); win.style.width = rect.width + "px"; win.style.right = "auto";
        var dx = e.clientX - rect.left, dy = e.clientY - rect.top;
        function move(ev) {
          var x = Math.min(Math.max(ev.clientX - dx, -rect.width + 60), window.innerWidth - 60);
          var y = Math.min(Math.max(ev.clientY - dy, 0), window.innerHeight - 60);
          win.style.left = x + "px"; win.style.top = y + "px";
        }
        function up() {
          document.removeEventListener("mousemove", move);
          document.removeEventListener("mouseup", up);
        }
        document.addEventListener("mousemove", move);
        document.addEventListener("mouseup", up);
      });
      // touch drag
      tb.addEventListener("touchstart", function (e) {
        if ((window.matchMedia && window.matchMedia("(max-width: 700px)").matches)) return;
        if ((e.target && e.target.closest && e.target.closest(".tb-btn")) || win.classList.contains("maximized")) return;
        var t = e.touches[0];
        var rect = win.getBoundingClientRect();
        win.classList.add("dragged"); win.style.width = rect.width + "px"; win.style.right = "auto";
        var dx = t.clientX - rect.left, dy = t.clientY - rect.top;
        function move(ev) {
          var tt = ev.touches[0];
          win.style.left = Math.max(0, tt.clientX - dx) + "px";
          win.style.top = Math.max(0, tt.clientY - dy) + "px";
          ev.preventDefault();
        }
        function up() {
          document.removeEventListener("touchmove", move);
          document.removeEventListener("touchend", up);
        }
        document.addEventListener("touchmove", move, { passive: false });
        document.addEventListener("touchend", up);
      }, { passive: true });
    });

    // desktop icons + start menu items: SINGLE CLICK opens. Clicking also selects.
    document.querySelectorAll("[data-open]").forEach(function (el) {
      var id = el.getAttribute("data-open");
      if (el.classList.contains("desktop-icon")) {
        var suppressClickUntil = 0;
        el.addEventListener("pointerdown", function (e) {
          if ((window.matchMedia && window.matchMedia("(max-width: 700px)").matches)) return; // mobile icon grid is fixed
          var sx = e.clientX, sy = e.clientY, dragging = false;
          var rect = el.getBoundingClientRect();
          var dx = sx - rect.left, dy = sy - rect.top;
          function move(ev) {
            if (!dragging && Math.hypot(ev.clientX - sx, ev.clientY - sy) < 8) return;
            if (!dragging) {
              dragging = true;
              el.classList.add("dragging");
              el.style.left = rect.left + "px"; el.style.top = rect.top + "px";
            }
            el.style.left = Math.min(Math.max(ev.clientX - dx, 0), window.innerWidth - 60) + "px";
            el.style.top = Math.min(Math.max(ev.clientY - dy, 0), window.innerHeight - 90) + "px";
            ev.preventDefault();
          }
          function up() {
            document.removeEventListener("pointermove", move);
            document.removeEventListener("pointerup", up);
            if (dragging) suppressClickUntil = Date.now() + 350;
          }
          document.addEventListener("pointermove", move);
          document.addEventListener("pointerup", up);
        });
        el.addEventListener("click", function () {
          if (Date.now() < suppressClickUntil) return;
          document.querySelectorAll(".desktop-icon").forEach(function (i) { i.classList.remove("selected"); });
          el.classList.add("selected");
          openWindow(id);
        });
      } else {
        el.addEventListener("click", function () { openWindow(id); toggleStartMenu(false); });
      }
    });

    // start menu
    on("start-btn", "click", function (e) { e.stopPropagation(); toggleStartMenu(); });
    document.addEventListener("click", function (e) {
      var m = $("start-menu");
      if (m && !m.hidden && !m.contains(e.target)) toggleStartMenu(false);
    });

    // dialog window close/OK
    on("dlg-ok", "click", function () { var d = $("win-dialog"); if (d) closeWindow(d); });

    // clock: click opens the founding document; hover title shows the date
    var clock = $("taskbar-clock");
    if (clock) {
      clock.title = new Date().toDateString() + " — click for FOUNDING.TXT";
      clock.addEventListener("click", function () { openWindow("win-manifesto"); });
    }
  });

  function toggleStartMenu(force) {
    var m = $("start-menu");
    var sb = $("start-btn");
    if (!m) return;
    var show = force !== undefined ? force : m.hidden;
    m.hidden = !show;
    if (sb) sb.classList.toggle("open", show);
  }

  /* Shell API for desktop95 modules (ctxmenu/controlpanel/shell95) */
  window.ModelNet95 = {
    appVersion: APP_VERSION,
    openWindow: openWindow, closeWindow: closeWindow,
    minimizeWindow: minimizeWindow, restoreWindow: restoreWindow,
    focusWindow: focusWindow, toggleMaximize: toggleMaximize,
    toggleStartMenu: toggleStartMenu, dlg: dlg, syncTaskbar: syncTaskbar,
    getAccount: function () { return account; },
    getChainId: function () { return chainId; }
  };

  step("clock", function () {
    function tickClock() {
      var d = new Date();
      var hh = String(d.getHours()).padStart(2, "0");
      var mm = String(d.getMinutes()).padStart(2, "0");
      var c = $("taskbar-clock");
      if (c) c.textContent = hh + ":" + mm;
    }
    tickClock();
    setInterval(tickClock, 5000);
  });

  /* ================= COUNTDOWN ================= */
  var wasLaunched = null;
  function applyLaunchState() {
    var live = launched();
    if (wasLaunched === live) return;
    wasLaunched = live;
    function banner(id, liveTxt, preTxt) {
      var el = $(id); if (!el) return;
      el.textContent = live ? liveTxt : preTxt;
      el.className = live ? "live-banner" : "prelaunch-banner";
    }
    banner("auc-banner", "LIVE — SEAT AUCTION OPEN. VERIFY THE CONTRACT ADDRESS BEFORE BUYING.",
      "PRE-LAUNCH — SIMULATED DISPLAY. NO SEATS EXIST. NOTHING IS FOR SALE.");
    banner("lb-banner", "LIVE — SPONSORSHIP ESCROW OPEN. 111-DAY LOCK, 3% FEE.",
      "PRE-LAUNCH — BOUNTIES ARE 0.000 ETH. NO REAL ETH IS ESCROWED YET.");
    var spT = $("sp-title");
    if (spT) spT.textContent = live ? "SPONSOR AN ARTIFACT" : "SPONSOR AN ARTIFACT (pre-launch — nothing is live yet)";
    var lbS = $("lb-status"); if (lbS) lbS.textContent = live ? "LIVE" : "EXAMPLE DATA";
    var ab = $("addr-banner");
    if (ab) {
      ab.className = live ? "live-banner" : "danger-banner";
      ab.textContent = live
        ? "LIVE — THE ADDRESSES BELOW ARE THE ONLY CANONICAL CONTRACTS. ANY OTHER MNST IS FAKE."
        : "\u26a0 ANYTHING TRADING BEFORE DEC 25 2026 IS FAKE. There is no presale. There is no allocation list. There is no early access. Anyone selling \u201cMNST\u201d before genesis is a scammer.";
    }
    var as = $("addr-status"); if (as) as.textContent = live ? "LIVE" : "TBD — PRE-LAUNCH";
    var tl = $("treasury-live");
    if (tl) tl.textContent = live
      ? "LIVE — balances are read from the contracts in config.js. Verify addresses in Canonical Addresses."
      : "PRE-LAUNCH — treasury contracts not deployed. No balances exist.";
    var wn = $("wallet-note");
    if (wn) {
      var fullNote = (live ? "LIVE. " : "Pre-launch: everything is mock. ") +
        DOCTRINE + " Terminal v" + APP_VERSION + " · config v" + (CFG.configVersion || "?") + ".";
      wn.dataset.fullNote = fullNote;
      // mobile: reserved one-line strip, tap opens the full doctrine verbatim
      wn.textContent = (window.matchMedia && window.matchMedia("(max-width: 700px), (max-height: 500px) and (orientation: landscape)").matches)
        ? (live ? "⚠ LIVE — NO UNLIMITED APPROVALS. Tap: doctrine"
                : "⚠ PRE-LAUNCH MOCK — NO APPROVALS. Tap: doctrine")
        : fullNote;
      if (!wn.dataset.wired) {
        wn.dataset.wired = "1";
        wn.addEventListener("click", function () {
          dlg("Approval doctrine", wn.dataset.fullNote || fullNote);
        });
      }
    }
    var cl = $("countdown-label");
    if (cl) cl.textContent = live ? "GENESIS — MODELNET STATE IS LIVE"
      : "T-MINUS TO GENESIS — DEC 25 2026 12:00 CST (18:00 UTC)";
    // F8: a page left open across genesis must not keep pre-launch seed
    // rows / TBD addresses under the LIVE banner — re-render both, and
    // pull the indexer board the moment we flip live.
    renderLeaderboard();
    renderAddresses();
    updateAuction();
    if (live) { pollChain(); refreshStake(); fetchLeaderboard(); }
  }

  if ((window.matchMedia && window.matchMedia("(max-width: 700px)").matches)) {
    document.querySelectorAll(".tb-title").forEach(function (t) {
      t.textContent = t.textContent.replace(/^C:\\MODELNET\\/, "");
    });
  }
  step("countdown", function () {
    function tickCountdown() {
      window.__MODELNET_TIMER_OWNER = true;
      try { applyLaunchState(); } catch (e) { /* timer must tick regardless */ }
      var launch = Date.parse(CFG.launchTimestampUtc);
      var freeze = Date.parse(CFG.freezeTimestampUtc);
      var now = Date.now();
      var diff = launch - now;
      var cd = $("countdown"), fc = $("freeze-countdown"), gt = $("genesis-timer");
      if (cd) {
        if (!isFinite(launch)) {
          cd.textContent = "CONFIG ERROR — INVALID GENESIS TIMESTAMP";
        } else if (diff <= 0) {
          cd.textContent = launched() ? "LIVE" : "GENESIS — AWAITING CANONICAL DEPLOY";
        } else {
          var s = Math.floor(diff / 1000);
          var days = Math.floor(s / 86400);
          var h = String(Math.floor((s % 86400) / 3600)).padStart(2, "0");
          var m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
          var sec = String(s % 60).padStart(2, "0");
          cd.textContent = days + "d " + h + ":" + m + ":" + sec;
        }
      }
      if (gt) {
        if (!isFinite(launch)) gt.textContent = "⏳ CONFIG ERROR";
        else if (diff <= 0) gt.textContent = launched() ? "🟢 LIVE" : "⏳ GENESIS";
        else {
          var gs = Math.floor(diff / 1000);
          gt.textContent = "⏳ " + Math.floor(gs / 86400) + "d " +
            String(Math.floor((gs % 86400) / 3600)).padStart(2, "0") + ":" +
            String(Math.floor((gs % 3600) / 60)).padStart(2, "0") + ":" +
            String(gs % 60).padStart(2, "0");
        }
      }
      if (fc) {
        var fdiff = freeze - now;
        fc.textContent = fdiff <= 0 ? "FROZEN" : Math.floor(fdiff / 86400000) + "d";
      }
    }
    tickCountdown();
    setInterval(tickCountdown, 1000);
  });

  /* ================= VRGDA (linear-multiplier) =================
   * multiplier(t) = clamp(1 - slope * (emissionPerDay*days - sold), floor, cap)
   * price(t)      = targetPrice * multiplier(t)
   * Buying q seats raises `sold` by q, raising the multiplier linearly.
   * Bulk cost = integral of price over the purchase, with the multiplier
   * clamped at the cap for any portion beyond it. Estimate only — final
   * execution price is set by the immutable contract. */
  function daysSinceLaunch() {
    if (!launched()) return 0;
    return Math.max(0, (Date.now() - Date.parse(CFG.launchTimestampUtc)) / 86400000);
  }

  function multiplierAt(sold, days) {
    var a = CFG.auction;
    var deficit = a.emissionPerDay * days - sold; // positive = behind schedule
    var m = 1 - a.slopePerSeat * deficit; // behind schedule (deficit>0) -> cheaper; ahead -> more expensive
    return Math.min(a.capMultiplier, Math.max(a.floorMultiplier, m));
  }

  function spotPrice(sold, days) {
    return CFG.auction.targetPriceEth * multiplierAt(sold, days);
  }

  // Integral of price ds from sold to sold+q, multiplier linear in s with clamping.
  // m(s) = 1 - slope*(target - s) where target = emission*days (time frozen during the buy).
  function integralCost(sold, q, days) {
    var a = CFG.auction;
    var target = a.emissionPerDay * days;
    // unclamped m(s) = (1 - slope*target) + slope*s  => linear in s, rising as seats sell
    var A = 1 - a.slopePerSeat * target;
    function rawM(s) { return A + a.slopePerSeat * s; }
    // breakpoints where rawM hits cap/floor
    var sCap = (a.capMultiplier - A) / a.slopePerSeat;   // m hits cap at/above this s
    var sFloor = (a.floorMultiplier - A) / a.slopePerSeat; // m hits floor at/below this s
    // piecewise-integrate over [sold, sold+q] splitting at clamp boundaries
    var pts = [sold];
    [sCap, sFloor].sort(function (x, y) { return x - y; }).forEach(function (b) {
      if (b > sold && b < sold + q) pts.push(b);
    });
    pts.push(sold + q);
    var total = 0;
    for (var i = 0; i < pts.length - 1; i++) {
      var lo = pts[i], hi = pts[i + 1];
      var mLo = Math.min(a.capMultiplier, Math.max(a.floorMultiplier, rawM(lo)));
      var mHi = Math.min(a.capMultiplier, Math.max(a.floorMultiplier, rawM(hi)));
      // linear segment -> trapezoid is exact
      total += CFG.auction.targetPriceEth * (mLo + mHi) / 2 * (hi - lo);
    }
    return total;
  }

  function set(id, txt) { var el = $(id); if (el) el.textContent = txt; }

  function updateAuction() {
    var a = CFG.auction;
    var live = launched() && !isZero(CFG.contracts.VRGDA_AUCTION);
    var sold = live && liveAuctionState.sold != null ? liveAuctionState.sold : CFG.mockSold;
    var days = live ? daysSinceLaunch() : 0; // pre-launch display: t=0, behind-nothing
    // F8: once live, headline price is the contract's spotPrice()
    // (spotWei), not a local estimate that can disagree with the quote.
    // Local math is only the pre-launch mock / RPC-down fallback.
    var spot = spotPrice(sold, days);
    var mult = multiplierAt(sold, days);
    if (live && liveAuctionState.spotWei != null) {
      spot = Number(liveAuctionState.spotWei) / 1e18;
      mult = spot / a.targetPriceEth;
    }

    set("auc-price", spot.toFixed(4) + " ETH");
    set("auc-mult", mult.toFixed(3) + "x");
    set("auc-target", a.targetPriceEth.toFixed(3) + " ETH/MNST");
    set("auc-schedule", "~" + a.emissionPerDay + " MNST/day" + (live ? ", day " + days.toFixed(1) : " (not started)"));
    // Denominator is auction inventory (742), not total supply (1071):
    // founder vesting + seeder carve were never for sale here.
    set("auc-sold", sold + " / " + a.auctionInventory);
    var soldRow = $("auc-sold");
    if (soldRow && soldRow.parentNode && soldRow.parentNode.firstChild)
      soldRow.parentNode.firstChild.textContent = "Seats sold / auction inventory:";
    set("auc-remaining", live && liveAuctionState.remaining != null
      ? liveAuctionState.remaining : Math.max(0, a.auctionInventory - sold));
    var mockTag = $("auction-mock-tag");
    if (mockTag) mockTag.style.display = live ? "none" : "";
    set("auc-status", live ? "LIVE" : "PRE-LAUNCH");

    // buy button: NEVER disabled pre-launch — clicking explains itself in a dialog
    var btn = $("auc-buy-btn");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Buy Seats";
    }
    var note = $("auc-buy-note");
    if (note) {
      note.textContent = live
        ? "Sends ETH to the immutable auction contract in config.js. Excess over the exact cost is refunded by the contract. " + DOCTRINE
        : "Auction contract is not deployed. " + DOCTRINE + " Anything selling seats before genesis (Dec 25 2026 12:00 CST) is fake.";
    }
    refreshQuote();
  }

  function refreshQuote() {
    var qtyEl = $("auc-qty");
    if (!qtyEl) return;
    var q = parseFloat(qtyEl.value);
    var a = CFG.auction;
    if (!q || !(q > 0)) { set("auc-quote", "—"); set("auc-quote-naive", "—"); return; }
    var live = launched() && !isZero(CFG.contracts.VRGDA_AUCTION);
    var sold = live && liveAuctionState.sold != null ? liveAuctionState.sold : CFG.mockSold;
    var days = live ? daysSinceLaunch() : 0;
    var inventory = live && liveAuctionState.remaining != null
      ? sold + liveAuctionState.remaining : a.auctionInventory;
    if (sold + q > inventory) {
      set("auc-quote", "exceeds remaining auction inventory");
      set("auc-quote-naive", "—");
      return;
    }
    var cost = integralCost(sold, q, days);
    var naive = q * spotPrice(sold, days);
    set("auc-quote", cost.toFixed(4) + " ETH (est.)");
    set("auc-quote-naive", naive.toFixed(4) + " ETH — integral costs " +
      (cost > naive ? "+" : "") + (100 * (cost - naive) / (naive || 1)).toFixed(1) + "% (price impact)");
  }

  function flashQuote() {
    var el = $("auc-quote");
    if (!el) return;
    el.classList.remove("quote-pulse");
    // force reflow so re-adding the class restarts the animation
    void el.offsetWidth;
    el.classList.add("quote-pulse");
  }

  step("auction-ui", function () {
    function setQty(v) {
      var q = $("auc-qty");
      if (!q) return;
      q.value = String(v);
      refreshQuote(); flashQuote();
    }
    on("auc-qty", "input", refreshQuote);
    on("auc-quote-btn", "click", function () { refreshQuote(); flashQuote(); });
    on("auc-qty-plus", "click", function () {
      var q = $("auc-qty");
      var n = parseFloat(q.value);
      if (!isFinite(n) || n < 0) n = 0;
      setQty(Math.min(9999, Math.round((n + 0.1) * 10) / 10));
    });
    on("auc-qty-minus", "click", function () {
      var q = $("auc-qty");
      var n = parseFloat(q.value);
      if (!isFinite(n) || n < 0) n = 0;
      setQty(Math.max(0.1, Math.round((n - 0.1) * 10) / 10));
    });
    on("auc-qty-preset-01", "click", function () { setQty("0.1"); });
    on("auc-qty-preset-05", "click", function () { setQty("0.5"); });
    on("auc-qty-preset-1", "click", function () { setQty("1"); });
  });

  /* ================= LEADERBOARD + INDEXER ADAPTER =================
   * Pre-launch: config seed WANTED rows under the PRE-LAUNCH banner.
   * Live: rows come ONLY from the indexer board (indexer/generate.py,
   * schema modelnet-leaderboard/1) fetched from CFG.leaderboardUrl,
   * shape-validated row by row. Any failure — unreachable, wrong
   * schema/chain, preLaunch board, malformed rows — falls back to the
   * honest empty board, never to seed rows under a LIVE banner. */
  var liveBoard = null;      // validated rows[] once fetched live
  var liveBoardMeta = null;  // {generatedAtUtc, toBlock, stale}
  function boardMetaEl() {
    var el = $("lb-board-meta");
    if (!el) {
      var tbl = $("lb-table");
      if (!tbl || !tbl.parentNode) return null;
      el = document.createElement("div");
      el.id = "lb-board-meta"; el.className = "hint";
      tbl.parentNode.insertBefore(el, tbl.nextSibling);
    }
    return el;
  }
  function validBoardRow(r) {
    return r && typeof r.model === "string" && r.model.length > 0 &&
      r.model.length <= 200 &&
      typeof r.sizeGb === "number" && isFinite(r.sizeGb) && r.sizeGb >= 0 &&
      typeof r.escrowEth === "number" && isFinite(r.escrowEth) && r.escrowEth >= 0 &&
      Number.isInteger(r.sponsors) && r.sponsors >= 0 &&
      typeof r.status === "string" && r.status.length <= 40;
  }
  function renderLeaderboard() {
    var tbl = $("lb-table");
    if (!tbl) return;
    var tbody = tbl.querySelector("tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    var rows = null;
    if (launched()) rows = liveBoard || [];
    else if (!launched() || CFG.seedExamples) rows = CFG.leaderboard || [];
    (rows || []).forEach(function (r, i) {
      if (!validBoardRow(r)) return;
      var tr = document.createElement("tr");
      tr.innerHTML = "<td>" + (i + 1) + "</td><td>" + escapeHtml(r.model) + "</td><td>" +
        (r.sizeGb > 0 ? r.sizeGb.toFixed(1) : "—") + "</td><td>" + r.escrowEth.toFixed(3) + "</td><td>" + r.sponsors +
        "</td><td>" + escapeHtml(r.status) + "</td>";
      tbody.appendChild(tr);
    });
    if (!tbody.children.length) {
      var tr2 = document.createElement("tr");
      tr2.innerHTML = "<td colspan='6' style='text-align:center;padding:10px'>" +
        (launched()
          ? "NO VAULTS YET — THE BOARD IS EMPTY. SPONSOR THE FIRST ARTIFACT BELOW."
          : "BOARD EMPTY.") + "</td>";
      tbody.appendChild(tr2);
    }
    var meta = boardMetaEl();
    if (meta) {
      if (!launched()) {
        meta.textContent = "Pre-launch WANTED board — no ETH escrowed yet. " +
          "Indexer rows replace this at genesis.";
      } else if (liveBoardMeta) {
        meta.textContent = "Indexer board · generated " + (liveBoardMeta.generatedAtUtc || "?") +
          " · to block " + (liveBoardMeta.toBlock == null ? "?" : liveBoardMeta.toBlock) +
          " · " + (liveBoard ? liveBoard.length : 0) + " row(s)" +
          (liveBoardMeta.stale ? " · STALE — refresh failed, showing last good board" : "");
      } else {
        meta.textContent = "Indexer board unavailable — showing the honest empty board. " +
          "Nothing here is fabricated.";
      }
    }
  }
  function fetchLeaderboard() {
    if (!launched()) return Promise.resolve(false);
    var url = CFG.leaderboardUrl || (CFG.indexer && CFG.indexer.leaderboardUrl);
    if (!url || typeof fetch !== "function") return Promise.resolve(false);
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 5000) : null;
    return fetch(url, { cache: "no-cache", signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) {
        if (timer) clearTimeout(timer);
        if (!r.ok) throw new Error("leaderboard HTTP " + r.status);
        return r.json();
      })
      .then(function (board) {
        var schema = (CFG.indexer && CFG.indexer.schema) || "modelnet-leaderboard/1";
        if (!board || board.preLaunch === true || !Array.isArray(board.rows) ||
            (board.schema && board.schema !== schema) ||
            (board.chainId != null && board.chainId !== CFG.chainId)) {
          throw new Error("leaderboard board rejected (preLaunch/schema/chain/shape)");
        }
        var rows = board.rows.slice(0, 100).filter(validBoardRow);
        if (board.rows.length && !rows.length)
          throw new Error("leaderboard rows all malformed");
        liveBoard = rows;
        liveBoardMeta = { generatedAtUtc: board.generatedAtUtc,
          toBlock: board.toBlock, stale: false };
        renderLeaderboard();
        return true;
      })
      .catch(function () {
        if (timer) clearTimeout(timer);
        // Keep the last good board but label it stale; with none, the
        // honest empty state stands. Never seed rows, never fabricate.
        if (liveBoardMeta) liveBoardMeta.stale = true;
        renderLeaderboard();
        return false;
      });
  }
  step("leaderboard", function () {
    renderLeaderboard();
    if (launched()) fetchLeaderboard();
    var secs = (CFG.indexer && CFG.indexer.refreshSeconds) || 300;
    setInterval(function () { if (launched()) fetchLeaderboard(); }, secs * 1000);
    // sponsor/withdraw wired in the TX FLOWS section below.
  });

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* ================= CANONICAL ADDRESSES ================= */
  function renderAddresses() {
    var tbl = $("addr-table");
    if (!tbl) return;
    var tbody = tbl.querySelector("tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    Object.keys(CFG.contracts || {}).forEach(function (name) {
      var addr = CFG.contracts[name];
      var tr = document.createElement("tr");
      var disp = isZero(addr) ? "TBD — pre-launch" : addr;
      tr.innerHTML = "<td><b>" + escapeHtml(name) + "</b></td><td style='font-family:monospace;font-size:10px'>" +
        escapeHtml(disp) + "</td>";
      tbody.appendChild(tr);
    });
    // F7: verification links are pinned in the shell, NOT read from
    // config — a clone's config must not choose where "verify" points.
    var x1 = $("social-x-link"), x2 = $("social-x-link2"), repo = $("sm-repo");
    if (x1) x1.href = CANONICAL_X;
    if (x2) x2.href = CANONICAL_X;
    if (repo) repo.href = CANONICAL_REPO;
    var vl = $("config-version-line");
    if (!vl && tbl.parentNode) {
      vl = document.createElement("div");
      vl.id = "config-version-line"; vl.className = "hint";
      tbl.parentNode.insertBefore(vl, tbl.nextSibling);
    }
    if (vl) vl.textContent = configVersionLine();
  }
  step("addresses", function () { renderAddresses(); });

  /* ================= WALLET (EIP-1193, read-only) ================= */
  var account = null, chainId = null;
  function walletConnected() { return !!account; }

  function fmtAddr(a) { return a.slice(0, 6) + "…" + a.slice(-4); }

  function updateWalletUI() {
    // Notify shell modules (dex.js) of connect/account/chain changes.
    if (typeof window.dispatchEvent === "function") {
      try {
        var Ev = window.CustomEvent || (typeof CustomEvent === "function" ? CustomEvent : null);
        if (Ev) window.dispatchEvent(new Ev("modelnet-wallet", {
          detail: { account: account, chainId: chainId }
        }));
      } catch (e) { /* event is best-effort */ }
    }
    var lbl = $("wallet-label");
    var btn = $("connect-btn");
    if (!lbl || !btn) return;
    if (!account) {
      lbl.textContent = window.ethereum ? "not connected" : "no wallet";
      lbl.className = "";
      lbl.title = "";
      btn.textContent = "Connect";
      return;
    }
    lbl.textContent = fmtAddr(account);
    btn.textContent = "Connected";
    if (chainId !== null && parseInt(chainId, 16) !== CFG.chainId) {
      lbl.textContent += " ⚠ wrong chain";
      lbl.className = "wrong-chain";
      lbl.title = "Wallet is on chain " + parseInt(chainId, 16) + "; ModelNet is on " + CFG.chainName + " (" + CFG.chainId + "). Switch networks in your wallet.";
    } else {
      lbl.className = "good-chain";
    }
  }

  step("wallet", function () {
    on("connect-btn", "click", function () {
      if (!window.ethereum) {
        dlg("No wallet detected", "No wallet was found in this browser. The terminal works fine read-only — open this page in a wallet browser or install a wallet extension to connect.");
        return;
      }
      window.ethereum.request({ method: "eth_requestAccounts" }).then(function (accs) {
        account = accs[0] || null;
        return window.ethereum.request({ method: "eth_chainId" });
      }).then(function (cid) {
        chainId = cid;
        updateWalletUI();
        updateAuction();
        refreshStake();
        if (chainId !== null && parseInt(chainId, 16) !== CFG.chainId) wrongChainDlg();
      }).catch(function (err) {
        dlg("Connection rejected", "The wallet connection was rejected or failed" +
          (err && err.message ? ": " + err.message : ".") + " Nothing was signed or approved.");
      });
    });

    if (window.ethereum && window.ethereum.on) {
      window.ethereum.on("accountsChanged", function (accs) {
        account = accs[0] || null;
        // F4: an account without a known chain must not pass preflight.
        // Re-read the chain instead of leaving chainId null/stale.
        window.ethereum.request({ method: "eth_chainId" }).then(function (cid) {
          chainId = cid; updateWalletUI(); updateAuction(); refreshStake();
        }).catch(function () {
          chainId = null; updateWalletUI(); updateAuction(); refreshStake();
        });
        updateWalletUI(); updateAuction(); refreshStake();
      });
      window.ethereum.on("chainChanged", function (cid) {
        // F4: refresh every panel — balances from the old chain must
        // not keep showing under the new one.
        chainId = cid; updateWalletUI(); updateAuction();
        pollChain(); refreshStake(); renderAddresses();
      });
    }
    updateWalletUI();
  });

  /* ================= READ-ONLY CHAIN HELPERS (F5) =================
   * Ordinary reads: walk config endpoints, ANY failure (transport,
   * HTTP, timeout, JSON-RPC error) retries the next endpoint; wallet
   * provider is the last resort, called with the ORIGINAL method.
   * Critical reads (buy quote, simulation, eth_getCode, allowance):
   * quorum — every endpoint is asked; >=2 answers must agree exactly,
   * success-vs-revert is disagreement, disagreement aborts. One
   * answering endpoint degrades gracefully (single-endpoint local /
   * anvil, or the rest transport-down) and is flagged single-source.
   * Every fetch has an AbortController timeout (~5s, config-tunable).
   */
  function rpcTimeoutMs() {
    var t = CFG.rpcTimeoutMs;
    return (typeof t === "number" && t >= 500 && t <= 30000) ? t : 5000;
  }
  function fetchRpc(url, payload) {
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, rpcTimeoutMs()) : null;
    return fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: payload.method, params: payload.params }),
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (r) {
      if (timer) clearTimeout(timer);
      if (!r.ok) throw new Error("RPC HTTP " + r.status + " from " + url);
      return r.json();
    }).then(function (j) {
      if (!j || typeof j !== "object") throw new Error("RPC malformed reply from " + url);
      if (j.error) {
        var e = new Error(j.error.message || "RPC error");
        e.rpcError = j.error; throw e;
      }
      if (!("result" in j)) throw new Error("RPC reply without result from " + url);
      return j.result;
    }).catch(function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }
  function walletRpc(payload) {
    if (!window.ethereum) return Promise.reject(new Error("no wallet provider"));
    // F5 bugfix: forward payload.method — never hardcode eth_call
    // (receipt fallback used to send eth_call [hash, undefined]).
    return window.ethereum.request({ method: payload.method, params: payload.params });
  }
  function rpcCall(payload) {
    var eps = (CFG.rpcEndpoints || []).slice();
    var errors = [];
    function attempt(i) {
      if (i >= eps.length) {
        return walletRpc(payload).then(function (r) { return { result: r }; })
          .catch(function (werr) {
            // Surface a contract revert only when every answering
            // endpoint agreed it reverted; a lone rpcError among
            // transport failures is an outage, not an answer.
            var rpcErrs = errors.filter(function (e) { return e && e.rpcError; });
            if (rpcErrs.length && rpcErrs.length === errors.length) throw rpcErrs[0];
            throw werr && werr.message ? werr : new Error("no RPC available");
          });
      }
      return fetchRpc(eps[i], payload)
        .then(function (r) { return { result: r }; })
        .catch(function (err) { errors.push(err); return attempt(i + 1); });
    }
    return attempt(0);
  }
  function rpcQuorum(payload) {
    var eps = (CFG.rpcEndpoints || []).slice();
    if (!eps.length) {
      return walletRpc(payload).then(function (r) {
        return { result: r, sources: 1, singleSource: true };
      });
    }
    return Promise.all(eps.map(function (url) {
      return fetchRpc(url, payload).then(
        function (r) { return { ok: true, result: r }; },
        function (err) { return { ok: false, err: err }; });
    })).then(function (outcomes) {
      var oks = outcomes.filter(function (o) { return o.ok; });
      var rpcErrs = outcomes.filter(function (o) { return !o.ok && o.err && o.err.rpcError; });
      function disagree(detail) {
        var e = new Error("RPC endpoints disagree on " + payload.method + " (" + detail + ")");
        e.rpcDisagreement = true; return e;
      }
      if (oks.length >= 2) {
        var first = JSON.stringify(oks[0].result).toLowerCase();
        for (var i = 1; i < oks.length; i++)
          if (JSON.stringify(oks[i].result).toLowerCase() !== first)
            throw disagree(oks.length + " answers, not identical");
        // A JSON-RPC error from a minority endpoint is retryable noise
        // once >=2 endpoints agree (F5); disagreement among successful
        // answers above is what aborts.
        return { result: oks[0].result, sources: oks.length, singleSource: false };
      }
      if (oks.length === 1) {
        // Others errored / transport-down: graceful single-source,
        // flagged in the confirm dialog. A lone revert never surfaces
        // as "would fail" unless >=2 endpoints agree it reverted.
        return { result: oks[0].result, sources: 1, singleSource: eps.length > 1 };
      }
      if (rpcErrs.length >= 2 || (rpcErrs.length === 1 && eps.length === 1))
        throw rpcErrs[0].err; // agreed revert (or sole local endpoint)
      if (rpcErrs.length === 1)
        throw disagree("one endpoint reverted, the rest unreachable");
      // All transport-down: wallet provider as last resort.
      return walletRpc(payload).then(function (r) {
        return { result: r, sources: 1, singleSource: true };
      });
    });
  }
  function ethCall(to, data, from, valueWei) {
    var call = { to: to, data: data };
    if (from) call.from = from;
    if (valueWei) call.value = "0x" + valueWei.toString(16);
    return rpcCall({ method: "eth_call", params: [call, "latest"] })
      .then(function (j) { return j.result; });
  }
  function ethCallQuorum(to, data, from, valueWei) {
    var call = { to: to, data: data };
    if (from) call.from = from;
    if (valueWei) call.value = "0x" + valueWei.toString(16);
    return rpcQuorum({ method: "eth_call", params: [call, "latest"] });
  }

  /* ---- ABI helpers (selectors verified against Huff dispatch tables) ---- */
  var SEL = {
    buy: "0x40993b26",        // buy(uint256,uint256,uint256)
    quote: "0xed1bd76c",      // quote(uint256)
    sold: "0x02c7e7af",       // sold()
    remaining: "0x55234ec0",  // remaining()
    spotPrice: "0x398482d8",  // spotPrice()
    sponsor: "0x5b480bac",    // sponsor(bytes32,string)
    withdraw: "0x8e19899e",   // withdraw(bytes32)
    stake: "0xa694fc3a",      // stake(uint256)
    unstake: "0x2e17de78",    // unstake(uint256)
    claim: "0x4e71d92d",      // claim()
    earned: "0x008cc262",     // earned(address)
    staked: "0x98807d84",     // staked(address)
    balanceOf: "0x70a08231",  // balanceOf(address)
    allowance: "0xdd62ed3e",  // allowance(address,address)
    approve: "0x095ea7b3"     // approve(address,uint256)
  };
  function word(v) { // BigInt -> 32-byte hex word (F11: range-checked)
    if (typeof v !== "bigint" || v < 0n || v >= (1n << 256n))
      throw new RangeError("word out of uint256 range: " + v);
    var h = v.toString(16);
    while (h.length < 64) h = "0" + h;
    return h;
  }
  function addrWord(a) { return "000000000000000000000000" + a.toLowerCase().replace(/^0x/, ""); }
  function parseUnits(str, decimals) { // "1.25" -> BigInt wad; null if invalid
    if (typeof str !== "string") str = String(str == null ? "" : str);
    str = str.trim();
    if (!/^\d*(\.\d*)?$/.test(str) || str === "" || str === ".") return null;
    if (str.length > 100) return null; // F11: unbounded digits refused
    var parts = str.split("."), whole = parts[0] || "0", frac = (parts[1] || "");
    if (frac.length > decimals) return null;
    while (frac.length < decimals) frac += "0";
    return BigInt(whole) * (10n ** BigInt(decimals)) + BigInt(frac || "0");
  }
  function fmtUnits(v, decimals, dp) { // BigInt -> trimmed decimal string
    var neg = v < 0n; if (neg) v = -v;
    var s = v.toString();
    while (s.length <= decimals) s = "0" + s;
    var whole = s.slice(0, s.length - decimals), frac = s.slice(s.length - decimals);
    frac = frac.slice(0, dp == null ? 6 : dp).replace(/0+$/, "");
    return (neg ? "-" : "") + whole + (frac ? "." + frac : "");
  }
  function fmtEth(wei) { return fmtUnits(wei, 18, 6) + " ETH"; }

  /* ---- keccak-256 (artifact ids from free text; verified vs selectors) ---- */
  function keccak256Hex(bytes) {
    var RC = [0x0000000000000001n,0x0000000000008082n,0x800000000000808an,0x8000000080008000n,
      0x000000000000808bn,0x0000000080000001n,0x8000000080008081n,0x8000000000008009n,
      0x000000000000008an,0x0000000000000088n,0x0000000080008009n,0x000000008000000an,
      0x000000008000808bn,0x800000000000008bn,0x8000000000008089n,0x8000000000008003n,
      0x8000000000008002n,0x8000000000000080n,0x000000000000800an,0x800000008000000an,
      0x8000000080008081n,0x8000000000008080n,0x0000000080000001n,0x8000000080008008n];
    var R = [[0,36,3,41,18],[1,44,10,45,2],[62,6,43,15,61],[28,55,25,21,56],[27,20,39,8,14]];
    var M = (1n << 64n) - 1n, rate = 136, s = [];
    for (var i = 0; i < 25; i++) s.push(0n);
    function rol(x, n) { return n ? (((x << BigInt(n)) | (x >> BigInt(64 - n))) & M) : x; }
    var padded = bytes.slice(); padded.push(0x01);
    while (padded.length % rate !== rate - 1) padded.push(0);
    padded.push(0x80);
    for (var off = 0; off < padded.length; off += rate) {
      for (var lane = 0; lane < rate / 8; lane++) {
        var v = 0n;
        for (var b = 7; b >= 0; b--) v = (v << 8n) | BigInt(padded[off + lane * 8 + b]);
        s[lane] ^= v;
      }
      for (var rnd = 0; rnd < 24; rnd++) {
        var c = [], d = [], bb = [];
        for (var x = 0; x < 5; x++) c[x] = s[x] ^ s[x + 5] ^ s[x + 10] ^ s[x + 15] ^ s[x + 20];
        for (var x2 = 0; x2 < 5; x2++) d[x2] = c[(x2 + 4) % 5] ^ rol(c[(x2 + 1) % 5], 1);
        for (var x3 = 0; x3 < 5; x3++) for (var y = 0; y < 5; y++) s[x3 + 5 * y] ^= d[x3];
        for (var x4 = 0; x4 < 5; x4++) for (var y2 = 0; y2 < 5; y2++)
          bb[y2 + 5 * ((2 * x4 + 3 * y2) % 5)] = rol(s[x4 + 5 * y2], R[x4][y2]);
        for (var x5 = 0; x5 < 5; x5++) for (var y3 = 0; y3 < 5; y3++)
          s[x5 + 5 * y3] = bb[x5 + 5 * y3] ^ ((~bb[(x5 + 1) % 5 + 5 * y3]) & bb[(x5 + 2) % 5 + 5 * y3]) & M;
        s[0] ^= RC[rnd];
      }
    }
    var out = "";
    for (var lane2 = 0; lane2 < 4; lane2++)
      for (var b2 = 0; b2 < 8; b2++)
        out += Number((s[lane2] >> BigInt(b2 * 8)) & 255n).toString(16).padStart(2, "0");
    return out;
  }

  /* Magnet sponsor derivation (canonical, stage1/MAGNET.md):
     btih v2 (SHA-256 infohash, 64 hex) -> artifactId = infohash itself.
     btih v1 (SHA-1 infohash, 40 hex or 32 base32) ->
       artifactId = keccak256("modelnet:btih:v1:" || raw 20 infohash bytes).
     Hybrid magnets prefer v2. Stored manifestURI is the canonical magnet
     (xt + dn only; trackers/peers stripped for length + privacy). */
  function base32ToHex(s) {
    var alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", bits = 0, val = 0, out = "";
    s = String(s).toUpperCase();
    for (var i = 0; i < s.length; i++) {
      var idx = alpha.indexOf(s[i]); if (idx < 0) return null;
      val = (val << 5) | idx; bits += 5;
      if (bits >= 8) { bits -= 8; out += ((val >> bits) & 255).toString(16).padStart(2, "0"); }
    }
    return out;
  }
  function parseMagnet(uri) {
    var t = String(uri || "").trim();
    if (!/^magnet:\?/i.test(t)) return null;
    var params = {};
    t.slice(8).split("&").forEach(function (kv) {
      var eq = kv.indexOf("="); if (eq < 0) return;
      var k = kv.slice(0, eq).toLowerCase(), v = kv.slice(eq + 1);
      try { v = decodeURIComponent(v.replace(/\+/g, " ")); } catch (e) {}
      (params[k] = params[k] || []).push(v);
    });
    var v1 = null, v2 = null;
    (params.xt || []).forEach(function (xt) {
      var m;
      if ((m = /^urn:btih:([0-9a-fA-F]{40})$/.exec(xt))) v1 = m[1].toLowerCase();
      else if ((m = /^urn:btih:([A-Za-z2-7]{32})$/.exec(xt))) v1 = base32ToHex(m[1]);
      else if ((m = /^urn:btih:([0-9a-fA-F]{64})$/.exec(xt))) v2 = m[1].toLowerCase();
    });
    if (!v1 && !v2) return { error: "Magnet has no valid btih v1/v2 infohash (xt=urn:btih:...)." };
    var artifactId, version;
    if (v2) { artifactId = "0x" + v2; version = 2; }
    else {
      var raw = Array.from(new TextEncoder().encode("modelnet:btih:v1:"));
      for (var i = 0; i < 40; i += 2) raw.push(parseInt(v1.slice(i, i + 2), 16));
      artifactId = "0x" + keccak256Hex(raw); version = 1;
    }
    var dn = (params.dn || [])[0] || "";
    var canonical = "magnet:?xt=urn:btih:" + (v2 || v1) +
      (v2 && v1 ? "&xt=urn:btih:" + v1 : "") +
      (dn ? "&dn=" + encodeURIComponent(dn) : "");
    return { artifactId: artifactId, version: version, v1: v1, v2: v2, dn: dn, canonical: canonical };
  }
  function artifactIdBytes32(input) {
    var mg = parseMagnet(input);
    if (mg && mg.artifactId) return mg.artifactId;
    var t = String(input || "").trim();
    if (/^0x[0-9a-fA-F]{64}$/.test(t)) return t.toLowerCase();
    if (!t) return null;
    var bytes = Array.from(new TextEncoder().encode(t));
    return "0x" + keccak256Hex(bytes);
  }
  function encodeSponsor(idHex, uri) {
    var uriBytes = Array.from(new TextEncoder().encode(uri || ""));
    var data = SEL.sponsor + idHex.slice(2) + word(64n) + word(BigInt(uriBytes.length));
    var hex = uriBytes.map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
    while (hex.length % 64) hex += "0";
    return data + hex;
  }

  /* ---- live auction state from chain (sold/remaining/spotPrice) ---- */
  function pollChain() {
    if (!launched() || isZero(CFG.contracts.VRGDA_AUCTION)) return;
    var auc = CFG.contracts.VRGDA_AUCTION;
    Promise.all([
      ethCall(auc, SEL.sold), ethCall(auc, SEL.remaining), ethCall(auc, SEL.spotPrice)
    ]).then(function (r) {
      liveAuctionState.sold = Number(BigInt(r[0])) / 1e18;
      liveAuctionState.remaining = Number(BigInt(r[1])) / 1e18;
      liveAuctionState.spotWei = BigInt(r[2]);
      liveAuctionState.rpcDown = false;
      updateAuction();
    }).catch(function () {
      liveAuctionState.rpcDown = true;
      var st = $("auc-status");
      if (st) st.textContent = "RPC DOWN — LAST KNOWN VALUES";
    });
  }

  /* ================= TX ENGINE =================
   * Every send: preflight (live? wallet? account? chain?) -> simulate
   * (eth_call, surfaces revert reason before the wallet prompt) ->
   * Win95 confirm -> wallet prompt -> pending -> receipt poll ->
   * success / reverted / rejected / error dialog. Plain language. */
  function revertReason(err) {
    var data = err && err.rpcError && err.rpcError.data;
    if (typeof data === "string" && data.indexOf("0x08c379a0") === 0) {
      try {
        var len = parseInt(data.slice(74, 138), 16);
        var hex = data.slice(138, 138 + len * 2), out = "";
        for (var i = 0; i < hex.length; i += 2) out += String.fromCharCode(parseInt(hex.substr(i, 2), 16));
        if (out) return out;
      } catch (e) { /* fall through */ }
    }
    return (err && err.message) || "unknown error";
  }
  function isUserReject(err) { return err && (err.code === 4001 || /reject|denied/i.test(err.message || "")); }

  /* ---- tx-flow mutex + generation token (F9) ----
   * One flow at a time, from first async read to final receipt.
   * Every async callback checks its generation: a cancelled or
   * superseded flow can never reopen the dialog or send. Cancel
   * during pre-send stages (quote / allowance / simulation / confirm)
   * is real: it invalidates the generation and frees the mutex. */
  var txFlow = { active: false, gen: 0, stage: null };
  function beginFlow() {
    if (txFlow.active) {
      // Never overwrite the active flow's own dialog. Only speak up
      // when its dialog may be hidden (pending / waiting stages).
      if (txFlow.stage === "pending" || txFlow.stage === "waiting-wallet")
        dlg("Transaction already in progress",
          "Another transaction is already in flight. Wait for its result — " +
          "this terminal never runs two sends at once.");
      return null;
    }
    txFlow.active = true;
    txFlow.stage = "starting";
    return ++txFlow.gen;
  }
  function endFlow(gen) {
    if (gen === txFlow.gen) { txFlow.active = false; txFlow.stage = null; }
  }
  function flowAlive(gen) { return txFlow.active && gen === txFlow.gen; }
  function cancelFlow(gen) {
    if (gen === txFlow.gen) { txFlow.gen++; txFlow.active = false; txFlow.stage = null; }
  }
  function handleTxDialogClosed() {
    // X on the dialog: pre-send stages cancel the flow; waiting /
    // pending stages only hide it (result dialog still appears).
    if (!txFlow.active) return;
    if (["starting", "quote", "allowance", "checking", "confirm"].indexOf(txFlow.stage) !== -1)
      cancelFlow(txFlow.gen);
  }
  function flowDlg(gen, stage, title, msg, buttons) {
    if (!flowAlive(gen)) return false;
    txFlow.stage = stage;
    dlg(title, msg, buttons);
    return true;
  }
  function cancelBtn(gen) {
    return { label: "Cancel", fn: function () { cancelFlow(gen); } };
  }

  var COMPANION = { SEAT_STAKING: ["MNST"], MNST: ["SEAT_STAKING"] };
  function preflight(contractKey) {
    var block = txConfigBlock();
    if (block) { dlg(block.title, block.msg); return false; }
    var keys = [contractKey].concat(COMPANION[contractKey] || []);
    if (!launched() || keys.some(function (k) { return isZero(CFG.contracts[k]); })) {
      dlg("Pre-launch", PRELAUNCH_MSG); return false;
    }
    if (!window.ethereum) {
      dlg("No wallet detected",
        "No wallet was found in this browser, so nothing can be signed.\n\n" +
        "Open this page inside a wallet browser (or install a wallet extension), then tap Connect. " +
        "The terminal works read-only without one.");
      return false;
    }
    if (!account) {
      dlg("Wallet not connected",
        "Connect a wallet first — the Connect button is in the taskbar at the bottom right.",
        [{ label: "Connect now", primary: true, fn: function () { var b = $("connect-btn"); if (b) b.click(); } },
         { label: "Cancel" }]);
      return false;
    }
    if (chainId === null) {
      // F4 fail-closed: connected-but-chain-unknown never passes.
      window.ethereum.request({ method: "eth_chainId" }).then(function (cid) {
        chainId = cid; updateWalletUI();
      }).catch(function () { /* stays null, stays blocked */ });
      dlg("Chain unknown — nothing sent",
        "Your wallet is connected but this terminal could not read which chain it is on, " +
        "so the transaction was refused.\n\nReconnect the wallet, confirm it is on " +
        CFG.chainName + " (chain " + CFG.chainId + "), then try again.");
      return false;
    }
    if (parseInt(chainId, 16) !== CFG.chainId) {
      wrongChainDlg(); return false;
    }
    return true;
  }
  function wrongChainDlg() {
    dlg("Wrong network",
      "Your wallet is on chain " + parseInt(chainId, 16) + ", but ModelNet is on " +
      CFG.chainName + " (chain " + CFG.chainId + ").\n\nNothing was sent. Switch networks and try again.",
      [{ label: "Switch network", primary: true, fn: switchChain }, { label: "Cancel" }]);
  }
  function switchChain() {
    window.ethereum.request({
      method: "wallet_switchEthereumChain",
      params: [{ chainId: "0x" + CFG.chainId.toString(16) }]
    }).then(function () {
      return window.ethereum.request({ method: "eth_chainId" });
    }).then(function (cid) {
      chainId = cid; updateWalletUI(); updateAuction(); pollChain(); refreshStake();
      if (parseInt(cid, 16) === CFG.chainId)
        dlg("Network switched", "You are on " + CFG.chainName + " now. Tap the action again to continue.");
      else wrongChainDlg();
    }).catch(function (err) {
      dlg("Switch failed", isUserReject(err)
        ? "You rejected the network switch in your wallet. Nothing was sent."
        : "The wallet could not switch to " + CFG.chainName + ": " + revertReason(err) +
          "\n\nSwitch manually in your wallet, then try again.");
    });
  }

  function rpcFailureDlg(gen, err, what) {
    endFlow(gen);
    if (err && err.rpcDisagreement) {
      dlg("RPC endpoints disagree — nothing sent",
        "Independent Ethereum RPC endpoints gave different answers for " + what +
        ", so this terminal refused to proceed on a possibly lying read.\n\n" +
        "Wait a few seconds and try again. If it persists, do not transact from " +
        "this page until the endpoints agree.");
    } else if (err && err.rpcError) {
      dlg("This would fail on-chain",
        "The contract rejected this in simulation, so no wallet prompt was opened and nothing was spent.\n\nReason: " +
        revertReason(err));
    } else {
      dlg("Network unreachable",
        "Could not reach Ethereum RPC endpoints to check this transaction, so nothing was sent.\n\n" +
        "Check your connection and try again. Your funds are untouched.");
    }
  }

  // opts: {to, data, valueWei(BigInt), title, confirmMsg, successMsg,
  //        flowGen?, expectBoolReturn?, onSuccess?}
  // Simulation + eth_getCode are quorum reads (F5/F7): a codeless or
  // substituted target, a revert, or RPC disagreement all abort here,
  // before the confirm dialog ever opens.
  function sendTx(opts) {
    var gen = opts.flowGen != null ? opts.flowGen : beginFlow();
    if (gen === null) return;
    opts.flowGen = gen;
    opts.simAccount = account;
    opts.simChainId = CFG.chainId;
    flowDlg(gen, "checking", "Checking…",
      "Simulating the transaction against the live contract first — " +
      "if it would fail, you will see why before your wallet opens.",
      [cancelBtn(gen)]);
    Promise.all([
      rpcQuorum({ method: "eth_getCode", params: [opts.to, "latest"] }),
      ethCallQuorum(opts.to, opts.data, account, opts.valueWei)
    ]).then(function (r) {
      if (!flowAlive(gen)) return;
      var code = r[0].result, sim = r[1];
      if (!code || code === "0x" || code === "0x0") {
        endFlow(gen);
        dlg("No contract at target — nothing sent",
          "eth_getCode returned no code at\n" + opts.to + "\n\n" +
          "That is not a deployed ModelNet contract on this chain. The transaction " +
          "was refused. Verify addresses in Canonical Addresses against the canonical repo.");
        return;
      }
      if (opts.expectBoolReturn) {
        // F7: a non-reverting approve returning false is a failure.
        // Empty return (non-standard ERC-20) is accepted; word 1 only.
        var ret = sim.result;
        if (ret && ret !== "0x" && BigInt(ret) !== 1n) {
          endFlow(gen);
          dlg("Approval would not take effect — nothing sent",
            "Simulation of the token approval returned " + ret + " instead of true, " +
            "so no wallet prompt was opened.\n\nToken: " + opts.to);
          return;
        }
      }
      var note = (r[0].singleSource || sim.singleSource)
        ? "\n\nNote: only one RPC endpoint answered the pre-send checks."
        : "\n\nPre-send checks agreed across " + Math.max(r[0].sources, sim.sources) + " RPC endpoints.";
      flowDlg(gen, "confirm", opts.title, opts.confirmMsg + note, [
        { label: "Confirm in wallet", primary: true, fn: function () { doSend(opts); } },
        cancelBtn(gen)
      ]);
    }).catch(function (err) {
      if (!flowAlive(gen)) return;
      rpcFailureDlg(gen, err, "the pre-send simulation");
    });
  }
  function doSend(opts) {
    var gen = opts.flowGen;
    if (!flowAlive(gen)) return;
    txFlow.stage = "waiting-wallet";
    dlg("Waiting for wallet…", "Re-checking account and chain, then confirming in your wallet. " +
      "Nothing moves until you approve it there.", [{ label: "Waiting…" }]);
    // F4 TOCTOU: re-validate chain + account immediately before send,
    // against the account/chain the simulation ran under. Any drift
    // (wallet switched account/chain while the confirm sat open)
    // aborts — the same calldata must never land elsewhere.
    Promise.all([
      window.ethereum.request({ method: "eth_chainId" }),
      window.ethereum.request({ method: "eth_accounts" })
    ]).then(function (r) {
      if (!flowAlive(gen)) return null;
      var freshChain = parseInt(r[0], 16);
      var freshAccount = (r[1] && r[1][0]) || null;
      var block = txConfigBlock();
      var targetKnown = Object.keys(CFG.contracts || {}).some(function (k) {
        return String(CFG.contracts[k]).toLowerCase() === String(opts.to).toLowerCase();
      });
      if (block || !launched() || !targetKnown ||
          freshChain !== CFG.chainId || freshChain !== opts.simChainId ||
          !freshAccount || !opts.simAccount ||
          freshAccount.toLowerCase() !== String(opts.simAccount).toLowerCase()) {
        account = freshAccount; chainId = r[0];
        updateWalletUI(); updateAuction(); pollChain(); refreshStake();
        endFlow(gen);
        dlg("Wallet or config changed — nothing sent",
          "The account, chain, or config changed between simulation and send, so this " +
          "terminal refused to send a transaction simulated under different conditions.\n\n" +
          (block ? block.msg + "\n\n" : "") +
          "Check the wallet is on " + CFG.chainName + " (chain " + CFG.chainId +
          ") with the account you intended, then tap the action again to re-simulate.");
        return null;
      }
      account = freshAccount; chainId = r[0];
      var tx = { from: freshAccount, to: opts.to, data: opts.data,
                 chainId: "0x" + CFG.chainId.toString(16) };
      if (opts.valueWei && opts.valueWei > 0n) tx.value = "0x" + opts.valueWei.toString(16);
      return window.ethereum.request({ method: "eth_sendTransaction", params: [tx] });
    }).then(function (hash) {
      if (!hash || !flowAlive(gen)) return;
      rememberPendingTx(hash, opts.title);
      flowDlg(gen, "pending", "Transaction pending",
        "Sent. Waiting for it to be mined and confirmed…\n\nTx: " + hash +
        "\n\nYou can close this — the result dialog will still appear.",
        [{ label: "Hide" }]);
      pollReceipt(hash, opts, 0);
    }).catch(function (err) {
      if (!flowAlive(gen)) return;
      endFlow(gen);
      if (isUserReject(err)) {
        dlg("Rejected in wallet", "You rejected the transaction in your wallet. Nothing was sent and nothing was spent.");
      } else if (/insufficient funds/i.test(err.message || "")) {
        dlg("Not enough ETH", "Your wallet does not hold enough ETH for this amount plus gas. Nothing was sent.");
      } else {
        dlg("Send failed", "The wallet could not send this transaction.\n\n" + revertReason(err) +
          "\n\nNothing was spent. Try again, or check the contract address in Canonical Addresses.");
      }
    });
  }
  // F11: pending-tx note across reloads (hash + title only, no secrets).
  function rememberPendingTx(hash, title) {
    try {
      localStorage.setItem("modelnet-pending-tx",
        JSON.stringify({ hash: hash, title: title, at: Date.now() }));
    } catch (e) { /* private mode etc: note is best-effort */ }
  }
  function forgetPendingTx(hash) {
    try {
      var raw = localStorage.getItem("modelnet-pending-tx");
      if (raw && JSON.parse(raw).hash === hash)
        localStorage.removeItem("modelnet-pending-tx");
    } catch (e) { /* ignore */ }
  }
  function pollReceipt(hash, opts, tries) {
    var gen = opts.flowGen;
    if (!flowAlive(gen)) return;
    var viaWallet = window.ethereum
      ? window.ethereum.request({ method: "eth_getTransactionReceipt", params: [hash] })
      : Promise.reject(new Error("no wallet"));
    viaWallet.catch(function () {
      return rpcCall({ method: "eth_getTransactionReceipt", params: [hash] })
        .then(function (j) { return j.result; });
    }).then(function (rcpt) {
      if (!flowAlive(gen)) return;
      if (!rcpt) {
        if (tries > 90) {
          endFlow(gen);
          dlg("Still pending", "No receipt after ~3 minutes. The transaction may still mine.\n\nTx: " + hash +
            "\n\nCheck it in your wallet before retrying — retrying could double-spend.");
          return;
        }
        setTimeout(function () { pollReceipt(hash, opts, tries + 1); }, 2000);
        return;
      }
      // F5: 0-confirmation "Success" is a reorg away from fiction.
      // Require the chain head to be at least receipt block + 1.
      var rcptBlock = rcpt.blockNumber != null ? parseInt(rcpt.blockNumber, 16) : null;
      var headP = window.ethereum
        ? window.ethereum.request({ method: "eth_blockNumber" })
            .catch(function () {
              return rpcCall({ method: "eth_blockNumber", params: [] })
                .then(function (j) { return j.result; });
            })
        : rpcCall({ method: "eth_blockNumber", params: [] })
            .then(function (j) { return j.result; });
      return headP.then(function (headHex) {
        if (!flowAlive(gen)) return;
        var head = parseInt(headHex, 16);
        if (rcptBlock === null || !(head >= rcptBlock + 1)) {
          if (!opts._confirmingShown) {
            opts._confirmingShown = true;
            flowDlg(gen, "pending", "Mined — confirming…",
              "The transaction is mined and waiting for 1 confirmation before this " +
              "terminal calls it final.\n\nTx: " + hash, [{ label: "Hide" }]);
          }
          if (tries > 150) {
            endFlow(gen);
            dlg("Cannot confirm", "Mined, but 1 confirmation could not be verified.\n\nTx: " + hash +
              "\n\nCheck your wallet before retrying.");
            return;
          }
          setTimeout(function () { pollReceipt(hash, opts, tries + 1); }, 2000);
          return;
        }
        forgetPendingTx(hash);
        endFlow(gen);
        if (rcpt.status === "0x1" || rcpt.status === 1) {
          dlg("Success", opts.successMsg + "\n\nTx: " + hash);
          pollChain(); refreshStake(); fetchLeaderboard();
          if (opts.onSuccess) opts.onSuccess();
        } else {
          dlg("Transaction reverted",
            "The transaction was mined but the contract reverted it. No seats/ETH moved, " +
            "but the gas fee is spent.\n\nTx: " + hash);
        }
      }).catch(function () {
        if (!flowAlive(gen)) return;
        if (tries > 150) {
          endFlow(gen);
          dlg("Cannot confirm", "Sent, but no RPC could confirm the result.\n\nTx: " + hash +
            "\n\nCheck your wallet before retrying.");
          return;
        }
        setTimeout(function () { pollReceipt(hash, opts, tries + 1); }, 2000);
      });
    }).catch(function () {
      if (!flowAlive(gen)) return;
      if (tries > 90) {
        endFlow(gen);
        dlg("Cannot confirm", "Sent, but no RPC could confirm the result.\n\nTx: " + hash +
          "\n\nCheck your wallet before retrying.");
        return;
      }
      setTimeout(function () { pollReceipt(hash, opts, tries + 1); }, 2000);
    });
  }

  /* ================= BUY ================= */
  step("buy", function () {
    on("auc-buy-btn", "click", function () {
      if (!preflight("VRGDA_AUCTION")) return;
      var qtyWad = parseUnits(($("auc-qty") || {}).value, 18);
      if (!qtyWad || qtyWad <= 0n) {
        dlg("Enter a quantity", "Type how many seats you want (fractions are fine — a seat is divisible), then tap Buy Seats.");
        return;
      }
      var inventoryWad = BigInt(CFG.auction.auctionInventory) * (10n ** 18n);
      if (qtyWad > inventoryWad) {
        dlg("Exceeds auction inventory",
          "Only " + CFG.auction.auctionInventory + " seats are for sale in the auction " +
          "(founder vesting and the seeder carve are not). Enter a smaller quantity.");
        return;
      }
      var auc = CFG.contracts.VRGDA_AUCTION;
      var gen = beginFlow(); if (gen === null) return;
      flowDlg(gen, "quote", "Getting live quote…",
        "Reading the exact price from the auction contract (quorum across RPC endpoints)…",
        [cancelBtn(gen)]);
      ethCallQuorum(auc, SEL.quote + word(qtyWad)).then(function (q) {
        if (!flowAlive(gen)) return;
        var hex = q.result;
        if (!/^0x[0-9a-fA-F]{64}$/.test(hex || "")) {
          endFlow(gen);
          dlg("Quote malformed — nothing sent",
            "The auction quote came back in an unexpected shape, so nothing was sent.");
          return;
        }
        var cost = BigInt(hex);
        var maxCost = cost + cost / 50n; // +2% slippage cap, excess refunded by contract
        var deadline = BigInt(Math.floor(Date.now() / 1000) + 600);
        sendTx({
          flowGen: gen,
          to: auc,
          data: SEL.buy + word(qtyWad) + word(maxCost) + word(deadline),
          valueWei: maxCost,
          title: "Buy seats?",
          confirmMsg: "Buy " + fmtUnits(qtyWad, 18, 6) + " MNST seat(s)\n" +
            "Live quote: " + fmtEth(cost) + "\n" +
            "You send at most: " + fmtEth(maxCost) + " (quote + 2% cap — any excess is refunded by the contract in the same transaction)\n" +
            "Contract: " + auc + "\n\n" +
            DOCTRINE + " This is a plain ETH payment.",
          successMsg: "Seats bought: " + fmtUnits(qtyWad, 18, 6) + " MNST is in your wallet."
        });
      }).catch(function (err) {
        if (!flowAlive(gen)) return;
        rpcFailureDlg(gen, err, "the buy quote");
      });
    });
  });

  /* ================= SPONSOR / WITHDRAW ================= */
  step("sponsor", function () {
    on("sp-btn", "click", function () {
      if (!preflight("SPONSOR_VAULT")) return;
      var idRaw = ($("sp-id") || {}).value || "";
      var id = artifactIdBytes32(idRaw);
      if (!id) {
        dlg("Which artifact?", "Enter an artifact id first — a 64-character hash (0x…) or any name; " +
          "a name is hashed to an id on this device and shown to you before sending.");
        return;
      }
      var ethWei = parseUnits(($("sp-eth") || {}).value, 18);
      var minWei = parseUnits(String((CFG.sponsorship && CFG.sponsorship.minEth) || 0.005), 18);
      if (!ethWei || ethWei <= 0n) {
        dlg("Enter an amount", "Type how much ETH to sponsor with. Minimum is " + fmtEth(minWei) + ".");
        return;
      }
      if (ethWei < minWei) {
        dlg("Below minimum", "Minimum sponsorship is " + fmtEth(minWei) + ". You entered " + fmtEth(ethWei) + ".");
        return;
      }
      var uri = (($("sp-uri") || {}).value || "").trim();
      var magnet = parseMagnet(uri) || parseMagnet(idRaw);
      if (magnet && magnet.error) { dlg("Magnet refused", magnet.error); return; }
      if (magnet) { uri = magnet.canonical; id = magnet.artifactId; }
      // F11: URI is stored on-chain and rendered by indexers/frontends
      // later — cap it and allowlist schemes here so a javascript:/data:
      // payload can never ride the canonical UI into someone else's href.
      if (uri && (uri.length > 256 || /[\s\u0000-\u001f\u007f]/.test(uri) ||
          !/^(https:\/\/|ipfs:\/\/)/.test(uri))) {
        dlg("Manifest URI refused",
          "Manifest URI must be empty, or an https://, ipfs://, or magnet:?xt=urn:btih: URI of at most " +
          "256 characters with no spaces. Other schemes (javascript:, data:, …) " +
          "are refused because this string is stored on-chain.");
        return;
      }
      var fee = ethWei * 3n / 100n, net = ethWei - fee;
      var lockDays = (CFG.sponsorship && CFG.sponsorship.lockDays) || 111;
      sendTx({
        to: CFG.contracts.SPONSOR_VAULT,
        data: encodeSponsor(id, uri),
        valueWei: ethWei,
        title: "Sponsor artifact?",
        confirmMsg: "Sponsor " + fmtEth(ethWei) + "\n" +
          "Artifact id: " + id + (idRaw.trim().toLowerCase() === id ? "" : " (hashed from \"" + idRaw.trim() + "\")") + "\n" +
          (uri ? "Manifest URI: " + uri + "\n" : "") +
          (magnet ? "Magnet: btih v" + magnet.version + (magnet.dn ? " \"" + magnet.dn + "\"" : "") + " — artifact id derived per stage1/MAGNET.md\n" : "") +
          "Fee (3%, non-refundable): " + fmtEth(fee) + "\n" +
          "Escrowed: " + fmtEth(net) + ", locked " + lockDays + " days\n" +
          "Contract: " + CFG.contracts.SPONSOR_VAULT + "\n\n" +
          "Warning: topping up later re-locks your WHOLE position for another " + lockDays + " days. " +
          DOCTRINE,
        successMsg: "Sponsorship escrowed: " + fmtEth(net) + " locked for " + lockDays + " days."
      });
    });
    ["sp-uri", "sp-id"].forEach(function (fid) {
      var el = $(fid); if (!el) return;
      el.addEventListener("input", function () {
        var out = $("sp-magnet-note"); if (!out) return;
        var mg = parseMagnet(($("sp-uri") || {}).value) || parseMagnet(($("sp-id") || {}).value);
        if (!mg) { out.textContent = ""; return; }
        if (mg.error) { out.textContent = "⚠ " + mg.error; return; }
        out.textContent = "🧲 Magnet btih v" + mg.version + (mg.dn ? " \"" + mg.dn + "\"" : "") +
          " → artifactId " + mg.artifactId + " · stored as " + mg.canonical;
        var idEl = $("sp-id"); if (idEl && parseMagnet(idEl.value)) idEl.value = mg.artifactId;
      });
    });
    on("sp-withdraw-btn", "click", function () {
      if (!preflight("SPONSOR_VAULT")) return;
      var id = artifactIdBytes32(($("sp-id") || {}).value || "");
      if (!id) {
        dlg("Which artifact?", "Enter the artifact id you sponsored, then tap Withdraw. " +
          "Withdrawal is all-or-nothing and only after the 111-day lock ends.");
        return;
      }
      sendTx({
        to: CFG.contracts.SPONSOR_VAULT,
        data: SEL.withdraw + id.slice(2),
        valueWei: 0n,
        title: "Withdraw sponsorship?",
        confirmMsg: "Withdraw your full escrowed position for artifact\n" + id +
          "\nContract: " + CFG.contracts.SPONSOR_VAULT +
          "\n\nOnly works after the lock has ended. The 3% fee is not refunded. " + DOCTRINE,
        successMsg: "Sponsorship withdrawn to your wallet."
      });
    });
  });

  /* ================= STAKE / UNSTAKE / CLAIM ================= */
  function refreshStake() {
    if (!launched() || !account || isZero(CFG.contracts.SEAT_STAKING) || isZero(CFG.contracts.MNST)) return;
    var stk = CFG.contracts.SEAT_STAKING;
    Promise.all([
      ethCall(CFG.contracts.MNST, SEL.balanceOf + addrWord(account)),
      ethCall(stk, SEL.staked + addrWord(account)),
      ethCall(stk, SEL.earned + addrWord(account))
    ]).then(function (r) {
      set("stk-balance", fmtUnits(BigInt(r[0]), 18, 6) + " MNST");
      set("stk-staked", fmtUnits(BigInt(r[1]), 18, 6) + " MNST");
      set("stk-earned", fmtEth(BigInt(r[2])));
    }).catch(function () {
      set("stk-earned", "RPC down — unknown");
    });
  }
  step("stake", function () {
    function amtOrDlg() {
      var v = parseUnits(($("stk-amt") || {}).value, 18);
      if (!v || v <= 0n) {
        dlg("Enter an amount", "Type how many MNST seats first. Minimum stake is " +
          ((CFG.staking && CFG.staking.minStakeMnst) || 0.1) + " MNST.");
        return null;
      }
      return v;
    }
    on("stk-stake-btn", "click", function () {
      if (!preflight("SEAT_STAKING")) return;
      var amt = amtOrDlg(); if (!amt) return;
      var minWei = parseUnits(String((CFG.staking && CFG.staking.minStakeMnst) || 0.1), 18);
      if (amt < minWei) {
        dlg("Below minimum stake", "Minimum stake is " + fmtUnits(minWei, 18, 6) + " MNST per stake.");
        return;
      }
      if (amt > BigInt(CFG.auction.supply) * (10n ** 18n)) {
        dlg("Exceeds seat supply", "There are only " + CFG.auction.supply +
          " MNST seats in existence. Enter a smaller amount.");
        return;
      }
      var stk = CFG.contracts.SEAT_STAKING;
      var gen = beginFlow(); if (gen === null) return;
      flowDlg(gen, "allowance", "Checking approval…",
        "Reading your current MNST approval for the staking contract (quorum across RPC endpoints)…",
        [cancelBtn(gen)]);
      ethCallQuorum(CFG.contracts.MNST, SEL.allowance + addrWord(account) + addrWord(stk))
        .then(function (q) {
          if (!flowAlive(gen)) return;
          var allowance = BigInt(q.result);
          var doStake = function () {
            sendTx({
              flowGen: gen,
              to: stk, data: SEL.stake + word(amt), valueWei: 0n,
              title: "Stake seats?",
              confirmMsg: "Stake " + fmtUnits(amt, 18, 6) + " MNST\nContract: " + stk +
                "\nToken: " + CFG.contracts.MNST +
                "\n\nNo lockup — unstake anytime. Rewards drip over 30 days. " + DOCTRINE,
              successMsg: "Staked " + fmtUnits(amt, 18, 6) + " MNST. You are earning ETH fees."
            });
          };
          var doApproveExact = function () {
            // The ONE approval this frontend ever requests: exact amount.
            sendTx({
              flowGen: gen, expectBoolReturn: true,
              to: CFG.contracts.MNST, data: SEL.approve + addrWord(stk) + word(amt), valueWei: 0n,
              title: "Approve exact amount?",
              confirmMsg: "Staking moves your MNST into the staking contract, which needs a token approval.\n\n" +
                "Approve exactly " + fmtUnits(amt, 18, 6) + " MNST\n" +
                "Token: " + CFG.contracts.MNST + "\n" +
                "Spender: " + stk +
                "\n\nNot unlimited — only this amount, only this contract. " +
                "After it confirms, tap Stake again to finish. " + DOCTRINE,
              successMsg: "Approval confirmed. Tap Stake again to stake " + fmtUnits(amt, 18, 6) + " MNST."
            });
          };
          if (allowance >= amt) {
            // F11: a pre-existing effectively-unlimited allowance (set
            // by some other UI — never by this one) is surfaced, with
            // the option to cut it back to exact before staking.
            if (allowance > BigInt(CFG.auction.supply) * (10n ** 18n)) {
              flowDlg(gen, "confirm", "Unlimited approval detected",
                "Your wallet already has an effectively unlimited MNST approval to the " +
                "staking contract:\n" + stk + "\nToken: " + CFG.contracts.MNST +
                "\n\nThis terminal never requests unlimited approvals — another UI set " +
                "this. You can cut it back to exactly " + fmtUnits(amt, 18, 6) +
                " MNST first (recommended), or stake using the existing approval.",
                [{ label: "Approve exact amount instead", primary: true, fn: doApproveExact },
                 { label: "Use existing approval", fn: doStake },
                 cancelBtn(gen)]);
              return;
            }
            doStake(); return;
          }
          doApproveExact();
        })
        .catch(function (err) {
          if (!flowAlive(gen)) return;
          rpcFailureDlg(gen, err, "your current approval");
        });
    });
    on("stk-unstake-btn", "click", function () {
      if (!preflight("SEAT_STAKING")) return;
      var amt = amtOrDlg(); if (!amt) return;
      sendTx({
        to: CFG.contracts.SEAT_STAKING, data: SEL.unstake + word(amt), valueWei: 0n,
        title: "Unstake seats?",
        confirmMsg: "Unstake " + fmtUnits(amt, 18, 6) + " MNST back to your wallet.\n" +
          "Contract: " + CFG.contracts.SEAT_STAKING + "\nToken: " + CFG.contracts.MNST +
          "\n\nAccrued ETH rewards stay claimable. " + DOCTRINE,
        successMsg: "Unstaked " + fmtUnits(amt, 18, 6) + " MNST."
      });
    });
    on("stk-claim-btn", "click", function () {
      if (!preflight("SEAT_STAKING")) return;
      sendTx({
        to: CFG.contracts.SEAT_STAKING, data: SEL.claim, valueWei: 0n,
        title: "Claim ETH?",
        confirmMsg: "Claim your accrued ETH staking rewards to your wallet.\nContract: " +
          CFG.contracts.SEAT_STAKING,
        successMsg: "ETH rewards claimed to your wallet."
      });
    });
  });

  /* ================= CELLAR OF THE 1071 — raycaster =================
   * Own boot step, fully self-contained: a game bug can never kill the
   * desktop. Software raycaster into an ImageData buffer, procedural
   * textures, billboarded z-buffered sprites, torch flicker, viewmodel
   * of two long purple arms (canon: dorsal paws, toes forward, no pads). */
  step("game", function () {
    var canvas = $("game-canvas");
    if (!canvas || !canvas.getContext) return; // headless test harness: no canvas impl
    var ctx = canvas.getContext("2d");
    if (!ctx) return;
    var win = $("win-game");
    var stage = $("game-stage");
    var W = 480, H = 300, HH = H / 2;
    var img = ctx.createImageData(W, H);
    var buf32 = new Uint32Array(img.data.buffer);
    var zbuf = new Float32Array(W);

    /* ---------- map: 16x16 stone cellar ---------- */
    // 0 empty, 1 stone brick, 2 dark stone, 3 wooden door
    var map = [];
    (function () {
      var x, y, row;
      for (y = 0; y < 16; y++) {
        row = [];
        for (x = 0; x < 16; x++) {
          row.push((x === 0 || y === 0 || x === 15 || y === 15) ? 1 : 0);
        }
        map.push(row);
      }
      // inner room x6..10, y5..9 with a door in its south wall
      for (y = 5; y <= 9; y++) for (x = 6; x <= 10; x++) {
        if (x === 6 || x === 10 || y === 5 || y === 9) map[y][x] = 1;
      }
      map[9][8] = 3; // the door
      map[5][8] = 4; // eclipse altar wall (north wall of inner room)
      // dark-stone pillars
      [[4, 4], [4, 11], [11, 4], [11, 11], [3, 7], [12, 8]].forEach(function (p) {
        map[p[1]][p[0]] = 2;
      });
      map[2][15] = 5; // staircase up to the chapel (east wall)
    })();
    /* ---------- chapel map: 19x23, nave + pews + balcony tier ---------- */
    // 6 pew, 7 balcony front, 8/9/10 Domina glass L/C/R, 11 locked door,
    // 12 column, 13 chapel stone, 14 staircase down
    var chapelMap = [];
    (function () {
      var x, y, row;
      for (y = 0; y < 23; y++) {
        row = [];
        for (x = 0; x < 19; x++) row.push((x === 0 || y === 0 || x === 18 || y === 22) ? 13 : 0);
        chapelMap.push(row);
      }
      chapelMap[0][7] = 8; chapelMap[0][8] = 8; chapelMap[0][9] = 9; chapelMap[0][10] = 10; chapelMap[0][11] = 10; // stained glass, 5 wide
      chapelMap[22][9] = 14; // stairs back down
      for (y = 1; y <= 21; y++) { chapelMap[y][2] = 7; chapelMap[y][16] = 7; }
      [8, 15].forEach(function (dy) { chapelMap[dy][2] = 11; chapelMap[dy][16] = 11; });
      [6, 8, 10, 12, 14, 16].forEach(function (ry) {
        [5, 6, 7, 11, 12, 13].forEach(function (px2) { chapelMap[ry][px2] = 6; });
      });
      [5, 9, 13, 17].forEach(function (cy) { chapelMap[cy][4] = 12; chapelMap[cy][14] = 12; });
    })();
    var level = 0; // 0 cellar, 1 chapel
    function curMap() { return level === 1 ? chapelMap : map; }
    function cellAt(x, y) {
      var m = curMap();
      if (x < 0 || y < 0 || x >= m[0].length || y >= m.length) return 1;
      return m[y | 0][x | 0];
    }

    /* ---------- procedural textures (64x64) ---------- */
    function hash2(x, y) {
      var h = (x * 374761393 + y * 668265263) >>> 0;
      h = (h ^ (h >>> 13)) * 1274126177 >>> 0;
      return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
    }
    function mkTex(fn) {
      var c = document.createElement("canvas");
      if (!c || !c.getContext) return null;
      c.width = 64; c.height = 64;
      var g = c.getContext("2d");
      var d = g.createImageData(64, 64);
      var px = new Uint32Array(d.data.buffer);
      fn(px);
      return px;
    }
    function P(r, g, b, a) { return (((a == null ? 255 : a) << 24) | (b << 16) | (g << 8) | r) >>> 0; }
    function shadePx(px, i, s) {
      var r = (px[i] & 255) * s / 256 | 0, g = ((px[i] >>> 8) & 255) * s / 256 | 0, b = ((px[i] >>> 16) & 255) * s / 256 | 0;
      return P(r, g, b, (px[i] >>> 24) & 255);
    }
    function stoneTex(dark) {
      return mkTex(function (px) {
        for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
          var row = y >> 4, off = (row % 2) * 16;
          var mortar = (y % 16) < 2 || ((x + off) % 32) < 2;
          var n = hash2(x, y) * 30;
          var base = mortar ? 52 : 96 + n;
          if (dark) base *= 0.55;
          // per-brick purple-brown tint variation
          var bh = hash2((x + off) >> 5, row * 31 + (dark ? 7 : 0));
          var pr = 0.92 + 0.28 * bh, pg2 = 0.80 - 0.06 * bh, pb = 0.95 + 0.32 * bh;
          if (mortar) { pr = 0.85; pg2 = 0.72; pb = 1.05; }
          px[y * 64 + x] = P(base * pr | 0, base * pg2 | 0, base * pb | 0);
        }
      });
    }
    var texWall = stoneTex(false);
    var texWallDark = stoneTex(true);
    var texDoor = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var plank = (x % 16) < 2;
        var beam = (y >= 8 && y < 14) || (y >= 50 && y < 56);
        var n = hash2(x, y) * 22;
        var r = 110 + n, g = 72 + n * 0.6, b = 34;
        if (plank) { r = 40; g = 26; b = 12; }
        if (beam) { r = 70 + n * 0.5; g = 46; b = 22; }
        // iron studs
        if (((x - 8) % 16 < 3) && (y % 21 < 3) && !beam) { r = 90; g = 90; b = 100; }
        px[y * 64 + x] = P(r | 0, g | 0, b | 0);
      }
    });
    // sprites carry alpha (top byte 0 = transparent)
    var texBarrel = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var dx = (x - 32) / 22, dy = (y - 34) / 27;
        var q = dx * dx + dy * dy;
        if (q > 1) { px[y * 64 + x] = 0; continue; }
        var n = hash2(x, y) * 20;
        var r = 118 + n, g = 78 + n * 0.6, b = 38;
        if ((y > 16 && y < 21) || (y > 44 && y < 49)) { r = 60; g = 60; b = 66; } // iron hoops
        if ((x % 9) === 0) { r *= 0.7; g *= 0.7; b *= 0.7; } // staves
        if (y < 12) { r *= 0.75; g *= 0.75; b *= 0.75; }
        px[y * 64 + x] = P(r | 0, g | 0, b | 0);
      }
    });
    var texCrate = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        if (x < 6 || x > 57 || y < 8 || y > 59) { px[y * 64 + x] = 0; continue; }
        var n = hash2(x, y) * 18;
        var r = 128 + n, g = 96 + n * 0.7, b = 52;
        var edge = x < 10 || x > 53 || y < 12 || y > 55;
        var diag = Math.abs((x - 6) - (y - 8) * 51 / 51) < 3 || Math.abs((57 - x) - (y - 8) * 51 / 51) < 3;
        if (edge || diag) { r *= 0.65; g *= 0.65; b *= 0.65; }
        px[y * 64 + x] = P(r | 0, g | 0, b | 0);
      }
    });
    var texShard = mkTex(function (px) {
      // crystal polygon vertices (hexagonal shard, pointed ends)
      var vx = [32, 44, 40, 32, 24, 20], vy = [4, 20, 52, 62, 52, 20];
      function inside(x, y) {
        var c = false;
        for (var i = 0, j = 5; i < 6; j = i++) {
          if (((vy[i] > y) !== (vy[j] > y)) &&
              (x < (vx[j] - vx[i]) * (y - vy[i]) / (vy[j] - vy[i]) + vx[i])) c = !c;
        }
        return c;
      }
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        if (!inside(x, y)) { px[y * 64 + x] = 0; continue; }
        var facet = x < 32 ? (y < 34 ? 1.15 : 0.9) : (y < 34 ? 0.8 : 1.05);
        var core = (x - 32) * (x - 32) + (y - 32) * (y - 32) < 70 ? 1.5 : 1.0;
        var n = hash2(x, y) * 16;
        px[y * 64 + x] = P(
          Math.min(255, (123 * facet * core + n) | 0),
          Math.min(255, (47 * facet * core + n * 0.5) | 0),
          Math.min(255, (247 * facet + n) | 0));
      }
    });

    // eclipse altar wall: black sun, white corona, purple glow (canon motif).
    // open=true: corona flares, purple light spills — the eclipse opens.
    function eclipseTex(open) {
      return mkTex(function (px) {
        for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
          var row = y >> 4, off = (row % 2) * 16;
          var mortar = (y % 16) < 2 || ((x + off) % 32) < 2;
          var n = hash2(x, y) * 24;
          var base = mortar ? 40 : 74 + n;
          var r = base * 0.95, g = base * 0.78, b = base * 1.12;
          var dx = x - 32, dy = y - 27;
          var d = Math.sqrt(dx * dx + dy * dy);
          var ang = Math.atan2(dy, dx);
          // purple halo
          var halo = Math.max(0, 1 - d / (open ? 27 : 20));
          r += halo * halo * (open ? 85 : 40);
          g += halo * halo * 18;
          b += halo * halo * (open ? 135 : 70);
          if (open) { // corona rays
            var ray = Math.pow(Math.abs(Math.sin(ang * 6 + 0.4)), 8) * Math.max(0, 1 - (d - 12) / 17);
            r += ray * 150; g += ray * 70; b += ray * 230;
          }
          if (d < 11.5) { r = 4; g = 2; b = 10; }              // black sun
          else if (d < 13) { r = 255; g = 244; b = 255; }        // corona ring
          else if (d < 14.5) { r = 200; g = 140; b = 255; }
          if (open && d >= 11.5 && d < 13) { r = 255; g = 210; b = 255; }
          // carved plinth line under the eclipse
          if (y > 52 && y < 55 && x > 10 && x < 54) { r *= 0.55; g *= 0.55; b *= 0.7; }
          px[y * 64 + x] = P(Math.min(255, r | 0), Math.min(255, g | 0), Math.min(255, b | 0));
        }
      });
    }
    var texEclipse = eclipseTex(false);
    var texEclipseOpen = eclipseTex(true);
    // altar pedestal sprite; sockets light up as shards are deposited
    function altarTex(deposited) {
      return mkTex(function (px) {
        for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
          var n = hash2(x, y) * 18;
          var inTop = y >= 26 && y < 33 && x >= 8 && x < 56;
          var taper = 14 + (y - 33) * 0.22;
          var inBody = y >= 33 && y < 62 && x >= taper && x < 64 - taper;
          var inBase = y >= 58 && y < 63 && x >= 10 && x < 54;
          if (!inTop && !inBody && !inBase) { px[y * 64 + x] = 0; continue; }
          var base = inTop ? 118 + n : 88 + n;
          var r = base * 0.98, g = base * 0.8, b = base * 1.18;
          if (y === 26 || y === 58) { r *= 1.25; g *= 1.2; b *= 1.3; }
          if ((x % 16) < 2 && inBody) { r *= 0.7; g *= 0.7; b *= 0.75; }
          // 7 shard sockets across the top slab
          for (var i = 0; i < 7; i++) {
            var sx = 14 + i * 6, sy = 22;
            var dd = (x - sx) * (x - sx) + (y - sy) * (y - sy);
            if (dd < 7) {
              if (i < deposited) { r = 190; g = 90; b = 255; }
              else { r = 30; g = 22; b = 44; }
            }
          }
          px[y * 64 + x] = P(Math.min(255, r | 0), Math.min(255, g | 0), Math.min(255, b | 0));
        }
      });
    }
    // soft purple trail dot (snail slime glow)
    var texTrail = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var dx = (x - 32) / 26, dy = (y - 40) / 13;
        var q = dx * dx + dy * dy;
        if (q > 1) { px[y * 64 + x] = 0; continue; }
        var a = (1 - q) * 235;
        px[y * 64 + x] = P(215, 110, 255, a | 0);
      }
    });
    /* Canon sprites extracted from Post 07 (snail trail, 2026-11-28):
       Jimmy at the door + crystal snail, polygon/hue masked to transparency. */
    function imgTex(b64, w, h) {
      var holder = { px: null, w: w, h: h };
      var im = new Image();
      im.onload = function () {
        var c = document.createElement("canvas");
        c.width = w; c.height = h;
        var g = c.getContext("2d");
        g.drawImage(im, 0, 0, w, h);
        var d = g.getImageData(0, 0, w, h);
        holder.px = new Uint32Array(d.data.buffer);
      };
      im.src = "data:image/png;base64," + b64;
      return holder;
    }
    var jimmyTex = imgTex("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", 64, 138);
    var snailTex = imgTex("iVBORw0KGgoAAAANSUhEUgAAAMgAAACNCAMAAADFE8VzAAAB/lBMVEWTHF7fXc7lW5mwWKetNJreNJR4SHjrndr+9P5xVXNaBzL5pev1a+L9A/1hKGL3iLh8TITkYaP6o+jNMXeZXJluI13/AACQS3r3nuzLRHrtbtiTVpLqZ9qRVZJ1SXZ3SnfdXaFlLGOXGFrcVpt0Uo+mJmboZ3cAAP+wLZrfO88xISn+0v3cMp//1f6CDD2oJGRmLGWrVHDjIXf+0PUjF2drFyd8T4YA/wD//wB7T4OtOZSCUn27VsPENpXJN5H/oLFrKJs4AymcOIbILmmooq27hLYmdnYA//97N4X+i7kAagCVGSu4ibt/AP9/fwBVqlVmmZmAVX67bcC7ibrNOX7AQXn/irkAAADwaNGxOI39p/L0d9D8l/H9t/aNVpD1V632ZrLKOJPRR620RJP+xvruWs6KGFH8iO7+/P72hdHORpOrKXLSVq3+5v2WJmruSaz+1/zXaM34d+mxKov7drP1aObwR5fOZbR2FUqvNHWKSorNOan5ltN1CEn7pdltBzgAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAADxfzTXAAAAgHRSTlP9+/z6/v307gYT/xYVARj+9BVg/Rb7Afua9aKeaGFgm1phZaEVHQcBE/8IZRKa/5+kCA7cCQpZAQGhV53/XJ0KDv+hrgXiAwH+ZgIJaQICAwV7MZRhVp4A/v7+/v7+/f7+/v7+/v7+/v/+/v7+/v7+/v79/v7+/v7//v7+/f/+/xH9Pg8AACnYSURBVHjazZ2JQ9vWtu412LEBG8JMIGRumrbplLanw21Pe847wz333jcPkTUgWR4UycKDbGOMbfjX37fW3vJACNC+ntfuBsdJCeinNa+9tlBe/xorn//p1Xp+pVAovCgUVvIvXvAbvF398NnS0tLq6ldLr//JS/kVvkYxX3hZ2NjYuC/X7N39+4ffHR7+AWvp2Ze/fxDc/Y29XJAYtFT8lwSJqqo1fKgdPXP37tnR3W//8NN/+Z2D5AuMYRlydYxOJ7EDVe2rNWbRz7Du3n3wbOl3DZJfWdlQE1x8pzMD6Ri2nfT7LBZDktx5+OCnv/9OQYqv81uF+/tqJ13GTCyBmfRVQjGMBPpFKA8Pny1t/Q5B8lgrG/uduWXMVidw7L5h9LGIRKjXtzD63x1IEUp1f5+MAfffuAzS6aiB6dgJo3SSoMMgQPlnCeUXg+ysAyPWVTsAh9p/SyJY1tipmqYdJFbHCtQzUq87d799sLT0ewJBtNtXDT+jGyAx+pckwm+sjlp945hO1XGAY+aket15+E8hUX6ZpyrAxpO+EWd8VQ0C4wpjtzqdcfvNG0dVrcAGTbVdzZ2dHR2B5MHvA6T4qsAYWDW/NFJ9P7GTTqd/yQOrqvMGqx1C8diL2Y5DJEIkS6vF3xqkyBh9YCBOZEoZgOj9IOmwgaciUTtq7pg43hxXgVGjZfQTu3OEBZGsri6t/ttvC1JkDLliAeJnWL36M4l0ctU3Yh23zQ6DwAsjTOoEcvTwwYOHv7Z+/TyQPNl4itGHrWdItTKZjIr0SqqWBXGYx29SkOO2pRKJiqBSC2yykqM7d+/c+bUt5eeA7BDGjAMgo0wGHCNigVCAYlhWZzAVB4McO50Og9SMWsdUQUL5yh1YyurXvxHIeuG+OofRr40YhEWS0XVkipZlwciP3yyAHJsxNMsgK6kl5hGRUGi88+sGlJ8B8mJ9X6QcgsOAQABiqBmxdL0TBEFott+8uQTSDpEHM4jRsW14LgECmez8FiDPXjx1/RY5nzmQEYy9m0lRYsusvnnzFgiUizD4w3J0Kk/ushd+9ltI5D+//CELLSqPWjVyveCo4Y+jFILe+H5svrkKpD0mLwAjwbId2PrZr2/ttwUpvvghWyZ7KJfLI74igKh+Zm75uh+H7atAjqshPt2oEX7HyW3f4fXbSGRr/Y9lBhkBBIuUrDYTCGtWJu6o4/ZVIMcOFZCkWkZHdXS4319dJLcEKRIHLTCUR1lafo1ARvOq1RmoWu74KpC2zbrFIrGrR0IkvwFIHhzZbracFWvUAg2MpUXWLkH8ka/GcRjm2leBwEzY45GhqNXz3d8KZP0RIBpzIK1RdjSqLeqWGvsDy1pbFEnKcVy1jD5XjJ2O3f6rANn6/w1SfPkUWtXYLLdoZbPQMPxqtUCSzWS6QrVUJCsI7KHmXCURhEWVxFGjLNmp6mzs10nk/Z9Tc98SBBxuVM4q2TIgQOJmiaXlui5Iut1SqUSqBW8cI7KH6oJyzUDYB3MAUsO2c3YDyJe37uet0roVSPG9H7QW3G6jwRhSKlm3RiDuiEhg6DUIRCWQcMHe50BQmvRZvSCS4xzbyIf5q77h0uvVlY29Q7q8m2SxtLqyl/vrwYMvbwPy4oc/liO/BZBuF3biutCpVhZ65fIadcGRIQ7SLEsNc2vOVSDwwaqQiNGx2sdQrt2rs60Pl/7jo4+/qOY2bgTJ/201/zFqT+c/vszfDPIKHquL1ajXFYV+NU5crwWBpCTlbmkUU5gnzYJQwtycch0vkFiyH9mxj9vCTN7Otr5a/Z9ftNtV2/4of8OVLa1ubXzcdlBGf/SXmyXy/ssfSt1GQ1Emk8lpvX46mShK+aRc9uiCpEzKiCmQSIcFQiTz9cgCiWwQIyoeUzR5uPSWTX+zeuC0UeCb9sbK9Vf29dKDvWrVydnV6kb+mxtBXj5RFKWpTJqVSl0BBi1FaZwwCJMYLd+YalZODUNoV/UKECoX7SCwAxvLrB7njqgmeevyVv/q2HZIV3cDyN9XD0wz0DNqtbq3cqNqbb34VKG11j4+Ph/EmYlE2XQN1/Dw4npGrdWvwfkSB2wdMXFOueblgdtsGUkCFtt0TIeiyRUkq7mQjC4wbwLJrx4kncz2tu6Yufs3gbz/ggRS6oiOiG0HnQqkM7m4qEeu55ED9iCaEWuWkVgh/iP1AsnxW17LOR+bFrchqCC2LOecleuyn93KxXTndOPgReEGkP0kA5BMkPiHN4FsgaOkJkJTjk1UTonVqShMAhDRUKyV/b7qo2y3xAqhX2u5xchedc7Px+dmWBOLE/rqEVKVh6sfXgbpIMQq3TjzXfEmkMDPKNsIxZnvbgApPFG6Pq6+LVs71ABFaa43IZR6WZBYVis7QiZcg0DI0kMylFxurT1XjxAGLdM2JIlaMwI4LiZZvQQSqN1uZqSOfli5SbWChCoJVR3dAPL5i09LBq48SPWkSs1PK9YrmdPJhcKey7Lgf7vUWggsgQGQkERyLEHaVUlhjk3TUAUIfX41RyB3Hiw0If6+qpkB8gWUaY+uBymu/hkVXm00Umvq9Tbyl/eeZGGaQTCt+9pwdwGSQ10vQb2UCCSWO8p2u/BbbMYhL/bB2rnoa1WZwTTPTdiIMBKhXXBMpFsQyYIKrX5q2QlSt9i4fyOIwZtJRqJubF0H8uKJxhzJNCzgsuyOqsa6rleaRAIHjPyxVPL7ELEfd6Tf4qVBuY6dc8lBIHgXGlOQwGnru0TyeKFUXHpcCWxqgdkb10fErcd6X+3j9tn23sp1AfHlEz3g1e9QFxqBADWr3aG2bhzHRDJRImSTnAobtUyphKxLR4CPB4MBIvzgvEq2Ycol3tjcQOUP22znGOTh4/lU5asH23pAV2durF9vIn+2A7WPT8ztPbouafz6vT8nNsmDpNdRA5uvQ2yzEUlcak6URonKxlIWDpiS+dJsVSrxQNcHJu0pzIEgktSMFIR0a/dyifW3pc+aMemzufHhtQnK45zZT4K9vb37q9em8f/+RLWDJEnUGpH0k34CUXSSQE1JyE6UJpNks2p/1J3nKJUiv4JlTUHkCgUGFsQM3Tp6q1ZcfbBdMiAS/fF1IPkPD82kb++9+ApM+WtA8l89DXhnttZPaHetQ799r6uJ3PpUSSQIXA1cM1Xwhr8I4keVKIoqlTGRTA2FdYtbMASSO84BZPdyabL0Wcno2+pnq0vXataeXUv2Dmkrs3idRBBubDuBW60lRuyTLBL1++91/fsOd6upYWIPmvVJvQnb6FIkyc6D+D5kQiIZTEGkkVgzkHPkW7tHR5dEUoS5J4mtPr4+jT/MWYa9/zpfvKHU/epRziSJ0Hcli8D1w+tifa+STFSz2m47ev30ot4ASBdGMsp0L3PAUirhIsjMSAIz1ybdOoITvgSiQ2nUx9f3JjbsWrA3SwuUd2rWHqw7YWV2wTGwAlUXi6YZclX4MNR8Sv1iohAIGcmiPFi7sGKIZDyeKVdoGFOQ6vHa0dEZLP5fFlTrsY6bDYlcl6Js7RlG7vDG5kOx+N4eMtSa3/JdV8MaWFYsQXR447aI2WaFRDIsQbXUvn+JI2KQUilkkCmKbcgtLNvJoeSlPSy4rkWJxJDI/up/u1YguVqgPv7yJpD8a2gWgjiqDObY3a1o8SBOQaqyCq8OKBduQiQAUUdTO2f/y7YOEN12wGHOrF14XwMguXZVP+LwviARpLV9Uv/rBZIEmc9WbwT5ao8SRCMW8tgdDoGi64KkM8g57fYx5Suh0oRIGEStSRC/UpqCUDypqIsO2EpTFPMcuiUc8MJOXP713o0gKzkj0D6bM6N3gHy5vudQNPRiIQ9F2d3dHZYIY9AZVPRxlfabkUNqVAPDBQNEGonkmAPRxpQuTlfAXWCyEcdxjtfu7ML5Pn48y4GLtwChQR4Y0dKNNvLhoxx02Qp7GhiU0+Xl5W2gVEgoCISZM42uoU3JcNw8nShdBmHdSjnmQCqWOctUzGkqbxEIspTP4HqWVh9PHRCDJNeCFFf2k+Rg4RPeAfLvG6aFrCkawpiXl0+3t7cJpUISQdGD+g0XQf7XMUPEd3hgAoFu+cI+iKMUlSsSRBcWIj+EkRh9lki7DZBVbrN9NQX58CaQfGE/UD9bvblluvpqzzR8JFF1ksUaYkDuaHv5VEHSW2KQyrhKbRiazhhAJE2A1Pp9uIbKXLYVlQQHlEuKRADZFm8VWZyHtfXtx4JkrncIEFN7Z0Dcya/cV8nSP7wRBJolQai2rzrU99CZhC6rBBKNMBgkrNQRShD7+/1aHJEopiCVdLFI2P1CCMJI1BYydTP0qrnt7c8Wrjn/+rtcEpiDzx787RqB6Nu3kch7j6AABHK6fOZwyqvaJpFAuYhkqMDcHeJwnPGAsmDfR15Z8+dBpDSYZ0AI9Pm2HYaGSzFVZZDYHkNvF0FWD1Bk4Nu9a9thZ6Wwb332eLHYvxLkx/eeCpDGZNu2LZWHr6pQgkmTQPgiNYcxoBxqBVmwT735cskX5pGaSWkqExMGZY65EEaOIkCo6HBDe3sbGUpxZhArlKEQyMN3ZI35wv3cweqluH8lyPoTDUL3R2VlotuWBQ7LbiMAni1PKrEE0e0UJNQhknLs+6jdK/58STIFiQdjZ2xNV60lJWKHrmUiJB48e7Y1n6EAxNb/9e7VItnJF/Zyj2+zP1Jc/xQgLhKNuhLaVuwPOgjmSEpyUC6U64Ik50iQ8aBUnzQilIooEadeS4IQCgrGeMBtCXh0Tn1bJJOaBWkLkKODP8xmUAkkgSafHX377MqN+PX7ewcffnMLkJcvFc20CGRSsgNkIRmE9FzOMXNny8sQibjMQQpis0gq5XKE4j1aBMELMhtKg8PAMmQP20pBAoAYjs4jQ99Ob//S44EEufvsyu2ewsb+6q12rNb/2BAg3Ulsd+BdJxmZ9w62l5sDn5WrEptVAQKRVOr1Uolqd/w1WzkrFX9WTG/wnzWbDCaRzEBweziTfzgDQe1jMsjSO8L64a223vIv/zjUbAEyCOLmBG6lxLFQHyjLp4OBT1dKRtImBwyJDIZNhJIsat5uSZoQX34UD2TeVap07AUQkLgAMVqGGRLInRnI1mN4cqFaV854vNzIPfnwFiD59UfZRmlsebHfVTqWD81STpsVqfDLy6gVoCx4O4CtqupAr2Sap6eTeqmcTUFYGhWflEr6YWjiZZBWyyAQzxxfAkFtKkD0B1eGxJU97fHntwDZKTwtN4YhvJZfUmIr7sbV8+3t1FdtL2dgtDFfH11mJpNpNgnktFRuteCwhYnDWOKYkaTvKsV2aC2oFoEEVgpydwZSXL2v1gjk7pUgqyu5s8dbt5IIg9ieG5cVH/W64diZbWG5mV0yklgSCNdaKjWbyunFpJRttbLlRtpCiaeSqUxB0g0rkggWAonhurZ9tCgRgNT65jslkt/QP1v68jYgG1qr3OhRICkrDRqdsazKaQk5b6apbJ8un5L9EkemEgu7bza3AVKmndJyt0HC8HAXKrPQSCBREMxADBJIq2URSGBeAnm9JUCO9AefX6lZB1dtPSpvh5uN0C03BtWxFUcKdMv3a0a8zSCKsk1pyhTE96VETk8vTjdPaLe3i1DiebAvLZIUGenFQt51SEXCIEZgtNzQFEXig+k23NZ9lUGOHlwxdfP+yqMrt1DfAimsfGzG5dKg6oy9aDgpBZCJESsSRNnmSMIg8K2cr3QZZNIgkFa5VHY9V4siTYsWAkoFoXVGQnGkpTKIiIhHB0v/9noBpHJ2tHtFaM+vbC3davIBzs32sw1UTuc9FzlKjG9Wq0wAIkQyB4IiCwrUXQDxkW9ReUwg9FlpPEEgsedUi06WwEisGci/zOwXqoU4cgaQh1eAPNq63QhH4X4QQLXKY+R4Pa00gXIZteZEXHsKwrZeonaXn0rkQoBADDGXxwQiHYKwEgaZWbtPaWYCEC8FmUbxFYA4Jk3SXyWRraWvbwPyfGUf8dYvDwcAWfOIpEHdatJ4oVoTjaMcg5RQaJUazWZdgLhuC8YexxGDVCqZ1LURiTXvtmgliUU7ealEZtcMkAAgd+/ceXur9PXX70iJL4Osb+SQlHrlRsV0zkNYbVSfTJC+w2xwwU0ydsQW6bSEOTfnQMhrubEUyAJIybDTPUYr4M5pzW21XGSOjrZ7GcQgkEtNorkBmtuBBKh3vG63MXDOxz2vF2pNZdIYWIbfbQj3qxlMkBExkjRrqlonyORLriCJSgwyLUkEiNiaDox4JAbxfN8zc7uLvUYUsnbVPALJW/5pZX2rcCuQQmEP38mOGrj/KCF6XogQH+PVsEIrHpKJnGoxR5LSHAgC4sVQOylzJi9aYVQXii0TKkeQdhn4UrRhRJuQPFIIjmwWUgxVapo+fPaXpSXaH6B6Yx8gMJG3bSR/eLh0G5Cdwn0UCbaBfLyhDM1z2kEjXfDcVjnywp6mLC8rWlovIfSV2EQgkuWLYRxR1tgtx67kmHrfECC+ZzvVtoNkFNkojd6NRi3aGEVuT9PZcL9LDx5y4CjOQB4uXWr/rtwSBF/CgkBcurXNiQYrsXq9HoG4btQoewSyG8nWQixAmAQgTeIQIDKIpHtYFSvW1TGdiBkbcezWuCyuSYOnepesXT/879CvraIAMau2APmvlzgObgdSKCBIAWSEcNBVTjUn7PU8z6IZB8872dy8p1xc6PJOR5BACqIApN5AZcUgCCJRaciOTTAPTKT7tqaF0mvRFmvC0QRe2O/YqEiQkJBYJMgeg7BuFX8JSBECMSw7wNcfRdR4WzsPAeLhw9XwcTKsX9Q1qTB058vlIY0OSZCSAHEjN45EbiKS5JCaRlTtwsx5oIaclj9CKM1kaIBqMGYHzGLZEiBO1a6wSFYXasStw4Ol928BsrKyz3v+bouLJJD0xiCBcvU8TXO1zfrFRSXNPMo0jKJF5U0BslwfDkHCIDLPakIq0YC+IBLm2LMsu93mNmtgodRRlO4ops1sVQ1TEIhkVYC0x3ys4WBp0dT1g6VbuN/iykYQhshSXU6aSrSxpoGk1wtDIjlRPoFAyuSpugA5cXu4jp4bDVkiSrPRIK9Vdk/SfLHkDwwvLpfhtoABx1c9hrl7qHOUbik2EE/o7BXY1KOpSJ4VhY1wlXJ0sFC1Fw71h6u3AtnjYSqAGEarS3EDXhVCodXzThqfXFxEcVdusEUnLY9I4MuGJBECIZGUfSjWcDikqx/EZVYuj10ftHYcDmBTJUiCvDypGbWQ21VT06ciIZDAGVfokNzB1jPqX+V38kU6hnpwdCuJrCBfHOOLo0owLCLpIhbSGFCPSLxNcCgGAiOjZE9OoFu8tEb9giTSHBJJ5FK7UYOLABDYyhFzGJTbw/CaQy3kpi9hUPClup8+cjodYjg7LOQBglwrB7azu49Xn/20tUIn5VdWNg7ISxdvAYJgOKYbRSCWR5OM0C5cvTKMPG8T4qnHqIR8mnCgwpYntrQTrUwt+1OAsEiowRV5ggJ/Rq0YM1QFoUlpVEJSJ7n3nlq+zQf8ckd3dvXc3koRPidhSVWruZyu67kvcrRtmdPP2B38dFMaD4GY4guHPBhmuLAF2CRQLiZKHRyK7/plpBXQF5gCDf66J1ibdWgWgYCkAVuHsQ/xrguHERGWDwjakle6cQgBtGEo6RiBzSdHudllO/pRDqLZKLwqIEehXWMxr+Y4tqEiH7bpMNCRfnD4bGvrmUgC3g1ipnvhnNwRCV3BZDK5mFCnmqd8R3T0ArkFJbutkxPU6QxCAb4xBIgbbbJGMQSJpcEUStdHpjWuynkp0RMLLLk1ChLzvEozUbn7LyESIFbZfCAW01JbNdvhBECg0Hr2LpCdlb3ZnAWXDmFIwbtCzQUIBPl5bVSm28xTG0QhQDYVaSIC5OSkvLnJohgOGaJZR/YPDMTBMHSmY0bgwA1zaQ4aSbDrhU6b91ft/QJAoHRpJxMrUQ3u2E2dG3mFnXeAQCD4V+KXFElgIb2wBhrtDcRezfVHWaIYIYS3jBYVUi5r1hzIELYDIZWzDbGaNCo8UeBskwRfczowBUcV8oxqS5wbKFu4/7R3Xw1q9wsMQgOcDqufY/cTPlY6tw62vr4aBL7XSReZCY1ZhpY2dpwcb/fbIThGQhpYHuVfLb5o1qyJIgTSgIiwNpkCgqxDL5XSAHeFQKbHZNom528QXoPVTlERYnig1jFG2v6+we5MSoRIbOf7fz2bRznYeodqFeZA6N+TdoXWmL08d0ZRNo7kYZhy1hXegAXSUOZt/YRIKNw3moJCqRCGBYtOwmo6UogCAbZUlhRKw2JzINM21e5IrRmJWSU9EyevbfLP+mWQL68GIc3iJewQFkbZitNuS4ND1Thd2RPP8IjT8gAC1ZmCbAIDVrPJspjHSCwUtc5Uq8BR3kwplBL0SsZ401bp5EPNMttvjgUK/JoNqk7m7GgORD9czLqUtBDJfywhxNagQxszDHLMCdI49PzslIQnyZEWhyBpsIlIkDLJQ6jLBP+lSsXLslkY58SvlSVFndxZQBtzbBCUFtOxBwZ5I6YraLIVztjWF2yEtlSuAMnnP/pCzABUqylJ2LPGqURyNHQ940AiDEOnyN6LFAJZxgUJgZxAX1gYk3qz4gmloj3cxAroSPuYsulIqBQLDRwWGTYlxgENuiU8uhrQiUYeQ6/y/8A9VvWjSySrb4EU8/mP2+mSKFUHhe659OXnHlxkq5wl71s+QURvnYjlwvkiYzyVIBRC2DQm9UYlZtdnJEafShBK4jzKBaJGnTWqHFsWdZQMcrWoV4Tc+ob8ZAc+jDWRGcmZfn+J5HDrm7ck8mP+Y75i4cpTseCGj50vSFBjjSTglyUHgWTJPZ1kpWbViYMcFShO6/XmMIoHRrpFZfCNFkcbok1WKFQz/OQBWpw6mskMhFoUtilBjoXFgwTpygII0pXiW6oFzZIgx1PRtE1P88JxLveFMz7hPsEo5YC/Ev6foyGiCB9pYG+roMKqIL/y5htYov/ukt7RJzXKok6008TLMZO5Q8BUQdqzGV2ZmzmXreTo7tzOoyJN5GOykKlMyMRJNGNccW987pwTCJGUy2K2nwLZpuAgkOVTWnV4qXqzpA0G3gzDYmG0qFV/krpbGu8y+jwaTZ6e8rugb8xArEAlI5nN1bNyVQGyTd0uSpKP+PERdw+3VhdBPqJDNDNRSAVD8ED6gCx+zCAgIUclVIRFsikEApFQYkmTW7Sl4M0/UoSlwYezysI2uijTVbXW57vO00JkEomRUtA5Gb2iWxw8hA8VCXI1d6Yr29sMQsf7+ejyYZqpTEHmVapNu/uUZNNuJS3LOqEziOWsF05BWhzAUfwuC4ngGofanCz4KIOVburg37KLUhqxFdSAYdPlM0xC0+jk2frpIzzOtpGzhzzvIcIa1y7OeBtGcraYqXz77PNF1fro4y9S86gKUYpvE+B6PKiTsAiouegNifwdwXCZFUuhvLIpOCRIHFN1ZrjilBxpFbkypVnyVRpeTWjjNunTPjRA6LE8U5BOvL195GihmPrgJcoLc7t5yW9BKodbW3MgiIdASSOpkAU59SAwfJS97Kb4vuKSXJBogiPLee+EM3iqvuI5Dj82uLvLK8VAhExsHuAAg00Ol+4Vn3VnxerQg0gGldPlP23rY/ZoFIypl0QgDj1L6WhBIKRcz36al0ieIkmVVZbn+vuJmBiJEc+5ghKHD+FvmYQzqmxDgTzAQVo1pO1PBiEUjzjgrVMMhU9mKZmumiQ8iNLvqwkd6KBFIPzYJ4O/4+Ds9E9/+tNpjlWLbqxM5m24Lf0tkZATfpWCkDg+3stRVsMU/NQMdeTTbKbfgLM8EeIABQFAvVyqQ8hAKDcBBjfspGLRLzcmD0ccEdk4UdTrjS4dWvngA1UscRIioQIxsVQ/Vms1io/xQN9e/tOyErIncOZH0t9JIkHSDJ68ucW3yKdT94xR6pLnBwpJQ66s2wMJAhtxNIdY1G0QHJ7V42zTiyIqvCLpqurAaPJ4sPoB/0o4bshHFRhWzY/pmANzDOBlt5VBKCv6tLzHS9V5G4MT4c+LDELtF5s/lTTWMAJjVKPjJXQ4WhS7uIzN8hzKieudoJanQNggDm43eNwmhqs+x03pRcDguCHOL+Ir8Oi5EMYHKnGI4xekt9Se9yPfFSADmrGwqMNGmxCyjyBaR9qRLpqrl0i2BMhKDvHHtvgfssrWarSXW8vIHlazTrkTsTCFdrJJagWQSQNVregxAAMMU08zdlkYNEmASFmnFgtx+HQE5wOhXwbZuMulP2FE8yCDgdgR4jOLtsAhEJUo9CtIVpVZ+ySwAmEjSPNqhtAr2TEkkgnnFg2SADIqioDLF/c8j/ZCII01IQiZpJ2vaUNKbTneY5FbozbvKHESpvjggw9ozpRqM3IlLeKgJUmwOpw4pyQCpNrOCRD9bTNRaNRxT356EFgG25+IaL4/klv+ShNXxCcp6bJOBQXi+a7WW1sLxzSrKIJwNXe+tqbtDjl3lBT1uojoXXqKiimcFkBUoVXSs0czEsYwjAWRpCDjoyut5Ojwc4VM5KlrsDCgXrYobixu0rDqin50nez1dLYooOOlPtTAMqbZ9/EYCNo9MHyC0DIRn1Zv7jaZAxijbDaT6ddUvxaoIxpzor1dJD1udELOLQXx5jiSYGrxrFpt80qQM5SLBLKyT17TSu0qoBkF0W6KgaLL6YYmtXXmQfj1QtxueGBZKn1S/+STegpN+Ty5rQY4fN6lIq8e2Cq/Y6F7ltc6oebRvETk2VEhkGlT0gbIlQI5IxtBTfURimgEBqSERigyk3RGgUjEOCaD8EHwKQpzLH+ifHJx8YloRs4vCULmgUiECJIVp95Hvm/AsfM+KIycqkw3mi1kNt4MhPdOpxzQrfnm1lzahUiiUEin7sW4R5sd5FipUy62FxhHTM5IENqJXlz1Zbrei/rlJTAU0WTM0FFPejIEvXQSX4LQIhB2e+wQW7HwXHMimYFAtRx+kN3Zrkjmkc6LRSBFBuE0izoMEfwpqin6d7wLC1/GM4mkWIwyf6W4zPTOT8XBCnYqOKjawkLiTh5LPLFD9zvsEX0mIbftudPwBK1AkgZtWxRJ6oPhT0z97tku7WXdkc+7uUvP53vAEkEtkj6VoeqE3skm1d4eDSqE3KnrDPRKKe6VZiBcDtbJlJsMgBR+OHNPM6Qmdx8bXTfuZiCSD2r0WAVfL3UzUhwQhEYN/RPKpmV5EHk2n/oR5Ywlk33puxx+JJ9AuStAaD14BomsfDRX41bNsadxO2cYkzxsPkdsdWIrrPA+tLjylEk8O4Gv//SybinKjIQWPR0t06XhHEQnFgfMgaaIOFOYrdhCTjUd9bBC+NNQklDTsU12MltHYjtISGTWdiD16mmyW7Np8RYDq5kd0rQDN6XFtREJm43WG75NQKomKPC5XQEiFp9a0mkEDLbuhpabYshNI6SbvHc6EwmsFTfTTvdSWCi6tPOzNLAj10I4rE7rdSqPx2uabMg2LC6wyFYcO44iBqHIPuTuKF4AUhrsKovWowhJDUl8M4HIJQ/L8KIqGnolBOFJGte1CYR6/a60Ez4jz+0kS/gu2t46E0156X0Bwq1SkVnI8jBHQmGWyHQofbL57DdtnNHeIKUo1HZvCMGQAg2b4vazl0rtQwivscBRKpdE2kMPhnKvWADxTNrZKW9uZluewQ1ozh8BMB7EA3KpZPXcG0pzFQEiSNKikjtzDhINmMpmQ4Pnprw4NLizRuekmaUxlNJJdY0uWf4ue6HExhskjdKMxRcPtinTtpe4ci2VhmzOeC5MxITLyYIENRyXFTY3WhwNuWRM2/Umb8yZGs8ipyCvCysbsg8/bZZSXZY7Dz1tqEHV7FAeMoAhiqhFU0t8jSARv7OqpSiNYaQNmyK9FCCRRwNqDCI4osi1jDnjEL8xCkyEbN3jPg1Xp57FUhhzVsytSaqd2sfVnDxPePiCCqticUoyXZz+5cZrPW2NNqdtcUDdsjw+PBaL01NQki6uNopKU32DEAhpCA/AtsQcpRJAImgVLIQGCugJXeUyCmZ2ux5qmN48CYOIhVCZRf3WiGILGk4CoFJFj9kfIIU0BQcPfogKcWMvxztVogPDTZhc7vx8vAbLpzRdOkb6XrEWy4X0CNc15HENedHNUoXfDKNhak4NwgULq1YWH2Xa9ypT7JMtfRp3mS13jGAmH0wSwF/BjXnAcMz0YCrjqDQu5ZgDCZLW7MUVuRHK+bhQL3AAZG2td0+0zUWl11SGQw1ZHQ0ySBghHXHZQ3oDjlJ57tACzUl0Z3ZCk+dRS5SZLBCaEUkxIIWxY9JsAUrNtNDlDkROlClTFjq+YkuOrbl20HRLV4Dk+HETBAKRUF+U0kKxThWtR2pGnauYSm1/EMshNMEyJCtYONrelR9kJnJ/pcVqJepjfhGvYdgbV20O8x4FZKnmZqgOkPgLFAEzyJljEtLB4f/YmmtiFwtCveRJKPHYDAFCUyhUZVB2xc3R5W09DEWKigzPp+e18WlWefiQGfi5A3hXLgkqGFI5Ks9tFE1BmISK/R5zhFCj8ITHKqxxquk2EOgpB/hIUdjwiePR+tbC1ttOQagX9ygFBWMAhBaxNCgbJJTlC2XN4gS1JnPVeC4R5+uNZHY7GpWvWNks9ZfSERD+BgzCIy/g0uhBPhQxxDM9VG3QkS2kTqczmFtPD9cL+bf22fPpNqI5J47Z8rSIiqc6oyjpEFlMjTjRNfCZIfJny61RNZUd+QsYiOi44yQSb+7L8zYybZFqEiNEFE4veIYhlvhb7emjrb/sXDGLkpd+2JwJhIVBq9dbC+ktKdmpJInpO9Jmjhd7YmZGXGeLH+KI6o8m5GiU1PVFWc4crRPDatEm/Yk7lYeYPwIGTYWRJ7PIQEKu3umqO5dIJMb6+jsGz6BeeyQUwpAgWrq83lpvTSoZWC6aVsi+xRaTP9QgpqlLX3R36DFifo2fjcRnXmoG/zXtbXP31U2drzDxscCQf0fdMVuExdkj6edJBvTn++vrS+8ezvwRQtkzwRGG0kA8bbbmzeWiImu3MA38aWjmkQzioFn+D1R+xo6YIXddf8Td4FlqRSDUvOARPYlBjhdxQnxZOjz4Fkmns39/feuba+Z+8+v0sxLgwCTIWm8Rhda9e5ubkEpD8wbscBYDGnWxXWqC0s+8kA+R7id4B/+WBMZbHDQMNg4lh8cctvCdtLszhZkTDL3uFwqF6yexi/mdFckiLX2t17vEgUXl0D25U54WWJSURJonHoTEw8p2IDu81N6HeBKbHiIxA6H7T/axJm4WcfBonXS7vFGVstDj7VKB7N8vvCje6oGTxecrgHn69CkZ+dRQ4Frv3YtOpnqm3dtkP0YNIEVETBQjjag35t4N4lggt2rF/nktCSzaQpgTCM0SrqUyx1/MwrkpJ2rm2joCh8SxXrj9kzN3Xv+4vr7+6OnTVLemcWJmMFJCw6lomEZRKj1SDnpikuTgR97wbm1i0FSKkUYQNnIhDmR0nmVf2khIWyiUzFvqPq/7hfWf+wjQ4nPBMg9yT/x2MtM1jvy0JA317rWxI0ZkRDfZ5vMVCV0RuQU51xbOMCANjeK5x37XnA5qOeIHGuzR2tgoiPWzn2W6g/UNoTx6BBZSK3yIF/yG734iHXNPqt1wJpuhRiN/VUduR9qiPjJt+QSuMfnF0JrWIqh4xWQUbQtbMsvC+vijjz7a2NhYWaEfEVLIF7FeF3/JQ1l3ijs7z58/J5inZOK4WEBsMs+cmlFDPjUk/D9O6QcOzcNITZlOT4mpE8KYpu90JkBiUDFWyuLPqgoBYPHPOMEq7hSn6xc/XZaSgKWXQjKP/ven94TfmiqZwPFE9ip9Nv5i2OxRTAt4u1z2NeQzqsYhDT6zVrk0F72JBQQhzT9/990P3+EbrRderiNA59MHzryT4Gc975cfafnq1fPnS+tkNliHB09paVO5pJHt/FyUZL0oQh5r8L5/ymELjQrXKDmEUdwjhM3/ROvTT5+8J9cS1pdf/dwnsf/8n3bx/uv333+/+GLr83XhCQQQ+aC1NZoZzOVyXzBLLzTHlGuIR0OYYykEoX+bDeVTsZ689+r5q1dE8M03MMrXv3D90h+kAhzIe2ddLtK6R//4PzlJwuucDs6xWaM8j6LNIQ8Pwat9+oSXFMCr96Rnef3/tH75z+ghn7bzNb9Knh9//Mc/Ni4vIvxfTxbWe+99jvX8ZZ5MeEeu169/K5A5HFzGjjj7l0roR3I1efpVwJ9gV+T58PL8+eefzw1Zvf71fibB/wUjVyFyWQ1FJwAAAABJRU5ErkJggg==", 96, 68);

    /* ---------- chapel textures ---------- */
    function woodBase(x, y, r0, g0, b0) {
      var n = hash2(x, y) * 20, grain = Math.sin(y * 1.7 + hash2(x >> 3, y >> 3) * 6) * 8;
      return [r0 + n + grain, g0 + n * 0.6 + grain * 0.6, b0 + grain * 0.3];
    }
    var texPew = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var c = woodBase(x, y, 96, 58, 30);
        if (y < 7) c = woodBase(x, y, 138, 88, 46);              // top rail, worn bright
        else if (y >= 12 && y < 15 || y >= 26 && y < 29) c = [52, 32, 16]; // slat gaps
        else if (y >= 40 && y < 47) c = [88, 44, 140];                      // purple cushion
        else if (y >= 30 && y < 36 && (x % 21) > 4 && (x % 21) < 13) c = [196, 188, 210]; // hymnals
        else if (y >= 54) c = woodBase(x, y, 74, 44, 24);                  // kneeler
        if (x < 5 || x > 58) c = woodBase(x, y, 70, 42, 22);               // pew end
        if ((x === 5 || x === 58) && y >= 7) c = [44, 26, 13];
        px[y * 64 + x] = P(c[0] | 0, c[1] | 0, c[2] | 0);
      }
    });
    function balconyBand(px, x, y) { // shared upper tier: doors, railing, slab
      var n = hash2(x, y) * 16;
      if (y < 20) { // upper wall with arched door openings
        var inDoor = x > 20 && x < 44 && y > 3;
        var arch = y <= 3 && Math.abs(x - 32) < 12 - (3 - y) * 3;
        if (inDoor || arch) {
          var c2 = woodBase(x, y, 62, 38, 20);
          if (x === 32) c2 = [30, 18, 9];
          if ((x === 27 || x === 37) && y === 13) c2 = [150, 150, 160]; // ring handles
          return c2;
        }
        var base = 118 + n;
        return [base * 0.96, base * 0.84, base * 1.08];
      }
      if (y < 27) { // railing: balusters against dark gallery
        if (y === 20 || y === 26) return [140, 96, 52];
        return (x % 6 < 3) ? [122, 82, 44] : [26, 18, 30];
      }
      if (y < 31) return [150 + n, 132 + n, 158 + n]; // balcony slab edge
      return null;
    }
    var texBalcony = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var c = balconyBand(px, x, y);
        if (!c) { // lower arcade arch
          var n = hash2(x, y) * 16, base = 112 + n;
          c = [base * 0.95, base * 0.82, base * 1.1];
          var inArch = x > 14 && x < 50 && y > 38;
          var archTop = y <= 38 && y > 30 && Math.abs(x - 32) < 18 - (38 - y) * 2;
          if (inArch || archTop) c = [34, 24, 44];
          if ((y % 12) < 2 && !inArch) c = [70, 60, 84];
        }
        px[y * 64 + x] = P(c[0] | 0, c[1] | 0, c[2] | 0);
      }
    });
    var texLocked = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var c = balconyBand(px, x, y);
        if (!c) { // iron-bound door below the balcony
          c = woodBase(x, y, 58, 36, 18);
          if (x % 13 < 2) c = [26, 16, 8];
          if (y === 36 || y === 46 || y === 58) c = [52, 52, 62];       // iron bands
          if (Math.abs((x - 8) - (y - 32) * 1.5) < 2) c = [66, 66, 78]; // chain
          if (Math.abs((56 - x) - (y - 32) * 1.5) < 2) c = [66, 66, 78];
          var rd = Math.sqrt((x - 32) * (x - 32) + (y - 47) * (y - 47));
          if (rd > 4 && rd < 6.5) c = [170, 170, 185];                   // ring
          if (x === 32 && y > 52 && y < 57) c = [8, 6, 10];              // keyhole
        }
        px[y * 64 + x] = P(c[0] | 0, c[1] | 0, c[2] | 0);
      }
    });
    var texColumn = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var n = hash2(x, y) * 14, base = 128 + n;
        var flute = 0.78 + 0.22 * Math.abs(Math.sin(x * Math.PI / 8));
        var c = [base * flute, base * 0.88 * flute, base * 1.12 * flute];
        if (y < 6 || y > 57) c = [150, 132, 164];        // capital / base
        if (y === 6 || y === 57) c = [96, 82, 116];
        px[y * 64 + x] = P(c[0] | 0, c[1] | 0, c[2] | 0);
      }
    });
    var texChapelWall = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var row = y >> 4, off = (row % 2) * 16;
        var mortar = (y % 16) < 2 || ((x + off) % 32) < 2;
        var n = hash2(x, y) * 18, base = mortar ? 74 : 126 + n;
        var c = [base * 0.94, base * 0.84, base * 1.1];
        var inArch = x > 10 && x < 54 && y > 14;         // tall blind arch
        var archTop = y <= 14 && Math.abs(x - 32) < 22 - (14 - y) * 1.6;
        if (inArch || archTop) { c[0] *= 0.82; c[1] *= 0.8; c[2] *= 0.95; }
        px[y * 64 + x] = P(c[0] | 0, c[1] | 0, c[2] | 0);
      }
    });
    function stairsTex(up) {
      return mkTex(function (px) {
        for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
          var n = hash2(x, y) * 16;
          var c = [66 + n, 54 + n, 78 + n];                       // side walls
          var t = up ? (63 - y) / 63 : y / 63;                    // 0 near, 1 far
          var half = 8 + t * 20;                                  // perspective narrowing
          if (Math.abs(x - 32) < half) {
            var step = ((t * 9) % 1);
            var b = up ? 70 + t * 150 : 120 - t * 80;
            if (step < 0.22) b *= 0.55;                           // riser shadow
            c = [b * 0.95, b * 0.84, b * 1.12];
            if (up && t > 0.86) c = [235, 220, 255];              // light at the top
            if (!up && t > 0.86) c = [40, 26, 52];
          }
          if (Math.abs(Math.abs(x - 32) - half) < 2) c = [44, 36, 56];
          px[y * 64 + x] = P(Math.min(255, c[0] | 0), Math.min(255, c[1] | 0), Math.min(255, c[2] | 0));
        }
      });
    }
    var texStairsUp = stairsTex(true), texStairsDown = stairsTex(false);
    // chapel altar sprite: cloth, purple frontal, eclipse, candles
    var texChapelAltar = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var inTop = y >= 24 && y < 30 && x >= 6 && x < 58;
        var inBody = y >= 30 && y < 62 && x >= 10 && x < 54;
        var candle = (x >= 8 && x < 12 || x >= 52 && x < 56) && y >= 12 && y < 24;
        var flame = (Math.abs(x - 10) < 2 || Math.abs(x - 54) < 2) && y >= 6 && y < 12;
        if (!inTop && !inBody && !candle && !flame) { px[y * 64 + x] = 0; continue; }
        var n = hash2(x, y) * 12, c;
        if (flame) c = [255, 190, 70];
        else if (candle) c = [238, 230, 214];
        else if (inTop) c = [232 + n, 226 + n, 238 + n];
        else {
          c = [74 + n, 34 + n * 0.5, 128 + n];                    // purple frontal
          var dx = x - 32, dy = y - 44, d = Math.sqrt(dx * dx + dy * dy);
          if (d < 7) c = [6, 3, 14];
          else if (d < 8.6) c = [255, 244, 255];
          else if (d < 10) c = [245, 197, 66];
          if (x < 13 || x > 50) c = [52, 24, 96];
        }
        px[y * 64 + x] = P(Math.min(255, c[0] | 0), Math.min(255, c[1] | 0), Math.min(255, c[2] | 0));
      }
    });
    var texLantern = mkTex(function (px) {
      for (var y = 0; y < 64; y++) for (var x = 0; x < 64; x++) {
        var dx = (x - 32) / 15, dy = (y - 36) / 19, q = dx * dx + dy * dy;
        if (y < 14 && Math.abs(x - 32) > 1) { px[y * 64 + x] = 0; continue; } // chain
        if (q > 1 && y >= 14) { px[y * 64 + x] = 0; continue; }
        var c;
        if (y < 14) c = [70, 58, 40];
        else if (q > 0.72) c = [150, 108, 44];            // brass cage rim
        else if (Math.abs(x - 32) < 5 && y > 24 && y < 46) c = [255, 214, 120]; // flame
        else c = [255, 170, 80];                          // warm glass
        px[y * 64 + x] = P(c[0], c[1], c[2]);
      }
    });
    /* Domina stained glass: canon enthroned figure, leaded panes, sliced L/C/R */
    var glassTex = [imgTex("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", 64, 256), imgTex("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", 64, 256), imgTex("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", 64, 256)];
    var wallTex = [null, texWall, texWallDark, texDoor, texEclipse, texStairsUp,
                   texPew, texBalcony, glassTex[0], glassTex[1], glassTex[2],
                   texLocked, texColumn, texChapelWall, texStairsDown];
    function hScale(hit) {
      if (level === 0) return 1;
      if (hit === 6) return 0.58;            // pew back
      if (hit === 14) return 1.25;           // stairs down
      if (hit === 8 || hit === 9 || hit === 10) return 2.5; // glass
      return 2.1;                            // balcony tier, columns, stone
    }

    /* ---------- sprites ---------- */
    var sprites = [];
    function addSprite(x, y, tex, kind) { sprites.push({ x: x, y: y, tex: tex, kind: kind, taken: false, lvl: 0 }); }
    addSprite(4.5, 2.5, texBarrel, "barrel");
    addSprite(13.5, 3.5, texBarrel, "barrel");
    addSprite(2.5, 13.5, texBarrel, "barrel");
    addSprite(5.5, 6.5, texCrate, "crate");
    addSprite(10.5, 2.5, texCrate, "crate");
    addSprite(6.5, 2.5, texBarrel, "barrel");
    addSprite(12.5, 12.5, texCrate, "crate");
    addSprite(13.5, 6.5, texCrate, "crate");
    addSprite(3.5, 3.5, texShard, "shard");
    addSprite(12.5, 2.5, texShard, "shard");
    addSprite(2.5, 12.5, texShard, "shard");
    addSprite(13.5, 13.5, texShard, "shard");
    addSprite(7.5, 7.5, texShard, "shard");
    addSprite(9.5, 7.5, texShard, "shard");
    addSprite(8.5, 8.5, texShard, "shard"); // was altar spot; moved by door
    // eclipse altar pedestal, inner room, under the black sun
    var altar = { x: 8.5, y: 6.35, tex: altarTex(0), kind: "altar", taken: false, h: 0.62, wr: 1.15, lvl: 0 };
    sprites.push(altar);
    // Jimmy the homunculus — wanders, follows, freezes when watched
    var jimmy = { x: 13.5, y: 13.5, tex: null, img: jimmyTex, kind: "jimmy", taken: false,
                  h: 1.02, wr: 0.47, frozen: false, tx: 13.5, ty: 13.5, wanderT: 0, bob: 0, lvl: 0 };
    sprites.push(jimmy);
    // crystal snail companion + glowing trail
    var snail = { x: 2.6, y: 3.6, tex: null, img: snailTex, kind: "snail", taken: false,
                  h: 0.40, wr: 1.42, trailT: 0, lvl: 0 };
    sprites.push(snail);
    var trail = []; // {x,y,age} fading slime-glow dots
    // chapel dressing: altar under the glass; Jimmy sits in a pew, frozen, always
    sprites.push({ x: 9.5, y: 2.7, tex: texChapelAltar, kind: "chapelAltar", taken: false, h: 0.85, wr: 1.7, lvl: 1 });
    [6.5, 10.5, 14.5, 18.5].forEach(function (ly) {
      sprites.push({ x: 9.5, y: ly, tex: texLantern, kind: "lantern", taken: false, h: 0.52, wr: 1.0, lvl: 1, sink: -1.32 });
    });
    sprites.push({ x: 12.5, y: 12.35, tex: null, img: jimmyTex, kind: "jimmyPew", taken: false, h: 0.95, wr: 0.47, lvl: 1, sink: 0.16 });

    /* ---------- state ---------- */
    var px_ = 1.6, py = 2.5, angle = 0;
    var shards = 0, deposited = 0, altarOpen = false, frames = 0, running = false;
    var bobPhase = 0, sway = 0, tNow = 0;
    var msg = "", msgT = 0;
    var keys = {};
    function say(m) { msg = m; msgT = tNow; }
    var fade = null; // {t, to} level transition
    function goLevel(to) {
      if (fade || to === level) return;
      fade = { t: 0, to: to, swapped: false };
    }
    function swapLevel(to) {
      level = to;
      trail.length = 0;
      if (to === 1) {
        px_ = 9.5; py = 19.8; angle = -Math.PI / 2;
        snail.x = 8.5; snail.y = 20.2; snail.lvl = 1;
        say("the chapel. she is watching through the glass.");
      } else {
        px_ = 13.9; py = 2.5; angle = Math.PI;
        snail.x = 13.2; snail.y = 3.4; snail.lvl = 0;
        say("back down. the cellar keeps its own counsel.");
      }
      setStatus();
    }

    var cellar = { x: px_, y: py, angle: angle, shards: 0, deposited: 0, altarOpen: false,
                   frames: 0, running: false,
                   level: 0, jimmy: { x: jimmy.x, y: jimmy.y, frozen: false },
                   snail: { x: snail.x, y: snail.y } };
    cellar.debug = {
      setPlayer: function (x, y, a) { px_ = x; py = y; if (a != null) angle = a; },
      setJimmy: function (x, y) { jimmy.x = x; jimmy.y = y; },
      setSnail: function (x, y) { snail.x = x; snail.y = y; },
      giveShards: function (n) { shards = n; setStatus(); },
      use: function () { useAction(); },
      goLevel: function (n) { goLevel(n); },
      setLevel: function (n) { fade = null; swapLevel(n); }
    };
    window.__cellar = cellar;

    function setStatus() {
      var el = $("game-status");
      if (el) el.textContent = (level === 1 ? "CHAPEL OF THE 1071" : "CELLAR OF THE 1071") + " — shards " + shards + "/1071" +
        (deposited ? " · altar " + deposited + "/7" : "") +
        (altarOpen ? " · IN CUSTODY (OF THE PUBLIC)" : "");
    }

    /* ---------- input ---------- */
    function gameActive() {
      return win && !win.hidden && win.classList.contains("focused");
    }
    function typingTarget(t) {
      return t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
    }
    var GAME_KEYS = { w: 1, a: 1, s: 1, d: 1, e: 1, " ": 1, arrowup: 1, arrowdown: 1, arrowleft: 1, arrowright: 1 };
    document.addEventListener("keydown", function (e) {
      if (!gameActive() || typingTarget(e.target)) return;
      var k = (e.key || "").toLowerCase();
      if (!GAME_KEYS[k]) return;
      keys[k] = 1;
      if (k === "e" || k === " ") useAction();
      e.preventDefault();
    });
    document.addEventListener("keyup", function (e) {
      var k = (e.key || "").toLowerCase();
      delete keys[k];
    });
    win && win.addEventListener("mousedown", function () { keys = {}; });
    document.addEventListener("visibilitychange", function () { keys = {}; });

    // drag-to-look on the canvas (mouse + touch)
    var lookId = null, lastLX = 0;
    canvas.addEventListener("pointerdown", function (e) {
      lookId = e.pointerId; lastLX = e.clientX;
      if (canvas.setPointerCapture) try { canvas.setPointerCapture(lookId); } catch (err) {}
      e.preventDefault();
    });
    canvas.addEventListener("pointermove", function (e) {
      if (e.pointerId !== lookId) return;
      angle += (e.clientX - lastLX) * 0.005;
      sway = Math.max(-1, Math.min(1, sway + (e.clientX - lastLX) * 0.02));
      lastLX = e.clientX;
    });
    function endLook(e) { if (e.pointerId === lookId) lookId = null; }
    canvas.addEventListener("pointerup", endLook);
    canvas.addEventListener("pointercancel", endLook);

    // touch controls: shown on touch-capable devices
    var joyEl = $("game-joy"), nub = $("game-joy-nub"), useBtn = $("game-use");
    var joy = { x: 0, y: 0 }, joyPid = null;
    if (("ontouchstart" in window) || (navigator.maxTouchPoints > 0)) {
      if (joyEl) joyEl.hidden = false;
      if (useBtn) useBtn.hidden = false;
    }
    if (joyEl) {
      function joyMove(e) {
        if (e.pointerId !== joyPid) return;
        var r = joyEl.getBoundingClientRect();
        var dx = e.clientX - (r.left + r.width / 2);
        var dy = e.clientY - (r.top + r.height / 2);
        var len = Math.sqrt(dx * dx + dy * dy), max = r.width / 2 - 14;
        if (len > max) { dx = dx / len * max; dy = dy / len * max; }
        if (nub) nub.style.transform = "translate(" + dx + "px," + dy + "px)";
        joy.x = dx / max; joy.y = dy / max;
        e.preventDefault();
      }
      joyEl.addEventListener("pointerdown", function (e) {
        joyPid = e.pointerId;
        if (joyEl.setPointerCapture) try { joyEl.setPointerCapture(joyPid); } catch (err) {}
        joyMove(e);
      });
      joyEl.addEventListener("pointermove", joyMove);
      function joyEnd(e) {
        if (e.pointerId !== joyPid) return;
        joyPid = null; joy.x = 0; joy.y = 0;
        if (nub) nub.style.transform = "";
      }
      joyEl.addEventListener("pointerup", joyEnd);
      joyEl.addEventListener("pointercancel", joyEnd);
    }
    if (useBtn) {
      useBtn.addEventListener("click", function () { if (gameActive()) useAction(); });
    }

    /* ---------- interactables ---------- */
    function near(x, y, d) {
      var dx = px_ - x, dy = py - y;
      return dx * dx + dy * dy < d * d;
    }
    function useAction() {
      if (fade) return;
      if (level === 1) {
        if (near(9.5, 21.6, 1.9)) { goLevel(0); return; }
        var doors = [[2.5, 8.5], [16.5, 8.5], [2.5, 15.5], [16.5, 15.5]];
        for (var di = 0; di < doors.length; di++) {
          if (near(doors[di][0], doors[di][1], 2.0)) { say("two weeks, absolutely."); return; }
        }
        if (near(9.5, 2.7, 2.2)) { say("the light through her moves like weather. no offering is asked here."); return; }
        if (near(12.5, 12.35, 1.8)) { say("Jimmy is in the pew. Jimmy has always been in the pew."); return; }
        say("pews, stone, and her light. nothing to take.");
        return;
      }
      if (near(15.5, 2.5, 1.9)) { goLevel(1); return; }
      if (near(altar.x, altar.y, 1.8)) {
        if (altarOpen) { say("the eclipse is open. IN CUSTODY (OF THE PUBLIC)"); return; }
        var carrying = shards - deposited;
        if (carrying <= 0) { say("the altar waits. bring shards — " + deposited + " of 7 laid down"); return; }
        deposited += carrying;
        altar.tex = altarTex(deposited);
        if (deposited >= 7) {
          altarOpen = true;
          wallTex[4] = texEclipseOpen;
          say("IN CUSTODY (OF THE PUBLIC)");
        } else {
          say("shard laid down — altar " + deposited + " of 7");
        }
        setStatus();
        return;
      }
      if (near(8.5, 9.5, 1.9)) { say("two weeks, absolutely"); return; }
      for (var i = 0; i < sprites.length; i++) {
        var s = sprites[i];
        if (s.lvl !== level) continue;
        if (s.kind === "barrel" && !s.taken && near(s.x, s.y, 1.7)) {
          say("empty. someone already drank the dominance.");
          return;
        }
      }
      say("nothing here but dark.");
    }


    /* ---------- Jimmy: Weeping Angel rules ---------- */
    function losClear(x0, y0, x1, y1) {
      var dx = x1 - x0, dy = y1 - y0;
      var dist = Math.sqrt(dx * dx + dy * dy);
      var steps = Math.max(1, (dist / 0.12) | 0);
      for (var i = 1; i < steps; i++) {
        if (cellAt(x0 + dx * i / steps, y0 + dy * i / steps) !== 0) return false;
      }
      return true;
    }
    function moveEntity(e, tx, ty, speed, dt) {
      var dx = tx - e.x, dy = ty - e.y;
      var d = Math.sqrt(dx * dx + dy * dy);
      if (d < 0.05) return d;
      var vx = dx / d * speed * dt, vy = dy / d * speed * dt;
      var R = 0.22;
      if (!blocked(e.x + vx + (vx > 0 ? R : -R), e.y)) e.x += vx;
      if (!blocked(e.x, e.y + vy + (vy > 0 ? R : -R))) e.y += vy;
      return d;
    }
    function updateJimmy(dt) {
      var dx = jimmy.x - px_, dy = jimmy.y - py;
      var dist = Math.sqrt(dx * dx + dy * dy);
      var facing = dist > 0.01 &&
        (Math.cos(angle) * dx + Math.sin(angle) * dy) / dist > 0.72; // ~44deg cone
      jimmy.frozen = facing && dist < 10 && losClear(px_, py, jimmy.x, jimmy.y);
      if (jimmy.frozen) return; // watched: statue. cone hair and all.
      if (dist > 1.55 && dist < 11) {
        // stalk the player, slower than the player, only when unwatched
        var before = jimmy.x + jimmy.y;
        moveEntity(jimmy, px_, py, 1.05, dt);
        if (Math.abs(jimmy.x + jimmy.y - before) < 0.0001) {
          // wedged on a wall: slide sideways toward the player
          moveEntity(jimmy, px_ + (py - jimmy.y), py - (px_ - jimmy.x), 1.05, dt);
        }
        jimmy.bob += dt * 7;
      } else if (dist >= 11) {
        jimmy.wanderT -= dt;
        if (jimmy.wanderT <= 0) {
          jimmy.wanderT = 3 + Math.random() * 3;
          for (var t = 0; t < 12; t++) {
            var wx = 1.5 + Math.random() * 13, wy = 1.5 + Math.random() * 13;
            if (!blocked(wx, wy)) { jimmy.tx = wx; jimmy.ty = wy; break; }
          }
        }
        moveEntity(jimmy, jimmy.tx, jimmy.ty, 0.6, dt);
        jimmy.bob += dt * 5;
      }
    }
    /* ---------- crystal snail: slow companion, glowing trail ---------- */
    function updateSnail(dt) {
      var dx = px_ - snail.x, dy = py - snail.y;
      var dist = Math.sqrt(dx * dx + dy * dy);
      if (dist > 1.15) {
        moveEntity(snail, px_, py, Math.min(1.5, 0.45 + dist * 0.22), dt);
        snail.trailT -= dt;
        if (snail.trailT <= 0) {
          snail.trailT = 0.28;
          trail.push({ x: snail.x, y: snail.y, age: 0 });
          if (trail.length > 42) trail.shift();
        }
      }
      for (var i = trail.length - 1; i >= 0; i--) {
        trail[i].age += dt;
        if (trail[i].age > 7) trail.splice(i, 1);
      }
    }

    /* ---------- movement ---------- */
    function blocked(x, y) { return cellAt(x, y) !== 0; }
    function tryMove(nx, ny) {
      var R = 0.2;
      // axis-separated collision
      if (!blocked(nx + (nx > px_ ? R : -R), py - R) && !blocked(nx + (nx > px_ ? R : -R), py + R)) px_ = nx;
      if (!blocked(px_ - R, ny + (ny > py ? R : -R)) && !blocked(px_ + R, ny + (ny > py ? R : -R))) py = ny;
    }
    var hintedStairs = false;
    function update(dt) {
      if (fade) {
        fade.t += dt / 0.55;
        if (!fade.swapped && fade.t >= 1) { swapLevel(fade.to); fade.swapped = true; fade.t = 0; }
        else if (fade.swapped && fade.t >= 1) fade = null;
        return;
      }
      var nearStairs = level === 0 ? near(15.5, 2.5, 2.2) : near(9.5, 21.6, 2.0);
      if (nearStairs && !hintedStairs) {
        hintedStairs = true;
        say(level === 0 ? "stairs up — USE to climb" : "stairs down — USE to descend");
      } else if (!nearStairs) hintedStairs = false;
      var mv = 0, st = 0, rot = 0;
      if (keys.w || keys.arrowup) mv += 1;
      if (keys.s || keys.arrowdown) mv -= 1;
      if (keys.a) st -= 1;
      if (keys.d) st += 1;
      if (keys.arrowleft) rot -= 1;
      if (keys.arrowright) rot += 1;
      mv += -joy.y; st += joy.x;
      angle += rot * 2.4 * dt;
      sway = sway * 0.9 + rot * 0.12;
      var len = Math.sqrt(mv * mv + st * st);
      if (len > 1) { mv /= len; st /= len; }
      if (len > 0.01) {
        var sp = 3.0 * dt;
        var ca = Math.cos(angle), sa = Math.sin(angle);
        var nx = px_ + (ca * mv - sa * st) * sp;
        var ny = py + (sa * mv + ca * st) * sp;
        tryMove(nx, ny);
        bobPhase += dt * 9;
      } else {
        bobPhase *= 0.95;
      }

      if (level === 0) updateJimmy(dt);
      updateSnail(dt);
      // shard pickups
      for (var i = 0; i < sprites.length; i++) {
        var s = sprites[i];
        if (s.lvl === level && s.kind === "shard" && !s.taken && near(s.x, s.y, 0.55)) {
          s.taken = true;
          shards++;
          say("shard recovered — " + shards + " of 1071");
          setStatus();
        }
      }
    }

    /* ---------- render ---------- */
    function flicker(t) {
      return 0.86 + 0.09 * Math.sin(t * 9.3) + 0.05 * Math.sin(t * 23.7 + 1.7) * Math.sin(t * 5.1);
    }
    function shadeFor(dist, fl, side) {
      var s = 0.48 + fl * (1.45 / (0.55 + dist * 0.42));  // ambient floor + gentle falloff (Wolf: readable at distance)
      if (level === 1) s += 0.16; // chapel daylight through the glass
      if (side) s *= 0.86;
      return Math.min(1.3, s);
    }
    function render() {
      var fl = flicker(tNow);
      var x, y, i;
      // ceiling + floor: row gradients, warm at the torch-lit center rows
      for (y = 0; y < HH; y++) {
        var cd = (HH - y) / HH; // 0 at horizon -> 1 at top
        var cb = Math.max(0.16, fl * (0.52 - cd * 0.34));
        var cr = (30 * cb * 4) | 0, cg = (18 * cb * 4) | 0, cbv = (44 * cb * 4) | 0;
        if (level === 1) { // vaulted violet gloom, brighter than cellar
          var vb = 0.30 + (1 - cd) * 0.38;
          cr = (52 * vb * 2.4) | 0; cg = (38 * vb * 2.4) | 0; cbv = (86 * vb * 2.4) | 0;
        }
        var crow = P(cr, cg, cbv);
        for (x = 0; x < W; x++) buf32[y * W + x] = crow;
      }
      for (y = HH; y < H; y++) {
        var fd = (y - HH) / HH; // 0 horizon -> 1 bottom
        var fb = Math.max(0.22, fl * (0.34 + fd * 0.62));
        var fr = (34 * fb * 2.2) | 0, fg = (24 * fb * 2.2) | 0, fbv = (30 * fb * 2.2) | 0;
        if (level === 1) { // pale stone floor, perspective banding
          var band = (Math.floor(1 / (fd + 0.04) * 1.4) % 2) ? 1.0 : 0.82;
          var pb = (0.34 + fd * 0.66) * band;
          fr = (128 * pb) | 0; fg = (112 * pb) | 0; fbv = (150 * pb) | 0;
        }
        var frow = P(Math.min(255, fr), Math.min(255, fg), Math.min(255, fbv));
        for (x = 0; x < W; x++) buf32[y * W + x] = frow;
      }
      // walls — DDA per column
      var dirX = Math.cos(angle), dirY = Math.sin(angle);
      var plX = -dirY * 0.66, plY = dirX * 0.66;
      for (x = 0; x < W; x++) {
        var cam = 2 * x / W - 1;
        var rx = dirX + plX * cam, ry = dirY + plY * cam;
        var mx = px_ | 0, my = py | 0;
        var ddx = Math.abs(1 / (rx || 1e-9)), ddy = Math.abs(1 / (ry || 1e-9));
        var stepX, stepY, sdx, sdy;
        if (rx < 0) { stepX = -1; sdx = (px_ - mx) * ddx; } else { stepX = 1; sdx = (mx + 1 - px_) * ddx; }
        if (ry < 0) { stepY = -1; sdy = (py - my) * ddy; } else { stepY = 1; sdy = (my + 1 - py) * ddy; }
        var hit = 0, side = 0, guard = 0;
        while (!hit && guard++ < 64) {
          if (sdx < sdy) { sdx += ddx; mx += stepX; side = 0; }
          else { sdy += ddy; my += stepY; side = 1; }
          hit = cellAt(mx, my);
        }
        var dist = side === 0 ? (sdx - ddx) : (sdy - ddy);
        if (dist < 0.02) dist = 0.02;
        zbuf[x] = dist;
        var wallX = side === 0 ? py + dist * ry : px_ + dist * rx;
        wallX -= Math.floor(wallX);
        var texObj = wallTex[hit] || texWall;
        var tex = texObj.px || texObj;
        var texH = texObj.h || 64;
        if (!tex) tex = texWall; // glass still decoding
        var tx = (wallX * 64) | 0;
        if ((side === 0 && rx > 0) || (side === 1 && ry < 0)) tx = 63 - tx;
        var lh = Math.min(H * 6, (H / dist * hScale(hit)) | 0);
        var y1 = (HH + H / dist / 2) | 0, y0 = y1 - lh; // anchored to floor line
        var sh = shadeFor(dist, fl, side);
        if (hit >= 8 && hit <= 10) sh = Math.min(1.45, sh + 0.55); // glass glows
        var stepT = texH / lh;
        var tpos = (y0 < 0 ? -y0 : 0) * stepT;
        var ys = Math.max(0, y0), ye = Math.min(H, y1);
        for (y = ys; y < ye; y++) {
          var ty = tpos | 0;
          if (ty > texH - 1) ty = texH - 1;
          var spx = tex[ty * 64 + tx];
          var s256 = (sh * 256) | 0;
          var sg = s256 * 240 >> 8;            // green attenuates faster
          var sb = s256 * s256 >> 8;           // blue squared: warm near, dark/cool far
          var r = (spx & 255) * s256 >> 8;
          var g = ((spx >>> 8) & 255) * sg >> 8;
          var b = ((spx >>> 16) & 255) * sb >> 8;
          buf32[y * W + x] = P(r > 255 ? 255 : r, g > 255 ? 255 : g, b > 255 ? 255 : b);
          tpos += stepT;
        }
      }
      // sprites — billboarded, z-buffered per column
      var order = [];
      for (i = 0; i < sprites.length; i++) {
        var s2 = sprites[i];
        if (s2.taken || s2.lvl !== level) continue;
        if (s2.img && !s2.img.px) continue; // canon sprite still loading
        var dx = s2.x - px_, dy = s2.y - py;
        order.push({ s: s2, d: dx * dx + dy * dy });
      }
      for (i = 0; i < trail.length; i++) {
        var tp = trail[i];
        var tdx = tp.x - px_, tdy = tp.y - py;
        order.push({ s: { x: tp.x, y: tp.y, tex: texTrail, kind: "trail",
                          h: 0.20, wr: 2.1, fade: 1 - tp.age / 7 },
                     d: tdx * tdx + tdy * tdy });
      }
      order.sort(function (a, b) { return b.d - a.d; });
      var invDet = 1 / (plX * dirY - dirX * plY);
      for (i = 0; i < order.length; i++) {
        var sp = order[i].s;
        var relX = sp.x - px_, relY = sp.y - py;
        var tX = invDet * (dirY * relX - dirX * relY);
        var tY = invDet * (-plY * relX + plX * relY); // depth in view direction
        if (tY < 0.1) continue;
        var sx = ((W / 2) * (1 + tX / tY)) | 0;
        var full = Math.abs(H / tY);            // one cell tall at this depth
        var isPickup = sp.kind === "shard";
        var sizeH = full * (sp.h || 1);
        var sizeW = sizeH * (sp.wr || 1);
        var groundBot = HH + full / 2;          // floor line at this depth
        var vOff = (isPickup ? full * 0.25 + Math.sin(tNow * 3 + sp.x * 7) * full * 0.06 : 0) - (sp.sink || 0) * full;
        if (sp.kind === "jimmy" && !sp.frozen) vOff += Math.abs(Math.sin(sp.bob)) * full * 0.02;
        var w0 = (sx - sizeW / 2) | 0, w1 = (sx + sizeW / 2) | 0;
        var bot = (groundBot - vOff) | 0, top = (bot - sizeH) | 0;
        var texPx = sp.img ? sp.img.px : sp.tex;
        var texW = sp.img ? sp.img.w : 64, texH = sp.img ? sp.img.h : 64;
        var sh2 = shadeFor(tY, fl, 0);
        if (isPickup) sh2 = Math.min(1.3, sh2 * 1.5 + 0.15); // shards glow faintly
        if (sp.kind === "trail" || sp.kind === "lantern") sh2 = Math.min(1.4, sh2 * 1.5 + 0.2);
        if (sp.kind === "snail") sh2 = Math.min(1.12, sh2 * 1.05 + 0.04);
        if (sp.kind === "jimmy") sh2 = Math.min(1.02, sh2 * 0.94 + 0.03); // contrast over glow: face/hair/robe must separate
        if (sp.fade != null) sh2 *= sp.fade;
        var s256b = (sh2 * 256) | 0;
        for (x = Math.max(0, w0); x < Math.min(W, w1); x++) {
          if (tY >= zbuf[x]) continue;
          var tx2 = (((x - w0) * texW / sizeW) | 0);
          if (tx2 < 0) tx2 = 0; if (tx2 > texW - 1) tx2 = texW - 1;
          var ys2 = Math.max(0, top), ye2 = Math.min(H, bot);
          for (y = ys2; y < ye2; y++) {
            var ty2 = (((y - top) * texH / sizeH) | 0);
            if (ty2 > texH - 1) ty2 = texH - 1;
            var spx2 = texPx[ty2 * texW + tx2];
            var alpha = spx2 >>> 24;
            if (alpha < 40) continue;
            var r2 = (spx2 & 255) * s256b >> 8;
            var g2 = ((spx2 >>> 8) & 255) * s256b >> 8;
            var b2 = ((spx2 >>> 16) & 255) * s256b >> 8;
            if (alpha < 250) { // blend (trail glow, feathered sprite edges)
              var bg = buf32[y * W + x], ia = 255 - alpha;
              r2 = (r2 * alpha + (bg & 255) * ia) / 255;
              g2 = (g2 * alpha + ((bg >>> 8) & 255) * ia) / 255;
              b2 = (b2 * alpha + ((bg >>> 16) & 255) * ia) / 255;
            }
            buf32[y * W + x] = P(r2 > 255 ? 255 : r2, g2 > 255 ? 255 : g2, b2 > 255 ? 255 : b2);
          }
        }
      }
      ctx.putImageData(img, 0, 0);

      // radial warm torch glow + vignette (cheap overlay)
      var grad = ctx.createRadialGradient(W / 2, H * 0.62, 20, W / 2, H * 0.62, W * 0.62);
      var ga = 0.10 + 0.05 * fl;
      grad.addColorStop(0, "rgba(255,170,60," + ga.toFixed(3) + ")");
      grad.addColorStop(0.55, "rgba(120,50,10,0.05)");
      grad.addColorStop(1, "rgba(0,0,0,0.18)");
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, W, H);

      if (altarOpen) { // purple light from the open eclipse
        var pg = ctx.createRadialGradient(W / 2, H * 0.38, 10, W / 2, H * 0.38, W * 0.7);
        pg.addColorStop(0, "rgba(168,85,247,0.20)");
        pg.addColorStop(1, "rgba(88,28,180,0.05)");
        ctx.fillStyle = pg;
        ctx.fillRect(0, 0, W, H);
      }
      if (level === 1) drawChapelLight();
      drawViewmodel(fl);
      drawHud();
      if (fade) {
        var fa = fade.swapped ? 1 - fade.t : fade.t;
        ctx.fillStyle = "rgba(4,2,10," + Math.max(0, Math.min(1, fa)).toFixed(3) + ")";
        ctx.fillRect(0, 0, W, H);
        if (fa > 0.55) {
          ctx.fillStyle = "rgba(200,138,255,0.9)";
          ctx.font = "bold 11px monospace";
          var lt = fade.to === 1 ? "ASCENDING…" : "DESCENDING…";
          ctx.fillText(lt, W / 2 - ctx.measureText(lt).width / 2, H / 2);
        }
      }
    }

    /* ---------- chapel light: weather moving outside Domina's glass ---------- */
    function project(wx, wy) {
      var dirX = Math.cos(angle), dirY = Math.sin(angle);
      var plX = -dirY * 0.66, plY = dirX * 0.66;
      var relX = wx - px_, relY = wy - py;
      var invDet = 1 / (plX * dirY - dirX * plY);
      var tX = invDet * (dirY * relX - dirX * relY);
      var tY = invDet * (-plY * relX + plX * relY);
      if (tY < 0.3) return null;
      return { x: (W / 2) * (1 + tX / tY), y: HH + (H / tY) / 2, d: tY, full: H / tY };
    }
    function drawChapelLight() {
      var win = project(9.5, 0.5);
      if (!win) return;
      // slow cloud drift: light pool wanders gently, never strobes
      var drift = Math.sin(tNow * 0.11) * 26 + Math.sin(tNow * 0.043 + 1.3) * 14;
      var breathe = 0.75 + 0.25 * Math.sin(tNow * 0.07 + 0.6);
      var pool = project(9.5 + Math.sin(tNow * 0.09) * 0.8, 5.2);
      ctx.save();
      // volumetric shaft from glass to floor
      var topY = win.y - win.full * 1.85, botY = win.y - win.full * 0.25;
      var grad = ctx.createLinearGradient(win.x, topY, win.x + drift, H);
      grad.addColorStop(0, "rgba(196,140,255," + (0.30 * breathe).toFixed(3) + ")");
      grad.addColorStop(1, "rgba(150,90,240,0.015)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.moveTo(win.x - win.full * 0.42, topY);
      ctx.lineTo(win.x + win.full * 0.42, topY);
      ctx.lineTo(win.x + drift + W * 0.30, H);
      ctx.lineTo(win.x + drift - W * 0.30, H);
      ctx.closePath(); ctx.fill();
      // colored pool on the stone
      if (pool) {
        var pr = Math.min(W * 0.42, pool.full * 1.5);
        var pg = ctx.createRadialGradient(pool.x + drift * 0.4, pool.y, 4, pool.x + drift * 0.4, pool.y, pr);
        pg.addColorStop(0, "rgba(217,140,255," + (0.34 * breathe).toFixed(3) + ")");
        pg.addColorStop(0.55, "rgba(150,90,240," + (0.10 * breathe).toFixed(3) + ")");
        pg.addColorStop(1, "rgba(120,60,220,0)");
        ctx.fillStyle = pg;
        ctx.save();
        ctx.translate(pool.x + drift * 0.4, pool.y); ctx.scale(1, 0.36);
        ctx.beginPath(); ctx.arc(0, 0, pr, 0, 6.283); ctx.fill();
        ctx.restore();
      }
      ctx.restore();
    }

    /* ---------- viewmodel: furry purple forelegs + paws gripping the torch ----------
     * Round tapered limbs: overlapping-circle passes along a quadratic bezier
     * (dark outline -> base -> offset highlight), seeded fur strokes static
     * relative to the limb, toe capsules curling over the handle front. */

    /* Paw sprites: Wolf-supplied POV foreleg reference, colorized MDINU
       purple (hue shift, fur/claws preserved), cut to transparency. */
    var pawImgL = new Image(), pawImgR = new Image();
    pawImgL.src = "data:image/png;base64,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";
    pawImgR.src = "data:image/png;base64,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";
    function drawViewmodel(fl) {
      var bob = Math.sin(bobPhase) * 4;
      var swayX = sway * 10;
      var cx = W / 2 + swayX;
      var hx = cx;
      var hy = H * 0.55 + bob * 0.6;          // flame base ~ y 165
      var gripY = H * 0.74 + bob * 0.5;       // paw centers at 74% height
      ctx.save();
      ctx.lineCap = "round";
      // --- torch handle: thick dark wood + highlight ---
      ctx.strokeStyle = "#33200c";
      ctx.lineWidth = 22;
      ctx.beginPath(); ctx.moveTo(hx, H + 6); ctx.lineTo(hx, hy + 4); ctx.stroke();
      ctx.strokeStyle = "#6b4423";
      ctx.lineWidth = 15;
      ctx.beginPath(); ctx.moveTo(hx, H + 6); ctx.lineTo(hx, hy + 4); ctx.stroke();
      ctx.strokeStyle = "#9c6a34";
      ctx.lineWidth = 4.5;
      ctx.beginPath(); ctx.moveTo(hx - 3, H + 2); ctx.lineTo(hx - 3, hy + 6); ctx.stroke();
      // wrapped head
      ctx.fillStyle = "#2c1a08";
      ctx.fillRect(hx - 8, hy - 8, 16, 14);
      ctx.fillStyle = "#51300f";
      ctx.fillRect(hx - 8, hy - 5, 16, 3);
      ctx.fillRect(hx - 8, hy + 1, 16, 3);
      // --- canon paw sprites gripping the handle (extracted panel pixels) ---
      function pawSprite(img, flip) {
        if (!img.complete || !img.naturalWidth) return;
        var pw = 204, ph = pw * img.naturalHeight / img.naturalWidth; // 78% of 262 (Wolf: paws ~22% smaller)
        ctx.save();
        // anchor: inner-bottom corner near handle, angled inward
        ctx.translate(cx - flip * 10, H + 77 + bob); // lowered 15% of visible height (~19px, Wolf)
        ctx.rotate(flip * 0.05);
        ctx.drawImage(img, flip < 0 ? -pw : 0, -ph, pw, ph);
        ctx.restore();
      }
      pawSprite(pawImgL, -1);
      pawSprite(pawImgR, 1);
      // --- warm glow halo behind flame ---
      var gr = ctx.createRadialGradient(hx, hy - 26, 4, hx, hy - 26, 64);
      gr.addColorStop(0, "rgba(255,180,70," + (0.30 * fl).toFixed(3) + ")");
      gr.addColorStop(1, "rgba(255,120,20,0)");
      ctx.fillStyle = gr;
      ctx.fillRect(hx - 66, hy - 92, 132, 132);
      // --- big flame: layered teardrops ~18% canvas height, flicker + lean ---
      var fs = 0.9 + 0.25 * (fl - 0.86) / 0.2 + 0.08 * Math.sin(tNow * 31);
      var lean = Math.sin(tNow * 7.7) * 5 + sway * 6;
      var fx = hx, fy = hy - 4;
      function flame(scaleX, scaleY, color, yOff) {
        var hgt = 54 * scaleY * fs, wid = 17 * scaleX * fs;
        var lx = lean * scaleY;
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.moveTo(fx - wid, fy + yOff);
        ctx.quadraticCurveTo(fx - wid * 0.85, fy + yOff - hgt * 0.5, fx + lx, fy + yOff - hgt);
        ctx.quadraticCurveTo(fx + wid * 0.85, fy + yOff - hgt * 0.5, fx + wid, fy + yOff);
        ctx.quadraticCurveTo(fx, fy + yOff + 8, fx - wid, fy + yOff);
        ctx.closePath();
        ctx.fill();
      }
      flame(1.4, 1.3, "rgba(255,90,0,0.7)", 0);
      flame(1.0, 1.0, "#ff9500", 0);
      flame(0.62, 0.72, "#ffd23e", -2);
      flame(0.3, 0.42, "#fff6d8", -3);
      ctx.restore();
    }

    /* ---------- HUD ---------- */
    function drawHud() {
      ctx.fillStyle = "rgba(0,0,0,0.45)";
      ctx.fillRect(4, 4, 118, 15);
      ctx.fillStyle = "#c88aff";
      ctx.font = "bold 10px monospace";
      ctx.textBaseline = "top";
      ctx.fillText("SHARDS " + shards + " / 1071", 8, 7);
      if (deposited > 0 && !altarOpen) {
        ctx.fillStyle = "rgba(0,0,0,0.45)";
        ctx.fillRect(4, 21, 118, 15);
        ctx.fillStyle = "#e9c8ff";
        ctx.fillText("ALTAR " + deposited + " / 7", 8, 24);
      }
      if (altarOpen) {
        ctx.save();
        ctx.translate(W / 2, 34);
        ctx.rotate(-0.06);
        ctx.font = "bold 15px monospace";
        var stamp = "IN CUSTODY (OF THE PUBLIC)";
        var sw = ctx.measureText(stamp).width;
        ctx.strokeStyle = "#c88aff";
        ctx.lineWidth = 2;
        ctx.strokeRect(-sw / 2 - 8, -4, sw + 16, 24);
        ctx.fillStyle = "#e9c8ff";
        ctx.fillText(stamp, -sw / 2, 2);
        ctx.restore();
        ctx.font = "bold 10px monospace";
      }
      var age = tNow - msgT;
      if (msg && age < 3.2) {
        var alpha = age > 2.2 ? (3.2 - age) : 1;
        ctx.font = "9px monospace";
        var tw = ctx.measureText(msg).width;
        ctx.fillStyle = "rgba(0,0,0," + (0.5 * alpha).toFixed(2) + ")";
        ctx.fillRect(W / 2 - tw / 2 - 5, H - 21, tw + 10, 13);
        ctx.fillStyle = "rgba(230,200,255," + alpha.toFixed(2) + ")";
        ctx.fillText(msg, W / 2 - tw / 2, H - 19);
      }
    }

    /* ---------- main loop: pauses when hidden/minimized/document hidden ---------- */
    var lastT = 0;
    function tick(ts) {
      tNow = ts / 1000;
      var visible = win && !win.hidden && !document.hidden;
      if (visible) {
        var dt = Math.min(0.05, lastT ? (ts - lastT) / 1000 : 0.016);
        update(dt);
        render();
        frames++;
        running = true;
      } else {
        running = false;
      }
      lastT = ts;
      cellar.x = px_; cellar.y = py; cellar.angle = angle; cellar.level = level; cellar.msg = msg;
      cellar.shards = shards; cellar.deposited = deposited; cellar.altarOpen = altarOpen;
      cellar.frames = frames; cellar.running = running;
      cellar.jimmy.x = jimmy.x; cellar.jimmy.y = jimmy.y; cellar.jimmy.frozen = jimmy.frozen;
      cellar.snail.x = snail.x; cellar.snail.y = snail.y;
      if (window.requestAnimationFrame) window.requestAnimationFrame(tick);
    }
    setStatus();
    if (window.requestAnimationFrame) window.requestAnimationFrame(tick);
  });

  /* ================= BOOT ================= */
  step("boot-auction", function () {
    updateAuction();
    setInterval(updateAuction, 30000);
  });
  step("boot-chain", function () {
    pollChain();
    setInterval(pollChain, 60000);
  });

  step("boot-open", function () { openWindow("win-manifesto"); });
  step("boot-pending-tx", function () {
    // F11: a refreshed pending tx stays visible instead of vanishing.
    try {
      var raw = localStorage.getItem("modelnet-pending-tx");
      if (!raw) return;
      var note = JSON.parse(raw);
      if (!note.hash || Date.now() - note.at > 24 * 60 * 60 * 1000) {
        localStorage.removeItem("modelnet-pending-tx"); return;
      }
      dlg("Pending transaction from earlier",
        "This terminal previously sent a transaction whose result was never " +
        "confirmed here:\n\n" + (note.title || "Transaction") + "\nTx: " + note.hash +
        "\n\nCheck it in your wallet before retrying — retrying could double-spend.",
        [{ label: "OK" },
         { label: "Forget it", fn: function () { forgetPendingTx(note.hash); } }]);
    } catch (e) { /* localStorage unavailable: skip */ }
  });

  /* ===== 1071 FILESYSTEM + RECYCLE BIN ===== */
  var FS1071 = window.MODELNET_FS1071;
  var FS_ENTRIES = (FS1071 && Array.isArray(FS1071.entries)) ? FS1071.entries : [];
  var FS_COUNT = (FS1071 && typeof FS1071.count === "number") ? FS1071.count : FS_ENTRIES.length;
  var FS_READY = !!(FS1071 && FS_ENTRIES.length);
  var fsIndex = null;
  var fsCurrent = [];
  var fsHistory = [];

  function fsSegs(p) {
    return String(p).split("/").filter(function (s) { return s !== ""; });
  }

  function fsTitle(seg) {
    var s = String(seg);
    try { s = decodeURIComponent(s); } catch (e) { /* keep raw */ }
    return s.replace(/[-_]+/g, " ");
  }

  function fsBuildIndex() {
    if (fsIndex) return fsIndex;
    var folders = Object.create(null);
    var files = [];
    FS_ENTRIES.forEach(function (e) {
      var raw = String(e[0]);
      if (!raw) return;
      var parts = fsSegs(raw);
      if (!parts.length) return;
      var isDir = /[\\/]\s*$/.test(raw);
      if (isDir) folders[parts.join("/")] = true;
      for (var i = 1; i < parts.length; i++) folders[parts.slice(0, i).join("/")] = true;
      if (!isDir) files.push({ path: raw, date: e[1] || "", parts: parts });
    });
    fsIndex = { folders: folders, files: files };
    return fsIndex;
  }

  function fsKey() { return fsCurrent.join("/"); }

  function fsAddress() { return "C:\\1071" + (fsCurrent.length ? "\\" + fsCurrent.join("\\") : ""); }

  function fsRow(icon, name, date, type, onClick) {
    var row = document.createElement("button");
    row.type = "button";
    row.className = "fs-row";
    var ic = document.createElement("span");
    ic.className = "fs-icon";
    ic.textContent = icon;
    var nm = document.createElement("span");
    nm.className = "fs-name";
    nm.textContent = name;
    var dt = document.createElement("span");
    dt.className = "fs-date";
    dt.textContent = date || "";
    var ty = document.createElement("span");
    ty.className = "fs-type";
    ty.textContent = type || "";
    row.appendChild(ic);
    row.appendChild(nm);
    row.appendChild(dt);
    row.appendChild(ty);
    row.addEventListener("click", onClick);
    return row;
  }

  function fsOpen(path) {
    var parts = fsSegs(path);
    var idx = fsBuildIndex();
    var hit = null;
    for (var i = 0; i < idx.files.length; i++) {
      if (idx.files[i].path === path) { hit = idx.files[i]; break; }
    }
    var name = fsTitle(parts[parts.length - 1]);
    var bar = $("file-titlebar");
    var ttl = $("file-title");
    var fp = $("file-path");
    var fd = $("file-date");
    var ft = $("file-type");
    var lk = $("file-link");
    if (bar) bar.textContent = name;
    if (ttl) ttl.textContent = name;
    if (fp) fp.textContent = "C:\\1071\\" + parts.join("\\");
    if (fd) fd.textContent = hit ? hit.date : "";
    if (ft) ft.textContent = "1071 Entry";
    if (lk) { lk.href = "https://1071.trade/" + path; lk.textContent = "Open at 1071.trade"; }
    openWindow("win-file");
  }

  function fsRender() {
    var list = $("exp-list");
    var status = $("exp-status");
    var addr = $("exp-address");
    if (addr) addr.value = fsAddress();
    if (!list) return;
    list.textContent = "";
    if (!FS_READY) {
      if (status) status.textContent = "1071 disk not loaded";
      return;
    }
    var idx = fsBuildIndex();
    var key = fsKey();
    var prefix = key ? key + "/" : "";
    var shown = 0;
    var folders = [];
    var files = [];

    Object.keys(idx.folders).forEach(function (f) {
      if (f.indexOf(prefix) !== 0 || f.length === prefix.length) return;
      var rest = f.slice(prefix.length);
      if (rest.indexOf("/") !== -1) return;
      folders.push({ name: rest, path: f });
    });
    folders.sort(function (a, b) {
      var x = a.name.toLowerCase(), y = b.name.toLowerCase();
      return x < y ? -1 : x > y ? 1 : 0;
    });
    folders.forEach(function (folder) {
      shown++;
      (function (p) {
        list.appendChild(fsRow("📁", folder.name, "", "folder", function () {
          fsHistory.push(fsCurrent.slice());
          fsCurrent = fsSegs(p);
          fsRender();
        }));
      })(folder.path);
    });

    idx.files.forEach(function (f) {
      if (f.parts.length !== fsCurrent.length + 1) return;
      if (f.parts.slice(0, fsCurrent.length).join("/") !== key) return;
      files.push(f);
    });
    files.sort(function (a, b) {
      var x = fsTitle(a.parts[a.parts.length - 1]).toLowerCase();
      var y = fsTitle(b.parts[b.parts.length - 1]).toLowerCase();
      return x < y ? -1 : x > y ? 1 : 0;
    });
    files.forEach(function (f) {
      shown++;
      (function (entry) {
        list.appendChild(fsRow("📄", fsTitle(entry.parts[entry.parts.length - 1]), entry.date, "1071 Entry", function () {
          fsOpen(entry.path);
        }));
      })(f);
    });

    if (status) status.textContent = shown + " object(s) · " + FS_COUNT + " entries · $MD · 1071.trade";
  }

  function fsBack() {
    if (!fsHistory.length) return;
    fsCurrent = fsHistory.pop();
    fsRender();
  }

  function fsUp() {
    if (!fsCurrent.length) return;
    fsHistory.push(fsCurrent.slice());
    fsCurrent = fsCurrent.slice(0, -1);
    fsRender();
  }

  function fsSearch(q) {
    var list = $("exp-list");
    var status = $("exp-status");
    if (!list) return;
    list.textContent = "";
    var idx = fsBuildIndex();
    var needle = q.toLowerCase();
    var hits = [];
    idx.files.forEach(function (f) {
      if (hits.length >= 100) return;
      var title = fsTitle(f.parts[f.parts.length - 1]);
      if (title.toLowerCase().indexOf(needle) === -1 && f.path.toLowerCase().indexOf(needle) === -1) return;
      hits.push(f);
    });
    hits.forEach(function (f) {
      var parent = f.parts.slice(0, -1).join("/");
      (function (p) {
        list.appendChild(fsRow("📄", fsTitle(f.parts[f.parts.length - 1]), f.date, parent, function () {
          fsOpen(p);
        }));
      })(f.path);
    });
    if (status) status.textContent = hits.length + " result(s) for \"" + q + "\" · PIXEL BRAIN";
  }

  function fsTrashOpen(item) {
    if (item.name === "NIO.gif") {
      var img = $("nio-img");
      var ph = $("nio-placeholder");
      var url = CFG.nioGifUrl || "";
      if (url) {
        if (img) { img.src = url; img.hidden = false; }
        if (ph) ph.hidden = true;
      } else {
        if (img) img.hidden = true;
        if (ph) ph.hidden = false;
      }
      openWindow("win-nio");
      return;
    }
    dlg(item.name, item.deleted + " — " + item.note + " (from " + item.from + ")");
  }

  function fsRenderTrash() {
    var list = $("trash-list");
    var status = $("trash-status");
    if (!list) return;
    list.textContent = "";
    var rows = (CFG.trash && CFG.trash.length) ? CFG.trash : [];
    rows.forEach(function (item) {
      (function (it) {
        list.appendChild(fsRow(it.name === "NIO.gif" ? "🗑" : "📄", it.name, it.deleted, it.from, function () {
          fsTrashOpen(it);
        }));
      })(item);
    });
    if (status) status.textContent = rows.length + " object(s) · restore unavailable";
  }

  function fsWire() {
    on("exp-back", "click", fsBack);
    on("exp-up", "click", fsUp);
    on("exp-search", "input", function () {
      var el = $("exp-search");
      var q = ((el && el.value) || "").trim();
      if (!q) { fsRender(); return; }
      fsSearch(q);
    });
    on("trash-restore", "click", function () { dlg("Recycle Bin", "Cannot restore. It's over."); });
    on("trash-empty", "click", function () { dlg("Empty Recycle Bin", "The trash is load-bearing."); });
  }

  step("boot-1071", function () {
    fsWire();
    fsRender();
    fsRenderTrash();
  });
})();
