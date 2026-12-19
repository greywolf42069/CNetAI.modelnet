/* ModelNet State service worker.
 * Versioned precache of the app shell. Bump VERSION on every deploy that
 * changes shell files; old caches are deleted on activate.
 *
 * KILL SWITCH: if a bad SW ever ships, deploy a sw.js whose only job is
 *   self.addEventListener('install', () => self.skipWaiting());
 *   self.addEventListener('activate', e => e.waitUntil(
 *     caches.keys().then(ks => Promise.all(ks.map(k => caches.delete(k))))
 *       .then(() => self.registration.unregister())
 *       .then(() => self.clients.matchAll()).then(cs => cs.forEach(c => c.navigate(c.url)))));
 * That unregisters itself, wipes caches, and reloads clients clean.
 */
"use strict";
var VERSION = "modelnet-v27"; // 2026-12-19 genesis splits ruling: 35/65 seat split, founder+depth fees, reserve deleted, staking zero yield
var SHELL_CACHE = VERSION + "-shell";
var STATIC_CACHE = VERSION + "-static";
/* Config/board cache deliberately survives shell version bumps: the
 * offline copy + its timestamp are what the >1h tx age guard reads.
 * Deleting it on every SW update would erase the age evidence (F6). */
var CONFIG_CACHE = "modelnet-config-v1";
var SHELL = [
  "./",
  "./index.html",
  "./style.css",
  "./fs1071.js",
  "./app.js",
  "./ctxmenu.js",
  "./controlpanel.js",
  "./shell95.js",
  "./files-content.js",
  "./files.js",
  "./logo/modelnet-flag-512.png",
  "./logo/modelnet-logo-512.png",
  "./logo/modelnet-logo-premium-512.png",
  "./logo/modelnet-mono-512.png",
  "./bbs.js",
  "./dex.js",
  "./pwa.js",
  "./offline.html",
  "./manifest.webmanifest",
  "./pwa/icon-192.png",
  "./pwa/icon-512.png",
  "./pwa/icon-maskable-512.png",
  "./pwa/apple-touch-icon-180.png"
];
/* config.js is deliberately NOT precached: it carries deployment values
 * (addresses, launch flags) and must never be served stale. */

self.addEventListener("install", function (e) {
  e.waitUntil(
    caches.open(SHELL_CACHE).then(function (c) { return c.addAll(SHELL.map(function (u) { return new Request(u, { cache: "no-cache" }); })); })
    /* no skipWaiting here: updates wait for the user's in-OS restart OK */
  );
});

self.addEventListener("activate", function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) {
        return k !== SHELL_CACHE && k !== STATIC_CACHE && k !== CONFIG_CACHE;
      }).map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener("message", function (e) {
  if (!e.data) return;
  if (e.data.type === "SKIP_WAITING") self.skipWaiting();
  if (e.data.type === "GET_VERSION" && e.ports && e.ports[0])
    e.ports[0].postMessage({ type: "VERSION", version: VERSION });
});

function isConfig(url) { return /\/config\.js$/.test(url.pathname); }
function isBoard(url) { return /\/leaderboard\.json$/.test(url.pathname); }

/* Stamp a response copy with when it was fetched from the network.
 * Only res.ok responses are ever cached (F6): a 404 / SPA-fallback
 * page must never become the offline "config". */
function stampedCopy(res) {
  var headers = new Headers(res.headers);
  headers.set("x-modelnet-cached-at", String(Date.now()));
  return res.clone().text().then(function (body) {
    return new Response(body, { status: res.status, headers: headers });
  });
}
function cacheStamped(req, res) {
  return stampedCopy(res).then(function (copy) {
    return caches.open(CONFIG_CACHE).then(function (c) { return c.put(req, copy); });
  }).catch(function () { /* cache is best-effort */ });
}
/* Offline config fallback: serve the stamped copy with an appended
 * marker so app.js knows its age and refuses txs past 1h (F6).
 * An unstamped legacy copy is marked epoch 0 = infinitely old. */
function offlineConfig(req) {
  return caches.open(CONFIG_CACHE).then(function (c) { return c.match(req); })
    .then(function (hit) {
      if (!hit) return caches.match(req);
      var at = parseInt(hit.headers.get("x-modelnet-cached-at") || "0", 10) || 0;
      return hit.text().then(function (body) {
        return new Response(
          body + "\n;window.MODELNET_CONFIG&&(window.MODELNET_CONFIG.__offlineCachedAt=" + at + ");\n",
          { status: 200, headers: { "content-type": "text/javascript; charset=utf-8",
                                     "x-modelnet-cached-at": String(at) } });
      });
    }).then(function (res) {
      return res || new Response(
        "window.MODELNET_CONFIG=null;/* config unreachable and no offline copy */",
        { status: 200, headers: { "content-type": "text/javascript; charset=utf-8" } });
    });
}
function offlineBoard(req) {
  return caches.open(CONFIG_CACHE).then(function (c) { return c.match(req); })
    .then(function (hit) {
      return hit || new Response(JSON.stringify(
        { schema: "modelnet-leaderboard/1", preLaunch: true, rows: [],
          source: "offline, no cached board" }),
        { status: 200, headers: { "content-type": "application/json" } });
    });
}

self.addEventListener("fetch", function (e) {
  var req = e.request;
  if (req.method !== "GET") return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) return; // RPC etc: untouched

  /* config.js: network-first, no-store; cache ONLY res.ok, stamped,
   * as last-resort offline copy with age marker (F6). */
  if (isConfig(url)) {
    e.respondWith(
      fetch(req, { cache: "no-store" }).then(function (res) {
        if (res && res.ok) e.waitUntil(cacheStamped(req, res));
        return res;
      }).catch(function () { return offlineConfig(req); })
    );
    return;
  }

  /* leaderboard.json: same discipline — network-first, ok-only stamped
   * cache, honest pre-launch empty board offline with no copy. */
  if (isBoard(url)) {
    e.respondWith(
      fetch(req, { cache: "no-store" }).then(function (res) {
        if (res && res.ok) e.waitUntil(cacheStamped(req, res));
        return res;
      }).catch(function () { return offlineBoard(req); })
    );
    return;
  }

  /* navigations: network-first, shell cache, then Win95 offline page */
  if (req.mode === "navigate") {
    e.respondWith(
      fetch(req).then(function (res) {
        if (res && res.ok) {
          var copy = res.clone();
          caches.open(SHELL_CACHE).then(function (c) { c.put("./index.html", copy); });
        }
        return res;
      }).catch(function () {
        return caches.match("./index.html").then(function (hit) {
          return hit || caches.match("./offline.html");
        });
      })
    );
    return;
  }

  /* static assets: NETWORK-FIRST with no-cache revalidation, timeout
     race to cache, !ok/content-type fallback. Stale-while-revalidate
     mixed fresh index.html with stale app.js/style.css generations in
     in-app webviews (X preview 2026-12-17). Cache = offline fallback,
     current version only; captive-portal HTML never poisons JS/CSS. */
  function cacheHit() {
    return caches.open(STATIC_CACHE).then(function (c) { return c.match(req); })
      .then(function (hit) { return hit || caches.open(SHELL_CACHE).then(function (c) { return c.match(req); }); });
  }
  var network = fetch(req, { cache: "no-cache" }).then(function (res) {
    var ct = (res.headers.get("content-type") || "").toLowerCase();
    var poisoned = /\.(js|css)$/.test(url.pathname) && ct.indexOf("text/html") !== -1;
    if (!res.ok || poisoned) return cacheHit().then(function (hit) { return hit || res; });
    var copy = res.clone();
    caches.open(STATIC_CACHE).then(function (c) { c.put(req, copy); });
    return res;
  });
  var timeout = new Promise(function (resolve) {
    setTimeout(function () { cacheHit().then(function (hit) { if (hit) resolve(hit); }); }, 3500);
  });
  e.respondWith(Promise.race([network, timeout]).catch(function () { return cacheHit(); }));
});
