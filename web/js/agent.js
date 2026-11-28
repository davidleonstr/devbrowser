/* Helpers the AI agent evaluates in the page. Injected on demand; defines window.__ai. */
(function () {
  if (window.__ai) return;
  let refs = [];
  const SEL = 'a[href],button,input,select,textarea,summary,label,[role],[onclick],[tabindex],[contenteditable=""],[contenteditable=true]';

  function* walk(root) {                      // light DOM + open shadow roots + same-origin frames
    for (const el of root.querySelectorAll('*')) {
      if (el.id === '__dt_host') continue;
      yield el;
      if (el.shadowRoot) yield* walk(el.shadowRoot);
      if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
        let d = null;
        try { d = el.contentDocument; } catch (e) {}
        if (d) yield* walk(d);
      }
    }
  }
  function visible(el) {
    const r = el.getBoundingClientRect(), cs = el.ownerDocument.defaultView.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
  }
  const clip = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  function describe(el, i) {
    const o = { ref: 'e' + i, tag: el.tagName.toLowerCase() };
    for (const a of ['id', 'type', 'name', 'role', 'placeholder', 'href', 'title', 'aria-label']) {
      const v = el.getAttribute(a);
      if (v) o[a] = clip(v, 120);
    }
    const text = clip(el.innerText || (el.labels && el.labels[0] && el.labels[0].innerText), 100);
    if (text) o.text = text;
    if ('value' in el && el.value !== '' && el.tagName !== 'BUTTON')
      o.value = el.type === 'password' ? '••••' : clip(el.value, 100);
    if (el.type === 'checkbox' || el.type === 'radio') o.checked = el.checked;
    if (el.disabled) o.disabled = true;
    if (el.tagName === 'SELECT') o.options = [...el.options].slice(0, 40).map(x => x.value);
    return o;
  }
  function find(target) {
    let el = null;
    if (/^e\d+$/.test(target)) el = refs[+target.slice(1)];
    else {
      el = document.querySelector(target);
      if (!el) for (const x of walk(document)) if (x.matches(target)) { el = x; break; }
    }
    if (!el || !el.isConnected) throw new Error('No element for "' + target + '" (take a new snapshot)');
    return el;
  }

  window.__ai = {
    find,
    snapshot(maxElements, maxText) {
      refs = [];
      const elements = [];
      let total = 0;
      for (const el of walk(document)) {
        if (!el.matches(SEL) || !visible(el)) continue;
        total++;
        if (refs.length < maxElements) { refs.push(el); elements.push(describe(el, refs.length - 1)); }
      }
      return {
        url: location.href, title: document.title,
        viewport: { w: innerWidth, h: innerHeight },
        scroll: { x: Math.round(scrollX), y: Math.round(scrollY), height: document.documentElement.scrollHeight },
        elements, elements_total: total,
        text: String((document.body && document.body.innerText) || '').slice(0, maxText)
      };
    },
    /* Scroll the element into view and return its centre in top-level viewport CSS pixels. */
    point(target) {
      const el = find(target);
      el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      const r = el.getBoundingClientRect();
      let x = r.left + r.width / 2, y = r.top + r.height / 2;
      const root = el.getRootNode();
      const hit = (root.elementFromPoint ? root : document).elementFromPoint(x, y);
      const covered = hit && hit !== el && !el.contains(hit) && !hit.contains(el)
        ? '<' + hit.tagName.toLowerCase() + (hit.id ? '#' + hit.id : '') + '>' : null;
      for (let w = el.ownerDocument.defaultView; w !== window && w.frameElement; w = w.parent) {
        const f = w.frameElement.getBoundingClientRect();
        x += f.left + w.frameElement.clientLeft; y += f.top + w.frameElement.clientTop;
      }
      return { x, y, covered, visible: visible(el) };
    },
    focus(target, clear) {
      const el = find(target);
      el.scrollIntoView({ block: 'center', behavior: 'instant' });
      el.focus();
      if (clear) {
        if (el.select) el.select();
        else if (el.isContentEditable) el.ownerDocument.getSelection().selectAllChildren(el);
      }
      return true;
    },
    select(target, values) {
      const el = find(target);
      if (el.tagName !== 'SELECT') throw new Error('Not a <select>');
      let n = 0;
      for (const o of el.options) {
        const on = values.includes(o.value) || values.includes(o.text.trim());
        if (el.multiple) o.selected = on; else if (on && !n) o.selected = true;
        if (on) n++;
      }
      if (!n) throw new Error('No matching option');
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return n;
    },
    content(target, html) {
      const el = target ? find(target) : (html ? document.documentElement : document.body);
      return html ? el.outerHTML : el.innerText;
    }
  };
})();
