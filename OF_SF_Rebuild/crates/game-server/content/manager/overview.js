import { api, state, h, svgIcon, notify, LIFECYCLE_LABELS, capacityEditorRange } from './api.js';
import { metricValues, playersView, runtimeView, worldView } from './overview-panels.js';

const POLL_KEY = 'of_sf_overview_poll';
const POLL_STEPS = [0, 15, 30];

const KPI_ICONS = {
  users:   ['M8 8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z', 'M3.2 13.4c0-2.2 2.1-3.6 4.8-3.6s4.8 1.4 4.8 3.6'],
  net:     ['M2 8h2.5l1.8-4.2 3.2 8.4 1.8-4.2H14'],
  db:      ['M8 2.5c3.3 0 5.5.9 5.5 2s-2.2 2-5.5 2-5.5-.9-5.5-2 2.2-2 5.5-2z', 'M2.5 4.5v7c0 1.1 2.2 2 5.5 2s5.5-.9 5.5-2v-7', 'M2.5 8c0 1.1 2.2 2 5.5 2s5.5-.9 5.5-2'],
  mail:    ['M2.2 4.2h11.6v8H2.2z', 'm2.4 4.5 5.6 4.2 5.6-4.2'],
  shield:  ['M8 2 3 4.2v3.6c0 3.2 2.1 5.4 5 6.2 2.9-.8 5-3 5-6.2V4.2L8 2z'],
  megaphone:['M3 6.2h2.4L10.5 3v10L5.4 9.8H3z', 'M12.3 5.8a2.8 2.8 0 0 1 0 4.4'],
};

export async function renderOverview(host, ctx) {
  let pollSec = 0;
  try { pollSec = Number(sessionStorage.getItem(POLL_KEY)) || 0; } catch {}
  let pollTimer = null;
  let staleTimer = null;
  let reading = false;

  function clearPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  ctx.onDispose(() => { clearPoll(); clearTimeout(staleTimer); });
  host.replaceChildren(
    h('div', 'wb-header',
      h('div', null,
        h('h1', 'wb-title', '运行总览'),
        h('p', 'wb-sub', '实时进程指标、连接水位、存储引擎与世界活动快照')
      )
    ),
    h('p', 'muted-note', '正在采集区服遥测数据…')
  );

  let tel;
  try {
    tel = await api('realm.telemetry');
  } catch (err) {
    if (!host.isConnected) return;
    ctx.syncTopTelemetry(null);
    host.replaceChildren(h('h1','wb-title','运行总览'),
      h('p',{class:'overview-sample alert-banner danger',dataset:{state:'error'},role:'status'},'读取失败：' + err.message),
      h('button',{type:'button',class:'ghost-btn',onClick:()=>ctx.go('overview')},'重新读取'));
    return;
  }

  if (!host.isConnected) return;

  const cap = tel.capacity || {};
  const cnt = tel.counts || {};
  const world = tel.world || {};

  /* Inline Capacity Editor with Synchronized Slider + Number Input */
  const capEditor = h('form', 'cap-editor');
  capEditor.hidden = true;
  const limits = capacityEditorRange();
  const initCap = String(cap.limit ?? limits.min);
  const capInput = h('input', {
    type: 'number', min: limits.min, max: limits.max, step: '1', required: true,
    value: initCap, 'aria-label': '最大同时连接数',
  });
  const capRange = h('input', {
    type: 'range', min: limits.min, max: limits.max, step: '1',
    value: initCap, 'aria-label': '拖动调节最大同时连接数',
  });
  capInput.addEventListener('input', () => {
    const v = Number(capInput.value);
    if (v >= limits.min && v <= limits.max) capRange.value = String(v);
  });
  capRange.addEventListener('input', () => {
    capInput.value = capRange.value;
  });

  const capSaveBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '应用上限');
  const capCancelBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { capEditor.hidden = true; } }, '收起');
  const presetWrap = h('div', 'qty-presets',
    ...[96, 512, 2048, 4096, 16384].filter(n => n >= limits.min && n <= limits.max).map(n =>
      h('button', {
        type: 'button', class: 'ghost-btn xs mono',
        onClick: () => { capInput.value = String(n); capRange.value = String(n); },
      }, String(n))
    )
  );
  capEditor.append(
    h('strong', null, `并发连接容量调节（${limits.min}–${limits.max}，在线热更新）`),
    capRange,
    capInput,
    presetWrap,
    capSaveBtn,
    capCancelBtn
  );
  capEditor.onsubmit = async e => {
    e.preventDefault();
    const limit = Number(capInput.value);
    if (!Number.isInteger(limit) || limit < limits.min || limit > limits.max) {
      notify(`请输入 ${limits.min} 至 ${limits.max} 之间的整数`);
      return;
    }
    capSaveBtn.disabled = true;
    clearPoll();
    try {
      await api('capacity.set', { limit });
      notify(`连接上限已更新为 ${limit}`);
      await ctx.go('overview');
    } catch (err) {
      notify(err.message);
      capSaveBtn.disabled = false;
    }
  };

  /* Auto-poll scheduler */
  function schedulePoll() {
    clearPoll();
    if (pollSec && host.isConnected && !document.hidden && !reading) pollTimer = setTimeout(refresh, pollSec * 1000);
  }
  document.addEventListener('visibilitychange', () => {
    clearPoll();
    armStaleness();
    if (!document.hidden && pollSec) refresh();
  }, {signal:ctx.signal});

  const pollBtn = h('button', {
    type: 'button',
    class: pollSec ? 'accent-btn sm mono' : 'ghost-btn sm',
    onClick: () => {
      const next = POLL_STEPS[(POLL_STEPS.indexOf(pollSec) + 1) % POLL_STEPS.length];
      pollSec = next;
      try { sessionStorage.setItem(POLL_KEY, String(next)); } catch {}
      pollBtn.className = next ? 'accent-btn sm mono' : 'ghost-btn sm';
      pollBtn.textContent = next ? `自动刷新 ${next}s` : '自动刷新：关';
      armStaleness();
      schedulePoll();
    },
  }, pollSec ? `自动刷新 ${pollSec}s` : '自动刷新：关');

  /* Header */
  const sample = h('p',{class:'wb-sub overview-sample',dataset:{state:'current'}});
  const header = h('div', 'wb-header',
    h('div', null,
      h('h1', 'wb-title', '运行总览'),
      sample
    ),
    h('div', 'wb-actions',
      pollBtn,
      state.operations['capacity.set'] && h('button', {
        type: 'button', class: 'ghost-btn sm',
        onClick: () => { capEditor.hidden = !capEditor.hidden; if (!capEditor.hidden) capInput.focus(); },
      }, '调整连接上限'),
      h('button', { type: 'button', class: 'solid-btn sm', onClick: refresh }, '立即刷新')
    )
  );

  /* Runtime Strip */
  function metric(tone, enabled, action, ...children) {
    return enabled ? h('button', {type:'button', class:'kpi-cell '+tone+' interactive', onClick:action}, ...children)
      : h('div', 'kpi-cell '+tone, ...children);
  }
  function navButton(route, className, opts, ...children) {
    return ctx.canVisit(route) && h('button', {
      type: 'button', class: className, onClick: () => { clearPoll(); ctx.go(route, opts); },
    }, ...children);
  }

  /* 6 Multi-Color Frosted KPI Cards */
  const kpiStrip = h('section', 'kpi-strip',
    metric('tone-pink', ctx.canVisit('players'), () => { clearPoll(); ctx.go('players'); },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.users, 15)),
        ctx.canVisit('players') && h('span', 'kpi-arrow', '名录 →')
      ),
      h('span', 'kpi-label', '注册账号 / 角色'),
      h('b', 'kpi-val'),
      h('span', 'kpi-sub')
    ),
    metric('tone-blue', state.operations['capacity.set'], () => { capEditor.hidden = !capEditor.hidden; if (!capEditor.hidden) capInput.focus(); },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.net, 15)),
        state.operations['capacity.set'] && h('span', 'kpi-arrow', '调节 ▾')
      ),
      h('span', 'kpi-label', '实时连接水位'),
      h('b', 'kpi-val'),
      h('span', 'kpi-sub')
    ),
    metric('tone-mint', ctx.canVisit('settings'), () => { clearPoll(); ctx.go('settings'); },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.db, 15)),
        ctx.canVisit('settings') && h('span', 'kpi-arrow', '维护 →')
      ),
      h('span', 'kpi-label', '存储引擎体积'),
      h('b', 'kpi-val'),
      h('span', 'kpi-sub mono')
    ),
    metric('tone-amber', ctx.canVisit('rewards'), () => { clearPoll(); ctx.go('rewards'); },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.mail, 15)),
        ctx.canVisit('rewards') && h('span', 'kpi-arrow', '发奖 →')
      ),
      h('span', 'kpi-label', '邮件批次 / 有效码'),
      h('b', 'kpi-val'),
      h('span', 'kpi-sub')
    ),
    metric('tone-rose', ctx.canVisit('moderation'), () => { clearPoll(); ctx.go('moderation'); },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.shield, 15)),
        cnt.pending_reports > 0 ? h('span', 'tag warn', '待审') : ctx.canVisit('moderation') && h('span', 'kpi-arrow', '巡检 →')
      ),
      h('span', 'kpi-label', '社区待审举报'),
      h('b', 'kpi-val'),
      h('span', 'kpi-sub')
    ),
    metric('tone-violet', ctx.canVisit('notices'), () => { clearPoll(); ctx.go('notices'); },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.megaphone, 15)),
        ctx.canVisit('notices') && h('span', 'kpi-arrow', '发布 →')
      ),
      h('span', 'kpi-label', '在线公告 / GM'),
      h('b', 'kpi-val'),
      h('span', 'kpi-sub')
    )
  );

  /* Quick Operational Shortcuts Strip */
  const quickBar = h('div', 'quick-actions-bar',
    h('span', 'quick-actions-label', '常用操作'),
    navButton('rewards', 'quick-chip', { tab: 'mail' },
      h('span', 'quick-chip-dot dot-pink'), '撰写全服邮件'),
    navButton('rewards', 'quick-chip', { tab: 'codes' },
      h('span', 'quick-chip-dot dot-amber'), '签发兑换码'),
    navButton('gacha', 'quick-chip', {},
      h('span', 'quick-chip-dot dot-violet'), '招募卡池排期'),
    navButton('world', 'quick-chip', { tab: 'plaza' },
      h('span', 'quick-chip-dot dot-blue'), '切换海上舞台'),
    navButton('notices', 'quick-chip', {},
      h('span', 'quick-chip-dot dot-mint'), '发布系统公告'),
    state.operations['gm.list'] && navButton('players', 'quick-chip', { tab: 'gm' },
      h('span', 'quick-chip-dot dot-rose'), 'GM 权限与审计')
  );

  let runtime = runtimeView(tel), worldPanel = worldView(world, navButton), playersPanel = playersView(tel.recent_players || [], navButton);
  let worldKey = JSON.stringify(world), playersKey = JSON.stringify(tel.recent_players || []);
  const runtimeDetails = h('details','runtime-details',h('summary',null,'运行详情 · 进程、连接与数据库'),runtime);
  const queueLabel = h('strong');
  const review = navButton('moderation','ghost-btn sm',{},'处理举报');
  const attention = h('div',{class:'overview-attention',role:'region','aria-label':'待处理事项'},queueLabel,review);
  const reportBadge = kpiStrip.children[4].querySelector('.kpi-top');
  let lastSample;
  function armStaleness() {
    clearTimeout(staleTimer);
    if (!lastSample || !pollSec || document.hidden || sample.dataset.state === 'error') return;
    staleTimer = setTimeout(() => {
      sample.dataset.state = 'stale';
      sample.textContent = '数据已过期 · 上次成功采样 '+lastSample.toLocaleTimeString('zh-CN',{hour12:false});
      ctx.syncTopTelemetry(null);
    }, Math.max(0, lastSample.getTime()+pollSec*2000-Date.now()));
  }
  function updateSignal(next) {
    const pending = next.counts?.pending_reports;
    const cap = next.capacity || {};
    const messages = [];
    if (next.status?.lifecycle && next.status.lifecycle !== 'running') messages.push('区服'+(LIFECYCLE_LABELS[next.status.lifecycle] || next.status.lifecycle));
    if (cap.limit > 0 && cap.used >= cap.limit * .9) messages.push(`连接容量已使用 ${Math.round(cap.used / cap.limit * 100)}%`);
    if (pending > 0) messages.push(`待审核举报 ${pending} 条`);
    queueLabel.textContent = messages.join(' · ');
    attention.hidden = !messages.length;
    if (review) review.hidden = !(pending > 0);
  }
  function recordSample(next) {
    metricValues(next).forEach(([value,note],i) => {
      const card = kpiStrip.children[i];
      card.querySelector('.kpi-val').textContent = value;
      card.querySelector('.kpi-sub').textContent = note;
    });
    lastSample = new Date();
    sample.dataset.state = 'current';
    sample.textContent = '最近采样 '+lastSample.toLocaleTimeString('zh-CN',{hour12:false});
    updateSignal(next);
    ctx.syncTopTelemetry(next);
    armStaleness();
  }
  async function refresh() {
    if (reading || !host.isConnected || document.hidden) return;
    reading = true;
    clearPoll();
    if (pollSec && Date.now()-lastSample.getTime() > pollSec*2000) {
      sample.dataset.state = 'stale'; sample.textContent = '数据已过期，正在重新采样';
    }
    try {
      const next = await ctx.api('realm.telemetry');
      if (!host.isConnected) return;
      recordSample(next);
      const {counts:c={},capacity:k={},world:w={}}=next;
      reportBadge.querySelector('.tag,.kpi-arrow')?.remove();
      if (c.pending_reports > 0) reportBadge.append(h('span','tag warn','待审'));
      else if (ctx.canVisit('moderation')) reportBadge.append(h('span','kpi-arrow','巡检 →'));
      const nextRuntime = runtimeView(next); runtime.replaceWith(nextRuntime); runtime = nextRuntime;
      if (capEditor.hidden && k.limit != null) capInput.value = capRange.value = String(k.limit);
      const nextWorld = JSON.stringify(w), players = next.recent_players || [], nextPlayers = JSON.stringify(players);
      if (nextWorld !== worldKey && !worldPanel.contains(document.activeElement)) {
        const node=worldView(w, navButton); worldPanel.replaceWith(node); worldPanel=node; worldKey=nextWorld;
      }
      if (playersPanel.isConnected && nextPlayers !== playersKey && !playersPanel.contains(document.activeElement)) {
        const node=playersView(players, navButton); playersPanel.replaceWith(node); playersPanel=node; playersKey=nextPlayers;
      }
    } catch (error) {
      if (!host.isConnected) return;
      clearTimeout(staleTimer);
      sample.dataset.state='stale';
      sample.textContent=`更新失败 · 上次成功采样 ${lastSample.toLocaleTimeString('zh-CN',{hour12:false})} · ${error.message}`;
      ctx.syncTopTelemetry(null);
    } finally { reading=false; schedulePoll(); }
  }
  recordSample(tel);
  host.replaceChildren(header, attention, kpiStrip);
  if (state.operations['capacity.set']) header.after(capEditor);
  if (quickBar.querySelector('button')) host.append(quickBar);
  host.append(runtimeDetails, h('div', 'grid-2', state.operations['accounts.list'] && playersPanel, worldPanel));
  schedulePoll();
}
