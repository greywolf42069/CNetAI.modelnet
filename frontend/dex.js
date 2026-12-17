/* dex.js — MNST DEX (State Exchange) for ModelNet95.
 * Self-contained IIFE, zero dependencies beyond window.MODELNET_CONFIG and
 * the read-only wallet hooks on window.ModelNet95. All token/router
 * addresses live in config.js; none are hardcoded here.
 *
 * Pre-genesis: read-only. No MNST price, no MNST chart, no fake rows.
 * Swaps unlock only when config is launched, MNST + AMM addresses are set,
 * genesis has passed, and the AMM pair reports nonzero reserves. Every tx
 * click re-checks those gates plus account/chain at click time.
 *
 * Approval doctrine: DEX requests an approval ONLY for the exact amountIn
 * to the canonical Uniswap V2 router from config, and only when allowance
 * is short. ETH-in needs no approval. Never permit/signature/unlimited.
 */
(function () {
  "use strict";
  var CFG = window.MODELNET_CONFIG;
  var API = window.ModelNet95;
  var root = document.getElementById("dex-root");
  var fill = document.getElementById("dex-fill");
  if (!CFG || !root || !fill) return;

  var ZERO = "0x0000000000000000000000000000000000000000";
  var ZERO_ADDR_WORD = "000000000000000000000000";
  var GT = "https://api.geckoterminal.com/api/v2";
  var ETHERSCAN_TX = "https://etherscan.io/tx/";
  var PRICE_DP = 12;
  // keccak256("Swap(address,uint256,uint256,uint256,uint256,address)")
  // verified locally; Uniswap V2 Pair Swap event topic.
  var SWAP_TOPIC = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822";
  var SEL = {
    getAmountsOut: "0xd06ca61f",             // getAmountsOut(uint256,address[])
    swapTokensForTokens: "0x38ed1739",       // swapExactTokensForTokens(uint256,uint256,address[],address,uint256)
    swapETHForTokens: "0x7ff36ab5",          // swapExactETHForTokens(uint256,address[],address,uint256)
    swapTokensForETH: "0x18cbafe5",          // swapExactTokensForETH(uint256,uint256,address[],address,uint256)
    approve: "0x095ea7b3",                   // approve(address,uint256)
    allowance: "0xdd62ed3e",                 // allowance(address,address)
    balanceOf: "0x70a08231",                 // balanceOf(address)
    getReserves: "0x0902f1ac",               // getReserves()
    token0: "0x0dfe1681"                     // token0()
  };

  function $(id) { return document.getElementById(id); }
  function isZero(a) { return !a || String(a).toLowerCase() === ZERO; }
  function isAddr(a) { return typeof a === "string" && /^0x[0-9a-fA-F]{40}$/.test(a); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function nowMs() { return Date.now(); }

  /* ---------- config-derived tokens (no addresses in code) ---------- */
  var DEX = CFG.dex || {};
  var ROUTER = DEX.router || "";
  var WETH = DEX.weth || "";
  var QUOTES = Array.isArray(DEX.quotes) ? DEX.quotes.slice(0, 6) : [];
  var MNST_ADDR = (CFG.contracts && CFG.contracts.MNST) || "";
  var AMM_ADDR = (CFG.contracts && CFG.contracts.AMM) || "";
  var MNST_TOKEN = {
    key: "MNST", symbol: "MNST", display: "MNST", name: "ModelNet Seat",
    address: MNST_ADDR, decimals: 18, native: false, isMnst: true
  };

  function quoteToken(q) {
    return {
      key: q.display || q.symbol, symbol: q.symbol || q.display,
      display: q.display || q.symbol, name: q.name || q.display,
      address: q.native ? (WETH || q.address) : q.address,
      decimals: q.decimals, native: q.native === true, isMnst: false
    };
  }
  function tokenDisplay(t) { return t.display || t.symbol; }
  function tokenDecimals(t) {
    var d = Number(t.decimals);
    return (isFinite(d) && d >= 0 && d <= 36) ? d : 18;
  }

  /* ---------- BigInt decimal helpers (never float money math) ---------- */
  function parseUnits(str, decimals) {
    if (typeof str !== "string") str = String(str == null ? "" : str);
    str = str.trim();
    if (!/^\d*(\.\d*)?$/.test(str) || str === "" || str === ".") return null;
    if (str.length > 100) return null;
    var parts = str.split("."), whole = parts[0] || "0", frac = parts[1] || "";
    if (frac.length > decimals) return null;
    while (frac.length < decimals) frac += "0";
    try { return BigInt(whole) * (10n ** BigInt(decimals)) + BigInt(frac || "0"); }
    catch (e) { return null; }
  }
  function fmtUnits(v, decimals, dp) {
    if (v == null) return "—";
    if (v < 0n) v = 0n;
    var s = v.toString();
    while (s.length <= decimals) s = "0" + s;
    var whole = s.slice(0, s.length - decimals);
    var frac = s.slice(s.length - decimals);
    if (dp != null) frac = frac.slice(0, dp);
    frac = frac.replace(/0+$/, "");
    return whole + (frac ? "." + frac : "");
  }
  function addCommas(intStr) {
    return String(intStr).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }
  function fmtAmount(v, decimals, dp) {
    var s = fmtUnits(v, decimals, dp == null ? 6 : dp);
    var dot = s.indexOf(".");
    return dot < 0 ? addCommas(s) : addCommas(s.slice(0, dot)) + s.slice(dot);
  }
  function parsePriceScaled(raw) {
    if (raw == null) return null;
    var s = typeof raw === "number" ? raw.toFixed(12) : String(raw).trim();
    if (!/^\d+(\.\d+)?$/.test(s)) return null;
    var parts = s.split(".");
    var frac = (parts[1] || "");
    if (frac.length > PRICE_DP) frac = frac.slice(0, PRICE_DP);
    while (frac.length < PRICE_DP) frac += "0";
    try { return BigInt(parts[0]) * (10n ** BigInt(PRICE_DP)) + BigInt(frac || "0"); }
    catch (e) { return null; }
  }
  function fmtPriceScaled(p) {
    if (p == null) return "—";
    if (p === 0n) return "0";
    if (p < 10n ** BigInt(PRICE_DP - 2)) return fmtUnits(p, PRICE_DP, 8);
    if (p < 10n ** BigInt(PRICE_DP)) return fmtUnits(p, PRICE_DP, 6);
    return fmtUnits(p, PRICE_DP, 4);
  }
  function fmtUsdScaled(v) { // v is USD scaled by 10^PRICE_DP
    if (v == null) return "—";
    if (v === 0n) return "$0.00";
    if (v < 10n ** BigInt(PRICE_DP - 2)) return "<$0.01";
    var s = fmtUnits(v, PRICE_DP, 2);
    var dot = s.indexOf(".");
    return "$" + (dot < 0 ? addCommas(s) : addCommas(s.slice(0, dot)) + s.slice(dot));
  }

  /* ---------- ABI encode/decode ---------- */
  function word(v) {
    if (typeof v !== "bigint" || v < 0n || v >= (1n << 256n))
      throw new RangeError("uint256 out of range");
    var h = v.toString(16);
    while (h.length < 64) h = "0" + h;
    return h;
  }
  function addrWord(a) {
    if (!isAddr(a)) throw new Error("bad address: " + a);
    return ZERO_ADDR_WORD + a.toLowerCase().replace(/^0x/, "");
  }
  function hexWords(hex) {
    hex = String(hex || "").replace(/^0x/i, "");
    var out = [];
    for (var i = 0; i + 64 <= hex.length; i += 64) {
      try { out.push(BigInt("0x" + hex.slice(i, i + 64))); } catch (e) { out.push(0n); }
    }
    return out;
  }
  function decodeUint(hex) {
    var w = hexWords(hex);
    return w.length ? w[0] : null;
  }
  function decodeAddress(hex) {
    var h = String(hex || "").replace(/^0x/i, "");
    if (h.length < 64) return null;
    return "0x" + h.slice(24, 64).toLowerCase();
  }
  function decodeAmountsOut(hex) {
    var w = hexWords(hex);
    if (w.length < 2) throw new Error("malformed getAmountsOut reply");
    var off = Number(w[0]);
    if (!isFinite(off) || off < 0) throw new Error("malformed getAmountsOut offset");
    var idx = off / 32;
    if (w.length < idx + 2) throw new Error("malformed getAmountsOut array");
    var len = Number(w[idx]);
    if (!isFinite(len) || len < 0 || w.length < idx + 1 + len)
      throw new Error("malformed getAmountsOut length");
    return w.slice(idx + 1, idx + 1 + len);
  }
  function decodeReserves(hex) {
    var w = hexWords(hex);
    if (w.length < 2) throw new Error("malformed getReserves reply");
    return { reserve0: w[0], reserve1: w[1], blockTimestamp: w.length > 2 ? w[2] : 0n };
  }
  function encodeGetAmountsOut(amountIn, path) {
    return SEL.getAmountsOut + word(amountIn) + word(64n) +
      word(BigInt(path.length)) + path.map(addrWord).join("");
  }
  function encodeAllowance(owner, spender) {
    return SEL.allowance + addrWord(owner) + addrWord(spender);
  }
  function encodeBalanceOf(owner) { return SEL.balanceOf + addrWord(owner); }
  function encodeApprove(spender, amount) {
    return SEL.approve + addrWord(spender) + word(amount);
  }
  function encodeSwapTokensForTokens(amountIn, amountOutMin, path, to, deadline) {
    return SEL.swapTokensForTokens + word(amountIn) + word(amountOutMin) +
      word(160n) + addrWord(to) + word(deadline) +
      word(BigInt(path.length)) + path.map(addrWord).join("");
  }
  function encodeSwapETHForTokens(amountOutMin, path, to, deadline) {
    return SEL.swapETHForTokens + word(amountOutMin) + word(128n) +
      addrWord(to) + word(deadline) +
      word(BigInt(path.length)) + path.map(addrWord).join("");
  }
  function encodeSwapTokensForETH(amountIn, amountOutMin, path, to, deadline) {
    return SEL.swapTokensForETH + word(amountIn) + word(amountOutMin) +
      word(160n) + addrWord(to) + word(deadline) +
      word(BigInt(path.length)) + path.map(addrWord).join("");
  }

  /* ---------- JSON-RPC walker over config endpoints ---------- */
  function rpcTimeoutMs() {
    var t = CFG.rpcTimeoutMs;
    return (typeof t === "number" && t >= 500 && t <= 30000) ? t : 5000;
  }
  function fetchJson(url, opts) {
    if (typeof fetch !== "function") return Promise.reject(new Error("network unavailable"));
    return fetch(url, opts).then(function (r) {
      if (!r || !r.ok) throw new Error("HTTP " + (r ? r.status : "?"));
      return r.json();
    });
  }
  function fetchRpc(url, method, params) {
    var ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, rpcTimeoutMs()) : null;
    var body = JSON.stringify({ jsonrpc: "2.0", id: 1, method: method, params: params });
    return fetchJson(url, {
      method: "POST", headers: { "content-type": "application/json" }, body: body,
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (j) {
      if (timer) clearTimeout(timer);
      if (!j || typeof j !== "object") throw new Error("malformed RPC reply");
      if (j.error) {
        var e = new Error(j.error.message || "RPC error");
        e.rpcError = j.error; throw e;
      }
      if (!("result" in j)) throw new Error("RPC reply without result");
      return j.result;
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }
  function rpcCall(method, params) {
    var eps = (CFG.rpcEndpoints || []).slice();
    if (!eps.length) return Promise.reject(new Error("no RPC endpoints configured"));
    var lastErr = null;
    function attempt(i) {
      if (i >= eps.length) return Promise.reject(lastErr || new Error("no RPC available"));
      return fetchRpc(eps[i], method, params).catch(function (err) {
        lastErr = err;
        return attempt(i + 1);
      });
    }
    return attempt(0);
  }
  function ethCall(to, data) {
    if (isZero(to)) return Promise.reject(new Error("contract address not configured"));
    return rpcCall("eth_call", [{ to: to, data: data }, "latest"]);
  }
  function getReservesOnPair() {
    return ethCall(AMM_ADDR, SEL.getReserves).then(function (hex) {
      return decodeReserves(hex);
    });
  }
  function getToken0() {
    return ethCall(AMM_ADDR, SEL.token0).then(decodeAddress);
  }
  function readBalance(token, account) {
    if (token.native) {
      return rpcCall("eth_getBalance", [account, "latest"]).then(function (hex) {
        return BigInt(hex || "0x0");
      });
    }
    if (isZero(token.address)) return Promise.resolve(null);
    return ethCall(token.address, encodeBalanceOf(account)).then(function (hex) {
      return decodeUint(hex);
    });
  }
  function readAllowance(token, owner) {
    if (!isAddr(token.address) || isZero(token.address) || isZero(ROUTER))
      return Promise.resolve(null);
    return ethCall(token.address, encodeAllowance(owner, ROUTER)).then(function (hex) {
      return decodeUint(hex);
    });
  }

  /* ---------- state ---------- */
  var state = {
    pairIndex: 0,
    inIsMnst: false,            // false: quote -> MNST (buy); true: MNST -> quote (sell)
    amountInStr: "",
    slippage: "1",
    slippageCustom: false,
    wallet: { account: null, chainId: null },
    market: { state: "PRE_GENESIS", reason: "", reserves: null, token0: null,
              reserveMnst: 0n, reserveWeth: 0n, loaded: false },
    quote: null,
    quoteSeq: 0,
    quoteTimer: null,
    balances: null,             // map key -> BigInt | null
    balancesLoading: false,
    prices: null,               // { ts, map: { lowerAddr: { raw, scaled } } }
    poolInfo: {},               // key -> { ts, pool, h24 }
    chart: { candles: [], seq: 0, timeframe: "1H", loading: false, error: "",
             hoverIndex: null, hoverY: null, title: "" },
    txBusy: false,
    txStatus: "",
    activitySeq: 0
  };

  function currentQuoteEntry() {
    return QUOTES[state.pairIndex] || QUOTES[0] || null;
  }
  function currentQuoteToken() {
    var q = currentQuoteEntry();
    return q ? quoteToken(q) : null;
  }
  function currentPairLabel() {
    var q = currentQuoteEntry();
    return "MNST/" + (q ? q.display : "?");
  }
  function inputToken() {
    var q = currentQuoteToken();
    if (!q) return MNST_TOKEN;
    return state.inIsMnst ? MNST_TOKEN : q;
  }
  function outputToken() {
    var q = currentQuoteToken();
    if (!q) return MNST_TOKEN;
    return state.inIsMnst ? q : MNST_TOKEN;
  }
  function routerReady() { return isAddr(ROUTER) && !isZero(ROUTER); }
  function genesisOpen() {
    var g = Date.parse(CFG.launchTimestampUtc);
    return isFinite(g) && nowMs() >= g;
  }
  function walletChainNum(cid) {
    if (cid == null) return null;
    if (typeof cid === "number") return cid;
    var s = String(cid).trim();
    if (/^0x[0-9a-f]+$/i.test(s)) return parseInt(s, 16);
    if (/^\d+$/.test(s)) return parseInt(s, 10);
    return null;
  }
  function isWrongChain() {
    var w = state.wallet;
    if (!w.account) return false;
    var n = walletChainNum(w.chainId);
    return n === null || n !== CFG.chainId;
  }
  function shortAddr(a) {
    a = String(a || "");
    return a.length > 12 ? a.slice(0, 6) + "…" + a.slice(-4) : a;
  }

  /* ---------- DOM skeleton (built once) ---------- */
  function pairButtonsHtml() {
    var h = "";
    for (var i = 0; i < QUOTES.length; i++) {
      var q = QUOTES[i];
      h += '<button type="button" class="win95-btn dex-pair-btn" data-pair-index="' + i + '">MNST/' +
        esc(q.display) + "</button>";
    }
    return h;
  }
  function skeletonHtml() {
    return '' +
      '<div class="dex-grid">' +
        '<div class="dex-col dex-col-left">' +
          '<section class="panel dex-panel dex-chart-panel" id="dex-chart-panel">' +
            '<div class="dex-panel-head"><span class="panel-title">Chart</span>' +
              '<span class="dex-tf-group">' +
                '<button type="button" class="win95-btn dex-tf-btn" data-tf="1H">1H</button>' +
                '<button type="button" class="win95-btn dex-tf-btn" data-tf="1D">1D</button>' +
                '<button type="button" class="win95-btn dex-tf-btn" data-tf="1W">1W</button>' +
              '</span></div>' +
            '<div id="dex-chart-title" class="dex-chart-title">USDC / USD — quote token only. MNST has no market until genesis.</div>' +
            '<div class="dex-chart-wrap" id="dex-chart-wrap">' +
              '<canvas id="dex-canvas" class="dex-canvas" height="230"></canvas>' +
              '<div id="dex-chart-state" class="dex-chart-state">Loading chart…</div>' +
            '</div>' +
            '<div id="dex-chart-readout" class="dex-chart-readout dex-num">Hover or touch the chart for OHLC.</div>' +
          '</section>' +
          '<section class="panel dex-panel dex-activity-panel" id="dex-activity-panel">' +
            '<div class="dex-panel-head"><span class="panel-title">Recent AMM activity</span></div>' +
            '<div id="dex-activity" class="dex-activity">No trades yet — the AMM seeds after 111 seats sell. Anything trading before Dec 25 2026 is fake.</div>' +
          '</section>' +
        '</div>' +
        '<div class="dex-col dex-col-right">' +
          '<section class="panel dex-panel dex-swap-panel" id="dex-swap-panel">' +
            '<div class="dex-panel-head"><span class="panel-title">Swap · MNST one side only</span>' +
              '<span class="dex-allow-note">6 quotes</span></div>' +
            '<div id="dex-pairs" class="dex-pairs">' + pairButtonsHtml() + '</div>' +
            '<div class="dex-swap-row">' +
              '<label class="dex-field-label" for="dex-amount-in">You pay <span id="dex-in-label">USDC</span></label>' +
              '<button type="button" class="win95-btn dex-flip" id="dex-flip-btn" title="Flip direction">⇅</button>' +
            '</div>' +
            '<input id="dex-amount-in" class="win-input dex-amount-input dex-num" inputmode="decimal" autocomplete="off" spellcheck="false" placeholder="0.0">' +
            '<div class="dex-balance-line"><span id="dex-balance-in" class="dex-num">Balance: —</span></div>' +
            '<div class="dex-pct-row">' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="25">25%</button>' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="50">50%</button>' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="75">75%</button>' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="100">MAX</button>' +
            '</div>' +
            '<label class="dex-field-label" for="dex-amount-out">You receive <span id="dex-out-label">MNST</span></label>' +
            '<input id="dex-amount-out" class="win-input dex-amount-input dex-num" readonly placeholder="—">' +
            '<div class="dex-quote-note" id="dex-quote-note">Trading opens after genesis + AMM seed.</div>' +
            '<div class="dex-slip-row">' +
              '<span class="dex-field-label">Slippage</span>' +
              '<button type="button" class="win95-btn dex-slip-btn" data-slip="0.5">0.5%</button>' +
              '<button type="button" class="win95-btn dex-slip-btn" data-slip="1">1%</button>' +
              '<button type="button" class="win95-btn dex-slip-btn" data-slip="2">2%</button>' +
              '<input id="dex-slip-custom" class="win-input dex-slip-input dex-num" inputmode="decimal" autocomplete="off" placeholder="custom %">' +
            '</div>' +
            '<div id="dex-slip-note" class="dex-slip-note">Allowed: 0.01–50%.</div>' +
            '<div class="dex-details">' +
              '<div class="dex-detail-row"><span>Price</span><span id="dex-price" class="dex-num">—</span></div>' +
              '<div class="dex-detail-row"><span>Min received</span><span id="dex-min-received" class="dex-num">—</span></div>' +
              '<div class="dex-detail-row"><span>Price impact (est.)</span><span id="dex-impact" class="dex-num">—</span></div>' +
              '<div class="dex-detail-row"><span>Route</span><span id="dex-route" class="dex-num">—</span></div>' +
            '</div>' +
            '<div id="dex-approval-note" class="dex-approval-note" hidden></div>' +
            '<div id="dex-swap-anti" class="dex-anti dex-swap-anti">Anything trading before Dec 25 2026 is fake — verify addresses in CANONICAL.md only.</div>' +
            '<button type="button" class="win95-btn win95-btn-primary dex-swap-btn" id="dex-swap-btn" disabled>Trading opens after genesis + AMM seed</button>' +
            '<div id="dex-swap-reason" class="dex-swap-reason">Trading opens after genesis + AMM seed.</div>' +
            '<div id="dex-tx-status" class="dex-tx-status" hidden></div>' +
          '</section>' +
          '<section class="panel dex-panel dex-portfolio-panel" id="dex-portfolio-panel">' +
            '<div class="dex-panel-head"><span class="panel-title">Portfolio</span>' +
              '<button type="button" class="win95-btn dex-refresh-btn" id="dex-refresh-btn">Refresh</button></div>' +
            '<div id="dex-portfolio-note" class="dex-portfolio-note"></div>' +
            '<div id="dex-portfolio" class="dex-portfolio">No wallet connected. Connect a wallet to see MNST and quote balances.</div>' +
            '<div id="dex-portfolio-total" class="dex-portfolio-total dex-num"></div>' +
          '</section>' +
        '</div>' +
      '</div>';
  }

  /* ---------- rendering: header, pair buttons, basic swap labels ---------- */
  function marketPill() {
    var s = state.market.state;
    if (s === "LIVE") return { text: "LIVE", cls: "dex-pill dex-pill-live" };
    if (s === "AMM_NOT_SEEDED") return { text: "AMM NOT SEEDED", cls: "dex-pill dex-pill-amm" };
    return { text: "PRE-GENESIS", cls: "dex-pill dex-pill-pre" };
  }
  function priceForToken(token) {
    if (!token || !isAddr(token.address) || isZero(token.address)) return null;
    if (!state.prices) return null;
    var hit = state.prices.map[token.address.toLowerCase()];
    return hit ? hit.scaled : null;
  }
  function renderHeader() {
    var q = currentQuoteEntry();
    var qt = currentQuoteToken();
    var title = $("dex-pair-title");
    if (title) title.textContent = q ? ("MNST / " + q.display) : "MNST / —";
    var priceEl = $("dex-quote-price");
    if (priceEl) {
      if (!qt) priceEl.textContent = "Quote USD: —";
      else {
        var p = priceForToken(qt);
        priceEl.textContent = "Quote USD: " + (p == null ? "—" : "$" + fmtPriceScaled(p));
      }
    }
    var chgEl = $("dex-quote-change");
    if (chgEl) {
      var info = qt ? state.poolInfo[qt.address.toLowerCase()] : null;
      var h24 = info && typeof info.h24 === "number" && isFinite(info.h24) ? info.h24 : null;
      chgEl.textContent = h24 == null ? "" : (h24 >= 0 ? "+" : "") + h24.toFixed(2) + "% 24h";
    }
    var pill = marketPill();
    var pel = $("dex-market-pill");
    if (pel) { pel.textContent = pill.text; pel.className = pill.cls; }
    var st = $("dex-status");
    if (st) {
      if (state.market.state === "LIVE") st.textContent = "LIVE — AMM reserves read from config.contracts.AMM.";
      else if (state.market.state === "AMM_NOT_SEEDED") st.textContent = "AMM NOT SEEDED — read-only until liquidity seeds after 111 seats sell.";
      else st.textContent = "PRE-GENESIS — read-only. Trading opens after genesis + AMM seed.";
    }
    var anti = $("dex-anti-header");
    if (anti && state.market.state === "LIVE") {
      anti.textContent = "Canonical addresses live only in this repo's CANONICAL.md. Anything trading before Dec 25 2026 is fake.";
    }
    renderChartTitle();
  }

  function routeSymbols() {
    var q = currentQuoteToken();
    if (!q) return [];
    if (q.native) return state.inIsMnst ? ["MNST", "ETH"] : ["ETH", "MNST"];
    return state.inIsMnst ? ["MNST", "WETH", q.display] : [q.display, "WETH", "MNST"];
  }
  function buildPath() {
    var q = currentQuoteToken();
    if (!q) return [];
    if (q.native) return state.inIsMnst ? [MNST_ADDR, WETH] : [WETH, MNST_ADDR];
    return state.inIsMnst ? [MNST_ADDR, WETH, q.address] : [q.address, WETH, MNST_ADDR];
  }
  function renderRoute() {
    var el = $("dex-route");
    if (!el) return;
    var syms = routeSymbols();
    el.textContent = syms.length ? syms.join(" → ") : "—";
  }
  function renderSwapStatic() {
    var qBtn = document.querySelectorAll(".dex-pair-btn");
    for (var i = 0; i < qBtn.length; i++) {
      var on = i === state.pairIndex;
      qBtn[i].classList.toggle("selected", on);
      if (qBtn[i].setAttribute) qBtn[i].setAttribute("aria-pressed", on ? "true" : "false");
    }
    var tin = inputToken(), tout = outputToken();
    var il = $("dex-in-label"), ol = $("dex-out-label");
    if (il) il.textContent = tokenDisplay(tin);
    if (ol) ol.textContent = tokenDisplay(tout);
    var slipBtns = document.querySelectorAll(".dex-slip-btn");
    for (var s = 0; s < slipBtns.length; s++) {
      var v = slipBtns[s].getAttribute("data-slip");
      slipBtns[s].classList.toggle("selected", !state.slippageCustom && v === state.slippage);
    }
    var tfBtns = document.querySelectorAll(".dex-tf-btn");
    for (var t = 0; t < tfBtns.length; t++) {
      var tf = tfBtns[t].getAttribute("data-tf");
      tfBtns[t].classList.toggle("selected", tf === state.chart.timeframe);
    }
    renderRoute();
    renderChartTitle();
  }

  /* ---------- GeckoTerminal price / pool / OHLCV helpers ---------- */
  function gtUrl(path) { return GT + path; }
  function fetchPrices(force) {
    var needMnst = state.market.state === "LIVE";
    if (!force && state.prices && (nowMs() - state.prices.ts) < 60000 &&
        (!needMnst || state.prices.includesMnst))
      return Promise.resolve(state.prices.map);
    if (typeof fetch !== "function") return Promise.reject(new Error("price feed unreachable"));
    var addrs = [], seen = {};
    function add(a) {
      if (!isAddr(a) || isZero(a)) return;
      var k = a.toLowerCase();
      if (seen[k]) return; seen[k] = 1; addrs.push(k);
    }
    for (var i = 0; i < QUOTES.length; i++) add(QUOTES[i].address);
    if (needMnst) add(MNST_ADDR);
    if (!addrs.length) return Promise.reject(new Error("no token addresses configured"));
    return fetchJson(gtUrl("/simple/networks/eth/token_price/" + addrs.join(","))).then(function (j) {
      var tp = j && j.data && j.data.attributes && j.data.attributes.token_prices;
      if (!tp || typeof tp !== "object") throw new Error("malformed token_price reply");
      var map = {};
      Object.keys(tp).forEach(function (k) {
        var scaled = parsePriceScaled(tp[k]);
        if (scaled != null) map[String(k).toLowerCase()] = { raw: String(tp[k]), scaled: scaled };
      });
      state.prices = { ts: nowMs(), map: map, includesMnst: needMnst };
      return map;
    });
  }
  function topPoolForToken(tokenAddr, force) {
    var key = tokenAddr.toLowerCase();
    var cached = state.poolInfo[key];
    if (!force && cached && (nowMs() - cached.ts) < 60000) return Promise.resolve(cached);
    if (typeof fetch !== "function") return Promise.reject(new Error("price feed unreachable"));
    return fetchJson(gtUrl("/networks/eth/tokens/" + key + "/pools?page=1")).then(function (j) {
      var rows = (j && j.data) || [];
      var want = "eth_" + key;
      var best = null, bestReserve = -1;
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i], rel = row && row.relationships;
        var baseId = rel && rel.base_token && rel.base_token.data && rel.base_token.data.id;
        if (!baseId || String(baseId).toLowerCase() !== want) continue;
        var a = row.attributes || {};
        var res = parseFloat(a.reserve_in_usd);
        if (!isFinite(res)) res = 0;
        if (res > bestReserve) { bestReserve = res; best = row; }
      }
      if (!best || !best.attributes || !best.attributes.address)
        throw new Error("no pool with this token as base");
      var attrs = best.attributes;
      var h24 = attrs.price_change_percentage && attrs.price_change_percentage.h24;
      var out = {
        ts: nowMs(),
        pool: String(attrs.address).toLowerCase(),
        h24: (typeof h24 === "number" && isFinite(h24)) ? h24 : null,
        name: attrs.name || ""
      };
      state.poolInfo[key] = out;
      return out;
    });
  }
  function fetchOhlcv(pool, tf) {
    var spec = {
      "1H": { unit: "minute", aggregate: 1, limit: 60 },
      "1D": { unit: "minute", aggregate: 15, limit: 96 },
      "1W": { unit: "hour", aggregate: 4, limit: 42 }
    }[tf] || { unit: "minute", aggregate: 1, limit: 60 };
    if (typeof fetch !== "function") return Promise.reject(new Error("price feed unreachable"));
    var url = gtUrl("/networks/eth/pools/" + pool.toLowerCase() + "/ohlcv/" + spec.unit +
      "?aggregate=" + spec.aggregate + "&limit=" + spec.limit + "&currency=usd");
    return fetchJson(url).then(function (j) {
      var list = j && j.data && j.data.attributes && j.data.attributes.ohlcv_list;
      if (!Array.isArray(list)) throw new Error("malformed OHLCV reply");
      var out = [];
      for (var i = 0; i < list.length; i++) {
        var r = list[i];
        if (!Array.isArray(r) || r.length < 5) continue;
        var row = {
          t: Number(r[0]), o: Number(r[1]), h: Number(r[2]),
          l: Number(r[3]), c: Number(r[4]), v: Number(r[5] || 0)
        };
        if (isFinite(row.t) && isFinite(row.c)) out.push(row);
      }
      out.sort(function (a, b) { return a.t - b.t; });
      return out;
    });
  }

  /* ---------- chart ---------- */
  function chartKey() {
    var q = currentQuoteToken();
    var base = state.market.state === "LIVE" ? "live:" + AMM_ADDR.toLowerCase() : "quote:" + (q ? q.address.toLowerCase() : "");
    return base + "|pair:" + state.pairIndex + "|tf:" + state.chart.timeframe;
  }
  function renderChartTitle() {
    var el = $("dex-chart-title");
    if (!el) return;
    var q = currentQuoteEntry();
    var d = q ? q.display : "—";
    if (state.market.state === "LIVE") {
      var extra = q && q.native ? " · market MNST/ETH" : (" · market MNST/" + d + " routes via WETH");
      el.textContent = "MNST / USD — from AMM pool (MNST/WETH)" + extra;
    } else if (state.market.state === "AMM_NOT_SEEDED") {
      el.textContent = d + " / USD — quote token only. MNST has no market until the AMM seeds.";
    } else {
      el.textContent = d + " / USD — quote token only. MNST has no market until genesis.";
    }
  }
  function setChartState(msg, isError) {
    var el = $("dex-chart-state");
    if (!el) return;
    if (!msg) { el.hidden = true; el.textContent = ""; return; }
    el.hidden = false;
    el.textContent = msg;
    el.className = "dex-chart-state" + (isError ? " dex-chart-error" : "");
  }
  function refreshQuotePoolMeta(force) {
    var qt = currentQuoteToken();
    if (!qt || !isAddr(qt.address) || isZero(qt.address)) return Promise.resolve(null);
    return topPoolForToken(qt.address, force).then(function () {
      renderHeader();
      return null;
    }).catch(function () { return null; });
  }
  function loadChart() {
    var seq = ++state.chart.seq;
    var key = chartKey();
    state.chart.key = key;
    state.chart.loading = true;
    state.chart.error = "";
    state.chart.candles = [];
    state.chart.hoverIndex = null;
    state.chart.hoverY = null;
    renderChartTitle();
    setChartState("Loading chart from GeckoTerminal…", false);
    var readout = $("dex-chart-readout");
    if (readout) readout.textContent = "Loading…";
    if (typeof fetch !== "function") {
      chartFailed(seq, "Price feed unreachable (no fetch). No invented data.");
      return;
    }
    var p;
    if (state.market.state === "LIVE") {
      if (!isAddr(AMM_ADDR) || isZero(AMM_ADDR)) {
        chartFailed(seq, "AMM not configured.");
        return;
      }
      var poolId = AMM_ADDR.toLowerCase();
      p = fetchJson(gtUrl("/networks/eth/pools/" + poolId)).then(function (j) {
        var data = j && j.data;
        if (!data) throw new Error("pool not indexed by GeckoTerminal yet");
        var rel = data.relationships || {};
        var baseId = rel.base_token && rel.base_token.data && rel.base_token.data.id;
        if (!baseId) throw new Error("GeckoTerminal did not report pool base token");
        if (String(baseId).toLowerCase() !== ("eth_" + MNST_ADDR.toLowerCase())) {
          throw new Error("GeckoTerminal lists pool base token " + String(baseId) +
            ", not MNST — refusing to mislabel it as MNST/USD");
        }
        return fetchOhlcv(poolId, state.chart.timeframe);
      });
    } else {
      var qt = currentQuoteToken();
      if (!qt || !isAddr(qt.address) || isZero(qt.address)) {
        chartFailed(seq, "Quote token address not configured.");
        return;
      }
      p = topPoolForToken(qt.address, false).then(function (info) {
        renderHeader();
        return fetchOhlcv(info.pool, state.chart.timeframe);
      });
    }
    p.then(function (candles) {
      if (seq !== state.chart.seq) return;
      state.chart.candles = candles || [];
      state.chart.loading = false;
      if (!state.chart.candles.length) {
        chartFailed(seq, "No OHLCV candles returned yet. No invented data.");
        return;
      }
      setChartState("", false);
      setReadoutForIndex(state.chart.candles.length - 1);
      drawChart();
    }).catch(function (err) {
      if (seq !== state.chart.seq) return;
      chartFailed(seq, "Price feed unreachable or no data (GeckoTerminal): " +
        ((err && err.message) || "unknown error") + ". No invented price or chart.");
    });
  }
  function chartFailed(seq, msg) {
    if (seq !== state.chart.seq) return;
    state.chart.loading = false;
    state.chart.error = msg;
    state.chart.candles = [];
    setChartState(msg, true);
    var readout = $("dex-chart-readout");
    if (readout) readout.textContent = "No chart data.";
    drawChart();
  }
  function ensureChartLoaded() {
    if (!dexVisible()) return;
    if (state.chart.key !== chartKey() || (!state.chart.loading && !state.chart.candles.length && !state.chart.error)) {
      loadChart();
    } else {
      drawChart();
    }
  }
  function fmtAxisPrice(v) {
    if (!isFinite(v)) return "—";
    var a = Math.abs(v);
    if (a >= 1000) return v.toFixed(0);
    if (a >= 10) return v.toFixed(2);
    if (a >= 0.1) return v.toFixed(4);
    if (a >= 0.0001) return v.toFixed(6);
    return v.toExponential(2);
  }
  function fmtChartTime(ts, tf) {
    var d = new Date(ts * 1000);
    if (!isFinite(d.getTime())) return "";
    function p2(n) { return String(n).padStart(2, "0"); }
    if (tf === "1W") return (d.getMonth() + 1) + "/" + d.getDate();
    if (tf === "1D") return p2(d.getHours()) + ":" + p2(d.getMinutes());
    return p2(d.getHours()) + ":" + p2(d.getMinutes());
  }
  function fmtChartFullTime(ts) {
    var d = new Date(ts * 1000);
    if (!isFinite(d.getTime())) return "";
    function p2(n) { return String(n).padStart(2, "0"); }
    return d.getFullYear() + "-" + p2(d.getMonth() + 1) + "-" + p2(d.getDate()) +
      " " + p2(d.getHours()) + ":" + p2(d.getMinutes());
  }
  function setReadoutForIndex(idx) {
    var el = $("dex-chart-readout");
    if (!el) return;
    var c = state.chart.candles;
    if (!c.length) { el.textContent = "No chart data."; return; }
    if (idx == null || idx < 0 || idx >= c.length) idx = c.length - 1;
    var d = c[idx];
    el.textContent = fmtChartFullTime(d.t) + "  O " + fmtAxisPrice(d.o) + "  H " + fmtAxisPrice(d.h) +
      "  L " + fmtAxisPrice(d.l) + "  C " + fmtAxisPrice(d.c) +
      (d.v ? "  Vol " + (d.v >= 1000 ? d.v.toFixed(0) : d.v.toFixed(2)) : "");
  }
  function drawChart() {
    var cv = $("dex-canvas");
    if (!cv || typeof cv.getContext !== "function") return;
    var ctx = cv.getContext("2d");
    if (!ctx) return;
    var w = cv.clientWidth || (cv.parentNode && cv.parentNode.clientWidth) || 0;
    var h = cv.clientHeight || 230;
    if (!w || !h) return;
    var dpr = Math.min(2, (window.devicePixelRatio || 1));
    var pw = Math.max(1, Math.round(w * dpr)), ph = Math.max(1, Math.round(h * dpr));
    if (cv.width !== pw) cv.width = pw;
    if (cv.height !== ph) cv.height = ph;
    if (ctx.setTransform) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    else if (ctx.scale) ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, w, h);
    var candles = state.chart.candles;
    if (!candles.length) {
      ctx.fillStyle = "#222222";
      ctx.font = '14px ui-monospace, Consolas, "Courier New", monospace';
      ctx.fillText("No chart data", 12, 28);
      return;
    }
    var padL = 8, padR = 78, padT = 12, padB = 26;
    var plotW = Math.max(10, w - padL - padR), plotH = Math.max(10, h - padT - padB);
    var min = candles[0].l, max = candles[0].h;
    for (var i = 1; i < candles.length; i++) {
      if (candles[i].l < min) min = candles[i].l;
      if (candles[i].h > max) max = candles[i].h;
    }
    if (!(max > min)) { max = max + 1; min = min - 1; }
    var pad = (max - min) * 0.08;
    min -= pad; max += pad;
    function xAt(i) {
      return candles.length === 1 ? padL + plotW / 2 : padL + (i / (candles.length - 1)) * plotW;
    }
    function yAt(p) { return padT + (max - p) / (max - min) * plotH; }
    // grid + price labels (right axis)
    ctx.strokeStyle = "#d8d0e8";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#222222";
    ctx.font = '14px ui-monospace, Consolas, "Courier New", monospace';
    ctx.textBaseline = "middle";
    for (var g = 0; g <= 4; g++) {
      var gy = padT + (g / 4) * plotH;
      ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(padL + plotW, gy); ctx.stroke();
      var gv = max - (g / 4) * (max - min);
      ctx.fillText(fmtAxisPrice(gv), padL + plotW + 4, gy);
    }
    // time labels (bottom axis)
    ctx.textBaseline = "top";
    var ticks = Math.min(3, candles.length);
    for (var tk = 0; tk < ticks; tk++) {
      var idx = ticks === 1 ? 0 : Math.round(tk * (candles.length - 1) / (ticks - 1));
      var label = fmtChartTime(candles[idx].t, state.chart.timeframe);
      var lx = xAt(idx);
      var tw = ctx.measureText ? ctx.measureText(label).width : 40;
      if (lx + tw > w - 2) lx = w - tw - 2;
      if (lx < padL) lx = padL;
      ctx.fillText(label, lx, padT + plotH + 6);
    }
    // price line (navy/purple)
    ctx.strokeStyle = "#3b1470";
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (var j = 0; j < candles.length; j++) {
      var x = xAt(j), y = yAt(candles[j].c);
      if (j === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();
    // last price tag
    var last = candles[candles.length - 1];
    var ly = yAt(last.c);
    ctx.strokeStyle = "#8a2be2";
    ctx.setLineDash && ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(padL, ly); ctx.lineTo(padL + plotW, ly); ctx.stroke();
    ctx.setLineDash && ctx.setLineDash([]);
    var tag = fmtAxisPrice(last.c);
    var tagW = ctx.measureText ? ctx.measureText(tag).width + 8 : 56;
    ctx.fillStyle = "#3b1470";
    ctx.fillRect(w - tagW - 2, Math.max(0, Math.min(h - 18, ly - 9)), tagW, 18);
    ctx.fillStyle = "#ffffff";
    ctx.textBaseline = "middle";
    ctx.fillText(tag, w - tagW + 2, Math.max(9, Math.min(h - 9, ly)));
    // crosshair
    var hi = state.chart.hoverIndex;
    if (hi != null && hi >= 0 && hi < candles.length) {
      var hx = xAt(hi);
      var hy = (state.chart.hoverY != null) ? state.chart.hoverY : yAt(candles[hi].c);
      ctx.strokeStyle = "#444444";
      ctx.setLineDash && ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(hx, padT); ctx.lineTo(hx, padT + plotH); ctx.stroke();
      if (hy >= padT && hy <= padT + plotH) {
        ctx.beginPath(); ctx.moveTo(padL, hy); ctx.lineTo(padL + plotW, hy); ctx.stroke();
      }
      ctx.setLineDash && ctx.setLineDash([]);
      ctx.fillStyle = "#3b1470";
      ctx.beginPath(); ctx.arc(hx, yAt(candles[hi].c), 3, 0, Math.PI * 2); ctx.fill();
    }
  }
  function pointerToCandle(clientX, clientY) {
    var cv = $("dex-canvas");
    if (!cv || !cv.getBoundingClientRect || !state.chart.candles.length) return null;
    var r = cv.getBoundingClientRect();
    if (!r || !r.width) return null;
    var w = r.width, h = r.height || 230;
    var padL = 8, padR = 78, padT = 12, padB = 26;
    var plotW = Math.max(10, w - padL - padR), plotH = Math.max(10, h - padT - padB);
    var x = clientX - r.left, y = clientY - r.top;
    var n = state.chart.candles.length;
    var frac = (x - padL) / plotW;
    var idx = n === 1 ? 0 : Math.round(Math.max(0, Math.min(1, frac)) * (n - 1));
    return { idx: idx, y: Math.max(padT, Math.min(padT + plotH, y)) };
  }
  function onChartPointer(clientX, clientY) {
    var hit = pointerToCandle(clientX, clientY);
    if (!hit) return;
    state.chart.hoverIndex = hit.idx;
    state.chart.hoverY = hit.y;
    setReadoutForIndex(hit.idx);
    drawChart();
  }
  function wireChartEvents() {
    var cv = $("dex-canvas");
    if (cv && cv.addEventListener) {
      cv.addEventListener("pointermove", function (e) { onChartPointer(e.clientX, e.clientY); });
      cv.addEventListener("pointerdown", function (e) { onChartPointer(e.clientX, e.clientY); });
      cv.addEventListener("pointerleave", function () {
        state.chart.hoverIndex = null; state.chart.hoverY = null;
        setReadoutForIndex(state.chart.candles.length - 1);
        drawChart();
      });
      cv.addEventListener("touchmove", function (e) {
        if (!e.touches || !e.touches[0]) return;
        onChartPointer(e.touches[0].clientX, e.touches[0].clientY);
        if (e.preventDefault) e.preventDefault();
      }, { passive: false });
    }
    if (typeof window.addEventListener === "function") {
      window.addEventListener("resize", function () { drawChart(); });
    }
    if (typeof ResizeObserver === "function") {
      var wrap = $("dex-chart-wrap");
      if (wrap) {
        try { new ResizeObserver(function () { drawChart(); }).observe(wrap); } catch (e) { /* ignore */ }
      }
    }
  }

  /* ---------- market state machine ---------- */
  function preGenesisReason() {
    if (!CFG.launched) return "Trading opens after genesis + AMM seed. Genesis is Dec 25 2026 12:00 CST (18:00 UTC).";
    if (!genesisOpen()) return "Trading opens after genesis + AMM seed. Genesis is Dec 25 2026 12:00 CST (18:00 UTC).";
    if (isZero(MNST_ADDR) || !isAddr(MNST_ADDR))
      return "Trading opens after genesis + AMM seed — config is not live yet (MNST address missing).";
    if (isZero(AMM_ADDR) || !isAddr(AMM_ADDR))
      return "Trading opens after genesis + AMM seed — config is not live yet (AMM address missing).";
    if (!routerReady())
      return "Trading opens after genesis + AMM seed — config is not live yet (router address missing).";
    return "Trading opens after genesis + AMM seed.";
  }
  function refreshMarket(force) {
    var base = { reserves: null, token0: null, reserveMnst: 0n, reserveWeth: 0n, loaded: true };
    if (!CFG.launched || !genesisOpen() || isZero(MNST_ADDR) || isZero(AMM_ADDR) || !routerReady()) {
      state.market = Object.assign(base, { state: "PRE_GENESIS", reason: preGenesisReason() });
      renderHeader(); renderSwapUI(); renderActivity(); renderPortfolio();
      return Promise.resolve(state.market);
    }
    return Promise.all([getReservesOnPair(), getToken0()]).then(function (r) {
      var res = r[0], t0 = r[1];
      if (res.reserve0 === 0n && res.reserve1 === 0n) {
        state.market = Object.assign(base, {
          state: "AMM_NOT_SEEDED",
          reason: "AMM not seeded yet — liquidity seeds after 111 seats sell. Trading is read-only.",
          token0: t0, reserves: res
        });
        renderHeader(); renderSwapUI(); renderActivity(); renderPortfolio();
        return state.market;
      }
      var mnstL = String(MNST_ADDR).toLowerCase(), wethL = String(WETH).toLowerCase();
      var rMnst = 0n, rWeth = 0n, ok = true;
      if (t0 === mnstL) { rMnst = res.reserve0; rWeth = res.reserve1; }
      else if (t0 === wethL) { rMnst = res.reserve1; rWeth = res.reserve0; }
      else ok = false;
      if (!ok || rMnst === 0n || rWeth === 0n) {
        state.market = Object.assign(base, {
          state: "AMM_NOT_SEEDED",
          reason: "AMM not seeded yet (or pair tokens do not match configured MNST/WETH). Trading is read-only.",
          token0: t0, reserves: res
        });
      } else {
        state.market = Object.assign(base, {
          state: "LIVE", reason: "", token0: t0, reserves: res,
          reserveMnst: rMnst, reserveWeth: rWeth
        });
      }
      renderHeader(); renderSwapUI(); renderActivity(); renderPortfolio();
      return state.market;
    }).catch(function (err) {
      state.market = Object.assign(base, {
        state: "AMM_NOT_SEEDED",
        reason: "AMM not seeded yet (reserve read failed: " + ((err && err.message) || "RPC unreachable") +
          "). Trading is read-only."
      });
      renderHeader(); renderSwapUI(); renderActivity(); renderPortfolio();
      return state.market;
    });
  }

  /* ---------- swap quoting / allowance / button state ---------- */
  function tokenKey(t) { return t.isMnst ? "MNST" : (t.key || t.symbol || t.display); }
  function slippageScaled() {
    var s = state.slippageCustom ? (($("dex-slip-custom") || {}).value || "") : state.slippage;
    s = String(s == null ? "" : s).trim();
    var v = parseUnits(s, 4);
    if (v == null || v < 100n || v > 500000n) return null; // 0.01% .. 50%
    return v;
  }
  function minOutFor(amountOut) {
    var slip = slippageScaled();
    if (slip == null || amountOut == null) return null;
    return amountOut * (1000000n - slip) / 1000000n;
  }
  function allowanceKey(token, account) {
    return String(token.address).toLowerCase() + "|" + String(account || "").toLowerCase() + "|" + String(ROUTER).toLowerCase();
  }
  function quoteKey(tin, amountIn) {
    return tokenKey(tin) + "|" + state.pairIndex + "|" + state.inIsMnst + "|" + amountIn.toString();
  }
  function renderQuoteNote() {
    var el = $("dex-quote-note");
    if (!el) return;
    if (state.market.state === "PRE_GENESIS") {
      el.textContent = "No quote — trading opens after genesis + AMM seed.";
      return;
    }
    if (state.market.state === "AMM_NOT_SEEDED") {
      el.textContent = "No quote — AMM not seeded yet.";
      return;
    }
    if (state.txBusy) { el.textContent = "Working…"; return; }
    if (state.quote && state.quote.loading) { el.textContent = "Getting quote from router…"; return; }
    if (state.quote && state.quote.error) { el.textContent = "Quote unavailable: " + state.quote.error; return; }
    if (state.quote && state.quote.amountOut != null) {
      el.textContent = "Live quote via Uniswap V2 Router getAmountsOut.";
      return;
    }
    el.textContent = state.amountInStr ? "Enter a valid amount to quote." : "Enter an amount to quote.";
  }
  function renderSwapDetails() {
    var q = state.quote;
    var tin = inputToken(), tout = outputToken();
    var outEl = $("dex-amount-out");
    var priceEl = $("dex-price"), minEl = $("dex-min-received"), impEl = $("dex-impact");
    var ready = state.market.state === "LIVE" && q && !q.loading && !q.error && q.amountOut != null;
    if (outEl) outEl.value = ready ? fmtAmount(q.amountOut, tokenDecimals(tout), 8) : "";
    if (!ready) {
      if (priceEl) priceEl.textContent = "—";
      if (minEl) minEl.textContent = "—";
      if (impEl) impEl.textContent = "—";
      return;
    }
    var decIn = tokenDecimals(tin), decOut = tokenDecimals(tout);
    if (priceEl) {
      if (q.amountIn > 0n) {
        var ratio = q.amountOut * (10n ** BigInt(decIn)) * 1000000n /
          (q.amountIn * (10n ** BigInt(decOut)));
        priceEl.textContent = "1 " + tokenDisplay(tin) + " = " + fmtUnits(ratio, 6, 6) + " " + tokenDisplay(tout);
      } else priceEl.textContent = "—";
    }
    var mo = minOutFor(q.amountOut);
    if (minEl) minEl.textContent = mo == null ? "— (check slippage)" : (fmtAmount(mo, decOut, 6) + " " + tokenDisplay(tout));
    if (impEl) impEl.textContent = q.impact == null ? "—" : (q.impact + "% (est.)");
  }
  function currentBalance(t) {
    if (!state.balances) return null;
    var k = tokenKey(t);
    return Object.prototype.hasOwnProperty.call(state.balances, k) ? state.balances[k] : null;
  }
  function swapDecision() {
    var res = { mode: "disabled", label: "Swap", disabled: true, reason: "" };
    if (state.market.state === "PRE_GENESIS") {
      res.mode = "pregenesis"; res.label = "Trading opens after genesis + AMM seed";
      res.reason = state.market.reason || preGenesisReason();
      return res;
    }
    if (state.market.state === "AMM_NOT_SEEDED") {
      res.mode = "amm"; res.label = "AMM not seeded yet";
      res.reason = state.market.reason || "AMM not seeded yet — read-only until liquidity seeds.";
      return res;
    }
    if (!state.wallet.account) {
      res.mode = "connect"; res.label = "Connect wallet"; res.disabled = false;
      res.reason = "Connect a wallet to trade. Read-only browsing works without one.";
      return res;
    }
    if (isWrongChain()) {
      res.mode = "wrongchain"; res.label = "Wrong network";
      res.reason = "Wrong network — switch your wallet to " + CFG.chainName + " (chain " + CFG.chainId + "). Swaps are blocked.";
      return res;
    }
    if (state.txBusy) {
      res.mode = "busy"; res.label = "Working…"; res.reason = "Transaction in progress…";
      return res;
    }
    var tin = inputToken(), tout = outputToken();
    var amountIn = parseUnits(state.amountInStr, tokenDecimals(tin));
    if (!state.amountInStr || amountIn == null || amountIn <= 0n) {
      res.mode = "enter"; res.label = "Enter an amount"; res.reason = "Enter an amount to quote.";
      return res;
    }
    if (slippageScaled() == null) {
      res.mode = "slippage"; res.label = "Check slippage"; res.reason = "Slippage must be between 0.01% and 50%.";
      return res;
    }
    var bal = currentBalance(tin);
    if (bal != null && amountIn > bal) {
      res.mode = "insufficient"; res.label = "Insufficient balance";
      res.reason = "Insufficient " + tokenDisplay(tin) + " balance.";
      return res;
    }
    var q = state.quote;
    if (!q || q.loading) { res.mode = "quoted"; res.label = "Getting quote…"; res.reason = "Waiting for router quote…"; return res; }
    if (q.error) { res.mode = "quoteerr"; res.label = "Quote unavailable"; res.reason = q.error; return res; }
    if (q.amountOut == null || q.key !== quoteKey(tin, amountIn)) {
      res.mode = "quoted"; res.label = "Getting quote…"; res.reason = "Waiting for router quote…";
      return res;
    }
    if (!tout || !tin) { res.mode = "quoteerr"; res.label = "Unavailable"; res.reason = "Pair unavailable."; return res; }
    if (tin.native) {
      res.mode = "swap"; res.label = "Swap"; res.disabled = false;
      res.reason = "ETH-in needs no approval. Route executes on the canonical router in config.";
      return res;
    }
    var ak = allowanceKey(tin, state.wallet.account);
    if (state.allowanceKey !== ak || state.allowance == null) {
      res.mode = "allowance"; res.label = "Checking allowance…"; res.reason = "Checking exact-amount allowance to the router…";
      return res;
    }
    if (state.allowance < amountIn) {
      res.mode = "approve"; res.label = "Approve exact amount"; res.disabled = false;
      res.reason = "Step 1 of 2: approve exactly " + fmtAmount(amountIn, tokenDecimals(tin), 8) + " " +
        tokenDisplay(tin) + " to the router, then swap.";
      return res;
    }
    res.mode = "swap"; res.label = "Swap"; res.disabled = false;
    res.reason = "Allowance sufficient (exact amount to router only).";
    return res;
  }
  function renderSwapUI() {
    renderSwapStatic();
    var d = swapDecision();
    var tin = inputToken(), tout = outputToken();
    var balEl = $("dex-balance-in");
    if (balEl) {
      var bal = currentBalance(tin);
      var canBal = state.market.state === "LIVE" && state.wallet.account;
      balEl.textContent = "Balance: " + (!canBal ? "—" : (bal == null ? "…" : fmtAmount(bal, tokenDecimals(tin), 6) + " " + tokenDisplay(tin)));
    }
    var pctBtns = document.querySelectorAll(".dex-pct-btn");
    for (var i = 0; i < pctBtns.length; i++) {
      pctBtns[i].disabled = !(state.market.state === "LIVE" && state.wallet.account && !isWrongChain() && currentBalance(tin) != null);
    }
    var slipOk = slippageScaled() != null;
    var slipNote = $("dex-slip-note");
    if (slipNote) {
      slipNote.textContent = slipOk ? "Allowed: 0.01–50%." : "Slippage must be between 0.01% and 50%.";
      slipNote.className = "dex-slip-note" + (slipOk ? "" : " dex-slip-bad");
    }
    renderQuoteNote();
    renderSwapDetails();
    var btn = $("dex-swap-btn");
    if (btn) { btn.textContent = d.label; btn.disabled = !!d.disabled; }
    var reasonEl = $("dex-swap-reason");
    if (reasonEl) {
      reasonEl.textContent = d.reason || "";
      reasonEl.hidden = !d.reason;
      reasonEl.className = "dex-swap-reason" +
        (d.mode === "pregenesis" || d.mode === "amm" || d.mode === "wrongchain" || d.mode === "insufficient" || d.mode === "quoteerr" ? " dex-swap-reason-warn" : "");
    }
    // approval note (exact amount + router) only when approval is the next step
    var an = $("dex-approval-note");
    if (an) {
      if (d.mode === "approve" && d.mode !== "pregenesis") {
        var amt = parseUnits(state.amountInStr, tokenDecimals(tin));
        an.hidden = false;
        an.textContent = "Approval needed: exact " + (amt == null ? "?" : fmtAmount(amt, tokenDecimals(tin), 8)) + " " +
          tokenDisplay(tin) + " to Uniswap V2 Router " + ROUTER + ". Exact amount only — never unlimited, never a signature or permit.";
      } else {
        an.hidden = true;
        an.textContent = "";
      }
    }
  }
  function debounceQuote() {
    clearTimeout(state.quoteTimer);
    var seq = state.quoteSeq;
    state.quoteTimer = setTimeout(function () {
      if (seq === state.quoteSeq) fetchQuote(seq);
    }, 250);
  }
  function resetQuote() {
    state.quoteSeq++;
    clearTimeout(state.quoteTimer);
    state.quote = null;
    state.allowance = null;
    state.allowanceKey = "";
  }
  function onAmountInput() {
    var inp = $("dex-amount-in");
    state.amountInStr = inp ? String(inp.value || "") : "";
    resetQuote();
    var tin = inputToken();
    var amountIn = parseUnits(state.amountInStr, tokenDecimals(tin));
    renderSwapUI();
    if (state.market.state === "LIVE" && amountIn != null && amountIn > 0n && slippageScaled() != null) {
      var seq = state.quoteSeq;
      state.quote = { loading: true, key: quoteKey(tin, amountIn) };
      renderSwapUI();
      debounceQuote();
    }
  }
  function fetchQuote(seq) {
    if (seq !== state.quoteSeq) return;
    var tin = inputToken(), tout = outputToken();
    var amountIn = parseUnits(state.amountInStr, tokenDecimals(tin));
    if (amountIn == null || amountIn <= 0n) return;
    var key = quoteKey(tin, amountIn);
    state.quote = { loading: true, key: key };
    renderSwapUI();
    var path = buildPath();
    if (!routerReady() || path.length < 2 || path.some(function (a) { return !isAddr(a) || isZero(a); })) {
      state.quote = { error: "router/path not configured", key: key };
      renderSwapUI();
      return;
    }
    var quoteP = ethCall(ROUTER, encodeGetAmountsOut(amountIn, path)).then(decodeAmountsOut);
    // price impact estimate: compare router output with spot (reserves for
    // direct MNST/WETH; tiny-amount router probe for multi-hop routes).
    var impactP;
    if (path.length === 2 && state.market.reserves && state.market.token0) {
      var t0 = state.market.token0;
      var rIn = 0n, rOut = 0n;
      var inL = path[0].toLowerCase(), outL = path[1].toLowerCase();
      if (t0 === inL) { rIn = state.market.reserves.reserve0; rOut = state.market.reserves.reserve1; }
      else if (t0 === outL) { rIn = state.market.reserves.reserve1; rOut = state.market.reserves.reserve0; }
      if (rIn > 0n && rOut > 0n) {
        var spotOut = amountIn * rOut * 997n / (rIn * 1000n);
        impactP = quoteP.then(function (amounts) {
          var out = amounts[amounts.length - 1];
          if (spotOut <= 0n || out >= spotOut) return "0.00";
          var pctHundredths = (spotOut - out) * 10000n / spotOut;
          return fmtUnits(pctHundredths, 2, 2);
        });
      }
    }
    if (!impactP) {
      var probeIn = amountIn / 100000n;
      if (probeIn >= 1n) {
        impactP = ethCall(ROUTER, encodeGetAmountsOut(probeIn, path)).then(function (hex) {
          return decodeAmountsOut(hex);
        }).then(function (probeAmounts) {
          return quoteP.then(function (amounts) {
            var out = amounts[amounts.length - 1];
            var probeOut = probeAmounts[probeAmounts.length - 1];
            if (probeOut <= 0n) return null;
            var spotScaled = probeOut * amountIn / probeIn;
            if (spotScaled <= 0n || out >= spotScaled) return "0.00";
            var pctHundredths = (spotScaled - out) * 10000n / spotScaled;
            return fmtUnits(pctHundredths, 2, 2);
          });
        }).catch(function () { return null; });
      }
    }
    var acct = state.wallet.account;
    var balP = acct ? readBalance(tin, acct).catch(function () { return null; }) : Promise.resolve(null);
    var allowP = (acct && !tin.native)
      ? readAllowance(tin, acct).catch(function () { return null; })
      : Promise.resolve(null);
    Promise.all([quoteP, impactP || Promise.resolve(null), balP, allowP]).then(function (r) {
      if (seq !== state.quoteSeq) return;
      var amounts = r[0], impact = r[1], bal = r[2], allow = r[3];
      var out = amounts[amounts.length - 1];
      state.quote = {
        key: key, amountIn: amountIn, amounts: amounts, amountOut: out,
        impact: impact, path: path, loading: false, error: ""
      };
      if (acct) {
        if (!state.balances) state.balances = {};
        state.balances[tokenKey(tin)] = bal;
        if (!tin.native) {
          state.allowance = allow;
          state.allowanceKey = allowanceKey(tin, acct);
        } else { state.allowance = null; state.allowanceKey = ""; }
      } else {
        state.allowance = null; state.allowanceKey = "";
      }
      renderSwapUI();
    }).catch(function (err) {
      if (seq !== state.quoteSeq) return;
      state.quote = { key: key, error: errText(err), loading: false };
      renderSwapUI();
    });
  }

  /* ---------- transaction helpers ---------- */
  function pickRevertData(err) {
    if (!err) return null;
    var cands = [];
    if (typeof err.data === "string") cands.push(err.data);
    if (err.data && typeof err.data.data === "string") cands.push(err.data.data);
    if (err.error && typeof err.error.data === "string") cands.push(err.error.data);
    if (err.error && err.error.data && typeof err.error.data.data === "string") cands.push(err.error.data.data);
    if (err.rpcError && err.rpcError.data) {
      if (typeof err.rpcError.data === "string") cands.push(err.rpcError.data);
      else if (typeof err.rpcError.data.data === "string") cands.push(err.rpcError.data.data);
    }
    for (var i = 0; i < cands.length; i++) {
      if (/^0x08c379a0/i.test(cands[i])) return cands[i];
    }
    return null;
  }
  function errText(err) {
    if (!err) return "unknown error";
    if (err.code === 4001 || /reject|denied|cancel/i.test(err.message || ""))
      return "Rejected in wallet — nothing was sent.";
    var data = pickRevertData(err);
    if (data) {
      try {
        var len = parseInt(data.slice(74, 138), 16);
        var hex = data.slice(138, 138 + len * 2), out = "";
        for (var i = 0; i < hex.length; i += 2) out += String.fromCharCode(parseInt(hex.substr(i, 2), 16));
        if (out) return "Contract reverted: " + out;
      } catch (e) { /* fall through */ }
    }
    return (err.message || String(err));
  }
  function setTxStatus(text, isError, hash) {
    var el = $("dex-tx-status");
    if (!el) return;
    if (!text && !hash) { el.hidden = true; el.innerHTML = ""; return; }
    el.hidden = false;
    el.className = "dex-tx-status" + (isError ? " dex-tx-error" : "");
    var link = "";
    if (hash && /^0x[0-9a-fA-F]{64}$/.test(hash)) {
      link = ' <a target="_blank" rel="noopener" href="' + ETHERSCAN_TX + esc(hash) + '">' + esc(shortAddr(hash)) + " ↗</a>";
    } else if (hash) {
      link = " " + esc(hash);
    }
    el.innerHTML = esc(text || "") + link;
  }
  function ethSend(tx) {
    if (!window.ethereum || typeof window.ethereum.request !== "function")
      return Promise.reject(new Error("No wallet detected in this browser."));
    return window.ethereum.request({ method: "eth_sendTransaction", params: [tx] });
  }
  function pollReceipt(hash, kind, tries) {
    if (typeof setTimeout !== "function") return;
    setTimeout(function () {
      var p = (window.ethereum && typeof window.ethereum.request === "function")
        ? window.ethereum.request({ method: "eth_getTransactionReceipt", params: [hash] })
          .catch(function () { return rpcCall("eth_getTransactionReceipt", [hash]); })
        : rpcCall("eth_getTransactionReceipt", [hash]);
      p.then(function (rcpt) {
        if (!rcpt) {
          if (tries >= 30) {
            state.txBusy = false;
            setTxStatus("Still pending after ~75s — check the transaction on Etherscan.", false, hash);
            renderSwapUI();
            return;
          }
          pollReceipt(hash, kind, tries + 1);
          return;
        }
        var ok = rcpt.status === "0x1" || rcpt.status === 1;
        state.txBusy = false;
        if (!ok) {
          setTxStatus("Transaction reverted on-chain — gas was spent, nothing was swapped.", true, hash);
          renderSwapUI();
          refreshPortfolio();
          return;
        }
        if (kind === "approve") {
          setTxStatus("Approval confirmed: exact amount to router only. You can swap now.", false, hash);
          var tin = inputToken();
          if (state.wallet.account && !tin.native) {
            readAllowance(tin, state.wallet.account).then(function (a) {
              state.allowance = a;
              state.allowanceKey = allowanceKey(tin, state.wallet.account);
              renderSwapUI();
            }).catch(function () { renderSwapUI(); });
          } else renderSwapUI();
          refreshPortfolio();
        } else {
          setTxStatus("Swap confirmed.", false, hash);
          state.quote = null;
          resetQuote();
          var inp = $("dex-amount-in");
          if (inp) inp.value = "";
          state.amountInStr = "";
          renderSwapUI();
          refreshPortfolio(true);
          refreshMarket().then(function () {
            if (state.market.state === "LIVE") loadActivity();
            if (state.market.state === "LIVE" && state.amountInStr) onAmountInput();
          });
        }
      }).catch(function () {
        if (tries >= 30) {
          state.txBusy = false;
          setTxStatus("Sent, but no RPC could confirm the receipt. Check Etherscan.", false, hash);
          renderSwapUI();
          return;
        }
        pollReceipt(hash, kind, tries + 1);
      });
    }, 2500);
  }
  function sendAndTrack(tx, kind) {
    state.txBusy = true;
    renderSwapUI();
    setTxStatus("Waiting for wallet confirmation…", false);
    return ethSend(tx).then(function (hash) {
      setTxStatus(kind === "approve" ? "Approval sent. Waiting for it to be mined…" : "Swap sent. Waiting for it to be mined…", false, hash);
      pollReceipt(hash, kind, 0);
    }).catch(function (err) {
      state.txBusy = false;
      setTxStatus(errText(err), true);
      renderSwapUI();
    });
  }
  function freshReserves() {
    return Promise.all([getReservesOnPair(), getToken0()]).then(function (r) {
      var res = r[0], t0 = r[1];
      if (res.reserve0 === 0n || res.reserve1 === 0n) throw new Error("AMM not seeded yet — liquidity is zero.");
      var mnstL = String(MNST_ADDR).toLowerCase(), wethL = String(WETH).toLowerCase();
      if (t0 === mnstL && res.reserve1 > 0n) return { reserveMnst: res.reserve0, reserveWeth: res.reserve1 };
      if (t0 === wethL && res.reserve0 > 0n) return { reserveMnst: res.reserve1, reserveWeth: res.reserve0 };
      throw new Error("AMM pair does not match configured MNST/WETH.");
    });
  }
  function freshAccountAndChain() {
    if (!window.ethereum || typeof window.ethereum.request !== "function")
      return Promise.reject(new Error("No wallet detected in this browser."));
    return Promise.all([
      window.ethereum.request({ method: "eth_accounts" }),
      window.ethereum.request({ method: "eth_chainId" })
    ]).then(function (r) {
      var acct = (r[0] && r[0][0]) || null;
      state.wallet.account = acct;
      state.wallet.chainId = r[1] != null ? r[1] : null;
      if (!acct) throw new Error("Wallet not connected — tap Connect wallet first.");
      if (walletChainNum(state.wallet.chainId) !== CFG.chainId)
        throw new Error("Wrong network — switch your wallet to " + CFG.chainName + " (chain " + CFG.chainId + ").");
      return state.wallet;
    });
  }
  function recheckLiveConfig() {
    if (!CFG.launched || !genesisOpen() || isZero(MNST_ADDR) || isZero(AMM_ADDR) || !routerReady())
      throw new Error("Trading opens after genesis + AMM seed.");
  }
  function onSwapClick() {
    var d = swapDecision();
    if (d.mode === "connect") {
      var cb = $("connect-btn");
      if (cb) cb.click();
      return;
    }
    if (d.disabled || (d.mode !== "approve" && d.mode !== "swap")) return;
    if (state.txBusy) return;
    var wantKind = d.mode === "approve" ? "approve" : "swap";
    var tin = inputToken(), tout = outputToken();
    var amountIn = parseUnits(state.amountInStr, tokenDecimals(tin));
    if (amountIn == null || amountIn <= 0n) { renderSwapUI(); return; }
    state.txBusy = true;
    renderSwapUI();
    setTxStatus("Re-checking config, wallet, chain, reserves and quote…", false);
    Promise.resolve().then(function () {
      recheckLiveConfig();
      return freshAccountAndChain();
    }).then(function () {
      return freshReserves();
    }).then(function () {
      var acct = state.wallet.account;
      var path = buildPath();
      if (!isAddr(acct) || path.length < 2 || path.some(function (a) { return !isAddr(a) || isZero(a); }))
        throw new Error("Router path or account is not valid.");
      return Promise.all([
        ethCall(ROUTER, encodeGetAmountsOut(amountIn, path)).then(decodeAmountsOut),
        readBalance(tin, acct),
        tin.native ? Promise.resolve(null) : readAllowance(tin, acct)
      ]).then(function (r) {
        var amounts = r[0], bal = r[1], allow = r[2];
        if (!state.balances) state.balances = {};
        state.balances[tokenKey(tin)] = bal;
        if (bal == null || amountIn > bal)
          throw new Error("Insufficient " + tokenDisplay(tin) + " balance.");
        if (wantKind === "approve") {
          if (tin.native) throw new Error("ETH-in needs no approval.");
          state.allowance = allow;
          state.allowanceKey = allowanceKey(tin, acct);
          if (allow != null && allow >= amountIn) {
            state.txBusy = false;
            setTxStatus("Allowance is already sufficient — no approval needed. Tap Swap.", false);
            renderSwapUI();
            return null;
          }
          var approveData = encodeApprove(ROUTER, amountIn);
          return sendAndTrack({
            from: acct, to: tin.address, data: approveData,
            chainId: "0x" + CFG.chainId.toString(16)
          }, "approve");
        }
        // swap path
        if (!tin.native) {
          if (allow == null || allow < amountIn) {
            state.allowance = allow;
            state.allowanceKey = allowanceKey(tin, acct);
            throw new Error("Allowance is short — approve the exact amount first.");
          }
        }
        var outAmount = amounts[amounts.length - 1];
        var minOut = minOutFor(outAmount);
        if (minOut == null) throw new Error("Slippage must be between 0.01% and 50%.");
        var deadline = BigInt(Math.floor(Date.now() / 1000) + 20 * 60);
        var txTo = ROUTER, data, valueWei = 0n;
        if (tin.native) {
          data = encodeSwapETHForTokens(minOut, path, acct, deadline);
          valueWei = amountIn;
        } else if (tout.native) {
          data = encodeSwapTokensForETH(amountIn, minOut, path, acct, deadline);
        } else {
          data = encodeSwapTokensForTokens(amountIn, minOut, path, acct, deadline);
        }
        var tx = { from: acct, to: txTo, data: data, chainId: "0x" + CFG.chainId.toString(16) };
        if (valueWei > 0n) tx.value = "0x" + valueWei.toString(16);
        return sendAndTrack(tx, "swap");
      });
    }).catch(function (err) {
      state.txBusy = false;
      setTxStatus(errText(err), true);
      renderSwapUI();
    });
  }

  /* ---------- portfolio ---------- */
  function portfolioTokens() {
    return [MNST_TOKEN].concat(QUOTES.map(quoteToken));
  }
  function wirePortfolioButtons() {
    var rows = document.querySelectorAll(".dex-pf-row");
    Array.prototype.forEach.call(rows, function (row) {
      row.addEventListener("click", function () {
        var kind = row.getAttribute("data-pf-i");
        if (kind === "mnst") {
          var note = $("dex-portfolio-note");
          if (note) note.textContent = "MNST is one side of every pair — pick a quote pair button above.";
          return;
        }
        var idx = parseInt(kind, 10);
        if (isFinite(idx) && idx >= 0 && idx < QUOTES.length) selectPair(idx);
      });
    });
    var cb = $("dex-portfolio-connect");
    if (cb) cb.addEventListener("click", function () {
      var b = $("connect-btn");
      if (b) b.click();
    });
  }
  function renderPortfolio() {
    var box = $("dex-portfolio");
    var note = $("dex-portfolio-note");
    var totalEl = $("dex-portfolio-total");
    if (!box) return;
    if (!state.wallet.account) {
      if (note) note.textContent = "Read-only browsing works without a wallet.";
      box.innerHTML = '<div class="dex-empty">No wallet connected. Connect a wallet to see MNST and quote balances.</div>' +
        '<button type="button" class="win95-btn dex-connect-btn" id="dex-portfolio-connect">Connect wallet</button>';
      if (totalEl) totalEl.textContent = "";
      wirePortfolioButtons();
      return;
    }
    if (note) {
      if (isWrongChain()) {
        var cid = state.wallet.chainId;
        note.textContent = "Wallet chain " + (cid == null ? "unknown" : "(" + cid + ")") +
          " is not " + CFG.chainName + " (chain " + CFG.chainId + "). Balances below are read from Ethereum Mainnet via RPC; swaps are blocked.";
        note.className = "dex-portfolio-note dex-warn";
      } else {
        note.textContent = "Balances read from Ethereum Mainnet via RPC.";
        note.className = "dex-portfolio-note";
      }
    }
    var balances = state.balances;
    if (!balances) {
      box.innerHTML = '<div class="dex-empty">Loading balances from RPC…</div>';
      if (totalEl) totalEl.textContent = "";
      return;
    }
    var rows = [], totalScaled = 0n, anyPriced = false;
    var toks = portfolioTokens();
    for (var i = 0; i < toks.length; i++) {
      var t = toks[i];
      var key = tokenKey(t);
      var rawBal = balances[key];
      var balTxt = "unavailable";
      var balBig = null;
      if (t.isMnst && state.market.state !== "LIVE") balTxt = "not deployed";
      else if (rawBal === "notdeployed") balTxt = "not deployed";
      else if (rawBal == null) balTxt = "unavailable";
      else { balBig = rawBal; balTxt = fmtAmount(rawBal, tokenDecimals(t), 6) + " " + tokenDisplay(t); }
      var valTxt = "—", valScaled = null;
      if (balBig != null && !(t.isMnst && state.market.state !== "LIVE")) {
        var ps = priceForToken(t);
        if (ps != null) {
          valScaled = balBig * ps / (10n ** BigInt(tokenDecimals(t)));
          totalScaled += valScaled;
          anyPriced = true;
          valTxt = fmtUsdScaled(valScaled);
        }
      }
      rows.push({ t: t, key: key, idx: t.isMnst ? "mnst" : String(i - 1), balTxt: balTxt, valTxt: valTxt, valScaled: valScaled });
    }
    var html = "";
    for (var j = 0; j < rows.length; j++) {
      var row = rows[j];
      var pctTxt = "—", barW = "0%";
      if (row.valScaled != null && totalScaled > 0n) {
        var bp = row.valScaled * 10000n / totalScaled;
        pctTxt = fmtUnits(bp, 2, 2) + "%";
        barW = (Number(bp) / 100).toFixed(2) + "%";
      }
      html += '<button type="button" class="win95-btn dex-pf-row" data-pf-i="' + esc(row.idx) + '">' +
        '<span class="dex-pf-sym">' + esc(tokenDisplay(row.t)) + '</span>' +
        '<span class="dex-pf-bal dex-num">' + esc(row.balTxt) + '</span>' +
        '<span class="dex-pf-usd dex-num">' + esc(row.valTxt) + '</span>' +
        '<span class="dex-alloc"><span class="dex-alloc-fill" style="width:' + esc(barW) + '"></span></span>' +
        '<span class="dex-pf-pct dex-num">' + esc(pctTxt) + '</span>' +
        '</button>';
    }
    box.innerHTML = html;
    if (totalEl) {
      if (anyPriced) {
        totalEl.textContent = "Total USD: " + fmtUsdScaled(totalScaled);
        if (state.market.state !== "LIVE")
          totalEl.textContent += " (excludes MNST — not deployed yet)";
      } else {
        totalEl.textContent = "Total USD: —";
      }
    }
    wirePortfolioButtons();
  }
  function refreshPortfolio(force) {
    if (!state.wallet.account) {
      state.balances = null;
      renderPortfolio();
      return Promise.resolve();
    }
    var seq = (state.portfolioSeq = (state.portfolioSeq || 0) + 1);
    var acct = state.wallet.account;
    renderPortfolio();
    var toks = portfolioTokens();
    var jobs = toks.map(function (t) {
      if (t.isMnst && state.market.state !== "LIVE") return Promise.resolve("notdeployed");
      if (!isAddr(t.address) || (isZero(t.address) && !t.native)) return Promise.resolve(null);
      return readBalance(t, acct).catch(function () { return null; });
    });
    var priceP = fetchPrices(force).catch(function () { return null; });
    return Promise.all([Promise.all(jobs), priceP]).then(function (r) {
      if (seq !== state.portfolioSeq) return;
      if (acct !== state.wallet.account) return;
      var map = {};
      for (var i = 0; i < toks.length; i++) map[tokenKey(toks[i])] = r[0][i];
      state.balances = map;
      renderPortfolio();
      renderSwapUI();
    });
  }

  /* ---------- activity ---------- */
  function fmtAgo(secs) {
    if (secs < 60) return "~" + Math.max(1, Math.round(secs)) + "s ago";
    if (secs < 3600) return "~" + Math.round(secs / 60) + "m ago";
    if (secs < 86400) return "~" + Math.round(secs / 3600) + "h ago";
    return "~" + Math.round(secs / 86400) + "d ago";
  }
  function renderActivity() {
    var el = $("dex-activity");
    if (!el) return;
    if (state.market.state === "PRE_GENESIS") {
      el.innerHTML = "No trades yet — the AMM seeds after 111 seats sell. Anything trading before Dec 25 2026 is fake.";
      return;
    }
    if (state.market.state === "AMM_NOT_SEEDED") {
      el.innerHTML = "No trades yet — AMM not seeded yet. Liquidity seeds after 111 seats sell.";
      return;
    }
    var a = state.activity;
    if (!a || a.loading) { el.innerHTML = "Loading recent swaps from RPC…"; return; }
    if (a.error) { el.innerHTML = '<span class="dex-warn">' + esc(a.error) + "</span>"; return; }
    if (!a.html) { el.innerHTML = "No swaps in the last ~5,000 blocks."; return; }
    el.innerHTML = a.html;
  }
  function loadActivity() {
    if (state.market.state !== "LIVE" || isZero(AMM_ADDR)) return;
    var seq = ++state.activitySeq;
    state.activity = { loading: true };
    renderActivity();
    var headP = rpcCall("eth_blockNumber", []).then(function (h) { return parseInt(h, 16); });
    headP.then(function (head) {
      if (!isFinite(head) || head < 0) throw new Error("could not read block number");
      function query(n) {
        var fromBlock = Math.max(0, head - n + 1);
        return rpcCall("eth_getLogs", [{
          address: AMM_ADDR,
          fromBlock: "0x" + fromBlock.toString(16),
          toBlock: "0x" + head.toString(16),
          topics: [SWAP_TOPIC]
        }]).then(function (logs) { return { logs: logs || [], span: n, head: head }; });
      }
      return query(5000).catch(function () { return query(1000); });
    }).then(function (res) {
      if (seq !== state.activitySeq) return;
      var logs = Array.isArray(res.logs) ? res.logs.slice() : [];
      logs.reverse();
      logs = logs.slice(0, 8);
      if (!logs.length) { state.activity = { loading: false, html: "" }; renderActivity(); return; }
      var mnstIsToken0 = state.market.token0 === String(MNST_ADDR).toLowerCase();
      var html = "";
      for (var i = 0; i < logs.length; i++) {
        var lg = logs[i] || {};
        var w = hexWords(lg.data || "0x");
        if (w.length < 4) continue;
        var a0In = w[0], a1In = w[1], a0Out = w[2], a1Out = w[3];
        var mnstIn = mnstIsToken0 ? a0In : a1In;
        var mnstOut = mnstIsToken0 ? a0Out : a1Out;
        var wethIn = mnstIsToken0 ? a1In : a0In;
        var wethOut = mnstIsToken0 ? a1Out : a0Out;
        var line;
        if (mnstIn > 0n) line = fmtAmount(mnstIn, 18, 4) + " MNST → " + fmtAmount(wethOut, 18, 5) + " WETH";
        else if (mnstOut > 0n) line = fmtAmount(wethIn, 18, 5) + " WETH → " + fmtAmount(mnstOut, 18, 4) + " MNST";
        else continue;
        var bn = parseInt(lg.blockNumber || "0x0", 16);
        var ago = isFinite(bn) ? fmtAgo(Math.max(0, res.head - bn) * 12) : "";
        var txh = lg.transactionHash;
        var link = (txh && /^0x[0-9a-fA-F]{64}$/.test(txh))
          ? ' <a target="_blank" rel="noopener" href="' + ETHERSCAN_TX + esc(txh) + '">tx ' + esc(shortAddr(txh)) + " ↗</a>"
          : "";
        html += '<div class="dex-act-row"><span class="dex-num">' + esc(line) + '</span>' +
          '<span class="dex-act-meta">' + esc(ago) + " (approx)" + link + "</span></div>";
      }
      state.activity = { loading: false, html: html };
      renderActivity();
    }).catch(function (err) {
      if (seq !== state.activitySeq) return;
      state.activity = {
        loading: false,
        error: "Recent swaps unavailable from RPC: " + errText(err) + " (no fabricated rows)."
      };
      renderActivity();
    });
  }

  /* ---------- interactions ---------- */
  function selectPair(idx) {
    if (!(idx >= 0 && idx < QUOTES.length)) return;
    var changed = idx !== state.pairIndex;
    state.pairIndex = idx;
    resetQuote();
    state.amountInStr = "";
    var inp = $("dex-amount-in");
    if (inp) inp.value = "";
    if (changed) state.chart.key = "";
    renderHeader();
    renderSwapUI();
    renderPortfolio();
    renderActivity();
    fetchPrices(false).then(function () { renderHeader(); renderPortfolio(); }).catch(function () {});
    if (state.market.state === "LIVE") refreshQuotePoolMeta(false);
    if (dexVisible() && state.market && state.market.loaded) ensureChartLoaded();
  }
  function flipDirection() {
    state.inIsMnst = !state.inIsMnst;
    resetQuote();
    state.amountInStr = "";
    var inp = $("dex-amount-in");
    if (inp) inp.value = "";
    renderSwapUI();
  }
  function setSlippagePreset(v) {
    state.slippage = v;
    state.slippageCustom = false;
    var c = $("dex-slip-custom");
    if (c) c.value = "";
    renderSwapUI();
  }
  function onCustomSlippage() {
    var c = $("dex-slip-custom");
    state.slippageCustom = true;
    state.slippage = c ? String(c.value || "") : "";
    renderSwapUI();
  }
  function onPercentClick(pct) {
    var tin = inputToken();
    var bal = currentBalance(tin);
    if (bal == null || bal <= 0n) return;
    var amt = bal * BigInt(pct) / 100n;
    var s = fmtUnits(amt, tokenDecimals(tin), tokenDecimals(tin));
    var inp = $("dex-amount-in");
    if (inp) inp.value = s;
    state.amountInStr = s;
    onAmountInput();
  }
  function manualRefresh() {
    fetchPrices(true).then(function () { renderHeader(); renderPortfolio(); renderSwapUI(); }).catch(function () {
      renderHeader(); renderPortfolio();
    });
    refreshQuotePoolMeta(true);
    refreshMarket().then(function () {
      if (state.wallet.account) refreshPortfolio();
      if (state.market.state === "LIVE") {
        loadActivity();
        if (state.amountInStr) onAmountInput();
      }
      ensureChartLoaded();
    });
  }
  function dexVisible() {
    var w = $("win-dex");
    return !!(w && !w.hidden);
  }
  function renderAll() {
    renderHeader();
    renderSwapUI();
    renderPortfolio();
    renderActivity();
  }

  /* ---------- wallet reactivity + init ---------- */
  function readWalletFromAPI() {
    if (API && typeof API.getAccount === "function") state.wallet.account = API.getAccount() || null;
    if (API && typeof API.getChainId === "function") state.wallet.chainId = API.getChainId();
  }
  function onWalletChange(ev) {
    var prevAccount = state.wallet.account;
    var detail = ev && ev.detail;
    readWalletFromAPI();
    if (!API || typeof API.getAccount !== "function") {
      if (detail) {
        state.wallet.account = detail.account || null;
        state.wallet.chainId = detail.chainId != null ? detail.chainId : null;
      }
    }
    if (prevAccount !== state.wallet.account) {
      state.balances = null;
      state.portfolioSeq = (state.portfolioSeq || 0) + 1;
    }
    resetQuote();
    if (state.wallet.account) refreshPortfolio();
    else { state.balances = null; renderPortfolio(); }
    renderSwapUI();
    if (state.market.state === "LIVE" && state.amountInStr) onAmountInput();
  }
  function onDexOpen() {
    fetchPrices(false).then(function () { renderHeader(); renderPortfolio(); }).catch(function () {});
    refreshMarket().then(function () {
      if (state.wallet.account) refreshPortfolio();
      if (state.market.state === "LIVE") {
        refreshQuotePoolMeta(false);
        loadActivity();
        if (state.amountInStr) onAmountInput();
      }
      ensureChartLoaded();
    });
  }
  function wireUI() {
    fill.innerHTML = skeletonHtml();
    Array.prototype.forEach.call(document.querySelectorAll(".dex-pair-btn"), function (btn, i) {
      btn.addEventListener("click", function () { selectPair(i); });
    });
    var flip = $("dex-flip-btn");
    if (flip) flip.addEventListener("click", flipDirection);
    var amt = $("dex-amount-in");
    if (amt) amt.addEventListener("input", onAmountInput);
    Array.prototype.forEach.call(document.querySelectorAll(".dex-pct-btn"), function (btn) {
      btn.addEventListener("click", function () { onPercentClick(parseInt(btn.getAttribute("data-pct"), 10)); });
    });
    Array.prototype.forEach.call(document.querySelectorAll(".dex-slip-btn"), function (btn) {
      btn.addEventListener("click", function () { setSlippagePreset(btn.getAttribute("data-slip")); });
    });
    var sc = $("dex-slip-custom");
    if (sc) sc.addEventListener("input", onCustomSlippage);
    var swapBtn = $("dex-swap-btn");
    if (swapBtn) swapBtn.addEventListener("click", onSwapClick);
    Array.prototype.forEach.call(document.querySelectorAll(".dex-tf-btn"), function (btn) {
      btn.addEventListener("click", function () {
        state.chart.timeframe = btn.getAttribute("data-tf") || "1H";
        state.chart.key = "";
        renderSwapStatic();
        if (dexVisible()) loadChart();
      });
    });
    var rf = $("dex-refresh-btn");
    if (rf) rf.addEventListener("click", manualRefresh);
    wireChartEvents();
    var win = $("win-dex");
    if (typeof window.addEventListener === "function") {
      window.addEventListener("modelnet-wallet", onWalletChange);
    }
    if (win && typeof MutationObserver === "function") {
      try {
        new MutationObserver(function () {
          if (!win.hidden) onDexOpen();
        }).observe(win, { attributes: true, attributeFilter: ["hidden"] });
      } catch (e) { /* observer optional */ }
    }
    if (win && !win.hidden) onDexOpen();
  }

  readWalletFromAPI();
  wireUI();
  renderAll();
})();
