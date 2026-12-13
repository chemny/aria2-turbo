const themeSystem = window.matchMedia('(prefers-color-scheme: dark)');
const themeKey = 'docs-appearance';
let themeChoice = null;
try { themeChoice = localStorage.getItem(themeKey); } catch {}

function applyTheme() {
  const dark = themeChoice ? themeChoice === 'dark' : themeSystem.matches;
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const button = document.querySelector('.theme-btn');
  if (!button) return;
  const label = dark ? '切换到浅色模式' : '切换到深色模式';
  button.title = label + (themeChoice ? ' · 长按或 Shift + 点击恢复跟随系统' : ' · 正在跟随系统');
  button.setAttribute('aria-label', button.title);
}
function toggleTheme(reset = false) {
  themeChoice = reset ? null : document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  try {
    if (themeChoice) localStorage.setItem(themeKey, themeChoice);
    else localStorage.removeItem(themeKey);
  } catch {}
  applyTheme();
}
applyTheme();
themeSystem.addEventListener('change', applyTheme);
window.addEventListener('storage', event => {
  if (event.key === themeKey || event.key === null) {
    themeChoice = event.newValue;
    applyTheme();
  }
});
document.addEventListener('DOMContentLoaded', () => {
  const button = document.querySelector('.theme-btn');
  if (!button) return;
  button.innerHTML = `<svg viewBox="0 0 24 24" width="19" height="19" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <g class="sun"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4L19 5"/></g>
    <path class="moon" d="M21 13A9 9 0 0 1 11 3a7.1 7.1 0 0 0 10 10Z"/>
  </svg>`;
  let pressedAt = null;
  button.onpointerdown = () => { pressedAt = performance.now(); };
  button.onpointercancel = button.onpointerleave = () => { pressedAt = null; };
  button.oncontextmenu = event => event.preventDefault();
  button.onclick = event => {
    const reset = event.shiftKey || (event.detail > 0 && pressedAt !== null && performance.now() - pressedAt >= 600);
    pressedAt = null;
    toggleTheme(reset);
  };
  applyTheme();
});

async function copyText(text) {
  if (navigator.clipboard) {
    try { await navigator.clipboard.writeText(text); return; } catch {}
  }
  const field = document.createElement('textarea');
  field.value = text;
  field.style.cssText = 'position:fixed;top:0;left:-9999px';
  const previous = document.activeElement;
  document.body.append(field);
  try {
    field.select();
    if (!document.execCommand('copy')) throw new Error('复制失败');
  } finally {
    field.remove();
    previous?.focus({preventScroll:true});
  }
}
