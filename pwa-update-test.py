"""ModelNet95 PWA update flow — LIVE test on localhost, real Chromium 375px.

Deploys shell v1 to a temp dir, installs the SW, then:
 1. config.js-only change -> reload -> new config served (never stale),
    no SW update needed.
 2. shell v2 (sw VERSION bump + marker) -> registration.update() (what the
    hourly timer does) -> in-OS update dialog appears (computed visible)
    -> tap Restart -> skipWaiting -> controllerchange reload -> v2 shell
    cache active, v1 cache deleted, config still fresh, app still works.
Also: first install must not reload-loop the page.

Run: ~/workspace/tools/pw-venv/bin/python pwa-update-test.py
"""
import os, re, shutil, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
results = []
def check(name, cond, detail=''):
    results.append((name, bool(cond), detail))
    print(('PASS' if cond else 'FAIL'), name, detail)

ROOT = tempfile.mkdtemp(prefix='modelnet-pwa-')
for f in ['index.html','style.css','app.js','config.js','fs1071.js','pwa.js',
          'ctxmenu.js','controlpanel.js','shell95.js','files-content.js',
          'files.js','bbs.js','dex.js','sw.js','offline.html','manifest.webmanifest']:
    shutil.copy(os.path.join(HERE, f), os.path.join(ROOT, f))
shutil.copytree(os.path.join(HERE, 'pwa'), os.path.join(ROOT, 'pwa'))
shutil.copytree(os.path.join(HERE, 'logo'), os.path.join(ROOT, 'logo'))

def stamp(marker, sw_version, mock_sold):
    idx = open(os.path.join(ROOT, 'index.html')).read()
    idx = re.sub(r'<meta name="mn-marker"[^>]*>', '', idx)
    idx = idx.replace('</head>', f'<meta name="mn-marker" content="{marker}"></head>', 1)
    open(os.path.join(ROOT, 'index.html'), 'w').write(idx)
    app = open(os.path.join(ROOT, 'app.js')).read()
    app = re.sub(r'/\*MN-MARKER:[^*]*\*/', '', app) + f'\n/*MN-MARKER:{marker}*/\n'
    open(os.path.join(ROOT, 'app.js'), 'w').write(app)
    sw = open(os.path.join(ROOT, 'sw.js')).read()
    sw = re.sub(r'var VERSION = "[^"]+"', f'var VERSION = "{sw_version}"', sw)
    open(os.path.join(ROOT, 'sw.js'), 'w').write(sw)
    cfg = open(os.path.join(ROOT, 'config.js')).read()
    cfg = re.sub(r'mockSold: \d+', f'mockSold: {mock_sold}', cfg)
    open(os.path.join(ROOT, 'config.js'), 'w').write(cfg)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        path = self.path.split('?')[0].lstrip('/') or 'index.html'
        full = os.path.join(ROOT, path)
        if not os.path.isfile(full):
            self.send_response(404); self.end_headers(); return
        payload = open(full, 'rb').read()
        ctype = {'html':'text/html','js':'text/javascript','css':'text/css',
                 'webmanifest':'application/manifest+json','png':'image/png'}.get(
                 path.rsplit('.',1)[-1], 'application/octet-stream')
        self.send_response(200); self.send_header('content-type', ctype)
        self.send_header('cache-control', 'no-store')
        self.send_header('content-length', str(len(payload))); self.end_headers()
        self.wfile.write(payload)

server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{server.server_address[1]}/'

def marker(pg):
    return pg.evaluate("document.querySelector('meta[name=mn-marker]')?.content||''")
def mock_sold(pg):
    return pg.evaluate("window.MODELNET_CONFIG && window.MODELNET_CONFIG.mockSold")

stamp('v1', 'modelnet-v1', 0)
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={'width':375,'height':700}, has_touch=True, is_mobile=True)
    pg = ctx.new_page()
    errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE); pg.wait_for_timeout(800)
    check('v1: shell v1 + config v1', marker(pg) == 'v1' and mock_sold(pg) == 0,
          f'{marker(pg)} mockSold={mock_sold(pg)}')
    pg.evaluate("window.__noReload = 42")
    pg.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null",
                         timeout=10000)
    pg.wait_for_timeout(1500)
    check('v1: SW controlling, first install did not reload page',
          pg.evaluate("window.__noReload") == 42)
    caches = pg.evaluate("caches.keys()")
    check('v1: v1 shell cache exists', 'modelnet-v1-shell' in caches, str(caches))

    # 1. config-only change: must never be stale, no SW bump
    stamp('v1', 'modelnet-v1', 777)
    pg.reload(); pg.wait_for_timeout(900)
    check('config: change served fresh under active SW (no stale config)',
          mock_sold(pg) == 777, f'mockSold={mock_sold(pg)}')

    # 2. shell v2 deploy
    stamp('v2', 'modelnet-v2', 888)
    pg.evaluate("navigator.serviceWorker.getRegistration().then(r => r.update())")
    pg.wait_for_function(
        "(()=>{const e=document.querySelector('#win-pwa-dialog');"
        "return e && getComputedStyle(e).display!=='none'})()", timeout=15000)
    check('v2: in-OS update dialog appears (computed visible)',
          'new version' in pg.evaluate("document.querySelector('#win-pwa-dialog .pwa-msg').textContent"))
    pg.screenshot(path=os.path.join(HERE, 'shot-pwa-update.png'))
    pg.locator('#win-pwa-dialog .pwa-ok').tap()
    # skipWaiting -> controllerchange -> pwa.js reloads -> v2 shell
    pg.wait_for_function(
        "document.querySelector('meta[name=mn-marker]')?.content==='v2'"
        " && window.MODELNET_CONFIG && window.MODELNET_CONFIG.mockSold===888",
        timeout=15000)
    pg.wait_for_timeout(800)
    check('v2: after Restart, v2 shell + fresh config serve',
          marker(pg) == 'v2' and mock_sold(pg) == 888,
          f'{marker(pg)} mockSold={mock_sold(pg)}')
    caches = pg.evaluate("caches.keys()")
    check('v2: v2 cache active, v1 caches deleted',
          'modelnet-v2-shell' in caches and not any(c.startswith('modelnet-v1') for c in caches),
          str(caches))
    cached_app = pg.evaluate(
        "caches.match('./app.js').then(r => r ? r.text() : '').then(t => t.slice(-40))")
    check('v2: precached app.js is the v2 build', 'MN-MARKER:v2' in cached_app, cached_app.strip())
    # app still works post-update: Start menu tap
    pg.tap('#start-btn'); pg.wait_for_timeout(350)
    check('v2: app functional after update (Start opens)',
          pg.evaluate("getComputedStyle(document.querySelector('#start-menu')).display") != 'none')
    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    check('v2: Start collapses', pg.evaluate(
        "getComputedStyle(document.querySelector('#start-menu')).display") == 'none')
    # offline: shell + last config from cache
    ctx.set_offline(True)
    pg.reload(); pg.wait_for_timeout(1200)
    check('offline: shell serves from SW cache with last config',
          marker(pg) == 'v2' and mock_sold(pg) == 888, f'{marker(pg)} mockSold={mock_sold(pg)}')
    ctx.set_offline(False)
    check('no page JS errors', not errs, '; '.join(errs[:2]))
    b.close()

server.shutdown(); shutil.rmtree(ROOT, ignore_errors=True)
passed = sum(1 for _, ok, _ in results if ok)
print(f'\n{passed}/{len(results)} passed')
sys.exit(0 if passed == len(results) else 1)
