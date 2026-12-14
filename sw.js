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
var VERSION = "modelnet-v4";
var SHELL_CACHE = VERSION + "-shell";
var STATIC_CACHE = VERSION + "-static";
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
    caches.open(SHELL_CACHE).then(function (c) { return c.addAll(SHELL); })
    /* no skipWaiting here: updates wait for the user's in-OS restart OK */
  );
});

self.addEventListener("activate", function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) {
        return k !== SHELL_CACHE && k !== STATIC_CACHE;
      }).map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener("message", function (e) {
  if (e.data && e.data.type === "SKIP_WAITING") self.skipWaiting();
});

function isConfig(url) { return /\/config\.js$/.test(url.pathname); }

self.addEventListener("fetch", function (e) {
  var req = e.request;
  if (req.method !== "GET") return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) return; // RPC etc: untouched

  /* config.js: network-first, no-store, cache only as last-resort offline copy */
  if (isConfig(url)) {
    e.respondWith(
      fetch(req, { cache: "no-store" }).then(function (res) {
        var copy = res.clone();
        caches.open(STATIC_CACHE).then(function (c) { c.put(req, copy); });
        return res;
      }).catch(function () { return caches.match(req); })
    );
    return;
  }

  /* navigations: network-first, shell cache, then Win95 offline page */
  if (req.mode === "navigate") {
    e.respondWith(
      fetch(req).then(function (res) {
        var copy = res.clone();
        caches.open(SHELL_CACHE).then(function (c) { c.put("./index.html", copy); });
        return res;
      }).catch(function () {
        return caches.match("./index.html").then(function (hit) {
          return hit || caches.match("./offline.html");
        });
      })
    );
    return;
  }

  /* static assets: stale-while-revalidate */
  e.respondWith(
    caches.match(req).then(function (hit) {
      var network = fetch(req).then(function (res) {
        if (res && res.ok) {
          var copy = res.clone();
          caches.open(STATIC_CACHE).then(function (c) { c.put(req, copy); });
        }
        return res;
      }).catch(function () { return hit; });
      return hit || network;
    })
  );
});
