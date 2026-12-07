/* Shared authenticated API transport, DOM/SVG helpers, toast notifications, and formatters */
export const state = {
  identity: null,
  session: 0,
  operations: {},
  telemetry: null,
};

export const el = id => document.getElementById(id);
export const VIEW_CLOSED = '工作台已关闭';
const SESSION_CLOSED = '会话已结束';

// The router binds workbench reads to a view. Submitted writes run to completion.
let viewSignal;
export function bindView(signal) {
  viewSignal = signal;
}

export function capacityEditorRange() {
  const field = state.operations['capacity.set']?.inputSchema?.properties?.limit;
  return { min: field?.minimum ?? 1, max: field?.maximum ?? 1000000 };
}

const FRIENDLY_ERRORS = {
  invalid_feature_catalog:'素材清单未能发布。请检查服务器目录、文件大小、摘要及 Unity 资源类型。',
  schedule_in_past:'定时发送时间须晚于当前时间。', already_dispatched:'这条横幅已经开始投递，无法撤销。', operation_id_conflict:'本次提交编号已被其他内容使用。',
  forbidden:'当前管理员没有此项权限。', already_exists:'这个管理员账号已存在，请更换账号名。',
  fireworks_overlap: '放映时段重叠，请检查开始和结束时间（包括次日凌晨）。',
  invalid_request: '请检查必填项及输入格式。',
  revision_conflict: '状态已被其他管理员修改，请刷新后再操作。',
  'Incorrect administrator name or password.': '管理员账号或密码不正确。',
  'Too many login attempts. Retry shortly.': '登录尝试过于频繁，请稍后再试。',
  'Operator permissions have changed. Refresh and retry.': '其他核心管理员已修改此账号的权限，请刷新后重试。',
  'Missing permission for this operation.': '当前账号没有执行此操作的权限。',
  'Server state is in use. Stop the server and retry.': '区服正在处理另一项操作，请稍后重试。',
  'Cannot open before the native calendar': '活动开始时间不能早于原表排期。',
  'Cannot close after the native calendar': '活动结束时间不能晚于原表排期。',
  'Activity window is empty': '请检查活动的起止时间（结束须晚于开始）。',
  'Empty blessing tree window': '祈愿树结束时间须在开始时间之后。',
  'Plaza opening must precede closing': '海上舞台的结束时间须晚于开始时间。',
  'Choose one edition of the courtyard dialogue': '幽冥庭院的首期与复刻共用剧情，请仅勾选其中一期。',
  'Choose one photo competition at a time': '同一舞台排期只能安排一场摄影比赛。',
  'Choose one battle pass season at a time': '同一舞台排期只能选择一期通行证。',
  'Reward weights must be integer basis points totaling 10000': '奖励组概率合计须精确等于 100%。',
};

function inferTone(text) {
  if (!text) return 'info';
  if (/失败|错误|无效|不一致|拒绝|超限|401|403|500/.test(text)) return 'danger';
  if (/请|至少|冲突|其他操作者|注意|未保存/.test(text)) return 'warn';
  if (/已|成功|完成|恢复|开启|复制/.test(text)) return 'ok';
  return 'info';
}

let toastTimer = null;
export function notify(text, duration = 4200, tone = '') {
  if (text === VIEW_CLOSED || text === SESSION_CLOSED) return;
  const box = document.getElementById('toast');
  const span = document.getElementById('status');
  if (!box || !span) return;
  clearTimeout(toastTimer);
  span.textContent = text || '';
  box.dataset.tone = tone || inferTone(text);
  box.hidden = !text;
  if (text && duration > 0) {
    toastTimer = setTimeout(() => { box.hidden = true; }, duration);
  }
}

document.addEventListener('click', e => {
  if (e.target?.id === 'toast-close') {
    const box = document.getElementById('toast');
    if (box) box.hidden = true;
    clearTimeout(toastTimer);
  }
});

export async function api(name, payload, options = {}) {
  const epoch = state.session;
  const spec = state.operations[name];
  const readOnly = options.method ? options.method === 'GET' : (spec ? spec.readOnly : payload === undefined);
  const method = readOnly ? 'GET' : 'POST';
  const workbenchRequest = spec || name.startsWith('/admin/v1/operations/') || name === '/admin/v1/operators';
  const owner = options.signal ?? (workbenchRequest ? viewSignal : undefined);
  const signal = readOnly ? owner : undefined;
  let path = name.startsWith('/') ? name : '/admin/v1/operations/' + name;

  if (readOnly && payload && typeof payload === 'object') {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(payload)) {
      if (v !== undefined && v !== null && v !== '') {
        const propType = spec?.inputSchema?.properties?.[k]?.type;
        q.set(k, propType === 'string' ? String(v) : JSON.stringify(v));
      }
    }
    const qs = q.toString();
    if (qs) path += '?' + qs;
  }

  const headers = {};
  if (options.tag) headers['If-Match'] = options.tag;
  let body;
  if (!readOnly) {
    headers['Content-Type'] = 'application/json';
    body = typeof payload === 'string' ? payload : JSON.stringify(payload ?? {});
  }

  let response, data;
  for (const delay of [0, 150, 400, 750]) {
    if (delay) await new Promise(r => setTimeout(r, delay));
    if (epoch !== state.session) throw Error(SESSION_CLOSED);
    signal?.throwIfAborted();
    response = await fetch(path, { method, headers, body, signal, credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
    data = await response.json();
    signal?.throwIfAborted();
    if (method !== 'GET' || data.error?.code !== 'state_busy') break;
  }
  if (epoch !== state.session) throw Error(SESSION_CLOSED);
  if (!response.ok || !data.ok) {
    if (response.status === 401 && state.identity) document.dispatchEvent(new Event('manager-session-ended'));
    if (response.status === 403 && state.identity) document.dispatchEvent(new Event('manager-permissions-changed'));
    if (owner?.aborted) throw Error(VIEW_CLOSED);
    const raw = data.error?.message;
    if (response.status === 412 || data.error?.code === 'config_changed') {
      throw Error('配置已被其他操作者修改，请点击「重新读取」后再试。');
    }
    throw Object.assign(new Error(FRIENDLY_ERRORS[raw] || raw || 'HTTP ' + response.status), { status: response.status });
  }
  return options.snapshot ? { data: data.result, tag: response.headers.get('ETag') } : data.result;
}

export function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    if (typeof attrs === 'string') {
      node.className = attrs;
    } else {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k === 'checked' || k === 'disabled' || k === 'readOnly' || k === 'required' || k === 'hidden') node[k] = Boolean(v);
        else if (k === 'value') node.value = String(v);
        else if (v === true) node.setAttribute(k, '');
        else node.setAttribute(k, String(v));
      }
    }
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const SVG_NS = 'http://www.w3.org/2000/svg';
export function svgIcon(paths, size = 15, cls = '') {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.5');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  if (cls) svg.setAttribute('class', cls);
  for (const d of (Array.isArray(paths) ? paths : [paths])) {
    const p = document.createElementNS(SVG_NS, 'path');
    p.setAttribute('d', d);
    svg.appendChild(p);
  }
  return svg;
}

export const fmtNum = v => (v === undefined || v === null ? '—' : Number(v).toLocaleString('zh-CN'));

export function fmtBytes(bytes) {
  if (!bytes || bytes <= 0) return '0 B';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KiB';
  return (bytes / 1048576).toFixed(2) + ' MiB';
}

export function fmtDuration(sec) {
  if (sec === undefined || sec === null) return '—';
  const s = Math.max(0, Math.floor(sec));
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60), hr = Math.floor(m / 60), d = Math.floor(hr / 24);
  if (d > 0) return `${d}d ${hr % 24}h`;
  if (hr > 0) return `${hr}h ${m % 60}m`;
  return `${m}m ${s % 60}s`;
}

export function fmtTime(val) {
  if (!val) return '—';
  if (typeof val === 'number') {
    if (val <= 1700000000) return '首次建角前';
    const ms = val < 1e11 ? val * 1000 : val;
    return new Date(ms).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
  }
  return String(val);
}

export function fmtShortDate(val) {
  if (!val) return '—';
  if (typeof val === 'number') {
    if (val <= 1700000000) return '未进图';
    const ms = val < 1e11 ? val * 1000 : val;
    return new Date(ms).toLocaleString('zh-CN', {
      timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
    });
  }
  return String(val).slice(0, 16);
}

export function fmtPlayerActivity(player) {
  if (player.last_active_time) return fmtShortDate(player.last_active_time);
  return player.uid ? '暂无记录' : '未进图';
}

export function beijingOffsetWindow(days) {
  const now = new Date(Date.now() + 8 * 3600 * 1000);
  const end = new Date(now.getTime() + days * 86400 * 1000);
  const iso = d => d.toISOString().slice(0, 19).replace('T', ' ');
  return [iso(now), iso(end)];
}

export async function copyText(text, label = '已复制到剪贴板') {
  try {
    await navigator.clipboard.writeText(String(text));
    notify(label, 2200, 'ok');
  } catch {
    notify('复制失败，请手动选中复制', 3000, 'warn');
  }
}

export const LIFECYCLE_LABELS = {
  running: '运行中',
  stopping: '正在停服',
  stopped: '已停服',
  busy: '维护占用',
  uninitialized: '未初始化',
  stale: '异常退出',
};
