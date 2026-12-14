# ModelNet95 — Shell Canon + UX Audit (Lane C)

Audited 2026-12-13 against Windows 95 shell canon. Scope: `frontend/shell95.js`
(this lane) + this file. Lane A owns context menus / marquee / rename; Lane B
owns Control Panel / wallpapers / pointers / trail / screensaver / sounds /
date-time / system. This lane does not duplicate A or B; it calls
`window.ModelNet95.openControlPanel(tab)` and `.ding(type)` when present and
degrades to an honest dialog when absent.

Existing shell (app.js + index.html + style.css, read-only for this lane):
desktop icons (single-click open, drag, select), windows (drag, touch drag,
min/max/close, titlebar dblclick maximize, focus z-order, greyed unfocused
titlebars), taskbar (Start button, task buttons with active state, wallet chip,
clock), Start menu (banner + flat app list + repo link), reused Win95 dialog
(`dlg`), 1071 Explorer/Recycle Bin, CELLAR game, mobile icon rail (≤700px),
PWA install/offline. API: `window.ModelNet95 {openWindow, closeWindow,
minimizeWindow, restoreWindow, focusWindow, toggleMaximize, toggleStartMenu,
dlg, syncTaskbar}`.

## Gap table vs Win95 canon

| Canon feature | Status before | Owner |
|---|---|---|
| Desktop icons, select, drag | present | app.js |
| Window drag / min / max / close / focus | present | app.js |
| Taskbar task buttons, active state | present | app.js |
| Start button + menu + banner | present (flat list only) | app.js |
| Clock in tray (click → FOUNDING.TXT) | present | app.js |
| Programs submenu (flyout, all windows) | missing | **this lane** |
| Settings → Control Panel | missing | **this lane** (opens Lane B panel) |
| Find → Find window | missing | **this lane** |
| Help → Help window (topics tree) | missing | **this lane** |
| Run… dialog + command history | missing | **this lane** |
| Shut Down… dialog + shutdown/restart/logoff/standby sequences | missing | **this lane** |
| Boot splash (logo, progress, skippable) | missing | **this lane** |
| Alt-Tab switcher overlay | missing | **this lane** |
| Ctrl+Esc / Win key → Start; Esc closes; Alt+F4 closes | missing | **this lane** |
| Ctrl+Alt+Del security dialog (Close Program / End Task) | missing | **this lane** |
| BSOD easter egg (Run `bsod`, 2nd CAD, Konami) | missing | **this lane** |
| Tray icons (volume / network / shard) + clock date tooltip | missing (clock had native title only) | **this lane** |
| Minimize/restore wireframe ghost animation | missing | **this lane** |
| Window shade (middle/Alt+click titlebar) | missing | **this lane** |
| Edge snap (top maximize, left/right half-tile) | missing (post-95, expected now) | **this lane** |
| Desktop icon tooltips (custom, hover + long-press) | missing | **this lane** |
| Hourglass cursor on window open | missing | **this lane** |
| Right-click context menus (desktop/icon/taskbar) | missing | Lane A |
| Desktop marquee selection, icon rename | missing | Lane A |
| Control Panel (Display/Mouse/Sounds/DateTime/System) | missing | Lane B |
| Wallpapers, pointer schemes, cursor trail | missing | Lane B |
| Screensaver, system sounds (`ding`) | missing | Lane B |
| Documents / Favorites / Log Off in Start menu | missing | this lane covers Log Off via Shut Down dialog; Documents/Favorites deliberately skipped (no recent-docs store yet — revisit if Lane A adds one) |
| Window resize handles | missing | nobody yet — windows are fixed-width; flagged, not in any lane's scope |
| Cascade / Tile windows (taskbar menu) | missing | Lane A (taskbar context menu) — snap half-tiling here is the interim |
| Show Desktop button | missing | nobody — Win98+ canon anyway; Alt-Tab + minimize cover it |
| Quick Launch | missing | nobody — Win98/IE4 canon, skip |
| Start menu keyboard navigation (arrows) | partial (Tab works, items are buttons) | flagged; Esc/Ctrl+Esc here, arrow-key roving left for a follow-up |
| System tray overflow / hidden icons | n/a | three icons fit; no overflow needed |

## Design decisions

- **Single-click canon deviation kept.** Win95 is double-click; this desktop
  already opens on single click (mobile-first tap contract, tap-test). Shell
  additions follow the existing contract, not 1995's.
- **New Start items carry no `data-open`.** tap-test sweeps
  `#start-menu [data-open]` and taps each; hidden flyout items would break it.
  Shell items use `data-shell` and their own handlers. Existing items untouched.
- **Boot splash is `pointer-events:none`** and dismisses on any pointerdown /
  key, auto-dismisses <1.2s, once per session (`sessionStorage`). It can never
  eat the first Start tap.
- **Minimize ghost animates a clone; the window hides immediately.** Same
  visual, but state is never delayed behind animation (tap-test asserts hidden
  after 250ms). `prefers-reduced-motion` skips ghosts entirely.
- **Nothing traps the user.** Shutdown/standby/BSOD/login all exit on click,
  tap, or any key; no real reload, no fake data-loss claims.
- **Money copy stays serious.** Help topics on seats/sponsoring/address
  verification state pre-launch status and verification plainly; jokes live in
  Run/BSOD/solitaire, never in the money path.
- **Find searches real data:** window titles plus `window.MODELNET_FS1071`
  entries (812 paths) when present; file results open the 1071 Disk.
- **Snap is desktop-only** (>700px); the mobile rail layout is untouched.
- **Run history** persists in `localStorage` (`mn95-run-history`, last 12).
- Sounds: `ding('startup'|'error'|…)` called only if Lane B provided it;
  absence is silent, never an error.
