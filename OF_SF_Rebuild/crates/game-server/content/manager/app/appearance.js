import { el, h, notify } from '../api.js';

const THEME_KEY = 'of_sf_admin_theme';
const PALETTE_KEY = 'of_sf_admin_palette';
const PERF_KEY = 'of_sf_admin_perf';
export const PALETTES = [
  { id: 'sakura', name: '樱庭粉霞', short: '樱花粉', dotCls: 'dot-pink' },
  { id: 'azure',  name: '晴海蔚蓝', short: '晴海蓝', dotCls: 'dot-blue' },
  { id: 'nebula', name: '星云紫晶', short: '星云紫', dotCls: 'dot-violet' },
  { id: 'mint',   name: '森屿薄荷', short: '森屿绿', dotCls: 'dot-mint' },
  { id: 'amber',  name: '琥珀暖阳', short: '琥珀金', dotCls: 'dot-amber' },
  { id: 'slate',  name: '极简冷灰', short: '极简灰', dotCls: '' },
];

function applyTheme(mode) {
  const dark = mode === 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const btn = el('theme-toggle');
  if (btn) btn.textContent = dark ? '浅色' : '深色';
}

export function applyPalette(paletteId, announce = false) {
  const found = PALETTES.find(p => p.id === paletteId) || PALETTES[0];
  document.documentElement.dataset.palette = found.id;
  for (const dot of document.querySelectorAll('.swatch-dot')) {
    dot.setAttribute('aria-pressed', String(dot.dataset.swatch === found.id));
  }
  for (const chip of document.querySelectorAll('.palette-chip')) {
    chip.setAttribute('aria-pressed', String(chip.dataset.palette === found.id));
  }
  const badge = el('palette-label-badge');
  if (badge) badge.textContent = found.name;
  try { localStorage.setItem(PALETTE_KEY, found.id); } catch {}
  if (announce) notify(`已切换主题氛围：${found.name}`, 2000, 'ok');
}

function buildAuthPaletteStrip() {
  const wrap = el('auth-palette-pills');
  if (!wrap) return;
  wrap.replaceChildren(
    ...PALETTES.slice(0, 5).map(p =>
      h('button', {
        type: 'button',
        class: 'palette-chip',
        dataset: { palette: p.id },
        'aria-pressed': String(document.documentElement.dataset.palette === p.id),
        onClick: () => applyPalette(p.id, false),
      },
        p.dotCls && h('span', `palette-chip-dot ${p.dotCls}`),
        p.short
      )
    )
  );
}

function detectSoftwareRenderer() {
  try {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return true;
    const canvas = document.createElement('canvas');
    const gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');
    if (!gl) return true;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const renderer = ext ? String(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) || '') : '';
    return /swiftshader|basic render|software|llvmpipe|microsoft basic|warp/i.test(renderer);
  } catch {
    return false;
  }
}

function applyPerfMode(mode, announce = false) {
  const lite = mode === 'lite';
  document.documentElement.dataset.perf = lite ? 'lite' : 'glass';
  const btn = el('perf-toggle');
  if (btn) {
    btn.textContent = lite ? '毛玻璃' : '流畅';
    btn.title = lite
      ? '当前为流畅模式（已关闭毛玻璃与过渡开销）；点击切换回毛玻璃特效'
      : '当前为毛玻璃特效模式；在服务器本地或远程桌面卡顿时点击切换为流畅模式';
  }
  if (announce) {
    notify(lite ? '已开启流畅模式：关闭毛玻璃与动态阴影，适配服务器与远程桌面' : '已开启毛玻璃视觉特效', 2400, 'ok');
  }
}

export function installAppearance() {
  try {
    applyTheme(localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light');
    applyPalette(localStorage.getItem(PALETTE_KEY) || 'mint', false);
    const savedPerf = localStorage.getItem(PERF_KEY);
    applyPerfMode(savedPerf ? savedPerf : (detectSoftwareRenderer() ? 'lite' : 'glass'), false);
  } catch {
    applyTheme('light');
    applyPalette('mint', false);
    applyPerfMode('lite', false);
  }
  buildAuthPaletteStrip();

  el('perf-toggle')?.addEventListener('click', () => {
    const next = document.documentElement.dataset.perf === 'lite' ? 'glass' : 'lite';
    applyPerfMode(next, true);
    try { localStorage.setItem(PERF_KEY, next); } catch {}
  });

  el('theme-toggle')?.addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    try { localStorage.setItem(THEME_KEY, next); } catch {}
  });

  el('palette-bar')?.addEventListener('click', e => {
    const btn = e.target.closest('.swatch-dot');
    if (btn?.dataset.swatch) applyPalette(btn.dataset.swatch, true);
  });
}
