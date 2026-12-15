import { h, fmtTime, notify } from '../../api.js';
import { collectFiles, sendObjects, sizeText, changes } from './mod-files.js';

const button = (text, onClick, style = 'ghost-btn sm') => h('button', { type:'button', class:style, onClick }, text);
const kinds = { host:'宿主', module:'模块', data:'数据', media:'媒体' };
const isCore = f => f.type === 'host' || f.module_id === 'logic_main' || f.path === 'UserLibs/Chat.Client.dll';

export async function mountPublisher(host, ctx) {
  const request = body => ctx.api('mod.publish', body, {signal:ctx.signal});
  const summary = h('div', 'panel-head');
  const work = h('div', 'panel-body mod-stack');
  const log = h('div', 'panel-body world-rows');
  const report = h('p', {class:'muted-note', role:'status', 'aria-live':'polite'});
  const meter = h('progress', {max:1, value:0, hidden:true, 'aria-label':'上传进度'});
  const status = h('div', 'mod-progress', meter, report);
  const display = h('section', 'panel', summary, status, work);
  const history = h('section', 'panel', h('div', 'panel-head', h('h2', null, '发布历史')), log);
  host.replaceChildren(h('div', 'mod-workspace', display, history));
  let current, draft = [], busy = false;
  const diff = () => changes(current?.files ?? [], draft);
  const changed = () => current && diff().size > 0;

  async function run(action) {
    if (busy || ctx.signal.aborted) return;
    busy = display.inert = history.inert = true;
    report.textContent = '';
    report.className = 'muted-note';
    try { await action(); }
    catch (err) {
      if (ctx.signal.aborted) return;
      report.textContent = err.message;
      report.className = 'alert-banner danger';
      notify(err.message, 5500, 'danger');
    } finally {
      busy = display.inert = history.inert = false;
      meter.hidden = true;
    }
  }

  function use(data) {
    current = data;
    draft = data.files.slice();
    draw();
  }

  function reload() {
    if (changed() && !confirm('重新读取将放弃还未发布的文件变更。继续吗？')) return;
    return run(async () => {
      report.textContent = '正在读取当前版本…';
      const data = await request({action:'status'});
      report.textContent = '';
      use(data);
    });
  }

  function restore(sequence) {
    if (changed() && !confirm('用历史版本替换当前草稿？')) return;
    run(async () => {
      const data = await request({action:'status',sequence});
      if (data.sequence !== current.sequence) throw Error('已有新版本，请先重新读取。');
      draft = data.files;
      draw();
      report.textContent = '已载入第 ' + sequence + ' 版。核对差异后，可将它重新发布为新版本。';
      summary.scrollIntoView({block:'center'});
    });
  }

  function select(files) {
    if (!files.length) return;
    run(async () => {
      const next = await collectFiles(draft, files, current.limits, ctx.signal);
      draft = next;
      draw();
      report.textContent = changed() ? '文件已在本机核对，等待发布。' : '所选文件与当前版本一致。';
    });
  }

  function publish() {
    const changeset = diff();
    if (!changeset.size || !confirm('向 ' + current.realm + ' / ' + current.channel + ' 发布 ' +
      changeset.size + ' 处变更？\n启用受管 Mod 的 PC 玩家下次启动会加载此版本的代码。安卓同步兼容表情。')) return;
    run(async () => {
      meter.hidden = false;
      meter.value = 0;
      const files = draft.map(({local, ...meta}) => meta);
      const payload = {action:'publish',base_sequence:current.sequence,files};
      if (new TextEncoder().encode(JSON.stringify(payload)).length > 65536)
        throw Error('文件表超过 64 KiB，请减少文件数量或缩短路径。');
      await sendObjects(request, current, draft, ctx.signal, (sent,total) => {
        meter.value = sent / total;
        report.textContent = '上传变更文件　' + sizeText(sent) + ' / ' + sizeText(total);
      });
      ctx.signal.throwIfAborted();
      report.textContent = '正在验签并切换版本…';
      const saved = await request(payload);
      use(saved);
      report.textContent = '已签发第 ' + saved.sequence + ' 版，资源服务会自动读取新清单。';
      notify(report.textContent);
    });
  }

  function draw() {
    summary.replaceChildren(h('h2', null, current.enabled ?
      current.realm + ' / ' + current.channel + ' · 第 ' + current.sequence + ' 版' : '受管 Mod'),
      button('重新读取', reload));
    history.hidden = !current.enabled;
    if (!current.enabled) {
      work.replaceChildren(h('p', 'muted-note', '此区服尚未启用受管 Mod 发布。'));
      return;
    }
    log.replaceChildren(...current.history.map(row => h('div','world-row',
      h('div','world-row-main', h('strong',null,'第 ' + row.sequence + ' 版'),
        h('p','muted-note',fmtTime(row.issued_at) + ' · ' + row.file_count + ' 个文件')),
      row.sequence === current.sequence ? h('span','tag accent','当前') : button('载入此版', () => restore(row.sequence), 'ghost-btn xs'))));
    const changeset = diff();
    const send = button('签名并发布', publish, 'solid-btn sm');
    send.disabled = changeset.size === 0;
    const input = h('input',{type:'file',multiple:true,hidden:true});
    const folder = h('input',{type:'file',webkitdirectory:true,multiple:true,hidden:true});
    for (const picker of [input,folder]) picker.onchange = () => { select([...picker.files]); picker.value = ''; };
    const actions = h('div','row-actions',input,folder,button('选择文件',()=>input.click()),button('导入目录',()=>folder.click()),send);
    const rows = h('div','world-rows');
    const merged = [...draft, ...current.files.filter(f => changeset.get(f.path) === '移除')];
    for (const file of merged) {
      const label = changeset.get(file.path);
      const removed = label === '移除';
      function remove() {
        draft = draft.filter(f => f.path !== file.path);
        const old = current.files.find(f => f.path === file.path);
        if (label && old) draft.push(old);
        draw();
      }
      rows.append(h('div','world-row',h('div','world-row-main',
        h('div','world-row-title', h('span','tag',kinds[file.type]),
          h('strong',null,file.path),label && h('span','tag accent',label)),
        h('small',{class:'muted-note mono',title:file.sha256},
          [file.module_id, sizeText(file.size), 'SHA-256 ' + file.sha256.slice(0,12)].filter(Boolean).join(' · '))),
        (label || !isCore(file)) && button(removed ? '恢复' : label ? '撤销变更' : '移除',remove,'ghost-btn xs')));
    }
    work.replaceChildren(h('div','panel-head mod-actions',
      h('div',null,h('strong',null,'待发布清单 · ' + draft.length + ' 个文件'),
        h('p','muted-note',changeset.size + ' 处变更 · ' + sizeText(draft.reduce((n,f)=>n+f.size,0)))),actions),
      h('p','muted-note','可替换同名 DLL，添加或替换 PNG、JPG、JPEG 表情。中文图名自动转为兼容编号。导入含 spec.json 和 source 的发布目录可保留模块编号。未选中的文件会保留。'),
      rows);
  }
  summary.replaceChildren(h('h2',null,'受管 Mod'),button('重新读取',reload));
  history.hidden = true;
  await reload();
}
