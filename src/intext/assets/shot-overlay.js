let current = null, sequence = -1, comparing = false;
let comparisonPinned = false, holdingOriginal = false;
let lastFit = null;
let showingText = false, clipped = false, readingTrigger = null, heldFocus = null;
const canvas = document.getElementById('canvas'), image = document.getElementById('image');
const frame = document.getElementById('image-frame');
const labels = document.getElementById('labels'), viewport = document.getElementById('viewport');
const originalLabels = document.getElementById('original-labels');
const original = document.getElementById('original'), retry = document.getElementById('retry'), copy = document.getElementById('copy');
const panel = document.getElementById('panel'), reading = document.getElementById('reading');
const message = document.getElementById('message'), statusText = document.getElementById('status');
const fullText = document.getElementById('full-text');
const { announce, bindCopy, bindReadingFocus, languageArrow, showModel } = window.intextControls;
const resetCopy = bindCopy(copy, () => current?.text || '');
const updateReadingFocus = bindReadingFocus(panel, region => {
  if (region === reading) return reading;
  if (!message.hidden) return statusText;
});
function api(name, ...args) { const bridge = window.pywebview && window.pywebview.api; if (bridge && typeof bridge[name] === 'function') return bridge[name](...args); }
function compare(value) {
  if (comparing !== !!value) {
    const selection = window.getSelection();
    if (selection && (canvas.contains(selection.anchorNode) || canvas.contains(selection.focusNode))) selection.removeAllRanges();
  }
  comparing = !!value;
  const showReading = showingText && !comparing;
  const hasImage = !!(current && String(current.image || '').startsWith('data:image/png;base64,'));
  const showImage = hasImage && !showReading && (comparing || !(current.busy || current.error));
  const active = document.activeElement;
  if ((!showReading && reading.contains(active)) || (!showImage && frame.contains(active)) ||
      (comparing ? labels : originalLabels).contains(active)) viewport.focus({preventScroll: true});
  labels.hidden = comparing;
  originalLabels.hidden = !comparing;
  reading.hidden = !showReading;
  frame.hidden = !showImage;
  message.hidden = comparing || !current || (!current.busy && !current.error);
  original.setAttribute('aria-pressed', String(comparing));
  original.setAttribute('aria-label', comparing ? '查看译文' : '查看原图');
  original.dataset.tooltip = comparing ? '查看译文' : '点击切换，或按住空格查看原图';
  fullText.setAttribute('aria-pressed', String(showReading));
  fullText.dataset.tooltip = showReading ? '返回截图覆盖' : '查看完整译文';
  fullText.hidden = !clipped && !showingText;
  fit();
  updateReadingFocus();
}

function toggleReading(trigger, index = 0) {
  if (showingText) {
    showingText = false;
    compare(comparisonPinned || holdingOriginal);
    const destination = readingTrigger?.getClientRects().length ? readingTrigger : viewport;
    destination.focus({preventScroll: true});
    readingTrigger = null;
    return;
  }
  if (!clipped) return;
  if (!reading.childElementCount) {
    for (const block of current.blocks) {
      const line = document.createElement('p');
      line.textContent = block.text;
      reading.append(line);
    }
  }
  showingText = true;
  readingTrigger = trigger;
  comparisonPinned = false;
  compare(holdingOriginal);
  if (!reading.hidden) {
    reading.focus({preventScroll: true});
    reading.scrollTop = 0;
    if (index > 0) reading.children[index].scrollIntoView({block: 'start'});
  }
}
function fit() {
  if (!current || !current.width || !current.height) return;
  const width = viewport.clientWidth, height = viewport.clientHeight;
  const scale = Math.min(1, width / current.width, height / current.height);
  canvas.style.width = (current.width * scale) + 'px'; canvas.style.height = (current.height * scale) + 'px';
  if (frame.hidden) return;
  if (lastFit && lastFit.state === current && lastFit.width === width && lastFit.height === height && lastFit.comparing === comparing) return;
  if (resizing && !comparing && lastFit && lastFit.state === current && !lastFit.comparing && lastFit.scale > 0 && lastFit.sizes) {
    const ratio = scale / lastFit.scale;
    const regionNodes = labels.querySelectorAll('.region');
    for (let i = 0; i < regionNodes.length && i < lastFit.sizes.length; i++) {
      regionNodes[i].style.fontSize = (lastFit.sizes[i] * ratio) + 'px';
    }
    lastFit = {state: current, width, height, comparing, scale: lastFit.scale, sizes: lastFit.sizes};
    return;
  }
  lastFit = {state: current, width, height, comparing, scale, sizes: null};
  if (comparing) {
    // OCR regions are individual lines. Stretch the invisible selectable text
    // across the detected line so mouse selection follows the source pixels.
    const originals = Array.from(originalLabels.children);
    const heights = originals.map(el => el.clientHeight);
    originals.forEach((el, i) => { el.style.fontSize = heights[i] + 'px'; });
    const sizes = originals.map(el => ({el: el.firstElementChild, width: el.clientWidth, textWidth: el.firstElementChild.offsetWidth}));
    sizes.forEach(r => { r.el.style.transform = 'scaleX(' + (r.textWidth ? r.width / r.textWidth : 1) + ')'; });
    return;
  }
  const regions = Array.from(labels.querySelectorAll('.region'), (el, index) => {
    const low = Math.max(7, 9 * scale);
    return {el, low, high: Math.max(low, Math.min(96, current.blocks[index].fontSize) * scale)};
  });
  // Batch writes before measuring. Measuring after every individual write
  // forces a full layout for every region on each binary-search step.
  for (let i = 0; i < 9; i++) {
    regions.forEach(r => { r.size = (r.low + r.high) / 2; r.el.style.fontSize = r.size + 'px'; });
    regions.forEach(r => {
      if (r.el.scrollHeight > r.el.clientHeight + 1 || r.el.scrollWidth > r.el.clientWidth + 1) r.high = r.size;
      else r.low = r.size;
    });
  }
  regions.forEach(r => { r.el.style.fontSize = r.low + 'px'; });
  lastFit.sizes = regions.map(r => r.low);
  clipped = false;
  for (const {el, low} of regions) {
    const needsReading = low < 11 || el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
    if (needsReading) {
      clipped = true;
      el.dataset.tooltip = el.textContent;
      el.setAttribute('aria-keyshortcuts', 'Enter');
      el.setAttribute('aria-description', '按 Enter 查看完整译文');
    } else {
      delete el.dataset.tooltip;
      el.removeAttribute('aria-keyshortcuts');
      el.removeAttribute('aria-description');
    }
  }
  if (!clipped && document.activeElement === fullText) viewport.focus({preventScroll: true});
  fullText.hidden = !clipped;
}
window.intextShot = { apply(state) {
  if (typeof state.seq === 'number' && state.seq < sequence) return;
  if (state.seq !== sequence) { comparisonPinned = false; holdingOriginal = false; }
  sequence = state.seq; resetCopy();
  if (frame.contains(document.activeElement) || reading.contains(document.activeElement) || document.activeElement === fullText)
    viewport.focus({preventScroll: true});
  showingText = clipped = false;
  readingTrigger = heldFocus = null;
  reading.replaceChildren();
  const busy = !!state.busy;
  retry.disabled = busy; retry.classList.toggle('is-busy', busy);
  copy.disabled = busy || !state.text;
  original.disabled = !state.image;
  panel.dataset.state = state.error ? 'error' : busy ? 'progress' : 'content';
  panel.setAttribute('aria-busy', String(busy));
  statusText.textContent = state.error ? '翻译失败' : (state.status || '正在翻译…');
  document.getElementById('error').textContent = state.error || '';
  document.getElementById('error-help').hidden = !state.error;
  announce(state.error ? '翻译失败' : busy ? (state.status || '正在翻译') : state.text ? '翻译完成' : '');
  const languages = document.getElementById('languages'); languages.replaceChildren();
  if (state.from && state.to) {
    const direction = document.createElement('span'); direction.className = 'direction'; direction.setAttribute('aria-hidden', 'true');
    direction.append(languageArrow());
    for (const name of [state.from, state.to]) {
      const label = document.createElement('span'); label.className = 'language-name'; label.textContent = name;
      if (languages.childNodes.length) languages.append(direction);
      languages.append(label);
    }
  } else languages.textContent = '截图翻译';
  showModel(document.getElementById('model'), state.model);
  current = state;
  if (state.image && String(state.image).startsWith('data:image/png;base64,')) {
    if (image.getAttribute('src') !== state.image) image.src = state.image;
  }
  else image.removeAttribute('src');
  lastFit = null;
  labels.replaceChildren();
  originalLabels.replaceChildren();
  (state.blocks || []).forEach(block => {
    const el = document.createElement('span'); el.className = 'region'; el.tabIndex = 0; el.textContent = block.text;
    for (const key of ['left', 'top', 'width', 'height']) el.style[key] = block[key] + '%';
    el.style.backgroundColor = block.background; el.style.color = block.color; labels.append(el);
    if (block.original) {
      const source = document.createElement('span'); source.className = 'region original-region'; source.tabIndex = 0;
      const text = document.createElement('span'); text.textContent = block.original; source.append(text);
      for (const key of ['left', 'top', 'width', 'height']) source.style[key] = block[key] + '%';
      originalLabels.append(source);
    }
  });
  compare(comparisonPinned || holdingOriginal);
}, clear() {
  current = null;
  lastFit = null;
  comparisonPinned = false;
  holdingOriginal = false;
  showingText = false;
  clipped = false;
  readingTrigger = null;
  heldFocus = null;
  image.removeAttribute('src');
  labels.replaceChildren();
  originalLabels.replaceChildren();
  reading.replaceChildren();
  frame.hidden = true;
  reading.hidden = true;
  message.hidden = true;
}, endResize() { stopResize(); } };
let fitFrame = 0;
function scheduleFit() {
  if (fitFrame) return;
  fitFrame = requestAnimationFrame(() => { fitFrame = 0; fit(); });
}
image.addEventListener('load', fit); new ResizeObserver(scheduleFit).observe(viewport);
original.addEventListener('click', () => {
  showingText = false;
  readingTrigger = null;
  comparisonPinned = !comparisonPinned;
  compare(comparisonPinned || holdingOriginal);
});
fullText.addEventListener('click', () => toggleReading(fullText));
retry.addEventListener('click', () => api('retry'));
document.getElementById('close').addEventListener('click', () => api('hide'));
document.getElementById('model').addEventListener('click', () => api('open_settings'));
document.addEventListener('keydown', e => {
  if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return;
  if (e.key === 'Escape' && showingText) { e.preventDefault(); toggleReading(); return; }
  if (e.key === 'Escape') api('hide');
  if (e.key === 'Enter' && labels.contains(e.target) && e.target.hasAttribute('aria-keyshortcuts')) {
    e.preventDefault();
    toggleReading(e.target, Array.from(labels.children).indexOf(e.target));
  }
  // Buttons retain their normal Space action. Compare while the image has focus.
  if (e.code === 'Space' && !e.target.closest('button') && !original.disabled) {
    e.preventDefault();
    if (!e.repeat) {
      heldFocus = document.activeElement;
      holdingOriginal = true;
      compare(true);
    }
  }
});
document.addEventListener('keyup', e => {
  if (e.code !== 'Space' || !holdingOriginal) return;
  e.preventDefault();
  holdingOriginal = false;
  compare(comparisonPinned);
  if (document.activeElement === viewport && heldFocus?.getClientRects().length)
    heldFocus.focus({preventScroll: true});
  heldFocus = null;
});
window.addEventListener('blur', () => {
  heldFocus = null;
  holdingOriginal = false;
  compare(comparisonPinned);
});
document.querySelector('.foot').addEventListener('click', e => {
  const button = e.target.closest('.iconbtn'); if (!button || button.disabled) return;
  clearTimeout(button.feedbackTimer); button.classList.add('is-clicked');
  button.feedbackTimer = setTimeout(() => button.classList.remove('is-clicked'), 180);
});
if (window.intextScroll) window.intextScroll.mount(reading, { inset: 0, size: 4, endInset: 8, fade: true });
let resizing = false;
function stopResize() {
  if (!resizing) return;
  resizing = false;
  document.documentElement.classList.remove('is-resizing');
  document.documentElement.style.cursor = '';
  api('end_resize');
  lastFit = null;
  fit();
}
const resizeCursors = { n: 'ns-resize', s: 'ns-resize', e: 'ew-resize', w: 'ew-resize', ne: 'nesw-resize', sw: 'nesw-resize', nw: 'nwse-resize', se: 'nwse-resize' };
for (const edge of ['n', 's', 'e', 'w', 'nw', 'ne', 'sw', 'se']) {
  const handle = document.createElement('div'); handle.className = 'resize resize-' + edge; handle.setAttribute('aria-hidden', 'true');
  handle.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    e.preventDefault();
    resizing = true;
    document.documentElement.classList.add('is-resizing');
    document.documentElement.style.cursor = resizeCursors[edge];
    api('begin_resize', edge);
  });
  handle.addEventListener('wheel', e => {
    if (reading.hidden) return;
    e.preventDefault();
    reading.scrollTop += e.deltaY || 0;
  }, { passive: false });
  document.body.append(handle);
}
window.addEventListener('pointerup', stopResize);
window.addEventListener('pointermove', e => { if (resizing && (e.buttons & 1) === 0) stopResize(); }, { passive: true });
window.addEventListener('blur', stopResize);
window.addEventListener('pywebviewready', () => api('mark_ready'));
