import { api, state, h, svgIcon, fmtNum, fmtBytes, fmtDuration, fmtShortDate, copyText, notify, LIFECYCLE_LABELS } from './api.js';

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

  function clearPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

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
    if (state.operations['realm.telemetry']) {
      tel = await api('realm.telemetry');
    } else {
      const [st, cap] = await Promise.all([
        api('realm.status'),
        state.operations['capacity.get'] ? api('capacity.get') : Promise.resolve({ limit: 96, used: null }),
      ]);
      tel = {
        status: st, capacity: cap,
        runtime: { registration: 'open', bind: '127.0.0.1', http_port: 18881, game_port: 11033, read_workers: 0, send_mode: 'shared' },
        storage: { game_bytes: 0, wal_bytes: 0, identity_bytes: 0, total_bytes: 0 },
        counts: { pending_reports: 0, photos: 0, active_notices: 0, mail_batches: 0, active_codes: 0, gm_grants: 0, gacha_draws: 0, online_characters: 0 },
        world: { enabled_pools: [], configured_pools: 0, events: { total: 0, enabled: 0 }, blessings: { total: 0, enabled: 0 }, plaza: null, release: null, recent_notices: [] },
        recent_players: [],
      };
    }
  } catch (err) {
    host.replaceChildren(h('div', 'alert-banner danger', '读取总览失败：' + err.message));
    return;
  }

  if (!host.isConnected) return;
  state.telemetry = tel;
  ctx.syncTopTelemetry(tel);

  const st = tel.status || {};
  const cap = tel.capacity || {};
  const rt = tel.runtime || {};
  const store = tel.storage || {};
  const cnt = tel.counts || {};
  const world = tel.world || {};
  const lifeText = LIFECYCLE_LABELS[st.lifecycle] || st.lifecycle || '未知';
  const lifeTone = st.lifecycle === 'running' ? 'ok' : ['stopping', 'busy'].includes(st.lifecycle) ? 'warn' : 'danger';

  /* Inline Capacity Editor with Synchronized Slider + Number Input */
  const capEditor = h('form', 'cap-editor');
  capEditor.hidden = true;
  const initCap = String(cap.limit ?? 96);
  const capInput = h('input', {
    type: 'number', min: '1', max: '4096', step: '1', required: true,
    value: initCap, 'aria-label': '最大同时连接数',
  });
  const capRange = h('input', {
    type: 'range', min: '1', max: '4096', step: '1',
    value: initCap, 'aria-label': '拖动调节最大同时连接数',
  });
  capInput.addEventListener('input', () => {
    const v = Number(capInput.value);
    if (v >= 1 && v <= 4096) capRange.value = String(v);
  });
  capRange.addEventListener('input', () => {
    capInput.value = capRange.value;
  });

  const capSaveBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '应用上限');
  const capCancelBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { capEditor.hidden = true; } }, '收起');
  const presetWrap = h('div', 'qty-presets',
    ...[96, 512, 1024, 2048, 4096].map(n =>
      h('button', {
        type: 'button', class: 'ghost-btn xs mono',
        onClick: () => { capInput.value = String(n); capRange.value = String(n); },
      }, String(n))
    )
  );
  capEditor.append(
    h('strong', null, '并发连接容量调节（1–4096，在线热更新）：'),
    capRange,
    capInput,
    presetWrap,
    capSaveBtn,
    capCancelBtn
  );
  capEditor.onsubmit = async e => {
    e.preventDefault();
    const limit = Number(capInput.value);
    if (!Number.isInteger(limit) || limit < 1 || limit > 4096) {
      notify('请输入 1 至 4096 之间的整数');
      return;
    }
    capSaveBtn.disabled = true;
    clearPoll();
    try {
      await api('capacity.set', { limit });
      notify(`连接上限已更新为 ${limit}`);
      await renderOverview(host, ctx);
    } catch (err) {
      notify(err.message);
      capSaveBtn.disabled = false;
    }
  };

  /* Auto-poll scheduler */
  function schedulePoll() {
    clearPoll();
    if (!pollSec || !host.isConnected) return;
    pollTimer = setTimeout(() => {
      if (!host.isConnected) return;
      if (!capEditor.hidden || document.hidden) {
        schedulePoll();
        return;
      }
      renderOverview(host, ctx);
    }, pollSec * 1000);
  }

  const pollBtn = h('button', {
    type: 'button',
    class: pollSec ? 'accent-btn sm mono' : 'ghost-btn sm',
    onClick: () => {
      const next = POLL_STEPS[(POLL_STEPS.indexOf(pollSec) + 1) % POLL_STEPS.length];
      pollSec = next;
      try { sessionStorage.setItem(POLL_KEY, String(next)); } catch {}
      pollBtn.className = next ? 'accent-btn sm mono' : 'ghost-btn sm';
      pollBtn.textContent = next ? `自动刷新 ${next}s` : '自动刷新：关';
      schedulePoll();
    },
  }, pollSec ? `自动刷新 ${pollSec}s` : '自动刷新：关');

  /* Header */
  const header = h('div', 'wb-header',
    h('div', null,
      h('h1', 'wb-title', '运行总览'),
      h('p', 'wb-sub', `实例目录：${st.state || '—'} · 采样于 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`)
    ),
    h('div', 'wb-actions',
      pollBtn,
      state.operations['capacity.set'] && h('button', {
        type: 'button', class: 'ghost-btn sm',
        onClick: () => { capEditor.hidden = !capEditor.hidden; if (!capEditor.hidden) capInput.focus(); },
      }, '调整连接上限'),
      h('button', { type: 'button', class: 'solid-btn sm', onClick: () => { clearPoll(); renderOverview(host, ctx); } }, '立即刷新')
    )
  );

  /* Runtime Strip */
  const usedNum = typeof cap.used === 'number' ? cap.used : (cnt.online_characters || 0);
  const limitNum = cap.limit || 1;
  const meter = h('progress', { class: 'cap-meter', max: String(limitNum), value: String(Math.min(usedNum, limitNum)) });

  const runtimeStrip = h('div', 'runtime-strip',
    h('div', 'runtime-items',
      h('span', 'rt-item', h('span', `tag ${lifeTone}`, `● ${lifeText}`)),
      rt.pid && h('span', 'rt-item mono', h('span', null, 'PID'), String(rt.pid)),
      rt.uptime_seconds !== undefined && h('span', 'rt-item mono', h('span', null, '运行时长'), fmtDuration(rt.uptime_seconds)),
      h('span', 'rt-sep'),
      h('span', 'rt-item', h('span', null, '账号注册'), h('span', rt.registration === 'open' ? 'tag ok' : 'tag', rt.registration === 'open' ? '开放' : '关闭')),
      h('span', 'rt-item mono', h('span', null, '端口'), `HTTP :${rt.http_port || 18881} · TCP :${rt.game_port || 11033}`),
      h('span', 'rt-item mono', h('span', null, '并发管线'),
        `读W=${rt.read_workers ?? 0}/R=${rt.wal_readers ?? 4} · 发送 ${rt.send_mode || 'shared'}${rt.send_shards ? '×' + rt.send_shards : ''}`),
      rt.db_cache_mib && h('span', 'rt-item mono', h('span', null, '缓存/同步'), `${rt.db_cache_mib}MiB · ${rt.db_sync || 'FULL'}`),
      rt.python && h('span', 'rt-item mono', h('span', null, '引擎'), `Py ${rt.python} · SQLite ${rt.sqlite}`)
    ),
    h('div', 'cap-bar-wrap',
      meter,
      h('span', 'mono', `${cap.used ?? 0} / ${cap.limit ?? '—'} 连接`)
    )
  );

  /* 6 Multi-Color Frosted KPI Cards */
  const ratio = st.accounts ? Math.round(((st.characters || 0) / st.accounts) * 100) + '%' : '—';
  const kpiStrip = h('section', 'kpi-strip',
    h('div', { class: 'kpi-cell tone-pink interactive', onClick: () => { clearPoll(); ctx.go('players'); } },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.users, 15)),
        h('span', 'kpi-arrow', '名录 →')
      ),
      h('span', 'kpi-label', '注册账号 / 角色'),
      h('b', 'kpi-val', `${fmtNum(st.accounts)} / ${fmtNum(st.characters)}`),
      h('span', 'kpi-sub', `建角转化率 ${ratio}`)
    ),
    h('div', { class: 'kpi-cell tone-blue interactive', onClick: () => { capEditor.hidden = !capEditor.hidden; if (!capEditor.hidden) capInput.focus(); } },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.net, 15)),
        h('span', 'kpi-arrow', '调节 ▾')
      ),
      h('span', 'kpi-label', '实时连接水位'),
      h('b', 'kpi-val', `${cap.used ?? 0} / ${cap.limit ?? '—'}`),
      h('span', 'kpi-sub', `当前在线角色 ${fmtNum(cnt.online_characters)} 人`)
    ),
    h('div', { class: 'kpi-cell tone-mint interactive', onClick: () => { clearPoll(); ctx.go('settings'); } },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.db, 15)),
        h('span', 'kpi-arrow', '维护 →')
      ),
      h('span', 'kpi-label', '存储引擎体积'),
      h('b', 'kpi-val', fmtBytes(store.total_bytes)),
      h('span', 'kpi-sub mono', `主库 ${fmtBytes(store.game_bytes)} · WAL ${fmtBytes(store.wal_bytes)}`)
    ),
    h('div', { class: 'kpi-cell tone-amber interactive', onClick: () => { clearPoll(); ctx.go('rewards'); } },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.mail, 15)),
        h('span', 'kpi-arrow', '发奖 →')
      ),
      h('span', 'kpi-label', '邮件批次 / 有效码'),
      h('b', 'kpi-val', `${fmtNum(cnt.mail_batches)} / ${fmtNum(cnt.active_codes)}`),
      h('span', 'kpi-sub', `累计招募记录 ${fmtNum(cnt.gacha_draws)} 次`)
    ),
    h('div', { class: 'kpi-cell tone-rose interactive', onClick: () => { clearPoll(); ctx.go('moderation'); } },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.shield, 15)),
        cnt.pending_reports > 0 ? h('span', 'tag warn', '待审') : h('span', 'kpi-arrow', '巡检 →')
      ),
      h('span', 'kpi-label', '社区待审举报'),
      h('b', 'kpi-val', fmtNum(cnt.pending_reports)),
      h('span', 'kpi-sub', `已结案 ${fmtNum(cnt.resolved_reports)} · 照片 ${fmtNum(cnt.photos)} 张`)
    ),
    h('div', { class: 'kpi-cell tone-violet interactive', onClick: () => { clearPoll(); ctx.go('notices'); } },
      h('div', 'kpi-top',
        h('span', 'kpi-ico', svgIcon(KPI_ICONS.megaphone, 15)),
        h('span', 'kpi-arrow', '发布 →')
      ),
      h('span', 'kpi-label', '在线公告 / GM'),
      h('b', 'kpi-val', `${fmtNum(cnt.active_notices)} / ${fmtNum(cnt.gm_grants)}`),
      h('span', 'kpi-sub', world.release ? `托管客户端 v${world.release.version}` : '暂未托管客户端更新包')
    )
  );

  /* Quick Operational Shortcuts Strip */
  const quickBar = h('div', 'quick-actions-bar',
    h('span', 'quick-actions-label', '快捷工作流：'),
    h('button', { type: 'button', class: 'quick-chip', onClick: () => { clearPoll(); ctx.go('rewards', { tab: 'mail' }); } },
      h('span', 'quick-chip-dot dot-pink'), '撰写全服邮件'),
    h('button', { type: 'button', class: 'quick-chip', onClick: () => { clearPoll(); ctx.go('rewards', { tab: 'codes' }); } },
      h('span', 'quick-chip-dot dot-amber'), '签发兑换码'),
    h('button', { type: 'button', class: 'quick-chip', onClick: () => { clearPoll(); ctx.go('gacha'); } },
      h('span', 'quick-chip-dot dot-violet'), '招募卡池排期'),
    h('button', { type: 'button', class: 'quick-chip', onClick: () => { clearPoll(); ctx.go('world', { tab: 'plaza' }); } },
      h('span', 'quick-chip-dot dot-blue'), '切换海上舞台'),
    h('button', { type: 'button', class: 'quick-chip', onClick: () => { clearPoll(); ctx.go('notices'); } },
      h('span', 'quick-chip-dot dot-mint'), '发布系统公告'),
    h('button', { type: 'button', class: 'quick-chip', onClick: () => { clearPoll(); ctx.go('players', { tab: 'gm' }); } },
      h('span', 'quick-chip-dot dot-rose'), 'GM 权限与审计')
  );

  /* Left Panel: World & Schedule Snapshot */
  const pools = world.enabled_pools || [];
  const featuredPools = pools.filter(p => p.actor);
  const plaza = world.plaza;

  const worldPanel = h('section', 'panel',
    h('div', 'panel-head',
      h('h2', null, '世界排期与活动态势'),
      h('span', 'tag blue mono', 'UTC+8 北京时间')
    ),
    h('div', 'world-rows',
      h('div', 'world-row',
        h('div', 'world-row-main',
          h('div', 'world-row-title', '罗塔广场海上舞台', plaza ? h('span', 'tag pink', '自定义排期') : h('span', 'tag', '原表默认')),
          h('p', 'world-row-desc', plaza
            ? `${plaza.theme_name} · 街机：${plaza.arcade_name} · 开放入口 ${plaza.activities_count} 项（${plaza.opens_at} 至 ${plaza.closes_at}）`
            : '当前未设置舞台覆盖，按客户端内置时间表自动轮换。')
        ),
        h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { clearPoll(); ctx.go('world', { tab: 'plaza' }); } }, '配置舞台')
      ),
      h('div', 'world-row',
        h('div', 'world-row-main',
          h('div', 'world-row-title', '招募卡池开放态势', h('span', 'tag ok mono', `${pools.length} 期开启`)),
          h('p', 'world-row-desc', `区服配置表共含 ${world.configured_pools || pools.length} 期卡池，其中限定/UP 角色池 ${featuredPools.length} 期。`),
          pools.length > 0 && h('div', 'pill-cloud',
            ...pools.slice(0, 8).map(p => h('span', p.actor ? 'tag violet' : 'tag', p.actor ? `${p.name} (${p.actor})` : p.name)),
            pools.length > 8 && h('span', 'tag mono', `+${pools.length - 8} 期`)
          )
        ),
        h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { clearPoll(); ctx.go('gacha'); } }, '卡池工作台')
      ),
      h('div', 'world-row',
        h('div', 'world-row-main',
          h('div', 'world-row-title', '原生活动与祈愿树覆盖',
            (world.events?.total || 0) + (world.blessings?.total || 0) > 0
              ? h('span', 'tag amber mono', `${(world.events?.total || 0) + (world.blessings?.total || 0)} 项自定义`)
              : h('span', 'tag', '全部原表')
          ),
          h('p', 'world-row-desc',
            `原生活动：已自定义 ${world.events?.total || 0} 期（开启 ${world.events?.enabled || 0} / 停用 ${world.events?.disabled || 0}） · 祈愿树：已自定义 ${world.blessings?.total || 0} 期（开启 ${world.blessings?.enabled || 0}）`
          )
        ),
        h('div', 'row-actions',
          h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { clearPoll(); ctx.go('events'); } }, '活动排期'),
          h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { clearPoll(); ctx.go('world', { tab: 'blessings' }); } }, '祈愿树')
        )
      ),
      h('div', 'world-row',
        h('div', 'world-row-main',
          h('div', 'world-row-title', '公告牌与版本热更',
            world.release ? h('span', 'tag ok mono', `v${world.release.version}`) : h('span', 'tag', '无托管包')
          ),
          h('p', 'world-row-desc',
            world.recent_notices?.length
              ? '最新公告：' + world.recent_notices.map(n => `「${n.title}」`).join(' · ')
              : '当前尚无在线公告，可随时发布图文通知。'
          )
        ),
        h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { clearPoll(); ctx.go('notices'); } }, '公告与版本')
      )
    )
  );

  /* Right Panel: Recent Active Players with Direct Mail & Copy UID */
  const players = tel.recent_players || [];
  const playersPanel = h('section', 'panel',
    h('div', 'panel-head',
      h('h2', null, '近期活跃角色'),
      h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { clearPoll(); ctx.go('players'); } }, '全部玩家名录 →')
    ),
    players.length === 0
      ? h('div', 'panel-body', h('p', 'muted-note', '暂无注册玩家记录。'))
      : h('div', 'table-wrap',
          h('table', 'data-table',
            h('thead', null,
              h('tr', null,
                h('th', null, '角色 / UID'),
                h('th', null, '登录账号'),
                h('th', null, '等级'),
                h('th', null, '最后活跃'),
                h('th', null, '')
              )
            ),
            h('tbody', null,
              ...players.map(p =>
                h('tr', null,
                  h('td', null,
                    h('div', ' preset-chips',
                      h('strong', null, p.nickname || '未建角色'),
                      p.is_online && h('span', 'tag ok', '在线'),
                      p.is_gm && h('span', 'tag pink', 'GM')
                    ),
                    p.uid
                      ? h('button', {
                          type: 'button', class: 'ghost-btn xs mono',
                          title: '点击复制 UID',
                          onClick: () => copyText(p.uid, `已复制 UID ${p.uid}`),
                        }, `UID ${p.uid}`)
                      : h('small', 'mono muted-note', '待进图')
                  ),
                  h('td', 'mono', p.username),
                  h('td', 'mono', p.level ? `Lv.${p.level} / W${p.world_level ?? 1}` : '—'),
                  h('td', 'mono muted-note', fmtShortDate(p.last_login_time)),
                  h('td', null,
                    h('div', 'row-actions',
                      h('button', {
                        type: 'button', class: 'ghost-btn xs',
                        onClick: () => { clearPoll(); ctx.go('rewards', { tab: 'mail', recipient: p.username }); },
                      }, '发信'),
                      h('button', {
                        type: 'button', class: 'ghost-btn xs',
                        onClick: () => { clearPoll(); ctx.go('players', { query: p.username }); },
                      }, '管理')
                    )
                  )
                )
              )
            )
          )
        )
  );

  host.replaceChildren(header, capEditor, runtimeStrip, kpiStrip, quickBar, h('div', 'grid-2', worldPanel, playersPanel));
  schedulePoll();
}
