import { api, state, h, notify, LIFECYCLE_LABELS } from './api.js';
import { renderOverview } from './overview.js';
import { renderPlayers } from './players.js';
import { renderGachaStudio } from './gacha.js';
import { renderEventsStudio, renderWorldDirector, renderRealmSettings } from './editors.js';
import { renderRewardsHub } from './mail_editor.js';
import { renderNoticesHub, renderModerationHub } from './results.js';

const THEME_KEY = 'of_sf_admin_theme';
const TOKEN_KEY = 'of_sf_admin_session_token';
const el = id => document.getElementById(id);

const WORKBENCHES = [
  {
    group: '监控与治理',
    items: [
      { id: 'overview', title: '运行总览', keywords: '总览 状态 在线 容量 监控 内存 数据库 pid overview status', render: renderOverview },
      { id: 'players', title: '玩家与权限', keywords: '玩家 账号 角色 密码 重置 gm 管理员 审计 uid 昵称 accounts', render: renderPlayers },
      { id: 'moderation', title: '社区内容审核', keywords: '举报 审核 违规 照片墙 分享码 下架 reports photos', render: renderModerationHub, badgeKey: 'pending_reports' },
    ],
  },
  {
    group: '世界与排期',
    items: [
      { id: 'gacha', title: '招募卡池工作台', keywords: '招募 抽卡 卡池 概率 保底 up 复刻 探索员 映像 gacha', render: renderGachaStudio },
      { id: 'events', title: '活动排期工作台', keywords: '活动 签到 通行证 扭蛋 烟花 礼包 日历 events', render: renderEventsStudio },
      { id: 'world', title: '舞台与祈愿树', keywords: '罗塔 广场 海上舞台 街机 祈愿树 兑换 节点 plaza blessings', render: renderWorldDirector },
    ],
  },
  {
    group: '运营与系统',
    items: [
      { id: 'rewards', title: '邮件与兑换码', keywords: '邮件 附件 投递 兑换码 礼包码 物品 图鉴 金币 星石 mail codes rewards', render: renderRewardsHub },
      { id: 'notices', title: '公告与版本分发', keywords: '公告 通知 附图 客户端 登陆器 更新包 版本 发布 撤回 notice release', render: renderNoticesHub },
      { id: 'settings', title: '区服参数与维护', keywords: '参数 规则 连接上限 家具 组队 钓鱼 掉率 停服 备份 还原 rules capacity stop backup', render: renderRealmSettings },
    ],
  },
];

const FLAT_ITEMS = WORKBENCHES.flatMap(g => g.items);

let activeRoute = 'overview';
let activeOpts = {};
let dirtyHandler = null;

/* Theme Setup */
function applyTheme(mode) {
  const dark = mode === 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const btn = el('theme-toggle');
  if (btn) btn.textContent = dark ? '浅色' : '深色';
}
try {
  applyTheme(localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light');
} catch { applyTheme('light'); }

el('theme-toggle')?.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  try { localStorage.setItem(THEME_KEY, next); } catch {}
});

el('toggle-token')?.addEventListener('click', () => {
  const input = el('token'), btn = el('toggle-token');
  const show = input.type === 'password';
  input.type = show ? 'text' : 'password';
  btn.textContent = show ? '隐藏' : '显示';
  input.focus();
});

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
  if (!state.token) return;
  try {
    if (state.operations['realm.telemetry']) {
      state.telemetry = await api('realm.telemetry');
      syncTopTelemetry(state.telemetry);
    }
  } catch {}
}

function renderRail() {
  const nav = el('operations');
  if (!nav) return;
  const term = (el('filter')?.value || '').trim().toLowerCase();
  const pendingReports = state.telemetry?.counts?.pending_reports || 0;

  nav.replaceChildren();
  let matchCount = 0;
  for (const section of WORKBENCHES) {
    const matched = section.items.filter(item =>
      !term || `${item.title} ${section.group} ${item.keywords}`.toLowerCase().includes(term)
    );
    if (!matched.length) continue;
    matchCount += matched.length;
    const groupBox = h('div', 'rail-group', h('div', 'rail-group-label', section.group));
    for (const item of matched) {
      const badgeVal = item.badgeKey === 'pending_reports' && pendingReports > 0 ? pendingReports : 0;
      const btn = h('button', {
        type: 'button', class: 'rail-item',
        dataset: { nav: item.id },
        'aria-current': String(item.id === activeRoute),
        onClick: () => go(item.id, inferSubTab(item.id, term)),
      },
        h('span', 'rail-item-main', h('span', null, item.title)),
        badgeVal > 0 && h('span', 'rail-badge', String(badgeVal))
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
};

async function go(routeId, opts = {}, force = false) {
  if (!force && !confirmLeave()) return;
  const target = FLAT_ITEMS.find(i => i.id === routeId) || FLAT_ITEMS[0];
  activeRoute = target.id;
  activeOpts = opts;
  setDirty(false);
  el('top-crumb').textContent = target.title;
  renderRail();
  const workbench = el('workbench');
  const mount = h('div', 'wb-view');
  workbench.replaceChildren(mount);
  await target.render(mount, ctx, opts);
}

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
  const tag = document.activeElement?.tagName;
  const inInput = ['INPUT', 'TEXTAREA', 'SELECT'].includes(tag);
  if ((e.key === '/' && !inInput && !e.ctrlKey && !e.metaKey) || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k')) {
    e.preventDefault();
    el('filter')?.focus();
    el('filter')?.select();
  } else if (e.key === 'Escape' && !inInput && activeRoute !== 'overview') {
    go('overview');
  }
});

async function authenticate(candidate, remember) {
  const epoch = ++state.session;
  state.token = candidate;
  notify('');
  try {
    const schema = await api('/admin/v1/schema', undefined, { method: 'GET' });
    if (epoch !== state.session) return;
    state.operations = schema.operations || {};
    if (remember) { try { sessionStorage.setItem(TOKEN_KEY, candidate); } catch {} }
    else { try { sessionStorage.removeItem(TOKEN_KEY); } catch {} }

    el('token').value = '';
    el('connect').hidden = true;
    el('workspace').hidden = false;
    el('logout').hidden = false;
    el('global-refresh').hidden = false;

    await go('overview', {}, true);
  } catch (err) {
    if (epoch === state.session) {
      state.token = '';
      try { sessionStorage.removeItem(TOKEN_KEY); } catch {}
      notify(err.message);
    }
  }
}

el('login')?.addEventListener('submit', async e => {
  e.preventDefault();
  await authenticate(el('token').value, !!el('remember-token')?.checked);
});

el('logout')?.addEventListener('click', () => {
  if (!confirmLeave()) return;
  ++state.session;
  state.token = '';
  state.operations = {};
  state.telemetry = null;
  setDirty(false);
  try { sessionStorage.removeItem(TOKEN_KEY); } catch {}
  el('filter').value = '';
  el('token').value = '';
  el('workbench').replaceChildren();
  el('operations').replaceChildren();
  el('workspace').hidden = true;
  el('logout').hidden = true;
  el('global-refresh').hidden = true;
  el('live-pill').hidden = true;
  el('connect').hidden = false;
  el('top-crumb').textContent = '控制台鉴权';
  notify('');
  el('token').focus();
});

try {
  const saved = sessionStorage.getItem(TOKEN_KEY);
  if (saved) {
    if (el('remember-token')) el('remember-token').checked = true;
    authenticate(saved, true);
  }
} catch {}
document.body.dataset.ready = '1';
