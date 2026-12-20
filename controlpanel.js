/* controlpanel.js — ModelNet95 Control Panel / Settings (lane B)
 * Display (wallpapers, screen saver, appearance schemes), Mouse
 * (pointer schemes, real pointer trail, motion/buttons), Sounds
 * (WebAudio dings), Date/Time, System Properties.
 * Zero deps. Settings persist in localStorage 'modelnet95.settings',
 * preview live, Apply/OK commits, Cancel/X reverts to open snapshot.
 * Defines window.ModelNet95.openControlPanel(tab) and .ding(type).
 */
(function () {
  "use strict";
  var API = window.ModelNet95 || {};
  function $(id) { return document.getElementById(id); }
  function clone(o) { return JSON.parse(JSON.stringify(o)); }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function svgUri(svg) { return 'url("data:image/svg+xml,' + encodeURIComponent(svg) + '")'; }
  function svgImg(svg) { return "data:image/svg+xml," + encodeURIComponent(svg); }

  /* ================= settings ================= */
  var DEFAULTS = {
    wallpaper: "purple", pattern: "none", bgMode: "tile",
    saver: "none", saverWait: 5,
    scheme: "purple", fontSize: "normal", palette: "256", deskArea: 2,
    pointer: "purple", trail: false, trailLen: 8, speed: 5,
    handed: "right", dblSpeed: 5, snap: false,
    soundScheme: "modelnet95", volume: 70, mute: false
  };
  var LS_KEY = "modelnet95.settings";
  function loadSettings() {
    var s = clone(DEFAULTS);
    try {
      var raw = window.localStorage.getItem(LS_KEY);
      if (raw) {
        var p = JSON.parse(raw);
        for (var k in DEFAULTS) if (p && p[k] !== undefined) s[k] = p[k];
      }
    } catch (e) { /* PWA / private mode: run on defaults */ }
    return s;
  }
  function saveSettings() {
    try { window.localStorage.setItem(LS_KEY, JSON.stringify(S)); } catch (e) { /* ignore */ }
  }
  var S = loadSettings(); // committed settings

  /* ================= wallpapers / patterns ================= */
  var SHARD_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72" viewBox="0 0 72 72">' +
    '<polygon points="18,8 28,18 23,40 18,46 13,40 8,18" fill="#8a2be2" fill-opacity="0.55" stroke="#c88aff" stroke-opacity="0.7"/>' +
    '<polygon points="52,34 60,42 56,60 52,65 48,60 44,42" fill="#4b0082" fill-opacity="0.7" stroke="#a04dff" stroke-opacity="0.6"/>' +
    '<circle cx="58" cy="14" r="2" fill="#e0c0ff" fill-opacity="0.8"/><circle cx="10" cy="62" r="1.6" fill="#c88aff" fill-opacity="0.7"/></svg>';
  var ECLIPSE_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="480" viewBox="0 0 480 480">' +
    '<defs><radialGradient id="g" cx="50%" cy="50%" r="50%">' +
    '<stop offset="58%" stop-color="#0a0018"/><stop offset="66%" stop-color="#8a2be2"/>' +
    '<stop offset="74%" stop-color="#2a0850" stop-opacity="0.55"/><stop offset="100%" stop-color="#0a0018" stop-opacity="0"/>' +
    '</radialGradient></defs>' +
    '<rect width="480" height="480" fill="url(#g)"/>' +
    '<circle cx="240" cy="240" r="118" fill="#05000f" stroke="#d633ff" stroke-width="3"/>' +
    '<polygon points="240,176 268,214 256,292 240,308 224,292 212,214" fill="#8a2be2" stroke="#e0c0ff" stroke-width="2"/>' +
    '<polyline points="240,176 240,308" stroke="#e0c0ff" stroke-width="1.4"/>' +
    '<polyline points="212,214 240,232 268,214" fill="none" stroke="#e0c0ff" stroke-width="1.2"/></svg>';

  var WALLPAPERS = {
    purple:  { label: "ModelNet Purple", color: "#2a0850",
      image: "radial-gradient(ellipse 90% 70% at 72% 18%, #4b0082 0%, #2a0850 58%, #1c0538 100%)", size: "cover" },
    eclipse: { label: "Eclipse", color: "#0a0018",
      image: svgUri(ECLIPSE_SVG) + ", radial-gradient(ellipse at 50% 42%, #2a0850 0%, #0a0018 72%)", size: "480px 480px, cover" },
    teal:    { label: "Teal Classic", color: "#008080", image: "none", size: "auto" },
    grid:    { label: "Midnight Grid", color: "#0a0a2e",
      image: "linear-gradient(#8a2be255 1px, transparent 1px), linear-gradient(90deg, #8a2be255 1px, transparent 1px), radial-gradient(ellipse at 50% 0%, #2a0850 0%, #0a0a2e 70%)",
      size: "26px 26px, 26px 26px, cover" },
    clouds:  { label: "Purple Clouds", color: "#3a0a6e",
      image: "radial-gradient(ellipse 340px 110px at 18% 78%, #d633ff66 0%, transparent 70%)," +
             "radial-gradient(ellipse 420px 140px at 82% 64%, #8a2be288 0%, transparent 70%)," +
             "radial-gradient(ellipse 300px 100px at 55% 30%, #c88aff55 0%, transparent 70%)," +
             "linear-gradient(180deg, #1c0538 0%, #4b0082 55%, #2a0850 100%)", size: "cover" },
    shards:  { label: "Shard Field", color: "#1c0538",
      image: svgUri(SHARD_SVG) + ", radial-gradient(ellipse at 50% 110%, #4b0082 0%, #1c0538 68%)", size: "72px 72px, cover" },
    checker: { label: "Checker Dither", color: "#2a0850",
      image: "repeating-conic-gradient(#3a0a6e 0% 25%, #24064a 0% 50%)", size: "18px 18px" },
    none:    { label: "(None)", color: "transparent", image: "none", size: "auto" }
  };
  var PATTERNS = {
    none:   { label: "(None)", image: null, size: null },
    bricks: { label: "Bricks", size: "32px 16px",
      image: "linear-gradient(#ffffff2e 1px, transparent 1px), linear-gradient(90deg, #ffffff2e 1px, transparent 1px), linear-gradient(90deg, #00000033 1px, transparent 1px)" },
    buttons:{ label: "Buttons", size: "18px 18px",
      image: "radial-gradient(circle at 5px 5px, #ffffff55 2px, transparent 3px), radial-gradient(circle at 13px 13px, #00000055 2px, transparent 3px)" },
    maze:   { label: "Maze", size: "28px 28px",
      image: "repeating-linear-gradient(0deg, #c88aff44 0 2px, transparent 2px 14px), repeating-linear-gradient(90deg, #c88aff44 0 2px, transparent 2px 14px), repeating-linear-gradient(45deg, #8a2be233 0 2px, transparent 2px 20px)" },
    dots:   { label: "Dots", size: "14px 14px",
      image: "radial-gradient(circle at 3px 3px, #e0c0ff66 1.6px, transparent 2.4px)" }
  };

  function bgFor(s) {
    var wp = WALLPAPERS[s.wallpaper] || WALLPAPERS.purple;
    var pat = PATTERNS[s.pattern] || PATTERNS.none;
    var images = [], sizes = [], repeats = [];
    if (pat.image) { images.push(pat.image); sizes.push(pat.size); repeats.push("repeat"); }
    if (wp.image !== "none") {
      images.push(wp.image);
      if (s.bgMode === "stretch") { sizes.push("100% 100%"); repeats.push("no-repeat"); }
      else if (s.bgMode === "center") { sizes.push(wp.size === "cover" ? "contain" : wp.size); repeats.push("no-repeat"); }
      else { sizes.push(wp.size); repeats.push(wp.size === "cover" ? "no-repeat" : "repeat"); }
    }
    return {
      color: wp.color,
      image: images.length ? images.join(", ") : "none",
      size: sizes.length ? sizes.join(", ") : "auto",
      repeat: repeats.length ? repeats.join(", ") : "repeat",
      position: "center center"
    };
  }
  function paintBg(el, s) {
    if (!el) return;
    var b = bgFor(s);
    el.style.backgroundColor = b.color;
    el.style.backgroundImage = b.image;
    el.style.backgroundSize = b.size;
    el.style.backgroundRepeat = b.repeat;
    el.style.backgroundPosition = b.position;
  }

  /* ================= appearance schemes ================= */
  var SCHEMES = {
    purple:   { label: "ModelNet Purple", vars: { "--purple-deep": "#2a0850", "--purple": "#4b0082", "--purple-bright": "#8a2be2", "--purple-mute": "#6b5b7b", "--gray": "#c0c0c0", "--gray-dark": "#808080", "--white": "#ffffff", "--black": "#000000" } },
    classic:  { label: "Classic Teal / Gray", vars: { "--purple-deep": "#008080", "--purple": "#000080", "--purple-bright": "#1084d0", "--purple-mute": "#808080", "--gray": "#c0c0c0", "--gray-dark": "#808080", "--white": "#ffffff", "--black": "#000000" } },
    hotdog:   { label: "Hotdog Stand", vars: { "--purple-deep": "#800000", "--purple": "#c00000", "--purple-bright": "#ff8000", "--purple-mute": "#a06000", "--gray": "#ffff54", "--gray-dark": "#c0a000", "--white": "#ffffff", "--black": "#400000" } },
    eggplant: { label: "Eggplant", vars: { "--purple-deep": "#2e1a3a", "--purple": "#5a2d72", "--purple-bright": "#9b59b6", "--purple-mute": "#7d6b8a", "--gray": "#d9c7e7", "--gray-dark": "#8e7ba8", "--white": "#ffffff", "--black": "#241430" } },
    rainy:    { label: "Rainy Day", vars: { "--purple-deep": "#2f3e4e", "--purple": "#3d5a73", "--purple-bright": "#6d8ea8", "--purple-mute": "#6b7c8a", "--gray": "#aebfc9", "--gray-dark": "#5f7280", "--white": "#ffffff", "--black": "#16222c" } },
    contrast: { label: "High Contrast Black", vars: { "--purple-deep": "#000000", "--purple": "#000000", "--purple-bright": "#3a3a3a", "--purple-mute": "#555555", "--gray": "#101010", "--gray-dark": "#666666", "--white": "#000000", "--black": "#ffffff" } }
  };
  function applyScheme(s) {
    var sch = SCHEMES[s.scheme] || SCHEMES.purple;
    var root = document.documentElement;
    for (var k in sch.vars) root.style.setProperty(k, sch.vars[k]);
    root.classList.toggle("cp-hc", s.scheme === "contrast");
    root.classList.toggle("cp-large", s.fontSize === "large");
  }

  /* ================= pointer schemes ================= */
  function arrowSvg(fill, stroke, size) {
    var sc = size / 32;
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<g transform="scale(' + sc + ')"><path d="M7 3 L7 25 L13 19.5 L16.5 28 L20 26.5 L16.5 18.5 L24 18.5 Z" fill="' +
      fill + '" stroke="' + stroke + '" stroke-width="1.6" stroke-linejoin="round"/></g></svg>';
  }
  function handSvg(fill, stroke, size) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<path d="M13 3 a2.6 2.6 0 0 1 5.2 0 v8 l6.5 2.2 a3 3 0 0 1 1.6 4 L22 26 a6 6 0 0 1-5.6 3.6 h-2.8 A7 7 0 0 1 8 24 V13 a2.4 2.4 0 0 1 4.8 0 V3 z" fill="' +
      fill + '" stroke="' + stroke + '" stroke-width="1.5" stroke-linejoin="round"/></svg>';
  }
  function ibeamSvg(color, size) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<path d="M11 5 h10 M16 5 v22 M11 27 h10" stroke="' + color + '" stroke-width="2.6" fill="none" stroke-linecap="round"/></svg>';
  }
  function moveSvg(fill, stroke, size) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<path d="M16 2 l4.5 6 h-3 v5 h5 l-6-4.5 6 4.5 v-5 h-3 z M16 30 l-4.5-6 h3 v-5 h-5 l6 4.5 -6-4.5 v5 h3 z M2 16 l6-4.5 v3 h5 v-5 l-4.5 6 4.5-6 v5 h-5 v3 z M30 16 l-6 4.5 v-3 h-5 v5 l4.5-6 -4.5 6 v-5 h5 v-3 z" fill="' +
      fill + '" stroke="' + stroke + '" stroke-width="1"/></svg>';
  }
  function hourglassSvg(fill, stroke, size) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<path d="M8 3 h16 M8 29 h16 M10 3 v4 l6 7 -6 7 v8 M22 3 v4 l-6 7 6 7 v8" stroke="' + stroke +
      '" stroke-width="2.2" fill="none" stroke-linecap="round"/>' +
      '<polygon points="12,7 20,7 16,13" fill="' + fill + '"/><polygon points="12,25 20,25 16,19" fill="' + fill + '"/></svg>';
  }
  function shardSvg(fill, stroke, size) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<polygon points="16,1.5 26,9.5 21.5,27 16,30.5 10.5,27 6,9.5" fill="' + fill + '" stroke="' + stroke + '" stroke-width="1.6"/>' +
      '<polyline points="16,1.5 16,30.5" stroke="' + stroke + '" stroke-width="0.9" opacity="0.85"/>' +
      '<polyline points="6,9.5 16,14 26,9.5" fill="none" stroke="' + stroke + '" stroke-width="0.9" opacity="0.85"/>' +
      '<polygon points="16,1.5 26,9.5 16,14" fill="#ffffff" opacity="0.35"/></svg>';
  }
  function pawSvg(fill, stroke, size) {
    return '<svg xmlns="http://www.w3.org/2000/svg" width="' + size + '" height="' + size + '" viewBox="0 0 32 32">' +
      '<g fill="' + fill + '" stroke="' + stroke + '" stroke-width="1.3">' +
      '<ellipse cx="16" cy="21" rx="7.5" ry="6"/><ellipse cx="6.5" cy="13" rx="3" ry="4.2"/>' +
      '<ellipse cx="12" cy="8.5" rx="3.2" ry="4.6"/><ellipse cx="20" cy="8.5" rx="3.2" ry="4.6"/>' +
      '<ellipse cx="25.5" cy="13" rx="3" ry="4.2"/></g></svg>';
  }
  var POINTERS = {
    standard: { label: "Windows Standard", fill: "#ffffff", stroke: "#000000", size: 32, shape: "arrow", trail: "#808080" },
    purple:   { label: "ModelNet Purple", fill: "#8a2be2", stroke: "#ffffff", size: 32, shape: "arrow", trail: "#a04dff" },
    inverted: { label: "Inverted", fill: "#000000", stroke: "#ffffff", size: 32, shape: "arrow", trail: "#333333" },
    large:    { label: "Large", fill: "#ffffff", stroke: "#000000", size: 48, shape: "arrow", trail: "#808080" },
    shard:    { label: "Shard Pointer", fill: "#a04dff", stroke: "#e0c0ff", size: 32, shape: "shard", trail: "#d633ff" },
    paw:      { label: "Dinu Paw", fill: "#8a2be2", stroke: "#e0c0ff", size: 32, shape: "paw", trail: "#c88aff" }
  };
  function cursorSvgs(key) {
    var p = POINTERS[key] || POINTERS.purple;
    var def = p.shape === "shard" ? shardSvg(p.fill, p.stroke, p.size)
      : p.shape === "paw" ? pawSvg(p.fill, p.stroke, p.size)
      : arrowSvg(p.fill, p.stroke, p.size);
    return {
      def: def, pointer: handSvg(p.fill, p.stroke, p.size),
      text: ibeamSvg(p.shape === "arrow" && p.fill === "#ffffff" ? "#000000" : p.fill, p.size),
      move: moveSvg(p.fill, p.stroke, p.size),
      wait: hourglassSvg(p.fill, p.stroke, p.size),
      hot: p.shape === "paw" ? "16 16" : p.shape === "shard" ? "16 2" : (p.size === 48 ? "10 5" : "7 3")
    };
  }
  var cursorStyleEl = null;
  function applyPointer(s) {
    var c = cursorSvgs(s.pointer);
    if (!cursorStyleEl) {
      cursorStyleEl = document.createElement("style");
      cursorStyleEl.id = "cp-cursor-style";
      document.head.appendChild(cursorStyleEl);
    }
    cursorStyleEl.textContent =
      "body, #desktop, .window, #taskbar { cursor: " + svgUri(c.def) + " " + c.hot + ", auto; }" +
      "body button, body a, body .desktop-icon, body .sm-item, body select, body .cp-cpicon, body label.cp-check { cursor: " +
        svgUri(c.pointer) + " 15 3, pointer; }" +
      "body input[type='text'], body input[type='number'], body textarea, body pre, body .txtfile { cursor: " +
        svgUri(c.text) + " 16 16, text; }" +
      "body .titlebar { cursor: " + svgUri(c.move) + " 16 16, move; }" +
      "body .cp-wait, body [aria-busy='true'] { cursor: " + svgUri(c.wait) + " 16 16, wait; }";
  }

  /* ================= pointer trail ================= */
  var trailCanvas = null, trailCtx = null, trailPts = [], trailRAF = 0, lastTrailPos = null;
  var live = clone(S); // whatever is currently previewed/applied
  function ensureTrailCanvas() {
    if (trailCanvas) return;
    trailCanvas = document.createElement("canvas");
    trailCanvas.id = "cp-trail";
    trailCanvas.setAttribute("aria-hidden", "true");
    document.body.appendChild(trailCanvas);
    trailCtx = trailCanvas.getContext("2d");
    sizeTrail();
    window.addEventListener("resize", sizeTrail);
  }
  function sizeTrail() {
    if (!trailCanvas) return;
    trailCanvas.width = window.innerWidth;
    trailCanvas.height = window.innerHeight;
  }
  function drawGhost(x, y, alpha, color, shape) {
    var g = trailCtx;
    g.save();
    g.translate(x, y);
    g.globalAlpha = alpha;
    g.fillStyle = color;
    g.strokeStyle = "rgba(255,255,255," + (alpha * 0.9) + ")";
    g.lineWidth = 1;
    g.beginPath();
    if (shape === "shard") {
      g.moveTo(0, -14); g.lineTo(9, -6); g.lineTo(5, 11); g.lineTo(0, 15); g.lineTo(-5, 11); g.lineTo(-9, -6);
    } else if (shape === "paw") {
      g.ellipse(0, 4, 7, 5.5, 0, 0, Math.PI * 2);
      g.moveTo(-9, -3); g.ellipse(-9, -3, 2.8, 4, 0, 0, Math.PI * 2);
      g.moveTo(-3.5, -8); g.ellipse(-3.5, -8, 3, 4.4, 0, 0, Math.PI * 2);
      g.moveTo(3.5, -8); g.ellipse(3.5, -8, 3, 4.4, 0, 0, Math.PI * 2);
      g.moveTo(9, -3); g.ellipse(9, -3, 2.8, 4, 0, 0, Math.PI * 2);
    } else {
      g.moveTo(0, 0); g.lineTo(0, 20); g.lineTo(5.5, 15); g.lineTo(8.5, 23);
      g.lineTo(11.5, 21.5); g.lineTo(8.5, 14); g.lineTo(15, 14);
    }
    g.closePath(); g.fill(); g.stroke();
    g.restore();
  }
  function trailLoop() {
    trailRAF = 0;
    if (!trailCtx) return;
    var now = performance.now();
    trailPts = trailPts.filter(function (p) { return now - p.t < 650; });
    trailCtx.clearRect(0, 0, trailCanvas.width, trailCanvas.height);
    var p = POINTERS[live.pointer] || POINTERS.purple;
    var n = Math.min(trailPts.length, Math.max(1, live.trailLen | 0));
    for (var i = n - 1; i >= 0; i--) {
      var pt = trailPts[i];
      var age = (now - pt.t) / 650;
      var alpha = (1 - i / (n + 1)) * (1 - age) * 0.75;
      if (alpha > 0.02) drawGhost(pt.x, pt.y, alpha, p.trail, p.shape);
    }
    if (trailPts.length && live.trail) trailRAF = requestAnimationFrame(trailLoop);
    else if (trailCtx) trailCtx.clearRect(0, 0, trailCanvas.width, trailCanvas.height);
  }
  function onTrailMove(e) {
    if (!live.trail) return;
    ensureTrailCanvas();
    var x = e.clientX, y = e.clientY;
    if (x === undefined && e.touches && e.touches[0]) { x = e.touches[0].clientX; y = e.touches[0].clientY; }
    if (x === undefined) return;
    var spacing = Math.max(3, 16 - (live.speed | 0)); // faster pointer = denser ghosts
    if (lastTrailPos && Math.hypot(x - lastTrailPos.x, y - lastTrailPos.y) < spacing) return;
    lastTrailPos = { x: x, y: y };
    trailPts.unshift({ x: x, y: y, t: performance.now() });
    var cap = Math.max(1, live.trailLen | 0);
    if (trailPts.length > cap) trailPts.length = cap;
    if (!trailRAF) trailRAF = requestAnimationFrame(trailLoop);
  }
  document.addEventListener("pointermove", onTrailMove, { passive: true });
  document.addEventListener("touchmove", onTrailMove, { passive: true });

  /* ================= sounds ================= */
  var audioCtx = null;
  var SOUNDS = {
    asterisk:     { label: "Asterisk", notes: [[880, 0, 0.12, "sine"], [1318, 0.1, 0.18, "sine"]] },
    critical:     { label: "Critical Stop", notes: [[196, 0, 0.22, "square"], [147, 0.2, 0.3, "square"]] },
    beep:         { label: "Default Beep", notes: [[880, 0, 0.16, "sine"]] },
    exclamation:  { label: "Exclamation", notes: [[659, 0, 0.12, "triangle"], [988, 0.11, 0.2, "triangle"]] },
    start:        { label: "Start ModelNet95", notes: [[523, 0, 0.14, "sine"], [659, 0.12, 0.14, "sine"], [784, 0.24, 0.14, "sine"], [1046, 0.36, 0.3, "sine"]] },
    exit:         { label: "Exit ModelNet95", notes: [[1046, 0, 0.14, "sine"], [784, 0.12, 0.14, "sine"], [523, 0.24, 0.3, "sine"]] },
    shard:        { label: "Shard Chime", notes: [[1568, 0, 0.2, "sine"], [2093, 0.08, 0.28, "sine"]] }
  };
  function ding(type, force) {
    try {
      if (!force && (live.mute || live.soundScheme === "none")) return;
      var alias = { startup: "start", error: "critical", click: "beep", shutdown: "exit" };
      var def = SOUNDS[type] || SOUNDS[alias[type]] || SOUNDS.beep;
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      // never create a context before a user gesture (autoplay warning + suspended ctx)
      if (!audioCtx && navigator.userActivation && !navigator.userActivation.hasBeenActive) return;
      if (!audioCtx) audioCtx = new AC();
      if (audioCtx.state === "suspended") audioCtx.resume();
      var t0 = audioCtx.currentTime + 0.01;
      var vol = Math.max(0, Math.min(1, (live.volume | 0) / 100)) * 0.22;
      def.notes.forEach(function (n) {
        var osc = audioCtx.createOscillator(), gain = audioCtx.createGain();
        osc.type = n[3]; osc.frequency.value = n[0];
        gain.gain.setValueAtTime(0.0001, t0 + n[1]);
        gain.gain.exponentialRampToValueAtTime(Math.max(0.0002, vol), t0 + n[1] + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, t0 + n[1] + n[2]);
        osc.connect(gain); gain.connect(audioCtx.destination);
        osc.start(t0 + n[1]); osc.stop(t0 + n[1] + n[2] + 0.05);
      });
    } catch (e) { /* audio is decoration, never fatal */ }
  }

  /* ================= screen saver ================= */
  var saverEl = null, saverRAF = 0, saverStart = 0, saverPos = null, idleTimer = 0;
  var SAVERS = {
    none: "(None)", starfield: "Starfield Simulation", pipes: "3D Pipes",
    shards: "Flying Shards", marquee: "Scrolling Marquee", blank: "Blank Screen"
  };
  function stopSaver() {
    if (saverRAF) cancelAnimationFrame(saverRAF);
    saverRAF = 0;
    if (saverEl) { saverEl.remove(); saverEl = null; }
    resetIdle();
  }
  function startSaver(type) {
    if (!type || type === "none" || saverEl) return;
    saverEl = document.createElement("div");
    saverEl.id = "cp-saver";
    saverEl.innerHTML = '<canvas id="cp-saver-canvas"></canvas>' +
      (type === "marquee" ? '<div id="cp-saver-marquee">MODELNET STATE — two weeks, absolutely</div>' : "") +
      '<div id="cp-saver-hint">move / tap / press any key to wake</div>';
    document.body.appendChild(saverEl);
    saverStart = performance.now(); saverPos = null;
    var cv = saverEl.querySelector("canvas");
    var g = cv.getContext("2d");
    cv.width = window.innerWidth; cv.height = window.innerHeight;
    var W = cv.width, H = cv.height, t = 0;
    var stars = [], shards = [], pipes = [], i;
    for (i = 0; i < 220; i++) stars.push({ x: Math.random() * 2 - 1, y: Math.random() * 2 - 1, z: Math.random() });
    for (i = 0; i < 42; i++) shards.push({ x: Math.random() * W, y: Math.random() * H, s: 6 + Math.random() * 22,
      v: 0.4 + Math.random() * 1.6, r: Math.random() * 6.28, vr: (Math.random() - 0.5) * 0.03 });
    var pipeColors = ["#8a2be2", "#d633ff", "#008080", "#c0c0c0", "#0000c0", "#c00000"];
    for (i = 0; i < 5; i++) pipes.push({ x: Math.random() * W, y: Math.random() * H,
      dx: [14, -14, 0, 0][i % 4], dy: [0, 0, 14, -14][i % 4], c: pipeColors[i % pipeColors.length], n: 0 });
    var mq = saverEl.querySelector("#cp-saver-marquee");
    var mqX = W, mqY = H * 0.42, mqVY = 0.7;
    g.fillStyle = "#000"; g.fillRect(0, 0, W, H);
    function frame() {
      if (!saverEl) return;
      t++;
      if (type === "starfield") {
        g.fillStyle = "rgba(0,0,10,0.35)"; g.fillRect(0, 0, W, H);
        stars.forEach(function (st) {
          st.z -= 0.008; if (st.z <= 0.02) { st.z = 1; st.x = Math.random() * 2 - 1; st.y = Math.random() * 2 - 1; }
          var px = W / 2 + st.x / st.z * W * 0.42, py = H / 2 + st.y / st.z * H * 0.42;
          var r = Math.max(0.6, (1 - st.z) * 3.2);
          g.fillStyle = st.z < 0.35 ? "#e0c0ff" : "#8a7bb8";
          g.beginPath(); g.arc(px, py, r, 0, 6.29); g.fill();
        });
      } else if (type === "pipes") {
        if (t % 900 === 0) { g.fillStyle = "#000"; g.fillRect(0, 0, W, H); }
        pipes.forEach(function (p) {
          var nx = p.x + p.dx, ny = p.y + p.dy;
          g.strokeStyle = p.c; g.lineWidth = 11; g.lineCap = "round";
          g.beginPath(); g.moveTo(p.x, p.y); g.lineTo(nx, ny); g.stroke();
          g.strokeStyle = "rgba(255,255,255,0.35)"; g.lineWidth = 3;
          g.beginPath(); g.moveTo(p.x - 2, p.y - 2); g.lineTo(nx - 2, ny - 2); g.stroke();
          p.x = nx; p.y = ny; p.n++;
          if (p.n > 6 + Math.random() * 14 || p.x < 0 || p.x > W || p.y < 0 || p.y > H) {
            p.n = 0;
            var dirs = [[14, 0], [-14, 0], [0, 14], [0, -14]];
            var d = dirs[(Math.random() * 4) | 0]; p.dx = d[0]; p.dy = d[1];
            g.fillStyle = p.c; g.beginPath(); g.arc(p.x, p.y, 8, 0, 6.29); g.fill();
            if (p.x < 0 || p.x > W || p.y < 0 || p.y > H) { p.x = Math.random() * W; p.y = Math.random() * H; }
          }
        });
      } else if (type === "shards") {
        g.fillStyle = "rgba(10,0,24,0.4)"; g.fillRect(0, 0, W, H);
        shards.forEach(function (sh) {
          sh.y += sh.v; sh.r += sh.vr; sh.x += Math.sin(t / 40 + sh.s) * 0.4;
          if (sh.y > H + 40) { sh.y = -40; sh.x = Math.random() * W; }
          g.save(); g.translate(sh.x, sh.y); g.rotate(sh.r);
          g.fillStyle = "rgba(138,43,226,0.85)"; g.strokeStyle = "#e0c0ff"; g.lineWidth = 1;
          g.beginPath();
          g.moveTo(0, -sh.s); g.lineTo(sh.s * 0.62, -sh.s * 0.35); g.lineTo(sh.s * 0.34, sh.s * 0.8);
          g.lineTo(0, sh.s); g.lineTo(-sh.s * 0.34, sh.s * 0.8); g.lineTo(-sh.s * 0.62, -sh.s * 0.35);
          g.closePath(); g.fill(); g.stroke();
          g.beginPath(); g.moveTo(0, -sh.s); g.lineTo(0, sh.s); g.stroke();
          g.restore();
        });
      } else if (type === "marquee" && mq) {
        g.fillStyle = "#000"; g.fillRect(0, 0, W, H);
        mqX -= 3.2; mqY += mqVY;
        if (mqY < 30 || mqY > H - 90) mqVY = -mqVY;
        if (mqX < -mq.offsetWidth - 40) mqX = W + 40;
        mq.style.transform = "translate(" + mqX + "px," + mqY + "px)";
      }
      saverRAF = requestAnimationFrame(frame);
    }
    if (type !== "blank") saverRAF = requestAnimationFrame(frame);
  }
  function resetIdle() {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = 0;
    if (S.saver && S.saver !== "none" && !saverEl) {
      var mins = Math.max(0.05, parseFloat(S.saverWait) || 5);
      idleTimer = setTimeout(function () { startSaver(S.saver); }, mins * 60000);
    }
  }
  ["pointerdown", "keydown", "touchstart", "wheel"].forEach(function (ev) {
    document.addEventListener(ev, function () {
      if (saverEl && performance.now() - saverStart > 400) stopSaver();
      else if (!saverEl) resetIdle();
    }, { passive: true });
  });
  document.addEventListener("pointermove", function (e) {
    if (saverEl) {
      if (!saverPos) { saverPos = { x: e.clientX, y: e.clientY }; return; }
      if (performance.now() - saverStart > 400 &&
          Math.hypot(e.clientX - saverPos.x, e.clientY - saverPos.y) > 6) stopSaver();
    }
  }, { passive: true });

  /* ================= apply everything ================= */
  function applyAll(s) {
    live = clone(s);
    paintBg($("desktop"), s);
    paintBg($("cp-preview-screen"), s);
    applyScheme(s);
    applyPointer(s);
    if (s.trail) ensureTrailCanvas();
    else { trailPts = []; if (trailCtx && trailCanvas) trailCtx.clearRect(0, 0, trailCanvas.width, trailCanvas.height); }
    document.body.dataset.cpHanded = s.handed;
  }

  /* ================= window factory ================= */
  function makeWindow(id, title, width, left, top, statusHtml) {
    var win = document.createElement("div");
    win.className = "window cp-win";
    win.id = id;
    win.hidden = true;
    win.style.width = width + "px";
    win.style.setProperty("--cp-left", left + "px");
    win.style.setProperty("--cp-top", top + "px");
    win.innerHTML =
      '<div class="titlebar"><span class="tb-title">' + esc(title) + '</span>' +
      '<span class="tb-btns"><button class="tb-btn tb-min" title="Minimize">_</button>' +
      '<button class="tb-btn tb-max" title="Maximize">&#9634;</button>' +
      '<button class="tb-btn tb-close" title="Close">&#10005;</button></span></div>' +
      '<div class="window-body cp-body"></div>' +
      (statusHtml ? '<div class="statusbar">' + statusHtml + "</div>" : "");
    $("desktop").appendChild(win);

    var bc = win.querySelector(".tb-close"), bm = win.querySelector(".tb-min"), bx = win.querySelector(".tb-max");
    var tb = win.querySelector(".titlebar");
    if (bc) bc.addEventListener("click", function (e) {
      e.stopPropagation();
      if (win._cpCancel) win._cpCancel(); // X = Cancel for applets
      API.closeWindow(win);
    });
    if (bm) bm.addEventListener("click", function (e) { e.stopPropagation(); API.minimizeWindow(win); });
    if (bx) bx.addEventListener("click", function (e) { e.stopPropagation(); API.toggleMaximize(win); });
    win.addEventListener("mousedown", function () { API.focusWindow(win); });
    tb.addEventListener("dblclick", function (e) {
      if (e.target.closest && e.target.closest(".tb-btn")) return;
      API.toggleMaximize(win);
    });
    function dragStart(cx, cy) {
      var rect = win.getBoundingClientRect();
      win.classList.add("dragged");
      win.style.width = rect.width + "px"; win.style.right = "auto";
      win.style.left = rect.left + "px"; win.style.top = rect.top + "px";
      return { dx: cx - rect.left, dy: cy - rect.top, w: rect.width };
    }
    tb.addEventListener("mousedown", function (e) {
      if ((e.target.closest && e.target.closest(".tb-btn")) || win.classList.contains("maximized")) return;
      e.preventDefault();
      var d = dragStart(e.clientX, e.clientY);
      function move(ev) {
        win.style.left = Math.min(Math.max(ev.clientX - d.dx, -d.w + 60), window.innerWidth - 60) + "px";
        win.style.top = Math.min(Math.max(ev.clientY - d.dy, 0), window.innerHeight - 60) + "px";
      }
      function up() {
        document.removeEventListener("mousemove", move);
        document.removeEventListener("mouseup", up);
      }
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
    });
    tb.addEventListener("touchstart", function (e) {
      if ((e.target.closest && e.target.closest(".tb-btn")) || win.classList.contains("maximized")) return;
      var t = e.touches[0];
      var d = dragStart(t.clientX, t.clientY);
      function move(ev) {
        var tt = ev.touches[0];
        win.style.left = Math.max(0, tt.clientX - d.dx) + "px";
        win.style.top = Math.max(0, tt.clientY - d.dy) + "px";
        ev.preventDefault();
      }
      function up() {
        document.removeEventListener("touchmove", move);
        document.removeEventListener("touchend", up);
      }
      document.addEventListener("touchmove", move, { passive: false });
      document.addEventListener("touchend", up);
    }, { passive: true });
    return win;
  }

  /* ---- applet plumbing: draft / snapshot / OK-Cancel-Apply ---- */
  function applet(id, title, width, left, top, statusHtml, render, onAction) {
    var win = makeWindow(id, title, width, left, top, statusHtml);
    var body = win.querySelector(".cp-body");
    var state = { draft: clone(S), snapshot: clone(S), tab: null, extra: {} };
    win._cpState = state;

    function rerender() {
      body.innerHTML = render(state);
      if (state.afterRender) state.afterRender(body, state);
    }
    state.rerender = rerender;
    function open(tab) {
      state.draft = clone(S);
      state.snapshot = clone(S);
      if (tab) state.tab = tab;
      rerender();
      applyAll(state.draft);
      API.openWindow(id);
    }
    function commit() {
      S = clone(state.draft);
      state.snapshot = clone(S);
      saveSettings();
      applyAll(S);
      resetIdle();
    }
    function revert() {
      state.draft = clone(state.snapshot);
      applyAll(state.snapshot);
      rerender();
    }
    win._cpCancel = revert;
    win._cpOpen = open;

    body.addEventListener("click", function (e) {
      var tabBtn = e.target.closest ? e.target.closest("[data-cptab]") : null;
      if (tabBtn) { state.tab = tabBtn.getAttribute("data-cptab"); rerender(); ding("beep"); return; }
      var act = e.target.closest ? e.target.closest("[data-act]") : null;
      if (!act) return;
      var a = act.getAttribute("data-act");
      if (a === "ok") { commit(); API.closeWindow(win); ding("asterisk"); }
      else if (a === "apply") { commit(); ding("asterisk"); }
      else if (a === "cancel") { revert(); API.closeWindow(win); }
      else if (onAction) onAction(a, act, state, e);
    });
    function onField(e) {
      var el = e.target;
      var key = el.getAttribute && el.getAttribute("data-set");
      if (!key) return;
      var isRange = el.type === "range" || el.type === "number";
      if (isRange && e.type !== "input") return;
      if (!isRange && e.type !== "change") return;
      var val;
      if (el.type === "checkbox") val = el.checked;
      else if (isRange) val = parseFloat(el.value);
      else val = el.value;
      var prev = state.draft[key];
      state.draft[key] = val;
      applyAll(state.draft);
      // live value labels + previews without a full rerender (keeps slider drags alive)
      var lbl = body.querySelector('[data-val-for="' + key + '"]');
      if (lbl) lbl.textContent = lbl.getAttribute("data-fmt") === "min" ? val + " min" : String(val);
      if (state.onField) state.onField(key, val, prev, body, state, el);
    }
    body.addEventListener("input", onField);
    body.addEventListener("change", onField);
    return { win: win, open: open, state: state };
  }

  /* ---- shared fragments ---- */
  function tabsHtml(tabs, active) {
    return '<div class="cp-tabs" role="tablist">' + tabs.map(function (t) {
      return '<button type="button" role="tab" data-cptab="' + t[0] + '" class="cp-tab' +
        (t[0] === active ? " cp-tab-active" : "") + '">' + esc(t[1]) + "</button>";
    }).join("") + "</div>";
  }
  function okRow() {
    return '<div class="cp-okrow">' +
      '<button type="button" class="win95-btn win95-btn-primary" data-act="ok">OK</button>' +
      '<button type="button" class="win95-btn" data-act="cancel">Cancel</button>' +
      '<button type="button" class="win95-btn" data-act="apply">Apply</button></div>';
  }
  function optionsHtml(map, current) {
    return Object.keys(map).map(function (k) {
      var label = typeof map[k] === "string" ? map[k] : map[k].label;
      return '<option value="' + k + '"' + (k === current ? " selected" : "") + ">" + esc(label) + "</option>";
    }).join("");
  }
  function radioHtml(name, val, current, label) {
    return '<label class="cp-check"><input type="radio" name="' + name + '" value="' + val +
      '" data-set="' + name + '"' + (val === current ? " checked" : "") + "> " + esc(label) + "</label>";
  }
  function checkHtml(key, current, label, extra) {
    return '<label class="cp-check"><input type="checkbox" data-set="' + key + '"' +
      (current ? " checked" : "") + (extra || "") + "> " + esc(label) + "</label>";
  }
  function sliderHtml(key, val, min, max, step, leftLbl, rightLbl, fmt) {
    return '<div class="cp-slider-row"><span class="cp-slider-end">' + esc(leftLbl) + "</span>" +
      '<input type="range" class="cp-range" data-set="' + key + '" min="' + min + '" max="' + max +
      '" step="' + step + '" value="' + val + '">' +
      '<span class="cp-slider-end">' + esc(rightLbl) + "</span>" +
      '<span class="cp-slider-val" data-val-for="' + key + '"' + (fmt ? ' data-fmt="' + fmt + '"' : "") + ">" +
      (fmt === "min" ? val + " min" : val) + "</span></div>";
  }
  function monitorHtml() {
    return '<div class="cp-monitor"><div class="cp-monitor-screen" id="cp-preview-screen">' +
      '<div class="cp-mini-icons"><span></span><span></span><span></span></div>' +
      '<div class="cp-mini-win"><div class="cp-mini-title">ModelNet95</div><div class="cp-mini-body">1071</div></div>' +
      '<div class="cp-mini-task"><b>Start</b><span></span></div>' +
      '</div><div class="cp-monitor-neck"></div><div class="cp-monitor-base"></div></div>';
  }

  /* ================= 1. Control Panel ================= */
  var CP_ITEMS = [
    { key: "display", glyph: "&#128421;", label: "Display" },
    { key: "mouse", glyph: "&#128432;", label: "Mouse" },
    { key: "sounds", glyph: "&#128266;", label: "Sounds" },
    { key: "datetime", glyph: "&#128336;", label: "Date/Time" },
    { key: "system", glyph: "&#128187;", label: "System" },
    { key: "addremove", glyph: "&#128230;", label: "Add/Remove Programs" },
    { key: "fonts", glyph: "&#128292;", label: "Fonts" },
    { key: "network", glyph: "&#127760;", label: "Network" },
    { key: "passwords", glyph: "&#128273;", label: "Passwords" }
  ];
  var cpWin = makeWindow("win-controlpanel", "Control Panel", 470, 205, 26,
    "<span>5 applet(s) &middot; 9 object(s)</span><span class=\"status-right\">C:\\MODELNET\\CONTROL</span>");
  cpWin.querySelector(".cp-body").innerHTML =
    '<div class="cp-menubar"><span><u>F</u>ile</span><span><u>E</u>dit</span><span><u>V</u>iew</span><span><u>H</u>elp</span></div>' +
    '<div class="cp-grid">' + CP_ITEMS.map(function (it) {
      return '<button type="button" class="cp-cpicon" data-cp="' + it.key + '">' +
        '<span class="cp-cpicon-glyph">' + it.glyph + '</span>' +
        '<span class="cp-cpicon-label">' + esc(it.label) + "</span></button>";
    }).join("") + "</div>" +
    '<div class="hint">Double-click (or single-click — this is ModelNet95, we are not animals) an icon to open its settings. ' +
    "Everything applies live and is remembered on this device.</div>";
  cpWin.querySelector(".cp-body").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-cp]") : null;
    if (!b) return;
    openApplet(b.getAttribute("data-cp"));
  });

  /* ================= 2. Display Properties ================= */
  var AREAS = ["640 by 480 pixels", "800 by 600 pixels", "1024 by 768 pixels", "1280 by 1024 pixels", "1920 by 1080 pixels"];
  var displayApp = applet("win-display", "Display Properties", 545, 295, 62,
    "<span>Display</span><span class=\"status-right\">ModelNet95</span>",
    function (state) {
      var d = state.draft, tab = state.tab || "background";
      var h = tabsHtml([["background", "Background"], ["saver", "Screen Saver"],
        ["appearance", "Appearance"], ["settings", "Settings"]], tab);
      h += '<div class="cp-tabpage">';
      if (tab === "background") {
        h += monitorHtml();
        h += '<div class="cp-cols"><fieldset class="cp-group"><legend>Wallpaper</legend>' +
          '<select class="cp-listbox" size="8" data-set="wallpaper" aria-label="Wallpaper">' +
          optionsHtml(WALLPAPERS, d.wallpaper) + "</select>" +
          '<div class="cp-mode-row"><span>Display:</span>' +
          radioHtml("bgMode", "center", d.bgMode, "Center") +
          radioHtml("bgMode", "tile", d.bgMode, "Tile") +
          radioHtml("bgMode", "stretch", d.bgMode, "Stretch") + "</div></fieldset>" +
          '<fieldset class="cp-group"><legend>Pattern</legend>' +
          '<select class="cp-listbox" size="5" data-set="pattern" aria-label="Pattern">' +
          optionsHtml(PATTERNS, d.pattern) + "</select>" +
          '<div class="hint">Patterns tile over the wallpaper, ' +
          "like it is 1995 and we have 256 colors and no regrets.</div></fieldset></div>";
      } else if (tab === "saver") {
        h += monitorHtml();
        h += '<fieldset class="cp-group"><legend>Screen Saver</legend>' +
          '<select class="cp-listbox" size="6" data-set="saver" aria-label="Screen saver">' +
          optionsHtml(SAVERS, d.saver) + "</select>" +
          '<div class="cp-row"><label>Wait: <input type="number" class="win-input cp-num" data-set="saverWait" min="1" max="120" step="1" value="' +
          esc(d.saverWait) + '"> minutes</label>' +
          '<button type="button" class="win95-btn" data-act="preview-saver">Preview</button></div>' +
          '<label class="cp-check cp-disabled"><input type="checkbox" disabled> Password protected ' +
          '<span class="hint">(greyed out: no passwords exist here)</span></label>' +
          '<div class="hint">The saver also starts on its own after the wait, if you stop touching things. ' +
          "Any key, tap, or mouse move wakes it.</div></fieldset>";
      } else if (tab === "appearance") {
        h += monitorHtml();
        h += '<div class="cp-cols"><fieldset class="cp-group"><legend>Scheme</legend>' +
          '<select class="cp-listbox" size="6" data-set="scheme" aria-label="Color scheme">' +
          optionsHtml(SCHEMES, d.scheme) + "</select></fieldset>" +
          '<fieldset class="cp-group"><legend>Font size</legend>' +
          radioHtml("fontSize", "normal", d.fontSize, "Normal fonts") +
          radioHtml("fontSize", "large", d.fontSize, "Large fonts") +
          '<div class="hint">Hotdog Stand is an homage. You were warned. ' +
          "High Contrast Black means it.</div></fieldset></div>";
      } else {
        h += monitorHtml();
        h += '<fieldset class="cp-group"><legend>Display</legend>' +
          '<div class="cp-row"><label>Color palette: <select class="win-input" data-set="palette">' +
          optionsHtml({ "16": "16 colors", "256": "256 colors", "16bit": "High Color (16 bit)", "24bit": "True Color (24 bit)" }, d.palette) +
          "</select></label></div>" +
          '<div class="cp-row"><span>Desktop area</span></div>' +
          sliderHtml("deskArea", d.deskArea, 0, 4, 1, "Less", "More") +
          '<div class="cp-area-label" id="cp-area-label">' + esc(AREAS[d.deskArea] || AREAS[2]) + "</div>" +
          '<div class="hint">Adapter: ModelNet Virtual Shard Adapter, 1071 MB. ' +
          "Monitor: Plug and Pray.</div></fieldset>";
      }
      h += "</div>" + okRow();
      return h;
    },
    function (a, el, state) {
      if (a === "preview-saver") {
        if (!state.draft.saver || state.draft.saver === "none") {
          API.dlg("Screen Saver", "No screen saver is selected. Pick one first — Starfield is a classic for a reason.");
        } else startSaver(state.draft.saver);
      }
    });
  displayApp.state.onField = function (key, val, prev, body) {
    if (key === "deskArea") {
      var lbl = body.querySelector("#cp-area-label");
      if (lbl) lbl.textContent = AREAS[val] || "";
      if (val !== prev) {
        API.dlg("Display Properties",
          "Your new desktop area (" + (AREAS[val] || val) + ") will take effect after you restart ModelNet95.\n\n" +
          "There is no restart. The state is immutable. The setting is saved anyway, as a treat.");
      }
    }
    if (key === "palette" && val === "16") {
      API.dlg("Display Properties", "16 colors? Bold. The purple has been notified and is pretending not to care.");
    }
  };
  displayApp.state.afterRender = function () { paintBg($("cp-preview-screen"), displayApp.state.draft); };

  /* ================= 3. Mouse Properties ================= */
  var mouseApp = applet("win-mouse", "Mouse Properties", 510, 335, 104,
    "<span>Mouse</span><span class=\"status-right\">PS/2 Shard Port</span>",
    function (state) {
      var d = state.draft, tab = state.tab || "pointers";
      var h = tabsHtml([["buttons", "Buttons"], ["pointers", "Pointers"], ["motion", "Motion"]], tab);
      h += '<div class="cp-tabpage">';
      if (tab === "buttons") {
        h += '<fieldset class="cp-group"><legend>Button configuration</legend>' +
          radioHtml("handed", "right", d.handed, "Right-handed") +
          radioHtml("handed", "left", d.handed, "Left-handed") +
          '<div class="hint" id="cp-handed-note">' +
          (d.handed === "left"
            ? "Left-handed: primary and context buttons are swapped in spirit. The context menu lane has been informed."
            : "Right-handed: the classic. Left click opens, right click schemes.") +
          "</div></fieldset>" +
          '<fieldset class="cp-group"><legend>Double-click speed</legend>' +
          sliderHtml("dblSpeed", d.dblSpeed, 1, 10, 1, "Slow", "Fast") +
          '<div class="cp-dbltest"><button type="button" class="cp-folder" data-act="folder-test" aria-label="Double-click test folder">' +
          '<span class="cp-folder-glyph" id="cp-folder-glyph">&#128193;</span>' +
          '<span>Test folder</span></button>' +
          '<span class="hint" id="cp-folder-msg">Double-click the folder to test. It opens if you are fast enough.</span></div>' +
          "</fieldset>";
      } else if (tab === "pointers") {
        var c = cursorSvgs(d.pointer);
        var roles = [["Normal Select", c.def], ["Link Select", c.pointer], ["Text Select", c.text],
          ["Move", c.move], ["Busy", c.wait]];
        h += '<div class="cp-cols"><fieldset class="cp-group"><legend>Scheme</legend>' +
          '<select class="cp-listbox" size="6" data-set="pointer" aria-label="Pointer scheme">' +
          optionsHtml(POINTERS, d.pointer) + "</select>" +
          '<div class="hint">Applies everywhere, live: desktop, windows, buttons, links, text, titlebars.</div></fieldset>' +
          '<fieldset class="cp-group"><legend>Preview</legend><div class="cp-pointer-preview">' +
          roles.map(function (r) {
            return '<div class="cp-pointer-row"><img alt="" width="30" height="30" src="' + svgImg(r[1]) +
              '"><span>' + esc(r[0]) + "</span></div>";
          }).join("") + "</div></fieldset></div>";
      } else {
        h += '<fieldset class="cp-group"><legend>Pointer speed</legend>' +
          sliderHtml("speed", d.speed, 1, 10, 1, "Slow", "Fast") +
          '<div class="cp-testpad" id="cp-testpad"><div class="cp-testdot" id="cp-testdot"></div>' +
          '<span class="cp-testpad-label">test pad — move here, the shard follows at your speed</span></div>' +
          "</fieldset>" +
          '<fieldset class="cp-group"><legend>Pointer trail</legend>' +
          checkHtml("trail", d.trail, "Show pointer trails") +
          '<div class="cp-row"><span>Trail length</span></div>' +
          sliderHtml("trailLen", d.trailLen, 1, 20, 1, "Short", "Long") +
          '<div class="hint">Real fading ghosts follow your cursor across the whole desktop. ' +
          "Length is the ghost count. Try Shard Pointer + Long. You are welcome.</div></fieldset>" +
          '<fieldset class="cp-group"><legend>Snap To</legend>' +
          checkHtml("snap", d.snap, "Snap to default button in dialog boxes") +
          "</fieldset>";
      }
      h += "</div>" + okRow();
      return h;
    },
    function (a, el, state) {
      if (a === "folder-test") {
        var now = performance.now();
        var glyph = $("cp-folder-glyph"), msg = $("cp-folder-msg");
        var threshold = 950 - (state.draft.dblSpeed | 0) * 75;
        if (state.extra.lastFolder && now - state.extra.lastFolder <= threshold) {
          state.extra.open = !state.extra.open;
          if (glyph) glyph.innerHTML = state.extra.open ? "&#128194;" : "&#128193;";
          if (msg) msg.textContent = (state.extra.open ? "Opened" : "Closed") + "! That double-click took " +
            Math.round(now - state.extra.lastFolder) + " ms (threshold " + threshold + " ms).";
          ding(state.extra.open ? "asterisk" : "beep");
          state.extra.lastFolder = 0;
        } else {
          state.extra.lastFolder = now;
          if (msg) msg.textContent = "One click. Again, faster — within " + threshold + " ms.";
        }
      }
    });
  mouseApp.state.onField = function (key, val, prev, body, state) {
    if (key === "pointer") state.rerender(); // refresh preview glyphs
    if (key === "handed") {
      var note = body.querySelector("#cp-handed-note");
      if (note) note.textContent = val === "left"
        ? "Left-handed: primary and context buttons are swapped in spirit. The context menu lane has been informed."
        : "Right-handed: the classic. Left click opens, right click schemes.";
    }
    if (key === "snap" && val) {
      API.dlg("Mouse Properties",
        "Snap To is on. Your pointer will now leap to the default button in every dialog.\n\n" +
        "It will not, because teleporting cursors are a crime against the shard. The checkbox is saved, though.");
    }
  };
  mouseApp.state.afterRender = function (body, state) {
    var pad = body.querySelector("#cp-testpad"), dot = body.querySelector("#cp-testdot");
    if (!pad || !dot) return;
    var tx = 40, ty = 30, x = 40, y = 30, raf = 0;
    function stepDot() {
      raf = 0;
      var f = 0.04 + (state.draft.speed | 0) * 0.045; // speed = follow stiffness
      x += (tx - x) * f; y += (ty - y) * f;
      dot.style.transform = "translate(" + x + "px," + y + "px)";
      if (Math.hypot(tx - x, ty - y) > 0.5) raf = requestAnimationFrame(stepDot);
    }
    pad.addEventListener("pointermove", function (e) {
      var r = pad.getBoundingClientRect();
      tx = e.clientX - r.left - 7; ty = e.clientY - r.top - 7;
      if (!raf) raf = requestAnimationFrame(stepDot);
    });
  };

  /* ================= 4. Sounds ================= */
  var soundsApp = applet("win-sounds", "Sounds Properties", 450, 365, 140,
    "<span>Sounds</span><span class=\"status-right\">WebAudio</span>",
    function (state) {
      var d = state.draft;
      var sel = state.extra.event || "asterisk";
      return '<div class="cp-tabpage">' +
        '<fieldset class="cp-group"><legend>Scheme</legend>' +
        '<select class="cp-listbox" size="2" data-set="soundScheme" aria-label="Sound scheme">' +
        optionsHtml({ none: "(None)", modelnet95: "ModelNet95 Default" }, d.soundScheme) + "</select></fieldset>" +
        '<fieldset class="cp-group"><legend>Events</legend>' +
        '<select class="cp-listbox" size="7" id="cp-sound-events" aria-label="Sound events">' +
        Object.keys(SOUNDS).map(function (k) {
          return '<option value="' + k + '"' + (k === sel ? " selected" : "") + ">&#128266; " + esc(SOUNDS[k].label) + "</option>";
        }).join("") + "</select>" +
        '<div class="cp-row"><button type="button" class="win95-btn" data-act="play-sound">&#9654; Play</button>' +
        '<span class="hint">Synthesized live with WebAudio. No assets were harmed, or loaded.</span></div></fieldset>' +
        '<fieldset class="cp-group"><legend>Volume</legend>' +
        sliderHtml("volume", d.volume, 0, 100, 5, "Quiet", "Loud") +
        checkHtml("mute", d.mute, "Mute all sounds") +
        "</fieldset></div>" + okRow();
    },
    function (a, el, state) {
      if (a === "play-sound") {
        var selEl = $("cp-sound-events");
        var type = selEl ? selEl.value : "beep";
        state.extra.event = type;
        ding(type, true); // preview always plays, even if scheme is None
      }
    });

  /* ================= 5. Date/Time ================= */
  var GENESIS = Date.UTC(2026, 11, 25, 0, 0, 0);
  function calendarHtml(year, month) {
    var first = new Date(year, month, 1);
    var startDay = first.getDay();
    var days = new Date(year, month + 1, 0).getDate();
    var now = new Date();
    var names = ["January", "February", "March", "April", "May", "June", "July",
      "August", "September", "October", "November", "December"];
    var h = '<div class="cp-cal-head"><button type="button" class="win95-btn cp-cal-nav" data-act="cal-prev">&#9664;</button>' +
      "<b>" + names[month] + " " + year + "</b>" +
      '<button type="button" class="win95-btn cp-cal-nav" data-act="cal-next">&#9654;</button></div>';
    h += '<table class="cp-cal"><tr>' +
      ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"].map(function (d) { return "<th>" + d + "</th>"; }).join("") + "</tr><tr>";
    var cell = 0, i;
    for (i = 0; i < startDay; i++) { h += "<td></td>"; cell++; }
    for (i = 1; i <= days; i++) {
      var isToday = now.getFullYear() === year && now.getMonth() === month && now.getDate() === i;
      var isGenesis = year === 2026 && month === 11 && i === 25;
      h += '<td class="' + (isToday ? "cp-cal-today" : "") + (isGenesis ? " cp-cal-genesis" : "") +
        '"' + (isGenesis ? ' title="Genesis — Dec 25 2026"' : "") + ">" + i + "</td>";
      cell++;
      if (cell % 7 === 0 && i < days) h += "</tr><tr>";
    }
    h += "</tr></table>";
    return h;
  }
  var datetimeApp = applet("win-datetime", "Date/Time Properties", 470, 395, 90,
    "<span>Date/Time</span><span class=\"status-right\" id=\"cp-dt-status\">--:--:--</span>",
    function (state) {
      var now = new Date();
      if (state.extra.calYear === undefined) {
        state.extra.calYear = now.getFullYear();
        state.extra.calMonth = now.getMonth();
      }
      var tz = "";
      try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { tz = ""; }
      return '<div class="cp-tabpage"><div class="cp-cols">' +
        '<fieldset class="cp-group"><legend>Date</legend><div id="cp-cal">' +
        calendarHtml(state.extra.calYear, state.extra.calMonth) + "</div>" +
        '<div class="cp-row"><button type="button" class="win95-btn" data-act="cal-today">Today</button>' +
        '<button type="button" class="win95-btn" data-act="cal-genesis">Genesis</button></div>' +
        '<div class="hint">The circled day is genesis: Dec 25, 2026. ' +
        "Freeze is Dec 23. Two weeks, absolutely.</div></fieldset>" +
        '<fieldset class="cp-group"><legend>Time</legend>' +
        '<div class="cp-clock-wrap"><canvas id="cp-analog" width="132" height="132"></canvas>' +
        '<div class="cp-digital" id="cp-digital">--:--:--</div>' +
        '<div class="hint">Time zone: ' + esc(tz || "local") + "<br>" +
        esc(now.toLocaleDateString(undefined, { weekday: "long", year: "numeric", month: "long", day: "numeric" })) +
        '</div></div><div class="cp-countdown" id="cp-countdown">T-MINUS --</div></fieldset>' +
        "</div></div>" + okRow();
    },
    function (a, el, state) {
      var now = new Date();
      if (a === "cal-prev" || a === "cal-next") {
        state.extra.calMonth += a === "cal-prev" ? -1 : 1;
        if (state.extra.calMonth < 0) { state.extra.calMonth = 11; state.extra.calYear--; }
        if (state.extra.calMonth > 11) { state.extra.calMonth = 0; state.extra.calYear++; }
      } else if (a === "cal-today") {
        state.extra.calYear = now.getFullYear(); state.extra.calMonth = now.getMonth();
      } else if (a === "cal-genesis") {
        state.extra.calYear = 2026; state.extra.calMonth = 11;
      } else return;
      var holder = $("cp-cal");
      if (holder) holder.innerHTML = calendarHtml(state.extra.calYear, state.extra.calMonth);
    });
  function drawAnalog() {
    var cv = $("cp-analog");
    if (!cv || datetimeApp.win.hidden) return;
    var g = cv.getContext("2d");
    var now = new Date(), cx = 66, cy = 66, r = 60;
    g.clearRect(0, 0, 132, 132);
    g.beginPath(); g.arc(cx, cy, r, 0, 6.29);
    g.fillStyle = "#ffffff"; g.fill();
    g.lineWidth = 3; g.strokeStyle = "#808080"; g.stroke();
    g.beginPath(); g.arc(cx, cy, r - 3, 0, 6.29);
    g.lineWidth = 1; g.strokeStyle = "#c0c0c0"; g.stroke();
    for (var i = 0; i < 12; i++) {
      var a = i * Math.PI / 6;
      g.beginPath();
      g.moveTo(cx + Math.sin(a) * (r - 9), cy - Math.cos(a) * (r - 9));
      g.lineTo(cx + Math.sin(a) * (r - 4), cy - Math.cos(a) * (r - 4));
      g.lineWidth = i % 3 === 0 ? 3 : 1.4; g.strokeStyle = "#000"; g.stroke();
    }
    function hand(angle, len, w, color) {
      g.beginPath(); g.moveTo(cx, cy);
      g.lineTo(cx + Math.sin(angle) * len, cy - Math.cos(angle) * len);
      g.lineWidth = w; g.strokeStyle = color; g.lineCap = "round"; g.stroke();
    }
    var s = now.getSeconds() + now.getMilliseconds() / 1000;
    var m = now.getMinutes() + s / 60;
    var hh = (now.getHours() % 12) + m / 60;
    hand(hh * Math.PI / 6, 30, 5, "#000");
    hand(m * Math.PI / 30, 44, 3.4, "#000");
    hand(s * Math.PI / 30, 50, 1.4, "#8a2be2");
    g.beginPath(); g.arc(cx, cy, 4, 0, 6.29); g.fillStyle = "#4b0082"; g.fill();
    var dig = $("cp-digital"), st = $("cp-dt-status"), cd = $("cp-countdown");
    var pad = function (n) { return String(n).padStart(2, "0"); };
    var txt = pad(now.getHours()) + ":" + pad(now.getMinutes()) + ":" + pad(now.getSeconds());
    if (dig) dig.textContent = txt;
    if (st) st.textContent = txt;
    if (cd) {
      var diff = GENESIS - Date.now();
      if (diff <= 0) cd.textContent = "GENESIS — THE STATE IS LIVE";
      else {
        var sec = Math.floor(diff / 1000);
        cd.textContent = "T-MINUS " + Math.floor(sec / 86400) + "d " +
          pad(Math.floor((sec % 86400) / 3600)) + ":" + pad(Math.floor((sec % 3600) / 60)) +
          ":" + pad(sec % 60) + " TO GENESIS";
      }
    }
  }
  setInterval(drawAnalog, 250);

  /* ================= 6. System Properties ================= */
  var LOGO_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="86" height="86" viewBox="0 0 256 256">' +
    '<path d="M32,54 Q75.5,42.5 119,39 L119,107 Q72.5,112 26,125 Z" fill="#8a2be2"/>' +
    '<path d="M129,40 Q179.5,50 230,68 L234,125 Q181.5,113 129,109 Z" fill="#d633ff"/>' +
    '<path d="M26,135 Q72.5,122.5 119,118 L119,183 Q75.5,190.5 32,206 Z" fill="#4b0082"/>' +
    '<path d="M129,119 Q181.5,123 234,135 L230,192 Q179.5,184.5 129,185 Z" fill="#b388ff"/>' +
    '<circle cx="124" cy="113" r="28" fill="#f3e8ff"/><circle cx="124" cy="113" r="25" fill="#0a0018"/>' +
    '<path d="M124,99 L133,113 L124,127 L115,113 Z" fill="#b388ff"/></svg>';
  function treeHtml() {
    var groups = [
      ["&#128421; Display adapters", ["ModelNet Virtual Shard Adapter"]],
      ["&#127760; Network adapters", ["Ethereum mainnet (via config.js)", "libp2p Gossipsub + Kademlia DHT"]],
      ["&#128190; Disk drives", ["C:\\1071 — 812 entries, read-only, eternal"]],
      ["&#128432; Mouse", ["PS/2 Shard Port — trails available"]],
      ["&#128266; Sound, video and game controllers", ["WebAudio Synthesizer", "CELLAR1071.EXE"]],
      ["&#128274; Security devices", ["None. No admin key exists."]]
    ];
    return '<div class="cp-tree"><div class="cp-tree-root">&#128187; MODELNET-STATE</div>' +
      groups.map(function (g, i) {
        return '<div class="cp-tree-group"><button type="button" class="cp-tree-toggle" data-act="tree" data-tree="' + i +
          '">+</button><span>' + g[0] + '</span><div class="cp-tree-kids" id="cp-tree-' + i + '" hidden>' +
          g[1].map(function (k) { return '<div class="cp-tree-kid">' + esc(k) + "</div>"; }).join("") +
          "</div></div>";
      }).join("") + "</div>";
  }
  var systemApp = applet("win-system", "System Properties", 500, 300, 70,
    "<span>System</span><span class=\"status-right\">1071 shards</span>",
    function (state) {
      var tab = state.tab || "general";
      var h = tabsHtml([["general", "General"], ["devices", "Device Manager"], ["performance", "Performance"]], tab);
      h += '<div class="cp-tabpage">';
      if (tab === "general") {
        h += '<div class="cp-sys-head"><img alt="ModelNet flag" width="86" height="86" src="' + svgImg(LOGO_SVG) + '">' +
          '<div><div class="cp-sys-name">ModelNet State <span>95</span></div>' +
          '<div class="hint">Version 4.00.1071<br>Genesis: Dec 25, 2026</div></div></div>' +
          '<fieldset class="cp-group"><legend>Registered to</legend>' +
          '<div class="cp-sys-lines">Wolf<br>1071 shards<br>Seat supply: 1,071 MNST</div></fieldset>' +
          '<fieldset class="cp-group"><legend>Computer</legend>' +
          '<div class="cp-sys-lines">EVM-compatible, 1071 MNST<br>640K RAM (ought to be enough for anybody)<br>' +
          "Huff-first hot paths, immutable and ownerless</div></fieldset>";
      } else if (tab === "devices") {
        h += treeHtml() +
          '<div class="hint">Click + to expand. No conflicts were found. No admin key was found either. ' +
          "That is the point.</div>";
      } else {
        var segs = "";
        for (var i = 0; i < 24; i++) segs += '<span class="cp-seg' + (i < 21 ? " cp-seg-on" : "") + '"></span>';
        h += '<fieldset class="cp-group"><legend>Performance status</legend>' +
          '<div class="cp-perf-row"><span>Memory:</span><div class="cp-segbar">' + segs + "</div><b>87% free</b></div>" +
          '<div class="cp-sys-lines">640K conventional, all of it enough<br>' +
          "File system: <b>immutable</b><br>Virtual memory: replication Stage 1 v0.6 prototype shipped, NAT unmeasured, not live paid mesh<br>" +
          "System resources: 1071 shards, none removable</div></fieldset>" +
          '<fieldset class="cp-group"><legend>Advanced settings</legend>' +
          '<div class="cp-row"><button type="button" class="win95-btn" data-act="sys-fs">File System…</button>' +
          '<button type="button" class="win95-btn" data-act="sys-vm">Virtual Memory…</button></div></fieldset>';
      }
      h += "</div>" + okRow();
      return h;
    },
    function (a, el) {
      if (a === "tree") {
        var kids = $("cp-tree-" + el.getAttribute("data-tree"));
        if (kids) { kids.hidden = !kids.hidden; el.textContent = kids.hidden ? "+" : "−"; }
      } else if (a === "sys-fs") {
        API.dlg("File System Properties",
          "File system: immutable.\n\nThe contracts cannot be amended, paused, or upgraded. " +
          "Nobody can change the rules — including us. That is the whole design.");
      } else if (a === "sys-vm") {
        API.dlg("Virtual Memory",
          "Virtual memory will be managed by replication (Stage 1; v0.6 prototype in repo, NAT unmeasured): a model hosted by many nodes " +
          "cannot be taken down.\n\nSwap file: the swarm. Two weeks, absolutely.");
      }
    });

  /* ================= routing / entry points ================= */
  var APPLETS = { display: displayApp, mouse: mouseApp, sounds: soundsApp,
    datetime: datetimeApp, system: systemApp };
  function openApplet(key) {
    ding("beep");
    if (APPLETS[key]) { APPLETS[key].open(); return; }
    if (key === "addremove") {
      API.dlg("Add/Remove Programs",
        "1071 programs installed. None removable. Immutable.\n\n" +
        "There is no uninstaller, no admin key, and no upgrade proxy. Choose your programs like they are forever, because they are.");
    } else if (key === "fonts") {
      API.dlg("Fonts",
        "Installed fonts: Tahoma, MS Sans Serif (in spirit), Courier New.\n\n" +
        "Pixel-crisp, zero webfonts. The state does not download its own handwriting.");
    } else if (key === "network") {
      API.dlg("Network",
        "Ethereum mainnet — connected via config.js.\n\n" +
        "Verify the config against the canonical repo before trusting any address this terminal shows you.");
    } else if (key === "passwords") {
      API.dlg("Passwords", "No passwords. No admin key exists.\n\nNothing to steal, nothing to reset, nobody to bribe.");
    }
  }
  function openControlPanel(tab) {
    if (tab && APPLETS[tab]) { APPLETS[tab].open(); return; }
    if (tab === "controlpanel" || !tab) { API.openWindow("win-controlpanel"); return; }
    API.openWindow("win-controlpanel");
    openApplet(tab);
  }
  API.openControlPanel = openControlPanel;
  API.ding = ding;
  API.getSettings = function () { return clone(S); };
  window.ModelNet95 = API;

  /* ================= desktop icon + start menu ================= */
  (function addLaunchers() {
    var desktop = $("desktop");
    if (desktop && !$("icon-controlpanel")) {
      var icon = document.createElement("div");
      icon.className = "desktop-icon";
      icon.id = "icon-controlpanel";
      icon.style.left = "102px"; icon.style.top = "526px"; // col2 slot 7: DEX owns 354, BBS 440
      icon.setAttribute("role", "button");
      icon.setAttribute("tabindex", "0");
      icon.setAttribute("aria-label", "Control Panel");
      icon.innerHTML = '<div class="icon-glyph">&#9881;</div><div class="icon-label">Control<br>Panel</div>';
      // DOM position only matters for the mobile icon rail (flex column):
      // slot in after Constitution so it stays reachable on small screens.
      var icons = desktop.querySelectorAll(".desktop-icon");
      if (icons[5] && icons[5].nextSibling) desktop.insertBefore(icon, icons[5].nextSibling);
      else desktop.appendChild(icon);
      icon.addEventListener("click", function () {
        document.querySelectorAll(".desktop-icon").forEach(function (i) { i.classList.remove("selected"); });
        icon.classList.add("selected");
        openControlPanel();
      });
      icon.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openControlPanel(); }
      });
    }
  })();

  /* ================= styles ================= */
  var style = document.createElement("style");
  style.id = "cp-style";
  style.textContent = [
    ".cp-win:not(.dragged){left:var(--cp-left,220px)!important;top:var(--cp-top,30px)!important}",
    ".cp-body{font-size:12px}",
    "html.cp-large body{font-size:14px}",
    "html.cp-large .cp-body,html.cp-large .window-body{font-size:13.5px}",
    "html.cp-large .tb-title{font-size:12.5px}",
    "html.cp-hc .desktop-icon{color:#fff}",
    "html.cp-hc .hint{color:#c8c8c8}",
    "html.cp-hc .cp-listbox,html.cp-hc .cp-grid,html.cp-hc .cp-testpad{background:#000;color:#fff}",
    "html.cp-hc .cp-cpicon-label{color:#fff}",
    "#cp-trail{position:fixed;inset:0;pointer-events:none;z-index:9999}",
    /* tabs */
    ".cp-tabs{display:flex;gap:2px;padding:2px 4px 0;flex-wrap:wrap}",
    ".cp-tab{font-family:var(--font);font-size:11.5px;background:var(--gray);color:inherit;padding:3px 12px 4px;cursor:pointer;position:relative;top:2px;border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:none;border-radius:3px 3px 0 0}",
    ".cp-tab-active{font-weight:bold;padding:5px 14px 6px;top:0;z-index:2;box-shadow:inset 1px 1px 0 #dfdfdf}",
    ".cp-tabpage{background:var(--gray);border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black);box-shadow:inset 1px 1px 0 var(--gray-dark);padding:10px;margin:0 2px}",
    /* group boxes */
    ".cp-group{border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--gray-dark);border-bottom:2px solid var(--gray-dark);box-shadow:inset 1px 1px 0 var(--gray-dark),inset -1px -1px 0 var(--white);padding:10px 10px 8px;margin:8px 0}",
    ".cp-group>legend{font-size:11.5px;padding:0 4px}",
    ".cp-cols{display:flex;gap:10px;flex-wrap:wrap}",
    ".cp-cols>.cp-group{flex:1 1 200px;margin-top:8px}",
    ".cp-row{display:flex;align-items:center;gap:8px;margin:7px 0;flex-wrap:wrap}",
    ".cp-check{display:flex;align-items:center;gap:6px;margin:5px 0;cursor:pointer}",
    ".cp-check input{width:15px;height:15px;accent-color:var(--purple);flex:none}",
    ".cp-disabled{color:var(--gray-dark)}",
    ".cp-num{width:58px}",
    ".cp-okrow{display:flex;justify-content:flex-end;gap:6px;padding:9px 2px 2px}",
    ".cp-okrow .win95-btn{min-width:82px}",
    /* listboxes */
    ".cp-listbox{width:100%;font-family:var(--font);font-size:12px;background:var(--white);color:#000;padding:2px;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white);outline:none}",
    ".cp-listbox option{padding:3px 5px}",
    ".cp-listbox option:checked{background:var(--purple);color:#fff}",
    ".cp-mode-row{display:flex;gap:12px;align-items:center;margin-top:7px;flex-wrap:wrap}",
    ".cp-mode-row .cp-check{margin:0}",
    /* sliders: chunky win95 track + thumb */
    ".cp-slider-row{display:flex;align-items:center;gap:8px;margin:6px 0}",
    ".cp-slider-end{font-size:11px;min-width:34px}",
    ".cp-slider-val{font-family:'Courier New',monospace;font-weight:bold;min-width:34px;text-align:right}",
    ".cp-range{-webkit-appearance:none;appearance:none;flex:1;height:22px;background:transparent;min-width:90px}",
    ".cp-range::-webkit-slider-runnable-track{height:6px;background:var(--white);border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    ".cp-range::-webkit-slider-thumb{-webkit-appearance:none;width:13px;height:22px;margin-top:-10px;background:var(--gray);border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black);box-shadow:inset -1px -1px 0 var(--gray-dark)}",
    ".cp-range::-moz-range-track{height:6px;background:var(--white);border:1px solid var(--gray-dark)}",
    ".cp-range::-moz-range-thumb{width:11px;height:20px;border-radius:0;background:var(--gray);border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black)}",
    ".cp-area-label{text-align:center;font-weight:bold;margin:2px 0 4px}",
    /* monitor preview */
    ".cp-monitor{width:250px;margin:2px auto 4px;text-align:center}",
    ".cp-monitor-screen{position:relative;height:158px;overflow:hidden;background:#2a0850;border:10px solid var(--gray);outline:2px solid var(--gray-dark);box-shadow:inset 0 0 0 2px #000,2px 2px 0 #00000055}",
    ".cp-monitor-neck{width:64px;height:12px;margin:0 auto;background:var(--gray);border-left:2px solid var(--white);border-right:2px solid var(--gray-dark)}",
    ".cp-monitor-base{width:150px;height:9px;margin:0 auto;background:var(--gray);border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black)}",
    ".cp-mini-icons{position:absolute;left:6px;top:6px;display:flex;flex-direction:column;gap:7px}",
    ".cp-mini-icons span{width:14px;height:14px;background:#ffffffcc;border:1px solid #00000088;box-shadow:1px 1px 0 #000}",
    ".cp-mini-win{position:absolute;left:52px;top:26px;width:132px;background:var(--gray);border-top:2px solid var(--white);border-left:2px solid var(--white);border-right:2px solid var(--black);border-bottom:2px solid var(--black);padding:2px;text-align:left}",
    ".cp-mini-title{background:linear-gradient(90deg,var(--purple),var(--purple-bright));color:#fff;font-size:9px;font-weight:bold;padding:2px 4px}",
    ".cp-mini-body{font-size:10px;padding:7px 5px;color:#000}",
    "html.cp-hc .cp-mini-body{color:#fff}",
    ".cp-mini-task{position:absolute;left:0;right:0;bottom:0;height:17px;background:var(--gray);border-top:2px solid var(--white);display:flex;align-items:center;gap:5px;padding:0 4px;font-size:9px;color:#000}",
    ".cp-mini-task b{border-top:1px solid var(--white);border-left:1px solid var(--white);border-right:1px solid var(--black);border-bottom:1px solid var(--black);padding:0 5px}",
    ".cp-mini-task span{flex:1;height:11px;border-top:1px solid var(--gray-dark);border-left:1px solid var(--gray-dark);border-right:1px solid var(--white);border-bottom:1px solid var(--white)}",
    /* control panel grid */
    ".cp-menubar{display:flex;gap:14px;padding:1px 4px 5px;font-size:12px}",
    ".cp-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:2px;background:var(--white);padding:12px 8px;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    ".cp-cpicon{display:flex;flex-direction:column;align-items:center;gap:5px;background:none;border:1px dotted transparent;padding:12px 4px 10px;font-family:var(--font);cursor:pointer;color:#000}",
    ".cp-cpicon:hover{border-color:var(--gray-dark)}",
    ".cp-cpicon:focus-visible,.cp-cpicon:active{outline:none}",
    ".cp-cpicon:focus-visible .cp-cpicon-label,.cp-cpicon:active .cp-cpicon-label{background:var(--purple);color:#fff}",
    ".cp-cpicon-glyph{font-size:34px;line-height:1;text-shadow:2px 2px 0 #00000022}",
    ".cp-cpicon-label{font-size:11.5px;text-align:center;line-height:1.25;padding:1px 4px}",
    /* mouse */
    ".cp-pointer-preview{display:flex;flex-direction:column;gap:3px}",
    ".cp-pointer-row{display:flex;align-items:center;gap:10px;background:var(--white);padding:3px 8px;border:1px solid var(--gray-dark);color:#000}",
    "html.cp-hc .cp-pointer-row{background:#000;color:#fff}",
    ".cp-testpad{position:relative;height:96px;margin-top:6px;background:var(--white);overflow:hidden;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white);touch-action:none}",
    ".cp-testdot{position:absolute;left:0;top:0;width:15px;height:15px;background:var(--purple-bright);clip-path:polygon(50% 0,100% 32%,72% 100%,50% 88%,28% 100%,0 32%);filter:drop-shadow(1px 1px 0 #000)}",
    ".cp-testpad-label{position:absolute;left:6px;bottom:4px;font-size:10px;color:#606060;pointer-events:none}",
    ".cp-dbltest{display:flex;align-items:center;gap:14px;margin-top:6px}",
    ".cp-folder{display:flex;flex-direction:column;align-items:center;gap:2px;background:none;border:1px dotted transparent;font-family:var(--font);font-size:11px;padding:6px 10px;cursor:pointer;color:inherit}",
    ".cp-folder:active{border-color:var(--gray-dark)}",
    ".cp-folder-glyph{font-size:38px;line-height:1}",
    /* datetime */
    ".cp-cal-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:5px}",
    ".cp-cal-nav{padding:1px 8px}",
    ".cp-cal{border-collapse:collapse;width:100%;background:var(--white);color:#000;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    "html.cp-hc .cp-cal{background:#000;color:#fff}",
    ".cp-cal th{background:var(--gray);color:#000;font-size:10.5px;padding:3px 0;border-bottom:1px solid var(--gray-dark)}",
    "html.cp-hc .cp-cal th{background:#222;color:#fff}",
    ".cp-cal td{text-align:center;padding:4px 0;font-size:12px;width:14.28%}",
    ".cp-cal-today{background:var(--purple);color:#fff;font-weight:bold}",
    ".cp-cal-genesis{box-shadow:inset 0 0 0 2px #d633ff;border-radius:50%;font-weight:bold;color:#8a2be2}",
    "html.cp-hc .cp-cal-genesis{color:#ff8aff}",
    ".cp-cal-today.cp-cal-genesis{color:#fff}",
    ".cp-clock-wrap{text-align:center}",
    "#cp-analog{background:var(--gray);border-radius:50%}",
    ".cp-digital{font-family:'Courier New',monospace;font-size:19px;font-weight:bold;margin:4px 0 2px}",
    ".cp-countdown{margin-top:9px;background:#000;color:#c88aff;font-family:'Courier New',monospace;font-weight:bold;text-align:center;padding:7px 4px;font-size:12.5px;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    /* system */
    ".cp-sys-head{display:flex;gap:16px;align-items:center;padding:4px 2px 2px}",
    ".cp-sys-name{font-size:23px;font-weight:bold;letter-spacing:.3px}",
    ".cp-sys-name span{color:var(--purple-bright);font-weight:normal}",
    ".cp-sys-lines{line-height:1.65}",
    ".cp-tree{background:var(--white);color:#000;padding:9px 11px;line-height:1.9;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    "html.cp-hc .cp-tree{background:#000;color:#fff}",
    ".cp-tree-root{font-weight:bold}",
    ".cp-tree-group{margin-left:16px;position:relative}",
    ".cp-tree-group:before{content:'';position:absolute;left:-11px;top:0;bottom:12px;border-left:1px dotted var(--gray-dark)}",
    ".cp-tree-toggle{width:15px;height:15px;line-height:1;font-size:11px;font-family:var(--font);background:var(--white);border:1px solid var(--gray-dark);cursor:pointer;margin-right:6px;padding:0;vertical-align:-2px}",
    ".cp-tree-kids{margin-left:30px}",
    ".cp-tree-kid{position:relative}",
    ".cp-tree-kid:before{content:'';position:absolute;left:-13px;top:50%;width:10px;border-top:1px dotted var(--gray-dark)}",
    ".cp-perf-row{display:flex;align-items:center;gap:9px;margin-bottom:8px;flex-wrap:wrap}",
    ".cp-segbar{display:flex;gap:2px;flex:1;min-width:130px;background:var(--white);padding:3px;border-top:2px solid var(--gray-dark);border-left:2px solid var(--gray-dark);border-right:2px solid var(--white);border-bottom:2px solid var(--white)}",
    ".cp-seg{flex:1;height:15px;background:#dfdfdf}",
    ".cp-seg-on{background:var(--purple-bright)}",
    /* screen saver */
    "#cp-saver{position:fixed;inset:0;background:#000;z-index:20000;overflow:hidden}",
    "#cp-saver-canvas{position:absolute;inset:0}",
    "#cp-saver-marquee{position:absolute;left:0;top:0;white-space:nowrap;font-family:var(--font);font-weight:bold;font-size:clamp(26px,6vw,54px);color:#c88aff;text-shadow:0 0 18px #8a2be2,2px 2px 0 #2a0850;will-change:transform}",
    "#cp-saver-hint{position:absolute;right:14px;bottom:12px;color:#ffffff55;font-size:11px;font-family:var(--font)}",
    /* mobile */
    "@media (max-width:700px){",
    ".cp-win:not(.dragged){left:80px!important;top:4px!important}",
    ".cp-win{max-width:calc(100vw - 84px)}",
    ".cp-grid{grid-template-columns:repeat(3,1fr);padding:8px 2px}",
    ".cp-cpicon-glyph{font-size:27px}",
    ".cp-cpicon{padding:9px 2px 8px}",
    ".cp-monitor{width:216px}",
    ".cp-monitor-screen{height:136px}",
    ".cp-tab{padding:3px 8px 4px}",
    ".cp-tab-active{padding:5px 10px 6px}",
    ".cp-okrow .win95-btn{min-width:70px;flex:1}",
    "}"
  ].join("\n");
  document.head.appendChild(style);

  /* ================= boot ================= */
  applyAll(S);
  resetIdle();
})();
