import { api, h, notify } from '../../api.js';

export async function render({ header, body, ctx, buildTabs, reload, current }) {
  const heading = h('div', null, h('h1', 'wb-title', '广场烟花'),
    h('p', 'wb-sub', '适用于罗塔花园广场的公共频道，按北京时间执行。'));
  header.replaceChildren(heading, buildTabs());
  body.replaceChildren(h('p', 'muted-note', '正在读取广场烟花设置…'));
  let snapshot;
  try {
    snapshot = await api('fireworks.get', undefined, { snapshot: true });
  } catch (err) {
    if (current()) body.replaceChildren(h('div', 'alert-banner danger', err.message));
    return;
  }
  if (!current()) return;
  const config = snapshot.data || {};
  const mode = h('select', {},
    h('option', { value: 'auto' }, '跟随樱花活动'),
    h('option', { value: 'daily' }, '每日定时'),
    h('option', { value: 'disabled' }, '关闭'));
  mode.value = config.mode || 'auto';
  const start = h('input', { type: 'time', step: '60', value: config.start || '20:00', required: true });
  const length = h('input', { type: 'number', min: '1', max: '10', step: '1', value: config.minutes ?? 10, required: true });
  const timeField = h('label', 'field', h('span', null, '开始时间（北京时间）'), start);
  const durationField = h('label', 'field', h('span', null, '时长（分钟）'), length);
  const note = h('p', 'muted-note');
  const saveBtn = h('button', { type: 'button', class: 'solid-btn sm', disabled: true, onClick: save }, '保存烟花设置');
  const reloadBtn = h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => {
    if (ctx.confirmLeave()) discard();
  } }, '重新读取');
  function renderMode() {
    const scheduled = mode.value === 'daily';
    timeField.style.display = durationField.style.display = scheduled ? '' : 'none';
    start.disabled = length.disabled = !scheduled;
    note.textContent = mode.value === 'auto' ? '樱花活动期间每天 20:00 开始，持续 10 分钟。'
      : mode.value === 'daily' ? '每天按所选时间点放烟花，可跨午夜。' : '广场暂停安排烟花。';
  }
  function discard() { ctx.setDirty(false); reload(); }
  function mark() {
    renderMode();
    saveBtn.disabled = false;
    ctx.setDirty(true, { save, discard });
  }
  async function save() {
    const daily = mode.value === 'daily';
    if (daily && (!start.checkValidity() || !length.checkValidity())) {
      (start.checkValidity() ? length : start).reportValidity();
      return;
    }
    const value = daily ? { mode: 'daily', start: start.value, minutes: length.valueAsNumber }
      : mode.value === 'disabled' ? { mode: 'disabled' } : {};
    saveBtn.disabled = true;
    try {
      await api('fireworks.set', value, { tag: snapshot.tag });
      ctx.setDirty(false);
      notify('广场烟花设置已保存');
      if (current()) await reload();
    } catch (err) {
      notify(err.message);
      saveBtn.disabled = false;
    }
  }
  mode.onchange = start.oninput = length.oninput = mark;
  renderMode();
  header.replaceChildren(heading, buildTabs([reloadBtn, saveBtn]));
  body.replaceChildren(h('div', 'panel', h('div', 'panel-body',
    h('div', 'field-grid', h('label', 'field', h('span', null, '放映安排'), mode), timeField, durationField), note)));
}
