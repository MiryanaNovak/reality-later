// Comments in green, in the fields of the texts written for the AI (rpapp/comments.py): the fields marked rp-comments
// (form.py's long_text with comments=True, Settings' instructions and message format).
//
// A text area can't color part of its text, so while its text has comments, it's drawn again just under it, by a
// copy (a "mirror": same font, same size, same wrapping, scrolled as it is) with the comments in their own color; the
// text area's own letters are see-through, its caret and selection still show. Without comments, it's as it always
// was. spans() finds them by the rules of comment_spans() in rpapp/comments.py: keep the two the same
// (tests/test_comments.py runs both on the same texts).
(() => {
  const spans = (text) => {
    const found = [];
    const size = text.length;
    let i = 0, after = 0;  // where to look from; where the text after the last comment starts
    for (;;) {
      const at = text.indexOf('/', i);
      if (at < 0 || at + 1 >= size) return found;
      const follows = text[at + 1], before = at > after ? text[at - 1] : '';
      let end;
      if (follows === '/' && before !== ':' && before !== '/') {
        end = text.indexOf('\n', at);
        if (end < 0) end = size;
      } else if (follows === '*') {
        let depth = 1;
        end = at + 2;
        while (depth && end < size) {
          if (text.startsWith('/*', end)) { depth += 1; end += 2; }
          else if (text.startsWith('*/', end)) { depth -= 1; end += 2; }
          else end += 1;
        }
      } else {
        i = at + 1;
        continue;
      }
      found.push([at, end]);
      i = after = end;
    }
  };
  window.rpCommentSpans = spans;
  if (typeof document === 'undefined') return;  // (node, in the tests: only spans())

  const COPIED = ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'fontStretch', 'fontVariant',
    'fontFeatureSettings', 'fontVariationSettings', 'fontKerning', 'lineHeight', 'letterSpacing', 'wordSpacing',
    'textIndent', 'textTransform', 'textAlign', 'tabSize', 'direction', 'whiteSpace', 'overflowWrap', 'wordBreak',
    'hyphens', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'borderTopWidth', 'borderRightWidth',
    'borderBottomWidth', 'borderLeftWidth', 'color'];
  const escape = (text) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  const fit = (area) => {  // the mirror on the text area, to the pixel
    const mirror = area.rpMirror, style = getComputedStyle(area);
    if (!mirror || !area.classList.contains('rp-commented')) return;
    for (const name of COPIED) mirror.style[name] = style[name];
    const sides = (a, b) => parseFloat(style[a]) + parseFloat(style[b]);
    mirror.style.top = `${area.offsetTop}px`;
    mirror.style.left = `${area.offsetLeft}px`;
    // (its client size: without a scroll bar, so the lines wrap at the same width)
    mirror.style.width = `${area.clientWidth + sides('borderLeftWidth', 'borderRightWidth')}px`;
    mirror.style.height = `${area.clientHeight + sides('borderTopWidth', 'borderBottomWidth')}px`;
    mirror.scrollTop = area.scrollTop;
  };

  const draw = (area) => {
    const text = area.value || '', found = spans(text);
    area.classList.toggle('rp-commented', found.length > 0);
    if (!found.length) {
      if (area.rpMirror) area.rpMirror.textContent = '';
      return;
    }
    if (!area.rpMirror || !area.rpMirror.isConnected) {
      const mirror = document.createElement('div');
      mirror.className = 'rp-mirror';
      mirror.setAttribute('aria-hidden', 'true');
      const parent = area.parentNode;
      if (getComputedStyle(parent).position === 'static') parent.style.position = 'relative';
      parent.insertBefore(mirror, area);
      area.rpMirror = mirror;
    }
    let html = '', last = 0;
    for (const [start, end] of found) {
      html += `${escape(text.slice(last, start))}<span class="rp-comment">${escape(text.slice(start, end))}</span>`;
      last = end;
    }
    // (a last line break makes one more line in a text area, not in a div, but with something after it)
    area.rpMirror.innerHTML = `${html}${escape(text.slice(last))}​`;
    fit(area);
  };

  const sizes = new ResizeObserver((entries) => entries.forEach(({ target }) => {
    if (!target.isConnected) { sizes.unobserve(target); return; }
    fit(target);
  }));

  const VALUE = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
  const enhance = (area) => {
    if (area.rpComments) return;
    area.rpComments = true;
    let pending = false;
    const later = () => {
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => { pending = false; draw(area); });
    };
    // A value set by the page (Reset to default, a text loaded...) fires no input event.
    Object.defineProperty(area, 'value', {
      configurable: true,
      get() { return VALUE.get.call(this); },
      set(value) { VALUE.set.call(this, value); later(); },
    });
    area.addEventListener('input', () => draw(area));
    area.addEventListener('scroll', () => { if (area.rpMirror) area.rpMirror.scrollTop = area.scrollTop; });
    sizes.observe(area);
    draw(area);
  };

  const FIELDS = '.rp-comments textarea';
  const look = (node) => {
    if (node.nodeType !== 1) return;
    if (node.matches(FIELDS)) enhance(node);
    node.querySelectorAll(FIELDS).forEach(enhance);
  };
  const all = () => document.querySelectorAll('textarea.rp-commented').forEach(fit);
  new MutationObserver((changes) => changes.forEach((change) => change.addedNodes.forEach(look)))
    .observe(document.documentElement, { childList: true, subtree: true });
  document.addEventListener('DOMContentLoaded', () => {
    look(document.body);
    // Dark mode on or off changes the text's color; the fonts, once loaded, its size.
    new MutationObserver(all).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  });
  if (document.fonts) document.fonts.ready.then(all);
})();
