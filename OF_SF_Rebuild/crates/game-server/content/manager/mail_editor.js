import { api, state, h, fmtNum, beijingOffsetWindow, copyText, notify } from './api.js';
import { rewardPicker } from './reward_picker.js';

const BUILTIN_CODES = [
  ['OFMONTH', '月卡虚拟权益邮件'],
  ['OFPASS', '当期高级通行证权益'],
  ['OFGEMS', '菱石补给包'],
  ['OFSALE', '商城特惠礼盒'],
];

function randomCode() {
  const alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  return 'OF' + Array.from(bytes, b => alphabet[b % alphabet.length]).join('');
}

export async function renderRewardsHub(host, ctx, opts = {}) {
  let activeTab = opts.tab || 'mail';
  let mailDraft = {
    scope: opts.recipient ? 'account' : 'existing',
    username: opts.recipient || '',
    title: '',
    sender: '区服管理',
    body: '',
    days: 30,
    rewards: [],
  };
  let pendingCodeItem = null;

  const header = h('div', 'wb-header');
  const body = h('div');
  host.replaceChildren(header, body);

  function renderHead() {
    const tabs = h('div', { class: 'seg-tabs', role: 'tablist' },
      ...[
        ['mail', '投递游戏邮件'],
        ['history', '投递历史'],
        ['codes', '兑换码管理'],
        ['catalog', '全物品图鉴'],
      ].map(([id, label]) =>
        h('button', {
          type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === id),
          onClick: () => { activeTab = id; renderHead(); renderTab(); },
        }, label)
      )
    );
    header.replaceChildren(
      h('div', null,
        h('h1', 'wb-title', '邮件与兑换码'),
        h('p', 'wb-sub', '原生游戏邮件编排、全服批次历史、限量/继承兑换码签发与可发放物品检索')
      ),
      tabs
    );
  }

  function renderTab() {
    if (activeTab === 'mail') renderMailComposer();
    else if (activeTab === 'history') renderMailHistory();
    else if (activeTab === 'codes') renderCodesManager();
    else renderItemCatalog();
  }

  function renderMailComposer() {
    let requestId = crypto.randomUUID();
    let submitted = false;
    const picker = rewardPicker('mail', items => {
      mailDraft.rewards = items;
      syncPreview();
    });
    if (mailDraft.rewards.length) picker.setItems(mailDraft.rewards);

    const scopeSelect = h('select', { name: 'scope' },
      h('option', { value: 'account' }, '指定单个玩家账号'),
      h('option', { value: 'existing' }, '全服：当前已注册全体玩家'),
      h('option', { value: 'ongoing' }, '全服：含有效期内新加入玩家')
    );
    scopeSelect.value = mailDraft.scope;

    const userInput = h('input', {
      type: 'text', name: 'username', class: 'mono grow',
      value: mailDraft.username, placeholder: '输入目标登录账号…',
    });
    const quickLookupInput = h('input', { type: 'search', class: 'grow', placeholder: '按昵称 / UID 搜索玩家填入…' });
    const lookupResults = h('div', 'preset-chips');
    const lookupDrawer = h('div', 'drawer',
      h('div', 'toolbar',
        quickLookupInput,
        h('button', {
          type: 'button', class: 'ghost-btn xs',
          onClick: async () => {
            const q = quickLookupInput.value.trim();
            if (!q) return;
            try {
              const res = state.operations['accounts.list']
                ? await api('accounts.list', { query: q, limit: 10 })
                : await api('accounts.find', { field: /^\d+$/.test(q) ? 'uid' : 'nickname', value: q });
              const list = res.accounts || [];
              lookupResults.replaceChildren(
                ...(list.length
                  ? list.map(a => h('button', {
                      type: 'button', class: 'ghost-btn xs',
                      onClick: () => {
                        userInput.value = a.username;
                        mailDraft.username = a.username;
                        lookupDrawer.hidden = true;
                        syncPreview();
                      },
                    }, `${a.nickname || '未建角'} · ${a.username}${a.uid ? ' (UID ' + a.uid + ')' : ''}`))
                  : [h('span', 'muted-note', '未找到匹配玩家')])
              );
            } catch (err) { notify(err.message); }
          },
        }, '搜索'),
        h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { lookupDrawer.hidden = true; } }, '收起')
      ),
      lookupResults
    );
    lookupDrawer.hidden = true;

    const accountRow = h('div', 'field span-2',
      h('span', null, '收件玩家登录账号 *',
        h('button', {
          type: 'button', class: 'ghost-btn xs',
          onClick: () => { lookupDrawer.hidden = !lookupDrawer.hidden; if (!lookupDrawer.hidden) quickLookupInput.focus(); },
        }, '按昵称 / UID 查找')
      ),
      userInput,
      lookupDrawer
    );

    const daysInput = h('input', { type: 'number', name: 'days', class: 'mono', min: '1', max: '365', value: String(mailDraft.days), required: true });
    const titleInput = h('input', { type: 'text', name: 'title', maxLength: '100', value: mailDraft.title, placeholder: '例如：周末维护补偿与补给', required: true });
    const senderInput = h('input', { type: 'text', name: 'sender', maxLength: '50', value: mailDraft.sender, required: true });
    const bodyInput = h('textarea', { name: 'body', rows: '5', maxLength: '2000', placeholder: '输入游戏内信件正文（支持换行，最长 2000 字）…', required: true }, mailDraft.body);

    const previewTitle = h('strong', null);
    const previewMeta = h('span', 'muted-note mono');
    const previewBody = h('div', 'mail-preview-body');
    const previewRewards = h('div', 'pill-cloud');

    function syncScope() {
      const single = scopeSelect.value === 'account';
      accountRow.hidden = !single;
      userInput.required = single;
      mailDraft.scope = scopeSelect.value;
      syncPreview();
    }
    function syncPreview() {
      mailDraft.username = userInput.value.trim();
      mailDraft.title = titleInput.value;
      mailDraft.sender = senderInput.value;
      mailDraft.body = bodyInput.value;
      mailDraft.days = Number(daysInput.value) || 30;
      previewTitle.textContent = titleInput.value.trim() || '（未填写邮件标题）';
      previewMeta.textContent = `${senderInput.value.trim() || '区服管理'} · 有效期 ${mailDraft.days} 天`;
      previewBody.textContent = bodyInput.value.trim() || '（邮件正文预览）';
      const summary = picker.summary();
      previewRewards.replaceChildren(
        summary ? h('span', 'tag accent', '附件：' + summary) : h('span', 'muted-note', '无物品附件')
      );
    }

    scopeSelect.onchange = syncScope;
    for (const el of [userInput, daysInput, titleInput, senderInput, bodyInput]) el.oninput = syncPreview;

    const sendBtn = h('button', { type: 'submit', class: 'solid-btn' }, '立即投递邮件');
    const resetBtn = h('button', {
      type: 'button', class: 'ghost-btn',
      onClick: () => {
        mailDraft = { scope: 'existing', username: '', title: '', sender: '区服管理', body: '', days: 30, rewards: [] };
        renderMailComposer();
      },
    }, '清空重写');
    const resultBanner = h('div');

    const templateBar = h('div', 'preset-chips',
      h('span', 'muted-note', '快捷信纸模板：'),
      ...[
        ['周末补给', '周末花园补给已送达', '罗塔事务局', '亲爱的队长：\n感谢本周陪伴，已为您备好周末探索补给，祝在罗塔花园旅途愉快！'],
        ['维护补偿', '区服例行维护补偿通知', '区服管理', '亲爱的队长：\n区服例行更新与维护已完成，特奉上维护心意补给，感谢您的耐心等待。'],
        ['节庆贺礼', '特别庆典纪念贺礼', '樱庭庆典筹备组', '亲爱的队长：\n广场庆典现已开启，换上心仪装扮前往舞台打卡吧！随信附上纪念贺礼。'],
      ].map(([label, tTitle, tSender, tBody]) =>
        h('button', {
          type: 'button',
          class: 'ghost-btn xs',
          onClick: () => {
            titleInput.value = tTitle;
            senderInput.value = tSender;
            bodyInput.value = tBody;
            syncPreview();
            notify(`已套用「${label}」信件模板`, 1800, 'ok');
          },
        }, label)
      )
    );

    const formPanel = h('form', 'panel',
      h('div', 'panel-head',
        h('h2', null, '撰写游戏邮件'),
        h('span', 'muted-note mono', `幂等批次 ${requestId.slice(0, 8)}`)
      ),
      h('div', 'panel-body',
        resultBanner,
        templateBar,
        h('div', 'field-grid',
          h('label', 'field', h('span', null, '投递范围'), scopeSelect),
          h('label', 'field', h('span', null, '邮件有效期（天）'), daysInput),
          accountRow,
          h('label', 'field', h('span', null, '邮件标题 *'), titleInput),
          h('label', 'field', h('span', null, '发件人署名 *'), senderInput),
          h('label', 'field span-2', h('span', null, '信件正文 *'), bodyInput)
        ),
        h('div', 'mail-preview',
          h('div', 'mail-preview-head', previewTitle, previewMeta),
          previewBody,
          previewRewards
        )
      ),
      h('div', 'panel-foot',
        h('span', 'muted-note', '投递后在线玩家回城或重开信箱即可收取附件。'),
        h('div', 'row-actions', resetBtn, sendBtn)
      )
    );

    formPanel.onsubmit = async e => {
      e.preventDefault();
      if (submitted) return;
      const targetDesc = scopeSelect.value === 'account' ? `账号「${userInput.value.trim()}」` : scopeSelect.selectedOptions[0].textContent;
      const att = picker.summary();
      if (!window.confirm(`确认向 ${targetDesc} 投递邮件「${titleInput.value.trim()}」？${att ? '\n附件：' + att : '\n（无附件）'}`)) return;
      sendBtn.disabled = true;
      try {
        const payload = {
          request_id: requestId,
          scope: scopeSelect.value,
          title: titleInput.value.trim(),
          sender: senderInput.value.trim(),
          body: bodyInput.value,
          days: Number(daysInput.value) || 30,
          rewards: picker.values(),
        };
        if (scopeSelect.value === 'account') payload.username = userInput.value.trim();
        const res = await api('mail.send', payload);
        submitted = true;
        sendBtn.textContent = '已投递';
        resultBanner.replaceChildren(
          h('div', { class: 'alert-banner ok', style: undefined },
            `邮件已登记投递（批次 #${res.id}，当时覆盖 ${res.recipients_at_issue} 名玩家）。 `,
            h('button', {
              type: 'button', class: 'ghost-btn xs',
              onClick: () => {
                mailDraft = { scope: scopeSelect.value, username: '', title: '', sender: senderInput.value, body: '', days: 30, rewards: [] };
                renderMailComposer();
              },
            }, '再写一封')
          )
        );
        notify(`邮件批次 #${res.id} 已投递`);
      } catch (err) {
        notify(err.message);
        sendBtn.disabled = false;
      }
    };

    syncScope();
    body.replaceChildren(h('div', 'grid-mail', formPanel, picker.host));
  }

  async function renderMailHistory() {
    let before = null;
    const hostPanel = h('section', 'panel', h('div', 'panel-body', h('p', 'muted-note', '正在加载投递记录…')));
    body.replaceChildren(hostPanel);

    async function load() {
      try {
        const res = await api('mail.list', { limit: 40, before: before || undefined, include_names: true });
        const batches = res.batches || [];
        const names = res.item_names || {};
        const scopeMap = { existing: '当时全体玩家', ongoing: '含有效期内新玩家' };

        const head = h('div', 'panel-head',
          h('h2', null, '历史邮件批次'),
          h('div', 'row-actions',
            before && h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { before = null; load(); } }, '返回最新'),
            h('button', { type: 'button', class: 'ghost-btn xs', onClick: load }, '刷新')
          )
        );

        if (!batches.length) {
          hostPanel.replaceChildren(head, h('div', 'panel-body', h('p', 'muted-note', '暂无游戏邮件投递记录。')));
          return;
        }

        const table = h('div', 'table-wrap',
          h('table', 'data-table',
            h('thead', null,
              h('tr', null, h('th', null, '批次'), h('th', null, '标题与正文'), h('th', null, '收件范围'), h('th', null, '当时人数'), h('th', null, '附件明细'), h('th', null, ''))
            ),
            h('tbody', null,
              ...batches.map(b => {
                const rewardStr = (b.rewards || []).map(r => `${names[r.item] || ('#' + r.item)} × ${fmtNum(r.quantity)}`).join('、') || '无附件';
                return h('tr', null,
                  h('td', 'mono muted-note', `#${b.id}`),
                  h('td', null,
                    h('strong', null, b.title),
                    h('details', null, h('summary', 'muted-note', '展开正文'), h('p', { class: 'muted-note', style: undefined }, b.body))
                  ),
                  h('td', null, b.scope === 'account' ? h('span', 'tag mono', b.username) : h('span', 'tag accent', scopeMap[b.scope] || b.scope)),
                  h('td', 'mono', fmtNum(b.recipients_at_issue)),
                  h('td', 'muted-note', rewardStr),
                  h('td', null,
                    h('button', {
                      type: 'button', class: 'ghost-btn xs',
                      onClick: () => {
                        mailDraft = {
                          scope: b.scope,
                          username: b.username || '',
                          title: b.title,
                          sender: b.sender || '区服管理',
                          body: b.body,
                          days: 30,
                          rewards: (b.rewards || []).map(r => ({ id: r.item, name: names[r.item] || `物品 ${r.item}`, quantity: r.quantity, maximum: 1000000 })),
                        };
                        activeTab = 'mail';
                        renderHead();
                        renderTab();
                      },
                    }, '复用模板')
                  )
                );
              })
            )
          )
        );

        const foot = batches.length === 40
          ? h('div', 'panel-foot',
              h('span', 'muted-note', '按批次倒序排列'),
              h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { before = batches.at(-1).id; load(); } }, '加载更早批次')
            )
          : null;

        hostPanel.replaceChildren(...[head, table, foot].filter(Boolean));
      } catch (err) {
        hostPanel.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
      }
    }
    await load();
  }

  async function renderCodesManager() {
    const picker = rewardPicker('codes');
    if (pendingCodeItem) {
      picker.addItem(pendingCodeItem, 1);
      pendingCodeItem = null;
    }

    const codeInput = h('input', {
      type: 'text', name: 'code', class: 'mono grow', maxLength: '48',
      placeholder: '例如 ROTA2026（仅限字母数字 _ -）', required: true,
    });
    const kindSelect = h('select', { name: 'kind' },
      h('option', { value: 'redemption' }, '普通全服兑换码'),
      h('option', { value: 'inherit' }, '继承奖励专属码')
    );
    const quotaInput = h('input', { type: 'number', class: 'mono', min: '0', max: '10000000', value: '0', required: true });
    const expiryInput = h('input', { type: 'datetime-local', class: 'mono', step: '1' });

    const setExpiryDays = days => {
      if (!days) { expiryInput.value = ''; return; }
      const [, end] = beijingOffsetWindow(days);
      expiryInput.value = end.replace(' ', 'T');
    };

    const issueBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '签发兑换码');
    const listSlot = h('section', 'panel', h('div', 'panel-body', h('p', 'muted-note', '正在加载已发行兑换码…')));

    const createForm = h('form', 'panel',
      h('div', 'panel-head',
        h('h2', null, '签发新兑换码'),
        h('button', { type: 'button', class: 'ghost-btn xs mono', onClick: () => { codeInput.value = randomCode(); } }, '随机生成口令')
      ),
      h('div', 'panel-body',
        h('div', 'field-grid',
          h('label', 'field', h('span', null, '兑换口令 *'), codeInput),
          h('label', 'field', h('span', null, '口令类型'), kindSelect),
          h('label', 'field', h('span', null, '总名额上限（0 表示不限人数）'), quotaInput),
          h('div', 'field',
            h('span', null, '到期时间（北京时间，留空永不过期）'),
            expiryInput,
            h('div', 'preset-chips',
              ...[ [7, '+7天'], [30, '+30天'], [90, '+90天'], [0, '永不过期'] ].map(([d, label]) =>
                h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => setExpiryDays(d) }, label)
              )
            )
          )
        )
      ),
      h('div', 'panel-foot',
        h('span', 'muted-note', '内置常驻权益码：' + BUILTIN_CODES.map(([c, d]) => `${c} (${d})`).join(' · ')),
        issueBtn
      )
    );

    createForm.onsubmit = async e => {
      e.preventDefault();
      const rewards = picker.values();
      if (!rewards.length) {
        notify('请至少选择 1 种兑换码奖励物品');
        return;
      }
      const code = codeInput.value.trim().toUpperCase();
      const quota = Number(quotaInput.value) || 0;
      const expires_at = expiryInput.value ? expiryInput.value.replace('T', ' ') + (expiryInput.value.length === 16 ? ':00' : '') : null;
      if (!window.confirm(`确认签发兑换码「${code}」（${quota ? '限 ' + quota + ' 人' : '不限名额'}）？\n奖励：${picker.summary()}`)) return;
      issueBtn.disabled = true;
      try {
        const res = await api('codes.issue', { code, kind: kindSelect.value, quota, expires_at, rewards });
        notify(`兑换码 ${res.code} 已签发`);
        codeInput.value = '';
        picker.clear();
        await loadCodes();
      } catch (err) {
        notify(err.message);
      } finally {
        issueBtn.disabled = false;
      }
    };

    async function loadCodes() {
      try {
        const res = await api('codes.list', { include_names: true });
        const codes = res.codes || [];
        const names = res.item_names || {};
        const filterInput = h('input', { type: 'search', placeholder: '筛选口令…', 'aria-label': '筛选兑换码' });
        const tbody = h('tbody');

        function drawRows() {
          const q = filterInput.value.trim().toLowerCase();
          const shown = codes.filter(c => c.code.toLowerCase().includes(q));
          tbody.replaceChildren(
            ...(shown.length
              ? shown.map(c => {
                  const rewardStr = Object.entries(c.rewards || {}).map(([id, qty]) => `${names[id] || ('#' + id)} × ${fmtNum(qty)}`).join('、');
                  return h('tr', null,
                    h('td', null,
                      h('strong', 'mono', c.code), ' ',
                      h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => copyText(c.code, `已复制兑换码 ${c.code}`) }, '复制')
                    ),
                    h('td', null, c.kind === 'inherit' ? h('span', 'tag accent', '继承奖励') : h('span', 'tag', '普通兑换')),
                    h('td', null, c.enabled ? h('span', 'tag ok', '启用中') : h('span', 'tag danger', '已停用')),
                    h('td', 'mono', c.quota ? `限 ${fmtNum(c.quota)} 人` : '不限'),
                    h('td', 'mono muted-note', c.expires_at || '长期有效'),
                    h('td', 'muted-note', rewardStr),
                    h('td', null,
                      c.enabled && h('div', 'row-actions',
                        h('button', {
                          type: 'button', class: 'danger-btn xs',
                          onClick: async () => {
                            if (!window.confirm(`确认停用兑换码「${c.code}」？停用后玩家将无法继续兑换。`)) return;
                            try {
                              await api('codes.withdraw', { code: c.code });
                              notify(`已停用兑换码 ${c.code}`);
                              loadCodes();
                            } catch (err) { notify(err.message); }
                          },
                        }, '停用')
                      )
                    )
                  );
                })
              : [h('tr', null, h('td', { colSpan: '7', class: 'muted-note' }, '没有匹配的兑换码记录。'))])
          );
        }
        filterInput.oninput = drawRows;
        drawRows();

        listSlot.replaceChildren(
          h('div', 'panel-head',
            h('h2', null, `已签发兑换码（共 ${codes.length} 个，启用中 ${codes.filter(c => c.enabled).length} 个）`),
            h('div', 'toolbar', filterInput)
          ),
          h('div', 'table-wrap',
            h('table', 'data-table',
              h('thead', null,
                h('tr', null, h('th', null, '口令'), h('th', null, '类型'), h('th', null, '状态'), h('th', null, '名额'), h('th', null, '有效期至'), h('th', null, '奖励内容'), h('th', null, ''))
              ),
              tbody
            )
          )
        );
      } catch (err) {
        listSlot.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
      }
    }

    body.replaceChildren(h('div', 'grid-mail', createForm, picker.host), listSlot);
    await loadCodes();
  }

  async function renderItemCatalog() {
    let channel = 'mail', offset = 0;
    const chSelect = h('select', { 'aria-label': '适用渠道' },
      h('option', { value: 'mail' }, '邮件可发物品'),
      h('option', { value: 'codes' }, '兑换码可发物品')
    );
    const grpSelect = h('select', { 'aria-label': '物品分类' }, h('option', { value: '' }, '全部分类'));
    const qInput = h('input', { type: 'search', class: 'grow', placeholder: '输入物品中文名或数字模板 ID…' });
    const tableSlot = h('div');
    const footSlot = h('div', 'panel-foot');

    const panel = h('section', 'panel',
      h('div', 'panel-head',
        h('div', 'toolbar', chSelect, grpSelect, qInput),
        h('span', 'muted-note', '点击右侧按钮可直接带入邮件或兑换码草稿')
      ),
      tableSlot,
      footSlot
    );
    body.replaceChildren(panel);

    async function load() {
      try {
        const res = await api('rewards.catalog', {
          channel,
          group: grpSelect.value || undefined,
          query: qInput.value.trim() || undefined,
          offset,
        });
        if (grpSelect.options.length === 1) {
          for (const g of res.groups || []) grpSelect.add(new Option(g, g));
        }
        const items = res.items || [];
        const pageSize = res.page_size || 24;
        tableSlot.replaceChildren(
          h('div', 'table-wrap',
            h('table', 'data-table',
              h('thead', null, h('tr', null, h('th', null, '物品 ID'), h('th', null, '物品名称'), h('th', null, '所属分类'), h('th', null, '单次发放上限'), h('th', null, ''))),
              h('tbody', null,
                ...(items.length
                  ? items.map(it =>
                      h('tr', null,
                        h('td', 'mono muted-note', `#${it.id}`),
                        h('td', null, h('strong', null, it.name)),
                        h('td', null, h('span', 'tag', it.group)),
                        h('td', 'mono', fmtNum(it.maximum)),
                        h('td', null,
                          h('div', 'row-actions',
                            h('button', {
                              type: 'button', class: 'ghost-btn xs',
                              onClick: () => {
                                mailDraft.rewards = [...mailDraft.rewards.filter(r => r.id !== it.id), { ...it, quantity: 1 }].slice(0, 16);
                                activeTab = 'mail'; renderHead(); renderTab();
                              },
                            }, '+ 加入邮件'),
                            h('button', {
                              type: 'button', class: 'ghost-btn xs',
                              onClick: () => {
                                pendingCodeItem = it;
                                activeTab = 'codes'; renderHead(); renderTab();
                              },
                            }, '+ 加入兑换码')
                          )
                        )
                      )
                    )
                  : [h('tr', null, h('td', { colSpan: '5', class: 'muted-note' }, '没有符合条件的物品。'))])
              )
            )
          )
        );
        footSlot.replaceChildren(
          h('span', 'muted-note mono', `共 ${fmtNum(res.total)} 种匹配物品（当前 ${res.total ? offset + 1 : 0}–${offset + items.length}）`),
          h('div', 'row-actions',
            h('button', { type: 'button', class: 'ghost-btn sm', disabled: offset === 0, onClick: () => { offset = Math.max(0, offset - pageSize); load(); } }, '上一页'),
            h('button', { type: 'button', class: 'ghost-btn sm', disabled: offset + items.length >= res.total, onClick: () => { offset += pageSize; load(); } }, '下一页')
          )
        );
      } catch (err) {
        tableSlot.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
      }
    }

    chSelect.onchange = () => { channel = chSelect.value; grpSelect.replaceChildren(new Option('全部分类', '')); offset = 0; load(); };
    grpSelect.onchange = () => { offset = 0; load(); };
    let t = null;
    qInput.oninput = () => { clearTimeout(t); t = setTimeout(() => { offset = 0; load(); }, 160); };
    await load();
  }

  renderHead();
  renderTab();
}
