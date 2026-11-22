/*
 * DevBrowser recording player (runs inside web/html/replay.html).
 *
 * Rebuilds the recorded DOM inside a script-less, sandboxed iframe, then applies the
 * recorded events on top of it (mutations, input values, scroll, viewport size) while
 * drawing the mouse cursor, clicks and highlights in an overlay. Console, network,
 * DOM tree and element inspector panels all read from the replayed state at time T.
 *
 * Public API (used by the Qt window):  window.__rp.load / getRecording / exportHtml / exportLog / state
 */
(function () {
  'use strict';

  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const XHTML = 'http://www.w3.org/1999/xhtml';
  const ROW = 20;
  const MAX_TREE_ROWS = 4000;
  const FLASH_MS = 700;
  const FORCE_SNAP = { start: 1, navigate: 1 };   // other snapshots (keyframe/load/manual) only matter when seeking

  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clip = (s, n) => { s = String(s == null ? '' : s); return s.length > n ? s.slice(0, n) + '…' : s; };
  const f1 = v => String(Math.round(v * 10) / 10);
  function fmtT(ms) {
    ms = Math.max(0, Math.round(ms));
    const m = Math.floor(ms / 60000), s = Math.floor(ms / 1000) % 60, r = ms % 1000;
    return m + ':' + String(s).padStart(2, '0') + '.' + String(r).padStart(3, '0');
  }
  function copyText(t) {
    const a = document.createElement('textarea');
    a.value = t; a.style.cssText = 'position:fixed;left:-999px;top:0;opacity:0';
    document.body.appendChild(a); a.select();
    try { document.execCommand('copy'); } catch (e) {}
    a.remove();
    toast('Copied to clipboard');
  }
  let toastT = 0;
  function toast(msg) {
    const t = $('#toast'); if (!t) return;
    t.textContent = msg; t.classList.add('on');
    clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove('on'), 1800);
  }

  // ------------------------------------------------------------------ state
  const RP = {
    rec: null, evs: [], snaps: [], dur: 1, t: 0, idx: -1,
    playing: false, speed: 1, last: 0, skipIdle: false,
    d: null, nodes: new Map(), rev: new WeakMap(), synth: 0,
    view: { w: 1280, h: 800, url: '', title: '' },
    cur: { x: 0, y: 0, has: false, down: false }, focus: 0, key: null,
    flashes: [], clicks: [], selId: 0, hoverId: 0, inspect: false,
    scale: 1, expanded: new Set(), showCursor: true, showMut: true, follow: true,
    bookmarks: [], tab: 'events', treeT: 0, dragging: false
  };
  const L = { ev: [], co: [], net: [] };
  const F = $('#frame');

  // ------------------------------------------------------------------ virtual list
  class VList {
    constructor(host, rowFn, onPick) {
      this.h = host; this.rowFn = rowFn; this.items = []; this.cur = -1; this.sel = -1;
      host.classList.add('vl');
      this.sp = document.createElement('div'); this.sp.className = 'vl-sp';
      this.rows = document.createElement('div'); this.rows.className = 'vl-rows';
      host.append(this.sp, this.rows);
      host.addEventListener('scroll', () => this.draw());
      host.addEventListener('click', e => { const r = e.target.closest('[data-i]'); if (r) onPick(+r.dataset.i); });
    }
    set(items) { this.items = items; this.sp.style.height = items.length * ROW + 'px'; this.sel = -1; this.draw(); }
    draw() {
      const top = this.h.scrollTop, hh = this.h.clientHeight || 300;
      const a = Math.max(0, Math.floor(top / ROW) - 4), b = Math.min(this.items.length, Math.ceil((top + hh) / ROW) + 4);
      let html = '';
      for (let i = a; i < b; i++) html += this.rowFn(this.items[i], i, i === this.cur, i === this.sel);
      this.rows.style.transform = 'translateY(' + a * ROW + 'px)';
      this.rows.innerHTML = html;
    }
    reveal(i) {
      if (i < 0) return;
      const top = i * ROW, h = this.h;
      if (top < h.scrollTop || top + ROW > h.scrollTop + h.clientHeight) h.scrollTop = Math.max(0, top - h.clientHeight / 2);
    }
  }

  // ------------------------------------------------------------------ event text
  const KLAB = { snap: 'SNAP', ch: 'DOM', at: 'ATTR', tx: 'TEXT', cl: 'MOUSE', mv: 'MOVE', key: 'KEY', in: 'INPUT', sc: 'SCROLL',
                 rs: 'SIZE', fc: 'FOCUS', sub: 'SUBMIT', co: 'LOG', er: 'ERROR', net: 'NET', nv: 'NAV' };
  const GROUPS = {
    dom: ['snap', 'ch', 'at', 'tx'], clicks: ['cl'], moves: ['mv'], keys: ['key', 'in'],
    page: ['sc', 'rs', 'fc', 'sub', 'nv'], console: ['co'], errors: ['er'], net: ['net']
  };
  function desc(e) {
    switch (e.k) {
      case 'snap': return 'Snapshot (' + e.why + ') ' + e.url + ' · ' + e.nodes + ' nodes';
      case 'ch': {
        const added = (e.c || []).filter(c => c.ref == null).length;
        return (e._l || '#' + e.id) + ' children → ' + (e.c || []).length + (added ? ' (' + added + ' new)' : '');
      }
      case 'at': return (e._l || '#' + e.id) + ' [' + e.n + '] ' + (e.v === null ? 'removed' : '= "' + clip(e.v, 120) + '"');
      case 'tx': return 'text #' + e.id + ' = "' + clip(e.v, 120) + '"';
      case 'cl': return e.ty + ' at (' + Math.round(e.x) + ', ' + Math.round(e.y) + ') ' + (e.lb || '');
      case 'mv': return 'mouse (' + Math.round(e.x) + ', ' + Math.round(e.y) + ')';
      case 'key': return e.ty + ' ' + (e.mods && e.mods.length ? e.mods.join('+') + '+' : '') + e.key;
      case 'in': return (e._l || '#' + e.id) + (e.chk !== undefined ? ' checked = ' + e.chk : ' value = "' + clip(e.val, 120) + '"');
      case 'sc': return 'scroll ' + (e._l || '#' + e.id) + ' to (' + Math.round(e.x) + ', ' + Math.round(e.y) + ')';
      case 'rs': return 'viewport ' + e.w + '×' + e.h;
      case 'fc': return e.ty + ' ' + (e._l || (e.id ? '#' + e.id : ''));
      case 'sub': return 'submit ' + (e._l || '#' + e.id);
      case 'co': return '[' + e.l + '] ' + clip(e.m, 200);
      case 'er': return clip(e.m, 200) + (e.src ? '  ' + e.src : '');
      case 'net': return e.m + ' ' + e.u + ' → ' + (e.s || 'ERR') + ' (' + e.ms + ' ms)';
      case 'nv': return e.ty + ' ' + e.u;
    }
    return e.k;
  }

  // labels ("div#app.main") for node-related events, computed by a light replay of the id map
  function indexLabels() {
    let vm = new Map();
    const reg = n => {
      if (!n || n.ref != null) return;
      if (n.ty === 1) { vm.set(n.id, { tag: n.tag, id: (n.a && n.a.id) || '', cls: (n.a && n.a.class) || '' }); (n.ch || []).forEach(reg); }
      else if (n.ty === 9) (n.ch || []).forEach(reg);
    };
    const lbl = id => {
      const o = vm.get(id);
      return o ? o.tag + (o.id ? '#' + o.id : '') + (o.cls ? '.' + o.cls.trim().split(/\s+/).slice(0, 2).join('.') : '') : '';
    };
    for (const e of RP.evs) {
      if (e.k === 'snap') { vm = new Map(); reg(e.doc); }
      else if (e.k === 'ch') (e.c || []).forEach(reg);
      else if (e.k === 'at') {
        const o = vm.get(e.id);
        if (o) { if (e.n === 'id') o.id = e.v || ''; else if (e.n === 'class') o.cls = e.v || ''; }
      }
      if (e.id) e._l = lbl(e.id) || (e.k === 'at' || e.k === 'ch' ? '#' + e.id : '');
    }
  }

  // ------------------------------------------------------------------ DOM replay
  function idOf(n) {
    let id = RP.rev.get(n);
    if (!id) { id = --RP.synth; RP.rev.set(n, id); RP.nodes.set(id, n); }
    return id;
  }
  function setAttr(el, name, v) {
    if (/^on/i.test(name)) return;
    if (name.toLowerCase() === 'http-equiv' && /refresh/i.test(v)) return;
    try { el.setAttribute(name, v); } catch (e) {}
  }
  function build(s, d) {
    if (!s) return null;
    if (s.ref != null) return RP.nodes.get(s.ref) || null;
    let n = null;
    if (s.ty === 1) {
      try { n = d.createElementNS(s.ns || XHTML, s.tag); } catch (e) { n = d.createComment('invalid <' + s.tag + '>'); }
      if (n.nodeType === 1) {
        for (const k in s.a) setAttr(n, k, s.a[k]);
        (s.ch || []).forEach(c => { const x = build(c, d); if (x) n.appendChild(x); });
        if (s.val !== undefined && 'value' in n) { try { n.value = s.val; } catch (e) {} }
        if (s.chk !== undefined && 'checked' in n) n.checked = !!s.chk;
      }
    } else if (s.ty === 3) n = d.createTextNode(s.v);
    else if (s.ty === 8) n = d.createComment(s.v);
    else return null;
    RP.nodes.set(s.id, n); RP.rev.set(n, s.id);
    return n;
  }
  function freshDocument(doctype) {
    const d = F.contentDocument;
    d.open(); d.write(doctype + '<html></html>'); d.close();
    return d;
  }
  function doctypeStr(doc) {
    const dt = (doc.ch || []).find(c => c.ty === 10);
    if (!dt || !dt.name) return '';
    return '<!DOCTYPE ' + dt.name + (dt.pub ? ' PUBLIC "' + dt.pub + '"' + (dt.sys ? ' "' + dt.sys + '"' : '') : (dt.sys ? ' SYSTEM "' + dt.sys + '"' : '')) + '>';
  }
  function setViewport(w, h) {
    if (!w || !h) return;
    RP.view.w = w; RP.view.h = h;
    F.style.width = w + 'px'; F.style.height = h + 'px';
    fit();
  }
  function scrollNode(id, x, y) {
    const n = RP.nodes.get(id);
    if (!n || !RP.d) return;
    if (n === RP.d) { try { RP.d.defaultView.scrollTo(x, y); } catch (e) {} }
    else if (n.nodeType === 1) { n.scrollLeft = x; n.scrollTop = y; }
  }
  function applySnap(e) {
    const d = freshDocument(doctypeStr(e.doc));
    RP.d = d; RP.nodes = new Map(); RP.rev = new WeakMap(); RP.synth = 0;
    RP.nodes.set(e.doc.id, d); RP.rev.set(d, e.doc.id);
    for (const c of e.doc.ch || []) {
      if (c.ty === 1) { const el = build(c, d); if (el) d.replaceChild(el, d.documentElement); }
    }
    RP.view.url = e.url; RP.view.title = e.title;
    setViewport(e.w, e.h);
    RP.focus = 0; RP.flashes = [];
    const sx = e.sx || 0, sy = e.sy || 0;
    scrollNode(e.doc.id, sx, sy);
    setTimeout(() => scrollNode(e.doc.id, sx, sy), 120);   // content may still be laying out
    if (!RP.expanded.size) { RP.expanded.add(idOf(d.documentElement)); if (d.body) RP.expanded.add(idOf(d.body)); }
  }
  function applyCh(e) {
    const t = RP.nodes.get(e.id), d = RP.d;
    if (!t || !d) return;
    const list = [];
    for (const c of e.c || []) { const n = build(c, d); if (n) list.push(n); }
    if (t.nodeType === 9) {
      const el = list.find(n => n.nodeType === 1);
      if (el && t.documentElement !== el) { if (t.documentElement) t.replaceChild(el, t.documentElement); else t.appendChild(el); }
      return;
    }
    const keep = new Set(list);
    for (let c = t.firstChild; c;) { const nx = c.nextSibling; if (!keep.has(c)) t.removeChild(c); c = nx; }
    for (let i = 0; i < list.length; i++) {
      const at = t.childNodes[i];
      if (at !== list[i]) t.insertBefore(list[i], at || null);
    }
  }
  function flash(id, live) {
    if (live && RP.showMut) RP.flashes.push({ id, until: performance.now() + FLASH_MS });
  }
  function applyEv(e, live) {
    switch (e.k) {
      case 'snap':
        if (FORCE_SNAP[e.why] || !RP.d) applySnap(e);
        else { RP.view.url = e.url; RP.view.title = e.title; }
        break;
      case 'ch': applyCh(e); flash(e.id, live); break;
      case 'at': {
        const n = RP.nodes.get(e.id);
        if (n && n.nodeType === 1) {
          if (e.v === null) n.removeAttribute(e.n); else setAttr(n, e.n, e.v);
          if (e.n === 'value' && 'value' in n && e.v !== null) { try { n.value = e.v; } catch (x) {} }
          flash(e.id, live);
        }
        break;
      }
      case 'tx': { const n = RP.nodes.get(e.id); if (n) { n.nodeValue = e.v; flash(n.parentNode ? idOf(n.parentNode) : 0, live); } break; }
      case 'mv': RP.cur.x = e.x; RP.cur.y = e.y; RP.cur.has = true; break;
      case 'cl':
        RP.cur.x = e.x; RP.cur.y = e.y; RP.cur.has = true;
        if (e.ty === 'mousedown') RP.cur.down = true; else if (e.ty === 'mouseup') RP.cur.down = false;
        if (live && (e.ty === 'click' || e.ty === 'dblclick' || e.ty === 'contextmenu')) RP.clicks.push({ x: e.x, y: e.y, until: performance.now() + 600 });
        break;
      case 'in': {
        const n = RP.nodes.get(e.id);
        if (n && n.nodeType === 1) {
          if (e.chk !== undefined) n.checked = !!e.chk; else { try { n.value = e.val; } catch (x) {} }
          flash(e.id, live);
        }
        break;
      }
      case 'sc': scrollNode(e.id, e.x, e.y); break;
      case 'rs': setViewport(e.w, e.h); break;
      case 'fc': RP.focus = e.ty === 'focusin' ? e.id : 0; break;
      case 'key': if (e.ty === 'keydown' && live) RP.key = { text: (e.mods && e.mods.length ? e.mods.join('+') + '+' : '') + e.key, until: performance.now() + 900 }; break;
      case 'nv': RP.view.url = e.u; break;
    }
  }

  // ------------------------------------------------------------------ seeking / playback
  function lastIdxAtOrBefore(t) {
    const a = RP.evs; let lo = 0, hi = a.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (a[m].t <= t) lo = m + 1; else hi = m; }
    return lo - 1;
  }
  function lastSnapAtOrBefore(idx) {
    const a = RP.snaps; let lo = 0, hi = a.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (a[m] <= idx) lo = m + 1; else hi = m; }
    return lo ? a[lo - 1] : -1;
  }
  function blankDoc() {
    RP.d = freshDocument(''); RP.nodes = new Map(); RP.rev = new WeakMap(); RP.synth = 0; RP.focus = 0;
    RP.cur.has = false; RP.view.url = ''; RP.view.title = '';
  }
  function moveTo(target, force) {
    const evs = RP.evs;
    let from = RP.idx;
    const back = target < from;
    if (back || force || from < 0 || target - from > 600) {
      const si = lastSnapAtOrBefore(target);
      if (si < 0) { blankDoc(); from = -1; }
      else if (back || force || from < 0 || si > from) { RP.cur.has = false; RP.cur.down = false; applySnap(evs[si]); from = si; }
    }
    for (let i = from + 1; i <= target; i++) applyEv(evs[i], false);
    RP.idx = target;
  }
  function seek(t, force) {
    t = Math.min(Math.max(0, t), RP.dur);
    let target = lastIdxAtOrBefore(t);
    if (target < 0 && RP.evs.length) target = 0;      // before the first event: show the opening snapshot
    RP.t = t;
    if (target !== RP.idx || force) moveTo(target, force);
    RP.flashes = []; RP.clicks = [];
    uiUpdate(true);
  }
  function seekToEvent(i) {
    if (i < 0 || i >= RP.evs.length) return;
    RP.t = RP.evs[i].t;
    moveTo(i, false);
    RP.flashes = []; RP.clicks = [];
    uiUpdate(true);
  }
  function advanceTo(t) {
    RP.t = t;
    const target = lastIdxAtOrBefore(t);
    if (target < RP.idx) { moveTo(target, false); return; }
    for (let i = RP.idx + 1; i <= target; i++) applyEv(RP.evs[i], true);
    RP.idx = target;
  }
  function tick(ts) {
    if (!RP.playing) return;
    let t = RP.t + (ts - RP.last) * RP.speed;
    RP.last = ts;
    if (RP.skipIdle) {
      const nx = RP.evs[RP.idx + 1];
      if (nx && nx.t - RP.t > 1500 && t < nx.t - 300) t = nx.t - 300;
    }
    if (t >= RP.dur) { advanceTo(RP.dur); pause(); return; }
    advanceTo(t);
    uiUpdate(false);
    requestAnimationFrame(tick);
  }
  function play() {
    if (!RP.rec) return;
    if (RP.t >= RP.dur) seek(0, true);
    RP.playing = true; RP.last = performance.now();
    $('#bPlay').textContent = '⏸'; $('#bPlay').title = 'Pause (Space)';
    requestAnimationFrame(tick);
  }
  function pause() {
    RP.playing = false;
    $('#bPlay').textContent = '▶'; $('#bPlay').title = 'Play (Space)';
    RP.flashes = []; RP.clicks = [];
    uiUpdate(true);
  }
  const toggle = () => (RP.playing ? pause() : play());
  function stepEvent(dir) {
    if (!RP.rec) return;
    if (RP.playing) pause();
    let i = RP.idx + dir;
    while (i >= 0 && i < RP.evs.length && RP.evs[i].k === 'mv') i += dir;
    if (i >= 0 && i < RP.evs.length) seekToEvent(i);
  }
  function jumpProblem(dir) {
    if (!RP.rec) return;
    const isP = e => e.k === 'er' || (e.k === 'co' && e.l === 'error') || (e.k === 'net' && (e.s === 0 || e.s >= 400));
    for (let i = RP.idx + dir; i >= 0 && i < RP.evs.length; i += dir) {
      if (isP(RP.evs[i])) { if (RP.playing) pause(); seekToEvent(i); return; }
    }
    toast('No more problems in that direction');
  }

  // ------------------------------------------------------------------ layout
  function fit() {
    const st = $('#stage'), z = $('#zoom').value, { w, h } = RP.view;
    const aw = st.clientWidth - 24, ah = st.clientHeight - 24;
    let s = z === 'fit' ? Math.min(1, aw / w, ah / h) : parseFloat(z) / 100;
    s = Math.max(0.05, s || 1);
    RP.scale = s;
    const sc = $('#scaler');
    sc.style.width = w + 'px'; sc.style.height = h + 'px'; sc.style.transform = 'scale(' + s + ')';
    const wr = $('#wrapper');
    wr.style.width = Math.round(w * s) + 'px'; wr.style.height = Math.round(h * s) + 'px';
    $('#vp').textContent = w + '×' + h + ' @ ' + Math.round(s * 100) + '%';
  }

  // ------------------------------------------------------------------ overlay
  function elOf(id) {
    const n = RP.nodes.get(id);
    if (!n) return null;
    const e = n.nodeType === 1 ? n : n.parentElement;
    return e && e.isConnected ? e : null;
  }
  function boxHtml(el, role) {
    let cs, r;
    try { cs = RP.d.defaultView.getComputedStyle(el); r = el.getBoundingClientRect(); } catch (e) { return ''; }
    const px = k => parseFloat(cs[k]) || 0;
    const m = [px('marginTop'), px('marginRight'), px('marginBottom'), px('marginLeft')].map(v => Math.max(v, 0));
    const b = [px('borderTopWidth'), px('borderRightWidth'), px('borderBottomWidth'), px('borderLeftWidth')];
    const p = [px('paddingTop'), px('paddingRight'), px('paddingBottom'), px('paddingLeft')];
    const cw = Math.max(r.width - b[1] - b[3] - p[1] - p[3], 0), ch = Math.max(r.height - b[0] - b[2] - p[0] - p[2], 0);
    const ring = (x, y, iw, ih, bw, col) => '<div style="left:' + x + 'px;top:' + y + 'px;width:' + Math.max(iw, 0) + 'px;height:' + Math.max(ih, 0) +
      'px;border:solid ' + col + ';border-width:' + bw.join('px ') + 'px"></div>';
    let h = ring(r.left - m[3], r.top - m[0], r.width, r.height, m, 'rgba(246,178,107,.6)');
    h += ring(r.left, r.top, r.width - b[1] - b[3], r.height - b[0] - b[2], b, 'rgba(255,229,153,.7)');
    h += ring(r.left + b[3], r.top + b[0], cw, ch, p, 'rgba(147,196,125,.6)');
    h += '<div style="left:' + (r.left + b[3] + p[3]) + 'px;top:' + (r.top + b[0] + p[0]) + 'px;width:' + cw + 'px;height:' + ch + 'px;background:rgba(111,168,220,.55)"></div>';
    h += '<div style="left:' + r.left + 'px;top:' + r.top + 'px;width:' + r.width + 'px;height:' + r.height + 'px;box-sizing:border-box;outline:1px solid ' + (role === 'sel' ? '#0d99ff' : 'rgba(13,153,255,.7)') + '"></div>';
    const name = el.localName + (el.id ? '#' + el.id : '') + Array.from(el.classList).slice(0, 3).map(c => '.' + c).join('');
    const ty = r.top - m[0] >= 26 ? r.top - m[0] - 24 : Math.min(r.bottom + m[2] + 4, RP.view.h - 24);
    h += '<div class="tag ' + role + '" style="left:' + Math.max(0, Math.min(r.left, RP.view.w - 220)) + 'px;top:' + ty + 'px">' + esc(name) + '   ' + f1(r.width) + ' × ' + f1(r.height) + '</div>';
    return h;
  }
  function drawOverlay() {
    const ov = $('#ov');
    if (!RP.d) { ov.innerHTML = ''; return; }
    const now = performance.now(), out = [];
    RP.flashes = RP.flashes.filter(f => f.until > now);
    RP.clicks = RP.clicks.filter(c => c.until > now);
    for (const f of RP.flashes) {
      const el = elOf(f.id); if (!el) continue;
      const r = el.getBoundingClientRect();
      out.push('<div class="flash" style="left:' + r.left + 'px;top:' + r.top + 'px;width:' + r.width + 'px;height:' + r.height + 'px;opacity:' + ((f.until - now) / FLASH_MS).toFixed(2) + '"></div>');
    }
    if (RP.focus) {
      const el = elOf(RP.focus);
      if (el) { const r = el.getBoundingClientRect(); out.push('<div class="focus" style="left:' + (r.left - 2) + 'px;top:' + (r.top - 2) + 'px;width:' + (r.width + 4) + 'px;height:' + (r.height + 4) + 'px"></div>'); }
    }
    const sel = RP.selId ? elOf(RP.selId) : null;
    if (sel) out.push(boxHtml(sel, 'sel'));
    const hov = RP.hoverId && RP.hoverId !== RP.selId ? elOf(RP.hoverId) : null;
    if (hov) out.push(boxHtml(hov, 'hover'));
    for (const c of RP.clicks) {
      const k = 1 - (c.until - now) / 600;
      out.push('<div class="ripple" style="left:' + c.x + 'px;top:' + c.y + 'px;width:' + (10 + 50 * k) + 'px;height:' + (10 + 50 * k) + 'px;opacity:' + (1 - k).toFixed(2) + '"></div>');
    }
    if (RP.showCursor && RP.cur.has) {
      out.push('<div class="cursor' + (RP.cur.down ? ' down' : '') + '" style="left:' + RP.cur.x + 'px;top:' + RP.cur.y + 'px"></div>');
    }
    if (RP.key && RP.key.until > now) out.push('<div class="keytoast">' + esc(RP.key.text) + '</div>');
    ov.innerHTML = out.join('');
  }

  // inspect mode
  function pointToDoc(e) {
    const r = $('#ov').getBoundingClientRect();
    return { x: (e.clientX - r.left) / RP.scale, y: (e.clientY - r.top) / RP.scale };
  }
  function setInspect(on) {
    RP.inspect = !!on;
    $('#bInspect').classList.toggle('on', RP.inspect);
    $('#ov').classList.toggle('pick', RP.inspect);
    if (!RP.inspect) { RP.hoverId = 0; drawOverlay(); }
    else if (RP.playing) pause();
  }
  $('#ov').addEventListener('mousemove', e => {
    if (!RP.inspect || !RP.d) return;
    const p = pointToDoc(e);
    const el = RP.d.elementFromPoint(p.x, p.y);
    const id = el ? idOf(el) : 0;
    if (id !== RP.hoverId) { RP.hoverId = id; drawOverlay(); }
  });
  $('#ov').addEventListener('click', e => {
    if (!RP.inspect || !RP.d) return;
    const p = pointToDoc(e);
    const el = RP.d.elementFromPoint(p.x, p.y);
    if (el) selectById(idOf(el), true);
  });

  // ------------------------------------------------------------------ DOM tree
  const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr']);
  function treeHtml() {
    const d = RP.d;
    if (!d || !d.documentElement) return '<div class="empty">Nothing to show at this time.</div>';
    const out = []; let count = 0, truncated = false;
    const visible = c => c.nodeType === 1 || c.nodeType === 8 || (c.nodeType === 3 && c.nodeValue.trim());
    const attrs = el => {
      let s = '', n = 0;
      for (const a of el.attributes) {
        if (n++ > 8) { s += ' …'; break; }
        s += ' <span class="an">' + esc(a.name) + '</span>=<span class="av">"' + esc(clip(a.value, 60)) + '"</span>';
      }
      return s;
    };
    const walk = (n, depth) => {
      if (count > MAX_TREE_ROWS) { truncated = true; return; }
      const id = idOf(n), pad = 'padding-left:' + (depth * 14 + 4) + 'px';
      const sel = id === RP.selId ? ' sel' : '';
      if (n.nodeType === 3) { count++; out.push('<div class="tn txt' + sel + '" data-id="' + id + '" style="' + pad + '">' + esc(clip(n.nodeValue.trim(), 160)) + '</div>'); return; }
      if (n.nodeType === 8) { count++; out.push('<div class="tn cmt' + sel + '" data-id="' + id + '" style="' + pad + '">&lt;!--' + esc(clip(n.nodeValue, 120)) + '--&gt;</div>'); return; }
      if (n.nodeType !== 1) return;
      count++;
      const kids = Array.from(n.childNodes).filter(visible);
      const open = RP.expanded.has(id), tag = n.localName;
      const arrow = kids.length ? '<span class="arw" data-t="' + id + '">' + (open ? '▾' : '▸') + '</span>' : '<span class="arw"></span>';
      const head = '&lt;<span class="tg">' + esc(tag) + '</span>' + attrs(n) + '&gt;';
      if (!kids.length || VOID.has(tag)) {
        out.push('<div class="tn' + sel + '" data-id="' + id + '" style="' + pad + '">' + arrow + head + (VOID.has(tag) ? '' : '&lt;/<span class="tg">' + esc(tag) + '</span>&gt;') + '</div>');
      } else if (!open) {
        out.push('<div class="tn' + sel + '" data-id="' + id + '" style="' + pad + '">' + arrow + head + '<span class="dots">…</span>&lt;/<span class="tg">' + esc(tag) + '</span>&gt;</div>');
      } else {
        out.push('<div class="tn' + sel + '" data-id="' + id + '" style="' + pad + '">' + arrow + head + '</div>');
        kids.forEach(c => walk(c, depth + 1));
        out.push('<div class="tn close" style="' + pad + '"><span class="arw"></span>&lt;/<span class="tg">' + esc(tag) + '</span>&gt;</div>');
      }
    };
    walk(d.documentElement, 0);
    if (truncated) out.push('<div class="empty">… tree truncated (' + MAX_TREE_ROWS + ' rows). Use the query box to find nodes.</div>');
    return out.join('');
  }
  function renderTree(keepScroll) {
    const host = $('#tree'), top = host.scrollTop;
    host.innerHTML = treeHtml();
    if (keepScroll) host.scrollTop = top;
  }
  $('#tree').addEventListener('click', e => {
    const t = e.target.closest('[data-t]');
    if (t) { const id = +t.dataset.t; RP.expanded.has(id) ? RP.expanded.delete(id) : RP.expanded.add(id); renderTree(true); return; }
    const r = e.target.closest('[data-id]');
    if (r) selectById(+r.dataset.id, false);
  });
  function selectById(id, reveal) {
    const n = RP.nodes.get(id);
    if (!n) return;
    RP.selId = id;
    if (reveal) {
      for (let p = n.parentNode; p && p.nodeType === 1; p = p.parentNode) RP.expanded.add(idOf(p));
    }
    renderTree(!reveal);
    if (reveal) { const row = $('#tree .tn.sel'); if (row) row.scrollIntoView({ block: 'center' }); }
    fillInspector();
    drawOverlay();
    if (reveal && RP.tab !== 'dom' && RP.tab !== 'inspect') showTab('inspect');
  }
  function selectorOf(el) {
    if (el === el.ownerDocument.documentElement) return 'html';
    if (el.id) { try { if (el.ownerDocument.querySelectorAll('#' + CSS.escape(el.id)).length === 1) return '#' + CSS.escape(el.id); } catch (e) {} }
    const parts = []; let n = el;
    while (n && n.nodeType === 1 && n !== n.ownerDocument.documentElement) {
      let p = n.localName;
      if (n.id) { parts.unshift(p + '#' + CSS.escape(n.id)); break; }
      p += Array.from(n.classList).slice(0, 2).map(c => '.' + CSS.escape(c)).join('');
      const sib = n.parentElement ? Array.from(n.parentElement.children).filter(s => s.localName === n.localName) : [];
      if (sib.length > 1) p += ':nth-of-type(' + (sib.indexOf(n) + 1) + ')';
      parts.unshift(p); n = n.parentElement;
    }
    return parts.join(' > ');
  }
  const CPROPS = ['display', 'position', 'width', 'height', 'z-index', 'overflow', 'flex-direction', 'justify-content', 'align-items', 'gap',
                  'color', 'background-color', 'font-family', 'font-size', 'font-weight', 'line-height', 'opacity', 'visibility', 'cursor', 'transform'];
  function fillInspector() {
    const host = $('#insp'), n = RP.selId ? RP.nodes.get(RP.selId) : null;
    if (!n || !RP.d) { host.innerHTML = '<div class="empty">Nothing selected.<br>Turn on <b>Inspect</b> and click an element in the viewport, or pick a node in the DOM tab.</div>'; return; }
    if (n.nodeType !== 1) {
      host.innerHTML = '<h4>' + (n.nodeType === 3 ? 'Text node' : 'Comment') + '</h4><pre>' + esc(clip(n.nodeValue, 4000)) + '</pre>';
      return;
    }
    if (!n.isConnected) { host.innerHTML = '<div class="empty">The selected element is not in the document at this time.</div>'; return; }
    const cs = RP.d.defaultView.getComputedStyle(n), r = n.getBoundingClientRect();
    const px = k => f1(parseFloat(cs[k]) || 0);
    const rows = [];
    for (const a of n.attributes) rows.push('<tr><td>' + esc(a.name) + '</td><td>' + esc(clip(a.value, 400)) + '</td></tr>');
    const comp = CPROPS.map(k => '<tr><td>' + k + '</td><td>' + esc(cs.getPropertyValue(k)) + '</td></tr>').join('');
    const sel = selectorOf(n);
    host.innerHTML =
      '<h4>&lt;' + esc(n.localName) + '&gt; <span class="muted">' + f1(r.width) + ' × ' + f1(r.height) + ' at (' + f1(r.left) + ', ' + f1(r.top) + ')</span></h4>' +
      '<div class="kv"><b>selector</b> <code>' + esc(sel) + '</code> <button data-copy="sel">copy</button> <button data-copy="html">copy HTML</button></div>' +
      '<div class="kv"><b>margin</b> ' + ['Top', 'Right', 'Bottom', 'Left'].map(s => px('margin' + s)).join(' ') +
      ' &nbsp; <b>border</b> ' + ['Top', 'Right', 'Bottom', 'Left'].map(s => px('border' + s + 'Width')).join(' ') +
      ' &nbsp; <b>padding</b> ' + ['Top', 'Right', 'Bottom', 'Left'].map(s => px('padding' + s)).join(' ') + '</div>' +
      '<h5>Attributes</h5><table>' + (rows.join('') || '<tr><td colspan=2 class="muted">none</td></tr>') + '</table>' +
      '<h5>Computed (replayed)</h5><table>' + comp + '</table>' +
      '<h5>outerHTML</h5><pre>' + esc(clip(n.outerHTML, 3000)) + '</pre>';
    host._sel = sel; host._html = n.outerHTML;
  }
  $('#insp').addEventListener('click', e => {
    const b = e.target.closest('[data-copy]'); if (!b) return;
    copyText(b.dataset.copy === 'sel' ? $('#insp')._sel : $('#insp')._html);
  });

  // query box
  $('#q').addEventListener('keydown', e => {
    if (e.key !== 'Enter' || !RP.d) return;
    const q = e.target.value.trim(), res = $('#qres'); let found = [];
    if (!q) { res.innerHTML = ''; return; }
    try {
      if (/^text:/i.test(q)) {
        const needle = q.slice(5).trim().toLowerCase();
        found = $$('*', RP.d).filter(el => Array.from(el.childNodes).some(c => c.nodeType === 3 && c.nodeValue.toLowerCase().includes(needle)));
      } else found = Array.from(RP.d.querySelectorAll(q));
    } catch (err) { res.innerHTML = '<div class="empty">Invalid selector</div>'; return; }
    res.innerHTML = '<div class="muted pad">' + found.length + ' match(es)</div>' + found.slice(0, 200).map(el =>
      '<div class="qr" data-q="' + idOf(el) + '">' + esc(el.localName + (el.id ? '#' + el.id : '') + Array.from(el.classList).slice(0, 2).map(c => '.' + c).join('') + '  ' + clip((el.textContent || '').trim().replace(/\s+/g, ' '), 50)) + '</div>').join('');
  });
  $('#qres').addEventListener('click', e => { const r = e.target.closest('[data-q]'); if (r) selectById(+r.dataset.q, true); });

  // ------------------------------------------------------------------ lists
  let evList, coList, netList;
  const kindOn = {}; Object.keys(GROUPS).forEach(g => { kindOn[g] = g !== 'moves'; });
  const kindToGroup = {}; Object.keys(GROUPS).forEach(g => GROUPS[g].forEach(k => { kindToGroup[k] = g; }));

  function rowEv(e, i, cur, sel) {
    return '<div class="row k-' + e.k + (e._i > RP.idx ? ' fut' : '') + (cur ? ' cur' : '') + (sel ? ' sel' : '') + '" data-i="' + i + '"><span class="tm">' + fmtT(e.t) +
      '</span><span class="kd">' + KLAB[e.k] + '</span><span class="tx">' + esc(desc(e)) + '</span></div>';
  }
  function rowCo(e, i, cur, sel) {
    const lv = e.k === 'er' ? 'error' : e.l;
    return '<div class="row lv-' + lv + (e._i > RP.idx ? ' fut' : '') + (cur ? ' cur' : '') + (sel ? ' sel' : '') + '" data-i="' + i + '"><span class="tm">' + fmtT(e.t) +
      '</span><span class="kd">' + (e.k === 'er' ? 'ERR' : lv.toUpperCase()) + '</span><span class="tx">' + esc(e.m.replace(/\s+/g, ' ')) + '</span></div>';
  }
  function rowNet(e, i, cur, sel) {
    const cls = !e.s ? 'bad' : e.s >= 400 ? 'bad' : e.s >= 300 ? 'warn' : 'good';
    return '<div class="row net ' + cls + (e._i > RP.idx ? ' fut' : '') + (cur ? ' cur' : '') + (sel ? ' sel' : '') + '" data-i="' + i + '"><span class="tm">' + fmtT(e.t) +
      '</span><span class="kd">' + esc(e.m) + '</span><span class="st">' + (e.s || 'ERR') + '</span><span class="ms">' + e.ms + ' ms</span><span class="tx">' + esc(e.u) + '</span></div>';
  }
  function showDetail(el, e) {
    const c = {}; for (const k in e) if (k[0] !== '_') c[k] = e[k];
    let s = JSON.stringify(c, null, 2);
    el.textContent = s.length > 6000 ? s.slice(0, 6000) + '\n…' : s;
  }
  function countUpTo(items) {   // how many items have _i <= RP.idx
    let lo = 0, hi = items.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (items[m]._i <= RP.idx) lo = m + 1; else hi = m; }
    return lo;
  }
  function buildLists() {
    evList = evList || new VList($('#evList'), rowEv, i => { evList.sel = i; evList.draw(); showDetail($('#evDetail'), evList.items[i]); seekToEvent(evList.items[i]._i); });
    coList = coList || new VList($('#coList'), rowCo, i => { coList.sel = i; coList.draw(); showDetail($('#coDetail'), coList.items[i]); seekToEvent(coList.items[i]._i); });
    netList = netList || new VList($('#netList'), rowNet, i => { netList.sel = i; netList.draw(); showDetail($('#netDetail'), netList.items[i]); seekToEvent(netList.items[i]._i); });
    filterLists();
  }
  function filterLists() {
    const et = $('#evText').value.trim().toLowerCase();
    L.ev = RP.evs.filter(e => kindOn[kindToGroup[e.k]] && (!et || desc(e).toLowerCase().includes(et)));
    const lv = $('#coLevel').value, ct = $('#coText').value.trim().toLowerCase();
    L.co = RP.evs.filter(e => (e.k === 'co' || e.k === 'er') &&
      (lv === 'all' || (lv === 'error' ? (e.k === 'er' || e.l === 'error') : lv === 'warn' ? e.l === 'warn' : (e.k === 'co' && e.l !== 'error' && e.l !== 'warn'))) &&
      (!ct || e.m.toLowerCase().includes(ct)));
    const nt = $('#netText').value.trim().toLowerCase(), nb = $('#netBad').checked;
    L.net = RP.evs.filter(e => e.k === 'net' && (!nb || !e.s || e.s >= 400) && (!nt || (e.m + ' ' + e.u + ' ' + e.s).toLowerCase().includes(nt)));
    evList.set(L.ev); coList.set(L.co); netList.set(L.net);
    $('#evCount').textContent = L.ev.length + ' / ' + RP.evs.length;
    $('#coCount').textContent = L.co.length;
    $('#netCount').textContent = L.net.length;
    refreshLists(true);
  }
  function refreshLists(scroll) {
    const pairs = [[evList, 'events'], [coList, 'console'], [netList, 'network']];
    for (const [vl, tab] of pairs) {
      if (!vl) continue;
      vl.cur = countUpTo(vl.items) - 1;
      if (RP.tab === tab) {
        if (scroll && RP.follow) vl.reveal(vl.cur);
        vl.draw();
      }
    }
  }

  // ------------------------------------------------------------------ timeline + info
  function buildMarkers() {
    const cv = $('#marks'), w = cv.clientWidth || 600, h = 14;
    cv.width = w; cv.height = h;
    const g = cv.getContext('2d'); g.clearRect(0, 0, w, h);
    const x = t => Math.round(t / RP.dur * (w - 2)) + 1;
    const mk = (t, col, y0, y1) => { g.fillStyle = col; g.fillRect(x(t), y0, 2, y1 - y0); };
    for (const e of RP.evs) {
      if (e.k === 'er' || (e.k === 'co' && e.l === 'error')) mk(e.t, '#f85149', 0, 14);
      else if (e.k === 'co' && e.l === 'warn') mk(e.t, '#d29922', 0, 8);
      else if (e.k === 'cl' && e.ty === 'click') mk(e.t, '#0d99ff', 8, 14);
      else if (e.k === 'net' && (!e.s || e.s >= 400)) mk(e.t, '#ff9f43', 0, 10);
      else if (e.k === 'snap' && e.why === 'navigate') mk(e.t, '#3fb950', 0, 14);
    }
    for (const b of RP.bookmarks) mk(b.t, '#c678dd', 0, 14);
  }
  function fillInfo() {
    const r = RP.rec, m = r.meta || {}, counts = {};
    RP.evs.forEach(e => { counts[e.k] = (counts[e.k] || 0) + 1; });
    const pages = RP.snaps.map(i => RP.evs[i]).filter((s, i, a) => FORCE_SNAP[s.why]);
    $('#info').innerHTML =
      '<h4>' + esc(m.title || RP.view.title || 'Recording') + '</h4>' +
      '<table>' +
      '<tr><td>Start URL</td><td>' + esc(m.url || '') + '</td></tr>' +
      '<tr><td>Started</td><td>' + esc(m.started || '') + '</td></tr>' +
      '<tr><td>Duration</td><td>' + fmtT(RP.dur) + '</td></tr>' +
      '<tr><td>Events</td><td>' + RP.evs.length + '</td></tr>' +
      '<tr><td>Device</td><td>' + esc(m.device ? (m.device.label || m.device.key) : '') + '</td></tr>' +
      '<tr><td>User agent</td><td>' + esc(m.user_agent || '') + '</td></tr></table>' +
      '<h5>Events by kind</h5><table>' + Object.keys(counts).sort().map(k => '<tr><td>' + KLAB[k] + '</td><td>' + counts[k] + '</td></tr>').join('') + '</table>' +
      '<h5>Pages</h5>' + pages.map(s => '<div class="qr" data-seek="' + s.t + '">' + fmtT(s.t) + '  ' + esc(clip(s.url, 90)) + '</div>').join('') +
      '<h5>Bookmarks <button id="bAddBm">+ add at current time</button></h5>' +
      (RP.bookmarks.length ? RP.bookmarks.map((b, i) => '<div class="qr" data-seek="' + b.t + '">' + fmtT(b.t) + '  ' + esc(b.note) + ' <button data-delbm="' + i + '">×</button></div>').join('') : '<div class="muted pad">No bookmarks yet (press B).</div>');
  }
  $('#info').addEventListener('click', e => {
    const d = e.target.closest('[data-delbm]');
    if (d) { RP.bookmarks.splice(+d.dataset.delbm, 1); buildMarkers(); fillInfo(); e.stopPropagation(); return; }
    if (e.target.id === 'bAddBm') { addBookmark(); return; }
    const s = e.target.closest('[data-seek]');
    if (s) seek(+s.dataset.seek, false);
  });
  function addBookmark() {
    if (!RP.rec) return;
    const note = window.prompt('Bookmark note', 'Bookmark ' + (RP.bookmarks.length + 1));
    if (note === null) return;
    RP.bookmarks.push({ t: Math.round(RP.t), note: note || 'Bookmark' });
    RP.bookmarks.sort((a, b) => a.t - b.t);
    buildMarkers(); fillInfo();
  }

  // ------------------------------------------------------------------ UI refresh
  function showTab(name) {
    RP.tab = name;
    $$('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === name));
    $$('.pane').forEach(p => p.classList.toggle('on', p.id === 'pane-' + name));
    if (name === 'dom') renderTree(false);
    if (name === 'inspect') fillInspector();
    refreshLists(true);
  }
  function uiUpdate(full) {
    $('#time').textContent = fmtT(RP.t) + ' / ' + fmtT(RP.dur);
    if (!RP.dragging) $('#slider').value = Math.round(RP.t / RP.dur * 10000);
    $('#url').textContent = RP.view.url || '—';
    $('#ttl').textContent = RP.view.title || '';
    drawOverlay();
    if (full || !RP.playing) { refreshLists(RP.playing || full); if (RP.tab === 'dom') renderTree(true); if (RP.tab === 'inspect') fillInspector(); }
    else {
      refreshLists(true);
      const now = performance.now();
      if (RP.tab === 'dom' && now - RP.treeT > 500) { RP.treeT = now; renderTree(true); }
      if (RP.tab === 'inspect' && now - RP.treeT > 500) { RP.treeT = now; fillInspector(); }
    }
  }

  // ------------------------------------------------------------------ load / export / wiring
  function load(rec) {
    if (typeof rec === 'string') rec = JSON.parse(rec);
    if (!rec || !Array.isArray(rec.events)) throw new Error('Not a DevBrowser recording');
    pause();
    RP.rec = rec;
    RP.evs = rec.events.map((e, i) => ({ e, i })).sort((a, b) => (a.e.t - b.e.t) || (a.i - b.i)).map(x => x.e);
    RP.evs.forEach((e, i) => { e._i = i; });
    RP.snaps = []; RP.evs.forEach((e, i) => { if (e.k === 'snap') RP.snaps.push(i); });
    RP.dur = Math.max((rec.meta && rec.meta.duration_ms) || 0, RP.evs.length ? RP.evs[RP.evs.length - 1].t : 0, 1);
    RP.bookmarks = ((rec.meta && rec.meta.bookmarks) || []).map(b => ({ t: b.t, note: b.note }));
    RP.idx = -1; RP.t = 0; RP.nodes = new Map(); RP.rev = new WeakMap(); RP.selId = 0; RP.hoverId = 0; RP.expanded = new Set(); RP.cur.has = false;
    indexLabels(); buildLists(); buildMarkers(); fillInfo();
    $('#empty').style.display = RP.evs.length ? 'none' : 'flex';
    seek(0, true);
    toast('Loaded ' + RP.evs.length + ' events · ' + fmtT(RP.dur));
    return RP.evs.length;
  }
  function getRecording() {
    if (!RP.rec) return null;
    RP.rec.meta = RP.rec.meta || {};
    RP.rec.meta.bookmarks = RP.bookmarks;
    return RP.rec;
  }
  function exportHtml() {
    if (!RP.d || !RP.d.documentElement) return '';
    const dt = RP.d.doctype ? new XMLSerializer().serializeToString(RP.d.doctype) + '\n' : '';
    return dt + RP.d.documentElement.outerHTML;
  }
  function exportLog() {
    const lines = [];
    for (const e of RP.evs) {
      if (e.k === 'co') lines.push('[' + fmtT(e.t) + '] ' + e.l.toUpperCase().padEnd(5) + ' ' + e.m);
      else if (e.k === 'er') lines.push('[' + fmtT(e.t) + '] ERROR ' + e.m + (e.src ? '  (' + e.src + ')' : ''));
      else if (e.k === 'net') lines.push('[' + fmtT(e.t) + '] NET   ' + e.m + ' ' + e.u + ' -> ' + (e.s || 'ERR') + ' (' + e.ms + ' ms)');
      else if (e.k === 'nv') lines.push('[' + fmtT(e.t) + '] NAV   ' + e.ty + ' ' + e.u);
    }
    return lines.join('\n');
  }

  $('#bPlay').onclick = toggle;
  $('#bBack').onclick = () => seek(RP.t - 5000, false);
  $('#bFwd').onclick = () => seek(RP.t + 5000, false);
  $('#bPrev').onclick = () => stepEvent(-1);
  $('#bNext').onclick = () => stepEvent(1);
  $('#bPrevErr').onclick = () => jumpProblem(-1);
  $('#bNextErr').onclick = () => jumpProblem(1);
  $('#bInspect').onclick = () => setInspect(!RP.inspect);
  $('#bBm').onclick = addBookmark;
  $('#speed').onchange = e => { RP.speed = parseFloat(e.target.value) || 1; };
  $('#zoom').onchange = () => { fit(); drawOverlay(); };
  $('#cIdle').onchange = e => { RP.skipIdle = e.target.checked; };
  $('#cCursor').onchange = e => { RP.showCursor = e.target.checked; drawOverlay(); };
  $('#cMut').onchange = e => { RP.showMut = e.target.checked; };
  $('#cFollow').onchange = e => { RP.follow = e.target.checked; };
  const sl = $('#slider');
  sl.addEventListener('pointerdown', () => { RP.dragging = true; });
  sl.addEventListener('pointerup', () => { RP.dragging = false; });
  let seekPend = false;
  sl.addEventListener('input', () => {
    if (seekPend) return; seekPend = true;
    requestAnimationFrame(() => { seekPend = false; seek(sl.value / 10000 * RP.dur, false); });
  });
  $$('#tabs button').forEach(b => { b.onclick = () => showTab(b.dataset.tab); });
  $$('#kinds input').forEach(c => { c.onchange = () => { kindOn[c.dataset.g] = c.checked; filterLists(); }; });
  ['#evText', '#coText', '#netText'].forEach(s => $(s).addEventListener('input', filterLists));
  $('#coLevel').onchange = filterLists; $('#netBad').onchange = filterLists;
  window.addEventListener('resize', () => { fit(); buildMarkers(); drawOverlay(); });
  window.addEventListener('keydown', e => {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' && t.type !== 'checkbox' && t.type !== 'range' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT')) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    switch (e.key) {
      case ' ': toggle(); break;
      case 'ArrowLeft': seek(RP.t - (e.shiftKey ? 5000 : 1000), false); break;
      case 'ArrowRight': seek(RP.t + (e.shiftKey ? 5000 : 1000), false); break;
      case ',': stepEvent(-1); break;
      case '.': stepEvent(1); break;
      case '[': jumpProblem(-1); break;
      case ']': jumpProblem(1); break;
      case 'Home': seek(0, false); break;
      case 'End': seek(RP.dur, false); break;
      case 'i': case 'I': setInspect(!RP.inspect); break;
      case 'b': case 'B': addBookmark(); break;
      case 'Escape': if (RP.inspect) setInspect(false); break;
      default: return;
    }
    e.preventDefault();
  });
  // drag the splitter between viewport and side panel
  (function () {
    const sp = $('#split'), side = $('#side');
    let drag = false;
    sp.addEventListener('pointerdown', e => { drag = true; sp.setPointerCapture(e.pointerId); });
    sp.addEventListener('pointerup', () => { drag = false; });
    sp.addEventListener('pointermove', e => {
      if (!drag) return;
      side.style.flexBasis = Math.max(280, Math.min(window.innerWidth - 300, window.innerWidth - e.clientX)) + 'px';
      fit(); buildMarkers();
    });
  })();
  // drop a .dbrec file onto the page
  window.addEventListener('dragover', e => e.preventDefault());
  window.addEventListener('drop', e => {
    e.preventDefault();
    const f = e.dataTransfer.files && e.dataTransfer.files[0];
    if (!f) return;
    const fr = new FileReader();
    fr.onload = () => { try { load(fr.result); } catch (err) { toast('Could not open: ' + err.message); } };
    fr.readAsText(f);
  });

  window.__rp = { load, getRecording, exportHtml, exportLog, seek: t => seek(t, false), state: () => ({ loaded: !!RP.rec, t: RP.t, dur: RP.dur, events: RP.evs.length }) };
  showTab('events');
  fit();
})();
