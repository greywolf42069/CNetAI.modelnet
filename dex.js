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
  var DEXSCREENER_TOKENS = "https://api.dexscreener.com/latest/dex/tokens/";
  var ETHERSCAN_TX = "https://etherscan.io/tx/";
  var PRICE_DP = 12;
  var PRICE_TTL_MS = 60000;
  var PRICE_FORCE_MIN_MS = 15000;
  var PRICE_FAIL_TTL_MS = 15000;      // total-failure backoff: recovery is never blocked a full TTL
  var RETRY_DELAYS_MS = [3000, 8000];
  var RETRY_AFTER_CAP_MS = 15000;
  var RETRY_AFTER_CHART_CAP_MS = 60000;
  var FETCH_TIMEOUT_MS = 9000;        // AbortController timeout for GeckoTerminal/DexScreener JSON fetches
  var CHART_FORCE_MIN_MS = 15000;
  var CHART_TTL_MS = { "1H": 60000, "1D": 300000, "1W": 900000 };
  var CANDLE_LS_KEY = "modelnet.dex.candles.v1";
  var PRICE_LS_KEY = "modelnet.dex.prices.v1";
  var CANDLE_MAX_ENTRIES = 24;
  var CANDLE_MAX_ROWS = 120;
  var CANDLE_MAX_CHARS = 180000;
  var CANDLE_CACHE_MAX_AGE_MS = 7 * 86400000;
  var H24_TTL_MS = 3600000;
  var H24_CACHE_MAX_AGE_MS = 3600000;
  var H24_LAST_CANDLE_MAX_AGE_MS = 7200000;
  var DEX_LIQ_FLOOR_USD = 50000;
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
  function parseRetryAfterHeader(value, capMs) {
    var cap = (typeof capMs === "number" && capMs > 0) ? capMs : RETRY_AFTER_CAP_MS;
    if (value == null) return null;
    var s = String(value).trim();
    if (!s) return null;
    if (/^\d+(\.\d+)?$/.test(s)) {
      var sec = Number(s);
      if (isFinite(sec) && sec >= 0) return Math.min(Math.round(sec * 1000), cap);
    }
    var t = Date.parse(s);
    if (isFinite(t)) return Math.min(Math.max(0, t - nowMs()), cap);
    return null;
  }
  function fetchJson(url, opts) {
    if (typeof fetch !== "function") {
      var noFetch = new Error("network unavailable");
      noFetch.retryable = true;
      return Promise.reject(noFetch);
    }
    // Every non-RPC JSON fetch gets a hard timeout; a caller-supplied signal
    // (chart supersede abort) still wins by aborting the same request first.
    var cap = RETRY_AFTER_CAP_MS;
    var init = {};
    if (opts) {
      for (var ok in opts) {
        if (!Object.prototype.hasOwnProperty.call(opts, ok)) continue;
        if (ok === "retryAfterCapMs") { cap = opts.retryAfterCapMs; continue; }
        init[ok] = opts[ok];
      }
    }
    var ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
    var timer = null;
    var timedOut = false;
    if (ctrl) {
      init.signal = ctrl.signal;
      var callerSignal = opts && opts.signal;
      if (callerSignal && typeof callerSignal.addEventListener === "function") {
        if (callerSignal.aborted) { try { ctrl.abort(); } catch (e0) { /* ignore */ } }
        else callerSignal.addEventListener("abort", function () { try { ctrl.abort(); } catch (e1) { /* ignore */ } });
      }
      timer = setTimeout(function () { timedOut = true; try { ctrl.abort(); } catch (e2) { /* ignore */ } }, FETCH_TIMEOUT_MS);
    }
    return fetch(url, init).then(function (r) {
      if (!r || !r.ok) {
        if (timer) { clearTimeout(timer); timer = null; }
        var status = r && typeof r.status === "number" ? r.status : 0;
        var err = new Error("HTTP " + (r ? r.status : "?"));
        err.status = status;
        err.retryable = (status === 429 || (status >= 500 && status <= 599));
        if (r && r.headers && typeof r.headers.get === "function") {
          var ra = parseRetryAfterHeader(r.headers.get("retry-after"), cap);
          if (ra != null) err.retryAfterMs = ra;
        }
        throw err;
      }
      // the timeout timer stays armed until the body is fully parsed: a
      // response whose headers arrive but whose body stream hangs must hit
      // the same 9s abort, or the caller wedges forever.
      return r.json().then(function (body) {
        if (timer) { clearTimeout(timer); timer = null; }
        return body;
      }, function (parseErr) {
        if (timer) { clearTimeout(timer); timer = null; }
        var callerAborted = !!(opts && opts.signal && opts.signal.aborted) && !timedOut;
        if (timedOut || callerAborted) {
          var te = new Error(timedOut ? "request timed out after " + (FETCH_TIMEOUT_MS / 1000) + "s" :
            ((parseErr && parseErr.message) || "network error"));
          te.network = true;
          te.timeout = timedOut === true;
          if (callerAborted) te.superseded = true;
          te.retryable = !callerAborted;
          throw te;
        }
        var je = new Error("malformed JSON response");
        je.retryable = true;
        je.cause = parseErr;
        throw je;
      });
    }, function (netErr) {
      if (timer) { clearTimeout(timer); timer = null; }
      var callerAborted = !!(opts && opts.signal && opts.signal.aborted) && !timedOut;
      var e = new Error(timedOut ? "request timed out after " + (FETCH_TIMEOUT_MS / 1000) + "s" :
        ((netErr && netErr.message) || "network error"));
      e.network = true;
      e.timeout = timedOut === true;
      if (callerAborted) e.superseded = true;
      e.retryable = !callerAborted;
      throw e;
    });
  }
  function errDetail(err) {
    if (!err) return "unknown";
    return (err.status ? "HTTP " + err.status + " " : "") + (err.message || String(err));
  }
  function isRetryableError(err) {
    if (!err) return false;
    if (err.superseded) return false;
    if (typeof err.retryable === "boolean") return err.retryable;
    if (err.status === 429 || (err.status >= 500 && err.status <= 599)) return true;
    return !err.status; // bare network/TypeError (no HTTP status) is retryable
  }
  // shared 429 cooldown: both the price and chart loops stamp this when a feed
  // tells us to back off, and both delay their first attempt until it passes.
  var rateLimitedUntil = 0;
  function fullJitterMs(base) {
    return base + Math.floor(Math.random() * Math.max(1, base * 0.5));
  }
  function retryDelayMs(attempt, err) {
    var base = RETRY_DELAYS_MS[Math.min(attempt, RETRY_DELAYS_MS.length - 1)] || 8000;
    if (err && typeof err.retryAfterMs === "number" && isFinite(err.retryAfterMs)) {
      // Retry-After is a floor, never below the base backoff; jitter applies on top.
      return fullJitterMs(Math.max(base, err.retryAfterMs));
    }
    return fullJitterMs(base);
  }
  function supersededError() {
    var e = new Error("request superseded");
    e.superseded = true;
    return e;
  }
  function withRetry(task, opts) {
    opts = opts || {};
    var maxRetries = opts.retries == null ? 2 : opts.retries;
    var attempt = 0;
    var timer = null;
    var rejectWait = null;
    var cancelled = false;
    function isCancelled() {
      return cancelled || (typeof opts.isCurrent === "function" && !opts.isCurrent());
    }
    function scheduleRetry(delay, err, attempt) {
      if (typeof opts.onRetry === "function") {
        try { opts.onRetry(attempt, err, delay); } catch (e) { /* UI callback must not break retry */ }
      }
      return new Promise(function (resolve, reject) {
        rejectWait = reject;
        timer = setTimeout(function () {
          timer = null;
          rejectWait = null;
          if (isCancelled()) { reject(supersededError()); return; }
          run().then(resolve, reject);
        }, delay);
      });
    }
    function run() {
      if (isCancelled()) return Promise.reject(supersededError());
      if (attempt === 0 && rateLimitedUntil > nowMs()) {
        // shared 429 cooldown active: hold even the first attempt until it passes
        var coolErr = new Error("price feed cooling down");
        coolErr.status = 429;
        coolErr.retryable = true;
        return scheduleRetry(rateLimitedUntil - nowMs(), coolErr, 1);
      }
      return Promise.resolve().then(task).catch(function (err) {
        if (err && err.superseded) throw err;
        if (isCancelled()) throw supersededError();
        if (attempt >= maxRetries || !isRetryableError(err)) throw err;
        var delay = retryDelayMs(attempt, err);
        if (err && err.status === 429) {
          var until = nowMs() + delay;
          if (until > rateLimitedUntil) rateLimitedUntil = until;
        }
        attempt++;
        return scheduleRetry(delay, err, attempt);
      });
    }
    var p = run();
    p.cancel = function () {
      cancelled = true;
      if (timer) { clearTimeout(timer); timer = null; }
      if (rejectWait) {
        var r = rejectWait;
        rejectWait = null;
        r(supersededError());
      }
    };
    return p;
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
    prices: null,               // { ts, map: { lowerAddr: { raw, scaled } }, includesMnst, source }
    pricesInflight: null,
    priceRetrying: false,
    lastPriceForceTs: 0,
    pricesFailedTs: 0,          // last total-failure time (short backoff, retained map)
    lastChartForceTs: 0,        // manual chart force/retry gate (15s)
    h24ByPool: {},              // chartPool id -> { ts, h24 } derived from 1D candles only
    chart: { candles: [], seq: 0, timeframe: "1H", loading: false, error: "",
             hoverIndex: null, hoverY: null, title: "", key: "", timer: null,
             cached: false, cachedTs: 0, retrying: false },
    chartInflight: {},          // chart key -> shared in-flight promise
    chartActive: null,          // { key, cancel } active chart request (aborted on supersede)
    poolVerify: {},             // session cache: AMM pool id -> { ok, base, ts }
    refreshBusy: false,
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
              '<div id="dex-chart-state" class="dex-chart-state">Loading chart...</div>' +
            '</div>' +
            '<div id="dex-chart-readout" class="dex-chart-readout dex-num">Hover or touch the chart for OHLC.</div>' +
            '<div id="dex-chart-asof" class="dex-chart-asof dex-num"></div>' +
            '<div id="dex-chart-warn" class="dex-chart-warn dex-warn" hidden></div>' +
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
            '<div class="dex-io"><div class="dex-io-col">' +
            '<label class="dex-field-label" for="dex-amount-in">You pay <span id="dex-in-label">USDC</span></label>' +
            '<input id="dex-amount-in" class="win-input dex-amount-input dex-num" inputmode="decimal" autocomplete="off" spellcheck="false" placeholder="0.0">' +
            '<div class="dex-balance-line"><span id="dex-balance-in" class="dex-num">Balance: —</span></div>' +
            '<div class="dex-pct-row">' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="25">25%</button>' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="50">50%</button>' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="75">75%</button>' +
              '<button type="button" class="win95-btn dex-pct-btn" data-pct="100">MAX</button>' +
            '</div></div>' +
            '<button type="button" class="win95-btn dex-flip" id="dex-flip-btn" title="Flip direction">⇅</button>' +
            '<div class="dex-io-col">' +
            '<label class="dex-field-label" for="dex-amount-out">You receive <span id="dex-out-label">MNST</span></label>' +
            '<input id="dex-amount-out" class="win-input dex-amount-input dex-num" readonly placeholder="—">' +
            '<div class="dex-quote-note" id="dex-quote-note">Trading opens after genesis + AMM seed.</div>' +
            '</div></div>' +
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
  // age in honest units: minutes round to hours, hours to days — never "94m"
  function fmtAgeText(ms) {
    var s = Math.max(0, ms) / 1000;
    if (s < 90) return "1m";
    var m = Math.round(s / 60);
    if (m < 90) return m + "m";
    var h = Math.round(m / 60);
    if (h < 48) return h + "h";
    return Math.round(h / 24) + "d";
  }
  function priceForToken(token) {
    if (!token || !isAddr(token.address) || isZero(token.address)) return null;
    if (!state.prices) return null;
    var hit = state.prices.map[token.address.toLowerCase()];
    return hit ? hit.scaled : null;
  }
  function priceSourceText() {
    if (state.priceRetrying) return "prices: feed busy — retrying…";
    var src = state.prices ? state.prices.source : "";
    var text = null;
    if (src === "GeckoTerminal") text = "prices: GeckoTerminal";
    else if (src === "DexScreener (fallback)") text = "prices: DexScreener (fallback)";
    else if (src === "GeckoTerminal + DexScreener (fallback)")
      text = "prices: GeckoTerminal + DexScreener (fallback)";
    else if (src && src !== "unavailable") text = "prices: " + src;
    if (text) {
      // after a total failure the retained map is labeled with its age, always
      if (state.pricesFailedTs && state.prices)
        text += " — last good " + fmtAgeText(nowMs() - state.prices.ts) + " ago (feed failing)";
      return text;
    }
    return "prices: —";
  }
  function renderHeader() {
    var q = currentQuoteEntry();
    var qt = currentQuoteToken();
    var title = $("dex-pair-title");
    if (title) title.textContent = q ? ("MNST / " + q.display) : "MNST / —";
    hydrateH24FromCache();
    var priceEl = $("dex-quote-price");
    if (priceEl) {
      if (!qt) priceEl.textContent = "Quote USD: —";
      else {
        var p = priceForToken(qt);
        priceEl.textContent = "Quote USD: " + (p == null ? "—" : "$" + fmtPriceScaled(p));
      }
      priceEl.title = priceSourceText();
    }
    var srcEl = $("dex-price-source");
    if (srcEl) srcEl.textContent = priceSourceText();
    var chgEl = $("dex-quote-change");
    if (chgEl) {
      var cq = currentQuoteEntry();
      var poolId = cq && cq.chartPool ? String(cq.chartPool).toLowerCase() : "";
      var info = poolId ? state.h24ByPool[poolId] : null;
      if (info && (nowMs() - info.ts) >= H24_TTL_MS) { delete state.h24ByPool[poolId]; info = null; } // h24 expires after 1h
      var h24 = info && typeof info.h24 === "number" && isFinite(info.h24) ? info.h24 : null;
      chgEl.textContent = h24 == null ? "" : (h24 >= 0 ? "+" : "") + h24.toFixed(2) + "% 24h";
      chgEl.title = h24 == null ? "" : "24h change derived from 1D chart candles";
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

  /* ---------- GeckoTerminal price / OHLCV helpers + cache/retry ---------- */
  function gtUrl(path) { return GT + path; }

  function tokenMetaForAddr(addr) {
    var k = String(addr || "").toLowerCase();
    for (var i = 0; i < QUOTES.length; i++) {
      if (String(QUOTES[i].address || "").toLowerCase() === k) return QUOTES[i];
    }
    if (k && k === String(MNST_ADDR || "").toLowerCase()) return { symbol: "MNST", address: MNST_ADDR };
    return null;
  }
  function parseUsdToScaled(raw) {
    if (raw == null) return null;
    if (typeof raw === "number") {
      if (!isFinite(raw) || raw <= 0) return null;
      return parsePriceScaled(raw.toFixed(PRICE_DP));
    }
    var s = String(raw).trim();
    if (!s) return null;
    if (/^\d+(\.\d+)?$/.test(s)) return parsePriceScaled(s);
    var n = Number(s);
    if (!isFinite(n) || n <= 0) return null;
    return parsePriceScaled(n.toFixed(PRICE_DP));
  }
  function saneScaledPrice(addr, raw) {
    var scaled = parseUsdToScaled(raw);
    if (scaled == null || scaled <= 0n) return null;
    var meta = tokenMetaForAddr(addr);
    var sym = meta ? String(meta.symbol || meta.display || "").toUpperCase() : "";
    var unit = 10n ** BigInt(PRICE_DP);
    if (sym === "USDC" || sym === "USDT") {
      var lo = 9n * unit / 10n;   // 0.9
      var hi = 11n * unit / 10n;  // 1.1
      if (scaled < lo || scaled > hi) return null;
    }
    if (sym === "WETH" || sym === "ETH") {
      // coarse sanity: Ether outside $100..$100,000 is a bad feed, not a price
      if (scaled < 100n * unit || scaled > 100000n * unit) return null;
    }
    return scaled;
  }
  // Address-only DexScreener quote allowlist: the canonical quote-token
  // addresses from config (never symbols — a fake token can name itself WETH).
  function allowedQuoteAddrSet() {
    var set = {};
    if (isAddr(WETH)) set[WETH.toLowerCase()] = true;
    var canon = DEX.quoteCanonical;
    if (canon && typeof canon === "object") {
      Object.keys(canon).forEach(function (k) {
        if (isAddr(canon[k])) set[String(canon[k]).toLowerCase()] = true;
      });
    }
    return set;
  }
  function pickDexScreenerPair(addr, j) {
    var rows = j && Array.isArray(j.pairs) ? j.pairs : [];
    var want = String(addr).toLowerCase();
    var quoteAddrs = allowedQuoteAddrSet();
    var best = null, bestLiq = -1;
    for (var i = 0; i < rows.length; i++) {
      var p = rows[i];
      if (!p || String(p.chainId || "").toLowerCase() !== "ethereum") continue;
      var base = p.baseToken || {};
      if (String(base.address || "").toLowerCase() !== want) continue;
      var liq = Number(p.liquidity && p.liquidity.usd);
      if (!isFinite(liq) || liq < DEX_LIQ_FLOOR_USD) continue;
      var quote = p.quoteToken || {};
      var qaddr = String(quote.address || "").toLowerCase();
      if (!quoteAddrs[qaddr]) continue; // address-only: fake-symbol quotes never pass
      var scaled = saneScaledPrice(want, p.priceUsd);
      if (scaled == null) continue;
      if (liq > bestLiq) { bestLiq = liq; best = { raw: String(p.priceUsd), scaled: scaled }; }
    }
    return best;
  }
  function fetchDexScreenerPrices(addrs) {
    var out = {};
    var jobs = addrs.map(function (addr) {
      return fetchJson(DEXSCREENER_TOKENS + addr).then(function (j) {
        var hit = pickDexScreenerPair(addr, j);
        if (hit) out[addr] = { raw: hit.raw, scaled: hit.scaled };
      }).catch(function (err) {
        console.warn("[dex] DexScreener fallback failed for " + addr + ": " + errDetail(err));
      });
    });
    return Promise.all(jobs).then(function () { return out; });
  }
  function hydratePriceCache() {
    try {
      var raw = window.localStorage && window.localStorage.getItem(PRICE_LS_KEY);
      if (!raw) return;
      var j = JSON.parse(raw);
      if (!j || typeof j.ts !== "number" || nowMs() - j.ts > 86400000) return;
      var map = {}, any = false;
      Object.keys(j.map || {}).forEach(function (addr) {
        var scaled = saneScaledPrice(addr, j.map[addr]);
        if (scaled != null) { map[addr] = { raw: String(j.map[addr]), scaled: scaled }; any = true; }
      });
      if (any) state.prices = { ts: j.ts, map: map, includesMnst: false, source: (j.source || "cached") + " (cached)" };
    } catch (e) { /* cache optional */ }
  }
  function persistPriceCache() {
    try {
      if (!state.prices || !window.localStorage) return;
      var map = {};
      Object.keys(state.prices.map).forEach(function (a) { map[a] = state.prices.map[a].raw; });
      window.localStorage.setItem(PRICE_LS_KEY, JSON.stringify({ ts: state.prices.ts, source: state.prices.source, map: map }));
    } catch (e) { /* cache optional */ }
  }
  function fetchPrices(force) {
    var needMnst = state.market.state === "LIVE";
    var now = nowMs();
    var wantForce = !!force;
    if (wantForce && state.lastPriceForceTs && (now - state.lastPriceForceTs) < PRICE_FORCE_MIN_MS)
      wantForce = false;
    if (!wantForce && state.prices && (now - state.prices.ts) < PRICE_TTL_MS &&
        (!needMnst || state.prices.includesMnst))
      return Promise.resolve(state.prices.map);
    // total-failure backoff is short so a recovering feed is retried quickly,
    // but we never hammer it either
    if (!wantForce && state.pricesFailedTs && (now - state.pricesFailedTs) < PRICE_FAIL_TTL_MS)
      return Promise.resolve(state.prices ? state.prices.map : {});
    if (state.pricesInflight) return state.pricesInflight;
    var addrs = [], seen = {};
    function add(a) {
      if (!isAddr(a) || isZero(a)) return;
      var k = a.toLowerCase();
      if (seen[k]) return; seen[k] = 1; addrs.push(k);
    }
    for (var i = 0; i < QUOTES.length; i++) add(QUOTES[i].address);
    if (needMnst) add(MNST_ADDR);
    if (!addrs.length) return Promise.reject(new Error("no token addresses configured"));
    if (wantForce) state.lastPriceForceTs = now;
    state.priceRetrying = false;

    var gtP = withRetry(function () {
      return fetchJson(gtUrl("/simple/networks/eth/token_price/" + addrs.join(",")));
    }, {
      retries: 2,
      onRetry: function (attempt, err, delay) {
        state.priceRetrying = true;
        renderHeader();
        renderPortfolio();
        console.warn("[dex] token_price retry " + attempt + "/2 in " + Math.round(delay) + "ms: " + errDetail(err));
      }
    }).then(function (j) {
      var tp = j && j.data && j.data.attributes && j.data.attributes.token_prices;
      if (!tp || typeof tp !== "object") {
        var pe = new Error("malformed token_price reply");
        pe.retryable = false;
        throw pe;
      }
      var tpLower = {};
      Object.keys(tp).forEach(function (k) { tpLower[String(k).toLowerCase()] = tp[k]; });
      var gtMap = {}, missing = [];
      for (var a = 0; a < addrs.length; a++) {
        var addr = addrs[a];
        if (!Object.prototype.hasOwnProperty.call(tpLower, addr)) { missing.push(addr); continue; }
        var scaled = saneScaledPrice(addr, tpLower[addr]);
        if (scaled != null) gtMap[addr] = { raw: String(tpLower[addr]), scaled: scaled };
        else {
          console.warn("[dex] rejected insane GeckoTerminal price for " + addr + ": " + String(tpLower[addr]));
          missing.push(addr);
        }
      }
      if (!missing.length) return { map: gtMap, source: "GeckoTerminal" };
      return fetchDexScreenerPrices(missing).then(function (fb) {
        var merged = {}, usedGt = false, usedDex = false;
        for (var b = 0; b < addrs.length; b++) {
          var ad = addrs[b];
          if (gtMap[ad]) { merged[ad] = gtMap[ad]; usedGt = true; }
          else if (fb[ad]) { merged[ad] = { raw: fb[ad].raw, scaled: fb[ad].scaled }; usedDex = true; }
        }
        var source = usedGt && usedDex ? "GeckoTerminal + DexScreener (fallback)" :
          (usedDex ? "DexScreener (fallback)" : (usedGt ? "GeckoTerminal" : "unavailable"));
        return { map: merged, source: source };
      });
    }).catch(function (gtErr) {
      console.warn("[dex] GeckoTerminal token_price failed (" + errDetail(gtErr) + "); using DexScreener fallback");
      return fetchDexScreenerPrices(addrs).then(function (fb) {
        var merged = {}, any = false;
        for (var a = 0; a < addrs.length; a++) {
          var ad = addrs[a];
          if (fb[ad]) { merged[ad] = { raw: fb[ad].raw, scaled: fb[ad].scaled }; any = true; }
        }
        return { map: merged, source: any ? "DexScreener (fallback)" : "unavailable" };
      });
    });

    var hedgeTimer = null;
    var hedgedP = Promise.race([gtP, new Promise(function (resolve) {
      hedgeTimer = setTimeout(function () {
        fetchDexScreenerPrices(addrs).then(function (fb) {
          var merged = {}, any = false;
          addrs.forEach(function (ad) { if (fb[ad]) { merged[ad] = fb[ad]; any = true; } });
          if (any) resolve({ map: merged, source: "DexScreener (fallback)" });
        }).catch(function () {});
      }, 15000); // hedge only a truly wedged feed, after first retry window
    })]);
    gtP.then(function () { if (hedgeTimer) clearTimeout(hedgeTimer); }, function () { if (hedgeTimer) clearTimeout(hedgeTimer); });
    var finalP = hedgedP.then(function (res) {
      state.pricesInflight = null;
      state.priceRetrying = false;
      var any = false;
      for (var mk in res.map) { if (Object.prototype.hasOwnProperty.call(res.map, mk)) { any = true; break; } }
      if (!any) {
        // total failure: retain the last good price map, do not bump ts;
        // a short failure backoff (not the full TTL) gates the retry
        state.pricesFailedTs = nowMs();
        console.warn("[dex] price fetch returned nothing usable; retaining last good prices");
        renderHeader();
        renderPortfolio();
        return state.prices ? state.prices.map : {};
      }
      // LIVE: the AMM reserve-implied MNST/USD is canonical — it beats any feed
      if (needMnst) {
        var live = liveMnstPriceScaled(res.map);
        if (live != null) {
          res.map[String(MNST_ADDR).toLowerCase()] = { raw: "amm-reserves", scaled: live };
          if (!/AMM reserves/.test(res.source)) res.source = res.source + " + AMM reserves";
        }
      }
      state.pricesFailedTs = 0;
      state.prices = { ts: nowMs(), map: res.map, includesMnst: needMnst, source: res.source };
      persistPriceCache();
      renderHeader();
      renderPortfolio();
      return res.map;
    }, function (err) {
      state.pricesInflight = null;
      state.priceRetrying = false;
      state.pricesFailedTs = nowMs();
      console.warn("[dex] price fetch failed: " + errDetail(err));
      renderHeader();
      renderPortfolio();
      return state.prices ? state.prices.map : {};
    });
  // MNST/USD implied by the AMM pool: (reserveWeth/reserveMnst) * ETH price.
  // BigInt-only until the final scale-down; returns null when inputs are missing.
  function liveMnstPriceScaled(priceMap) {
    if (state.market.state !== "LIVE") return null;
    if (!(state.market.reserveMnst > 0n) || !(state.market.reserveWeth > 0n)) return null;
    var ethHit = priceMap && priceMap[String(WETH).toLowerCase()];
    if (!ethHit || ethHit.scaled == null) return null;
    var num = state.market.reserveWeth * ethHit.scaled * (10n ** BigInt(PRICE_DP));
    var den = state.market.reserveMnst * (10n ** BigInt(PRICE_DP));
    if (den === 0n) return null;
    var scaled = num / den;
    return scaled > 0n ? scaled : null;
  }
    state.pricesInflight = finalP;
    return finalP;
  }
  function fetchOhlcv(pool, tf, signal) {
    var spec = {
      "1H": { unit: "minute", aggregate: 1, limit: 60 },
      "1D": { unit: "minute", aggregate: 15, limit: 96 },
      "1W": { unit: "hour", aggregate: 4, limit: 42 }
    }[tf] || { unit: "minute", aggregate: 1, limit: 60 };
    if (typeof fetch !== "function") {
      var nf = new Error("network unavailable");
      nf.retryable = true;
      return Promise.reject(nf);
    }
    var url = gtUrl("/networks/eth/pools/" + pool.toLowerCase() + "/ohlcv/" + spec.unit +
      "?aggregate=" + spec.aggregate + "&limit=" + spec.limit + "&currency=usd");
    var oopts = signal ? { signal: signal, retryAfterCapMs: RETRY_AFTER_CHART_CAP_MS } : { retryAfterCapMs: RETRY_AFTER_CHART_CAP_MS };
    return fetchJson(url, oopts).then(function (j) {
      var list = j && j.data && j.data.attributes && j.data.attributes.ohlcv_list;
      if (!Array.isArray(list)) {
        var me = new Error("malformed OHLCV reply");
        me.retryable = false;
        throw me;
      }
      var rawRows = [];
      for (var i = 0; i < list.length; i++) {
        var r = list[i];
        if (!Array.isArray(r) || r.length < 5) continue;
        rawRows.push({
          t: Number(r[0]), o: Number(r[1]), h: Number(r[2]),
          l: Number(r[3]), c: Number(r[4]), v: Number(r[5] || 0)
        });
      }
      return sanitizeCandles(rawRows); // same hygiene as cache ingest: no NaN/zero OHLC
    });
  }

  /* ---------- candle cache (memory + localStorage) ---------- */
  function sanitizeCandles(list) {
    if (!Array.isArray(list)) return [];
    var rows = [];
    for (var i = 0; i < list.length; i++) {
      var r = list[i];
      if (!r || typeof r !== "object") continue;
      var row = {
        t: Number(r.t), o: Number(r.o), h: Number(r.h),
        l: Number(r.l), c: Number(r.c), v: Number(r.v || 0)
      };
      // every OHLC must be positive and finite — zero/NaN candles are corrupt
      if (!(row.t > 0) || !isFinite(row.t)) continue;
      if (!(row.o > 0) || !(row.h > 0) || !(row.l > 0) || !(row.c > 0)) continue;
      rows.push(row);
    }
    rows.sort(function (a, b) { return a.t - b.t; });
    var seen = {}, out = [];
    for (var j = 0; j < rows.length; j++) {
      if (seen[rows[j].t]) continue; // dedupe by timestamp
      seen[rows[j].t] = true;
      out.push(rows[j]);
    }
    return out.slice(-CANDLE_MAX_ROWS); // keep the LAST rows, not the first
  }
  var candleMem = {};
  var candleStorageLoaded = false;
  function loadCandleStorage() {
    if (candleStorageLoaded) return;
    candleStorageLoaded = true;
    try {
      if (typeof localStorage === "undefined" || !localStorage) return;
      var raw = localStorage.getItem(CANDLE_LS_KEY);
      if (!raw) return;
      var obj = JSON.parse(raw);
      if (!obj || typeof obj !== "object") return;
      Object.keys(obj).forEach(function (k) {
        var e = obj[k];
        if (!e || typeof e.ts !== "number" || !Array.isArray(e.candles)) return;
        // reject impossible futures and ancient entries: a poisoned cache must
        // never masquerade as fresh or linger forever
        if (e.ts > nowMs() + 60000) return;
        if (nowMs() - e.ts > CANDLE_CACHE_MAX_AGE_MS) return;
        var cs = sanitizeCandles(e.candles);
        if (cs.length) candleMem[k] = { ts: e.ts, candles: cs };
      });
    } catch (e) { /* corrupt/unavailable storage: memory cache only */ }
  }
  function pruneCandleMem() {
    var keys = Object.keys(candleMem);
    if (keys.length <= CANDLE_MAX_ENTRIES) return;
    keys.sort(function (a, b) { return (candleMem[b].ts || 0) - (candleMem[a].ts || 0); });
    for (var i = CANDLE_MAX_ENTRIES; i < keys.length; i++) delete candleMem[keys[i]];
  }
  function persistCandleCache() {
    try {
      if (typeof localStorage === "undefined" || !localStorage) return;
      var keys = Object.keys(candleMem);
      keys.sort(function (a, b) { return (candleMem[b].ts || 0) - (candleMem[a].ts || 0); });
      var out = {}, count = 0, chars = 0;
      for (var i = 0; i < keys.length && count < CANDLE_MAX_ENTRIES; i++) {
        var k = keys[i], e = candleMem[k];
        if (!e || !Array.isArray(e.candles) || !e.candles.length) continue;
        var rows = e.candles.length > CANDLE_MAX_ROWS
          ? e.candles.slice(e.candles.length - CANDLE_MAX_ROWS) : e.candles;
        var entry = { ts: e.ts, candles: rows };
        var len = JSON.stringify(entry).length + k.length + 8;
        if (chars + len > CANDLE_MAX_CHARS && count > 0) continue;
        out[k] = entry;
        count++;
        chars += len;
      }
      try {
        localStorage.setItem(CANDLE_LS_KEY, JSON.stringify(out));
      } catch (qerr) {
        var ks = Object.keys(out);
        if (ks.length > 2) {
          ks.sort(function (a, b) { return (out[a].ts || 0) - (out[b].ts || 0); });
          var keep = {};
          for (var j = Math.floor(ks.length / 2); j < ks.length; j++) keep[ks[j]] = out[ks[j]];
          try { localStorage.setItem(CANDLE_LS_KEY, JSON.stringify(keep)); } catch (e2) { /* give up */ }
        }
      }
    } catch (e) { /* storage is best-effort */ }
  }
  function candleCacheGet(key) {
    loadCandleStorage();
    var e = candleMem[key];
    if (!e || !Array.isArray(e.candles)) return null;
    return { ts: e.ts, candles: e.candles };
  }
  function candleCachePut(key, candles, ts) {
    loadCandleStorage();
    var rows = sanitizeCandles(candles);
    if (!rows.length) return;
    candleMem[key] = { ts: ts || nowMs(), candles: rows };
    pruneCandleMem();
    persistCandleCache();
  }
  function tfFromChartKey(key) {
    var m = /[|]tf:([^|]+)$/.exec(String(key || ""));
    return m ? m[1] : state.chart.timeframe;
  }
  function chartCacheFresh(key, ts) {
    var ttl = CHART_TTL_MS[tfFromChartKey(key)] || 60000;
    return (nowMs() - ts) < ttl;
  }
  function poolFromQuoteChartKey(key) {
    var m = /^quote:(0x[0-9a-f]+)[|]/.exec(String(key || ""));
    return m ? m[1].toLowerCase() : "";
  }
  function candleSpanHours(candles) {
    if (!candles || candles.length < 2) return 0;
    return (candles[candles.length - 1].t - candles[0].t) / 3600;
  }
  function deriveH24FromCandles(poolId, candles) {
    if (!poolId || !candles || candles.length < 2) return;
    // only a roughly-24h candle span is a 24h change — anything else is a lie
    var span = candleSpanHours(candles);
    if (span < 20 || span > 28) return;
    // a 24h-shaped span ending days ago is a dead pool's history, not the
    // current 24h change: reject stale last candles regardless of caller
    // (live fetch, cache hydration, or anything else).
    if ((nowMs() / 1000) - candles[candles.length - 1].t >= H24_LAST_CANDLE_MAX_AGE_MS / 1000) return;
    var first = candles[0], last = candles[candles.length - 1];
    var base = first.o > 0 ? first.o : first.c;
    if (!(base > 0) || !isFinite(last.c)) return;
    var pct = (last.c - base) / base * 100;
    if (!isFinite(pct)) return;
    state.h24ByPool[poolId] = { ts: nowMs(), h24: pct };
  }
  function hydrateH24FromCache() {
    var q = currentQuoteEntry();
    var poolId = q && q.chartPool ? String(q.chartPool).toLowerCase() : "";
    if (!poolId || state.h24ByPool[poolId]) return;
    var key = "quote:" + poolId + "|pair:" + state.pairIndex + "|tf:1D";
    var e = candleCacheGet(key);
    if (!e || !e.candles || e.candles.length < 2) return;
    // hydrate only from fresh evidence: recent cache, recent last candle, ~24h span
    if (nowMs() - e.ts >= H24_CACHE_MAX_AGE_MS) return;
    var last = e.candles[e.candles.length - 1];
    if ((nowMs() / 1000) - last.t >= H24_LAST_CANDLE_MAX_AGE_MS / 1000) return;
    deriveH24FromCandles(poolId, e.candles);
  }

  /* ---------- chart ---------- */
  function currentChartPool() {
    if (state.market.state === "LIVE") return String(AMM_ADDR || "").toLowerCase();
    var q = currentQuoteEntry();
    return q && q.chartPool ? String(q.chartPool).toLowerCase() : "";
  }
  function validPoolId(id) {
    return typeof id === "string" &&
      (/^0x[0-9a-fA-F]{40}$/.test(id) || /^0x[0-9a-fA-F]{64}$/.test(id));
  }
  function chartKey() {
    if (state.market.state === "LIVE")
      return "live:" + String(AMM_ADDR || "").toLowerCase() + "|tf:" + state.chart.timeframe;
    return "quote:" + currentChartPool() + "|pair:" + state.pairIndex + "|tf:" + state.chart.timeframe;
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
  // readout/title never lies about freshness: the last candle time is always
  // visible, and cached data always carries its age
  function updateChartAsOf() {
    var el = $("dex-chart-asof");
    if (!el) return;
    var c = state.chart.candles;
    if (!c.length) { el.textContent = ""; return; }
    var last = c[c.length - 1];
    var text = "Last candle as of " + fmtChartFullTime(last.t);
    if (state.chart.cached && state.chart.cachedTs)
      text += " · cached " + fmtAgeText(nowMs() - state.chart.cachedTs) + " ago";
    el.textContent = text;
  }
  // cross-check: pinned-pool chart close vs token_price feed — large divergence
  // means one of them is lying, so the chart gets a care banner
  function candleIntervalSec(candles, key) {
    if (candles && candles.length >= 2) {
      var d = candles[candles.length - 1].t - candles[candles.length - 2].t;
      if (d > 0 && isFinite(d)) return d;
    }
    var tf = tfFromChartKey(key || "");
    return { "1H": 3600, "1D": 900, "1W": 14400 }[tf] || 3600;
  }
  // warn banner ownership: staleness takes precedence over divergence —
  // a dead pool's chart can be anything, so the stale label must win.
  function updateChartDivergence() {
    var el = $("dex-chart-warn");
    if (!el) return;
    var candles = state.chart.candles;
    if (candles && candles.length) {
      var lastT = candles[candles.length - 1].t;
      var ageSec = (nowMs() / 1000) - lastT;
      var interval = candleIntervalSec(candles, state.chart.key);
      var staleBound = Math.max(H24_LAST_CANDLE_MAX_AGE_MS / 1000, 3 * interval);
      if (ageSec >= staleBound) {
        var hours = ageSec / 3600;
        var ageText = hours < 10 ? (Math.round(hours * 10) / 10) : Math.round(hours);
        el.hidden = false;
        el.textContent = "Last candle " + ageText + "h ago - pool may be inactive";
        return;
      }
    }
    var show = false;
    if (state.market.state !== "LIVE" && state.prices && !state.pricesFailedTs &&
        state.chart.candles.length) {
      var qt = currentQuoteToken();
      var feed = qt ? priceForToken(qt) : null;
      var last = state.chart.candles[state.chart.candles.length - 1];
      var freshFeed = (nowMs() - state.prices.ts) < 300000;
      var freshCandle = ((nowMs() / 1000) - last.t) < 7200;
      if (feed != null && feed > 0n && freshFeed && freshCandle && isFinite(last.c) && last.c > 0) {
        var feedF = Number(feed) / Math.pow(10, PRICE_DP);
        var div = Math.abs(last.c - feedF) / feedF;
        if (div > 0.2) show = true;
      }
    }
    el.hidden = !show;
    el.textContent = show ? "Chart pool price diverged from feed price — treat chart with care." : "";
  }
  function setChartState(msg, opts) {
    var el = $("dex-chart-state");
    if (!el) return;
    if (typeof opts === "boolean") opts = { error: opts };
    opts = opts || {};
    if (!msg) {
      el.hidden = true;
      el.className = "dex-chart-state";
      el.textContent = "";
      return;
    }
    el.hidden = false;
    el.className = "dex-chart-state" +
      (opts.error ? " dex-chart-error" : (opts.cached ? " dex-chart-cached" : ""));
    if (opts.retry) {
      el.innerHTML = esc(msg) +
        ' <button type="button" class="win95-btn dex-chart-retry" id="dex-chart-retry">Retry</button>';
      var b = $("dex-chart-retry");
      if (b && b.addEventListener) b.addEventListener("click", function () { retryChart(); });
    } else {
      el.textContent = msg;
    }
  }
  function retryChart() {
    if (!dexVisible() || state.chart.loading) return;
    var now = nowMs();
    if (now - state.lastChartForceTs < CHART_FORCE_MIN_MS) return; // same 15s gate as prices
    state.lastChartForceTs = now;
    loadChart({ force: true });
  }
  function validateLivePool(j, poolId) {
    var data = j && j.data;
    if (!data) {
      var e = new Error("pool not indexed by GeckoTerminal yet");
      e.retryable = true;
      throw e;
    }
    var rel = data.relationships || {};
    var baseId = rel.base_token && rel.base_token.data && rel.base_token.data.id;
    if (!baseId) {
      var e2 = new Error("GeckoTerminal did not report pool base token");
      e2.retryable = false;
      throw e2;
    }
    if (String(baseId).toLowerCase() !== ("eth_" + MNST_ADDR.toLowerCase())) {
      var e3 = new Error("GeckoTerminal lists pool base token " + String(baseId) +
        ", not MNST — refusing to mislabel it as MNST/USD");
      e3.retryable = false;
      throw e3;
    }
    state.poolVerify[poolId] = { ok: true, base: String(baseId), ts: nowMs() };
    return state.poolVerify[poolId];
  }
  function applyChartCandles(seq, key, candles, opts) {
    if (seq !== state.chart.seq) return false;
    opts = opts || {};
    state.chart.candles = candles || [];
    state.chart.loading = false;
    state.chart.retrying = false;
    state.chart.error = "";
    state.chart.cached = !!opts.cached;
    state.chart.cachedTs = opts.ts || 0;
    state.chart.key = key;
    if (!state.chart.candles.length) return false;
    if (tfFromChartKey(key) === "1D") {
      var hp = poolFromQuoteChartKey(key);
      if (hp) deriveH24FromCandles(hp, state.chart.candles);
    }
    setChartState("", false);
    updateChartAsOf();
    updateChartDivergence();
    setReadoutForIndex(state.chart.candles.length - 1);
    renderHeader();
    drawChart();
    return true;
  }
  function showChartFailure(seq, key, err) {
    if (seq !== state.chart.seq) return;
    state.chart.loading = false;
    state.chart.retrying = false;
    state.chart.error = "unreachable";
    console.warn("[dex] chart feed failed (" + key + "): " + errDetail(err));
    var cached = candleCacheGet(key);
    if (cached && cached.candles && cached.candles.length) {
      state.chart.candles = cached.candles;
      state.chart.cached = true;
      state.chart.cachedTs = cached.ts;
      setChartState("Cached chart · " + fmtAgeText(nowMs() - cached.ts) + " ago - feed unreachable",
        { cached: true, retry: true });
      setReadoutForIndex(state.chart.candles.length - 1);
      updateChartAsOf();
      updateChartDivergence();
      renderHeader();
      drawChart();
      return;
    }
    state.chart.candles = [];
    state.chart.cached = false;
    var msg = (err && err.noData)
      ? "No OHLCV candles returned yet. No invented data."
      : "Chart feed unreachable - no cached data.";
    setChartState(msg, { error: true, retry: true });
    var readout = $("dex-chart-readout");
    if (readout) readout.textContent = "No chart data.";
    renderHeader();
    drawChart();
  }
  function onChartRetry(key, err, attempt, delay) {
    if (state.chart.key !== key) return;
    state.chart.retrying = true;
    setChartState("Price feed busy - retrying...", false);
    console.warn("[dex] chart retry " + attempt + "/2 for " + key +
      " in " + Math.round(delay) + "ms: " + errDetail(err));
  }
  function loadChart(opts) {
    opts = opts || {};
    var key = chartKey();
    // Identical concurrent request: share the in-flight promise without
    // bumping seq (so the shared request's retry loop stays current).
    var existing = state.chartInflight[key];
    if (existing && !opts.force) {
      state.chart.key = key;
      state.chart.loading = true;
      state.chart.error = "";
      if (!state.chart.candles.length) {
        setChartState("Loading chart...", false);
        var existingReadout = $("dex-chart-readout");
        if (existingReadout) existingReadout.textContent = "Loading...";
        drawChart();
      }
      return existing;
    }
    if (state.chart.timer) { clearTimeout(state.chart.timer); state.chart.timer = null; }
    var seq = ++state.chart.seq;
    if (state.chartActive && (state.chartActive.key !== key || opts.force)) {
      try { state.chartActive.cancel(); } catch (e) { /* ignore */ }
      state.chartActive = null;
    }
    state.chart.key = key;
    state.chart.error = "";
    state.chart.retrying = false;
    state.chart.hoverIndex = null;
    state.chart.hoverY = null;
    renderChartTitle();

    var cached = candleCacheGet(key);
    if (!opts.force && cached && cached.candles.length && chartCacheFresh(key, cached.ts)) {
      applyChartCandles(seq, key, cached.candles, { cached: true, ts: cached.ts });
      return Promise.resolve(cached.candles);
    }

    var isLive = state.market.state === "LIVE";
    var pool = currentChartPool();
    var tf = state.chart.timeframe;
    state.chart.loading = true;
    if (!validPoolId(pool)) {
      state.chart.loading = false;
      var pe = new Error("chart pool not configured");
      pe.noData = true;
      pe.retryable = false;
      showChartFailure(seq, key, pe);
      return Promise.resolve([]);
    }
    if (isLive && (!isAddr(AMM_ADDR) || isZero(AMM_ADDR))) {
      state.chart.loading = false;
      var ae = new Error("AMM not configured");
      ae.noData = true;
      ae.retryable = false;
      showChartFailure(seq, key, ae);
      return Promise.resolve([]);
    }
    if (cached && cached.candles.length) {
      state.chart.candles = cached.candles;
      state.chart.cached = true;
      state.chart.cachedTs = cached.ts;
      if (!chartCacheFresh(key, cached.ts)) {
        // older than TTL: never show it unlabeled while the refresh is in flight
        setChartState("Cached chart · " + fmtAgeText(nowMs() - cached.ts) + " ago - updating…", { cached: true });
      } else {
        setChartState("", false);
      }
      setReadoutForIndex(state.chart.candles.length - 1);
      updateChartAsOf();
    } else {
      state.chart.candles = [];
      setChartState("Loading chart...", false);
      var readout = $("dex-chart-readout");
      if (readout) readout.textContent = "Loading...";
      updateChartAsOf();
    }
    updateChartDivergence();
    drawChart();

    var ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
    var signal = ctrl ? ctrl.signal : undefined;
    var task;
    if (isLive) {
      task = function () {
        var verified = state.poolVerify[pool] && state.poolVerify[pool].ok;
        var vp = verified ? Promise.resolve(state.poolVerify[pool]) :
          fetchJson(gtUrl("/networks/eth/pools/" + pool),
              signal ? { signal: signal, retryAfterCapMs: RETRY_AFTER_CHART_CAP_MS } : { retryAfterCapMs: RETRY_AFTER_CHART_CAP_MS })
            .then(function (j) { return validateLivePool(j, pool); });
        return vp.then(function () { return fetchOhlcv(pool, tf, signal); });
      };
    } else {
      task = function () { return fetchOhlcv(pool, tf, signal); };
    }
    var req = withRetry(task, {
      retries: 2,
      isCurrent: function () { return seq === state.chart.seq; },
      onRetry: function (attempt, err, delay) { onChartRetry(key, err, attempt, delay); }
    });
    var cancelReq = function () {
      if (req && typeof req.cancel === "function") req.cancel();
      if (ctrl) { try { ctrl.abort(); } catch (e) { /* ignore */ } }
      if (state.chartInflight[key] === req) delete state.chartInflight[key];
    };
    state.chartActive = { key: key, cancel: cancelReq };
    state.chartInflight[key] = req;
    function cleanup() {
      if (state.chartInflight[key] === req) delete state.chartInflight[key];
      if (state.chartActive && state.chartActive.cancel === cancelReq) state.chartActive = null;
    }
    req.then(function (candles) {
      cleanup();
      if (seq !== state.chart.seq) return;
      if (!candles || !candles.length) {
        var ne = new Error("no OHLCV candles returned");
        ne.noData = true;
        showChartFailure(seq, key, ne);
        return;
      }
      candleCachePut(key, candles, nowMs());
      applyChartCandles(seq, key, candles, { cached: false });
    }, function (err) {
      cleanup();
      if (seq !== state.chart.seq) return;
      if (err && err.superseded) return;
      showChartFailure(seq, key, err);
    });
    return req;
  }
  function invalidateChart() {
    state.chart.seq++;
    if (state.chart.timer) { clearTimeout(state.chart.timer); state.chart.timer = null; }
    if (state.chartActive) {
      try { state.chartActive.cancel(); } catch (e) { /* ignore */ }
      state.chartActive = null;
    }
  }
  function scheduleChartLoad(delay) {
    invalidateChart();
    state.chart.loading = true;
    state.chart.error = "";
    state.chart.retrying = false;
    renderChartTitle();
    var key = chartKey();
    var cached = candleCacheGet(key);
    if (cached && cached.candles.length) {
      state.chart.candles = cached.candles;
      state.chart.cached = true;
      state.chart.cachedTs = cached.ts;
      if (!chartCacheFresh(key, cached.ts)) {
        setChartState("Cached chart · " + fmtAgeText(nowMs() - cached.ts) + " ago - updating…", { cached: true });
      } else {
        setChartState("", false);
      }
      setReadoutForIndex(state.chart.candles.length - 1);
      updateChartAsOf();
    } else {
      state.chart.candles = [];
      setChartState("Loading chart...", false);
      var readout = $("dex-chart-readout");
      if (readout) readout.textContent = "Loading...";
      updateChartAsOf();
    }
    updateChartDivergence();
    drawChart();
    state.chart.timer = setTimeout(function () {
      state.chart.timer = null;
      if (!dexVisible()) { state.chart.loading = false; return; }
      loadChart();
    }, delay == null ? 250 : delay);
  }
  function ensureChartLoaded() {
    if (!dexVisible()) return;
    if (state.chart.timer) return;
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
    // re-read on every refresh: the documented live flip is config-only
    // (launched:true + contracts.MNST/AMM) and must not require a code reload
    CFG = window.MODELNET_CONFIG;
    MNST_ADDR = (CFG.contracts && CFG.contracts.MNST) || "";
    AMM_ADDR = (CFG.contracts && CFG.contracts.AMM) || "";
    MNST_TOKEN.address = MNST_ADDR;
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
      if (note) note.textContent = "Read-only browsing works without a wallet. " + priceSourceText() + ".";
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
          " is not " + CFG.chainName + " (chain " + CFG.chainId + "). Balances below are read from Ethereum Mainnet via RPC; swaps are blocked. " +
          priceSourceText() + ".";
        note.className = "dex-portfolio-note dex-warn";
      } else {
        note.textContent = "Balances read from Ethereum Mainnet via RPC. " + priceSourceText() + ".";
        note.className = "dex-portfolio-note";
      }
    }
    var balances = state.balances;
    if (!balances) {
      box.innerHTML = '<div class="dex-empty">Loading balances from RPC…</div>';
      if (totalEl) totalEl.textContent = "";
      return;
    }
    var rows = [], totalScaled = 0n, anyPriced = false, anyHeldUnpriced = false;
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
        } else if (balBig > 0n) anyHeldUnpriced = true;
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
        if (anyHeldUnpriced) totalEl.textContent += " (partial — some assets unpriced)";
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
    if (dexVisible() && state.market && state.market.loaded) {
      if (changed) scheduleChartLoad(250);
      else ensureChartLoaded();
    }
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
  function setRefreshBusy(busy) {
    state.refreshBusy = !!busy;
    var rf = $("dex-refresh-btn");
    if (!rf) return;
    rf.disabled = !!busy;
    rf.classList.toggle("dex-refresh-busy", !!busy);
    rf.textContent = busy ? "Refreshing…" : "Refresh";
  }
  function manualRefresh() {
    if (state.refreshBusy) return;
    setRefreshBusy(true);
    var priceP = fetchPrices(true).catch(function () { return null; });
    var marketP = refreshMarket();
    Promise.all([priceP, marketP]).then(function () {
      if (state.wallet.account) return refreshPortfolio();
    }).catch(function () {}).then(function () {
      if (state.market.state === "LIVE") {
        loadActivity();
        if (state.amountInStr) onAmountInput();
      }
      if (dexVisible()) {
        var canForce = (nowMs() - state.lastChartForceTs) >= CHART_FORCE_MIN_MS;
        if (state.chart.error && canForce) {
          state.lastChartForceTs = nowMs();
          loadChart({ force: true });
        } else if (state.chart.key !== chartKey()) loadChart();
        else ensureChartLoaded();
      }
      setRefreshBusy(false);
      renderHeader();
      renderSwapUI();
      renderPortfolio();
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
        loadActivity();
        if (state.amountInStr) onAmountInput();
      }
      ensureChartLoaded();
    });
  }
  function ensurePriceSourceEl() {
    if ($("dex-price-source")) return;
    var priceEl = $("dex-quote-price");
    if (!priceEl || !priceEl.parentNode) return;
    var s = document.createElement("span");
    s.setAttribute("id", "dex-price-source");
    s.setAttribute("class", "dex-price-source");
    s.textContent = "";
    priceEl.parentNode.appendChild(s);
  }
  function wireUI() {
    fill.innerHTML = skeletonHtml();
    ensurePriceSourceEl();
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
        var tf = btn.getAttribute("data-tf") || "1H";
        var sameTf = tf === state.chart.timeframe;
        state.chart.timeframe = tf;
        state.chart.key = "";
        renderSwapStatic();
        if (!dexVisible()) return;
        if (sameTf && state.chart.loading) { state.chart.key = chartKey(); ensureChartLoaded(); return; }
        scheduleChartLoad(250); // debounced like pair switches
      });
    });
    var rf = $("dex-refresh-btn");
    if (rf) rf.addEventListener("click", manualRefresh);
    var pj = $("dex-portfolio-jump");
    if (pj) pj.addEventListener("click", function () {
      var pp = $("dex-portfolio-panel");
      if (pp && pp.scrollIntoView) pp.scrollIntoView({ behavior: "smooth", block: "start" });
    });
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

  hydratePriceCache();
  readWalletFromAPI();
  wireUI();
  setTimeout(function () { fetchPrices(false).catch(function () {}); }, 2500); // idle prefetch: DEX opens warm
  renderAll();
})();
