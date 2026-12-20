# ModelNet Frontend — modelnetstate

Windows-95-style founding terminal, ModelNet purple identity for ModelNet Stage 0. Zero dependencies:
vanilla HTML/CSS/JS, no build step, no CDN, no webfonts, no external images.
Works from GitHub Pages, IPFS gateways, any static host, any subpath
(all URLs relative), and `file://` in most browsers.

## Files

| File | Purpose |
|---|---|
| `index.html` | Desktop, windows, taskbar markup |
| `style.css` | Win95 aesthetic, mobile stacking |
| `app.js` | Window manager, countdown, VRGDA math, wallet, read-only RPC |
| `config.js` | **The rotatable head.** ALL deployment values live here |

## The rotatable head — `config.js`

Every deployment-dependent value is in `config.js` and nowhere else:

- contract addresses (currently all zero — pre-launch)
- RPC endpoint list, tried in fallback order
- chainId (1), launch/freeze timestamps, `launched` flag
- social links (X @modelnetstate secured; Telegram coming later, no link; no Instagram), canonical repo URL
- VRGDA auction params, fee splits, sponsorship terms
- leaderboard seed rows (`seedExamples` flag)

`app.js` reads only `window.MODELNET_CONFIG`. Nothing deployment-specific is
hardcoded elsewhere.

## Redeploy / rotate procedure (minutes, not hours)

1. Copy `frontend/` to any static host: GitHub Pages (`git push` to `gh-pages`
   or a docs folder), IPFS (`ipfs add -r frontend/`, pin, serve via any
   gateway), a bare VPS with nginx, Netlify/Vercel drop, or a bare repo of
   HTML on any mirror.
2. No build step. No environment variables. The directory **is** the deployment.
3. To rotate the head: edit `config.js` only, redeploy the folder. Users are
   instructed (in the Canonical Addresses window) to verify `config.js`
   against the canonical repo.
4. If a host goes down, any mirror with a hash-verified `config.js` is equally
   canonical. The frontend is expendable; the config hash is not.

## User verification (anti-impersonator)

- Compare the served `config.js` byte-for-byte against the canonical repo:
  `sha256sum config.js` vs. the repo copy at the announced commit.
- The official handle **@modelnetstate** announces the canonical commit hash
  at genesis. Nothing else is authoritative.
- Contract addresses in `config.js` must match the announcement exactly.
  **Anything trading before Dec 25 2026 is fake.** There is no presale.

## Config swap test

To confirm the head rotation works:

1. Edit any value in `config.js` (e.g. flip `mockSold` to `25`, or change
   `auction.targetPriceEth`).
2. Reload `index.html` — the auction panel reflects the new values with no
   other file touched.
3. Revert. This is the same procedure used at deploy time when real addresses
   replace the zero-address placeholders.

## Wallet / security posture

- EIP-1193 connect button. Shows address + chain; wrong chain gets a Win95
  dialog with a one-tap network switch.
- Read-only `eth_call` (`sold`/`remaining`/`spotPrice`/`quote` on the auction,
  staking balances) via config RPC list with fallback ordering, then the
  wallet provider. RPC-down is surfaced in the status bar and in dialogs on
  action — never silently faked.
- **Buy/sponsor never request token approvals** (plain ETH payments).
  Staking is the one exception: `stake()` pulls MNST via `transferFrom`, so
  the page requests an approval for exactly the staked amount to the
  `SEAT_STAKING` address in config.js, never unlimited. Staking tracks forum
  gating and a future host-pay multiplier only; pure staking earns zero in
  genesis, so there is no claim or reward display.
- Every send: preflight (launched, wallet, account, chain) -> `eth_call`
  simulation (revert reason shown before the wallet opens) -> Win95 confirm
  -> wallet prompt -> pending -> receipt -> success/reverted/rejected dialog.
- Addresses come ONLY from `config.js` (`contracts` object). Dry-run the
  launched state with dummy addresses: `launch-test.py` (mock wallet + mock
  RPC, real Chromium 375px). PWA update flow: `pwa-update-test.py`.

## Serving locally

```
cd frontend
python3 -m http.server 8000
# open http://localhost:8000/
```

## 1071 Disk + Recycle Bin

- `fs1071.js` — snapshot of the 1071.trade sitemap: **812 entries**, generated
  2026-12-13 (entry paths without leading slash, ISO dates). Inlined into
  `modelnet95.html` by `bundle.py`.
- Regenerate: `python3 tools/update-1071-index.py` (fetches
  `https://1071.trade/sitemap.xml`, writes `../fs1071.js` — parent of `tools/`),
  then `python3 bundle.py`. Expect the same 812 unless the sitemap moved.
- Explorer (`1071` desktop icon) lists folders first, alphabetical, then files
  alphabetical; the address bar (`C:\1071\...`) follows navigation. Rows open
  the entry viewer; its "Open at 1071.trade" link goes to the original URL.
  Search (search box) filters files by name/path, top 100.
- Recycle Bin (window) is seeded in `config.js` — add a dunked coin by adding
  a row to `trash`, e.g. `{ name, deleted, from, note }`. `nioGifUrl` is the
  slot for the NIO.gif asset; it's empty, so the bin shows the placeholder
  until Wolf drops the GIF in (then the file opens it).
- Restore and Empty are jokes, not operations: both open a "cannot restore.
  It's over." / "the trash is load-bearing." dialog. Trash contents: `NIO.gif`
  (dunked 2026-12-12) and `SPX6900.exe` (dunked 2026-11-24).
- Credit: archive data from 1071.trade; $MD (ModelNet).

## PWA (2026-12-13)
Installable: manifest.webmanifest + sw.js + pwa.js + pwa/ icons/screenshots.
Deploy the whole frontend/ dir over HTTPS (any static host); install prompt
needs HTTPS + engagement. config.js is network-first/no-store in the SW —
never stale. Bump VERSION in sw.js per shell-changing deploy; kill-switch
documented in sw.js header. Single-file bundle stays standalone (PWA refs
stripped by bundle.py). Verified: CDP installability errors = [], SW
offline reload, deep links ?open=auction|wanted|cellar|disk, share target.
