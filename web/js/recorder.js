/*
 * DevBrowser session recorder (page side, main world).
 *
 * Injected by dbrowser/recorder.py. The Python side replaces the marker below with a JSON
 * config. While recording, events are buffered and streamed to Python through the same
 * console bridge the devtools use ("__DT__" + JSON).
 *
 * Event kinds (all carry t = ms since the recording started):
 *   snap  full DOM snapshot            ch  children of a node changed
 *   at    attribute changed            tx  text node changed
 *   cl    mouse button / click         mv  mouse move
 *   key   keyboard                     in  input / change value
 *   sc    scroll                       rs  viewport resize
 *   fc    focus / blur                 sub form submit
 *   co    console message              er  error / unhandled rejection
 *   net   fetch / XHR                  nv  history navigation (pushState, popstate, hashchange)
 */
(function () {
  'use strict';
  if (window.__dtrec) return;

  const CFG = Object.assign({}, /*__REC_CONFIG__*/ {});
  const XHTML = 'http://www.w3.org/1999/xhtml';
  const NATIVE_DEBUG = console.debug.bind(console);
  const send = o => { try { NATIVE_DEBUG('__DT__' + JSON.stringify(o)); } catch (e) {} };

  const R = {
    on: false, t0: 0, buf: [], n: 0, capped: false, mo: null, flushT: 0, kfT: 0,
    known: new WeakSet(), ids: new WeakMap(), nextId: 1, cnt: 0, seq: 0
  };
  const MAX_EVENTS = CFG.max_events || 200000;
  const MAXIN = CFG.max_input_chars || 2000;
  const MASK = new Set((CFG.mask_input_types || ['password']).map(s => String(s).toLowerCase()));
  const SKIP = { __dt_host: 1, __dt_outline: 1 };
  const skipNode = n => !!n && n.nodeType === 1 && !!SKIP[n.getAttribute('id')];
  const rid = n => { let i = R.ids.get(n); if (!i) { i = R.nextId++; R.ids.set(n, i); } return i; };
  const maskVal = v => '\u2022'.repeat(Math.min(String(v).length, 64));
  const str = v => {
    if (typeof v === 'string') return v;
    try { return (window.__dt && window.__dt.fmt) ? window.__dt.fmt(v) : String(v); } catch (e) { return '[unprintable]'; }
  };

  function push(ev) {
    if (!R.on) return;
    if (R.n >= MAX_EVENTS) {
      if (!R.capped) { R.capped = true; send({ t: 'rec_cap' }); }
      return;
    }
    ev.t = Date.now() - R.t0;
    R.n++;
    R.buf.push(ev);
  }

  function flush() {
    if (!R.buf.length) return;
    const b = R.buf; R.buf = [];
    let s;
    try { s = JSON.stringify({ t: 'rec', ev: b }); } catch (e) { return; }
    const CH = 300000;
    if (s.length <= CH) { NATIVE_DEBUG('__DT__' + s); return; }
    const id = ++R.seq, n = Math.ceil(s.length / CH);
    for (let i = 0; i < n; i++)
      NATIVE_DEBUG('__DT__' + JSON.stringify({ t: 'rec_part', id, i, n, d: s.slice(i * CH, (i + 1) * CH) }));
  }

  // ---------- serialisation ----------
  const absUrl = v => { try { return new URL(v, document.baseURI).href; } catch (e) { return v; } };
  function absCss(s) {
    return String(s)
      .replace(/url\(\s*(['"]?)(?!data:|#|about:|blob:)([^'")]+?)\1\s*\)/gi, (m, q, u) => 'url("' + absUrl(u) + '")')
      .replace(/@import\s+(['"])([^'"]+)\1/gi, (m, q, u) => '@import "' + absUrl(u) + '"');
  }
  function attrVal(el, name, value) {
    const n = name.toLowerCase(), tag = el.localName;
    if (n === 'src' || n === 'href' || n === 'poster' || n === 'action' || (n === 'data' && tag === 'object')) {
      if (/^\s*javascript:/i.test(value)) return '#';
      if (value.charAt(0) === '#' || /^(data|blob|about|mailto|tel):/i.test(value)) return value;
      return absUrl(value);
    }
    if (n === 'srcset') {
      return value.split(',').map(p => {
        p = p.trim(); const i = p.search(/\s/);
        return i < 0 ? absUrl(p) : absUrl(p.slice(0, i)) + p.slice(i);
      }).join(', ');
    }
    if (n === 'style') return absCss(value);
    if (n === 'value' && tag === 'input' && MASK.has((el.type || '').toLowerCase())) return maskVal(value);
    return value;
  }
  function textVal(n) {
    const p = n.parentNode, v = n.nodeValue || '';
    return (p && p.localName === 'style') ? absCss(v) : v;
  }
  function kids(n, refOk) {
    const out = [];
    for (let c = n.firstChild; c; c = c.nextSibling) {
      const s = (refOk && R.known.has(c)) ? { ref: rid(c) } : ser(c, refOk);
      if (s) out.push(s);
    }
    return out;
  }
  function serEl(n, id, refOk) {
    const tag = n.localName, o = { id, ty: 1, tag, a: {} };
    if (n.namespaceURI && n.namespaceURI !== XHTML) o.ns = n.namespaceURI;
    for (const at of n.attributes) {
      if (/^on/i.test(at.name)) continue;
      o.a[at.name] = attrVal(n, at.name, at.value);
    }
    if (tag === 'input') {
      const ty = (n.type || 'text').toLowerCase();
      if (ty === 'checkbox' || ty === 'radio') o.chk = n.checked;
      else if (ty !== 'file') o.val = MASK.has(ty) ? maskVal(n.value) : String(n.value).slice(0, MAXIN);
    } else if (tag === 'textarea') o.val = String(n.value).slice(0, MAXIN);
    else if (tag === 'select') o.val = n.value;

    if (tag === 'script' || tag === 'noscript') o.ch = [];
    else if (tag === 'style' && !n.firstChild && n.sheet) {
      let css = '';
      try { css = Array.from(n.sheet.cssRules).map(r => r.cssText).join('\n'); } catch (e) {}
      o.ch = css ? [{ id: R.nextId++, ty: 3, v: absCss(css) }] : [];
    } else o.ch = kids(n, refOk);
    return o;
  }
  function ser(n, refOk) {
    if (skipNode(n)) return null;
    const id = rid(n);
    R.known.add(n); R.cnt++;
    switch (n.nodeType) {
      case 1: return serEl(n, id, refOk);
      case 3: return { id, ty: 3, v: textVal(n) };
      case 8: return { id, ty: 8, v: n.nodeValue || '' };
      case 9: return { id, ty: 9, ch: kids(n, refOk) };
      case 10: return { id, ty: 10, name: n.name, pub: n.publicId, sys: n.systemId };
    }
    R.known.delete(n); R.cnt--;
    return null;
  }

  function snapshot(why) {
    drain();
    R.known = new WeakSet();      // the replayer rebuilds its node map from this snapshot
    R.cnt = 0;
    const doc = ser(document, false);
    push({ k: 'snap', why: why || '', url: location.href, title: document.title, w: innerWidth, h: innerHeight,
           sx: scrollX, sy: scrollY, nodes: R.cnt, doc });
  }

  // ---------- DOM mutations ----------
  function onMut(list) {
    if (!R.on) return;
    const kidT = new Set(), attrs = new Map(), texts = new Set();
    // pass 1: decide what changed, using what was known *before* anything is serialised
    for (const m of list) {
      const t = m.target;
      if (!R.known.has(t) || skipNode(t)) continue;
      if (m.type === 'childList') {
        const rel = Array.from(m.addedNodes).concat(Array.from(m.removedNodes));
        if (rel.length && rel.every(skipNode)) continue;
        kidT.add(t);
      } else if (m.type === 'attributes') {
        let s = attrs.get(t); if (!s) attrs.set(t, s = new Set());
        s.add(m.attributeName);
      } else if (m.type === 'characterData') texts.add(t);
    }
    // pass 2: emit
    kidT.forEach(t => push({ k: 'ch', id: rid(t), c: kids(t, true) }));
    attrs.forEach((names, el) => names.forEach(name => {
      if (/^on/i.test(name)) return;
      const v = el.getAttribute(name);
      push({ k: 'at', id: rid(el), n: name, v: v === null ? null : attrVal(el, name, v) });
    }));
    texts.forEach(t => push({ k: 'tx', id: rid(t), v: textVal(t) }));
  }
  function drain() {
    if (!R.mo) return;
    const recs = R.mo.takeRecords();
    if (recs.length) onMut(recs);
  }

  // ---------- user interaction ----------
  const elOf = e => { const t = e.target; return t && t.nodeType === 1 ? t : (t && t.parentElement) || null; };
  const idOf = e => { const el = elOf(e); return el && !skipNode(el) ? rid(el) : 0; };
  function lab(el) {
    if (!el) return '';
    let s = el.localName + (el.getAttribute('id') ? '#' + el.getAttribute('id') : '') +
      Array.from(el.classList).slice(0, 2).map(c => '.' + c).join('');
    if (el.localName !== 'input' && el.localName !== 'textarea') {
      const t = (el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 30);
      if (t) s += ' "' + t + '"';
    }
    return s;
  }
  const isSecret = el => !!el && el.localName === 'input' && MASK.has((el.type || '').toLowerCase());
  const win = window;
  const L = (type, fn) => win.addEventListener(type, fn, true);

  let lastMove = 0;
  L('mousemove', e => {
    if (!R.on || CFG.record_mouse === false) return;
    const n = Date.now();
    if (n - lastMove < (CFG.mouse_interval_ms || 40)) return;
    lastMove = n;
    push({ k: 'mv', x: e.clientX, y: e.clientY });
  });
  ['mousedown', 'mouseup', 'click', 'dblclick', 'contextmenu'].forEach(ty => L(ty, e => {
    if (!R.on || CFG.record_mouse === false) return;
    drain();
    push({ k: 'cl', ty, x: e.clientX, y: e.clientY, b: e.button, id: idOf(e), lb: (ty === 'click' || ty === 'dblclick') ? lab(elOf(e)) : '' });
  }));
  ['keydown', 'keyup'].forEach(ty => L(ty, e => {
    if (!R.on || CFG.record_keys === false) return;
    const el = elOf(e), secret = isSecret(el);
    const mods = ['ctrl', 'alt', 'shift', 'meta'].filter(m => e[m + 'Key']);
    push({ k: 'key', ty, key: (secret && e.key.length === 1) ? '\u2022' : e.key, code: secret ? '' : e.code, mods, id: idOf(e) });
  }));
  const onValue = e => {
    if (!R.on) return;
    const el = elOf(e);
    if (!el) return;
    const tag = el.localName;
    if (tag !== 'input' && tag !== 'textarea' && tag !== 'select') return;
    drain();
    const ev = { k: 'in', id: rid(el) };
    const ty = (el.type || '').toLowerCase();
    if (ty === 'checkbox' || ty === 'radio') ev.chk = el.checked;
    else ev.val = MASK.has(ty) ? maskVal(el.value) : String(el.value).slice(0, MAXIN);
    push(ev);
  };
  L('input', onValue); L('change', onValue);
  ['focusin', 'focusout'].forEach(ty => L(ty, e => { if (R.on) push({ k: 'fc', ty, id: idOf(e) }); }));
  L('submit', e => { if (R.on) push({ k: 'sub', id: idOf(e) }); });
  L('resize', () => { if (R.on) push({ k: 'rs', w: innerWidth, h: innerHeight }); });

  const SC = new Map(); let scT = 0;
  L('scroll', e => {
    if (!R.on) return;
    const t = e.target, isDoc = t === document;
    if (!isDoc && (!t || t.nodeType !== 1 || skipNode(t))) return;
    SC.set(t, isDoc ? [scrollX, scrollY] : [t.scrollLeft, t.scrollTop]);
    if (!scT) scT = setTimeout(() => {
      scT = 0;
      SC.forEach((v, el) => push({ k: 'sc', id: rid(el), x: v[0], y: v[1] }));
      SC.clear();
    }, CFG.scroll_interval_ms || 60);
  });

  // ---------- console, errors, network, history ----------
  if (CFG.record_console !== false) {
    ['log', 'info', 'warn', 'error', 'debug'].forEach(k => {
      const prev = console[k];
      console[k] = function () {
        const first = arguments[0];
        if (R.on && !(typeof first === 'string' && first.indexOf('__DT__') === 0))
          push({ k: 'co', l: k, m: Array.prototype.map.call(arguments, str).join(' ').slice(0, 5000) });
        return prev.apply(console, arguments);
      };
    });
  }
  win.addEventListener('error', e => {
    if (!R.on) return;
    if (e.target && e.target !== win) {
      const t = e.target;
      push({ k: 'er', m: 'Failed to load <' + (t.localName || '?') + '> ' + (t.src || t.href || ''), src: '' });
    } else push({ k: 'er', m: e.message || 'Script error', src: (e.filename || '') + ':' + (e.lineno || 0) + ':' + (e.colno || 0) });
  }, true);
  win.addEventListener('unhandledrejection', e => {
    if (R.on) push({ k: 'er', m: 'Unhandled rejection: ' + str(e.reason), src: '' });
  });

  if (CFG.record_network !== false) {
    if (win.fetch) {
      const of = win.fetch;
      win.fetch = function (input, init) {
        if (!R.on) return of.apply(this, arguments);
        const t = Date.now();
        let url = '', m = 'GET';
        try {
          url = absUrl(typeof input === 'string' ? input : (input && input.url) || String(input));
          m = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
        } catch (e) {}
        return of.apply(this, arguments).then(r => {
          push({ k: 'net', via: 'fetch', m, u: url, s: r.status, ms: Date.now() - t });
          return r;
        }, err => {
          push({ k: 'net', via: 'fetch', m, u: url, s: 0, ms: Date.now() - t, err: String(err) });
          throw err;
        });
      };
    }
    const xo = XMLHttpRequest.prototype.open, xs = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (m, u) { this.__rec = [String(m).toUpperCase(), u]; return xo.apply(this, arguments); };
    XMLHttpRequest.prototype.send = function () {
      if (R.on && this.__rec) {
        const t = Date.now(), x = this;
        x.addEventListener('loadend', () => push({ k: 'net', via: 'xhr', m: x.__rec[0], u: absUrl(String(x.__rec[1])), s: x.status, ms: Date.now() - t }));
      }
      return xs.apply(this, arguments);
    };
  }
  ['pushState', 'replaceState'].forEach(k => {
    const o = history[k];
    history[k] = function () {
      const r = o.apply(this, arguments);
      if (R.on) push({ k: 'nv', ty: k, u: location.href });
      return r;
    };
  });
  win.addEventListener('popstate', () => { if (R.on) push({ k: 'nv', ty: 'popstate', u: location.href }); });
  win.addEventListener('hashchange', () => { if (R.on) push({ k: 'nv', ty: 'hashchange', u: location.href }); });
  win.addEventListener('pagehide', () => { if (R.on) { drain(); flush(); } }, true);

  // ---------- public API ----------
  const api = {
    start(t0, why) {
      if (R.on) return;
      R.on = true; R.t0 = t0 || Date.now(); R.n = 0; R.capped = false; R.buf = [];
      R.mo = new MutationObserver(onMut);
      R.mo.observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
      R.flushT = setInterval(flush, CFG.flush_ms || 250);
      if (CFG.keyframe_s > 0) R.kfT = setInterval(() => snapshot('keyframe'), CFG.keyframe_s * 1000);
      snapshot(why || 'start');
    },
    stop() {
      if (!R.on) return;
      drain(); flush();
      R.on = false;
      if (R.mo) { R.mo.disconnect(); R.mo = null; }
      clearInterval(R.flushT); clearInterval(R.kfT);
    },
    snapshot(why) { if (R.on) snapshot(why || 'manual'); },
    state() { return { on: R.on, events: R.n, capped: R.capped }; }
  };
  window.__dtrec = api;
  // Injected at document creation while a recording is running (navigation): resume at once.
  if (CFG.record_start) api.start(CFG.record_start, 'navigate');
})();
