import { api, state, h, svgIcon, notify, LIFECYCLE_LABELS } from './api.js';
import { renderOverview } from './overview.js';
import { renderPlayers } from './players.js';
import { renderGachaStudio } from './gacha.js';
import { renderEventsStudio, renderWorldDirector, renderRealmSettings } from './editors.js';
import { renderRewardsHub } from './mail_editor.js';
import { renderNoticesHub, renderModerationHub } from './results.js';
import { renderGranted, renderOperators } from './operators.js';

const THEME_KEY = 'of_sf_admin_theme';
const PALETTE_KEY = 'of_sf_admin_palette';
const PERF_KEY = 'of_sf_admin_perf';
const el = id => document.getElementById(id);

export const PALETTES = [
  { id: 'sakura', name: '樱庭粉霞', short: '樱花粉', dotCls: 'dot-pink' },
  { id: 'azure',  name: '晴海蔚蓝', short: '晴海蓝', dotCls: 'dot-blue' },
  { id: 'nebula', name: '星云紫晶', short: '星云紫', dotCls: 'dot-violet' },
  { id: 'mint',   name: '森屿薄荷', short: '森屿绿', dotCls: 'dot-mint' },
  { id: 'amber',  name: '琥珀暖阳', short: '琥珀金', dotCls: 'dot-amber' },
  { id: 'slate',  name: '极简冷灰', short: '极简灰', dotCls: '' },
];

const ICONS = {
  overview:   ['M2 3.5h5v5H2z', 'M9 3.5h5v3H9z', 'M9 8.5h5v4H9z', 'M2 10.5h5v2H2z'],
  players:    ['M8 8a2.6 2.6 0 1 0 0-5.2A2.6 2.6 0 0 0 8 8z', 'M3 13.5c0-2.3 2.2-3.8 5-3.8s5 1.5 5 3.8'],
  moderation: ['M8 2 3 4.2v3.6c0 3.2 2.1 5.4 5 6.2 2.9-.8 5-3 5-6.2V4.2L8 2z', 'm6 8 1.4 1.4L10.4 6.4'],
  gacha:      ['M8 2l1.6 3.5L13.5 6l-2.8 2.6.7 3.9L8 10.7l-3.4 1.8.7-3.9L2.5 6l3.9-.5L8 2z'],
  events:     ['M2.5 4h11v9.5h-11z', 'M5 2.2v2.4M11 2.2v2.4M2.5 6.8h11'],
  world:      ['M8 2.2a5.8 5.8 0 1 0 0 11.6A5.8 5.8 0 0 0 8 2.2z', 'M2.4 8h11.2', 'M8 2.4c1.7 1.6 1.7 9.6 0 11.2', 'M8 2.4c-1.7 1.6-1.7 9.6 0 11.2'],
  rewards:    ['M2.2 4.2h11.6v8H2.2z', 'm2.4 4.5 5.6 4.2 5.6-4.2'],
  notices:    ['M3 6.2h2.4L10.5 3v10L5.4 9.8H3z', 'M12.3 5.8a2.8 2.8 0 0 1 0 4.4'],
  settings:   ['M3 4.5h10M3 8h10M3 11.5h10', 'M5.5 3.2v2.6M10.5 6.7v2.6M6.8 10.2v2.6'],
};

const WORKBENCHES = [
  {
    group: '监控与治理',
    items: [
      { id: 'overview', title: '运行总览', keywords: '总览 状态 在线 容量 监控 内存 数据库 pid overview status', render: renderOverview },
      { id: 'players', title: '玩家与权限', keywords: '玩家 账号 角色 密码 重置 删号 删除 注销 背包 物品 装备 踢下线 gm 管理员 审计 uid 昵称 accounts', render: renderPlayers, countFn: t => t?.status?.accounts },
      { id: 'moderation', title: '社区内容审核', keywords: '举报 审核 违规 照片墙 分享码 下架 reports photos', render: renderModerationHub, warnFn: t => t?.counts?.pending_reports },
    ],
  },
  {
    group: '世界与排期',
    items: [
      { id: 'gacha', title: '招募卡池工作台', keywords: '招募 抽卡 卡池 概率 保底 up 复刻 探索员 映像 gacha', render: renderGachaStudio, countFn: t => t?.world?.enabled_pools?.length },
      { id: 'events', title: '活动排期工作台', keywords: '活动 签到 通行证 扭蛋 烟花 礼包 日历 events', render: renderEventsStudio },
      { id: 'world', title: '舞台与祈愿树', keywords: '罗塔 广场 海上舞台 烟花 街机 祈愿树 兑换 节点 plaza blessings fireworks', render: renderWorldDirector },
    ],
  },
  {
    group: '运营与系统',
    items: [
      { id: 'rewards', title: '邮件与兑换码', keywords: '邮件 附件 投递 兑换码 礼包码 物品 图鉴 金币 星石 mail codes rewards', render: renderRewardsHub },
      { id: 'notices', title: '公告与版本分发', keywords: '公告 通知 附图 客户端 登陆器 更新包 版本 发布 撤回 notice release', render: renderNoticesHub },
      { id: 'operators', title: '管理员权限', keywords: '区服 管理员 账号 权限 分级', render: renderOperators },
      { id: 'granted', title: '我的管理权限', keywords: '已授权 可执行 操作', render: renderGranted },
      { id: 'settings', title: '区服参数与维护', keywords: '参数 规则 连接上限 家具 组队 钓鱼 掉率 停服 备份 还原 rules capacity stop backup', render: renderRealmSettings },
    ],
  },
];

const FLAT_ITEMS = WORKBENCHES.flatMap(g => g.items);
// Complete suites retain their specialised editors. Individually delegated
// actions also work through the schema-driven form without unrelated grants.
const PANEL_OPERATIONS = {
  overview: ['realm.telemetry'],
  gacha: ['gacha.catalog', 'gacha.get', 'gacha.set', 'gacha.enable'],
  events: ['events.catalog', 'events.get', 'events.set'],
  world: ['plaza.catalog', 'plaza.get', 'plaza.set', 'blessings.catalog', 'blessings.get', 'blessings.set', 'fireworks.get', 'fireworks.set'],
  moderation: ['reports.list', 'reports.resolve', 'photos.list', 'photos.withdraw'],
  players: ['accounts.list', 'accounts.find', 'accounts.detail', 'accounts.reset', 'accounts.profile.update', 'accounts.items.mutate', 'accounts.delete'],
  rewards: ['mail.send', 'mail.list', 'codes.issue', 'codes.list', 'codes.withdraw', 'rewards.catalog', 'accounts.find'],
};
function visible(item) {
  if (!state.identity) return false;
  if (state.identity.role === 'root') return item.id !== 'granted';
  return item.id === 'granted' || PANEL_OPERATIONS[item.id]?.every(op => op in state.operations);
}

let activeRoute = 'overview';
let activeOpts = {};
let dirtyHandler = null;

/* ==========================================================================
   Theme & Multi-Palette Engine
   ========================================================================== */
function applyTheme(mode) {
  const dark = mode === 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const btn = el('theme-toggle');
  if (btn) btn.textContent = dark ? '浅色' : '深色';
}

function applyPalette(paletteId, announce = false) {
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

el('toggle-password')?.addEventListener('click', () => {
  const input = el('admin-password'), button = el('toggle-password');
  const show = input.type === 'password';
  input.type = show ? 'text' : 'password';
  button.textContent = show ? '隐藏' : '显示';
  button.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
});

/* ==========================================================================
   Dirty Guard & Topbar Telemetry
   ========================================================================== */
function setDirty(isDirty, handlers = null) {
  dirtyHandler = isDirty ? handlers : null;
  const bar = el('dirty-banner');
  if (bar) bar.hidden = !isDirty;
}

function confirmLeave() {
  if (!dirtyHandler) return true;
  if (!window.confirm('当前页面有未保存的配置修改，确定放弃并离开？')) return false;
  setDirty(false);
  return true;
}

el('dirty-save')?.addEventListener('click', () => dirtyHandler?.save?.());
el('dirty-discard')?.addEventListener('click', () => dirtyHandler?.discard?.());

function syncTopTelemetry(tel) {
  const chip = el('live-pill'), text = el('live-pill-text');
  if (!chip || !text || !tel) return;
  const st = tel.status || {};
  const cap = tel.capacity || {};
  const life = LIFECYCLE_LABELS[st.lifecycle] || st.lifecycle || '—';
  chip.hidden = false;
  chip.dataset.state = st.lifecycle === 'running' ? 'ok' : ['stopping', 'busy'].includes(st.lifecycle) ? 'warn' : 'bad';
  text.textContent = `${life} · ${cap.used ?? 0}/${cap.limit ?? '—'}`;
  renderRail();
}

async function refreshTelemetrySilent() {
  if (!state.identity) return;
  try {
    if (state.operations['realm.telemetry']) {
      state.telemetry = await api('realm.telemetry');
      syncTopTelemetry(state.telemetry);
    }
  } catch {}
}

/* ==========================================================================
   Left Frosted Rail Navigation
   ========================================================================== */
function renderRail() {
  const nav = el('operations');
  if (!nav) return;
  const term = (el('filter')?.value || '').trim().toLowerCase();

  nav.replaceChildren();
  let matchCount = 0;
  for (const section of WORKBENCHES) {
    const matched = section.items.filter(visible).filter(item =>
      !term || `${item.title} ${section.group} ${item.keywords}`.toLowerCase().includes(term)
    );
    if (!matched.length) continue;
    matchCount += matched.length;
    const groupBox = h('div', 'rail-group', h('div', 'rail-group-label', section.group));
    for (const item of matched) {
      const warnCount = item.warnFn ? (item.warnFn(state.telemetry) || 0) : 0;
      const infoCount = !warnCount && item.countFn ? (item.countFn(state.telemetry) || 0) : 0;
      const btn = h('button', {
        type: 'button', class: 'rail-item',
        dataset: { nav: item.id },
        'aria-current': String(item.id === activeRoute),
        onClick: () => go(item.id, inferSubTab(item.id, term)),
      },
        h('span', 'rail-item-main',
          svgIcon(ICONS[item.id] || ICONS.overview, 15, 'rail-item-ico'),
          h('span', null, item.title)
        ),
        warnCount > 0
          ? h('span', 'rail-badge warn', String(warnCount))
          : (infoCount > 0 && h('span', 'rail-badge', String(infoCount)))
      );
      groupBox.append(btn);
    }
    nav.append(groupBox);
  }
  if (!matchCount) {
    nav.append(h('p', 'muted-note', '未找到匹配模块'));
  }
}

function inferSubTab(routeId, term) {
  if (!term) return {};
  if (routeId === 'world' && (term.includes('烟花') || term.includes('firework'))) return { tab: 'fireworks' };
  if (routeId === 'world' && term.includes('祈愿')) return { tab: 'blessings' };
  if (routeId === 'rewards') {
    if (term.includes('兑换') || term.includes('礼包码')) return { tab: 'codes' };
    if (term.includes('图鉴') || term.includes('物品')) return { tab: 'catalog' };
    if (term.includes('历史')) return { tab: 'history' };
  }
  if (routeId === 'moderation' && term.includes('照片')) return { tab: 'photos' };
  if (routeId === 'players' && term.includes('gm')) return { tab: 'gm' };
  return {};
}

const ctx = {
  go,
  setDirty,
  confirmLeave,
  syncTopTelemetry,
  refreshTelemetrySilent,
  applyPalette,
};

async function go(routeId, opts = {}, force = false) {
  if (!force && !confirmLeave()) return;
  const target = FLAT_ITEMS.find(i => i.id === routeId && visible(i));
  if (!target) return;
  activeRoute = target.id;
  activeOpts = opts;
  setDirty(false);
  el('top-crumb').textContent = target.title;
  renderRail();
  const workbench = el('workbench');
  const mount = h('div', 'wb-view');
  workbench.replaceChildren(mount);
  try { await target.render(mount, ctx, opts); }
  catch (error) { mount.replaceChildren(h('p', 'alert-banner danger', error.message)); }
}

/* ==========================================================================
   Spotlight Command Palette (Ctrl+K)
   ========================================================================== */
let cmdIndex = 0;
let cmdFiltered = [];

function buildCommandCatalog() {
  return [
    ...FLAT_ITEMS.filter(visible).map(it => ({
      group: '导航至工作台',
      label: it.title,
      hint: '工作台',
      keywords: it.keywords,
      run: () => go(it.id),
    })),
    { group: '高频运维动作', label: '投递全服 / 个人游戏邮件', hint: '邮件与兑换码', keywords: '发邮件 群发 补偿 附件 mail', run: () => go('rewards', { tab: 'mail' }) },
    { group: '高频运维动作', label: '签发限量或继承兑换码', hint: '邮件与兑换码', keywords: '礼包码 口令 兑换码 code', run: () => go('rewards', { tab: 'codes' }) },
    { group: '高频运维动作', label: '检索全物品图鉴目录', hint: '邮件与兑换码', keywords: '图鉴 道具 物品 时装 家具 catalog', run: () => go('rewards', { tab: 'catalog' }) },
    { group: '高频运维动作', label: '游戏内 /gm 授权与安全审计', hint: '玩家与权限', keywords: 'gm 授权 管理员 审计', run: () => go('players', { tab: 'gm' }) },
    { group: '高频运维动作', label: '自定义罗塔广场海上舞台', hint: '舞台与祈愿树', keywords: '罗塔 广场 舞台 街机 主题 plaza', run: () => go('world', { tab: 'plaza' }) },
    { group: '高频运维动作', label: '编排 63 期祈愿树排期', hint: '舞台与祈愿树', keywords: '祈愿树 复刻 兑换树 blessings', run: () => go('world', { tab: 'blessings' }) },
    { group: '高频运维动作', label: '巡检公开照片墙作品', hint: '社区内容审核', keywords: '照片墙 截图 下架 photos', run: () => go('moderation', { tab: 'photos' }) },
    { group: '高频运维动作', label: '立即刷新当前工作台数据', hint: '系统', keywords: '刷新 重载 refresh', run: () => go(activeRoute, activeOpts) },
    ...PALETTES.map(p => ({
      group: '界面色系与外观',
      label: `切换主题色系：${p.name}`,
      hint: p.short,
      keywords: `主题 配色 颜色 毛玻璃 ${p.name} ${p.short} ${p.id}`,
      run: () => applyPalette(p.id, true),
    })),
    {
      group: '界面色系与外观',
      label: '切换浅色 / 深色毛玻璃模式',
      hint: '外观',
      keywords: '深色 浅色 夜间 暗黑 light dark',
      run: () => el('theme-toggle')?.click(),
    },
    {
      group: '界面色系与外观',
      label: '切换流畅模式 / 毛玻璃渲染特效',
      hint: '性能',
      keywords: '流畅 卡顿 性能 毛玻璃 远程桌面 服务器 lite glass performance',
      run: () => el('perf-toggle')?.click(),
    },
  ];
}

function renderCmdList() {
  const listEl = el('cmd-list');
  const q = (el('cmd-input')?.value || '').trim().toLowerCase();
  const all = buildCommandCatalog().filter(item => state.identity?.role === 'root' || item.group !== '高频运维动作');
  cmdFiltered = q
    ? all.filter(c => `${c.label} ${c.group} ${c.hint} ${c.keywords}`.toLowerCase().includes(q))
    : all;
  if (cmdIndex >= cmdFiltered.length) cmdIndex = 0;

  listEl.replaceChildren();
  if (!cmdFiltered.length) {
    listEl.append(h('p', { class: 'muted-note', style: undefined }, '没有匹配的指令或工作台'));
    return;
  }

  let currentGroup = '';
  cmdFiltered.forEach((item, idx) => {
    if (item.group !== currentGroup) {
      currentGroup = item.group;
      listEl.append(h('div', 'cmd-group-title', currentGroup));
    }
    const opt = h('button', {
      type: 'button',
      class: 'cmd-option',
      role: 'option',
      'aria-selected': String(idx === cmdIndex),
      onMouseenter: () => {
        cmdIndex = idx;
        for (const [i, node] of [...listEl.querySelectorAll('.cmd-option')].entries()) {
          node.setAttribute('aria-selected', String(i === cmdIndex));
        }
      },
      onClick: () => {
        closeCmdModal();
        item.run();
      },
    },
      h('span', null, item.label),
      h('small', 'mono', item.hint)
    );
    listEl.append(opt);
  });
}

function openCmdModal() {
  if (el('workspace')?.hidden) return;
  const modal = el('cmd-modal');
  const input = el('cmd-input');
  if (!modal || !input) return;
  modal.hidden = false;
  input.value = '';
  cmdIndex = 0;
  renderCmdList();
  input.focus();
}

function closeCmdModal() {
  const modal = el('cmd-modal');
  if (modal) modal.hidden = true;
}

el('cmd-trigger')?.addEventListener('click', openCmdModal);
el('cmd-close')?.addEventListener('click', closeCmdModal);
el('cmd-modal')?.addEventListener('click', e => {
  if (e.target === el('cmd-modal')) closeCmdModal();
});
el('cmd-input')?.addEventListener('input', () => {
  cmdIndex = 0;
  renderCmdList();
});
el('cmd-input')?.addEventListener('keydown', e => {
  if (e.key === 'ArrowDown') {
    e.preventDefault();
    if (cmdFiltered.length) cmdIndex = (cmdIndex + 1) % cmdFiltered.length;
    renderCmdList();
  } else if (e.key === 'ArrowUp') {
    e.preventDefault();
    if (cmdFiltered.length) cmdIndex = (cmdIndex - 1 + cmdFiltered.length) % cmdFiltered.length;
    renderCmdList();
  } else if (e.key === 'Enter') {
    e.preventDefault();
    const chosen = cmdFiltered[cmdIndex];
    if (chosen) {
      closeCmdModal();
      chosen.run();
    }
  } else if (e.key === 'Escape') {
    e.preventDefault();
    closeCmdModal();
  }
});

/* ==========================================================================
   Global Keyboard Shortcuts & Auth Lifecycle
   ========================================================================== */
el('filter')?.addEventListener('input', renderRail);
el('filter')?.addEventListener('keydown', e => {
  if (e.key === 'Enter') {
    const first = el('operations')?.querySelector('.rail-item');
    if (first) first.click();
  }
});

el('live-pill')?.addEventListener('click', () => go('overview'));
el('global-refresh')?.addEventListener('click', () => go(activeRoute, activeOpts));

document.addEventListener('keydown', e => {
  if (el('workspace')?.hidden) return;
  if (!el('cmd-modal')?.hidden) {
    if (e.key === 'Escape') { e.preventDefault(); closeCmdModal(); }
    return;
  }
  const tag = document.activeElement?.tagName;
  const inInput = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag);
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    openCmdModal();
  } else if (e.key === '/' && !inInput && !e.ctrlKey && !e.metaKey) {
    e.preventDefault();
    el('filter')?.focus();
    el('filter')?.select();
  } else if (e.key === 'Escape' && !inInput && activeRoute !== 'overview') {
    go('overview');
  }
});

async function enter(identity) {
  const epoch = state.session;
  const schema = await api('/admin/v1/schema', undefined, { method: 'GET' });
  if (epoch !== state.session) return;
  state.identity = identity;
  state.operations = schema.operations || {};
  el('rail-meta').textContent = identity.username + ' · ' + (identity.role === 'root' ? '核心管理员' : '管理员');
  el('connect').hidden = true;
  for (const key of ['workspace', 'logout', 'global-refresh', 'cmd-trigger']) el(key).hidden = false;
  await go(identity.role === 'root' ? 'overview' : 'granted', {}, true);
}

function leave(text = '') {
  closeCmdModal();
  ++state.session;
  state.identity = null;
  state.operations = {};
  state.telemetry = null;
  setDirty(false);
  el('admin-password').value = '';
  el('filter').value = '';
  el('workbench').replaceChildren();
  el('operations').replaceChildren();
  for (const key of ['workspace', 'logout', 'global-refresh', 'live-pill', 'cmd-trigger']) el(key).hidden = true;
  el('connect').hidden = false;
  el('top-crumb').textContent = '管理员登录';
  el('login-status').textContent = text;
  notify('');
}

const address = el('server-address');
address.value = location.origin;
el('login').addEventListener('submit', async event => {
  event.preventDefault();
  const submit = event.submitter || el('login').querySelector('[type=submit]');
  submit.disabled = true;
  try {
    const raw = address.value.trim();
    const url = new URL(raw.includes('://') ? raw : 'http://' + raw);
    if (!['http:', 'https:'].includes(url.protocol) || !['127.0.0.1','localhost','[::1]'].includes(url.hostname) ||
        url.username || url.password || url.search || url.hash || !['/', '/admin/'].includes(url.pathname)) {
      throw Error('请输入本机管理地址，例如 http://127.0.0.1:18882。');
    }
    if (url.origin !== location.origin) {
      // Open the selected server first, so credentials are entered on its own origin.
      el('admin-password').value = '';
      location.assign(url.origin + '/admin/');
      return;
    }
    ++state.session;
    el('login-status').textContent = '正在登录…';
    const identity = await api('/admin/v1/auth/login', {
      username: el('admin-username').value.trim(), password: el('admin-password').value,
    }, { method: 'POST' });
    el('admin-password').value = '';
    await enter(identity);
    el('login-status').textContent = '';
  } catch (error) {
    el('login-status').textContent = error.message;
  } finally { submit.disabled = false; }
});
el('logout').addEventListener('click', async () => {
  if (!confirmLeave()) return;
  try { await api('/admin/v1/auth/logout', {}, { method: 'POST' }); leave(); }
  catch (err) { if (state.identity) notify(err.message); }
});
document.addEventListener('manager-session-ended', () => leave('登录已过期或权限已变更，请重新登录。'));
try { sessionStorage.removeItem('of_sf_admin_session_token'); } catch {}
const initialSession = state.session;
api('/admin/v1/auth/session', undefined, { method: 'GET' }).then(identity => {
  if (initialSession === state.session) return enter(identity);
}).catch(() => {});
document.body.dataset.ready = '1';
