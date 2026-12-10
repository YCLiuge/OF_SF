import { api, h, notify, state } from '../../api.js';
import { groupTitle, operationTitle } from '../../operation-labels.js';

function descendantsLosing(accounts, parent, lost) {
  const children = new Map();
  for (const account of accounts) {
    if (!children.has(account.delegated_by)) children.set(account.delegated_by, []);
    children.get(account.delegated_by).push(account);
  }
  const pending = [[parent, lost]], affected = [];
  while (pending.length) {
    const [from, removed] = pending.pop();
    for (const child of children.get(from) || []) {
      const inherited = removed.filter(p => child.operations.includes(p) && !child.direct_permissions?.includes(p));
      if (inherited.length) { affected.push(child.username); pending.push([child.username, inherited]); }
    }
  }
  return affected;
}

function permissions(names, initial, onChange, direct = []) {
  const selected = new Set(initial);
  const tree = h('div', 'permissions-tree');
  const count = h('output', 'tag');
  const search = h('input', { type: 'search', 'aria-label': '筛选权限', placeholder: '搜索权限或模块' });
  const groups = new Map();
  for (const name of names) {
    const group = groupTitle(name);
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(name);
  }
  function update() { count.textContent = '已选 ' + selected.size + ' 项'; }
  function draw() {
    const query = search.value.trim().toLowerCase();
    const nodes = [];
    for (const [group, items] of groups) {
      const matches = items.filter(name => (group + ' ' + operationTitle(name) + ' ' + name).toLowerCase().includes(query));
      if (!matches.length) continue;
      const section = h('details', null, h('summary', null, group),
        h('div', 'permissions-grid', ...matches.map(name => {
          const mark = h('input', {
            type: 'checkbox', checked: selected.has(name), onChange: () => {
              if (mark.checked) selected.add(name); else selected.delete(name);
              update(); onChange?.();
            }
          });
          return h('label', { dataset: { permission: name } }, mark, h('span', null, operationTitle(name)),
            direct.includes(name) ? h('small', 'tag', 'root 直接授权') : null);
        })));
      section.open = !!query || names.length <= 5;
      nodes.push(section);
    }
    tree.replaceChildren(...(nodes.length ? nodes : [h('p', 'muted-note', '没有匹配的权限。')]));
  }
  search.oninput = draw; draw(); update();
  return {
    node: h('div', 'permission-picker', h('div', 'toolbar', search, count), tree), selected,
    reset() { selected.clear(); search.value = ''; draw(); update(); }
  };
}

export async function renderOperators(mount, ctx, opts = {}) {
  const root = state.identity?.role === 'root';
  const { accounts, can_create: canCreate, grantable_operations: grantable } = await ctx.api('/admin/v1/operators');
  const choice = h('select', { 'aria-label': '选择管理员' }, ...accounts.map(account => h('option', { value: account.username },
    account.username + (account.role === 'root' ? ' · 核心管理员' : ''))));
  const picker = h('label', 'operator-choice', root ? '管理账号' : '我创建的账号', choice);
  const editor = h('div', 'operator-editor');
  const createBox = h('details', 'operator-create');
  const username = h('input', { name: 'username', required: true, autocomplete: 'off', minLength: 3, maxLength: 40 });
  const password = h('input', { name: 'password', type: 'password', required: true, autocomplete: 'new-password', minLength: 8, maxLength: 128 });
  const initial = permissions(grantable, []);
  const initialBox = h('details', 'initial-grants', h('summary', null, '设置初始权限'), initial.node);
  const submit = h('button', { type: 'submit', class: 'solid-btn' }, '创建管理员');
  const error = h('p', { role: 'status', class: 'form-feedback' });
  const create = h('form', 'granted-operation', h('div', 'op-fields', h('label', null, '新管理员账号', username), h('label', null, '初始密码', password)),
    initialBox, h('div', 'op-submit', submit), error);
  create.onsubmit = async e => {
    e.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true; error.textContent = '';
    try {
      const account = await api('/admin/v1/operators', {
        username: username.value.trim(), password: password.value, operations: [...initial.selected].sort(),
      }, { method: 'POST' });
      if (!mount.isConnected) return;
      accounts.push(account);
      choice.append(h('option', { value: account.username }, account.username));
      choice.value = account.username;
      create.reset(); initial.reset(); initialBox.open = false; createBox.open = false;
      ctx.setDirty(false); draw(); choice.focus(); notify('管理员 ' + account.username + ' 已创建。');
    } catch (err) { error.textContent = err.message; }
    finally { submit.disabled = false; }
  };
  createBox.append(h('summary', null, '新建管理员'), create);
  createBox.open = canCreate && (!!opts.create || !accounts.length);
  let displayed;
  let deleting = false;
  function draw() {
    displayed = choice.value;
    picker.hidden = !accounts.length;
    const account = accounts.find(a => a.username === displayed);
    editor.replaceChildren();
    if (!account) return;
    if (account.role === 'root') { editor.append(h('p', null, '核心管理员拥有全部区服管理权限。')); return; }
    const deleteButton = account.can_delete && h('button', {
      type: 'button', class: 'danger-btn', onClick: async () => {
        if (deleting || choice.disabled || submit.disabled || !ctx.confirmLeave() ||
            !window.confirm('删除管理员「' + account.username + '」？其登录会话将失效，下级会失去从该账号继承的权限。')) return;
        ctx.setDirty(false);
        deleting = deleteButton.disabled = choice.disabled = submit.disabled = true;
        try {
          const result = await api('/admin/v1/operators/delete', { username: account.username, revision: account.revision });
          if (!mount.isConnected) return;
          const selectedIndex = choice.selectedIndex;
          accounts.splice(accounts.indexOf(account), 1);
          choice.remove(selectedIndex);
          notify('已删除管理员 ' + account.username + '。' + (result.affected_descendants
            ? '已收回 ' + result.affected_descendants + ' 个下级账号继承的权限。' : ''));
          if (root) {
            const fresh = await ctx.api('/admin/v1/operators');
            for (const updated of fresh.accounts) {
              const old = accounts.find(a => a.username === updated.username);
              if (old) Object.assign(old, updated);
            }
          }
        } catch (err) { notify(err.message); }
        finally {
          deleting = deleteButton.disabled = choice.disabled = submit.disabled = false;
          if (mount.isConnected) draw();
        }
      }
    }, '删除管理员');
    if (!root) {
      editor.append(account.operations.length
        ? h('ul', 'permission-summary', ...account.operations.map(name => h('li', null, operationTitle(name))))
        : h('p', 'muted-note', '此账号尚未分配操作权限。'));
      if (deleteButton) editor.append(h('div', 'op-submit', deleteButton));
      return;
    }
    async function save() {
      if (apply.disabled || deleting) return;
      apply.disabled = choice.disabled = true;
      try {
        const next = await api('/admin/v1/operators/permissions', {
          username: account.username, operations: [...perms.selected].sort(), revision: account.revision
        });
        if (!mount.isConnected) return;
        Object.assign(account, next); ctx.setDirty(false);
        notify('已保存 ' + account.username + ' 的权限。' + (next.affected_descendants ? '同步收回 ' + next.affected_descendants + ' 个下级账号的对应权限。' : ''));
        if (next.affected_descendants) {
          const fresh = await ctx.api('/admin/v1/operators');
          for (const updated of fresh.accounts) {
            const previous = accounts.find(a => a.username === updated.username);
            if (previous) Object.assign(previous, updated);
          }
        }
        draw();
      } catch (err) { notify(err.message); apply.disabled = false; }
      finally { choice.disabled = false; }
    }
    const apply = h('button', { type: 'button', class: 'solid-btn', disabled: true, onClick: save }, '保存权限');
    const preview = h('p', { class: 'muted-note', 'aria-live': 'polite' });
    const perms = permissions(grantable, account.operations, () => {
      const dirty = perms.selected.size !== account.operations.length || account.operations.some(p => !perms.selected.has(p));
      const lost = account.operations.filter(p => !perms.selected.has(p));
      const affected = lost.length ? descendantsLosing(accounts, account.username, lost) : [];
      preview.textContent = affected.length ? '将同时收回 ' + affected.length + ' 个下级账号的对应权限：' + affected.slice(0, 6).join('、') + (affected.length > 6 ? ' 等' : '') : '';
      apply.disabled = !dirty;
      ctx.setDirty(dirty, { save, discard: () => { ctx.setDirty(false); draw(); } });
    }, account.direct_permissions);
    editor.append(h('h2', null, account.username + ' 的权限'));
    if (account.delegated_by) editor.append(h('p', 'muted-note', '授权上级为 ' + account.delegated_by + '。超出上级范围的单项权限由 root 直接授予。'));
    editor.append(perms.node, preview, h('div', 'op-submit', deleteButton || null, apply));
  }
  choice.onchange = () => { if (!ctx.confirmLeave()) { choice.value = displayed; return; } draw(); };
  createBox.addEventListener('toggle', () => {
    if (createBox.open && !ctx.confirmLeave()) createBox.open = false;
    else if (createBox.open && displayed) draw();
  });
  mount.replaceChildren(h('h1', 'wb-title', '管理员权限'), h('section', 'panel panel-body',
    canCreate ? createBox : null, picker, editor,
    !canCreate && !accounts.length ? h('p', 'muted-note', '没有你创建的管理员账号。') : null));
  draw();
  if (opts.create && canCreate) username.focus();
}

