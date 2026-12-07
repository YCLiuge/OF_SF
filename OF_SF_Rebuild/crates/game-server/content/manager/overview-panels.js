import { h, fmtNum, fmtBytes, fmtDuration, fmtPlayerActivity, copyText, LIFECYCLE_LABELS } from './api.js';

export function runtimeView(t) {
  const {status:st={},capacity:cap={},runtime:rt={},counts:cnt={}}=t;
  const lifeText = LIFECYCLE_LABELS[st.lifecycle] || st.lifecycle || '未知';
  const lifeTone = st.lifecycle === 'running' ? 'ok' : ['stopping', 'busy'].includes(st.lifecycle) ? 'warn' : 'danger';
  const usedNum = typeof cap.used === 'number' ? cap.used : (cnt.online_characters || 0);
  const limitNum = cap.limit || 1;
  const meter = h('progress', { class: 'cap-meter', max: String(limitNum), value: String(Math.min(usedNum, limitNum)) });

  return h('div', 'runtime-strip',
    h('div', 'runtime-items',
      h('span', 'rt-item', h('span', `tag ${lifeTone}`, `● ${lifeText}`)),
      rt.pid && h('span', 'rt-item mono', h('span', null, 'PID'), String(rt.pid)),
      rt.uptime_seconds !== undefined && h('span', 'rt-item mono', h('span', null, '运行时长'), fmtDuration(rt.uptime_seconds)),
      h('span', 'rt-sep'),
      rt.registration && h('span', 'rt-item', h('span', null, '账号注册'), h('span', rt.registration === 'open' ? 'tag ok' : 'tag', rt.registration === 'open' ? '开放' : '关闭')),
      rt.http_port && rt.game_port && h('span', 'rt-item mono', h('span', null, '端口'), `HTTP :${rt.http_port} · TCP :${rt.game_port}`),
      h('span', 'rt-item mono', h('span', null, '主服'), `Rust · ${rt.worker_threads ?? '—'} 工作线程`),
      h('span', 'rt-item mono', h('span', null, '数据库'), `PostgreSQL ${t.database?.version ?? '—'} · 连接池上限 ${t.persistence?.game_pool_limit ?? '—'}`)
    ),
    h('div', 'cap-bar-wrap',
      meter,
      h('span', 'mono', `${cap.used ?? '—'} / ${cap.limit ?? '—'} 连接`)
    )
  );
}

export function worldView(world, navButton) {
  const pools = world.enabled_pools || [];
  const featuredPools = pools.filter(p => p.actor);
  const plaza = world.plaza;

  return h('section', 'panel',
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
        navButton('world', 'ghost-btn xs', { tab: 'plaza' }, '配置舞台')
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
        navButton('gacha', 'ghost-btn xs', {}, '卡池工作台')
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
          navButton('events', 'ghost-btn xs', {}, '活动排期'),
          navButton('world', 'ghost-btn xs', { tab: 'blessings' }, '祈愿树')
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
        navButton('notices', 'ghost-btn xs', {}, '公告与版本')
      )
    )
  );
}

export function playersView(players, navButton) {
  return h('section', 'panel',
    h('div', 'panel-head',
      h('h2', null, '近期活跃角色'),
      navButton('players', 'ghost-btn xs', {}, '全部玩家名录 →')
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
                  h('td', 'mono', p.level ? `Lv.${p.level} / W${p.world_level ?? 0}` : '—'),
                  h('td', 'mono muted-note', fmtPlayerActivity(p)),
                  h('td', null,
                    h('div', 'row-actions',
                      navButton('rewards', 'ghost-btn xs', { tab: 'mail', recipient: p.username }, '发信'),
                      navButton('players', 'ghost-btn xs', { query: p.username }, '管理')
                    )
                  )
                )
              )
            )
          )
        )
  );
}

export function metricValues(next) {
  const {status:s={},counts:c={},capacity:k={},database:db={},world:w={}} = next;
  const ratios = s.accounts && s.characters != null ? Math.round(s.characters*100/s.accounts)+'%' : '—';
  const bytes = db.total_bytes ?? next.storage?.total_bytes;
  return [
    [`${fmtNum(s.accounts)} / ${fmtNum(s.characters)}`,`建角转化率 ${ratios}`],
    [`${k.used ?? '—'} / ${k.limit ?? '—'}`,`当前在线角色 ${fmtNum(c.online ?? c.online_characters)} 人`],
    [bytes == null ? '—' : fmtBytes(bytes),`游戏库 · 当前锁等待 ${db.lock_waiters ?? '—'}`],
    [`${fmtNum(c.mail_batches)} / ${fmtNum(c.active_codes)}`,`累计招募记录 ${fmtNum(c.gacha_draws)} 次`],
    [fmtNum(c.pending_reports),`已结案 ${fmtNum(c.resolved_reports)} · 照片 ${fmtNum(c.photos)} 张`],
    [`${fmtNum(c.active_notices)} / ${fmtNum(c.gm_grants)}`,w.release ? `托管客户端 v${w.release.version}` : '暂未托管客户端更新包'],
  ];
}
