"""files-test.py — Explorer/Notepad/Image viewer, real Chromium.
Usage: ~/workspace/tools/pw-venv/bin/python files-test.py [url]
Default: local index.html via file:// (multi-file, like Pages)."""
import os, sys
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
URL = sys.argv[1] if len(sys.argv) > 1 else 'file://' + os.path.join(HERE, 'index.html')
results = []
def check(name, cond, detail=''):
    results.append(bool(cond)); print(('PASS' if cond else 'FAIL'), name, detail)
def vis(pg, sel):
    return pg.evaluate(f"(()=>{{const e=document.querySelector('{sel}');"
                       f"return e?getComputedStyle(e).display!=='none'&&!e.hidden:false}})()")

with sync_playwright() as p:
    b = p.chromium.launch()
    # desktop
    pg = b.new_page(viewport={'width': 1280, 'height': 800})
    errors = []
    pg.on('pageerror', lambda e: errors.append(str(e)))
    pg.goto(URL); pg.wait_for_timeout(700)
    check('no page errors', not errors, '; '.join(errors[:3]))
    n = pg.evaluate("window.ModelNetFiles ? ModelNetFiles.count() : -1")
    check('file count > 830', n > 830, str(n))
    pg.evaluate("ModelNet95.openWindow('win-explorer')"); pg.wait_for_timeout(300)
    check('explorer visible', vis(pg, '#win-explorer'))
    check('tree visible', vis(pg, '.files-tree'))
    addr = pg.eval_on_selector('.files-address', 'e=>e.value')
    check('address C:\\MODELNET', addr == 'C:\\MODELNET', addr)
    rows = pg.eval_on_selector_all('.files-row', 'els=>els.map(e=>e.dataset.name)')
    check('README.TXT listed', 'README.TXT' in rows, str(rows[:8]))
    pg.screenshot(path=os.path.join(HERE, 'shot-files-explorer.png'))
    # open README in Notepad
    pg.evaluate("ModelNetFiles.open('MODELNET/README.TXT')"); pg.wait_for_timeout(300)
    check('notepad visible', vis(pg, '#win-notepad'))
    txt = pg.eval_on_selector('.files-notepad', 'e=>e.textContent')
    check('readme content real', len(txt) > 400 and 'ModelNet' in txt, str(len(txt)))
    pg.screenshot(path=os.path.join(HERE, 'shot-files-notepad.png'))
    # lore
    pg.evaluate("ModelNetFiles.open('MODELNET/LORE/DINU.TXT')"); pg.wait_for_timeout(200)
    txt = pg.eval_on_selector('.files-notepad', 'e=>e.textContent')
    check('dinu lore readable', 'Dinu' in txt and len(txt) > 200, str(len(txt)))
    # image viewer + zoom
    pg.evaluate("ModelNetFiles.open('MODELNET/PICTURES/FLAG.PNG')"); pg.wait_for_timeout(500)
    check('image viewer visible', vis(pg, '#win-image'))
    nat = pg.eval_on_selector('.files-img', 'e=>e.naturalWidth')
    check('image loaded', nat > 0, str(nat))
    pg.click('#win-image .files-toolbar .win95-btn:nth-child(2)'); pg.wait_for_timeout(200)
    st = pg.eval_on_selector('#win-image .statusbar span', 'e=>e.textContent')
    check('zoom works', '150%' in st, st)
    pg.screenshot(path=os.path.join(HERE, 'shot-files-image.png'))
    # navigate 1071 + open lore entry
    pg.evaluate("ModelNetFiles.explore('1071/01-CODEX')"); pg.wait_for_timeout(300)
    rows = pg.eval_on_selector_all('.files-row', 'els=>els.length')
    check('1071 folder rows', rows > 0, str(rows))
    pg.evaluate("ModelNetFiles.open('1071/01-CODEX/01A-Core/The-Law/Manifesto.TXT')")
    pg.wait_for_timeout(200)
    txt = pg.eval_on_selector('.files-notepad', 'e=>e.textContent')
    check('1071 entry readable stub', '1071.trade' in txt, txt[:60])
    # back/up/address
    pg.evaluate("ModelNetFiles.explore('MODELNET/WANTED')"); pg.wait_for_timeout(200)
    rows = pg.eval_on_selector_all('.files-row', 'els=>els.map(e=>e.dataset.name)')
    check('wanted dossiers listed', any('ERGO' in r for r in rows), str(rows))
    pg.click('#win-explorer .files-toolbar .win95-btn:nth-child(1)'); pg.wait_for_timeout(200)
    addr = pg.eval_on_selector('.files-address', 'e=>e.value')
    check('back works', 'WANTED' not in addr, addr)
    # search
    pg.fill('.files-search', 'constitution'); pg.wait_for_timeout(300)
    rows = pg.eval_on_selector_all('.files-row', 'els=>els.map(e=>e.dataset.name)')
    check('search finds constitution', any('CONSTITUTION' in r for r in rows), str(rows[:5]))
    check('no page errors end', not errors, '; '.join(errors[:3]))
    pg.close()
    # mobile 375 touch
    pg = b.new_page(viewport={'width': 375, 'height': 700}, has_touch=True, is_mobile=True)
    errors = []
    pg.on('pageerror', lambda e: errors.append(str(e)))
    pg.goto(URL); pg.wait_for_timeout(700)
    # FOUNDING.TXT auto-opens at boot and covers the mobile desktop.
    pg.tap('#win-manifesto .tb-close'); pg.wait_for_timeout(200)
    pg.tap('.desktop-icon[data-open="win-explorer"]'); pg.wait_for_timeout(400)
    check('mobile explorer opens on tap', vis(pg, '#win-explorer'))
    overflow = pg.evaluate("document.documentElement.scrollWidth <= 376")
    check('mobile no h-overflow', overflow)
    pg.screenshot(path=os.path.join(HERE, 'shot-files-mobile.png'))
    # tap README row
    pg.evaluate("ModelNetFiles.explore('MODELNET')"); pg.wait_for_timeout(200)
    pg.tap('.files-row[data-name="README.TXT"]'); pg.wait_for_timeout(400)
    check('mobile notepad opens on tap', vis(pg, '#win-notepad'))
    pg.screenshot(path=os.path.join(HERE, 'shot-files-notepad-mobile.png'))
    check('mobile no page errors', not errors, '; '.join(errors[:3]))
    b.close()
print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
