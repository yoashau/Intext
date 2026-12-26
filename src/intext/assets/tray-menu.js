const buttons = [...document.querySelectorAll('[data-action]')];
const startup = document.querySelector('[data-action="startup"]');
function bridge() { return window.pywebview && window.pywebview.api; }
const menu = document.querySelector('.menu');
let entrance = null;
let entranceFrame = 0;
let opening = 0;
function applyState(state) {
  startup.setAttribute('aria-checked', state.startup ? 'true' : 'false');
  if (state.error) {
    startup.setAttribute('aria-invalid', 'true');
    startup.dataset.tooltip = state.error;
  } else {
    startup.removeAttribute('aria-invalid');
    delete startup.dataset.tooltip;
  }
  document.querySelector('#announcement').textContent = state.error || '';
}
function closeMenu() {
  opening++;
  if (menu.contains(document.activeElement)) document.activeElement.blur();
  menu.classList.remove('is-keyboard');
  menu.inert = true;
  menu.removeAttribute('aria-busy');
  cancelAnimationFrame(entranceFrame);
  entranceFrame = 0;
  if (entrance) entrance.cancel();
  entrance = null;
  menu.style.opacity = '';
}
function openMenu(state) {
  closeMenu();
  applyState(state);
  menu.inert = false;
  buttons[0].focus({preventScroll: true});
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
    menu.style.opacity = '1';
    return;
  }
  // Hidden WebViews defer this frame until the native window is visible.
  entranceFrame = requestAnimationFrame(() => {
    entranceFrame = 0;
    const offset = state.openSide === 'left' ? 4 : -4;
    entrance = menu.animate([
      { opacity: 0, transform: `translate3d(${offset}px, 0, 0)` },
      { opacity: 1, transform: 'translate3d(0, 0, 0)' }
    ], { duration: 140, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)', fill: 'both' });
  });
}
window.intextTray = { apply: applyState, open: openMenu, close: closeMenu };

buttons.forEach(button => button.addEventListener('click', async () => {
  const api = bridge();
  if (!api?.activate || menu.inert || menu.hasAttribute('aria-busy')) return;
  const requested = opening;
  menu.setAttribute('aria-busy', 'true');
  try {
    const state = await api.activate(button.dataset.action);
    if (state && requested === opening) applyState(state);
  } catch (_) {
    if (requested === opening && button === startup) {
      applyState({startup: startup.getAttribute('aria-checked') === 'true', error: '无法更改开机启动设置，请重试'});
    }
  } finally { if (requested === opening) menu.removeAttribute('aria-busy'); }
}));
document.addEventListener('keydown', event => {
  if (menu.inert || event.isComposing || event.keyCode === 229) return;
  const api = bridge();
  if (event.key === 'Escape') { if (api) api.hide(); return; }
  let index = buttons.indexOf(document.activeElement);
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    if (!event.repeat) {
      const item = buttons[Math.max(0, index)];
      if (index < 0) item.focus({preventScroll: true});
      item.click();
    }
    return;
  }
  if (event.key === 'ArrowDown') index = (index + 1) % buttons.length;
  else if (event.key === 'ArrowUp') index = index < 0 ? buttons.length - 1 : (index - 1 + buttons.length) % buttons.length;
  else if (event.key === 'Home') index = 0;
  else if (event.key === 'End') index = buttons.length - 1;
  else if (event.key === 'Tab') { event.preventDefault(); if (api) api.hide(); return; }
  else return;
  event.preventDefault();
  menu.classList.add('is-keyboard');
  buttons[index].focus();
});
menu.addEventListener('pointermove', () => { menu.classList.remove('is-keyboard'); });
menu.addEventListener('pointerdown', () => { menu.classList.remove('is-keyboard'); });
window.addEventListener('focus', () => {
  if (!menu.inert && !menu.contains(document.activeElement)) buttons[0].focus({preventScroll: true});
});
document.addEventListener('pointerdown', event => { if (!event.target.closest('.menu') && bridge()) bridge().hide(); });
