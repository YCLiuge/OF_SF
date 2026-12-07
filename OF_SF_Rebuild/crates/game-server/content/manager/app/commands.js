import { el, h } from '../api.js';
import { PALETTES, applyPalette } from './appearance.js';

export function installCommands(router) {
  let cmdIndex = 0;
  let cmdFiltered = [];
  const shortcuts = [
    ['rewards','mail','投递全服 / 个人游戏邮件','发邮件 群发 补偿 附件 mail'],
    ['rewards','codes','签发限量或继承兑换码','礼包码 口令 兑换码 code'],
    ['rewards','catalog','检索全物品图鉴目录','图鉴 道具 物品 时装 家具 catalog'],
    ['players','gm','游戏内 /gm 授权与安全审计','gm 授权 管理员 审计'],
    ['world','plaza','自定义罗塔广场海上舞台','罗塔 广场 舞台 街机 主题 plaza'],
    ['world','blessings','编排祈愿树排期','祈愿树 复刻 兑换树 blessings'],
    ['moderation','photos','巡检公开照片墙作品','照片墙 截图 下架 photos'],
  ];
  function buildCommandCatalog() {
    const routes = router.routes();
    const commands = routes.map(item => ({ group: '导航至工作台', hint: '工作台',
      label: item.title, keywords: item.keywords, run: () => router.open(item.id) }));
    for (const [route, tab, label, keywords] of shortcuts) {
      const item = routes.find(item => item.id === route);
      if (item && router.canTab(route, tab)) commands.push({group: '高频运维动作', label,
        hint: item.title, keywords, run: () => router.open(route, {tab})});
    }
    commands.push({group:'高频运维动作',label:'立即刷新当前工作台数据',hint:'系统',keywords:'刷新 重载 refresh',run:router.refresh});
    for (const p of PALETTES) commands.push({group:'界面色系与外观',label:'切换主题色系：'+p.name,
      hint:p.short,keywords:'主题 配色 颜色 '+p.name+' '+p.id,run:()=>applyPalette(p.id,true)});
    commands.push({group:'界面色系与外观',label:'切换浅色 / 深色毛玻璃模式',hint:'外观',keywords:'深色 浅色 夜间 light dark',run:()=>el('theme-toggle').click()},
      {group:'界面色系与外观',label:'切换流畅模式 / 毛玻璃渲染特效',hint:'性能',keywords:'流畅 性能 lite glass',run:()=>el('perf-toggle').click()});
    return commands;
  }
  function renderCmdList() {
    const listEl = el('cmd-list');
    const q = (el('cmd-input')?.value || '').trim().toLowerCase();
    const all = buildCommandCatalog();
    cmdFiltered = q
      ? all.filter(c => `${c.label} ${c.group} ${c.hint} ${c.keywords}`.toLowerCase().includes(q))
      : all;
    if (cmdIndex >= cmdFiltered.length) cmdIndex = 0;

    listEl.replaceChildren();
    if (!cmdFiltered.length) {
      listEl.append(h('p', { class: 'muted-note', style: undefined }, '没有匹配的指令或工作台'));
      return;
    }

    let currentGroup = '';
    cmdFiltered.forEach((item, idx) => {
      if (item.group !== currentGroup) {
        currentGroup = item.group;
        listEl.append(h('div', 'cmd-group-title', currentGroup));
      }
      const opt = h('button', {
        type: 'button',
        class: 'cmd-option',
        role: 'option',
        'aria-selected': String(idx === cmdIndex),
        onMouseenter: () => {
          cmdIndex = idx;
          for (const [i, node] of [...listEl.querySelectorAll('.cmd-option')].entries()) {
            node.setAttribute('aria-selected', String(i === cmdIndex));
          }
        },
        onClick: () => {
          closeCmdModal();
          item.run();
        },
      },
        h('span', null, item.label),
        h('small', 'mono', item.hint)
      );
      listEl.append(opt);
    });
  }

  function openCmdModal() {
    if (el('workspace')?.hidden) return;
    const modal = el('cmd-modal');
    const input = el('cmd-input');
    if (!modal || !input) return;
    modal.hidden = false;
    input.value = '';
    cmdIndex = 0;
    renderCmdList();
    input.focus();
  }

  function closeCmdModal() {
    const modal = el('cmd-modal');
    if (modal) modal.hidden = true;
  }

  el('cmd-trigger')?.addEventListener('click', openCmdModal);
  el('cmd-close')?.addEventListener('click', closeCmdModal);
  el('cmd-modal')?.addEventListener('click', e => {
    if (e.target === el('cmd-modal')) closeCmdModal();
  });
  el('cmd-input')?.addEventListener('input', () => {
    cmdIndex = 0;
    renderCmdList();
  });
  el('cmd-input')?.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (cmdFiltered.length) cmdIndex = (cmdIndex + 1) % cmdFiltered.length;
      renderCmdList();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (cmdFiltered.length) cmdIndex = (cmdIndex - 1 + cmdFiltered.length) % cmdFiltered.length;
      renderCmdList();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const chosen = cmdFiltered[cmdIndex];
      if (chosen) {
        closeCmdModal();
        chosen.run();
      }
    } else if (e.key === 'Escape') {
      e.preventDefault();
      closeCmdModal();
    }
  });
  return { open: openCmdModal, close: closeCmdModal };
}
