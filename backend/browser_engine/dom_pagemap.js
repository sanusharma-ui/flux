(() => {
  const vw = window.innerWidth || 1;
  const vh = window.innerHeight || 1;
  const dpr = window.devicePixelRatio || 1;
  const chromeTop = Math.max(0, (window.outerHeight - window.innerHeight) - 8);
  const chromeLeft = Math.max(0, Math.round((window.outerWidth - window.innerWidth) / 2));
  const vpLeftPx = (window.screenX + chromeLeft) * dpr;
  const vpTopPx = (window.screenY + chromeTop) * dpr;
  const sw = (window.screen.width || 1920) * dpr;
  const sh = (window.screen.height || 1080) * dpr;

  const regionOf = (el) => {
    let cur = el;
    while (cur && cur !== document.body) {
      const t = (cur.tagName || '').toLowerCase();
      const r = (cur.getAttribute && (cur.getAttribute('role') || '')).toLowerCase();
      if (t === 'dialog' || r === 'dialog' || r === 'alertdialog') return 'modal';
      if (t === 'nav' || r === 'navigation' || r === 'menubar') return 'nav';
      if (t === 'header' || r === 'banner') return 'header';
      if (t === 'aside' || r === 'complementary') return 'aside';
      if (t === 'form' || r === 'form') return 'form';
      if (t === 'main' || r === 'main') return 'main';
      if (t === 'footer' || r === 'contentinfo') return 'footer';
      cur = cur.parentElement;
    }
    return 'page';
  };

  const headings = Array.from(document.querySelectorAll('h1,h2,[role="heading"]'))
    .slice(0, 8)
    .map((h) => {
      const hr = h.getBoundingClientRect();
      if (hr.width < 4 || hr.height < 4 || hr.bottom < 0 || hr.top > vh) return '';
      return (h.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    })
    .filter(Boolean)
    .slice(0, 4);

  const sel = 'a,button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="tab"],[role="menuitem"],[role="searchbox"],[role="switch"],[role="checkbox"],[role="radio"],[contenteditable="true"]';
  const nodes = Array.from(document.querySelectorAll(sel));
  const out = [];
  for (const el of nodes) {
    if (out.length >= 200) break;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.getAttribute('aria-hidden') === 'true') continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') < 0.05) continue;
    const r = el.getBoundingClientRect();
    const visL = Math.max(0, r.left);
    const visT = Math.max(0, r.top);
    const visR = Math.min(vw, r.right);
    const visB = Math.min(vh, r.bottom);
    const visW = visR - visL;
    const visH = visB - visT;
    if (visW < 6 || visH < 6) continue;

    const tag = (el.tagName || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const imgAlt = el.querySelector && el.querySelector('img[alt]') ? (el.querySelector('img[alt]').getAttribute('alt') || '') : '';
    const svgAria = el.querySelector && el.querySelector('svg[aria-label]') ? (el.querySelector('svg[aria-label]').getAttribute('aria-label') || '') : '';
    const rawName = (
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      (el.innerText || '').trim().split('\n')[0] ||
      imgAlt ||
      svgAria ||
      el.getAttribute('name') ||
      ''
    ).trim().replace(/\s+/g, ' ').slice(0, 80);
    if (!rawName && tag !== 'input' && tag !== 'textarea') continue;

    let ctype = 'Button';
    if (tag === 'a' || role === 'link') ctype = 'Hyperlink';
    else if (tag === 'input' || tag === 'textarea' || role === 'textbox' || role === 'searchbox' || el.isContentEditable) ctype = 'Edit';
    else if (tag === 'select') ctype = 'ComboBox';
    else if (role === 'tab') ctype = 'TabItem';
    else if (role === 'menuitem') ctype = 'MenuItem';
    else if (role === 'checkbox' || role === 'switch' || (tag === 'input' && el.type === 'checkbox')) ctype = 'CheckBox';
    else if (role === 'radio' || (tag === 'input' && el.type === 'radio')) ctype = 'RadioButton';

    const expAttr = el.getAttribute('aria-expanded');
    const expanded = expAttr === 'true' ? true : (expAttr === 'false' ? false : null);
    let state = '';
    if (el.getAttribute('aria-current')) state = 'current';
    else if (el.getAttribute('aria-selected') === 'true') state = 'selected';
    else if (el.checked === true || el.getAttribute('aria-checked') === 'true') state = 'on';

    const cxPx = vpLeftPx + ((visL + visR) / 2) * dpr;
    const cyPx = vpTopPx + ((visT + visB) / 2) * dpr;
    const nx = Math.max(0, Math.min(1000, Math.round((cxPx / Math.max(1, sw - 1)) * 1000)));
    const ny = Math.max(0, Math.min(1000, Math.round((cyPx / Math.max(1, sh - 1)) * 1000)));
    const nw = Math.max(1, Math.round(((visW * dpr) / Math.max(1, sw)) * 1000));
    const nh = Math.max(1, Math.round(((visH * dpr) / Math.max(1, sh)) * 1000));
    const isPw = tag === 'input' && (el.type || '').toLowerCase() === 'password';
    const help = (el.getAttribute('title') || (tag === 'a' ? (el.getAttribute('href') || '').slice(0, 50) : '') || '').trim();
    out.push({
      name: rawName || ctype,
      control_type: ctype,
      x: nx,
      y: ny,
      width: nw,
      height: nh,
      help: help === rawName ? '' : help,
      is_password: isPw,
      source: 'cdp',
      region: regionOf(el),
      expanded: expanded,
      state: state,
      interactive: true,
    });
  }
  const docH = Math.max(vh, document.documentElement ? document.documentElement.scrollHeight : vh);
  const scrollPct = docH > vh ? Math.round((window.scrollY / Math.max(1, docH - vh)) * 100) : 0;
  return {
    url: location.href,
    title: document.title,
    document_id: performance.timeOrigin,
    focused: document.hasFocus(),
    headings: headings,
    scrollable: docH > vh + 40,
    scroll_pct: scrollPct,
    elements: out,
  };
})()
