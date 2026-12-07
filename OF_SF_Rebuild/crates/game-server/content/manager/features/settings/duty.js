import { h, state } from '../../api.js';
import { operationTitle } from '../../operation-labels.js';

const sections = [
  ['online', '在线玩家', ['realm.online']], ['bans', '封禁管理', ['accounts.bans', 'accounts.ban', 'accounts.unban']],
  ['maintenance', '维护开关', ['maintenance.get', 'maintenance.set']], ['audit', '操作审计', ['audit.list']],
];
const beijing = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium', hour12: false,
});
const time = t => t == null ? '长期' : beijing.format(Number(t) * 1000);
const button = (label, run) => h('button', { type: 'button', class: 'ghost-btn sm', onClick: run }, label);
function table(columns, rows, empty) {
  if (!rows.length) return h('p', 'muted-note', empty);
  return h('div', 'table-wrap', h('table', 'data-table', h('thead', null,
    h('tr', null, ...columns.map(c => h('th', { scope: 'col' }, c)))),
    h('tbody', null, ...rows.map(r => h('tr', null, ...r.map(c => h('td', null, c ?? '—')))))));
}
export async function renderDuty(host, ctx, opts = {}) {
  const can = name => !!state.operations[name];
  const tabs = sections.filter(([, , ops]) => ops.some(can));
  const tabsEl = h('div', { class: 'seg-tabs', role: 'tablist' });
  const body = h('section', 'panel panel-body');
  host.replaceChildren(h('div', 'wb-header', h('h1', 'wb-title', '在线值班'), tabsEl), body);
  let generation = 0, offset = 0, query = '';
  const openForm = (operation, values) => ctx.go('granted', { operation, values });
  async function show(id) {
    const gen = ++generation;
    tabsEl.replaceChildren(...tabs.map(([key, label]) => h('button', {
      type: 'button', class: 'seg-tab', role: 'tab',
      'aria-selected': String(id === key), onClick: () => show(key)
    }, label)));
    body.setAttribute('aria-busy', 'true');
    body.replaceChildren();
    const put = (...nodes) => { if (gen === generation && !ctx.signal.aborted) body.replaceChildren(...nodes.filter(Boolean)); };
    try {
      if (id === 'online') {
        const size = 40;
        const data = await ctx.api('realm.online', { limit: size, offset, query });
        const search = h('input', { type: 'search', value: query, 'aria-label': '按昵称或 UID 查找在线玩家', placeholder: '昵称或 UID' });
        const filter = h('form', 'toolbar', search, h('button', { type: 'submit', class: 'ghost-btn sm' }, '查找'));
        filter.onsubmit = e => { e.preventDefault(); query = search.value.trim(); offset = 0; show(id); };
        const prev = button('上一页', () => { offset = Math.max(0, offset - size); show(id); });
        const next = button('下一页', () => { offset += size; show(id); });
        prev.disabled = !offset; next.disabled = offset + size >= data.total;
        put(filter, table(['昵称', '玩家 UID', '场景编号', '频道'], data.players.map(p => [p.nickname, p.uid, p.scene, p.channel]), '没有匹配的在线玩家。'),
          h('div', 'toolbar', h('span', 'muted-note', '共 ' + data.total + ' 人'), prev, next));
      } else if (id === 'bans') {
        const actions = h('div', 'toolbar');
        if (can('accounts.ban')) actions.append(button('封禁玩家', () => openForm('accounts.ban')));
        if (can('accounts.unban') && !can('accounts.bans')) actions.append(button('解除封禁', () => openForm('accounts.unban')));
        if (!can('accounts.bans')) { put(actions); return; }
        const { bans } = await ctx.api('accounts.bans', { limit: 200 });
        const release = can('accounts.unban');
        put(actions, table(['登录账号', '玩家 UID', '封禁原因', '解封时间（北京）', ...(release ? ['操作'] : [])],
          bans.map(p => [p.username, p.uid, p.reason, time(p.expires_at), ...(release ? [button('解除封禁', () => openForm('accounts.unban', { account_ref: p.account_ref }))] : [])]),
          '当前没有生效的封禁。'), bans.length === 200 ? h('small', 'muted-note', '显示最近 200 条生效记录。') : null);
      } else if (id === 'maintenance') {
        const current = can('maintenance.get') ? await ctx.api('maintenance.get') : null;
        const status = current ? h('div', 'op-heading', h('h2', null, current.enabled ? '维护中' : '正常开放'),
          current.reason ? h('span', 'muted-note', current.reason) : null) : null;
        const actions = h('div', 'toolbar');
        if (can('maintenance.set')) {
          for (const enabled of [true, false]) if (current?.enabled !== enabled) actions.append(
            button(enabled ? '开启维护' : '结束维护', () => openForm('maintenance.set', { enabled, revision: current?.revision })));
        }
        put(...[status, actions].filter(Boolean));
      } else {
        const { records } = await ctx.api('audit.list', { limit: 100 });
        const outcomes = { enabled: '已开启', disabled: '已关闭', ok: '成功', requested: '已请求', denied: '已拒绝', granted: '已授权', revoked: '已撤销' };
        put(table(['操作时间（北京）', '管理员', '操作', '玩家 UID', '结果', '详情'], records.map(r => [
          time(r.time), r.source, operationTitle(r.command), r.uid_text, outcomes[r.outcome] || r.outcome, r.detail]), '暂无操作记录。'));
      }
    } catch (err) { put(h('p', 'alert-banner danger', err.message)); }
    finally { if (gen === generation) body.setAttribute('aria-busy', 'false'); }
  }
  await show(tabs.find(([id]) => opts.tab === id)?.[0] || tabs[0][0]);
}
