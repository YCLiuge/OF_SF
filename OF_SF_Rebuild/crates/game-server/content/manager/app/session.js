import { api, el, notify, state } from '../api.js';
import { availableRoutes } from './routes.js';

export function installSession(router, navigation) {
  const form = el('login'), password = el('admin-password'), status = el('login-status');
  const workspaceControls = ['workspace','logout','global-refresh','cmd-trigger'];
  const address = el('server-address');
  address.value = location.origin;

  function leave(message = '') {
    ++state.session;
    state.identity = null;
    state.operations = {};
    state.telemetry = null;
    router.stop();
    navigation.closeCommands();
    password.value = '';
    el('filter').value = '';
    for (const id of [...workspaceControls,'live-pill']) el(id).hidden = true;
    el('connect').hidden = false;
    el('top-crumb').textContent = '管理员登录';
    status.textContent = message;
    notify('');
  }

  async function enter(identity, epoch) {
    const [manifest, schema] = await Promise.all([api('/admin/v1/workbenches'), api('/admin/v1/schema')]);
    if (epoch !== state.session) return;
    const routes = availableRoutes(manifest);
    if (!routes.length) throw Error('此管理账号没有可用的工作台。');
    state.identity = identity;
    state.operations = schema.operations;
    el('rail-meta').textContent = identity.username + ' · ' + (identity.role === 'root' ? '核心管理员' : '管理员');
    status.textContent = '';
    el('connect').hidden = true;
    for (const id of workspaceControls) el(id).hidden = false;
    await router.start(routes);
  }
  async function restore() {
    const epoch = state.session;
    try {
      const identity = await api('/admin/v1/auth/session');
      if (epoch === state.session) await enter(identity, epoch);
    } catch (error) {
      if (epoch === state.session && error.status !== 401) leave(error.message);
    }
  }
  function selectedOrigin() {
    const raw = address.value.trim();
    let url;
    try { url = new URL(raw.includes('://') ? raw : 'http://' + raw); } catch { /* handled below */ }
    const loopback = url && (url.hostname === 'localhost' || url.hostname === '[::1]' || /^127\.\d+\.\d+\.\d+$/.test(url.hostname));
    if (!url || (url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback))
        || url.username || url.password || url.search || url.hash || !['/', '/admin', '/admin/', '/admin/index.html'].includes(url.pathname)) {
      throw Error('请输入 HTTPS 管理地址，或 SSH 转发后的本机回环地址。');
    }
    return url.origin;
  }
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = form.querySelector('[type=submit]');
    if (submit.disabled) return;
    submit.disabled = true;
    const epoch = ++state.session;
    try {
      const origin = selectedOrigin();
      if (origin !== location.origin) {
        password.value = '';
        location.assign(origin + '/admin/');
        return;
      }
      status.textContent = '正在登录…';
      const identity = await api('/admin/v1/auth/login', {
        username:el('admin-username').value.trim(), password:password.value,
      }, {method:'POST'});
      if (epoch !== state.session) return;
      password.value = '';
      await enter(identity, epoch);
    } catch (error) {
      if (epoch === state.session) status.textContent = error.message;
    } finally { submit.disabled = false; }
  });
  el('toggle-password').onclick = () => {
    password.type = password.type === 'password' ? 'text' : 'password';
    const label = password.type === 'text' ? '隐藏' : '显示';
    el('toggle-password').textContent = label;
    el('toggle-password').setAttribute('aria-label', label+'密码');
  };
  el('logout').onclick = async () => {
    if (!router.confirmLeave()) return;
    try { await api('/admin/v1/auth/logout', {}, {method:'POST'}); leave(); }
    catch (error) { if (state.identity) notify(error.message); }
  };
  document.addEventListener('manager-session-ended', () => leave('登录已过期或权限已变更，请重新登录。'));
  let refreshing = false;
  document.addEventListener('manager-permissions-changed', async () => {
    if (refreshing || !state.identity) return;
    refreshing = true;
    try { await restore(); } finally { refreshing = false; }
  });
  window.addEventListener('pageshow', event => { if (event.persisted) restore(); });
  try { sessionStorage.removeItem('of_sf_admin_session_token'); } catch {}
  restore();
}
