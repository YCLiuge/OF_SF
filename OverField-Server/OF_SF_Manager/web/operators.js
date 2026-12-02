import { api, h, notify, state } from './api.js';

export async function renderOperators(mount) {
  const panel = h('section', 'panel panel-body');
  mount.replaceChildren(h('h1', null, '管理员权限'), panel);
  const { accounts, grantable_operations: grantable } = await api('/admin/v1/operators');
  const choice = h('select', { 'aria-label': '选择管理员' },
    ...accounts.map(a => h('option', { value: a.username }, a.username + (a.role === 'root' ? ' · 核心管理员' : ' · 管理员'))));
  const editor = h('div');
  panel.replaceChildren(choice, editor);
  function show() {
    const account = accounts.find(a => a.username === choice.value);
    if (!account || account.role === 'root') {
      editor.replaceChildren(h('p', null, '核心管理员拥有全部权限。普通管理员账号由服主在服务器上创建。'));
      return;
    }
    const selected = new Set(account.operations);
    const groups = new Map();
    for (const name of grantable) {
      const group = name.split('.')[0];
      if (!groups.has(group)) groups.set(group, []);
      const mark = h('input', { type: 'checkbox', checked: selected.has(name), onChange: e => {
        if (e.target.checked) selected.add(name); else selected.delete(name);
      } });
      groups.get(group).push(h('label', null, mark,
        h('span', null, h('strong', 'mono', name), h('br'), state.operations[name]?.description || '')));
    }
    const apply = h('button', { class: 'solid-btn', type: 'button', onClick: async () => {
      apply.disabled = choice.disabled = true;
      try {
        const updated = await api('/admin/v1/operators/permissions',
          { username: account.username, operations: [...selected].sort(), revision: account.revision });
        Object.assign(account, updated);
        notify('权限已保存。该管理员下次登录后使用新权限。');
        show();
      } catch (err) { notify(err.message); }
      finally { apply.disabled = choice.disabled = false; }
    } }, '保存权限');
    editor.replaceChildren(h('p', null, '勾选此账号可以执行的操作。'),
      ...Array.from(groups, ([group, checks]) => h('details', null,
        h('summary', null, group), h('div', 'permissions-grid', ...checks))), apply);
  }
  choice.addEventListener('change', show);
  show();
}

function field(key, spec, required) {
  let input;
  if (spec.enum || spec.type === 'boolean') {
    input = h('select', null, h('option', { value: '' }, '请选择'),
      ...(spec.enum || [true, false]).map(v => h('option', { value: String(v) }, String(v))));
  } else if (['array', 'object'].includes(spec.type)) {
    input = h('textarea', { rows: 3, placeholder: spec.type === 'array' ? '[ … ]' : '{ … }' });
  } else {
    input = h('input', { type: spec.format === 'password' ? 'password' : 'text', autocomplete: 'off' });
  }
  input.required = required;
  input.name = key;
  return h('label', null, key + (required ? ' *' : ''), input);
}

// Only operations returned by the backend are offered here. Narrowly delegated
// accounts can use a single operation without needing an entire dashboard's reads.
export function renderGranted(mount) {
  const operations = Object.entries(state.operations);
  mount.replaceChildren(h('h1', null, '我的管理权限'));
  if (!operations.length) {
    mount.append(h('p', 'panel panel-body', '此账号尚未分配管理权限。请联系核心管理员。'));
    return;
  }
  const choice = h('select', { 'aria-label': '选择管理操作' },
    ...operations.map(([name, spec]) => h('option', { value: name }, name + '　' + spec.description)));
  const form = h('form', 'granted-operation panel panel-body');
  const result = h('pre', { 'aria-live': 'polite' });
  function show() {
    const spec = state.operations[choice.value], schema = spec.inputSchema;
    const fields = Object.entries(schema.properties || {}).map(([key, prop]) =>
      field(key, prop, (schema.required || []).includes(key)));
    form.replaceChildren(h('p', null, spec.description), ...fields,
      h('button', { type: 'submit', class: 'solid-btn' }, spec.readOnly ? '查询' : '执行操作'), result);
    result.textContent = '';
  }
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const name = choice.value, spec = state.operations[name], fields = spec.inputSchema.properties || {};
    const parts = [], query = new URLSearchParams();
    const submit = form.querySelector('[type=submit]');
    try {
      for (const [key, value] of new FormData(form)) {
        if (!value.length) continue;
        const types = [fields[key].type].flat();
        const isString = types.includes('string');
        const wire = isString ? JSON.stringify(value) : value.trim();
        JSON.parse(wire);
        query.set(key, isString ? value : wire);
        parts.push(JSON.stringify(key) + ':' + wire);
      }
      if (!spec.readOnly && !window.confirm('对本区服执行 ' + name + '？')) return;
      submit.disabled = choice.disabled = true;
      const value = spec.readOnly
        ? await api('/admin/v1/operations/' + name + (query.size ? '?' + query : ''), undefined, { method: 'GET' })
        : await api(name, '{' + parts.join(',') + '}', { method: 'POST' });
      result.textContent = JSON.stringify(value, null, 2);
    } catch (error) { result.textContent = error.message; }
    finally { submit.disabled = choice.disabled = false; }
  });
  choice.addEventListener('change', show);
  mount.append(choice, form);
  show();
}
