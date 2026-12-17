/* ModelNet PWA layer — install UX, deep links, share target, SW lifecycle.
 * Additive: the single-file bundle inlines this too, and every browser-API
 * use is guarded so file:// opens cleanly with no install/SW behavior. */
(function () {
  "use strict";
  var DEEP = {
    auction: "win-auction", wanted: "win-leaderboard", cellar: "win-game",
    disk: "win-explorer", manifesto: "win-manifesto", treasury: "win-treasury",
    addresses: "win-addresses", constitution: "win-constitution",
    shard: "win-shard", trash: "win-trash", bbs: "win-bbs"
  };
  function $(id) { return document.getElementById(id); }
  function openWin(id) {
    var el = document.querySelector('[data-open="' + id + '"]');
    if (el) { el.click(); return true; }
    var w = $(id);
    if (w) { w.hidden = false; return true; }
    return false;
  }

  /* ---- Win95 confirm dialog (own DOM, reuses OS classes) ---- */
  function osConfirm(title, msg, okLabel, onOk) {
    var old = $("win-pwa-dialog");
    if (old) old.remove();
    var d = document.createElement("div");
    d.className = "window win-dialog"; d.id = "win-pwa-dialog";
    d.style.cssText = "left:50%;top:32%;transform:translateX(-50%);width:min(400px,92vw);z-index:9100;";
    d.innerHTML =
      '<div class="titlebar"><span class="tb-title"></span>' +
      '<span class="tb-btns"><button class="tb-btn tb-close" aria-label="Close">&#10005;</button></span></div>' +
      '<div class="window-body"><div class="dlg-body"><span class="dlg-icon">&#128190;</span>' +
      '<span class="pwa-msg" style="user-select:text"></span></div>' +
      '<div class="dlg-btns"><button class="win95-btn pwa-ok"></button>' +
      '<button class="win95-btn pwa-cancel">Later</button></div></div>';
    d.querySelector(".tb-title").textContent = title;
    d.querySelector(".pwa-msg").textContent = msg;
    d.querySelector(".pwa-ok").textContent = okLabel;
    document.body.appendChild(d);
    function close() { d.remove(); }
    d.querySelector(".tb-close").addEventListener("click", close);
    d.querySelector(".pwa-cancel").addEventListener("click", close);
    d.querySelector(".pwa-ok").addEventListener("click", function () { close(); onOk(); });
  }

  /* ---- deep links: ?open=auction / #auction (manifest shortcuts) ---- */
  function handleDeepLink() {
    var key = null;
    try {
      key = new URLSearchParams(location.search).get("open");
      if (!key && location.hash.length > 1) key = location.hash.slice(1);
    } catch (e) { /* file:// oddities: ignore */ }
    if (key && DEEP[key]) setTimeout(function () { openWin(DEEP[key]); }, 350);
  }

  /* ---- share target: ?share_title=&share_text=&share_url= ---- */
  function handleShare() {
    var p;
    try { p = new URLSearchParams(location.search); } catch (e) { return; }
    var parts = [p.get("share_title"), p.get("share_text"), p.get("share_url")]
      .filter(function (s) { return s; });
    if (!parts.length) return;
    setTimeout(function () {
      osConfirm("Shared to ModelNet State",
        "Untrusted shared text:\n" + parts.join("\n"), "Open 1071 Disk",
        function () { openWin("win-explorer"); });
    }, 450);
  }

  /* ---- install UX ---- */
  var deferredPrompt = null;
  function standalone() {
    return (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
      window.matchMedia("(display-mode: window-controls-overlay)").matches ||
      navigator.standalone === true;
  }
  function isIOS() {
    return /iphone|ipad|ipod/i.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  }
  function showInstallUI(show) {
    ["sm-install", "icon-install"].forEach(function (id) {
      var el = $(id); if (el) el.hidden = !show;
    });
  }
  function refreshInstallUI() {
    if (standalone()) { showInstallUI(false); return; }
    showInstallUI(!!deferredPrompt || isIOS());
  }
  function doInstall() {
    var m = $("start-menu"); if (m) m.hidden = true;
    if (deferredPrompt) {
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(function () {
        deferredPrompt = null; refreshInstallUI();
      });
    } else if (isIOS()) {
      osConfirm("Install ModelNet State",
        "Tap Share, then \"Add to Home Screen\". The state installs as its own app — no store, no account.",
        "Got it", function () {});
    }
  }
  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault();
    deferredPrompt = e;
    refreshInstallUI();
  });
  window.addEventListener("appinstalled", function () {
    deferredPrompt = null;
    showInstallUI(false);
  });
  ["sm-install", "icon-install"].forEach(function (id) {
    var el = $(id);
    if (el) el.addEventListener("click", doInstall);
  });
  refreshInstallUI();

  /* ---- service worker: https/localhost only; update via in-OS dialog ---- */
  function registerSW() {
    if (!("serviceWorker" in navigator)) return;
    if (location.protocol !== "https:" &&
        !/^(localhost|127\.0\.0\.1)$/.test(location.hostname)) return;
    navigator.serviceWorker.register("./sw.js", { updateViaCache: "none" }).then(function (reg) {
      function updateReady(worker) {
        // F6: a waiting update blocks TRANSACTIONS (app.js preflight /
        // doSend read this flag), never browsing. Deferring with
        // "Later" keeps the block until restart — shell and config
        // generations must not mix mid-send.
        window.MODELNET_UPDATE_WAITING = true;
        try {
          window.dispatchEvent(new CustomEvent("modelnet:update-waiting"));
        } catch (e) { /* flag above is the contract */ }
        osConfirm("ModelNet95 Update",
          "A new version of the state terminal is ready. Restart to apply? " +
          "Browsing still works, but transactions are paused until you restart.",
          "Restart", function () {
            worker.postMessage({ type: "SKIP_WAITING" });
          });
      }
      function watch(worker) {
        if (!worker) return;
        worker.addEventListener("statechange", function () {
          if (worker.state === "installed" && navigator.serviceWorker.controller)
            updateReady(worker);
        });
      }
      if (reg.waiting && navigator.serviceWorker.controller)
        updateReady(reg.waiting);
      reg.addEventListener("updatefound", function () { watch(reg.installing); });
      setInterval(function () { reg.update().catch(function () {}); }, 60 * 60 * 1000);
    }).catch(function () { /* SW is enhancement, never a boot dependency */ });
    var reloading = false;
    var hadController = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.addEventListener("controllerchange", function () {
      // First install claims the page too — that is not an update, don't reload.
      if (!hadController) { hadController = true; return; }
      if (reloading) return; reloading = true; location.reload();
    });
  }

  handleDeepLink();
  handleShare();
  if (document.readyState === "complete") registerSW();
  else window.addEventListener("load", registerSW);
})();
