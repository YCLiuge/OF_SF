import { h } from '../../api.js';

const tabs = {
  mail: ['投递游戏邮件', () => import('./compose.js')],
  history: ['投递历史', () => import('./history.js')],
  codes: ['兑换码管理', () => import('./codes.js')],
  catalog: ['全物品图鉴', () => import('./catalog.js')],
};

export async function renderRewardsHub(host, ctx, opts = {}) {
  const draft = { mail: { scope: opts.recipient ? 'account' : 'existing', username: opts.recipient || '',
    title: '', sender: '区服管理', body: '', days: 30, rewards: [] }, codeItem: null };
  let generation = 0;
  async function show(id) {
    if (!Object.hasOwn(tabs, id)) id = 'mail';
    const revision = ++generation;
    const current = () => revision === generation && host.isConnected && !ctx.signal?.aborted;
    const body = h('div');
    const buttons = Object.entries(tabs).map(([key, [title]]) =>
      h('button', { type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(key === id),
        onClick: () => show(key) }, title));
    host.replaceChildren(h('div', 'wb-header', h('div', null, h('h1', 'wb-title', '邮件与兑换码')),
      h('div', { class: 'seg-tabs', role: 'tablist' }, ...buttons)), body);
    try {
      const tab = await tabs[id][1]();
      if (current()) await tab.render({ body, draft, navigate: next => current() && show(next),
        reload: () => current() && show(id) });
    } catch (error) {
      if (current()) body.replaceChildren(h('p', 'alert-banner danger', error.message));
    }
  }
  await show(opts.tab);
}
