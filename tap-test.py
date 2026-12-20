"""ModelNet95 tap script — TEST_USER.md, real headless Chromium, 375px touch.

Run: ~/workspace/tools/pw-venv/bin/python tap-test.py [url]
Default: single-file bundle modelnet95.html next to this script.
Asserts COMPUTED visibility (getComputedStyle), single tap only.
"""
import os
import sys
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
URL = sys.argv[1] if len(sys.argv) > 1 else 'file://' + os.path.join(HERE, 'modelnet95.html')
results = []


def check(name, cond, detail=''):
    results.append((name, bool(cond), detail))
    print(('PASS' if cond else 'FAIL'), name, detail)


def disp(pg, sel):
    return pg.evaluate(
        f"(()=>{{const e=document.querySelector('{sel}');"
        f"return e?getComputedStyle(e).display:'MISSING'}})()")


def vis(pg, sel):
    return disp(pg, sel) != 'none'


with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={'width': 375, 'height': 700},
                    has_touch=True, is_mobile=True)
    errors = []
    pg.on('pageerror', lambda e: errors.append(str(e)))
    pg.goto(URL)
    pg.wait_for_timeout(600)

    check('load: start menu hidden (computed)', not vis(pg, '#start-menu'), disp(pg, '#start-menu'))
    for w in ['#win-auction', '#win-leaderboard', '#win-treasury',
              '#win-addresses', '#win-constitution', '#win-dialog', '#win-shard', '#win-game']:
        check(f'load: {w} hidden (computed)', not vis(pg, w), disp(pg, w))
    check('load: desktop icons visible on mobile',
          vis(pg, '.desktop-icon'), disp(pg, '.desktop-icon'))
    check('load: 1071 shard icon visible',
          vis(pg, '.desktop-icon[data-open="win-shard"]'))
    check('load: taskbar visible', vis(pg, '#taskbar'))
    pg.screenshot(path=os.path.join(HERE, 'shot-load.png'))

    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    check('1a tap Start -> menu opens', vis(pg, '#start-menu'))
    pg.screenshot(path=os.path.join(HERE, 'shot-menu-open.png'))
    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    check('1b tap Start again -> menu collapses', not vis(pg, '#start-menu'))

    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    check('2a menu reopened', vis(pg, '#start-menu'))
    pg.touchscreen.tap(350, 120); pg.wait_for_timeout(300)
    check('2b tap outside -> menu collapses', not vis(pg, '#start-menu'))


    def show_desktop():
        # mobile: open window is maximized; minimize it to reach icons
        pg.evaluate("""(() => { document.querySelectorAll('.window:not([hidden]):not(.win-dialog) .tb-min')
          .forEach(m => m.click()); })()""")
        pg.wait_for_timeout(200)
    icons = pg.evaluate(
        "Array.from(document.querySelectorAll('.desktop-icon[data-open]'))"
        ".map(e=>e.dataset.open)")
    check('3 icons present', len(icons) >= 6, str(icons))
    for wid in icons:
        show_desktop()
        pg.tap(f'.desktop-icon[data-open="{wid}"]'); pg.wait_for_timeout(250)
        check(f'3 tap icon -> #{wid} opens', vis(pg, f'#{wid}'))
    # win-game opens last in the icon loop and covers win-shard — re-tap the
    # shard icon to refocus/raise it before the paint check
    show_desktop()
    pg.tap('.desktop-icon[data-open="win-shard"]'); pg.wait_for_timeout(250)
    pg.screenshot(path=os.path.join(HERE, 'shot-shard.png'))
    # paint-level: topmost element at shard window center must be inside it
    painted = pg.evaluate("""(() => {
      const e=document.querySelector('#win-shard'); const r=e.getBoundingClientRect();
      const el=document.elementFromPoint(r.x+r.width/2, Math.min(r.y+60, innerHeight-60));
      return el ? (e.contains(el) || el===e) : false})()""")
    check('3b shard window actually painted (elementFromPoint)', painted)
    in_view = pg.evaluate("""(() => {
      const r=document.querySelector('#win-shard').getBoundingClientRect();
      return r.x>=0 && r.x+r.width<=innerWidth+1 && r.height<=innerHeight})()""")
    check('3c shard window geometry inside viewport', in_view)

    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    items = pg.evaluate(
        "Array.from(document.querySelectorAll('#start-menu [data-open]'))"
        ".map(e=>e.dataset.open)")
    check('4 menu items present', len(items) >= 6, str(items))
    for wid in items:
        if not vis(pg, '#start-menu'):
            pg.tap('#start-btn'); pg.wait_for_timeout(250)
        pg.tap(f'#start-menu [data-open="{wid}"]'); pg.wait_for_timeout(250)
        check(f'4 tap menu item -> #{wid} opens + menu collapses',
              vis(pg, f'#{wid}') and not vis(pg, '#start-menu'))

    show_desktop()
    pg.tap('.desktop-icon[data-open="win-auction"]'); pg.wait_for_timeout(250)
    pg.tap('#win-auction .tb-min'); pg.wait_for_timeout(250)
    check('5a minimize hides window', not vis(pg, '#win-auction'))
    restored = pg.evaluate("""(() => {
      const btns=[...document.querySelectorAll('#taskbar-windows .task-btn')];
      const b=btns.find(x=>/auction|seat/i.test(x.textContent))||btns[0];
      if(b){b.click(); return b.textContent} return null})()""")
    pg.wait_for_timeout(250)
    check('5b taskbar restores window', vis(pg, '#win-auction'), str(restored))
    pg.tap('#win-auction .tb-max'); pg.wait_for_timeout(250)
    check('5c maximize applies', pg.evaluate(
        "document.querySelector('#win-auction').classList.contains('maximized')"))
    pg.tap('#win-auction .tb-max'); pg.wait_for_timeout(200)
    pg.tap('#win-auction .tb-close'); pg.wait_for_timeout(250)
    check('5d close hides window', not vis(pg, '#win-auction'))

    show_desktop()
    pg.tap('.desktop-icon[data-open="win-auction"]'); pg.wait_for_timeout(300)
    pg.tap('#auc-buy-btn'); pg.wait_for_timeout(300)
    check('6a tap Buy -> dialog visible', vis(pg, '#win-dialog'))
    pg.evaluate("document.querySelector('#win-dialog .tb-close').click()")
    pg.wait_for_timeout(200)
    show_desktop()
    pg.tap('.desktop-icon[data-open="win-leaderboard"]'); pg.wait_for_timeout(300)
    sponsor = pg.evaluate("""(() => {
      const els=[...document.querySelectorAll('#win-leaderboard button')];
      const b=els.find(x=>/sponsor/i.test(x.textContent));
      if(b){b.scrollIntoView(); return true} return false})()""")
    if sponsor:
        pg.evaluate("""[...document.querySelectorAll('#win-leaderboard button')]
          .find(x=>/sponsor/i.test(x.textContent)).click()""")
        pg.wait_for_timeout(300)
        check('6b tap Sponsor -> dialog/validation visible', vis(pg, '#win-dialog'))
        pg.evaluate("document.querySelector('#win-dialog .tb-close').click()")
    else:
        check('6b sponsor button exists', False)

    pg.evaluate("document.querySelector('#connect-btn')?.scrollIntoView()")
    pg.tap('#connect-btn'); pg.wait_for_timeout(400)
    check('7 tap Connect -> visible feedback', vis(pg, '#win-dialog'))
    pg.evaluate("document.querySelector('#win-dialog .tb-close').click()")
    pg.wait_for_timeout(200)

    show_desktop()
    pg.tap('.desktop-icon[data-open="win-auction"]'); pg.wait_for_timeout(300)
    before = pg.evaluate("document.querySelector('#auc-quote')?.textContent||''")
    pg.fill('#auc-qty', '7'); pg.wait_for_timeout(300)
    after = pg.evaluate("document.querySelector('#auc-quote')?.textContent||''")
    check('8 qty change updates quote', before != after and after.strip() != '',
          f'{before!r} -> {after!r}')

    check('9a taskbar visible at 375px', vis(pg, '#taskbar'))
    overflow = pg.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check('9b no horizontal page overflow', overflow <= 1, f'overflow={overflow}px')
    pg.screenshot(path=os.path.join(HERE, 'shot-final.png'))

    pg.reload(); pg.wait_for_timeout(600)
    check('10a reload: menu hidden', not vis(pg, '#start-menu'))
    check('10a2 reload: shard window hidden', not vis(pg, '#win-shard'))
    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    check('10b reload: Start opens menu', vis(pg, '#start-menu'))
    pg.tap('#start-btn'); pg.wait_for_timeout(300)
    check('10c reload: Start collapses menu', not vis(pg, '#start-menu'))

    # ---- CELLAR OF THE 1071 game checks ----
    show_desktop()
    pg.tap('.desktop-icon[data-open="win-game"]'); pg.wait_for_timeout(600)
    check('11a tap game icon -> #win-game visible', vis(pg, '#win-game'))
    nonblack = pg.evaluate("""(() => {
      const c = document.querySelector('#game-canvas');
      const g = c.getContext('2d');
      const d = g.getImageData(0, 0, c.width, c.height).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4 * 97) {
        if (d[i] + d[i+1] + d[i+2] > 12) n++;
      }
      return n})()""")
    check('11b canvas renders non-black pixels', nonblack > 50, f'nonblack samples={nonblack}')
    f1 = pg.evaluate("window.__cellar ? window.__cellar.frames : -1")
    pg.wait_for_timeout(700)
    f2 = pg.evaluate("window.__cellar ? window.__cellar.frames : -1")
    check('11c frames advance while open', f2 > f1 >= 0, f'{f1} -> {f2}')
    xy0 = pg.evaluate("[window.__cellar.x, window.__cellar.y]")
    pg.keyboard.down('w'); pg.wait_for_timeout(700); pg.keyboard.up('w')
    xy1 = pg.evaluate("[window.__cellar.x, window.__cellar.y]")
    moved = abs(xy1[0] - xy0[0]) + abs(xy1[1] - xy0[1])
    check('11d keyboard w moves player', moved > 0.05, f'moved={moved:.3f} from {xy0} to {xy1}')
    pg.screenshot(path=os.path.join(HERE, 'shot-game.png'))
    pg.tap('#win-game .tb-close'); pg.wait_for_timeout(500)
    check('11e close -> #win-game hidden', not vis(pg, '#win-game'))
    f3 = pg.evaluate("window.__cellar.frames")
    pg.wait_for_timeout(700)
    f4 = pg.evaluate("window.__cellar.frames")
    check('11f frames stop when window closed', f4 == f3, f'{f3} -> {f4}')


    # 12 drag: icon drag moves icon, tap still opens; window titlebar drag moves window
    icon = pg.query_selector('.desktop-icon[data-open="win-treasury"]')
    ib0 = icon.bounding_box()
    pg.mouse.move(ib0['x'] + ib0['width']/2, ib0['y'] + 10)
    pg.mouse.down(); pg.mouse.move(ib0['x'] + 160, ib0['y'] + 120, steps=12); pg.mouse.up()
    pg.wait_for_timeout(400)
    ib1 = icon.bounding_box()
    check('12a mobile icon drag disabled (grid fixed)', abs(ib1['x']-ib0['x']) <= 2 and abs(ib1['y']-ib0['y']) <= 2,
          f"{ib0['x']:.0f},{ib0['y']:.0f} -> {ib1['x']:.0f},{ib1['y']:.0f}")
    check('12b drag did not open window', not vis(pg, '#win-treasury'))
    show_desktop()
    pg.tap('.desktop-icon[data-open="win-treasury"]'); pg.wait_for_timeout(500)
    check('12c tap after drag still opens', vis(pg, '#win-treasury'))
    wb0 = pg.query_selector('#win-treasury').bounding_box()
    tb = pg.query_selector('#win-treasury .titlebar').bounding_box()
    pg.mouse.move(tb['x'] + 60, tb['y'] + tb['height']/2)
    pg.mouse.down(); pg.mouse.move(tb['x'] + 20, tb['y'] + 140, steps=12); pg.mouse.up()
    pg.wait_for_timeout(400)
    wb1 = pg.query_selector('#win-treasury').bounding_box()
    check('12d mobile window drag disabled (maximized)', abs(wb1['y']-wb0['y']) <= 2,
          f"y {wb0['y']:.0f} -> {wb1['y']:.0f}")


    # 13 CELLAR features: Jimmy freeze/stalk, eclipse altar, snail companion
    pg.evaluate("document.querySelector('#win-treasury .tb-close').click()")
    pg.wait_for_timeout(300)
    show_desktop()
    pg.tap('.desktop-icon[data-open="win-game"]'); pg.wait_for_timeout(700)
    pg.evaluate("window.__cellar.debug.setPlayer(11.2,10.4,0); window.__cellar.debug.setJimmy(13.4,10.4); window.__cellar.debug.setSnail(2.6,3.6)")
    pg.wait_for_timeout(300)
    j0 = pg.evaluate("[window.__cellar.jimmy.x, window.__cellar.jimmy.y, window.__cellar.jimmy.frozen]")
    pg.wait_for_timeout(900)
    j1 = pg.evaluate("[window.__cellar.jimmy.x, window.__cellar.jimmy.y]")
    check('13a Jimmy freezes when watched', j0[2] and abs(j1[0]-j0[0]) < 0.01 and abs(j1[1]-j0[1]) < 0.01,
          f'{j0} -> {j1}')
    pg.evaluate("window.__cellar.debug.setPlayer(11.2,10.4,3.14159)")  # look away
    pg.wait_for_timeout(1200)
    j2 = pg.evaluate("[window.__cellar.jimmy.x, window.__cellar.jimmy.frozen]")
    check('13b Jimmy stalks when unwatched', (not j2[1]) and j2[0] < j1[0] - 0.3, f'x {j1[0]:.2f} -> {j2[0]:.2f}')
    pg.evaluate("window.__cellar.debug.setJimmy(2.5,13.5); window.__cellar.debug.giveShards(3); window.__cellar.debug.setPlayer(8.5,7.8,-1.5708); window.__cellar.debug.use()")
    pg.wait_for_timeout(300)
    dep = pg.evaluate("[window.__cellar.deposited, window.__cellar.altarOpen]")
    check('13c altar partial deposit 3/7, eclipse shut', dep == [3, False], str(dep))
    pg.evaluate("window.__cellar.debug.giveShards(7); window.__cellar.debug.use()")
    pg.wait_for_timeout(300)
    dep2 = pg.evaluate("[window.__cellar.deposited, window.__cellar.altarOpen]")
    check('13d altar 7/7 -> eclipse opens', dep2 == [7, True], str(dep2))
    pg.evaluate("window.__cellar.debug.setPlayer(11.0,11.6,0); window.__cellar.debug.setSnail(13.6,11.6)")
    pg.wait_for_timeout(200)
    s0 = pg.evaluate("window.__cellar.snail.x")
    pg.wait_for_timeout(1500)
    s1 = pg.evaluate("window.__cellar.snail.x")
    check('13e crystal snail follows player', s1 < s0 - 0.3, f'x {s0:.2f} -> {s1:.2f}')

    # 14 CHAPEL: stairs up/down, locked doors, state preserved, snail follows
    pg.evaluate("window.__cellar.debug.giveShards(5); window.__cellar.debug.setPlayer(14.1,2.5,0); window.__cellar.debug.use()")
    pg.wait_for_timeout(1800)
    up = pg.evaluate("[window.__cellar.level, window.__cellar.shards, window.__cellar.snail.x, window.__cellar.snail.y]")
    check('14a stairs up -> chapel, shards preserved, snail followed',
          up[0] == 1 and up[1] == 5 and abs(up[2]-8.5) < 1.6, str(up))
    pg.evaluate("window.__cellar.debug.setPlayer(4.2,8.5,3.14159); window.__cellar.debug.use()")
    pg.wait_for_timeout(300)
    door = pg.evaluate("[window.__cellar.level, window.__cellar.msg]")
    check('14b locked chapel door -> two weeks, absolutely',
          door[0] == 1 and 'two weeks' in door[1], str(door))
    pg.evaluate("window.__cellar.debug.setPlayer(9.5,20.6,-1.5708); window.__cellar.debug.use()")
    pg.wait_for_timeout(1800)
    down = pg.evaluate("[window.__cellar.level, window.__cellar.shards, window.__cellar.deposited]")
    check('14c stairs down -> cellar, state preserved', down == [0, 5, 7], str(down))
    pg.evaluate("window.__cellar.debug.setPlayer(2.2,2.5,0.5); window.__cellar.debug.setJimmy(13.5,13.5); window.__cellar.debug.setSnail(3.4,3.6)")
    pg.wait_for_timeout(700)
    pg.screenshot(path=os.path.join(HERE, 'shot-game.png'))

    check('no page JS errors', len(errors) == 0, '; '.join(errors[:3]))
    b.close()

passed = sum(1 for _, ok, _ in results if ok)
print(f'\n{passed}/{len(results)} passed')
sys.exit(0 if passed == len(results) else 1)
