import { api, h, fmtNum } from '../../api.js';

export async function render({ body, draft, navigate, reload }) {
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
                              draft.mail.rewards = [...draft.mail.rewards.filter(r => r.id !== it.id), { ...it, quantity: 1 }].slice(0, 16);
                              navigate('mail');
                            },
                          }, '+ 加入邮件'),
                          h('button', {
                            type: 'button', class: 'ghost-btn xs',
                            onClick: () => {
                              draft.codeItem = it;
                              navigate('codes');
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
