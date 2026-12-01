import { api, state, h, fmtNum, fmtTime, fmtShortDate, copyText, notify } from './api.js';
import { rewardPicker } from './reward_picker.js';

const KIND_LABELS = {
  weapon: '武器',
  armor: '护甲',
  poster: '映像',
  pet: '宠物',
  treasure: '藏宝图',
  outfit: '时装外观',
  base_item: '叠加物品',
  other: '其他',
};

export async function renderPlayers(host, ctx, opts = {}) {
  let activeTab = opts.tab || 'directory';
  let query = opts.query || '';
  let offset = 0;
  const pageSize = 30;
  let resetTarget = null;
  let managedAccountRef = opts.accountRef || null;

  const header = h('div', 'wb-header');
  const body = h('div');
  host.replaceChildren(header, body);

  function renderHead() {
    const tabs = h('div', { class: 'seg-tabs', role: 'tablist' },
      h('button', {
        type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'directory'),
        onClick: () => { activeTab = 'directory'; renderHead(); loadDirectory(); },
      }, '玩家名录与账号管理'),
      state.operations['gm.list'] && h('button', {
        type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'gm'),
        onClick: () => { activeTab = 'gm'; renderHead(); loadGm(); },
      }, '游戏内 GM 授权与审计')
    );
    header.replaceChildren(
      h('div', null,
        h('h1', 'wb-title', '账号与角色管理'),
        h('p', 'wb-sub', '检索全服账号角色、直管玩家背包物品与实例装备、修改资料、强制踢下线、重置密码与彻底删号')
      ),
      tabs
    );
  }

  function buildResetDrawer(row, onDone) {
    const pw1 = h('input', { type: 'password', id: 'new_password', autocomplete: 'new-password', placeholder: '输入 8–128 位新密码', required: true });
    const pw2 = h('input', { type: 'password', id: 'confirm-password', autocomplete: 'new-password', placeholder: '再次输入新密码确认', required: true });
    const showToggle = h('button', {
      type: 'button', class: 'ghost-btn xs',
      onClick: () => {
        const show = pw1.type === 'password';
        pw1.type = pw2.type = show ? 'text' : 'password';
        showToggle.textContent = show ? '隐藏密码' : '显示密码';
      },
    }, '显示密码');
    const submitBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '确认重置密码');
    const cancelBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { resetTarget = null; onDone(false); } }, '取消');

    const form = h('form', 'drawer',
      h('div', 'toolbar',
        h('strong', null, `重置账号密码：${row.username}`),
        h('span', 'tag mono', row.uid ? `UID ${row.uid}` : '未建角色'),
        row.nickname && h('span', 'tag', row.nickname),
        h('span', 'muted-note', '重置后该账号所有未消费登录票与断线重连令牌立即失效。')
      ),
      h('div', 'field-grid',
        h('label', 'field', h('span', null, '新密码 *', showToggle), pw1),
        h('label', 'field', h('span', null, '确认新密码 *'), pw2)
      ),
      h('div', 'preset-chips', submitBtn, cancelBtn)
    );

    form.onsubmit = async e => {
      e.preventDefault();
      const v1 = pw1.value, v2 = pw2.value;
      if ([...v1].length < 8 || [...v1].length > 128) {
        notify('新密码长度须为 8 至 128 个字符。');
        return;
      }
      if (v1 !== v2) {
        notify('两次输入的新密码不一致。');
        return;
      }
      submitBtn.disabled = true;
      try {
        await api('accounts.reset', {
          username: row.username,
          account_ref: row.account_ref,
          password_version: row.password_version,
          new_password: v1,
        });
        pw1.value = '';
        pw2.value = '';
        resetTarget = null;
        notify(`已重置「${row.username}」的登录密码，玩家需使用新密码重新登录。`, 3200, 'ok');
        onDone(true);
      } catch (err) {
        notify(err.message);
        submitBtn.disabled = false;
      }
    };
    setTimeout(() => pw1.focus(), 20);
    return form;
  }

  function buildAccountManager(accountRef, onRefreshList, onClose) {
    const wrap = h('section', 'panel acct-workbench',
      h('div', 'panel-body', h('p', 'muted-note', '正在加载账号与背包档案…'))
    );
    let subTab = 'inventory';
    let invView = 'stack';
    let invFilter = '';
    let instFilter = '';
    let snapshot = null;

    async function reloadDetail(preserveTab = true) {
      try {
        snapshot = await api('accounts.detail', { account_ref: accountRef });
        if (!preserveTab && !snapshot.account.has_character) {
          subTab = 'profile';
        }
        draw();
      } catch (err) {
        wrap.replaceChildren(
          h('div', 'panel-head',
            h('h3', null, '账号管理'),
            h('button', { type: 'button', class: 'ghost-btn xs', onClick: onClose }, '关闭')
          ),
          h('div', 'panel-body', h('p', 'alert-banner danger', err.message))
        );
      }
    }

    function draw() {
      const acct = snapshot.account;
      const currencies = snapshot.currencies || [];
      const bagItems = snapshot.bag_items || [];
      const instItems = snapshot.instance_items || [];
      const instCounts = snapshot.instance_counts || {};
      const chars = snapshot.characters || [];
      const totalInst = Object.values(instCounts).reduce((a, b) => a + (b || 0), 0);

      const hero = h('div', 'acct-hero',
        h('div', null,
          h('div', 'acct-hero-title',
            h('span', null, acct.nickname || '尚未取名'),
            acct.uid
              ? h('button', {
                  type: 'button', class: 'ghost-btn xs mono', title: '复制公开 UID',
                  onClick: () => copyText(acct.uid, `已复制 UID ${acct.uid}`),
                }, `UID ${acct.uid}`)
              : h('span', 'tag warn', '尚未进图建角'),
            acct.is_online ? h('span', 'tag ok', '● 当前在线') : h('span', 'tag', '离线'),
            acct.is_gm && h('span', 'tag accent', '游戏内 GM'),
            acct.import_state === 'applied' && h('span', 'tag violet', '已继承存档')
          ),
          h('div', 'acct-hero-meta',
            h('span', 'mono', `登录账号：${acct.username}`),
            acct.level && h('span', 'mono', `Lv.${acct.level} · 世界 W${acct.world_level ?? 1}`),
            acct.birthday && h('span', null, `生日：${acct.birthday}`),
            h('span', null, `最后登录：${fmtShortDate(acct.last_login_time)}`)
          )
        ),
        h('div', 'row-actions',
          state.operations['accounts.kick'] && h('button', {
            type: 'button', class: 'ghost-btn sm',
            onClick: async () => {
              if (!window.confirm(`强制断开账号「${acct.username}」当前的在线连接？角色进度将正常保存。`)) return;
              try {
                const res = await api('accounts.kick', { account_ref: acct.account_ref });
                notify(res.kicked ? `已将「${acct.username}」强制下线` : `「${acct.username}」当前不在线`, 2600, 'ok');
                await reloadDetail(true);
                onRefreshList();
                ctx.refreshTelemetrySilent?.();
              } catch (err) { notify(err.message); }
            },
          }, acct.is_online ? '强制踢下线' : '断开连接'),
          h('button', {
            type: 'button', class: 'ghost-btn sm',
            onClick: () => ctx.go('rewards', { tab: 'mail', recipient: acct.username }),
          }, '发送邮件'),
          h('button', {
            type: 'button', class: 'ghost-btn sm',
            onClick: () => reloadDetail(true),
          }, '刷新档案'),
          h('button', {
            type: 'button', class: 'ghost-btn sm',
            onClick: onClose,
          }, '收起面板')
        )
      );

      const subBar = h('div', 'acct-subbar',
        h('div', { class: 'seg-tabs', role: 'tablist' },
          ...[
            ['inventory', `背包与物品管理 (${bagItems.length + totalInst})`],
            ['profile', '角色资料与安全'],
            ['danger', '注销与彻底删号'],
          ].map(([id, label]) =>
            h('button', {
              type: 'button', class: 'seg-tab', role: 'tab',
              'aria-selected': String(subTab === id),
              onClick: () => { subTab = id; draw(); },
            }, label)
          )
        ),
        h('span', 'muted-note mono', acct.account_ref)
      );

      const content = h('div', 'panel-body');

      if (subTab === 'inventory') {
        if (!acct.has_character) {
          content.append(
            h('div', 'alert-banner warn',
              '该账号仅完成了注册，尚未进入游戏创建角色存档，因此暂无背包数据。您可以点击右上角「发送邮件」向该账号预投递奖励，玩家首次进图后即可在邮箱领取。'
            )
          );
        } else {
          // 1. Core Currencies Strip (click to edit balance directly)
          const currencyStrip = h('div', 'currency-strip',
            ...currencies.map(cur =>
              h('button', {
                type: 'button', class: 'currency-chip',
                title: `点击直接设定「${cur.name}」持有数量`,
                onClick: async () => {
                  const raw = window.prompt(`设置「${acct.nickname || acct.username}」的【${cur.name} (#${cur.item_id})】持有数量（输入 0 清零）：`, String(cur.count));
                  if (raw === null) return;
                  const next = Number(raw.trim());
                  if (!Number.isInteger(next) || next < 0 || next > 2000000000) {
                    notify('请输入 0 至 2,000,000,000 之间的整数。');
                    return;
                  }
                  try {
                    const res = await api('accounts.items.mutate', {
                      account_ref: acct.account_ref,
                      action: 'set_count',
                      item_id: cur.item_id,
                      count: next,
                    });
                    notify(
                      res.kicked_online
                        ? `已将「${cur.name}」设为 ${fmtNum(next)}（在线角色已自动安全下线以同步背包）`
                        : `已将「${cur.name}」数量更新为 ${fmtNum(next)}`,
                      3000,
                      'ok'
                    );
                    await reloadDetail(true);
                    onRefreshList();
                  } catch (err) { notify(err.message); }
                },
              },
                h('small', null, `${cur.name} · #${cur.item_id}`),
                h('strong', null, fmtNum(cur.count))
              )
            )
          );

          // 2. Left Column: Owned Bag Items / Instances / Characters
          const leftBox = h('div', 'panel');
          const viewSwitcher = h('div', 'filter-pills',
            ...[
              ['stack', `叠加物品 (${bagItems.length})`],
              ['instances', `实例装备与宠物 (${totalInst})`],
              ['chars', `探索员 (${chars.length})`],
            ].map(([vid, vlabel]) =>
              h('button', {
                type: 'button', class: 'filter-pill',
                'aria-pressed': String(invView === vid),
                onClick: () => { invView = vid; renderLeftInventory(); },
              }, vlabel)
            )
          );
          const leftBody = h('div', 'panel-body');
          leftBox.append(
            h('div', 'panel-head', h('h3', null, '当前持有物品清单'), viewSwitcher),
            leftBody
          );

          function renderLeftInventory() {
            leftBody.replaceChildren();
            if (invView === 'stack') {
              const filterInput = h('input', {
                type: 'search', class: 'grow', value: invFilter,
                placeholder: '筛选已有物品名称、分类或编号…', 'aria-label': '筛选背包物品',
              });
              const listHost = h('div', 'table-wrap inv-scroll');
              const drawStackRows = () => {
                const kw = invFilter.trim().toLowerCase();
                const matched = kw
                  ? bagItems.filter(it => `${it.name} ${it.group} ${it.item_id}`.toLowerCase().includes(kw))
                  : bagItems;
                if (!matched.length) {
                  listHost.replaceChildren(h('p', 'muted-note', bagItems.length ? '没有匹配的背包物品。' : '当前角色背包暂无叠加物品。'));
                  return;
                }
                listHost.replaceChildren(
                  h('table', 'data-table',
                    h('thead', null,
                      h('tr', null, h('th', null, '物品名称'), h('th', null, '分类'), h('th', null, '数量管理'), h('th', null, ''))
                    ),
                    h('tbody', null,
                      ...matched.map(it => {
                        const qtyInput = h('input', {
                          type: 'number', min: '0', max: '2000000000', step: '1',
                          class: 'inv-qty-input', value: String(it.count),
                          disabled: !it.editable,
                          'aria-label': `${it.name}持有数量`,
                        });
                        return h('tr', null,
                          h('td', null,
                            h('strong', null, it.name),
                            ' ',
                            h('small', 'mono muted-note', `#${it.item_id}`)
                          ),
                          h('td', null, h('span', 'tag', it.group || KIND_LABELS[it.kind] || '其他')),
                          h('td', null,
                            it.editable
                              ? h('div', 'toolbar',
                                  qtyInput,
                                  h('button', {
                                    type: 'button', class: 'ghost-btn xs',
                                    onClick: async () => {
                                      const next = Math.trunc(Number(qtyInput.value));
                                      if (!Number.isFinite(next) || next < 0 || next > 2000000000) {
                                        notify('请输入 0 至 2,000,000,000 的有效整数。');
                                        return;
                                      }
                                      try {
                                        const res = await api('accounts.items.mutate', {
                                          account_ref: acct.account_ref,
                                          action: 'set_count',
                                          item_id: it.item_id,
                                          count: next,
                                        });
                                        notify(
                                          res.kicked_online
                                            ? `已更新「${it.name}」数量为 ${fmtNum(next)}（在线角色已下线同步）`
                                            : `已更新「${it.name}」数量为 ${fmtNum(next)}`,
                                          2600,
                                          'ok'
                                        );
                                        await reloadDetail(true);
                                        onRefreshList();
                                      } catch (err) { notify(err.message); }
                                    },
                                  }, '设数量')
                                )
                              : h('span', 'mono muted-note', `${fmtNum(it.count)}（独立外观）`)
                          ),
                          h('td', null,
                            h('div', 'row-actions',
                              h('button', {
                                type: 'button', class: 'danger-btn xs',
                                onClick: async () => {
                                  if (!window.confirm(`确定从「${acct.nickname || acct.username}」背包移除【${it.name} (#${it.item_id})】？`)) return;
                                  try {
                                    const res = await api('accounts.items.mutate', {
                                      account_ref: acct.account_ref,
                                      action: 'remove_item',
                                      item_id: it.item_id,
                                    });
                                    notify(
                                      res.kicked_online
                                        ? `已移除「${it.name}」（在线角色已自动下线同步）`
                                        : `已从背包移除「${it.name}」`,
                                      2600,
                                      'ok'
                                    );
                                    await reloadDetail(true);
                                    onRefreshList();
                                  } catch (err) { notify(err.message); }
                                },
                              }, '移除')
                            )
                          )
                        );
                      })
                    )
                  )
                );
              };
              filterInput.oninput = () => {
                invFilter = filterInput.value;
                drawStackRows();
              };
              leftBody.append(h('div', { class: 'toolbar', style: 'margin-bottom:10px' }, filterInput), listHost);
              drawStackRows();
            } else if (invView === 'instances') {
              const summaryBar = h('div', { class: 'preset-chips', style: 'margin-bottom:10px' },
                ...Object.entries(instCounts).filter(([, c]) => c > 0).map(([k, c]) =>
                  h('span', 'tag accent', `${KIND_LABELS[k] || k}：${fmtNum(c)}`)
                )
              );
              const filterInput = h('input', {
                type: 'search', class: 'grow', value: instFilter,
                placeholder: '筛选实例名称、实例 ID 或模板编号…', 'aria-label': '筛选实例物品',
              });
              const listHost = h('div', 'table-wrap inv-scroll');
              const drawInstRows = () => {
                const kw = instFilter.trim().toLowerCase();
                const matched = kw
                  ? instItems.filter(it => `${it.name} ${it.instance_id} ${it.item_id} ${KIND_LABELS[it.kind] || it.kind}`.toLowerCase().includes(kw))
                  : instItems;
                if (!matched.length) {
                  listHost.replaceChildren(h('p', 'muted-note', instItems.length ? '没有匹配的实例物品。' : '当前角色暂无武器、护甲、映像或宠物实例。'));
                  return;
                }
                listHost.replaceChildren(
                  h('table', 'data-table',
                    h('thead', null,
                      h('tr', null, h('th', null, '实例 / 模板'), h('th', null, '类型'), h('th', null, '养成状态'), h('th', null, ''))
                    ),
                    h('tbody', null,
                      ...matched.map(it =>
                        h('tr', null,
                          h('td', null,
                            h('strong', null, it.name),
                            h('div', 'mono muted-note', `实例 #${it.instance_id} · 模板 #${it.item_id}`)
                          ),
                          h('td', null, h('span', 'tag', KIND_LABELS[it.kind] || it.kind)),
                          h('td', 'mono muted-note',
                            [
                              it.level ? `Lv.${it.level}` : '',
                              it.strength_level ? `+${it.strength_level}` : '',
                              it.star ? `${it.star}★` : '',
                              it.wearer_id ? `穿戴中(#${it.wearer_id})` : '',
                              it.is_lock ? '已锁定' : '',
                            ].filter(Boolean).join(' · ') || '初始状态'
                          ),
                          h('td', null,
                            h('div', 'row-actions',
                              h('button', {
                                type: 'button', class: 'danger-btn xs',
                                onClick: async () => {
                                  if (!window.confirm(`确认移除实例 #${it.instance_id}【${it.name}】？如已穿戴将自动从预设卸下。`)) return;
                                  try {
                                    const res = await api('accounts.items.mutate', {
                                      account_ref: acct.account_ref,
                                      action: 'remove_instance',
                                      instance_id: it.instance_id,
                                    });
                                    notify(
                                      res.kicked_online
                                        ? `已移除实例 #${it.instance_id}（在线角色已下线同步）`
                                        : `已移除实例 #${it.instance_id}【${it.name}】`,
                                      2600,
                                      'ok'
                                    );
                                    await reloadDetail(true);
                                  } catch (err) { notify(err.message); }
                                },
                              }, '移除实例')
                            )
                          )
                        )
                      )
                    )
                  )
                );
              };
              filterInput.oninput = () => {
                instFilter = filterInput.value;
                drawInstRows();
              };
              leftBody.append(summaryBar, h('div', { class: 'toolbar', style: 'margin-bottom:10px' }, filterInput), listHost);
              drawInstRows();
            } else {
              if (!chars.length) {
                leftBody.append(h('p', 'muted-note', '暂无已解锁探索员记录。'));
              } else {
                leftBody.append(
                  h('div', 'table-wrap inv-scroll',
                    h('table', 'data-table',
                      h('thead', null, h('tr', null, h('th', null, '探索员'), h('th', null, '编号'), h('th', null, '等级 / 上限'), h('th', null, '星级'))),
                      h('tbody', null,
                        ...chars.map(ch =>
                          h('tr', null,
                            h('td', null, h('strong', null, ch.name)),
                            h('td', 'mono muted-note', `#${ch.character_id}`),
                            h('td', 'mono', `Lv.${ch.level} / ${ch.max_level}`),
                            h('td', 'mono', `${ch.star} ★`)
                          )
                        )
                      )
                    )
                  )
                );
              }
            }
          }
          renderLeftInventory();

          // 3. Right Column: Direct Item Grant Picker
          const picker = rewardPicker('mail', () => {}, {
            title: '图鉴检索 · 直接发放到背包',
            basketLabel: '待直发物品清单',
            emptyText: '从上方勾选要直接塞入该角色背包的物品（支持货币、材料、武器、护甲、映像、时装、宠物、家具等）。',
            ariaLabel: '检索直发物品名称或编号',
          });
          const grantBtn = h('button', {
            type: 'button', class: 'solid-btn full',
            onClick: async () => {
              const items = picker.values();
              if (!items.length) {
                notify('请先从图鉴勾选至少 1 种要发放的物品。');
                return;
              }
              grantBtn.disabled = true;
              try {
                const res = await api('accounts.items.mutate', {
                  account_ref: acct.account_ref,
                  action: 'grant',
                  items,
                });
                picker.clear();
                notify(
                  res.delivered_live
                    ? `已成功发放 ${items.length} 种物品，在线玩家背包已实时同步到账！`
                    : `已成功向「${acct.nickname || acct.username}」背包发放 ${items.length} 种物品。`,
                  3200,
                  'ok'
                );
                await reloadDetail(true);
                onRefreshList();
              } catch (err) {
                notify(err.message);
              } finally {
                grantBtn.disabled = false;
              }
            },
          }, '立即发放到角色背包');

          picker.host.append(
            h('div', 'panel-foot',
              h('span', 'muted-note', acct.is_online ? '玩家当前在线：发放将通过 PackNotice 实时推送到客户端，无需踢下线' : '玩家当前离线：物品将直接写入角色背包存档'),
              grantBtn
            )
          );

          content.append(currencyStrip, h('div', 'grid-mail', leftBox, picker.host));
        }
      } else if (subTab === 'profile') {
        const nickInput = h('input', {
          type: 'text', value: acct.nickname || '', maxlength: '16',
          placeholder: '1–16 个可见字符（全服唯一）', 'aria-label': '修改角色昵称',
        });
        const levelInput = h('input', {
          type: 'number', min: '1', max: '100', step: '1',
          value: String(acct.level ?? 10), disabled: !acct.has_character,
          'aria-label': '修改角色等级',
        });
        const wlevelInput = h('input', {
          type: 'number', min: '0', max: '10', step: '1',
          value: String(acct.world_level ?? 1), disabled: !acct.has_character,
          'aria-label': '修改世界等级',
        });
        const saveProfileBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '保存角色资料');
        const profileForm = h('form', 'panel',
          h('div', 'panel-head',
            h('h3', null, '角色基础资料修改'),
            h('span', 'muted-note', acct.is_online ? '保存资料时若角色在线，将自动安全下线以避免存档覆盖' : '修改立即写入账号与角色数据库')
          ),
          h('div', 'panel-body',
            h('div', 'field-grid',
              h('label', 'field', h('span', null, '角色昵称（全服查重）'), nickInput),
              h('label', 'field', h('span', null, '队长等级 (1–100)'), levelInput),
              h('label', 'field', h('span', null, '世界等级 (0–10)'), wlevelInput),
              h('div', 'field',
                h('span', null, '个性签名 / 获赞'),
                h('p', 'muted-note', `签名：${acct.sign || '（未填写）'} · 家园获赞：${fmtNum(acct.garden_likes)}`)
              )
            )
          ),
          h('div', 'panel-foot',
            h('span', 'muted-note mono', `内部角色 ID：${acct.player_id ?? '未生成'} · 密码代数：v${acct.password_version}`),
            saveProfileBtn
          )
        );
        profileForm.onsubmit = async e => {
          e.preventDefault();
          const payload = { account_ref: acct.account_ref };
          const trimmedNick = nickInput.value.trim();
          if (trimmedNick && trimmedNick !== (acct.nickname || '')) payload.nickname = trimmedNick;
          if (acct.has_character) {
            const lv = Math.trunc(Number(levelInput.value));
            const wl = Math.trunc(Number(wlevelInput.value));
            if (lv !== acct.level) payload.level = lv;
            if (wl !== acct.world_level) payload.world_level = wl;
          }
          if (Object.keys(payload).length < 2) {
            notify('资料未发生变更。');
            return;
          }
          saveProfileBtn.disabled = true;
          try {
            snapshot = await api('accounts.profile.update', payload);
            notify(snapshot.kicked_online ? '角色资料已保存（在线会话已安全断开以同步）' : '角色资料已保存', 2800, 'ok');
            draw();
            onRefreshList();
          } catch (err) {
            notify(err.message);
          } finally {
            saveProfileBtn.disabled = false;
          }
        };

        const inlineReset = buildResetDrawer(acct, async ok => {
          if (ok) {
            await reloadDetail(true);
            onRefreshList();
          }
        });
        content.append(profileForm, h('div', { style: 'margin-top:14px' }, inlineReset));
      } else if (subTab === 'danger') {
        const confirmInput = h('input', {
          type: 'text', id: 'confirm-delete-username', class: 'mono',
          autocomplete: 'off', spellcheck: 'false',
          placeholder: `请完整输入登录账号 ${acct.username} 以确认删号`,
          'aria-label': '输入登录账号确认删号',
        });
        const delBtn = h('button', {
          type: 'button', class: 'danger-btn', disabled: true,
          onClick: async () => {
            if (!window.confirm(`最后确认：永久删除账号「${acct.username}」及其名下角色「${acct.nickname || '未建角'}」的全部存档数据？此操作不可恢复！`)) return;
            delBtn.disabled = true;
            try {
              const res = await api('accounts.delete', {
                username: acct.username,
                account_ref: acct.account_ref,
                confirm_username: confirmInput.value.trim(),
              });
              notify(
                `已永久删除账号「${res.username}」${res.uid ? `（原 UID ${res.uid}）` : ''}，账号名与角色名均已释放。`,
                4000,
                'ok'
              );
              managedAccountRef = null;
              onClose();
              onRefreshList();
              ctx.refreshTelemetrySilent?.();
            } catch (err) {
              notify(err.message);
              delBtn.disabled = false;
            }
          },
        }, '确认永久删除该账号与角色');

        confirmInput.oninput = () => {
          delBtn.disabled = confirmInput.value.trim().toLowerCase() !== acct.username.toLowerCase();
        };

        content.append(
          h('div', 'danger-zone',
            h('h3', null, `危险操作：永久注销并清理账号「${acct.username}」`),
            h('ul', null,
              h('li', null, '若该玩家当前在线，系统将先强制断开其游戏连接并拦截断线位姿回写。'),
              h('li', null, '将原子清理账号库（登录凭据、未消费登录票、重连令牌、邮件投递映射）与游戏库（角色属性、背包物品、装备/宠物实例、探索员、任务成就、家园、好友关系与照片墙作品）。'),
              h('li', null, '删除完成后，原登录账号与原角色昵称立即释放，可供重新注册；操作记录将写入安全审计流水。')
            ),
            h('label', 'field',
              h('span', null, `二次确认：请输入目标登录账号「${acct.username}」`),
              confirmInput
            ),
            h('div', 'row-actions', delBtn)
          )
        );
      }

      wrap.replaceChildren(hero, subBar, content);
    }

    reloadDetail(false);
    return wrap;
  }

  async function loadDirectory() {
    const searchInput = h('input', {
      type: 'search', class: 'grow', value: query,
      placeholder: '搜索登录账号、角色昵称或 UID（支持模糊匹配，回车查询）…',
      'aria-label': '搜索玩家',
    });
    const exactSelect = h('select', { 'aria-label': '精确查找方式' },
      h('option', { value: 'auto' }, '模糊检索全库'),
      h('option', { value: 'username' }, '精确：登录账号'),
      h('option', { value: 'nickname' }, '精确：角色昵称'),
      h('option', { value: 'uid' }, '精确：公开 UID')
    );
    const searchBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '查询');
    const clearBtn = h('button', {
      type: 'button', class: 'ghost-btn sm',
      onClick: () => { query = ''; searchInput.value = ''; offset = 0; runSearch(); },
    }, '重置');

    let quickFilter = 'all';
    const filterPills = h('div', 'filter-pills',
      ...[
        ['all', '全部'],
        ['online', '当前在线'],
        ['gm', '已授 GM'],
        ['uncreated', '未建角'],
      ].map(([id, label]) =>
        h('button', {
          type: 'button',
          class: 'filter-pill',
          dataset: { qf: id },
          'aria-pressed': String(quickFilter === id),
          onClick: () => {
            quickFilter = id;
            for (const b of filterPills.querySelectorAll('.filter-pill')) {
              b.setAttribute('aria-pressed', String(b.dataset.qf === id));
            }
            runSearch();
          },
        }, label)
      )
    );

    const bar = h('form', 'toolbar', searchInput, exactSelect, searchBtn, clearBtn, filterPills);
    const managerSlot = h('div');
    const drawerSlot = h('div');
    const tableSlot = h('div', 'panel', h('div', 'panel-body', h('p', 'muted-note', '正在加载玩家名录…')));

    function openManager(accountRef) {
      managedAccountRef = accountRef;
      resetTarget = null;
      drawerSlot.replaceChildren();
      managerSlot.replaceChildren(
        buildAccountManager(
          accountRef,
          () => runSearch(true),
          () => { managedAccountRef = null; managerSlot.replaceChildren(); }
        )
      );
    }

    bar.onsubmit = e => {
      e.preventDefault();
      query = searchInput.value.trim();
      offset = 0;
      runSearch();
    };

    body.replaceChildren(bar, managerSlot, drawerSlot, tableSlot);
    if (managedAccountRef && state.operations['accounts.detail']) {
      openManager(managedAccountRef);
    }

    async function runSearch(keepManager = false) {
      if (!keepManager && !managedAccountRef) {
        managerSlot.replaceChildren();
      }
      drawerSlot.replaceChildren();
      if (resetTarget) {
        drawerSlot.append(buildResetDrawer(resetTarget, refreshed => {
          drawerSlot.replaceChildren();
          if (refreshed) runSearch(true);
        }));
      }
      try {
        let rows = [], total = 0;
        const mode = exactSelect.value;
        if (mode !== 'auto' || !state.operations['accounts.list']) {
          if (!query) {
            tableSlot.replaceChildren(h('div', 'panel-body', h('p', 'muted-note', '请输入查询条件。')));
            return;
          }
          const field = mode === 'auto' ? (/^\d+$/.test(query) ? 'uid' : 'username') : mode;
          const res = await api('accounts.find', { field, value: query });
          rows = res.accounts || [];
          total = rows.length;
        } else {
          const res = await api('accounts.list', { query, limit: pageSize, offset });
          rows = res.accounts || [];
          total = res.total ?? rows.length;
        }

        if (quickFilter === 'online') rows = rows.filter(r => r.is_online);
        else if (quickFilter === 'gm') rows = rows.filter(r => r.is_gm);
        else if (quickFilter === 'uncreated') rows = rows.filter(r => !r.uid);

        const head = h('div', 'panel-head',
          h('h2', null, query ? `检索结果（共 ${fmtNum(total)} 名）` : `全服玩家名录（共 ${fmtNum(total)} 名）`),
          h('span', 'muted-note mono', total ? `本页匹配 ${rows.length} 条` : '0 条')
        );

        if (!rows.length) {
          tableSlot.replaceChildren(head, h('div', 'panel-body', h('p', 'muted-note', '没有匹配的账号或角色。')));
          return;
        }

        const table = h('div', 'table-wrap',
          h('table', 'data-table',
            h('thead', null,
              h('tr', null,
                h('th', null, '角色 / UID'),
                h('th', null, '登录账号'),
                h('th', null, '等级 / 世界'),
                h('th', null, '家园赞'),
                h('th', null, '状态与权限'),
                h('th', null, '最后登录'),
                h('th', null, '操作')
              )
            ),
            h('tbody', null,
              ...rows.map(r =>
                h('tr', null,
                  h('td', null,
                    h('div', null, h('strong', null, r.nickname || '尚未取名')),
                    r.uid
                      ? h('button', {
                          type: 'button', class: 'ghost-btn xs mono', title: '点击复制 UID',
                          onClick: () => copyText(r.uid, `已复制 UID ${r.uid}`),
                        }, `UID ${r.uid}`)
                      : h('small', 'muted-note', '尚未进图建角')
                  ),
                  h('td', 'mono', r.username),
                  h('td', 'mono', r.level ? `Lv.${r.level} · W${r.world_level ?? 1}` : '—'),
                  h('td', 'mono', r.garden_likes ? fmtNum(r.garden_likes) : '0'),
                  h('td', null,
                    r.is_online ? h('span', 'tag ok', '● 在线') : h('span', 'tag', '离线'),
                    ' ',
                    r.is_gm && h('span', 'tag accent', 'GM')
                  ),
                  h('td', 'mono muted-note', fmtShortDate(r.last_login_time)),
                  h('td', null,
                    h('div', 'row-actions',
                      state.operations['accounts.detail'] && h('button', {
                        type: 'button', class: 'accent-btn xs',
                        onClick: () => openManager(r.account_ref),
                      }, '管理账号'),
                      h('button', {
                        type: 'button', class: 'ghost-btn xs',
                        onClick: () => ctx.go('rewards', { tab: 'mail', recipient: r.username }),
                      }, '发邮件'),
                      h('button', {
                        type: 'button', class: 'ghost-btn xs',
                        onClick: () => {
                          resetTarget = r;
                          managerSlot.replaceChildren();
                          managedAccountRef = null;
                          drawerSlot.replaceChildren(buildResetDrawer(r, refreshed => {
                            drawerSlot.replaceChildren();
                            if (refreshed) runSearch(true);
                          }));
                        },
                      }, '重置密码'),
                      state.operations['gm.grant'] && (
                        r.is_gm
                          ? h('button', {
                              type: 'button', class: 'danger-btn xs',
                              onClick: async () => {
                                if (!window.confirm(`撤销账号「${r.username}」的游戏内 /gm 权限？`)) return;
                                try {
                                  await api('gm.revoke', { username: r.username });
                                  notify(`已撤销 ${r.username} 的 GM 权限`);
                                  runSearch(true);
                                } catch (err) { notify(err.message); }
                              },
                            }, '撤 GM')
                          : h('button', {
                              type: 'button', class: 'ghost-btn xs',
                              onClick: async () => {
                                if (!window.confirm(`授予账号「${r.username}」游戏内 /gm 管理权限？`)) return;
                                try {
                                  await api('gm.grant', { username: r.username });
                                  notify(`已授予 ${r.username} 游戏内 GM 权限`);
                                  runSearch(true);
                                } catch (err) { notify(err.message); }
                              },
                            }, '授 GM')
                      )
                    )
                  )
                )
              )
            )
          )
        );

        const foot = total > pageSize && exactSelect.value === 'auto'
          ? h('div', 'panel-foot',
              h('span', 'muted-note mono', `共 ${fmtNum(total)} 条`),
              h('div', 'row-actions',
                h('button', {
                  type: 'button', class: 'ghost-btn sm', disabled: offset === 0,
                  onClick: () => { offset = Math.max(0, offset - pageSize); runSearch(true); },
                }, '上一页'),
                h('button', {
                  type: 'button', class: 'ghost-btn sm', disabled: offset + rows.length >= total,
                  onClick: () => { offset += pageSize; runSearch(true); },
                }, '下一页')
              )
            )
          : null;

        tableSlot.replaceChildren(...[head, table, foot].filter(Boolean));
      } catch (err) {
        tableSlot.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
      }
    }

    await runSearch(true);
  }

  async function loadGm() {
    body.replaceChildren(h('p', 'muted-note', '正在读取 GM 名单与审计日志…'));
    try {
      const data = await api('gm.list', { limit: 60 });
      const modeSelect = h('select', { 'aria-label': '授权依据' },
        h('option', { value: 'username' }, '按登录账号'),
        h('option', { value: 'uid' }, '按公开 UID')
      );
      const targetInput = h('input', { type: 'text', class: 'grow mono', placeholder: '输入要授权的登录账号或数字 UID', required: true });
      const grantForm = h('form', 'toolbar',
        modeSelect,
        targetInput,
        h('button', { type: 'submit', class: 'solid-btn sm' }, '授予 /gm 权限')
      );
      grantForm.onsubmit = async e => {
        e.preventDefault();
        const val = targetInput.value.trim();
        if (!val) return;
        try {
          const payload = modeSelect.value === 'uid' ? { uid: Number(val) } : { username: val };
          await api('gm.grant', payload);
          notify('GM 授权已生效');
          loadGm();
        } catch (err) { notify(err.message); }
      };

      const admins = data.administrators || [];
      const grantPanel = h('section', 'panel',
        h('div', 'panel-head',
          h('h2', null, `当前授权管理员（${admins.length} 人）`),
          h('span', 'muted-note', '授权角色可在游戏聊天框使用 /gm announce、/gm mail、/gm give、/gm moonspot 等指令')
        ),
        h('div', 'panel-body', grantForm),
        admins.length === 0
          ? h('div', 'panel-body', h('p', 'muted-note', '当前没有任何玩家拥有游戏内 /gm 权限。'))
          : h('div', 'table-wrap',
              h('table', 'data-table',
                h('thead', null, h('tr', null, h('th', null, '登录账号'), h('th', null, '角色昵称'), h('th', null, '公开 UID'), h('th', null, ''))),
                h('tbody', null,
                  ...admins.map(a =>
                    h('tr', null,
                      h('td', 'mono', a.account || '（本地档案）'),
                      h('td', null, a.nickname || '—'),
                      h('td', 'mono', a.uid ? `UID ${a.uid}` : '—'),
                      h('td', null,
                        h('div', 'row-actions',
                          (a.account || a.uid) && h('button', {
                            type: 'button', class: 'danger-btn xs',
                            onClick: async () => {
                              if (!window.confirm(`确认撤销 ${a.account || ('UID ' + a.uid)} 的 GM 权限？`)) return;
                              try {
                                await api('gm.revoke', a.account ? { username: a.account } : { uid: a.uid });
                                notify('已撤销 GM 权限');
                                loadGm();
                              } catch (err) { notify(err.message); }
                            },
                          }, '撤销权限')
                        )
                      )
                    )
                  )
                )
              )
            )
      );

      const records = data.records || [];
      const auditPanel = h('section', 'panel',
        h('div', 'panel-head',
          h('h2', null, 'GM 指令与权限审计流水'),
          h('span', 'muted-note mono', `最近 ${records.length} 条`)
        ),
        records.length === 0
          ? h('div', 'panel-body', h('p', 'muted-note', '尚无 GM 指令执行记录。'))
          : h('div', 'table-wrap',
              h('table', 'data-table',
                h('thead', null,
                  h('tr', null, h('th', null, '#'), h('th', null, '时间'), h('th', null, '执行者'), h('th', null, '渠道 / 动作'), h('th', null, '结果'), h('th', null, '明细'))
                ),
                h('tbody', null,
                  ...records.map(r =>
                    h('tr', null,
                      h('td', 'mono muted-note', String(r.seq)),
                      h('td', 'mono muted-note', fmtTime(r.time)),
                      h('td', 'mono', r.uid ? `UID ${r.uid}` : '服主控制台'),
                      h('td', 'mono', `${r.source} · ${r.command}`),
                      h('td', null, h('span', `tag ${r.outcome === 'ok' || r.outcome === 'changed' ? 'ok' : ''}`, r.outcome)),
                      h('td', 'mono muted-note', r.detail || '—')
                    )
                  )
                )
              )
            )
      );

      body.replaceChildren(grantPanel, auditPanel);
    } catch (err) {
      body.replaceChildren(h('div', 'alert-banner danger', err.message));
    }
  }

  renderHead();
  if (activeTab === 'gm') await loadGm();
  else await loadDirectory();
}
