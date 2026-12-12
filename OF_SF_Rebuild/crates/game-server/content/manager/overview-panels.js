import { h, fmtNum, fmtBytes, fmtDuration, fmtPlayerActivity, copyText, LIFECYCLE_LABELS } from './api.js';

// The DOM of the summary and all of its controls stays mounted between samples.
function setText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

export function runtimeView() {
  const status = h('span');
  const usage = h('strong');
  const meter = h('progress', {class:'cap-meter', 'aria-label':'连接占用'});
  const registration = h('strong');
  const uptime = h('strong');
  const fields = [
    ['进程', t => 'Rust · PID ' + (t.runtime?.pid ?? '—')],
    ['工作线程', t => '游戏 ' + (t.runtime?.worker_threads ?? '—') + ' · 管理 ' + (t.runtime?.admin_worker_threads ?? '—')],
    ['服务端口', t => 'HTTP ' + (t.runtime?.http_port ?? '—') + ' · TCP ' + (t.runtime?.game_port ?? '—')],
    ['数据库', t => 'PostgreSQL ' + (t.database?.version ?? '—')],
    ['游戏连接池', t => {
      const p = t.persistence || {};
      return '已建 ' + fmtNum(p.game_pool_size) + ' · 空闲 ' + fmtNum(p.game_pool_idle) + ' · 上限 ' + fmtNum(p.game_pool_limit);
    }],
    ['数据库大小', t => {
      const size = t.database?.total_bytes ?? t.storage?.total_bytes;
      return (size == null ? '—' : fmtBytes(size)) + ' · 锁等待 ' + fmtNum(t.database?.lock_waiters);
    }],
  ].map(([label, read]) => ({label, read, value:h('dd')}));
  const node = h('details','runtime-details',
    h('summary', null,
      status,
      h('span','cap-bar-wrap', '连接', usage, meter),
      h('span','runtime-value','运行时长', uptime),
      h('span','runtime-value','账号注册', registration),
      h('span','runtime-toggle','运行详情')
    ),
    h('dl', 'runtime-strip', ...fields.map(f => h('div', null, h('dt', null, f.label), f.value)))
  );
  function update(t) {
    const {used, limit} = t.capacity || {};
    const lifecycle = t.status?.lifecycle;
    const tone = lifecycle === 'running' ? 'ok' : ['stopping','busy'].includes(lifecycle) ? 'warn' : 'danger';
    const mode = t.runtime?.registration;
    const cls = 'tag ' + tone;
    if (status.className !== cls) status.className = cls;
    setText(status, LIFECYCLE_LABELS[lifecycle] || lifecycle || '未知');
    setText(registration, mode === 'open' ? '开放' : mode === 'closed' ? '关闭' : '未知');
    setText(uptime, fmtDuration(t.runtime?.uptime_seconds));
    setText(usage, fmtNum(used) + ' / ' + fmtNum(limit));
    const valid = limit > 0 && used != null;
    if (meter.hidden !== !valid) meter.hidden = !valid;
    if (valid) {
      if (meter.max !== limit) meter.max = limit;
      if (meter.value !== Math.min(used, limit)) meter.value = used;
      meter.classList.toggle('warn', used >= limit * .9);
    }
    for (const field of fields) setText(field.value, field.read(t));
  }
  function markStale() {
    status.className = 'tag warn';
    setText(status, '上次采样');
  }
  return {node, update, markStale};
}

export function metricsView(link) {
  const pending = h('span', {class:'tag warn', hidden:true}, '待审');
  const cells = [
    ['在线角色', 'duty', 'online'],
    ['注册账号', 'players', 'directory'],
    ['社区举报', 'moderation', 'reports', pending],
    ['游戏数据库', 'settings'],
    ['邮件批次', 'rewards', 'history'],
    ['在线公告', 'notices'],
  ].map(([label, route, tab, badge]) => {
    const value = h('b','kpi-val');
    const note = h('span','kpi-sub');
    const cls = badge ? 'kpi-cell tone-rose' : 'kpi-cell';
    const control = link(route, cls + ' interactive', {tab});
    const node = control || h('div',cls);
    node.append(h('span','kpi-heading',h('span','kpi-label',label), badge,
      control && h('span',{class:'kpi-arrow','aria-hidden':'true'},'↗')), value, note);
    return {node, value, note};
  });
  const node = h('section', {class:'kpi-strip','aria-label':'区服指标'}, ...cells.map(c => c.node));
  function update(t) {
    const {status:s={}, counts:c={}, database:db={}} = t;
    const size = db.total_bytes ?? t.storage?.total_bytes;
    const ratio = s.accounts && s.characters != null ? ' · ' + Math.round(s.characters * 100 / s.accounts) + '%' : '';
    const values = [
      [fmtNum(c.online ?? c.online_characters), '当前连接 ' + fmtNum(t.capacity?.used)],
      [fmtNum(s.accounts), '已建角 ' + fmtNum(s.characters) + ratio],
      [fmtNum(c.pending_reports), '结案 ' + fmtNum(c.resolved_reports) + ' · 照片 ' + fmtNum(c.photos)],
      [size == null ? '—' : fmtBytes(size), '锁等待 ' + fmtNum(db.lock_waiters)],
      [fmtNum(c.mail_batches), '有效兑换码 ' + fmtNum(c.active_codes)],
      [fmtNum(c.active_notices), 'GM 授权 ' + fmtNum(c.gm_grants)],
    ];
    const hidePending = !(c.pending_reports > 0);
    if (pending.hidden !== hidePending) pending.hidden = hidePending;
    values.forEach(([value, note], i) => {
      setText(cells[i].value, value);
      setText(cells[i].note, note);
    });
  }
  return {node, update};
}

export function worldView(link) {
  function row(title, ...actions) {
    const badge = h('span', 'tag');
    const note = h('p','world-row-desc');
    const main = h('div','world-row-main', h('h3','world-row-title',title,badge), note);
    const node = h('div','world-row', main, h('div','row-actions', ...actions));
    return {node, main, badge, note};
  }
  const stage = row('海上舞台', link('world','ghost-btn xs',{tab:'plaza'},'配置舞台'));
  const pools = row('招募卡池', link('gacha','ghost-btn xs',{},'管理卡池'));
  const calendar = row('活动与祈愿树',
    link('events','ghost-btn xs',{},'活动排期'),
    link('world','ghost-btn xs',{tab:'blessings'},'祈愿树'));
  const feed = row('公告与版本', link('notices','ghost-btn xs',{},'查看公告'));
  const cloud = h('div', 'pill-cloud');
  pools.main.append(cloud);
  const node = h('section','panel world-panel',
    h('div','panel-head', h('h2',null,'世界排期'), h('span','muted-note','北京时间')),
    h('div','world-rows', stage.node, pools.node, calendar.node, feed.node));
  let poolLabels;
  function update(t) {
    const w = t.world || {};
    const {plaza, events, blessings, enabled_pools:active=[]} = w;
    setText(stage.badge, plaza ? '自定义' : '默认');
    setText(stage.note, plaza
      ? `${plaza.theme_name} · 街机 ${plaza.arcade_name} · ${plaza.activities_count} 个入口\n${plaza.opens_at} 至 ${plaza.closes_at}`
      : '按客户端默认排期轮换');
    setText(pools.badge, '开启 ' + active.length + ' / ' + (w.configured_pools ?? active.length));
    setText(pools.note, '角色池 ' + active.filter(p=>p.actor).length + ' 期 · 累计招募 ' + fmtNum(t.counts?.gacha_draws) + ' 次');
    const labels = active.slice(0,8).map(p => p.actor ? p.name + ' · ' + p.actor : p.name);
    if (active.length > 8) labels.push('另 ' + (active.length - 8) + ' 期');
    if (!poolLabels || labels.length !== poolLabels.length || labels.some((label,i) => label !== poolLabels[i])) {
      cloud.replaceChildren(...labels.map(label => h('span','tag',label)));
      poolLabels = labels;
    }
    const total = (events?.total || 0) + (blessings?.total || 0);
    setText(calendar.badge, total ? '自定义 ' + total + ' 项' : '默认');
    setText(calendar.note, total
      ? `活动开启 ${events?.enabled || 0} / ${events?.total || 0} · 祈愿树开启 ${blessings?.enabled || 0} / ${blessings?.total || 0}`
      : '使用默认活动和祈愿树排期');
    setText(feed.badge, w.release ? '客户端 v' + w.release.version : '未托管更新包');
    setText(feed.note, w.recent_notices?.map(n=>n.title).join(' · ') || '暂无在线公告');
  }
  return {node, update};
}

function playerRow(p, link) {
  const copy = p.uid && h('button', {type:'button', class:'uid-link mono',
    title:'点击复制 UID', onClick:()=>copyText(p.uid, '已复制 UID ' + p.uid)}, 'UID ' + p.uid);
  return h('li','recent-player',
    h('div','recent-name',
      h('div','player-primary', h('strong',null,p.nickname || '未建角色'),
        p.is_online && h('span','tag ok','在线'), p.is_gm && h('span','tag accent','GM')),
      h('div','player-meta',h('span',null,p.username),copy || h('span',null,'待进图'))),
    h('div','recent-activity',
      p.level ? 'Lv.' + p.level + ' / W' + (p.world_level ?? 0) : '—',
      h('span','muted-note',fmtPlayerActivity(p))),
    h('div','row-actions',
      link('rewards','ghost-btn xs',{tab:'mail', recipient:p.username},'发信'),
      link('players','ghost-btn xs',{tab:'directory', query:p.username},'管理')));
}

export function playersView(link) {
  const list = h('ul','recent-players');
  const empty = h('p','panel-body muted-note','暂无玩家记录');
  const node = h('section','panel players-panel',
    h('div','panel-head', h('h2',null,'近期活跃角色'),
      link('players','ghost-btn xs',{tab:'directory'},'全部玩家 →')),
    list, empty);
  let previous = [];
  let deferred;
  function update({recent_players:players}) {
    const rows = players || [];
    const keys = rows.map(p => JSON.stringify([p.username,p.uid,p.nickname,p.is_online,p.is_gm,p.level,p.world_level,p.last_active_time]));
    if (previous.length === keys.length && previous.every((key,i)=>key === keys[i])) {
      deferred = null;
      return;
    }
    // Re-sorting under a focused row could retarget an operator's next action.
    if (list.contains(document.activeElement)) {
      deferred = rows;
      return;
    }
    deferred = null;
    rows.forEach((p,i) => {
      if (previous[i] === keys[i]) return;
      const row = playerRow(p,link);
      if (list.children[i]) list.children[i].replaceWith(row);
      else list.append(row);
    });
    while (list.children.length > rows.length) list.lastElementChild.remove();
    empty.hidden = rows.length > 0;
    previous = keys;
  }
  list.addEventListener('focusout', () => queueMicrotask(() => {
    if (deferred && node.isConnected) update({recent_players:deferred});
  }));
  return {node, update};
}
