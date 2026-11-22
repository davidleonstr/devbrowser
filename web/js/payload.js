/*
 * DevBrowser injected payload (runs in the page's main world at document creation).
 *
 * The Python side replaces the marker below with a JSON config built from
 * config/settings.json (+ user overrides): overlay colours, grid size,
 * inspector limits, computed properties, perf interval.
 * Opened standalone, CFG is simply {} and every value falls back to a default.
 */
(function () {
  if (window.__dt) return;

  const CFG = Object.assign({}, /*__DT_CONFIG__*/ {});
  const OV = CFG.overlay || {};
  const INS = CFG.inspector || {};
  const PERF = CFG.performance || {};

  const ORIG = {};
  ['log', 'info', 'warn', 'error', 'debug'].forEach(k => { ORIG[k] = console[k].bind(console); });
  const BUS = o => { try { ORIG.debug('__DT__' + JSON.stringify(o)); } catch (e) {} };
  const origAdd = EventTarget.prototype.addEventListener;
  const origRem = EventTarget.prototype.removeEventListener;
  const on = (t, ev, fn, cap) => origAdd.call(t, ev, fn, cap);
  const fmt1 = v => String(Math.round(v * 10) / 10);

  // ---------- value formatter (used by console + eval) ----------
  function fmt(v, d, seen) {
    d = d || 0; seen = seen || new WeakSet();
    try {
      if (v === null) return 'null';
      if (v === undefined) return 'undefined';
      const t = typeof v;
      if (t === 'string') return d ? JSON.stringify(v) : v;
      if (t === 'number' || t === 'boolean' || t === 'bigint') return String(v);
      if (t === 'symbol') return v.toString();
      if (t === 'function') return 'ƒ ' + (v.name || '(anonymous)') + '()';
      if (v instanceof Error) return v.stack || String(v);
      if (v === window) return 'Window';
      if (v instanceof Element)
        return '<' + v.tagName.toLowerCase() + (v.id ? '#' + v.id : '') +
          [...v.classList].map(c => '.' + c).join('') + '>';
      if (v instanceof Node) return '[' + v.nodeName + ']';
      if (seen.has(v)) return '[Circular]';
      seen.add(v);
      if (d > 2) return Array.isArray(v) ? '[…]' : '{…}';
      const listy = Array.isArray(v) || v instanceof NodeList || v instanceof HTMLCollection;
      if (listy) {
        const a = Array.from(v);
        const s = a.slice(0, 50).map(x => fmt(x, d + 1, seen)).join(', ');
        const pre = Array.isArray(v) ? '' : v.constructor.name + '(' + a.length + ') ';
        return pre + '[' + s + (a.length > 50 ? ', … ' + (a.length - 50) + ' more' : '') + ']';
      }
      if (v instanceof Map) return 'Map(' + v.size + ') {' +
        [...v].slice(0, 20).map(e => fmt(e[0], d + 1, seen) + ' => ' + fmt(e[1], d + 1, seen)).join(', ') + '}';
      if (v instanceof Set) return 'Set(' + v.size + ') {' +
        [...v].slice(0, 20).map(e => fmt(e, d + 1, seen)).join(', ') + '}';
      const keys = Object.keys(v);
      const ctor = v.constructor && v.constructor.name;
      const s = keys.slice(0, 30).map(k => k + ': ' + fmt(v[k], d + 1, seen)).join(', ');
      return (ctor && ctor !== 'Object' ? ctor + ' ' : '') + '{' + s + (keys.length > 30 ? ', …' : '') + '}';
    } catch (e) { return '[' + typeof v + ']'; }
  }

  // Make objects readable in the Python console (Qt only sees strings)
  ['log', 'info', 'warn', 'error', 'debug'].forEach(k => {
    const o = ORIG[k];
    console[k] = function () {
      const a = Array.prototype.map.call(arguments, x =>
        (x !== null && (typeof x === 'object' || typeof x === 'function')) ? fmt(x) : x);
      o.apply(null, a);
    };
  });

  // ---------- event listener registry ----------
  const REG = new WeakMap();
  let listenerTotal = 0;
  EventTarget.prototype.addEventListener = function (type, fn, opts) {
    try {
      if (fn && (typeof fn === 'function' || typeof fn === 'object')) {
        const capture = typeof opts === 'boolean' ? opts : !!(opts && opts.capture);
        const o = opts && typeof opts === 'object' ? opts : {};
        let arr = REG.get(this);
        if (!arr) { arr = []; REG.set(this, arr); }
        if (!arr.some(l => l.type === type && l.fn === fn && l.capture === capture)) {
          arr.push({ type, fn, capture, once: !!o.once, passive: !!o.passive });
          listenerTotal++;
        }
      }
    } catch (e) {}
    return origAdd.apply(this, arguments);
  };
  EventTarget.prototype.removeEventListener = function (type, fn, opts) {
    try {
      const capture = typeof opts === 'boolean' ? opts : !!(opts && opts.capture);
      const arr = REG.get(this);
      if (arr) {
        const i = arr.findIndex(l => l.type === type && l.fn === fn && l.capture === capture);
        if (i >= 0) { arr.splice(i, 1); listenerTotal--; }
      }
    } catch (e) {}
    return origRem.apply(this, arguments);
  };
  const srcOf = f => {
    try {
      const fn = typeof f === 'function' ? f : (f && f.handleEvent);
      return String(fn).replace(/\s+/g, ' ').slice(0, 400);
    } catch (e) { return '?'; }
  };
  function listenersOf(t) {
    const out = [];
    (REG.get(t) || []).forEach(l => out.push({
      type: l.type, capture: l.capture, once: l.once, passive: l.passive,
      kind: 'addEventListener', src: srcOf(l.fn)
    }));
    if (t instanceof Element) {
      for (const k in t) {
        if (k.length > 2 && k.charAt(0) === 'o' && k.charAt(1) === 'n') {
          try {
            const v = t[k];
            if (typeof v === 'function')
              out.push({ type: k.slice(2), capture: false, once: false, passive: false, kind: 'inline', src: srcOf(v) });
          } catch (e) {}
        }
      }
    }
    return out;
  }
  if (!window.getEventListeners) window.getEventListeners = function (t) {
    const o = {};
    listenersOf(t).forEach(l => { (o[l.type] = o[l.type] || []).push(l); });
    return o;
  };
  if (!('$$' in window)) window.$$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  if (!('$' in window)) window.$ = (s, r) => (r || document).querySelector(s);

  // ---------- element description ----------
  function selectorOf(el) {
    if (el === document.documentElement) return 'html';
    if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) return '#' + CSS.escape(el.id);
    const parts = []; let n = el;
    while (n && n.nodeType === 1 && n !== document.documentElement) {
      let p = n.tagName.toLowerCase();
      if (n.id) { parts.unshift(p + '#' + CSS.escape(n.id)); break; }
      p += [...n.classList].slice(0, 2).map(c => '.' + CSS.escape(c)).join('');
      const sib = n.parentElement ? [...n.parentElement.children].filter(s => s.tagName === n.tagName) : [];
      if (sib.length > 1) p += ':nth-of-type(' + (sib.indexOf(n) + 1) + ')';
      parts.unshift(p); n = n.parentElement;
    }
    return parts.join(' > ');
  }
  function boxOf(el) {
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    const px = k => parseFloat(cs[k]) || 0;
    return {
      r, cs,
      m: [px('marginTop'), px('marginRight'), px('marginBottom'), px('marginLeft')],
      b: [px('borderTopWidth'), px('borderRightWidth'), px('borderBottomWidth'), px('borderLeftWidth')],
      p: [px('paddingTop'), px('paddingRight'), px('paddingBottom'), px('paddingLeft')]
    };
  }
  const CPROPS = INS.computed_props || ['display', 'position', 'top', 'right', 'bottom', 'left', 'z-index',
    'float', 'box-sizing', 'width', 'height', 'min-width', 'max-width', 'overflow', 'flex-direction',
    'flex-wrap', 'justify-content', 'align-items', 'gap', 'grid-template-columns', 'color',
    'background-color', 'font-family', 'font-size', 'font-weight', 'line-height', 'text-align',
    'opacity', 'visibility', 'cursor', 'pointer-events', 'transform', 'transition', 'animation-name'];
  const MAX_HTML = INS.max_html || 30000;
  const MAX_TEXT = INS.max_text || 2000;
  const MAX_ATTR = INS.max_attr || 500;

  function describe(el) {
    const k = boxOf(el), r = k.r;
    const attrs = {};
    for (const a of el.attributes) attrs[a.name] = a.value.slice(0, MAX_ATTR);
    const comp = {};
    CPROPS.forEach(p => { comp[p] = k.cs.getPropertyValue(p); });
    return {
      t: 'select', tag: el.tagName.toLowerCase(), id: el.id || '', cls: [...el.classList], attrs,
      selector: selectorOf(el),
      rect: { x: r.x + scrollX, y: r.y + scrollY, w: r.width, h: r.height },
      m: k.m, b: k.b, p: k.p,
      cw: Math.max(r.width - k.b[1] - k.b[3] - k.p[1] - k.p[3], 0),
      ch: Math.max(r.height - k.b[0] - k.b[2] - k.p[0] - k.p[2], 0),
      computed: comp, listeners: listenersOf(el),
      style: el.getAttribute('style') || '', html: el.outerHTML.slice(0, MAX_HTML),
      text: el.childElementCount === 0 ? (el.textContent || '').slice(0, MAX_TEXT) : '',
      children: el.childElementCount, role: el.getAttribute('role') || ''
    };
  }

  // ---------- overlay ----------
  const S = { mode: false, measure: false, grid: false, sel: null, hover: null, alt: false };
  const C = {
    margin: OV.margin || 'rgba(246,178,107,.6)',
    border: OV.border || 'rgba(255,229,153,.7)',
    padding: OV.padding || 'rgba(147,196,125,.6)',
    content: OV.content || 'rgba(111,168,220,.55)'
  };
  const SEL = OV.select_color || '#0d99ff';
  const DC = OV.distance_color || '#f24822';
  const GS = OV.grid_size || 8;
  const GC = OV.grid_color || 'rgba(255,0,100,.12)';
  const OUTLINE = OV.outline_color || 'rgba(255,0,110,.45)';
  let host = null, root = null, layer = null, gridEl = null, lastSig = '';

  function ensureOverlay() {
    if (host && host.isConnected) return true;
    if (!document.documentElement) return false;
    host = document.createElement('div');
    host.id = '__dt_host';
    host.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:2147483647;' +
      'pointer-events:none;margin:0;padding:0;border:0;background:none;';
    root = host.attachShadow({ mode: 'open' });
    root.innerHTML =
      '<style>div{position:absolute;box-sizing:content-box;pointer-events:none}' +
      '.tag{font:11px/1.2 ui-monospace,Menlo,Consolas,monospace;padding:3px 6px;border-radius:4px;color:#fff;white-space:nowrap;box-sizing:border-box}' +
      '.tag.sel{background:' + SEL + '}.tag.hover{background:#1e1e1e}' +
      '.num{transform:translate(-50%,-50%);font:10px/1 ui-monospace,Menlo,Consolas,monospace;color:#222}' +
      '.dist{transform:translate(-50%,-50%);font:10px/1 ui-monospace,Menlo,Consolas,monospace;background:' + DC + ';color:#fff;padding:2px 4px;border-radius:3px}' +
      '.ln{background:' + DC + '}' +
      '#g{inset:0;background-image:linear-gradient(' + GC + ' 1px,transparent 1px),linear-gradient(90deg,' + GC +
      ' 1px,transparent 1px);background-size:' + GS + 'px ' + GS + 'px;display:none}' +
      '</style><div id="g"></div><div id="l"></div>';
    gridEl = root.getElementById('g');
    layer = root.getElementById('l');
    document.documentElement.appendChild(host);
    return true;
  }
  function add(cls, css, txt) {
    const d = document.createElement('div');
    if (cls) d.className = cls;
    if (css) d.style.cssText = css;
    if (txt != null) d.textContent = txt;
    layer.appendChild(d);
    return d;
  }
  function ring(x, y, iw, ih, bw, color) {
    add('', 'left:' + x + 'px;top:' + y + 'px;width:' + Math.max(iw, 0) + 'px;height:' + Math.max(ih, 0) +
      'px;border:solid ' + color + ';border-width:' + bw[0] + 'px ' + bw[1] + 'px ' + bw[2] + 'px ' + bw[3] + 'px');
  }
  function drawBox(el, role) {
    const k = boxOf(el), r = k.r, b = k.b, p = k.p;
    const m = k.m.map(v => Math.max(v, 0));
    ring(r.left - m[3], r.top - m[0], r.width, r.height, m, C.margin);
    ring(r.left, r.top, r.width - b[1] - b[3], r.height - b[0] - b[2], b, C.border);
    const cw = Math.max(r.width - b[1] - b[3] - p[1] - p[3], 0);
    const ch = Math.max(r.height - b[0] - b[2] - p[0] - p[2], 0);
    ring(r.left + b[3], r.top + b[0], cw, ch, p, C.padding);
    add('', 'left:' + (r.left + b[3] + p[3]) + 'px;top:' + (r.top + b[0] + p[0]) + 'px;width:' + cw +
      'px;height:' + ch + 'px;background:' + C.content);
    add('', 'left:' + r.left + 'px;top:' + r.top + 'px;width:' + r.width + 'px;height:' + r.height +
      'px;box-sizing:border-box;outline:1px solid ' + (role === 'sel' ? SEL : 'rgba(13,153,255,.7)'));
    const nl = (v, x, y, col) => { if (v > 0) add('num', 'left:' + x + 'px;top:' + y + 'px;color:' + col, fmt1(v)); };
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    nl(m[0], cx, r.top - m[0] / 2, '#7a4a10'); nl(m[2], cx, r.bottom + m[2] / 2, '#7a4a10');
    nl(m[3], r.left - m[3] / 2, cy, '#7a4a10'); nl(m[1], r.right + m[1] / 2, cy, '#7a4a10');
    const ix = r.left + b[3] + p[3] + cw / 2, iy = r.top + b[0] + p[0] + ch / 2;
    nl(p[0], ix, r.top + b[0] + p[0] / 2, '#1e5a1e');
    nl(p[2], ix, r.top + b[0] + p[0] + ch + p[2] / 2, '#1e5a1e');
    nl(p[3], r.left + b[3] + p[3] / 2, iy, '#1e5a1e');
    nl(p[1], r.left + b[3] + p[3] + cw + p[1] / 2, iy, '#1e5a1e');
    const name = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
      [...el.classList].slice(0, 3).map(c => '.' + c).join('');
    const ty = (r.top - m[0] >= 26) ? r.top - m[0] - 24 : Math.min(r.bottom + m[2] + 4, innerHeight - 24);
    add('tag ' + role, 'left:' + Math.max(0, Math.min(r.left, innerWidth - 220)) + 'px;top:' + ty + 'px',
      name + '   ' + fmt1(r.width) + ' × ' + fmt1(r.height));
  }
  function line(x1, y1, x2, y2) {
    const len = Math.abs(x1 === x2 ? y2 - y1 : x2 - x1);
    if (len < 0.5) return;
    if (y1 === y2) {
      const x = Math.min(x1, x2);
      add('ln', 'left:' + x + 'px;top:' + y1 + 'px;width:' + len + 'px;height:1px');
      add('ln', 'left:' + x + 'px;top:' + (y1 - 3) + 'px;width:1px;height:7px');
      add('ln', 'left:' + (x + len) + 'px;top:' + (y1 - 3) + 'px;width:1px;height:7px');
      add('dist', 'left:' + (x + len / 2) + 'px;top:' + (y1 + 12) + 'px', fmt1(len));
    } else {
      const y = Math.min(y1, y2);
      add('ln', 'left:' + x1 + 'px;top:' + y + 'px;width:1px;height:' + len + 'px');
      add('ln', 'left:' + (x1 - 3) + 'px;top:' + y + 'px;width:7px;height:1px');
      add('ln', 'left:' + (x1 - 3) + 'px;top:' + (y + len) + 'px;width:7px;height:1px');
      add('dist', 'left:' + (x1 + 16) + 'px;top:' + (y + len / 2) + 'px', fmt1(len));
    }
  }
  function dashed(x1, y1, x2, y2) {
    const horiz = y1 === y2;
    add('', 'left:' + Math.min(x1, x2) + 'px;top:' + Math.min(y1, y2) + 'px;width:' + (horiz ? Math.abs(x2 - x1) : 0) +
      'px;height:' + (horiz ? 0 : Math.abs(y2 - y1)) + 'px;border-top:' + (horiz ? '1px dashed ' + DC : '0') +
      ';border-left:' + (horiz ? '0' : '1px dashed ' + DC));
  }
  function measure(a, b) {
    const inside = (o, i) => i.left >= o.left && i.right <= o.right && i.top >= o.top && i.bottom <= o.bottom;
    let o = null, i = null;
    if (inside(a, b)) { o = a; i = b; } else if (inside(b, a)) { o = b; i = a; }
    if (o) {
      const cy = (i.top + i.bottom) / 2, cx = (i.left + i.right) / 2;
      line(o.left, cy, i.left, cy); line(i.right, cy, o.right, cy);
      line(cx, o.top, cx, i.top); line(cx, i.bottom, cx, o.bottom);
      return;
    }
    const ovY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    const ovX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    if (b.left >= a.right || a.left >= b.right) {
      const l = b.left >= a.right ? a : b, rr = b.left >= a.right ? b : a;
      const y = ovY > 0 ? (Math.max(a.top, b.top) + Math.min(a.bottom, b.bottom)) / 2 : (l.top + l.bottom) / 2;
      line(l.right, y, rr.left, y);
      if (ovY <= 0) dashed(rr.left, y, rr.left, (rr.top + rr.bottom) / 2);
    }
    if (b.top >= a.bottom || a.top >= b.bottom) {
      const t = b.top >= a.bottom ? a : b, bt = b.top >= a.bottom ? b : a;
      const x = ovX > 0 ? (Math.max(a.left, b.left) + Math.min(a.right, b.right)) / 2 : (t.left + t.right) / 2;
      line(x, t.bottom, x, bt.top);
      if (ovX <= 0) dashed(x, bt.top, (bt.left + bt.right) / 2, bt.top);
    }
    if (ovX > 0 && ovY > 0) {
      const cy = (Math.max(a.top, b.top) + Math.min(a.bottom, b.bottom)) / 2;
      const cx = (Math.max(a.left, b.left) + Math.min(a.right, b.right)) / 2;
      if (a.left !== b.left) line(Math.min(a.left, b.left), cy, Math.max(a.left, b.left), cy);
      if (a.right !== b.right) line(Math.min(a.right, b.right), cy, Math.max(a.right, b.right), cy);
      if (a.top !== b.top) line(cx, Math.min(a.top, b.top), cx, Math.max(a.top, b.top));
      if (a.bottom !== b.bottom) line(cx, Math.min(a.bottom, b.bottom), cx, Math.max(a.bottom, b.bottom));
    }
  }
  function sig() {
    let s = [S.mode, S.measure, S.grid, S.alt, innerWidth, innerHeight].join();
    [S.sel, S.hover].forEach(el => {
      if (el && el.isConnected) {
        const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
        s += '|' + [r.left, r.top, r.width, r.height, cs.margin, cs.padding, cs.borderWidth].join();
      } else s += '|x';
    });
    return s;
  }
  function render() {
    if (!ensureOverlay()) return;
    layer.replaceChildren();
    gridEl.style.display = S.grid ? 'block' : 'none';
    if (S.sel && !S.sel.isConnected) { S.sel = null; BUS({ t: 'deselect' }); }
    if (S.hover && !S.hover.isConnected) S.hover = null;
    const meas = S.mode && S.sel && S.hover && S.hover !== S.sel && (S.measure || S.alt);
    if (S.sel) drawBox(S.sel, 'sel');
    if (S.mode && S.hover && S.hover !== S.sel) {
      if (meas) {
        const hr = S.hover.getBoundingClientRect();
        add('', 'left:' + hr.left + 'px;top:' + hr.top + 'px;width:' + hr.width + 'px;height:' + hr.height +
          'px;box-sizing:border-box;outline:1px solid ' + DC + ';background:rgba(242,72,34,.08)');
        add('tag hover', 'left:' + Math.max(0, Math.min(hr.left, innerWidth - 220)) + 'px;top:' +
          (hr.top >= 26 ? hr.top - 24 : Math.min(hr.bottom + 4, innerHeight - 24)) + 'px',
          fmt1(hr.width) + ' × ' + fmt1(hr.height));
        measure(S.sel.getBoundingClientRect(), hr);
      } else drawBox(S.hover, 'hover');
    }
    lastSig = sig();
  }
  function select(el) {
    S.sel = el; window.$0 = el;
    BUS(describe(el));
    render();
  }

  // ---------- picking ----------
  const target = e => { let t = e.target; if (t && t.nodeType !== 1) t = t.parentElement; return t; };
  on(window, 'mousemove', e => {
    if (!S.mode) return;
    const t = target(e);
    if (t && t !== host && (t !== S.hover || S.alt !== e.altKey)) { S.hover = t; S.alt = e.altKey; render(); }
  }, true);
  ['mousedown', 'mouseup', 'pointerdown', 'pointerup', 'click', 'dblclick', 'auxclick', 'contextmenu'].forEach(ev => {
    on(window, ev, e => {
      if (!S.mode) return;
      e.preventDefault(); e.stopImmediatePropagation();
      if (ev === 'click') { const t = target(e); if (t && t !== host) select(t); }
    }, true);
  });
  on(window, 'keydown', e => {
    if (e.key === 'Alt') { S.alt = true; if (S.mode) render(); }
    else if (e.key === 'Escape' && S.mode) { S.mode = false; S.hover = null; BUS({ t: 'mode', on: false }); render(); }
  }, true);
  on(window, 'keyup', e => { if (e.key === 'Alt') { S.alt = false; if (S.mode) render(); } }, true);
  on(window, 'blur', () => { S.alt = false; }, true);

  // ---------- performance ----------
  const P = { fps: 0, worst: 0, frames: 0, last: performance.now(), prev: performance.now(),
              cls: 0, lcp: 0, lt: 0, ltN: 0 };
  try { new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) P.cls += e.value; })
        .observe({ type: 'layout-shift', buffered: true }); } catch (e) {}
  try { new PerformanceObserver(l => { const a = l.getEntries(); if (a.length) P.lcp = a[a.length - 1].startTime; })
        .observe({ type: 'largest-contentful-paint', buffered: true }); } catch (e) {}
  try { new PerformanceObserver(l => { for (const e of l.getEntries()) { P.ltN++; P.lt += e.duration; } })
        .observe({ type: 'longtask', buffered: true }); } catch (e) {}
  function loop(ts) {
    P.frames++;
    const d = ts - P.prev; P.prev = ts;
    if (d > P.worst && d < 5000) P.worst = d;
    if (ts - P.last >= 1000) { P.fps = Math.round(P.frames * 1000 / (ts - P.last)); P.frames = 0; P.last = ts; }
    if ((S.mode || S.sel || S.grid) && sig() !== lastSig) render();
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
  setInterval(function () {
    const nav = performance.getEntriesByType('navigation')[0];
    const res = performance.getEntriesByType('resource');
    let bytes = 0; res.forEach(r => { bytes += r.transferSize || 0; });
    const mem = performance.memory;
    const fcp = performance.getEntriesByName('first-contentful-paint')[0];
    BUS({ t: 'perf', fps: P.fps, worst: Math.round(P.worst), dom: document.getElementsByTagName('*').length,
          listeners: listenerTotal, heap: mem ? mem.usedJSHeapSize : 0, ttfb: nav ? nav.responseStart : 0,
          dcl: nav ? nav.domContentLoadedEventEnd : 0, load: nav ? nav.loadEventEnd : 0,
          fcp: fcp ? fcp.startTime : 0, lcp: P.lcp, cls: P.cls, lt: P.lt, ltN: P.ltN,
          res: res.length, bytes, vw: innerWidth, vh: innerHeight, dpr: devicePixelRatio });
    P.worst = 0;
  }, PERF.interval_ms || 1000);

  // ---------- public API ----------
  window.__dt = {
    fmt: fmt,
    setMode(v) { S.mode = !!v; if (!S.mode) S.hover = null; render(); },
    setMeasure(v) { S.measure = !!v; render(); },
    setGrid(v) { S.grid = !!v; render(); },
    setOutline(v) {
      let st = document.getElementById('__dt_outline');
      if (v && !st) {
        st = document.createElement('style'); st.id = '__dt_outline';
        st.textContent = '*:not(#__dt_host){outline:1px solid ' + OUTLINE + '!important}';
        (document.head || document.documentElement).appendChild(st);
      } else if (!v && st) st.remove();
    },
    select, clear() { S.sel = null; BUS({ t: 'deselect' }); render(); },
    selectParent() { const p = S.sel && S.sel.parentElement; if (p) select(p); },
    selectChild() { const c = S.sel && S.sel.firstElementChild; if (c) select(c); },
    selectSibling(dir) {
      const s = S.sel && (dir < 0 ? S.sel.previousElementSibling : S.sel.nextElementSibling);
      if (s) select(s);
    },
    selectBySelector(q) {
      try {
        const e = document.querySelector(q);
        if (e) { select(e); e.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
        else ORIG.warn('[DevBrowser] No element matches: ' + q);
      } catch (err) { ORIG.error('[DevBrowser] Invalid selector: ' + q); }
    },
    reveal() { if (S.sel) S.sel.scrollIntoView({ block: 'center', inline: 'center', behavior: 'smooth' }); },
    toggleHide() {
      if (!S.sel) return;
      S.sel.style.visibility = S.sel.style.visibility === 'hidden' ? '' : 'hidden';
      select(S.sel);
    },
    remove() { if (S.sel) { const s = S.sel; S.sel = null; s.remove(); BUS({ t: 'deselect' }); render(); } },
    apply(o) {
      const el = S.sel; if (!el) return;
      if ('id' in o) { o.id ? el.setAttribute('id', o.id) : el.removeAttribute('id'); }
      if ('cls' in o) { o.cls ? el.setAttribute('class', o.cls) : el.removeAttribute('class'); }
      if ('style' in o) { o.style ? el.setAttribute('style', o.style) : el.removeAttribute('style'); }
      if ('text' in o) el.textContent = o.text;
      select(el);
    },
    applyHtml(h) {
      const el = S.sel; if (!el) return;
      el.insertAdjacentHTML('afterend', h);
      const nx = el.nextElementSibling;
      el.remove();
      if (nx) select(nx); else { S.sel = null; BUS({ t: 'deselect' }); render(); }
    },
    evalCode(code) {
      let res;
      try { res = (0, eval)(code); }
      catch (e) { BUS({ t: 'eval', ok: false, text: String((e && e.stack) || e) }); return; }
      if (res && typeof res.then === 'function') {
        res.then(v => BUS({ t: 'eval', ok: true, text: 'Promise → ' + fmt(v) }),
                 e => BUS({ t: 'eval', ok: false, text: 'Promise rejected: ' + fmt(e) }));
      } else BUS({ t: 'eval', ok: true, text: fmt(res) });
    }
  };
})();
