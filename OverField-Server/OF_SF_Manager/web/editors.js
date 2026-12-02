import { api, state, h, fmtNum, beijingOffsetWindow, copyText, notify } from './api.js';

export const EVENT_KINDS = {
  daily: '日常', sign_in: '签到', activity_gift: '活动礼包', battle_pass: '通行证', newcomer: '新人',
  photo_show: '摄影比赛', turntable: '扭蛋机', sandbag: '暴打沙袋', anniversary_wish: '周年许愿',
  recall: '好友召回', invite: '邀请活动', koi: '罗塔锦鲤', event_dialogue: '活动剧情', sakura_fireworks: '樱花烟花',
};

export const RULE_LABELS = {
  public_min: '公共频道起点', public_max: '公共频道终点',
  world_min: '世界聊天分区起点', world_max: '世界聊天分区终点',
  uid_start: '新角色起始 UID', game_connections: '同时连接上限',
  home_furniture_limit: '主人家园家具件数上限（0 不限）',
  visitor_furniture_limit: '访客家具摆放上限',
  public_furniture_scope: '公共频道家具额度范围',
  public_furniture_limit: '公共频道单人家具上限',
  mp_team_members: '多人队伍人数上限（2–16）',
  mp_team_limit: '全服队伍总数上限（0 不限）',
  mp_team_name_length: '队伍名称最长字数（1–20）',
  fishing_min_level: '新角色最低钓鱼等级（1–10）',
  starter_teachable_actions: '新角色可教学动作初始状态',
  enable_collapse_rooms: '坍缩房间玩法 (/collapse)',
  monster_gift_percent: '野外遭遇头顶礼盒概率 (%)',
  ordinary_ground_drop_percent: '普通灰物地面掉落概率 (%)',
  activity_fragment_percent: '野外掉落祈愿碎片概率 (%)',
  activity_fragment_quantity: '单次掉落碎片数（0 沿用原表）',
  dungeon_star_reward_id: '秘境三星首次备用奖励池',
};

function renderTierPreview(rewards, names = {}) {
  if (!rewards?.length) return null;
  return h('div', null,
    h('span', 'field-label', `原表奖励预览（共 ${rewards.length} 档）`),
    h('div', 'tier-list',
      ...rewards.map((r, idx) => {
        const items = r.items || r.a_activity_gift_reward_item || r.full_server_activity_reward_item || r.recall_activity_reward_item || [r];
        const tierName = r.day ? `第 ${r.day} 天` : r.level ? `Lv.${r.level}` : r.tier ? `第 ${r.tier} 档` : `#${idx + 1}`;
        const desc = items
          .filter(i => i.item_i_d || i.ticket)
          .map(i => `${names[i.item_i_d || i.ticket] || ('物品 ' + (i.item_i_d || i.ticket))} × ${fmtNum(i.item_num ?? i.count ?? 1)}`)
          .join('、');
        return h('div', 'tier-row', h('b', null, tierName), h('span', null, desc || '—'));
      })
    )
  );
}

/* Calendar Workbench shared by Events Studio & Blessing Trees */
export function editorFor(group, catalog, snapshotData, onDirty) {
  const isTree = group === 'blessings';
  const key = isTree ? 'trees' : 'events';
  const all = catalog[key] || [];
  const itemNames = catalog.item_names || {};
  const overrides = new Map((snapshotData[key] || []).map(r => [r.id, structuredClone(r)]));
  const byId = new Map(all.map(r => [r.id, r]));

  let selectedId = (snapshotData[key]?.[0]?.id && byId.has(snapshotData[key][0].id)) ? snapshotData[key][0].id : all[0]?.id;

  const searchInput = h('input', {
    type: 'search', class: 'grow',
    placeholder: isTree ? '搜索祈愿树名称、期号或日期…' : '搜索活动名称、玩法分类、编号或日期…',
    'aria-label': '搜索排期项目',
  });
  const kindFilter = !isTree
    ? h('select', { 'aria-label': '活动类型' },
        h('option', { value: '' }, '全部玩法类型'),
        ...[...new Set(all.map(r => r.kind).filter(Boolean))].map(k => h('option', { value: k }, EVENT_KINDS[k] || k))
      )
    : null;
  const scopeFilter = h('select', { 'aria-label': '状态筛选' },
    h('option', { value: 'all' }, '全部期次'),
    h('option', { value: 'override' }, '已自定义覆盖'),
    h('option', { value: 'on' }, '强制开启'),
    h('option', { value: 'off' }, '强制停用')
  );

  const summaryNote = h('span', 'muted-note mono');
  const stream = h('div', { class: 'item-stream', role: 'listbox', 'aria-label': isTree ? '祈愿树列表' : '活动列表' });
  const inspector = h('aside', 'panel inspector-sticky');

  const itemState = id => (!overrides.has(id) ? 'stock' : overrides.get(id).enabled ? 'on' : 'off');
  const dateSpan = r => `${(r.rotation_opens_at || r.opens_at)?.slice(0, 10) || '不限起'} → ${(r.rotation_closes_at || r.closes_at)?.slice(0, 10) || '不限止'}`;

  function renderInspector() {
    const spec = byId.get(selectedId);
    if (!spec) {
      inspector.replaceChildren(h('div', 'panel-body', h('p', 'muted-note', '从左侧列表选择一期进行配置。')));
      return;
    }
    const st = itemState(selectedId);
    const cur = overrides.get(selectedId);
    const kindLabel = isTree ? '祈愿树' : (EVENT_KINDS[spec.kind] || '活动');

    const seg = h('div', 'seg-tabs',
      ...[
        ['stock', '沿用原表日历'],
        ['on', '启用自定义'],
        ['off', '强制停用'],
      ].map(([val, label]) =>
        h('button', {
          type: 'button', class: 'seg-tab', 'aria-selected': String(st === val),
          dataset: { modeVal: val },
          onClick: () => {
            if (val === 'stock') overrides.delete(selectedId);
            else overrides.set(selectedId, { ...(cur || { id: selectedId, opens_at: null, closes_at: null }), enabled: val === 'on' });
            onDirty();
            drawList(false);
          },
        }, label)
      )
    );

    const body = h('div', 'panel-body',
      h('dl', 'kv-list',
        h('div', 'kv-row', h('dt', null, '期次编号 / 类型'), h('dd', 'mono', `#${spec.id} · ${kindLabel}`)),
        h('div', 'kv-row', h('dt', null, '国服原表时间'), h('dd', 'mono', `${spec.opens_at || '不限'} → ${spec.closes_at || '不限'}`)),
        spec.rotation && h('div', 'kv-row', h('dt', null, `第 ${spec.rotation} 轮复刻`),
          h('dd', 'mono', `${spec.rotation_opens_at} → ${spec.rotation_closes_at}`)),
        spec.nodes != null && h('div', 'kv-row', h('dt', null, '兑换节点数'), h('dd', 'mono', `${spec.nodes} 个节点`)),
        spec.currency_ids?.length > 0 && h('div', 'kv-row',
          h('dt', null, '消耗代币'),
          h('dd', null, spec.currency_ids.map(cid => itemNames[cid] || `#${cid}`).join('、'))
        )
      ),
      h('div', 'field', h('span', null, '区服排期策略'), seg)
    );

    if (cur && cur.enabled) {
      const openInput = h('input', {
        type: 'datetime-local', class: 'mono', step: '1',
        value: (cur.opens_at || '').replace(' ', 'T'),
        'aria-label': '自定义开始时间',
      });
      const closeInput = h('input', {
        type: 'datetime-local', class: 'mono', step: '1',
        value: (cur.closes_at || '').replace(' ', 'T'),
        'aria-label': '自定义结束时间',
      });
      const fmtVal = v => (v ? v.replace('T', ' ') + (v.length === 16 ? ':00' : '') : null);
      openInput.oninput = () => { cur.opens_at = fmtVal(openInput.value); onDirty(); };
      closeInput.oninput = () => { cur.closes_at = fmtVal(closeInput.value); onDirty(); };

      const applyPreset = days => {
        if (!days) {
          cur.opens_at = cur.closes_at = null;
          openInput.value = closeInput.value = '';
        } else {
          const [s, e] = beijingOffsetWindow(days);
          cur.opens_at = s; cur.closes_at = e;
          openInput.value = s.replace(' ', 'T');
          closeInput.value = e.replace(' ', 'T');
        }
        onDirty();
      };

      body.append(
        h('div', { class: 'field-grid', style: undefined },
          h('label', 'field', h('span', null, '自定义开始（留空沿用原表）'), openInput),
          h('label', 'field', h('span', null, '自定义结束（留空沿用原表）'), closeInput)
        ),
        h('div', 'preset-chips',
          h('span', 'muted-note', '快捷时段：'),
          ...[[7, '即日起 7 天'], [14, '即日起 14 天'], [30, '即日起 30 天'], [90, '即日起 90 天'], [0, '清空（沿用原表时间）']].map(([d, label]) =>
            h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => applyPreset(d) }, label)
          )
        )
      );

      if (!isTree && spec.kind === 'activity_gift') {
        const giftSelect = h('select', { 'aria-label': '礼包发放方式' },
          h('option', { value: 'stock' }, '沿用原表默认规则'),
          h('option', { value: 'true' }, '按登录天数逐档分阶段发放'),
          h('option', { value: 'false' }, '一次性开放全部档位')
        );
        giftSelect.value = cur.staged_gifts === undefined ? 'stock' : String(cur.staged_gifts);
        giftSelect.onchange = () => {
          if (giftSelect.value === 'stock') delete cur.staged_gifts;
          else cur.staged_gifts = giftSelect.value === 'true';
          onDirty();
        };
        body.append(h('label', 'field', h('span', null, '活动礼包解锁方式'), giftSelect));
      }
    }

    const preview = renderTierPreview(spec.rewards, itemNames);
    if (preview) body.append(preview);

    inspector.replaceChildren(
      h('div', 'panel-head',
        h('h2', null, spec.name),
        st === 'on' ? h('span', 'tag ok', '● 强制开启') : st === 'off' ? h('span', 'tag danger', '○ 强制停用') : h('span', 'tag', '原表排期')
      ),
      body
    );
  }

  function drawList(resetSelection = false) {
    const q = searchInput.value.trim().toLowerCase();
    const kf = kindFilter?.value || '';
    const sf = scopeFilter.value;
    const shown = all.filter(r => {
      if (kf && r.kind !== kf) return false;
      const st = itemState(r.id);
      if (sf === 'override' && !overrides.has(r.id)) return false;
      if ((sf === 'on' || sf === 'off') && st !== sf) return false;
      return [r.name, EVENT_KINDS[r.kind], dateSpan(r), r.id].filter(Boolean).join(' ').toLowerCase().includes(q);
    });

    summaryNote.textContent = `显示 ${shown.length} / ${all.length} 期 · 已自定义 ${overrides.size} 期`;
    if (resetSelection || !shown.some(r => r.id === selectedId)) {
      selectedId = shown[0]?.id;
    }

    stream.replaceChildren();
    if (!shown.length) {
      stream.append(h('div', 'panel-body', h('p', 'muted-note', '没有符合筛选条件的项目。')));
    }
    for (const r of shown) {
      const st = itemState(r.id);
      const rowBtn = h('button', {
        type: 'button', class: 'stream-row', role: 'option',
        dataset: { entryId: String(r.id) },
        'aria-selected': String(r.id === selectedId),
        onClick: () => {
          selectedId = r.id;
          for (const el of stream.querySelectorAll('.stream-row')) {
            el.setAttribute('aria-selected', String(Number(el.dataset.entryId) === selectedId));
          }
          renderInspector();
        },
      },
        h('div', 'stream-row-main',
          h('div', 'stream-row-title',
            h('span', null, r.name),
            h('span', 'mono muted-note', `#${r.id}`)
          ),
          h('div', 'stream-row-sub', `${isTree ? `${r.nodes || 0} 节点` : (EVENT_KINDS[r.kind] || '活动')} · ${dateSpan(r)}`)
        ),
        st === 'on' ? h('span', 'tag ok', '启用') : st === 'off' ? h('span', 'tag danger', '停用') : h('span', 'tag', '原表')
      );
      stream.append(rowBtn);
    }
    renderInspector();
  }

  searchInput.oninput = () => drawList(true);
  if (kindFilter) kindFilter.onchange = () => drawList(true);
  scopeFilter.onchange = () => drawList(true);

  const leftPanel = h('section', 'panel',
    h('div', 'panel-head',
      h('div', 'toolbar', searchInput, kindFilter, scopeFilter),
      summaryNote
    ),
    stream
  );

  drawList(false);
  return {
    host: h('div', 'grid-split', leftPanel, inspector),
    values: () => ({ [key]: [...overrides.values()] }),
    clearAll() { overrides.clear(); onDirty(); drawList(false); },
  };
}

export async function renderEventsStudio(host, ctx) {
  host.replaceChildren(h('div', 'wb-header', h('div', null, h('h1', 'wb-title', '活动排期工作台'), h('p', 'wb-sub', '正在加载活动目录与奖励表…'))));
  let catalog, snapshot;
  try {
    [catalog, snapshot] = await Promise.all([
      api('events.catalog'),
      api('events.get', undefined, { snapshot: true }),
    ]);
  } catch (err) {
    host.replaceChildren(h('div', 'alert-banner danger', err.message));
    return;
  }

  let dirty = false;
  const saveBtn = h('button', { type: 'button', class: 'solid-btn sm', disabled: true, onClick: save }, '保存活动排期');
  const resetAllBtn = h('button', {
    type: 'button', class: 'ghost-btn sm',
    onClick: () => {
      if (!window.confirm('清空所有自定义活动覆盖，全部恢复为游戏原表排期？（点击保存后生效）')) return;
      mode.value = 'calendar';
      studio.clearAll();
      changed();
    },
  }, '全部恢复原表');
  const reloadBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { ctx.setDirty(false); renderEventsStudio(host, ctx); } }, '重新读取');

  function changed() {
    dirty = true;
    saveBtn.disabled = false;
    ctx.setDirty(true, { save, discard: () => { ctx.setDirty(false); renderEventsStudio(host, ctx); } });
  }
  const mode = h('select', { 'aria-label': '活动开放方式', onChange: changed },
    h('option', { value: 'calendar' }, '原表与自定义排期'),
    h('option', { value: 'permanent' }, '活动、扭蛋与招募常驻'));
  mode.value = snapshot.data.mode || 'calendar';
  const studio = editorFor('events', catalog, snapshot.data, changed);

  async function save() {
    saveBtn.disabled = true;
    try {
      await api('events.set', { ...studio.values(), mode: mode.value }, { tag: snapshot.tag });
      ctx.setDirty(false);
      notify('活动排期配置已保存生效');
      await renderEventsStudio(host, ctx);
    } catch (err) {
      notify(err.message);
      saveBtn.disabled = !dirty;
    }
  }

  host.replaceChildren(
    h('div', 'wb-header',
      h('div', null,
        h('h1', 'wb-title', '活动排期工作台'),
        h('p', 'wb-sub', '统一管理签到、通行证、扭蛋、烟花大会等全部原生活动开关、自定义时段与奖励预览')
      ),
      h('div', 'wb-actions', mode, resetAllBtn, reloadBtn, saveBtn)
    ),
    h('p', 'wb-sub', '常驻模式开放本版本的活动、扭蛋和招募。通行证卡、投稿和共用场景每次使用一个活动档期。切回原表可恢复已保存的排期。'),
    studio.host
  );
}

export async function renderWorldDirector(host, ctx, opts = {}) {
  let activeTab = opts.tab || 'plaza';
  const header = h('div', 'wb-header');
  const body = h('div');
  host.replaceChildren(header, body);

  function switchTab(next) {
    if (activeTab === next) return;
    if (!ctx.confirmLeave()) return;
    ctx.setDirty(false);
    activeTab = next;
    loadActiveTab();
  }

  function buildTabs(actions = []) {
    return h('div', 'wb-actions',
      h('div', { class: 'seg-tabs', role: 'tablist' },
        h('button', { type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'plaza'), onClick: () => switchTab('plaza') }, '海上舞台导演台 (58 套)'),
        h('button', { type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'blessings'), onClick: () => switchTab('blessings') }, '祈愿树排期 (63 期)'),
        h('button', { type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'fireworks'), onClick: () => switchTab('fireworks') }, '广场烟花')
      ),
      ...actions
    );
  }

  async function loadPlaza() {
    header.replaceChildren(
      h('div', null, h('h1', 'wb-title', '舞台与祈愿树'), h('p', 'wb-sub', '配置罗塔广场海上舞台主题、街机与活动入口矩阵')),
      buildTabs()
    );
    body.replaceChildren(h('p', 'muted-note', '正在读取海上舞台目录与排期…'));
    let catalog, snapshot;
    try {
      [catalog, snapshot] = await Promise.all([
        api('plaza.catalog'),
        api('plaza.get', undefined, { snapshot: true }),
      ]);
    } catch (err) {
      body.replaceChildren(h('div', 'alert-banner danger', err.message));
      return;
    }

    let custom = Object.hasOwn(snapshot.data || {}, 'theme');
    const draft = structuredClone(snapshot.data || {});
    let dirty = false;

    const saveBtn = h('button', { type: 'button', class: 'solid-btn sm', disabled: true, onClick: save }, '保存舞台排期');
    const reloadBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { ctx.setDirty(false); loadPlaza(); } }, '重新读取');

    function mark() {
      dirty = true;
      saveBtn.disabled = false;
      ctx.setDirty(true, { save, discard: () => { ctx.setDirty(false); loadPlaza(); } });
    }

    async function save() {
      saveBtn.disabled = true;
      try {
        if (custom && (!draft.opens_at || !draft.closes_at)) {
          throw Error('自定义舞台须填写完整的开始与结束时间。');
        }
        await api('plaza.set', custom ? draft : {}, { tag: snapshot.tag });
        ctx.setDirty(false);
        notify('罗塔广场海上舞台配置已保存');
        await loadPlaza();
      } catch (err) {
        notify(err.message);
        saveBtn.disabled = !dirty;
      }
    }

    header.replaceChildren(
      h('div', null, h('h1', 'wb-title', '舞台与祈愿树'), h('p', 'wb-sub', '配置罗塔广场海上舞台主题、季节街机与活动入口矩阵（切换舞台后玩家重开客户端生效）')),
      buildTabs([reloadBtn, saveBtn])
    );

    const detailHost = h('div');
    const modeBar = h('div', 'panel',
      h('div', 'panel-head',
        h('div', null,
          h('h2', null, '罗塔广场舞台模式'),
          h('span', 'muted-note', '可沿用原表自动日历，或指定任意一期主题舞台与活动入口组合')
        ),
        h('div', 'seg-tabs',
          h('button', {
            type: 'button', class: 'seg-tab', 'aria-selected': String(!custom),
            onClick: () => { if (custom) { custom = false; mark(); renderPlazaBody(); } },
          }, '自动循环排期'),
          h('button', {
            type: 'button', class: 'seg-tab', 'aria-selected': String(custom),
            onClick: () => { if (!custom) { custom = true; mark(); renderPlazaBody(); } },
          }, '自定义海上舞台')
        )
      ),
      detailHost
    );

    function renderPlazaBody() {
      for (const b of modeBar.querySelectorAll('.panel-head .seg-tab')) {
        b.setAttribute('aria-selected', String((b.textContent.includes('自定义')) === custom));
      }
      if (!custom) {
        detailHost.replaceChildren(h('div', 'panel-body', h('p', 'muted-note', '按原表安排舞台，末期结束后回到第一期。')));
        return;
      }
      draft.theme ??= catalog.themes[0]?.id || 1;
      draft.arcade ??= 0;
      draft.activities ??= [];
      if (!draft.opens_at || !draft.closes_at) {
        const [s, e] = beijingOffsetWindow(14);
        draft.opens_at ||= s;
        draft.closes_at ||= e;
      }

      const themeSelect = h('select', { 'aria-label': '舞台外观主题' },
        ...catalog.themes.map(t => h('option', { value: String(t.id) }, `${t.name} (#${t.id})`))
      );
      themeSelect.value = String(draft.theme);
      themeSelect.onchange = () => { draft.theme = Number(themeSelect.value); mark(); };

      const arcadeSelect = h('select', { 'aria-label': '季节街机' },
        h('option', { value: '0' }, '关闭季节街机'),
        ...catalog.arcades.map(a => h('option', { value: String(a.id) }, `${a.name} (#${a.id})`))
      );
      arcadeSelect.value = String(draft.arcade || 0);
      arcadeSelect.onchange = () => { draft.arcade = Number(arcadeSelect.value); mark(); };

      const openInput = h('input', { type: 'datetime-local', class: 'mono', step: '1', required: true, value: draft.opens_at.replace(' ', 'T') });
      const closeInput = h('input', { type: 'datetime-local', class: 'mono', step: '1', required: true, value: draft.closes_at.replace(' ', 'T') });
      const toTs = v => (v ? v.replace('T', ' ') + (v.length === 16 ? ':00' : '') : '');
      openInput.oninput = () => { draft.opens_at = toTs(openInput.value); mark(); };
      closeInput.oninput = () => { draft.closes_at = toTs(closeInput.value); mark(); };

      const conflictBanner = h('div');
      const entranceSearch = h('input', { type: 'search', class: 'grow', placeholder: '搜索广场活动入口名称或编号…' });
      const selectedCount = h('span', 'tag accent mono');
      const matrix = h('div', 'entrance-matrix');
      const actById = new Map(catalog.activities.map(a => [a.id, a]));

      function checkConflicts() {
        selectedCount.textContent = `已勾选 ${draft.activities.length} 项`;
        const chosen = draft.activities.map(id => actById.get(id)).filter(Boolean);
        const warnings = [];
        if (chosen.filter(a => a.kind === 'battle_pass').length > 1) warnings.push('同一舞台排期只能选择 1 期通行证');
        if (chosen.filter(a => a.kind === 'photo_show').length > 1) warnings.push('同一舞台排期只能安排 1 场摄影比赛');
        if (chosen.filter(a => (a.name || '').includes('幽冥庭院')).length > 1) warnings.push('幽冥庭院首期与复刻共用剧情，请仅选其一');
        conflictBanner.replaceChildren(
          ...(warnings.length ? [h('div', 'alert-banner warn', '排期冲突提示：' + warnings.join('；') + '。')] : [])
        );
      }

      function drawMatrix() {
        const q = entranceSearch.value.trim().toLowerCase();
        const list = catalog.activities.filter(a => `${a.name} ${a.id} ${a.opens_at || ''}`.toLowerCase().includes(q));
        matrix.replaceChildren(
          ...(list.length
            ? list.map(a => {
                const cb = h('input', {
                  type: 'checkbox', value: String(a.id),
                  checked: draft.activities.includes(a.id),
                });
                cb.onchange = () => {
                  draft.activities = cb.checked
                    ? [...new Set([...draft.activities, a.id])]
                    : draft.activities.filter(x => x !== a.id);
                  checkConflicts();
                  mark();
                };
                return h('label', 'entrance-item',
                  cb,
                  h('span', null,
                    h('strong', null, a.name),
                    h('small', 'mono muted-note', ` #${a.id}${a.opens_at ? ' · ' + a.opens_at.slice(0, 10) : ''}`)
                  )
                );
              })
            : [h('p', 'muted-note', '未找到匹配的活动入口。')])
        );
        checkConflicts();
      }

      entranceSearch.oninput = drawMatrix;
      drawMatrix();

      detailHost.replaceChildren(
        h('div', 'panel-body',
          h('div', 'field-grid',
            h('label', 'field', h('span', null, '海上舞台外观主题'), themeSelect),
            h('label', 'field', h('span', null, '广场季节街机'), arcadeSelect),
            h('label', 'field', h('span', null, '开放开始（北京时间）*'), openInput),
            h('label', 'field', h('span', null, '开放结束（北京时间）*'), closeInput)
          ),
          h('div', 'preset-chips',
            h('span', 'muted-note', '快捷排期：'),
            ...[[7, '+7天'], [14, '+14天'], [30, '+30天'], [60, '+60天']].map(([d, label]) =>
              h('button', {
                type: 'button', class: 'ghost-btn xs',
                onClick: () => {
                  const [s, e] = beijingOffsetWindow(d);
                  draft.opens_at = s; draft.closes_at = e;
                  openInput.value = s.replace(' ', 'T');
                  closeInput.value = e.replace(' ', 'T');
                  mark();
                },
              }, label)
            )
          ),
          h('div', { style: undefined },
            h('div', 'toolbar',
              h('span', 'field-label', '广场活动入口勾选'),
              selectedCount,
              entranceSearch,
              draft.activities.length > 0 && h('button', {
                type: 'button', class: 'ghost-btn xs',
                onClick: () => { draft.activities = []; drawMatrix(); mark(); },
              }, '清空已选')
            ),
            conflictBanner,
            matrix
          )
        )
      );
    }

    renderPlazaBody();
    body.replaceChildren(modeBar);
  }

  async function loadBlessings() {
    header.replaceChildren(
      h('div', null, h('h1', 'wb-title', '舞台与祈愿树'), h('p', 'wb-sub', '正在加载 63 期祈愿树目录…')),
      buildTabs()
    );
    body.replaceChildren(h('p', 'muted-note', '正在读取祈愿树配置…'));
    let catalog, snapshot;
    try {
      [catalog, snapshot] = await Promise.all([
        api('blessings.catalog'),
        api('blessings.get', undefined, { snapshot: true }),
      ]);
    } catch (err) {
      body.replaceChildren(h('div', 'alert-banner danger', err.message));
      return;
    }

    let dirty = false;
    const saveBtn = h('button', { type: 'button', class: 'solid-btn sm', disabled: true, onClick: save }, '保存祈愿树排期');
    const clearBtn = h('button', {
      type: 'button', class: 'ghost-btn sm',
      onClick: () => { if (window.confirm('恢复全部祈愿树为原表排期？（点击保存后生效）')) studio.clearAll(); },
    }, '全部恢复原表');
    const reloadBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { ctx.setDirty(false); loadBlessings(); } }, '重新读取');

    const studio = editorFor('blessings', catalog, snapshot.data, () => {
      dirty = true;
      saveBtn.disabled = false;
      ctx.setDirty(true, { save, discard: () => { ctx.setDirty(false); loadBlessings(); } });
    });

    async function save() {
      saveBtn.disabled = true;
      try {
        await api('blessings.set', studio.values(), { tag: snapshot.tag });
        ctx.setDirty(false);
        notify('祈愿树排期已保存生效');
        await loadBlessings();
      } catch (err) {
        notify(err.message);
        saveBtn.disabled = !dirty;
      }
    }

    header.replaceChildren(
      h('div', null, h('h1', 'wb-title', '舞台与祈愿树'), h('p', 'wb-sub', '独立复开或关闭全部 63 期祈愿树（911 个兑换节点），支持原表兑换奖励预览')),
      buildTabs([clearBtn, reloadBtn, saveBtn])
    );
    body.replaceChildren(studio.host);
  }

  async function loadFireworks() {
    const heading = h('div', null, h('h1', 'wb-title', '广场烟花'),
      h('p', 'wb-sub', '适用于罗塔花园广场的公共频道，按北京时间执行。'));
    header.replaceChildren(heading, buildTabs());
    body.replaceChildren(h('p', 'muted-note', '正在读取广场烟花设置…'));
    let snapshot;
    try {
      snapshot = await api('fireworks.get', undefined, { snapshot: true });
    } catch (err) {
      if (activeTab === 'fireworks') body.replaceChildren(h('div', 'alert-banner danger', err.message));
      return;
    }
    if (activeTab !== 'fireworks') return;
    const config = snapshot.data || {};
    const mode = h('select', {},
      h('option', { value: 'auto' }, '跟随樱花活动'),
      h('option', { value: 'daily' }, '每日定时'),
      h('option', { value: 'disabled' }, '关闭'));
    mode.value = config.mode || 'auto';
    const start = h('input', { type: 'time', step: '60', value: config.start || '20:00', required: true });
    const length = h('input', { type: 'number', min: '1', max: '10', step: '1', value: config.minutes ?? 10, required: true });
    const timeField = h('label', 'field', h('span', null, '开始时间（北京时间）'), start);
    const durationField = h('label', 'field', h('span', null, '时长（分钟）'), length);
    const note = h('p', 'muted-note');
    const saveBtn = h('button', { type: 'button', class: 'solid-btn sm', disabled: true, onClick: save }, '保存烟花设置');
    const reloadBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => {
      if (ctx.confirmLeave()) discard();
    } }, '重新读取');
    function renderMode() {
      const scheduled = mode.value === 'daily';
      timeField.style.display = durationField.style.display = scheduled ? '' : 'none';
      start.disabled = length.disabled = !scheduled;
      note.textContent = mode.value === 'auto' ? '樱花活动期间每天 20:00 开始，持续 10 分钟。'
        : mode.value === 'daily' ? '每天按所选时间点放烟花，可跨午夜。' : '广场暂停安排烟花。';
    }
    function discard() { ctx.setDirty(false); loadFireworks(); }
    function mark() {
      renderMode();
      saveBtn.disabled = false;
      ctx.setDirty(true, { save, discard });
    }
    async function save() {
      const daily = mode.value === 'daily';
      if (daily && (!start.checkValidity() || !length.checkValidity())) {
        (start.checkValidity() ? length : start).reportValidity();
        return;
      }
      const value = daily ? { mode: 'daily', start: start.value, minutes: length.valueAsNumber }
        : mode.value === 'disabled' ? { mode: 'disabled' } : {};
      saveBtn.disabled = true;
      try {
        await api('fireworks.set', value, { tag: snapshot.tag });
        ctx.setDirty(false);
        notify('广场烟花设置已保存');
        if (activeTab === 'fireworks') await loadFireworks();
      } catch (err) {
        notify(err.message);
        saveBtn.disabled = false;
      }
    }
    mode.onchange = start.oninput = length.oninput = mark;
    renderMode();
    header.replaceChildren(heading, buildTabs([reloadBtn, saveBtn]));
    body.replaceChildren(h('div', 'panel', h('div', 'panel-body',
      h('div', 'field-grid', h('label', 'field', h('span', null, '放映安排'), mode), timeField, durationField), note)));
  }

  function loadActiveTab() {
    if (activeTab === 'fireworks') return loadFireworks();
    if (activeTab === 'blessings') return loadBlessings();
    return loadPlaza();
  }
  await loadActiveTab();
}

export async function renderRealmSettings(host, ctx) {
  host.replaceChildren(h('div', 'wb-header', h('div', null, h('h1', 'wb-title', '区服参数与维护'), h('p', 'wb-sub', '正在加载区服规则与实例状态…'))));
  let st, cap, rulesSnap, rulesCat, resources, resourceCatalog;
  try {
    [st, cap, rulesSnap, rulesCat, resources, resourceCatalog] = await Promise.all([
      api('realm.status'),
      state.operations['capacity.get'] ? api('capacity.get') : Promise.resolve({ limit: 96, used: null }),
      api('rules.get', undefined, { snapshot: true }),
      api('rules.catalog'),
      state.operations['resources.get'] && api('resources.get', undefined, { snapshot: true }),
      state.operations['resources.catalog'] && api('resources.catalog'),
    ]);
  } catch (err) {
    host.replaceChildren(h('div', 'alert-banner danger', err.message));
    return;
  }

  const current = rulesSnap.data || {};
  const changes = {};
  let dirty = false;

  /* Section 1: Live Capacity & Lifecycle */
  const capInput = h('input', {
    type: 'number', id: 'field-limit', class: 'mono cap-num-input', min: '1', max: '4096', step: '1',
    value: String(cap.limit ?? current.game_connections ?? 96), required: true,
  });
  const capBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '更新连接上限');
  const capForm = h('form', 'toolbar',
    capInput,
    ...[96, 512, 1024, 2048, 4096].map(n =>
      h('button', { type: 'button', class: 'ghost-btn xs mono', onClick: () => { capInput.value = String(n); } }, String(n))
    ),
    capBtn
  );
  capForm.onsubmit = async e => {
    e.preventDefault();
    const limit = Number(capInput.value);
    capBtn.disabled = true;
    try {
      await api('capacity.set', { limit });
      notify(`在线最大连接数已即时调整为 ${limit}`);
      await renderRealmSettings(host, ctx);
    } catch (err) {
      notify(err.message);
      capBtn.disabled = false;
    }
  };

  const statePath = st.state || './state/realm';
  const backupCmd = `.\\Start-Server.cmd --state "${statePath}" backup realm-backup.zip`;
  const stopBtn = state.operations['realm.stop'] && st.lifecycle === 'running' && h('button', {
    type: 'button', class: 'danger-btn sm',
    onClick: async () => {
      if (!window.confirm('警告：确认向当前区服发送安全停服指令？\n若未配置守护任务自动拉起，停止后需在宿主机重新启动服务。')) return;
      try {
        await api('realm.stop', {});
        notify('停服指令已送达，区服正在刷盘保存。');
      } catch (err) { notify(err.message); }
    },
  }, '请求安全停服');

  const livePanel = h('section', 'panel',
    h('div', 'panel-head',
      h('div', null,
        h('h2', null, '实时容量控制与实例运维'),
        h('span', 'muted-note', `当前连接：${cap.used ?? 0} / ${cap.limit ?? current.game_connections} · 数据路径：${statePath}`)
      ),
      stopBtn
    ),
    h('div', 'panel-body',
      h('div', 'grid-2',
        h('div', 'field',
          h('span', null, '最大同时连接数（1–4096，在线热生效）'),
          capForm,
          h('small', null, '调低上限不会踢出已在图内的玩家，仅限制超出配额的新连接进入。')
        ),
        h('div', 'field',
          h('span', null, '停服归档命令（宿主机终端执行）'),
          h('div', 'cli-box',
            h('span', null, backupCmd),
            h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => copyText(backupCmd, '已复制备份命令') }, '复制')
          ),
          h('small', null, '频道区间与起始 UID 等底层寻址边界仅限停服后通过宿主机 CLI rules 修改。')
        )
      )
    ),
    h('div', 'panel-foot',
      h('div', 'spec-strip',
        h('span', 'tag mono', `新号起始 UID: ${current.uid_start}`),
        h('span', 'tag mono', `公共频道: ${current.public_min}–${current.public_max}`),
        h('span', 'tag mono', `世界聊天分区: ${current.world_min}–${current.world_max}`)
      )
    )
  );

  let resourcePanel;
  if (resources && resourceCatalog) {
    const versions = resourceCatalog.versions;
    const releaseSelect = h('select', { 'aria-label': 'TapTap 热更新版本' },
      h('option', { value: 'auto' }, '区服默认版本'),
      ...versions.map(v => h('option', { value: v.release, disabled: !v.available },
        v.release + (v.available ? '' : '（待导入）'))));
    releaseSelect.value = resources.data.release;
    const applyBtn = h('button', { type: 'button', class: 'solid-btn sm', onClick: async () => {
      applyBtn.disabled = true;
      try {
        await api('resources.set', { release: releaseSelect.value }, { tag: resources.tag });
        resources = await api('resources.get', undefined, { snapshot: true });
        releaseSelect.value = resources.data.release;
        notify('区服热更新设置已保存');
      } catch (err) { notify(err.message); } finally { applyBtn.disabled = false; }
    } }, '应用版本');
    const source = h('input', { type: 'text', placeholder: '服务器上的原版差量包路径', 'aria-label': '差量包路径' });
    const importVersion = h('select', { 'aria-label': '要导入的资源版本' },
      ...versions.map(v => h('option', { value: v.release }, v.release)));
    const importBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: async () => {
      importBtn.disabled = true;
      try {
        await api('resources.import', { release: importVersion.value, file: source.value.trim() });
        const updated = await api('resources.catalog');
        for (const version of updated.versions) {
          const item = Array.from(releaseSelect.options).find(o => o.value === version.release);
          item.disabled = !version.available;
          item.textContent = version.release + (version.available ? '' : '（待导入）');
        }
        notify('原版差量包已校验并导入');
      } catch (err) { notify(err.message); } finally { importBtn.disabled = false; }
    } }, '校验并导入');
    resourcePanel = h('section', 'panel', h('div', 'panel-head', h('h2', null, 'TapTap 国服资源热更新')),
      h('div', 'panel-body',
        h('p', null, '本机网关在下次启动时拉取区服资源。各资源档位统一使用 11 月 7 日的 InjectFix。'),
        h('div', 'toolbar', releaseSelect, applyBtn),
        h('details', null, h('summary', null, '导入历史资源'),
          h('p', null, '使用服务端 resource-pack 从对应原版客户端导出差量包。'),
          h('div', 'toolbar', importVersion, source, importBtn))));
  }

  /* Section 2: Gameplay Rules Schedule Workbench */
  const saveRulesBtn = h('button', { type: 'button', class: 'solid-btn sm', disabled: true, onClick: saveRules }, '保存下次启动参数');
  const reloadRulesBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { ctx.setDirty(false); renderRealmSettings(host, ctx); } }, '重置修改');

  function syncDirty() {
    dirty = Object.keys(changes).length > 0;
    saveRulesBtn.disabled = !dirty;
    saveRulesBtn.textContent = dirty ? `保存下次启动参数 (${Object.keys(changes).length} 项变更)` : '保存下次启动参数';
    ctx.setDirty(dirty, { save: saveRules, discard: () => { ctx.setDirty(false); renderRealmSettings(host, ctx); } });
  }

  async function saveRules() {
    if (!Object.keys(changes).length) return;
    saveRulesBtn.disabled = true;
    try {
      await api('rules.schedule', changes, { tag: rulesSnap.tag });
      ctx.setDirty(false);
      notify('玩法规则参数已写入，将在区服下次启动时生效');
      await renderRealmSettings(host, ctx);
    } catch (err) {
      notify(err.message);
      saveRulesBtn.disabled = !dirty;
    }
  }

  const ruleGroups = [
    ['家园与公共频道家具规则', [
      ['home_furniture_limit', 'int', 0, 100000],
      ['visitor_furniture_limit', 'int', 0, 10000],
      ['public_furniture_scope', 'enum', [['channel', '按每个频道独立计算'], ['realm', '全区服共享额度']]],
      ['public_furniture_limit', 'int', 0, 10000],
    ]],
    ['多人组队、钓鱼与探索开关', [
      ['mp_team_members', 'int', 2, 16],
      ['mp_team_limit', 'int', 0, 100000],
      ['mp_team_name_length', 'int', 1, 20],
      ['fishing_min_level', 'int', 1, 10],
      ['starter_teachable_actions', 'enum', [[1, '建角默认全解锁'], [0, '按游戏内持有解锁']]],
      ['enable_collapse_rooms', 'enum', [[0, '关闭'], [1, '开放 /collapse 房间']]],
    ]],
    ['大世界掉落率与副本奖励', [
      ['monster_gift_percent', 'int', 0, 100],
      ['ordinary_ground_drop_percent', 'int', 0, 100],
      ['activity_fragment_percent', 'int', 0, 100],
      ['activity_fragment_quantity', 'int', 0, 10000],
    ]],
  ];

  const cardsContainer = h('div', { style: undefined });
  for (const [groupTitle, specs] of ruleGroups) {
    const grid = h('div', 'field-grid');
    for (const [key, kind, a, b] of specs) {
      const box = h('div', 'rule-field field');
      const diffBadge = h('span', 'tag warn', '已修改');
      diffBadge.hidden = true;
      const setVal = val => {
        if (val === current[key]) delete changes[key];
        else changes[key] = val;
        const mod = Object.hasOwn(changes, key);
        box.classList.toggle('modified', mod);
        diffBadge.hidden = !mod;
        syncDirty();
      };

      let control;
      if (kind === 'enum') {
        control = h('select', { 'aria-label': RULE_LABELS[key] },
          ...a.map(([v, text]) => h('option', { value: String(v) }, text))
        );
        control.value = String(current[key]);
        control.onchange = () => setVal(typeof a[0][0] === 'number' ? Number(control.value) : control.value);
      } else {
        control = h('input', {
          type: 'number', class: 'mono', min: String(a), max: String(b), step: '1',
          value: String(current[key] ?? 0), 'aria-label': RULE_LABELS[key],
        });
        control.oninput = () => {
          if (control.value !== '') setVal(Number(control.value));
        };
      }
      box.append(h('span', null, RULE_LABELS[key], diffBadge), control);
      grid.append(box);
    }

    if (groupTitle.includes('掉落')) {
      /* Dungeon fallback star reward template picker */
      const templates = rulesCat.templates || [];
      const tplBox = h('div', 'rule-field field span-2');
      const tplBadge = h('span', 'tag warn', '已修改');
      tplBadge.hidden = true;
      const tplSearch = h('input', { type: 'search', placeholder: '筛选奖励模板名称或编号…' });
      const tplSelect = h('select', { 'aria-label': RULE_LABELS.dungeon_star_reward_id });
      let selectedTpl = current.dungeon_star_reward_id || 0;

      function drawTpls() {
        const q = tplSearch.value.trim().toLowerCase();
        const matches = templates.filter(t => `${t.name} ${t.id}`.toLowerCase().includes(q)).slice(0, 80);
        const opts = [new Option('0 · 沿用副本原表默认奖励', '0')];
        if (selectedTpl && !matches.some(m => m.id === selectedTpl)) {
          const curMeta = templates.find(t => t.id === selectedTpl);
          opts.push(new Option(`${selectedTpl} · ${curMeta?.name || '当前模板'}`, String(selectedTpl)));
        }
        for (const m of matches) opts.push(new Option(`${m.id} · ${m.name}`, String(m.id)));
        tplSelect.replaceChildren(...opts);
        tplSelect.value = String(selectedTpl);
      }
      tplSearch.oninput = drawTpls;
      tplSelect.onchange = () => {
        selectedTpl = Number(tplSelect.value);
        if (selectedTpl === (current.dungeon_star_reward_id || 0)) delete changes.dungeon_star_reward_id;
        else changes.dungeon_star_reward_id = selectedTpl;
        const mod = Object.hasOwn(changes, 'dungeon_star_reward_id');
        tplBox.classList.toggle('modified', mod);
        tplBadge.hidden = !mod;
        syncDirty();
      };
      drawTpls();
      tplBox.append(
        h('span', null, RULE_LABELS.dungeon_star_reward_id, tplBadge),
        h('div', 'field-grid', tplSearch, tplSelect)
      );
      grid.append(tplBox);
    }

    cardsContainer.append(
      h('section', 'panel rule-group-panel',
        h('div', 'panel-head', h('h3', null, groupTitle)),
        h('div', 'panel-body', grid)
      )
    );
  }

  host.replaceChildren(
    h('div', 'wb-header',
      h('div', null,
        h('h1', 'wb-title', '区服参数与维护'),
        h('p', 'wb-sub', '实时调整在线连接容量，可视化编排家园上限、组队人数、野外掉率等玩法规则')
      ),
      h('div', 'wb-actions', reloadRulesBtn, saveRulesBtn)
    ),
    livePanel,
    ...(resourcePanel ? [resourcePanel] : []),
    cardsContainer
  );
}
