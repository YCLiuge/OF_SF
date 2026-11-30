/* Shared authenticated API transport, DOM helpers, and formatters */
export const state = {
  token: '',
  session: 0,
  operations: {},
  telemetry: null,
};

const FRIENDLY_ERRORS = {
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

let toastTimer = null;
export function notify(text, duration = 4200) {
  const box = document.getElementById('toast');
  const span = document.getElementById('status');
  if (!box || !span) return;
  clearTimeout(toastTimer);
  span.textContent = text || '';
  box.hidden = !text;
  if (text && duration > 0) {
    toastTimer = setTimeout(() => { box.hidden = true; }, duration);
  }
}

export async function api(name, payload, options = {}) {
  const epoch = state.session;
  const spec = state.operations[name];
  const readOnly = options.method ? options.method === 'GET' : (spec ? spec.readOnly : payload === undefined);
  const method = readOnly ? 'GET' : 'POST';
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

  const headers = { Authorization: 'Bearer ' + state.token };
  if (options.tag) headers['If-Match'] = options.tag;
  let body;
  if (!readOnly) {
    headers['Content-Type'] = 'application/json';
    body = typeof payload === 'string' ? payload : JSON.stringify(payload ?? {});
  }

  let response, data;
  for (const delay of [0, 150, 400, 750]) {
    if (delay) await new Promise(r => setTimeout(r, delay));
    if (epoch !== state.session) throw Error('会话已结束');
    response = await fetch(path, { method, headers, body, credentials: 'omit', cache: 'no-store' });
    data = await response.json();
    if (method !== 'GET' || data.error?.code !== 'state_busy') break;
  }
  if (!response.ok || !data.ok) {
    const raw = data.error?.message;
    if (response.status === 412 || data.error?.code === 'config_changed') {
      throw Error('配置已被其他操作者修改，请点击「重新读取」后再试。');
    }
    throw Error(FRIENDLY_ERRORS[raw] || raw || 'HTTP ' + response.status);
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
  const m = Math.floor(s / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
  if (d > 0) return `${d}d ${h % 24}h`;
  if (h > 0) return `${h}h ${m % 60}m`;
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

export function beijingOffsetWindow(days) {
  const now = new Date(Date.now() + 8 * 3600 * 1000);
  const end = new Date(now.getTime() + days * 86400 * 1000);
  const iso = d => d.toISOString().slice(0, 19).replace('T', ' ');
  return [iso(now), iso(end)];
}

export async function copyText(text, label = '已复制到剪贴板') {
  try {
    await navigator.clipboard.writeText(String(text));
    notify(label, 2200);
  } catch {
    notify('复制失败，请手动选中复制');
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
