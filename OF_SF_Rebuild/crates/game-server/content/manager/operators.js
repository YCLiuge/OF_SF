import { api, h, state } from './api.js';
import { operationTitle, groupTitle } from './operation-labels.js';
import { field, fieldLabel, fieldWire } from './operation-fields.js';

// Only operations returned by the backend are offered here. Narrowly delegated
// accounts can use a single operation without needing an entire dashboard's reads.
export function renderGranted(mount, ctx, opts = {}) {
  const operations = Object.entries(state.operations).filter(([,spec]) => spec.availability !== 'stopped');
  mount.replaceChildren(h('h1', 'wb-title', '管理操作目录'));
  if (!operations.length) {
    mount.append(h('p', 'panel panel-body', '此账号尚未分配管理权限。请联系核心管理员。'));
    return;
  }
  const groups=new Map();
  for (const [name] of operations) {
    const group=groupTitle(name);
    if (!groups.has(group)) groups.set(group,h('optgroup',{label:group}));
    groups.get(group).append(h('option',{value:name},operationTitle(name)));
  }
  const choice = h('select', { 'aria-label': '选择管理操作' }, ...groups.values());
  if (operations.some(([name]) => name === opts.operation)) choice.value = opts.operation;
  const form = h('form', 'granted-operation panel panel-body');
  const result = h('pre');
  const feedback=h('p',{role:'status',class:'form-feedback'});
  const detail=h('details',{class:'op-result',hidden:true},h('summary',null,'查看返回数据'),result);
  function show() {
    const spec = state.operations[choice.value], schema = spec.inputSchema;
    const fields = Object.entries(schema.properties || {}).map(([key, prop]) =>
      field(choice.value,key,prop,(schema.required || []).includes(key),
        choice.value === opts.operation ? opts.values?.[key] : undefined));
    form.replaceChildren(h('div','op-heading',h('h2',null,operationTitle(choice.value)),h('span','tag',groupTitle(choice.value))),
      h('div','op-fields',...fields),
      h('div','op-submit',h('button', { type: 'submit', class: 'solid-btn' }, spec.readOnly ? '查询' : operationTitle(choice.value))),
      feedback, detail);
    result.textContent = feedback.textContent = ''; detail.hidden=true; detail.open=false;
    const operationId = form.elements.namedItem('operation_id');
    if (operationId) { operationId.value = crypto.randomUUID().replaceAll('-',''); operationId.readOnly = true; }
  }
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const name = choice.value, spec = state.operations[name], fields = spec.inputSchema.properties || {};
    const parts = [], query = new URLSearchParams();
    const submit = form.querySelector('[type=submit]');
    try {
      for (const [key, value] of new FormData(form)) {
        if (!value.length) continue;
        let wire, queryValue;
        try { ({wire,query:queryValue}=fieldWire(form.elements.namedItem(key),fields[key])); }
        catch { throw Error('请检查「'+fieldLabel(name,key)+'」的输入格式。'); }
        query.set(key,queryValue);
        parts.push(JSON.stringify(key) + ':' + wire);
      }
      if (!spec.readOnly && !window.confirm('对当前区服执行「' + operationTitle(name) + '」？')) return;
      submit.disabled = choice.disabled = true;
      const value = spec.readOnly
        ? await api('/admin/v1/operations/' + name + (query.size ? '?' + query : ''), undefined, { method: 'GET' })
        : await api(name, '{' + parts.join(',') + '}', { method: 'POST' });
      result.textContent = JSON.stringify(value, null, 2);
      feedback.textContent=spec.readOnly ? '查询完成' : operationTitle(name)+'已完成';
      detail.hidden=false; detail.open=spec.readOnly;
      const operationId = form.elements.namedItem('operation_id');
      if (operationId) operationId.value = crypto.randomUUID().replaceAll('-','');
    } catch (error) { result.textContent = ''; detail.hidden=true; feedback.textContent=error.message; }
    finally { submit.disabled = choice.disabled = false; }
  });
  choice.addEventListener('change', show);
  mount.append(h('label','op-picker',h('span',null,'选择管理操作'),choice), form);
  show();
}
