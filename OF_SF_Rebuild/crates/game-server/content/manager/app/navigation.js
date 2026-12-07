import { el, h, state, svgIcon, LIFECYCLE_LABELS } from '../api.js';
import { ICONS } from './routes.js';
import { installCommands } from './commands.js';

function matchingTab(id, search) {
  const terms = {
    world: [['烟花','fireworks'],['firework','fireworks'],['祈愿','blessings']],
    rewards: [['兑换','codes'],['礼包码','codes'],['图鉴','catalog'],['物品','catalog'],['历史','history']],
    moderation: [['照片','photos']], players: [['gm','gm']],
  };
  return terms[id]?.find(([keyword]) => search.includes(keyword))?.[1];
}

export function installNavigation(router) {
  const commands = installCommands(router);
  const filter = el('filter');
  function draw() {
    const search = filter.value.trim().toLowerCase();
    const sections = new Map();
    for (const route of router.routes()) {
      if (![route.title,route.group,route.description,route.keywords].join(' ').toLowerCase().includes(search)) continue;
      if (!sections.has(route.group)) sections.set(route.group,
        h('div','rail-group',h('div','rail-group-label',route.group)));
      const warning = route.warnFn?.(state.telemetry);
      const count = warning || route.countFn?.(state.telemetry);
      const tab = matchingTab(route.id, search);
      const options = tab && router.canTab(route.id,tab) ? {tab} : {};
      sections.get(route.group).append(h('button',{
        type:'button',class:'rail-item',dataset:{nav:route.id},
        'aria-current':String(route.id === router.current()),
        onClick:()=>router.open(route.id,options),
      }, h('span','rail-item-main',svgIcon(ICONS[route.id] || ICONS.overview,15,'rail-item-ico'),h('span',null,route.title)),
      count > 0 && h('span',warning ? 'rail-badge warn' : 'rail-badge',String(count))));
    }
    el('operations').replaceChildren(...sections.values());
    if (state.identity && !sections.size) el('operations').append(h('p','muted-note','未找到匹配模块'));
  }
  function updateTelemetry(tel) {
    state.telemetry = tel;
    const lifecycle = tel.status?.lifecycle;
    const chip = el('live-pill');
    chip.hidden = false;
    chip.dataset.state = lifecycle === 'running' ? 'ok' : ['stopping','busy'].includes(lifecycle) ? 'warn' : 'bad';
    el('live-pill-text').textContent = (LIFECYCLE_LABELS[lifecycle] || lifecycle || '—')
      + ' · ' + (tel.capacity?.used ?? '—') + '/' + (tel.capacity?.limit ?? '—');
    draw();
  }
  filter.oninput = draw;
  filter.onkeydown = e => { if (e.key === 'Enter') el('operations').querySelector('.rail-item')?.click(); };
  el('live-pill').onclick = () => router.open('overview');
  el('global-refresh').onclick = router.refresh;
  document.addEventListener('keydown', e => {
    if (!state.identity) return;
    if (!el('cmd-modal').hidden) {
      if (e.key === 'Escape') { e.preventDefault(); commands.close(); }
      return;
    }
    const editing = ['INPUT','TEXTAREA','SELECT'].includes(document.activeElement?.tagName);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault(); commands.open();
    } else if (e.key === '/' && !editing && !e.ctrlKey && !e.metaKey) {
      e.preventDefault(); filter.focus(); filter.select();
    } else if (e.key === 'Escape' && !editing && router.current() !== 'overview') {
      router.open('overview');
    }
  });
  return {draw, updateTelemetry, closeCommands:commands.close};
}
