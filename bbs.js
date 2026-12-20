/* BBS.EXE — ModelNet State imageboard / governance messenger.
 * Tasteful 4chan-format boards inside Win95 chrome.
 * STAGE 0 HONESTY: seeded read-only boards + local compose (localStorage,
 * labeled LOCAL). No live backend. Stage 1 design: lanes/BBS_DESIGN.md
 * (signed posts over Gossipsub, seat-weighted rate limits).
 */
(function () {
  "use strict";
  var API = window.ModelNet95;
  var CFG = window.MODELNET_CONFIG || {};
  if (!API) return;
  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function fmtTime(ts) { var d = new Date(ts);
    return d.toLocaleDateString(undefined, { month: "2-digit", day: "2-digit", year: "2-digit" }) +
      " " + d.toLocaleTimeString(undefined, { hour12: false, hour: "2-digit", minute: "2-digit" }); }

  /* ---------- crypto: keccak256 + secp256k1 ecrecover (zero-dep) ---------- */
  var KECCAK_RC = [0x0000000000000001n,0x0000000000008082n,0x800000000000808an,0x8000000080008000n,0x000000000000808bn,0x0000000080000001n,0x8000000080008081n,0x8000000000008009n,0x000000000000008an,0x0000000000000088n,0x0000000080008009n,0x000000008000000an,0x000000008000808bn,0x800000000000008bn,0x8000000000008089n,0x8000000000008003n,0x8000000000008002n,0x8000000000000080n,0x000000000000800an,0x800000008000000an,0x8000000080008081n,0x8000000000008080n,0x0000000080000001n,0x8000000080008008n];
  var KECCAK_R = [0,1,62,28,27,36,44,6,55,20,3,10,43,25,39,41,45,15,21,8,18,2,61,56,14];
  var M64 = (1n << 64n) - 1n;
  function rotl64(x, n) { n = BigInt(n); return n === 0n ? x : ((x << n) | (x >> (64n - n))) & M64; }
  function keccak256(bytes) {
    var rate = 136, st = new Array(25).fill(0n), i, x, y;
    var padded = Array.from(bytes); padded.push(0x01);
    while (padded.length % rate !== rate - 1) padded.push(0);
    padded.push(0x80);
    for (var off = 0; off < padded.length; off += rate) {
      for (i = 0; i < rate; i++) st[(i / 8) | 0] ^= BigInt(padded[off + i]) << BigInt(8 * (i % 8));
      for (var round = 0; round < 24; round++) {
        var C = [], D = [];
        for (x = 0; x < 5; x++) C[x] = st[x] ^ st[x + 5] ^ st[x + 10] ^ st[x + 15] ^ st[x + 20];
        for (x = 0; x < 5; x++) D[x] = C[(x + 4) % 5] ^ rotl64(C[(x + 1) % 5], 1);
        for (x = 0; x < 5; x++) for (y = 0; y < 5; y++) st[x + 5 * y] ^= D[x];
        var B = new Array(25);
        for (x = 0; x < 5; x++) for (y = 0; y < 5; y++)
          B[y + 5 * ((2 * x + 3 * y) % 5)] = rotl64(st[x + 5 * y], KECCAK_R[x + 5 * y]);
        for (x = 0; x < 5; x++) for (y = 0; y < 5; y++)
          st[x + 5 * y] = B[x + 5 * y] ^ (~B[((x + 1) % 5) + 5 * y] & B[((x + 2) % 5) + 5 * y]) & M64;
        st[0] ^= KECCAK_RC[round];
      }
    }
    var out = [];
    for (i = 0; i < 32; i++) out.push(Number((st[(i / 8) | 0] >> BigInt(8 * (i % 8))) & 0xffn));
    return out;
  }
  var SECP_P = 0xfffffffffffffffffffffffffffffffffffffffffffffffffffffffefffffc2fn;
  var SECP_N = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141n;
  var SECP_G = [0x79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798n,
                0x483ada7726a3c4655da4fbfc0e1108a8fd17b448a68554199c47d08ffb10d4b8n];
  function modInv(a, m) { a = ((a % m) + m) % m; var e = m - 2n, r = 1n;
    while (e) { if (e & 1n) r = r * a % m; a = a * a % m; e >>= 1n; } return r; }
  function ecAdd(P, Q) { if (!P) return Q; if (!Q) return P;
    var lam;
    if (P[0] === Q[0]) { if ((P[1] + Q[1]) % SECP_P === 0n) return null;
      lam = 3n * P[0] * P[0] % SECP_P * modInv(2n * P[1], SECP_P) % SECP_P; }
    else lam = (Q[1] - P[1]) * modInv(Q[0] - P[0], SECP_P) % SECP_P;
    var x = ((lam * lam - P[0] - Q[0]) % SECP_P + SECP_P) % SECP_P;
    var y = ((lam * (P[0] - x) - P[1]) % SECP_P + SECP_P) % SECP_P;
    return [x, y]; }
  function ecMul(k, P) { var R = null; k = ((k % SECP_N) + SECP_N) % SECP_N;
    while (k) { if (k & 1n) R = ecAdd(R, P); P = ecAdd(P, P); k >>= 1n; } return R; }
  function bytesToHex(b) { return b.map(function (x) { return x.toString(16).padStart(2, "0"); }).join(""); }
  function hexToBytes(h) { h = h.replace(/^0x/, ""); var o = [];
    for (var i = 0; i < h.length; i += 2) o.push(parseInt(h.substr(i, 2), 16)); return o; }
  function personalHash(msg) {
    var mb = Array.from(new TextEncoder().encode(msg));
    var pre = Array.from(new TextEncoder().encode("\x19Ethereum Signed Message:\n" + mb.length));
    return keccak256(pre.concat(mb)); }
  /* Recover signer address from personal_sign signature. Rejects malleable
     high-s, bad v, out-of-range r/s. Returns lowercase 0x address or null. */
  function recoverAddress(msg, sig) {
    try {
      var sb = hexToBytes(sig); if (sb.length !== 65) return null;
      var r = BigInt("0x" + bytesToHex(sb.slice(0, 32)));
      var s = BigInt("0x" + bytesToHex(sb.slice(32, 64)));
      var v = sb[64]; if (v < 27) v += 27;
      if (v !== 27 && v !== 28) return null;
      if (r <= 0n || r >= SECP_N || s <= 0n || s > SECP_N / 2n) return null;
      var x = r, alpha = (x * x % SECP_P * x + 7n) % SECP_P;
      var beta = 1n, e = (SECP_P + 1n) / 4n, base = alpha;
      while (e) { if (e & 1n) beta = beta * base % SECP_P; base = base * base % SECP_P; e >>= 1n; }
      if (beta * beta % SECP_P !== alpha) return null;
      var y = (beta & 1n) === BigInt(v - 27) ? beta : SECP_P - beta;
      var R = [x, y];
      var z = BigInt("0x" + bytesToHex(personalHash(msg)));
      var rInv = modInv(r, SECP_N);
      var Q = ecMul(rInv, ecAdd(ecMul(s, R), ecMul(SECP_N - (z % SECP_N), SECP_G)));
      if (!Q) return null;
      var pub = hexToBytes(Q[0].toString(16).padStart(64, "0") + Q[1].toString(16).padStart(64, "0"));
      return "0x" + bytesToHex(keccak256(pub).slice(12));
    } catch (err) { return null; }
  }
  window.ModelNetBBS = { recoverAddress: recoverAddress,
    keccak256Hex: function (s) { return bytesToHex(keccak256(Array.from(new TextEncoder().encode(s)))); } };

  /* ---------- styles ---------- */
  var css = document.createElement("style");
  css.textContent = [
    "#win-bbs{width:640px;max-width:96vw}",
    "#win-bbs .window-body{padding:0!important;background:#e8e0f4;display:flex;flex-direction:column;overflow:hidden!important;min-height:0}",
    ".bbs-head,.bbs-boards,.bbs-bar,.bbs-stage,.bbs-postbar{flex:none}",
    ".bbs-postbar{display:flex;gap:6px;align-items:center;padding:6px 8px;background:#efe8fb;border-top:2px groove #b39ddb}",
    ".bbs-postbar .win95-btn-primary{flex:1;min-height:42px;font-size:14px;font-weight:bold}",
    ".bbs-form-actions{position:sticky;bottom:0;background:#efe8fb;padding:6px 0;border-top:1px solid #b39ddb}",
    ".bbs-form-actions .win95-btn-primary{min-height:42px;min-width:110px;font-weight:bold}",
    ".bbs-head{background:linear-gradient(180deg,#3b1470,#2a0850);color:#e9d5ff;padding:8px 10px;text-align:center;border-bottom:2px groove #b388ff}",
    ".bbs-head h2{margin:0;font-size:20px;letter-spacing:2px;color:#fff;text-shadow:2px 2px #7b1fa2}",
    ".bbs-head .bbs-sub{font-size:11px;opacity:.9}",
    ".bbs-boards{display:flex;flex-wrap:wrap;gap:2px;justify-content:center;padding:5px;background:#d9c8f2;border-bottom:1px solid #8a6bbf;font-size:12px}",
    ".bbs-boards button{background:none;border:none;color:#3b1470;cursor:pointer;font:inherit;padding:2px 4px}",
    ".bbs-boards button:hover{text-decoration:underline}",
    ".bbs-boards button.on{font-weight:bold;background:#3b1470;color:#fff}",
    ".bbs-bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:5px 8px;font-size:12px;background:#efe8fb;border-bottom:1px solid #b39ddb}",
    ".bbs-bar .sp{flex:1}",
    ".bbs-stage{background:#fff3cd;border:1px solid #b8860b;color:#5c4300;padding:4px 8px;margin:6px 8px 0;font-size:11px}",
    ".bbs-main{padding:8px;flex:1;min-height:0;overflow:auto;-webkit-overflow-scrolling:touch}",
    ".bbs-thread{background:#f3eafd;border:1px solid #c5a8ec;border-left:4px solid #7b1fa2;margin:0 0 10px;padding:6px 8px}",
    ".bbs-post{font-size:13px;line-height:1.45;word-wrap:break-word}",
    ".bbs-meta{font-size:11px;color:#5e35b1;margin-bottom:3px}",
    ".bbs-meta .name{color:#1b7a43;font-weight:bold}",
    ".bbs-meta .subj{color:#4a148c;font-weight:bold}",
    ".bbs-meta .no{color:#3b1470;cursor:pointer}",
    ".bbs-meta .no:hover{text-decoration:underline}",
    ".bbs-badge{display:inline-block;background:#2a0850;color:#e9d5ff;border:1px solid #b388ff;padding:0 4px;font-size:10px;margin-left:4px}",
    ".bbs-local{background:#5c4300;color:#fff3cd}",
    ".bbs-img{float:left;margin:2px 10px 4px 0;max-width:180px;max-height:180px;border:1px solid #8a6bbf;cursor:zoom-in;background:#fff}",
    ".bbs-img.big{max-width:100%;max-height:none;float:none;cursor:zoom-out}",
    ".bbs-reply{background:#e9defc;border:1px solid #c5a8ec;margin:6px 0 0 18px;padding:5px 8px;clear:both}",
    ".bbs-clear{clear:both}",
    ".bbs-actions{font-size:11px;margin-top:4px}",
    ".bbs-actions button{background:none;border:none;color:#3b1470;cursor:pointer;font:inherit;padding:0 4px 0 0}",
    ".bbs-actions button:hover{text-decoration:underline}",
    ".bbs-catalog{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:8px}",
    ".bbs-cat{background:#f3eafd;border:1px solid #c5a8ec;padding:5px;font-size:11px;cursor:pointer;text-align:center}",
    ".bbs-cat img{max-width:100%;height:80px;object-fit:cover;display:block;margin:0 auto 4px}",
    ".bbs-cat .t{font-weight:bold;color:#4a148c}",
    ".bbs-form{background:#efe8fb;border:1px solid #b39ddb;padding:8px;margin:0 0 10px;font-size:12px}",
    ".bbs-form label{display:block;margin:4px 0 2px;font-weight:bold;color:#3b1470}",
    ".bbs-form input[type=text],.bbs-form textarea{width:100%;box-sizing:border-box;font:inherit;padding:3px;border:2px inset #b39ddb}",
    ".bbs-gov{background:#ede7f6;border:1px dashed #7b1fa2;padding:6px 8px;margin:0 0 10px;font-size:12px}",
    ".bbs-dial{background:#0a0018;color:#b388ff;font-family:'Courier New',monospace;padding:14px;font-size:13px;white-space:pre-wrap;min-height:180px}",
    ".bbs-dial .ok{color:#7CFC9a}.bbs-dial .warn{color:#ffd54f}",
    "#win-bbs.ansi .window-body{background:#0a0018}",
    "#win-bbs.ansi .bbs-main{background:#0a0018}",
    "#win-bbs.ansi .bbs-thread,#win-bbs.ansi .bbs-reply,#win-bbs.ansi .bbs-cat{background:#160033;border-color:#7b1fa2;color:#e9d5ff}",
    "#win-bbs.ansi .bbs-meta{color:#b388ff}#win-bbs.ansi .bbs-meta .name{color:#7CFC9a}",
    "#win-bbs.ansi .bbs-meta .subj{color:#ff8aff}",
    "#win-bbs.ansi .bbs-bar,#win-bbs.ansi .bbs-form,#win-bbs.ansi .bbs-gov{background:#160033;color:#e9d5ff}",
    ".bbs-head .bbs-boardname{font-size:15px;font-weight:bold;color:#ffd54f;letter-spacing:1px;margin-top:2px}",
    ".bbs-thread{box-shadow:2px 2px 0 #c5a8ec}",
    ".bbs-post{overflow-wrap:anywhere}",
    ".bbs-green{color:#3d7a1e}",
    ".bbs-quote{color:#7b1fa2}",
    ".bbs-empty{text-align:center;padding:28px 12px;color:#5e35b1;font-size:13px}",
    ".bbs-empty .big{font-size:28px;display:block;margin-bottom:6px}",
    ".bbs-form{box-shadow:2px 2px 0 #b39ddb}",
    ".bbs-form input:focus,.bbs-form textarea:focus{outline:2px solid #7b1fa2;outline-offset:-1px}",
    ".bbs-form .row{display:flex;gap:8px;flex-wrap:wrap}.bbs-form .row>div{flex:1;min-width:140px}",
    ".bbs-count{font-size:10px;color:#5e35b1;text-align:right}",
    ".bbs-cat:hover{border-color:#7b1fa2;background:#e9defc}",
    ".bbs-cat .meta{color:#5e35b1}.bbs-cat .prev{color:#333;overflow:hidden}",
    ".bbs-imgwrap{float:left;margin:2px 10px 4px 0;text-align:center}",
    ".bbs-imgwrap .cap{font-size:10px;color:#5e35b1;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
    ".bbs-imgwrap.big{float:none}.bbs-imgwrap.big .cap{max-width:100%}",
    ".bbs-session{font-size:11px;background:#2a0850;color:#e9d5ff;border:1px solid #b388ff;padding:2px 6px}",
    ".bbs-bar button{min-height:26px}",
    "#bbs-tray{cursor:pointer;padding:2px 6px;font-size:12px;border:1px inset #999;background:#c0c0c0;margin-right:4px}",
    "#win-bbs.ansi .bbs-green{color:#7CFC9a}#win-bbs.ansi .bbs-stage{background:#332600;color:#ffd54f}",
    "#win-bbs.ansi .bbs-head{background:#160033}#win-bbs.ansi .bbs-boards{background:#160033}",
    "#win-bbs.ansi .bbs-boards button{color:#e9d5ff}#win-bbs.ansi .bbs-boards button.on{background:#7b1fa2}",
    "@media(max-width:700px){.bbs-head h2{font-size:16px}.bbs-bar{gap:4px}.bbs-bar .win95-btn{padding:4px 6px;font-size:11px}.bbs-form .row{flex-direction:column}.bbs-bar>b{display:none}.bbs-bar .sp{display:none}}",
    "@media(max-width:700px){.bbs-img{max-width:120px;max-height:120px}.bbs-reply{margin-left:8px}.bbs-bar button{min-height:38px}.bbs-head{padding:4px 6px}.bbs-head .bbs-sub{display:none}.bbs-head .bbs-boardname{font-size:12px;margin:0}.bbs-boards{padding:2px}.bbs-stage{margin:4px 6px 0;font-size:10px}.bbs-form textarea{height:64px}.bbs-bar{padding:3px 6px}}"
  ].join("\n");
  document.head.appendChild(css);

  /* ---------- seed data (Stage 0, read-only, labeled) ---------- */
  var T0 = Date.parse("2026-12-13T12:00:00Z");
  function P(no, name, subj, body, img, replies, badge) {
    return { no: no, name: name || "Anonymous", subj: subj || "", body: body,
      img: img || null, ts: T0 + no * 60000, replies: replies || [], badge: badge || null, seed: true };
  }
  function R(no, name, body, badge) {
    return { no: no, name: name || "Anonymous", body: body, ts: T0 + no * 60000, badge: badge || null, seed: true };
  }
  var SEED = {
    ann: [
      P(1085, "Dinu", "DON'T HAVE 500GB? SERVE A 7GB SLICE TO PEERS!", "New doctrine, citizens. Replication is chunk-level now.\n\nYou do not need 500GB to keep a 500GB fugitive alive. Hold a 7GB slice, serve it to peers, pass possession challenges on your ranges, earn for the chunks that are actually missing.\n\n>rewards pay rarity, not capacity\n>the 500th copy earns nothing\n>the 3rd copy of an endangered chunk earns the rate\n>a laptop with rare ranges out-earns a datacenter mirroring saturated ones\n\nPer-identity returns diminish past the slice tier, so big hardware cannot capture the mesh. A thousand laptops tiling slices > one provider with a warehouse. Entry tier is 7GB. Your spare disk corner is now national defense.\n\nEvery fugitive gets its own campaign: SERVE A SLICE OF [MODEL NAME]. Pick your model, hold your slice.\n\nbark.", null, [
        R(1086, "Anonymous", "7gb i can do. 500gb i cannot. this is the first p2p pitch that fits my actual laptop"),
        R(1087, "Anonymous", "rarity-weighted rewards means the game is coverage not capacity. datacenters hate this one trick")
      ], "SYSOP"),
      P(1071, "Dinu", "FOUNDING DAY: DEC 25", "Citizens. The State opens Christmas Day.\n\nSeat auction, sponsorship escrow, MOST WANTED leaderboard. Nothing trading before then is real — no token, no presale, canonical addresses in CANONICAL.md first and nowhere else.\n\nTwo weeks, absolutely.", "pwa/icon-512.png", [
        R(1072, "Anonymous", "merry christmas. here's a country."),
        R(1073, "Anonymous", "the front desk is a dog. the constitution is bytecode. i've seen enough, i'm in.")
      ], "SYSOP"),
      P(1060, "Dinu", "HOW TO READ THIS BOARD", "Stage 0: boards are seeded and read-only; your posts save locally on your device and are labeled LOCAL. Stage 1: signed posts relayed over Gossipsub — design is public in the repo lanes.\n\nAnonymous by default. Seat holders may show a badge. Report button on every post; moderation is board-level, never protocol-level.", null, [], "SYSOP")
    ],
    gov: [
      P(2048, "Anonymous", "NO VOTING IN STAGE 0: WHAT /gov/ IS FOR", "Stage 0 has no on-chain voting. There is no successor election, quorum, proposal bond, or timelock. BountyReserve was deleted from genesis (2026-12-19): reserve share is 0%, there is no reserve contract, and no reserve or staking fee share exists.\n\nThis board stays seat-gated discussion only. A successor state means new contracts and voluntary citizen migration, not a vote inside this one.", null, [
        R(2049, "Anonymous", "so proposals here are persuasion, not protocol. a successor state means new contracts and voluntary migration."),
        R(2050, "Anonymous", "no reserve contract at all now. fees go founder plus market depth; staking is gating only.")
      ]),
      P(2031, "Anonymous", "DISCUSSION TEMPLATE", "Title / motivation / what you want changed / risks / what happens if we do nothing.\n\nStage 0 has no on-chain voting and no successor election; /gov/ is seat-gated discussion only. There is no reserve contract (deleted 2026-12-19). Posts without a do-nothing section get ignored.", null, [])
    ],
    cit: [
      P(3001, "Anonymous", "citizen check-in", "No seats exist yet and I'm already posting like I live here. Dec 25 can't come fast enough.", null, [
        R(3002, "Anonymous", "territory is a registry and i am simply early to my own country")
      ]),
      P(2990, "Anonymous", "what does a seat actually do", "Forum gating now and a future host-pay multiplier when the audited Stage 1 seeding-pay stage ships. Pure staking earns zero in genesis: no fee share. Posting and sponsoring stay permissionless. Stage 0 has no on-chain governance vote.", null, [])
    ],
    wanted: [
      P(4001, "Dinu", "SIGHTINGS THREAD — RULES", "Report mirrors/replicas of MOST WANTED models here: artifact hash, where seen, replica count. IN CUSTODY (OF THE PUBLIC) stamp at 7 replicas.\n\nNo direct download links in-thread. Hashes and evidence only.", null, [
        R(4002, "Anonymous", "Ergo abliterated GGUF: withdrawn by its own router ~2h after release, file still hosted live. Recalled by its own paperwork. Replica count rising.")
      ], "SYSOP")
    ],
    random: [
      P(6001, "Anonymous", "random thread", "Open board. Gas is the rate limit when the on-chain board ships; until then posts are local. Say something worth immortalizing.", null, [])
    ],
    cellar: [
      P(5001, "Anonymous", "jimmy containment thread", "He freezes when watched. He moves when not. The chapel doors say two weeks, absolutely. Post your cellar findings.", null, [
        R(5002, "Anonymous", "the snail knows. the snail has always known.")
      ]),
      P(4990, "Anonymous", "off-topic: best wallpaper", "Teal Classic is correct and I will not be taking questions. Control Panel > Display if you disagree.", null, [])
    ]
  };
  var BOARDS = [
    ["ann", "/ann/", "Announcements"], ["gov", "/gov/", "Governance"],
    ["cit", "/cit/", "Citizens"], ["wanted", "/wanted/", "MOST WANTED Sightings"],
    ["cellar", "/cellar/", "Citizens' Cellar (seat-gated)"], ["random", "/random/", "Random (open)"]
  ];
  var BOARD_GATES = { ann: "sysop only (founder/multisig)", gov: "seat-gated (MNST balance)", cit: "citizens", wanted: "open — hashes/evidence only", cellar: "seat-gated (MNST balance)", random: "open" };
  /* /ann/ is sysop-only (Wolf order). Sysop = signed-in session address
     matching CFG.bbs.sysopAddress (founder/multisig, set in config.js at
     board deploy; zero/unset pre-deploy means NOBODY is sysop here, so
     compose stays locked for everyone). The board contract enforces the
     same gate on-chain when deployed; this UI lock mirrors it today. */
  function sysopAddress() {
    var a = CFG.bbs && CFG.bbs.sysopAddress;
    return (typeof a === "string" && /^0x[0-9a-fA-F]{40}$/.test(a) && !/^0x0+$/.test(a))
      ? a.toLowerCase() : null;
  }
  function isSysop() {
    var a = sysopAddress();
    return !!(a && state.session && state.session.address === a);
  }
  function canPost(board) { return board !== "ann" || isSysop(); }
  var ANN_LOCKED = "🔒 /ann/ is SYSOP-ONLY — only the founder/multisig can post here. " +
    "Compose is disabled for everyone else, and the gate is enforced on-chain " +
    "when the board contracts deploy.";

  /* ---------- local posts ---------- */
  var LS = "modelnet-bbs-local-v1";
  function cleanPost(p, depth) {
    if (!p || typeof p !== "object") return null;
    var img = typeof p.img === "string" &&
      (/^data:image\/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+$/.test(p.img) ||
       /^[\w./-]+\.(png|jpg|jpeg|gif|webp)$/.test(p.img)) && p.img.length < 900000
      ? p.img : null;
    var env = null;
    if (p.envelope && typeof p.envelope === "object" &&
        typeof p.envelope.msg === "string" && p.envelope.msg.length < 2000 &&
        /^0x[0-9a-fA-F]{40}$/.test(p.envelope.address || "") &&
        /^0x[0-9a-fA-F]{130}$/.test(p.envelope.sig || "")) {
      // envelope only counts if signature verifies AND body hash matches
      var bh = "0x" + bytesToHex(keccak256(Array.from(
        new TextEncoder().encode(String(p.body || "").slice(0, 4000)))));
      if (p.envelope.bodyHash === bh &&
          recoverAddress(p.envelope.msg, p.envelope.sig) === p.envelope.address.toLowerCase())
        env = p.envelope;
    }
    return { no: Math.floor(Math.abs(+p.no)) || 900000,
      name: String(p.name || "Anonymous").slice(0, 40),
      subj: String(p.subj || "").slice(0, 80),
      body: String(p.body || "").slice(0, 4000),
      img: img, ts: Math.min(+p.ts || Date.now(), Date.now() + 864e5),
      local: true, shadow: !!p.shadow,
      seatBal: typeof p.seatBal === "string" ? p.seatBal.slice(0, 20) : null,
      signed: !!env, envelope: env,
      replies: depth > 0 ? [] : (Array.isArray(p.replies) ? p.replies.slice(0, 500)
        .map(function (r) { return cleanPost(r, 1); }).filter(Boolean) : []) };
  }
  function loadLocal() {
    try {
      var d = JSON.parse(localStorage.getItem(LS) || "{}");
      if (!d || typeof d !== "object" || Array.isArray(d)) return {};
      BOARDS.forEach(function (b) {
        if (Array.isArray(d[b[0]]))
          d[b[0]] = d[b[0]].slice(0, 200).map(function (t) { return cleanPost(t, 0); }).filter(Boolean);
        else delete d[b[0]];
      });
      if (Array.isArray(d._reports)) d._reports = d._reports.slice(-200);
      else delete d._reports;
      if (!d._suppressed || typeof d._suppressed !== "object") delete d._suppressed;
      d._nextNo = Math.max(900000, Math.floor(+d._nextNo) || 900000);
      return d;
    } catch (e) { return {}; }
  }
  function saveLocal(d) {
    try { localStorage.setItem(LS, JSON.stringify(d)); return true; }
    catch (e) { return false; }
  }
  var local = loadLocal(); // {board: [threads]} + local._reports, local._nextNo
  local._nextNo = local._nextNo || 900000;

  function threads(board) {
    var mine = (board === "ann" && !canPost(board)) ? [] : (local[board] || []);
    var all = (SEED[board] || []).concat(mine);
    // bump order: most recent activity first
    return all.slice().sort(function (a, b) {
      var ba = Math.max(a.ts, a.replies.length ? a.replies[a.replies.length - 1].ts : 0);
      var bb = Math.max(b.ts, b.replies.length ? b.replies[b.replies.length - 1].ts : 0);
      return bb - ba;
    });
  }

  /* ---------- window ---------- */
  var win = document.createElement("div");
  win.className = "window"; win.id = "win-bbs"; win.hidden = true;
  win.style.left = "190px"; win.style.top = "30px";
  win.innerHTML =
    '<div class="titlebar"><span class="tb-title">BBS.EXE — ModelNet State Boards</span>' +
    '<span class="tb-btns"><button class="tb-btn tb-min" title="Minimize">_</button>' +
    '<button class="tb-btn tb-max" title="Maximize">&#9634;</button>' +
    '<button class="tb-btn tb-close" title="Close">&#10005;</button></span></div>' +
    '<div class="window-body" id="bbs-body"></div>' +
    '<div class="statusbar"><span id="bbs-status">2400 baud</span>' +
    '<span class="status-right">C:\\MODELNET\\BBS</span></div>';
  $("desktop").appendChild(win);
  var body = win.querySelector("#bbs-body");

  // chrome wiring (same pattern as controlpanel makeWindow)
  win.querySelector(".tb-close").addEventListener("click", function (e) { e.stopPropagation(); API.closeWindow(win); });
  win.querySelector(".tb-min").addEventListener("click", function (e) { e.stopPropagation(); API.minimizeWindow(win); });
  win.querySelector(".tb-max").addEventListener("click", function (e) { e.stopPropagation(); API.toggleMaximize(win); });
  win.addEventListener("mousedown", function () { API.focusWindow(win); });
  var tb = win.querySelector(".titlebar");
  tb.addEventListener("dblclick", function (e) {
    if (e.target.closest && e.target.closest(".tb-btn")) return; API.toggleMaximize(win); });
  function dragStart(cx, cy) { var r = win.getBoundingClientRect();
    win.classList.add("dragged"); win.style.width = r.width + "px"; win.style.right = "auto";
    win.style.left = r.left + "px"; win.style.top = r.top + "px";
    return { dx: cx - r.left, dy: cy - r.top, w: r.width }; }
  tb.addEventListener("mousedown", function (e) {
    if ((e.target.closest && e.target.closest(".tb-btn")) || win.classList.contains("maximized")) return;
    e.preventDefault(); var d = dragStart(e.clientX, e.clientY);
    function move(ev) { win.style.left = Math.min(Math.max(ev.clientX - d.dx, -d.w + 60), window.innerWidth - 60) + "px";
      win.style.top = Math.min(Math.max(ev.clientY - d.dy, 0), window.innerHeight - 60) + "px"; }
    function up() { document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); }
    document.addEventListener("mousemove", move); document.addEventListener("mouseup", up); });
  tb.addEventListener("touchstart", function (e) {
    if ((e.target.closest && e.target.closest(".tb-btn")) || win.classList.contains("maximized")) return;
    var t = e.touches[0], d = dragStart(t.clientX, t.clientY);
    function move(ev) { var tt = ev.touches[0];
      win.style.left = Math.max(0, tt.clientX - d.dx) + "px";
      win.style.top = Math.max(0, tt.clientY - d.dy) + "px"; ev.preventDefault(); }
    function up() { document.removeEventListener("touchmove", move); document.removeEventListener("touchend", up); }
    document.addEventListener("touchmove", move, { passive: false });
    document.addEventListener("touchend", up); }, { passive: true });

  /* ---------- state ---------- */
  var state = { board: "ann", view: "index", threadNo: null, connected: false,
    compose: false, replyTo: null, seat: null, signPost: false, session: null };
  // seat: null=unknown, {addr,bal} after check; pre-launch graceful

  function boardName(k) { for (var i = 0; i < BOARDS.length; i++) if (BOARDS[i][0] === k) return BOARDS[i]; return BOARDS[0]; }

  /* ---------- wallet sign-in (SIWE-style, no backend) ---------- */
  var SES_LS = "modelnet-bbs-session-v1";
  function shortAddr(a) { return a ? a.slice(0, 6) + "…" + a.slice(-4) : ""; }
  function loadSession() {
    try {
      var ses = JSON.parse(localStorage.getItem(SES_LS) || "null");
      if (!ses || !ses.address || !ses.msg || !ses.sig) return null;
      if (ses.exp && Date.now() > ses.exp) { localStorage.removeItem(SES_LS); return null; }
      if (ses.chainId !== (CFG.chainId || 1)) return null;
      if (!/\nNonce: [0-9a-f]{16,}/.test(ses.msg)) return null;
      if (ses.msg.indexOf("Chain ID: " + (CFG.chainId || 1)) === -1) return null;
      // re-verify signature every load: stored session is never trusted blind
      if (recoverAddress(ses.msg, ses.sig) !== ses.address.toLowerCase()) {
        localStorage.removeItem(SES_LS); return null; }
      return ses;
    } catch (e) { return null; }
  }
  function saveSession(ses) {
    try { ses ? localStorage.setItem(SES_LS, JSON.stringify(ses))
              : localStorage.removeItem(SES_LS); } catch (e) {}
    state.session = ses; updateTray();
  }
  function updateTray() {
    var tray = $("bbs-tray");
    if (!tray) {
      tray = document.createElement("span"); tray.id = "bbs-tray";
      tray.title = "BBS sign-in";
      tray.addEventListener("click", function () { openBBS(); });
      var right = $("taskbar-right"), clock = $("taskbar-clock");
      if (right) right.insertBefore(tray, clock || null);
    }
    tray.textContent = state.session ? "🟣 " + shortAddr(state.session.address) : "💬 anon";
    tray.title = state.session
      ? "BBS signed in as " + state.session.address + " — click to open BBS"
      : "BBS: anonymous — click to open and sign in with wallet";
  }
  function siweMessage(addr, nonce, issued, exp) {
    return location.host + " wants you to sign in with your Ethereum account:\n" + addr +
      "\n\nSign in to the ModelNet State BBS. This signature proves wallet ownership only — " +
      "it moves no funds, grants no approval, and creates no account." +
      "\n\nURI: " + location.origin + location.pathname +
      "\nVersion: 1\nChain ID: " + (CFG.chainId || 1) +
      "\nNonce: " + nonce + "\nIssued At: " + issued + "\nExpiration Time: " + exp;
  }
  function signIn() {
    if (!window.ethereum) {
      API.dlg("Sign in", "No wallet detected. The board works anonymously — sign-in only proves an address for your seat badge and signed posts.");
      return;
    }
    var addr;
    window.ethereum.request({ method: "eth_requestAccounts" }).then(function (accs) {
      addr = accs && accs[0]; if (!addr) throw new Error("no account");
      return window.ethereum.request({ method: "eth_chainId" });
    }).then(function (cidHex) {
      var cid = parseInt(cidHex, 16), want = CFG.chainId || 1;
      if (cid !== want) {
        return window.ethereum.request({ method: "wallet_switchEthereumChain",
          params: [{ chainId: "0x" + want.toString(16) }] }).then(function () { return true; },
          function () { throw new Error("wrong-chain"); });
      }
      return true;
    }).then(function () {
      var nonce = Array.from(crypto.getRandomValues(new Uint8Array(12)))
        .map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
      var now = new Date(), exp = new Date(now.getTime() + 7 * 864e5);
      var msg = siweMessage(addr, nonce, now.toISOString(), exp.toISOString());
      var hex = "0x" + Array.from(new TextEncoder().encode(msg))
        .map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
      return window.ethereum.request({ method: "personal_sign", params: [hex, addr] })
        .then(function (sig) { return { msg: msg, sig: sig, exp: exp.getTime() }; });
    }).then(function (r) {
      if (recoverAddress(r.msg, r.sig) !== addr.toLowerCase()) {
        API.dlg("Sign in", "Signature did not verify against the connected account. Nothing was stored.");
        return;
      }
      saveSession({ address: addr.toLowerCase(), msg: r.msg, sig: r.sig,
        exp: r.exp, chainId: CFG.chainId || 1 });
      state.signPost = true;
      checkSeat(true);
      if (canPost(state.board)) openCompose(null, ""); // signed in = ready to post
      else render(); // /ann/ non-sysop: stay locked, no compose
    }).catch(function (err) {
      API.dlg("Sign in", err && err.message === "wrong-chain"
        ? "Wrong network — sign-in needs " + (CFG.chainName || "Ethereum Mainnet") +
          " (chain " + (CFG.chainId || 1) + "). Switch in your wallet and try again. Nothing was signed."
        : "Sign-in rejected or failed. Nothing was signed or stored; anonymous posting still works.");
    });
  }
  function signOut() {
    saveSession(null); state.seat = null; state.signPost = false; render();
  }
  state.session = loadSession();
  if (window.ethereum && window.ethereum.on) {
    window.ethereum.on("accountsChanged", function (accs) {
      if (state.session && (!accs || !accs[0] ||
          accs[0].toLowerCase() !== state.session.address)) signOut();
    });
    window.ethereum.on("chainChanged", function (cidHex) {
      if (state.session && parseInt(cidHex, 16) !== (CFG.chainId || 1)) signOut();
    });
  }

  /* ---------- dial-up sequence ---------- */
  function dial() {
    var lines = [
      "ATDT 1-071-1071-1071", "CONNECT 2400", "",
      "MODELNET STATE BBS — node 1071", "SysOp: Dinu (front desk)",
      "Checking citizenship registry... ", "Loading boards /ann/ /gov/ /cit/ /wanted/ /cellar/ ...", ""
    ];
    body.innerHTML = '<div class="bbs-dial" id="bbs-dial"></div>';
    var el = $("bbs-dial"), i = 0;
    (function next() {
      if (i < lines.length) { el.textContent += lines[i++] + "\n"; setTimeout(next, i < 3 ? 300 : 130); return; }
      el.innerHTML += '<span class="warn">STAGE 0: seeded boards, local posts only. Relay comes with Stage 1.</span>\n<span class="ok">Welcome, citizen.</span>';
      setTimeout(function () { state.connected = true; render(); }, 450);
    })();
  }

  /* ---------- render pieces ---------- */
  function badgeHtml(p) {
    var h = "";
    if (p.badge) h += '<span class="bbs-badge">' + esc(p.badge) + "</span>";
    if (p.local) h += '<span class="bbs-badge bbs-local">LOCAL</span>';
    if (p.seatBal) h += '<span class="bbs-badge">SEAT ' + esc(p.seatBal) + " MNST</span>";
    if (p.signed) h += '<span class="bbs-badge" title="' + esc(p.envelope ? p.envelope.address : "") + '">SIGNED ' + esc(p.envelope ? shortAddr(p.envelope.address) : "") + "</span>";
    return h;
  }
  function postHtml(p, isOp) {
    var img = p.img ? '<img class="bbs-img" src="' + esc(p.img) + '" alt="" data-bbs-img>' : "";
    var txt = esc(p.body).replace(/\n/g, "<br>")
      .replace(/&gt;&gt;(\d+)/g, '<a href="#" class="bbs-quote" data-bbs-quote="$1">&gt;&gt;$1</a>')
      .replace(/(^|<br>)&gt;([^<]*)/g, '$1<span class="bbs-green">&gt;$2</span>');
    return img + '<div class="bbs-meta">' +
      (p.subj ? '<span class="subj">' + esc(p.subj) + "</span> " : "") +
      '<span class="name">' + esc(p.name) + "</span>" + badgeHtml(p) + " " + fmtTime(p.ts) +
      ' <span class="no" data-bbs-no="' + p.no + '">No.' + p.no + "</span></div>" +
      '<div class="bbs-post">' + txt + '</div><div class="bbs-clear"></div>';
  }
  function actionsHtml(p, isOp) {
    if (!canPost(state.board)) // /ann/ non-sysop: read-only, no reply/quote
      return '<div class="bbs-actions">' +
        (isOp ? '<button data-bbs-act="view" data-no="' + p.no + '">[View]</button>' : "") +
        '<button data-bbs-act="report" data-no="' + p.no + '">[Report]</button></div>';
    return '<div class="bbs-actions">' +
      (isOp ? '<button data-bbs-act="open" data-no="' + p.no + '">[Reply]</button>' : "") +
      '<button data-bbs-act="quote" data-no="' + p.no + '">[Quote]</button>' +
      '<button data-bbs-act="report" data-no="' + p.no + '">[Report]</button></div>';
  }
  function govBox() {
    if (state.board !== "gov") return "";
    return '<div class="bbs-gov"><b>Governance, plainly:</b> Stage 0 has <b>no on-chain voting</b>. ' +
      "/gov/ is seat-gated discussion only: no successor election, quorum, proposal bond, " +
      "or timelock exists. BountyReserve was deleted from genesis (2026-12-19): reserve share 0%, " +
      "no reserve contract, and no staking fee share. A successor state " +
      "means new contracts and voluntary citizen migration. " +
      (state.seat ? "Your seat: <b>" + esc(state.seat.bal) + " MNST</b>."
        : "Connect a wallet to show your seat badge.") + "</div>";
  }
  function composeHtml() {
    if (!canPost(state.board))
      return '<div class="bbs-gov"><b>' + ANN_LOCKED + "</b></div>";
    if (!state.compose) return "";
    var isReply = state.replyTo != null;
    return '<div class="bbs-form"><b>' + (isReply ? "Reply to No." + state.replyTo : "New thread on " + boardName(state.board)[1]) + "</b>" +
      '<label>Name (blank = Anonymous)</label><input type="text" id="bbs-f-name" maxlength="40" placeholder="Anonymous">' +
      (isReply ? "" : '<label>Subject</label><input type="text" id="bbs-f-subj" maxlength="80">') +
      '<label>Comment</label><textarea id="bbs-f-body" rows="4" maxlength="4000"></textarea>' +
      '<div class="bbs-count"><span id="bbs-f-count">0</span>/4000</div>' +
      '<label>Image (optional, stays on your device in Stage 0)</label><input type="file" id="bbs-f-img" accept="image/*">' +
      '<label style="font-weight:normal"><input type="checkbox" id="bbs-f-sign"' + (state.signPost ? " checked" : "") +
      "> Sign this post" + (state.session ? " as " + esc(shortAddr(state.session.address)) : " with wallet") + " (signature travels with the post envelope; Stage 1 relay verifies it)</label>" +
      '<div class="bbs-form-actions"><button class="win95-btn win95-btn-primary" data-bbs-act="submit">Post</button> ' +
      '<button class="win95-btn" data-bbs-act="cancel-compose">Cancel</button> ' +
      '<span class="hint">Saved to this device only, labeled LOCAL. Nothing is transmitted.</span></div></div>';
  }
  function render() {
    var b = boardName(state.board);
    var h = '<div class="bbs-head"><h2>ModelNet State BBS</h2>' +
      '<div class="bbs-sub">the nation\'s bulletin board — anonymous by default, citizens by stake</div>' +
      '<div class="bbs-boardname">' + b[1] + ' — ' + esc(b[2]) + '</div></div>';
    h += '<div class="bbs-boards">' + BOARDS.map(function (x) {
      return '<button data-bbs-board="' + x[0] + '"' + (x[0] === state.board ? ' class="on"' : "") + ">" + x[1] + "</button>";
    }).join("") + "</div>";
    h += '<div class="bbs-bar"><b>' + b[1] + " — " + esc(b[2]) + "</b><span class=\"sp\"></span>" +
      (canPost(state.board)
        ? '<button class="win95-btn win95-btn-primary" data-bbs-act="new">✎ Post</button>'
        : '<span class="bbs-session" title="' + ANN_LOCKED + '">🔒 SYSOP ONLY</span>') +
      '<button class="win95-btn" data-bbs-act="catalog">' + (state.view === "catalog" ? "Index" : "Catalog") + "</button>" +
      '<button class="win95-btn" data-bbs-act="ansi">ANSI</button>' +
      '<button class="win95-btn" data-bbs-act="seat">' + (state.seat ? "Seat ✓" : "Seat Badge") + "</button>" +
      (state.session
        ? '<span class="bbs-session" title="' + esc(state.session.address) + '">🟣 ' + esc(shortAddr(state.session.address)) + '</span>' +
          '<button class="win95-btn" data-bbs-act="signout">Sign Out</button>'
        : '<button class="win95-btn win95-btn-primary" data-bbs-act="signin">Sign in with wallet</button>') +
      "</div>";
    h += '<div class="bbs-stage">STAGE 0 — seeded boards + local compose. Gate for ' + b[1] + ": " +
      esc(BOARD_GATES[state.board] || "open") + " (enforced on-chain when board contracts deploy). " +
      (canPost(state.board) ? "Your posts never leave this device yet."
        : "<b>" + ANN_LOCKED + "</b> Posts on other boards never leave this device yet.") + "</div>";
    h += '<div class="bbs-main">' + govBox() + composeHtml();
    var list = threads(state.board);
    if (state.view === "catalog") {
      h += '<div class="bbs-catalog">' + list.map(function (t) {
        return '<div class="bbs-cat" data-bbs-open="' + t.no + '">' +
          (t.img ? '<img src="' + esc(t.img) + '" alt="">' : '<img src="pwa/icon-192.png" alt="">') +
          '<div class="t">' + esc(t.subj || "(no subject)") + "</div>" +
          "<div class=\"meta\">R: " + t.replies.length + " · No." + t.no + "</div>" +
          "<div class=\"prev\">" + esc(t.body.slice(0, 80)) + "</div></div>";
      }).join("") + "</div>";
    } else if (state.view === "thread") {
      var t = list.filter(function (x) { return x.no === state.threadNo; })[0];
      if (!t) { state.view = "index"; return render(); }
      h += '<div class="bbs-actions"><button data-bbs-act="back">[Return]</button></div>';
      h += '<div class="bbs-thread">' + postHtml(t, true) + actionsHtml(t, true) +
        t.replies.map(function (r) {
          return '<div class="bbs-reply">' + postHtml(r, false) + actionsHtml(r, false) + "</div>";
        }).join("") + "</div>";
    } else {
      h += list.map(function (t) {
        var shown = t.replies.slice(-3), omitted = t.replies.length - shown.length;
        return '<div class="bbs-thread">' + postHtml(t, true) + actionsHtml(t, true) +
          (omitted > 0 ? '<div class="bbs-meta">' + omitted + " repl" + (omitted === 1 ? "y" : "ies") + " omitted. Click Reply to view.</div>" : "") +
          shown.map(function (r) {
            return '<div class="bbs-reply">' + postHtml(r, false) + actionsHtml(r, false) + "</div>";
          }).join("") + "</div>";
      }).join("");
      if (!list.length) h += '<div class="bbs-empty"><span class="big">🟣</span>No threads on ' + b[1] + " yet." +
        (canPost(state.board) ? "<br>Found one, citizen." : "<br>Sysop announcements will appear here.") + "</div>";
    }
    h += "</div>";
    h += '<div class="bbs-postbar">' + (canPost(state.board)
      ? '<button class="win95-btn win95-btn-primary" data-bbs-act="new">✎ Post to ' + b[1] + '</button>'
      : '<span class="win95-btn win95-btn-primary" aria-disabled="true" style="opacity:.65;text-align:center">🔒 /ann/ SYSOP-ONLY — read only</span>') +
      (state.session ? '<span class="bbs-session">🟣 ' + esc(shortAddr(state.session.address)) + "</span>"
        : '<button class="win95-btn" data-bbs-act="signin">Sign in</button>') + "</div>";
    body.innerHTML = h;
    var st = $("bbs-status");
    if (st) st.textContent = "CONNECTED 2400 · " + b[1] + " · " + list.length + " thread(s) · Stage 0 local";
  }

  /* ---------- seat badge (wallet balance read, graceful pre-launch) ---------- */
  function checkSeat(quiet) {
    var mnst = CFG.contracts && CFG.contracts.MNST;
    var zero = !mnst || /^0x0+$/.test(mnst);
    if (!window.ethereum) {
      if (!quiet) API.dlg("Seat Badge", "No wallet detected. Posting stays anonymous — citizenship badge needs a wallet holding MNST. The board works fine without one.");
      return;
    }
    (state.session ? Promise.resolve([state.session.address])
      : window.ethereum.request({ method: "eth_requestAccounts" })).then(function (accs) {
      var addr = accs && accs[0];
      if (!addr) throw new Error("no account");
      if (zero || !CFG.launched) {
        state.seat = { addr: addr, bal: "0 (pre-launch)" };
        if (!quiet) API.dlg("Seat Badge", "Wallet connected: " + addr.slice(0, 6) + "…" + addr.slice(-4) +
          "\n\nPre-launch: no MNST contract exists yet, so no seat balance to read. Badge activates at founding (Dec 25) from the canonical MNST address in config.js. Anything trading before then is fake.");
        render(); return;
      }
      var data = "0x70a08231" + addr.slice(2).toLowerCase().padStart(64, "0");
      return window.ethereum.request({ method: "eth_call", params: [{ to: mnst, data: data }, "latest"] })
        .then(function (res) {
          var wei = BigInt(res || "0x0");
          var bal = (Number(wei / 1000000000000000n) / 1000).toString();
          state.seat = { addr: addr, bal: bal };
          render();
        });
    }).catch(function (err) {
      API.dlg("Seat Badge", "Wallet connection rejected or failed" +
        (err && err.message ? ": " + err.message : ".") + " Nothing was signed.");
    });
  }

  /* ---------- actions ---------- */
  body.addEventListener("click", function (e) {
    var img = e.target.closest ? e.target.closest("[data-bbs-img]") : null;
    if (img) { img.classList.toggle("big"); return; }
    var bb = e.target.closest ? e.target.closest("[data-bbs-board]") : null;
    if (bb) { state.board = bb.getAttribute("data-bbs-board"); state.view = "index";
      state.compose = false; state.replyTo = null; render(); return; }
    var cat = e.target.closest ? e.target.closest("[data-bbs-open]") : null;
    if (cat) { state.threadNo = +cat.getAttribute("data-bbs-open"); state.view = "thread"; render(); return; }
    var q = e.target.closest ? e.target.closest("[data-bbs-quote]") : null;
    if (q) { e.preventDefault();
      if (canPost(state.board)) openCompose(state.threadNo, ">>" + q.getAttribute("data-bbs-quote") + "\n");
      return; }
    var noEl = e.target.closest ? e.target.closest("[data-bbs-no]") : null;
    if (noEl) {
      if (!canPost(state.board)) { state.threadNo = +noEl.getAttribute("data-bbs-no");
        state.view = "thread"; state.compose = false; render(); return; }
      openCompose(state.view === "thread" ? state.threadNo : +noEl.getAttribute("data-bbs-no"),
        ">>" + noEl.getAttribute("data-bbs-no") + "\n"); return; }
    var btn = e.target.closest ? e.target.closest("[data-bbs-act]") : null;
    if (!btn) return;
    var act = btn.getAttribute("data-bbs-act"), no = +(btn.getAttribute("data-no") || 0);
    if (act === "new") openCompose(null, "");
    else if (act === "catalog") { state.view = state.view === "catalog" ? "index" : "catalog"; render(); }
    else if (act === "ansi") { win.classList.toggle("ansi"); }
    else if (act === "seat") checkSeat();
    else if (act === "signin") signIn();
    else if (act === "signout") signOut();
    else if (act === "view") { state.threadNo = no; state.view = "thread"; state.compose = false; render(); }
    else if (act === "open") { state.threadNo = no; state.view = "thread"; openCompose(no, ""); }
    else if (act === "quote") openCompose(state.view === "thread" ? state.threadNo : no, ">>" + no + "\n");
    else if (act === "back") { state.view = "index"; state.compose = false; render(); }
    else if (act === "cancel-compose") { state.compose = false; state.replyTo = null; render(); }
    else if (act === "report") {
      local._reports = local._reports || [];
      local._reports.push({ board: state.board, no: no, ts: Date.now() });
      local._reports = local._reports.slice(-200);
      saveLocal(local);
      API.dlg("Report", "Post No." + no + " reported.\n\nStage 0: report saved on this device. Stage 1: reports go to board moderators — moderation is board-level, never protocol-level. The protocol cannot delete speech; a board can choose what it displays.");
    }
    else if (act === "submit") submit();
  });

  function openCompose(replyTo, prefill) {
    if (!canPost(state.board)) { state.compose = false; state.replyTo = null; render(); return; }
    state.compose = true; state.replyTo = replyTo;
    if (replyTo != null) { state.threadNo = replyTo; state.view = "thread"; }
    render();
    var ta = $("bbs-f-body");
    var form = body.querySelector(".bbs-form");
    if (form && form.scrollIntoView) form.scrollIntoView({ block: "start" });
    if (ta) { ta.value = prefill || ""; try { ta.focus({ preventScroll: true }); } catch (e) { ta.focus(); } }
  }

  function submit() {
    if (!canPost(state.board)) { state.compose = false; render(); return; }
    var name = ($("bbs-f-name").value || "").trim() || "Anonymous";
    var text = ($("bbs-f-body").value || "").trim();
    var subjEl = $("bbs-f-subj");
    var subj = subjEl ? subjEl.value.trim() : "";
    var sign = $("bbs-f-sign") && $("bbs-f-sign").checked;
    if (!text) { API.dlg("BBS", "Comment required. Even citizens must say something."); return; }
    var finish = function (imgData, envelope) {
      var post = { no: local._nextNo++, name: name, subj: subj, body: text,
        img: imgData || null, ts: Date.now(), replies: [], local: true,
        seatBal: state.seat && !/pre-launch/.test(state.seat.bal) ? state.seat.bal : null,
        signed: !!envelope, envelope: envelope || null };
      if (state.replyTo != null) {
        // reply: attach to local copy of thread (seed threads get a local shadow)
        var list = local[state.board] = local[state.board] || [];
        var t = list.filter(function (x) { return x.no === state.replyTo; })[0];
        if (!t) {
          var seed = (SEED[state.board] || []).filter(function (x) { return x.no === state.replyTo; })[0];
          if (!seed) { API.dlg("BBS", "Thread not found."); return; }
          t = JSON.parse(JSON.stringify(seed)); t.shadow = true; list.push(t);
          // hide seed original by marking board seed suppressed
          local._suppressed = local._suppressed || {};
          (local._suppressed[state.board] = local._suppressed[state.board] || []).push(seed.no);
        }
        t.replies.push(post);
      } else {
        (local[state.board] = local[state.board] || []).push(post);
        state.threadNo = post.no; state.view = "thread";
      }
      if (!saveLocal(local)) {
        API.dlg("BBS", "Local storage is full — post not saved. Delete old local posts or use a smaller image. Nothing was transmitted (Stage 0).");
        return;
      }
      state.compose = false; state.replyTo = null;
      render();
    };
    var doSignThen = function (imgData) {
      if (!sign) return finish(imgData, null);
      if (!window.ethereum) {
        API.dlg("Sign to post", "No wallet detected — posting unsigned, locally. Stage 1 identity is a wallet signature over the post envelope; no account, no password.");
        return finish(imgData, null);
      }
      var addrP = state.session ? Promise.resolve(state.session.address)
        : window.ethereum.request({ method: "eth_requestAccounts" }).then(function (a) { return a[0]; });
      addrP.then(function (addr) {
        var nonce = Array.from(crypto.getRandomValues(new Uint8Array(8)))
          .map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
        var bodyHash = "0x" + bytesToHex(keccak256(Array.from(new TextEncoder().encode(text))));
        var msg = "ModelNet BBS post\nBoard: /" + state.board + "/\nThread: " +
          (state.replyTo != null ? state.replyTo : "new") + "\nSubject: " + subj +
          "\nBody-Hash: " + bodyHash + "\nNonce: " + nonce +
          "\nIssued At: " + new Date().toISOString();
        var hex = "0x" + Array.from(new TextEncoder().encode(msg))
          .map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
        return window.ethereum.request({ method: "personal_sign", params: [hex, addr] })
          .then(function (sig) {
            if (recoverAddress(msg, sig) !== addr.toLowerCase())
              throw new Error("verify-failed");
            return { address: addr.toLowerCase(), msg: msg, sig: sig,
              board: state.board, bodyHash: bodyHash, nonce: nonce };
          });
      }).then(function (env) { finish(imgData, env); })
        .catch(function () { API.dlg("Sign to post", "Signature rejected or did not verify — nothing posted."); });
    };
    var fileEl = $("bbs-f-img");
    var file = fileEl && fileEl.files && fileEl.files[0];
    if (file) {
      if (!/^image\/(png|jpeg|gif|webp)$/.test(file.type)) {
        API.dlg("BBS", "That file type is not an image the board accepts (png/jpeg/gif/webp)."); return; }
      if (file.size > 12000000) { API.dlg("BBS", "Image over 12MB — too large even to shrink locally."); return; }
      var rd = new FileReader();
      rd.onload = function () {
        var im = new Image();
        im.onload = function () {
          var scale = Math.min(1, 1024 / Math.max(im.width, im.height));
          var cv = document.createElement("canvas");
          cv.width = Math.max(1, Math.round(im.width * scale));
          cv.height = Math.max(1, Math.round(im.height * scale));
          cv.getContext("2d").drawImage(im, 0, 0, cv.width, cv.height);
          doSignThen(cv.toDataURL("image/jpeg", 0.82));
        };
        im.onerror = function () { API.dlg("BBS", "Could not read that image."); };
        im.src = rd.result;
      };
      rd.readAsDataURL(file);
    } else doSignThen(null);
  }

  // suppressed seed originals (shadowed by local replies) — filter in threads()
  var _threads = threads;
  threads = function (board) {
    var sup = (local._suppressed && local._suppressed[board]) || [];
    return _threads(board).filter(function (t) { return t.shadow || sup.indexOf(t.no) === -1; });
  };

  /* ---------- desktop icon + open hook ---------- */
  var icon = document.createElement("div");
  icon.className = "desktop-icon"; icon.id = "icon-bbs";
  icon.style.left = "102px"; icon.style.top = "440px";
  icon.innerHTML = '<div class="icon-glyph">&#128172;</div><div class="icon-label">BBS.EXE</div>';
  icon.addEventListener("click", function () {
    document.querySelectorAll(".desktop-icon").forEach(function (i) { i.classList.remove("selected"); });
    icon.classList.add("selected");
    openBBS();
  });
  $("desktop").appendChild(icon);

  function openBBS(board) {
    if (board) state.board = board;
    API.openWindow("win-bbs");
    if (!state.connected) dial(); else render();
  }
  API.openBBS = openBBS;
  updateTray();
  body.addEventListener('input', function (e) {
    if (e.target.id === 'bbs-f-body') { var c = $('bbs-f-count');
      if (c) c.textContent = e.target.value.length; } });
  // if opened generically (deep link / start menu), still run dial-up once
  setInterval(function () {
    if (!win.hidden && !state.connected && !body.innerHTML) dial();
  }, 400);
  // deep link ?open=bbs handled by pwa.js list; also support hash
  if (/[?&#]open=bbs/.test(location.href)) setTimeout(function () { openBBS(); }, 300);
})();
