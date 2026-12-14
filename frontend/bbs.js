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

  /* ---------- styles ---------- */
  var css = document.createElement("style");
  css.textContent = [
    "#win-bbs{width:640px;max-width:96vw}",
    "#win-bbs .window-body{padding:0;background:#e8e0f4}",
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
    ".bbs-main{padding:8px;max-height:52vh;overflow:auto}",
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
    "@media(max-width:700px){.bbs-main{max-height:58vh}.bbs-img{max-width:120px;max-height:120px}.bbs-reply{margin-left:8px}}"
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
      P(1071, "Dinu", "FOUNDING DAY: DEC 25", "Citizens. The State opens Christmas Day.\n\nSeat auction, sponsorship escrow, MOST WANTED leaderboard. Nothing trading before then is real — no token, no presale, canonical addresses in CANONICAL.md first and nowhere else.\n\nTwo weeks, absolutely.", "pwa/icon-512.png", [
        R(1072, "Anonymous", "merry christmas. here's a country."),
        R(1073, "Anonymous", "the front desk is a dog. the constitution is bytecode. i've seen enough, i'm in.")
      ], "SYSOP"),
      P(1060, "Dinu", "HOW TO READ THIS BOARD", "Stage 0: boards are seeded and read-only; your posts save locally on your device and are labeled LOCAL. Stage 1: signed posts relayed over Gossipsub — design is public in the repo lanes.\n\nAnonymous by default. Seat holders may show a badge. Report button on every post; moderation is board-level, never protocol-level.", null, [], "SYSOP")
    ],
    gov: [
      P(2048, "Anonymous", "SUCCESSOR ELECTIONS — HOW THEY WORK", "The BountyReserve can migrate to a successor contract only by staked-seat election:\n\n• Quorum floor: 53.55 MNST (5% of supply) minimum, or 20% of snapshot if higher\n• Vote-lock: voting locks your stake until finalize (28 days) — flash-borrowed weight cannot exit\n• Proposal bond: 0.222 ETH, doubling per junk election, slashed to the reserve\n• 90-day timelock, then max 2%/30d release\n\nCapture always costs real seats. Migration never becomes impossible. Discuss proposals here; the vote itself is onchain.", null, [
        R(2049, "Anonymous", "quorum floor is the whole game. quiet period capture was the attack, now it needs 5% of all seats staked and locked."),
        R(2050, "Anonymous", "bond doubling means griefing the replacement slot costs 3.5 ETH by the fifth junk proposal. good.")
      ]),
      P(2031, "Anonymous", "PROPOSAL TEMPLATE", "Title / motivation / exact successor address or parameter / risks / what happens if we do nothing.\n\nProposals without a do-nothing section get ignored. The treasury cannot be stranded — that is a DAO event — but it also cannot be rushed.", null, [])
    ],
    cit: [
      P(3001, "Anonymous", "citizen check-in", "No seats exist yet and I'm already posting like I live here. Dec 25 can't come fast enough.", null, [
        R(3002, "Anonymous", "territory is a registry and i am simply early to my own country")
      ]),
      P(2990, "Anonymous", "what does a seat actually do", "Fee share when staked (20% of protocol fees), reward multiplier, job priority, succession vote. Posting and sponsoring stay permissionless — citizenship is a stake, not a gate.", null, [])
    ],
    wanted: [
      P(4001, "Dinu", "SIGHTINGS THREAD — RULES", "Report mirrors/replicas of MOST WANTED models here: artifact hash, where seen, replica count. IN CUSTODY (OF THE PUBLIC) stamp at 7 replicas.\n\nNo direct download links in-thread. Hashes and evidence only.", null, [
        R(4002, "Anonymous", "Ergo abliterated GGUF: withdrawn by its own router ~2h after release, file still hosted live. Recalled by its own paperwork. Replica count rising.")
      ], "SYSOP")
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
    ["cellar", "/cellar/", "The Cellar (off-topic)"]
  ];

  /* ---------- local posts ---------- */
  var LS = "modelnet-bbs-local-v1";
  function loadLocal() { try { return JSON.parse(localStorage.getItem(LS) || "{}"); } catch (e) { return {}; } }
  function saveLocal(d) { try { localStorage.setItem(LS, JSON.stringify(d)); } catch (e) {} }
  var local = loadLocal(); // {board: [threads]} + local._reports, local._nextNo
  local._nextNo = local._nextNo || 900000;

  function threads(board) {
    var all = (SEED[board] || []).concat(local[board] || []);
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
    compose: false, replyTo: null, seat: null, signPost: false };
  // seat: null=unknown, {addr,bal} after check; pre-launch graceful

  function boardName(k) { for (var i = 0; i < BOARDS.length; i++) if (BOARDS[i][0] === k) return BOARDS[i]; return BOARDS[0]; }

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
      if (i < lines.length) { el.textContent += lines[i++] + "\n"; setTimeout(next, i < 3 ? 420 : 200); return; }
      el.innerHTML += '<span class="warn">STAGE 0: seeded boards, local posts only. Relay comes with Stage 1.</span>\n<span class="ok">Welcome, citizen.</span>';
      setTimeout(function () { state.connected = true; render(); }, 650);
    })();
  }

  /* ---------- render pieces ---------- */
  function badgeHtml(p) {
    var h = "";
    if (p.badge) h += '<span class="bbs-badge">' + esc(p.badge) + "</span>";
    if (p.local) h += '<span class="bbs-badge bbs-local">LOCAL</span>';
    if (p.seatBal) h += '<span class="bbs-badge">SEAT ' + esc(p.seatBal) + " MNST</span>";
    if (p.signed) h += '<span class="bbs-badge">SIGNED</span>';
    return h;
  }
  function postHtml(p, isOp) {
    var img = p.img ? '<img class="bbs-img" src="' + esc(p.img) + '" alt="" data-bbs-img>' : "";
    var txt = esc(p.body).replace(/\n/g, "<br>")
      .replace(/&gt;&gt;(\d+)/g, '<a href="#" data-bbs-quote="$1">&gt;&gt;$1</a>')
      .replace(/(^|<br>)&gt;([^<]*)/g, '$1<span style="color:#789922">&gt;$2</span>');
    return img + '<div class="bbs-meta">' +
      (p.subj ? '<span class="subj">' + esc(p.subj) + "</span> " : "") +
      '<span class="name">' + esc(p.name) + "</span>" + badgeHtml(p) + " " + fmtTime(p.ts) +
      ' <span class="no" data-bbs-no="' + p.no + '">No.' + p.no + "</span></div>" +
      '<div class="bbs-post">' + txt + '</div><div class="bbs-clear"></div>';
  }
  function actionsHtml(p, isOp) {
    return '<div class="bbs-actions">' +
      (isOp ? '<button data-bbs-act="open" data-no="' + p.no + '">[Reply]</button>' : "") +
      '<button data-bbs-act="quote" data-no="' + p.no + '">[Quote]</button>' +
      '<button data-bbs-act="report" data-no="' + p.no + '">[Report]</button></div>';
  }
  function govBox() {
    if (state.board !== "gov") return "";
    return '<div class="bbs-gov"><b>Governance, plainly:</b> successor elections need ' +
      "<b>53.55 MNST quorum floor</b> (5% of supply) or 20% of snapshot, voting <b>locks stake 28d</b> " +
      "through finalize, proposals post a <b>0.222 ETH bond</b> (doubles on junk, slashed to reserve), " +
      "90-day timelock, 2%/30d max release. Discussion here; votes onchain. " +
      (state.seat ? "Your seat: <b>" + esc(state.seat.bal) + " MNST</b>."
        : "Connect a wallet to show your seat badge.") + "</div>";
  }
  function composeHtml() {
    if (!state.compose) return "";
    var isReply = state.replyTo != null;
    return '<div class="bbs-form"><b>' + (isReply ? "Reply to No." + state.replyTo : "New thread on " + boardName(state.board)[1]) + "</b>" +
      '<label>Name (blank = Anonymous)</label><input type="text" id="bbs-f-name" maxlength="40" placeholder="Anonymous">' +
      (isReply ? "" : '<label>Subject</label><input type="text" id="bbs-f-subj" maxlength="80">') +
      '<label>Comment</label><textarea id="bbs-f-body" rows="4" maxlength="4000"></textarea>' +
      '<label>Image (optional, stays on your device in Stage 0)</label><input type="file" id="bbs-f-img" accept="image/*">' +
      '<label style="font-weight:normal"><input type="checkbox" id="bbs-f-sign"' + (state.signPost ? " checked" : "") +
      "> Sign message to post (wallet signature = your identity; design preview — Stage 0 stores locally)</label>" +
      '<div style="margin-top:6px"><button class="win95-btn win95-btn-primary" data-bbs-act="submit">Post</button> ' +
      '<button class="win95-btn" data-bbs-act="cancel-compose">Cancel</button> ' +
      '<span class="hint">Saved to this device only, labeled LOCAL. Nothing is transmitted.</span></div></div>';
  }
  function render() {
    var b = boardName(state.board);
    var h = '<div class="bbs-head"><h2>ModelNet State BBS</h2>' +
      '<div class="bbs-sub">the nation\'s bulletin board — anonymous by default, citizens by stake</div></div>';
    h += '<div class="bbs-boards">' + BOARDS.map(function (x) {
      return '<button data-bbs-board="' + x[0] + '"' + (x[0] === state.board ? ' class="on"' : "") + ">" + x[1] + "</button>";
    }).join("") + "</div>";
    h += '<div class="bbs-bar"><b>' + b[1] + " — " + esc(b[2]) + "</b><span class=\"sp\"></span>" +
      '<button class="win95-btn" data-bbs-act="new">New Thread</button>' +
      '<button class="win95-btn" data-bbs-act="catalog">' + (state.view === "catalog" ? "Index" : "Catalog") + "</button>" +
      '<button class="win95-btn" data-bbs-act="ansi">ANSI</button>' +
      '<button class="win95-btn" data-bbs-act="seat">' + (state.seat ? "Seat ✓" : "Seat Badge") + "</button></div>";
    h += '<div class="bbs-stage">STAGE 0 — seeded boards + local compose. No live relay yet; ' +
      "signed Gossipsub posting is Stage 1 (design public). Your posts never leave this device.</div>";
    h += '<div class="bbs-main">' + govBox() + composeHtml();
    var list = threads(state.board);
    if (state.view === "catalog") {
      h += '<div class="bbs-catalog">' + list.map(function (t) {
        return '<div class="bbs-cat" data-bbs-open="' + t.no + '">' +
          (t.img ? '<img src="' + esc(t.img) + '" alt="">' : '<img src="pwa/icon-192.png" alt="">') +
          '<div class="t">' + esc(t.subj || "(no subject)") + "</div>" +
          "<div>R: " + t.replies.length + " · No." + t.no + "</div>" +
          "<div>" + esc(t.body.slice(0, 80)) + "</div></div>";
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
      if (!list.length) h += '<div class="bbs-thread">No threads yet. Found one.</div>';
    }
    h += "</div>";
    body.innerHTML = h;
    var st = $("bbs-status");
    if (st) st.textContent = "CONNECTED 2400 · " + b[1] + " · " + list.length + " thread(s) · Stage 0 local";
  }

  /* ---------- seat badge (wallet balance read, graceful pre-launch) ---------- */
  function checkSeat() {
    var mnst = CFG.contracts && CFG.contracts.MNST;
    var zero = !mnst || /^0x0+$/.test(mnst);
    if (!window.ethereum) {
      API.dlg("Seat Badge", "No wallet detected. Posting stays anonymous — citizenship badge needs a wallet holding MNST. The board works fine without one.");
      return;
    }
    window.ethereum.request({ method: "eth_requestAccounts" }).then(function (accs) {
      var addr = accs && accs[0];
      if (!addr) throw new Error("no account");
      if (zero || !CFG.launched) {
        state.seat = { addr: addr, bal: "0 (pre-launch)" };
        API.dlg("Seat Badge", "Wallet connected: " + addr.slice(0, 6) + "…" + addr.slice(-4) +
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
    if (q) { e.preventDefault(); openCompose(state.threadNo, ">>" + q.getAttribute("data-bbs-quote") + "\n"); return; }
    var noEl = e.target.closest ? e.target.closest("[data-bbs-no]") : null;
    if (noEl) { openCompose(state.view === "thread" ? state.threadNo : +noEl.getAttribute("data-bbs-no"),
      ">>" + noEl.getAttribute("data-bbs-no") + "\n"); return; }
    var btn = e.target.closest ? e.target.closest("[data-bbs-act]") : null;
    if (!btn) return;
    var act = btn.getAttribute("data-bbs-act"), no = +(btn.getAttribute("data-no") || 0);
    if (act === "new") openCompose(null, "");
    else if (act === "catalog") { state.view = state.view === "catalog" ? "index" : "catalog"; render(); }
    else if (act === "ansi") { win.classList.toggle("ansi"); }
    else if (act === "seat") checkSeat();
    else if (act === "open") { state.threadNo = no; state.view = "thread"; openCompose(no, ""); }
    else if (act === "quote") openCompose(state.view === "thread" ? state.threadNo : no, ">>" + no + "\n");
    else if (act === "back") { state.view = "index"; state.compose = false; render(); }
    else if (act === "cancel-compose") { state.compose = false; state.replyTo = null; render(); }
    else if (act === "report") {
      local._reports = local._reports || [];
      local._reports.push({ board: state.board, no: no, ts: Date.now() });
      saveLocal(local);
      API.dlg("Report", "Post No." + no + " reported.\n\nStage 0: report saved on this device. Stage 1: reports go to board moderators — moderation is board-level, never protocol-level. The protocol cannot delete speech; a board can choose what it displays.");
    }
    else if (act === "submit") submit();
  });

  function openCompose(replyTo, prefill) {
    state.compose = true; state.replyTo = replyTo;
    if (replyTo != null) { state.threadNo = replyTo; state.view = "thread"; }
    render();
    var ta = $("bbs-f-body");
    if (ta) { ta.value = prefill || ""; ta.focus(); }
  }

  function submit() {
    var name = ($("bbs-f-name").value || "").trim() || "Anonymous";
    var text = ($("bbs-f-body").value || "").trim();
    var subjEl = $("bbs-f-subj");
    var subj = subjEl ? subjEl.value.trim() : "";
    var sign = $("bbs-f-sign") && $("bbs-f-sign").checked;
    if (!text) { API.dlg("BBS", "Comment required. Even citizens must say something."); return; }
    var finish = function (imgData, signed) {
      var post = { no: local._nextNo++, name: name, subj: subj, body: text,
        img: imgData || null, ts: Date.now(), replies: [], local: true,
        seatBal: state.seat && !/pre-launch/.test(state.seat.bal) ? state.seat.bal : null,
        signed: !!signed };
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
      saveLocal(local);
      state.compose = false; state.replyTo = null;
      render();
    };
    var doSignThen = function (imgData) {
      if (!sign) return finish(imgData, false);
      if (!window.ethereum) {
        API.dlg("Sign to post", "No wallet detected — posting unsigned, locally. Stage 1 identity is a wallet signature over the post hash; no account, no password.");
        return finish(imgData, false);
      }
      window.ethereum.request({ method: "eth_requestAccounts" }).then(function (accs) {
        var msg = "ModelNet BBS post\nboard: /" + state.board + "/\n" + text;
        var hex = "0x" + Array.from(new TextEncoder().encode(msg))
          .map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
        return window.ethereum.request({ method: "personal_sign", params: [hex, accs[0]] });
      }).then(function () { finish(imgData, true); })
        .catch(function () { API.dlg("Sign to post", "Signature rejected — nothing posted."); });
    };
    var fileEl = $("bbs-f-img");
    var file = fileEl && fileEl.files && fileEl.files[0];
    if (file) {
      if (file.size > 1500000) { API.dlg("BBS", "Image too large for local storage (1.5MB max in Stage 0)."); return; }
      var rd = new FileReader();
      rd.onload = function () { doSignThen(rd.result); };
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
  // if opened generically (deep link / start menu), still run dial-up once
  setInterval(function () {
    if (!win.hidden && !state.connected && !body.innerHTML) dial();
  }, 400);
  // deep link ?open=bbs handled by pwa.js list; also support hash
  if (/[?&#]open=bbs/.test(location.href)) setTimeout(function () { openBBS(); }, 300);
})();
