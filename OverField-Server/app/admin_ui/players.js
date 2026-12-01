import { api, state, h, fmtNum, fmtTime, fmtShortDate, copyText, notify } from './api.js';

export async function renderPlayers(host, ctx, opts = {}) {
  let activeTab = opts.tab || 'directory';
  let query = opts.query || '';
  let offset = 0;
  const pageSize = 30;
  let resetTarget = null;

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
        h('h1', 'wb-title', '玩家与权限'),
        h('p', 'wb-sub', '检索全服账号角色、重置登录密码、管理游戏内 /gm 指令授权与审计流水')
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
      h('div', { class: 'toolbar', style: undefined },
        h('strong', null, `重置账号密码：${row.username}`),
        h('span', 'tag mono', row.uid ? `UID ${row.uid}` : '未建角色'),
        row.nickname && h('span', 'tag', row.nickname),
        h('span', 'muted-note', '重置后该账号所有未消费登录票与断线重连令牌立即失效。')
      ),
      h('div', 'field-grid',
        h('label', 'field', h('span', null, '新密码 *', showToggle), pw1),
        h('label', 'field', h('span', null, '确认新密码 *'), pw2)
      ),
      h('div', ' preset-chips', submitBtn, cancelBtn)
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
        notify(`已重置「${row.username}」的登录密码，玩家需使用新密码重新登录。`);
        onDone(true);
      } catch (err) {
        notify(err.message);
        submitBtn.disabled = false;
      }
    };
    setTimeout(() => pw1.focus(), 20);
    return form;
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
    const drawerSlot = h('div');
    const tableSlot = h('div', 'panel', h('div', 'panel-body', h('p', 'muted-note', '正在加载玩家名录…')));

    bar.onsubmit = e => {
      e.preventDefault();
      query = searchInput.value.trim();
      offset = 0;
      runSearch();
    };

    body.replaceChildren(bar, drawerSlot, tableSlot);

    async function runSearch() {
      drawerSlot.replaceChildren();
      if (resetTarget) {
        drawerSlot.append(buildResetDrawer(resetTarget, refreshed => {
          drawerSlot.replaceChildren();
          if (refreshed) runSearch();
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
                      h('button', {
                        type: 'button', class: 'ghost-btn xs',
                        onClick: () => ctx.go('rewards', { tab: 'mail', recipient: r.username }),
                      }, '发邮件'),
                      h('button', {
                        type: 'button', class: 'ghost-btn xs',
                        onClick: () => {
                          resetTarget = r;
                          drawerSlot.replaceChildren(buildResetDrawer(r, refreshed => {
                            drawerSlot.replaceChildren();
                            if (refreshed) runSearch();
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
                                  runSearch();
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
                                  runSearch();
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
                  onClick: () => { offset = Math.max(0, offset - pageSize); runSearch(); },
                }, '上一页'),
                h('button', {
                  type: 'button', class: 'ghost-btn sm', disabled: offset + rows.length >= total,
                  onClick: () => { offset += pageSize; runSearch(); },
                }, '下一页')
              )
            )
          : null;

        tableSlot.replaceChildren(...[head, table, foot].filter(Boolean));
      } catch (err) {
        tableSlot.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
      }
    }

    await runSearch();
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
                      h('td', 'mono', r.uid ? `UID ${r.uid}` : '服主宿主'),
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
