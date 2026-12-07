import { api, state, h, fmtTime, copyText, notify } from '../../api.js';

const REPORT_CATEGORIES = ['昵称违规', '聊天违规', '广告刷屏', '欺诈交易', '作弊外挂', '个性签名', '其他举报', '家园摆设', '照片墙作品'];
const CHAT_CHANNELS = ['默认频道', '聊天室', '私聊', '系统', '公告', '队伍', '公会', '喇叭'];
export async function renderModerationHub(host, ctx, opts = {}) {
  let activeTab = opts.tab || 'reports';
  let reportFilter = 'pending';
  let reportBefore = null;
  let photoBefore = null;

  const header = h('div', 'wb-header');
  const body = h('div');
  host.replaceChildren(header, body);

  function renderHead() {
    header.replaceChildren(
      h('div', null,
        h('h1', 'wb-title', '社区内容审核'),
        h('p', 'wb-sub', '处理玩家聊天/昵称/家园/照片墙举报工单，巡检并一键下架违规公开照片')
      ),
      h('div', { class: 'seg-tabs', role: 'tablist' },
        h('button', {
          type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'reports'),
          onClick: () => { activeTab = 'reports'; renderHead(); loadReports(); },
        }, '玩家举报工单'),
        h('button', {
          type: 'button', class: 'seg-tab', role: 'tab', 'aria-selected': String(activeTab === 'photos'),
          onClick: () => { activeTab = 'photos'; renderHead(); loadPhotos(); },
        }, '公开照片墙巡检')
      )
    );
  }

  async function loadReports() {
    const panel = h('section', 'panel', h('div', 'panel-body', h('p', 'muted-note', '正在读取举报工单…')));
    body.replaceChildren(panel);
    try {
      const params = { limit: 40 };
      if (reportBefore) params.before = reportBefore;
      if (reportFilter === 'pending') params.resolved = false;
      else if (reportFilter === 'resolved') params.resolved = true;

      const res = await api('reports.list', params);
      const rows = res.reports || [];

      const filterTabs = h('div', 'seg-tabs',
        ...[
          ['pending', '待处理'],
          ['resolved', '已归档'],
          ['all', '全部工单'],
        ].map(([val, label]) =>
          h('button', {
            type: 'button', class: 'seg-tab', 'aria-selected': String(reportFilter === val),
            onClick: () => { reportFilter = val; reportBefore = null; loadReports(); },
          }, label)
        )
      );

      const head = h('div', 'panel-head',
        filterTabs,
        h('div', 'row-actions',
          reportBefore && h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { reportBefore = null; loadReports(); } }, '返回最新'),
          h('button', { type: 'button', class: 'ghost-btn xs', onClick: loadReports }, '刷新')
        )
      );

      if (!rows.length) {
        panel.replaceChildren(head, h('div', 'panel-body', h('p', 'muted-note', reportFilter === 'pending' ? '当前没有待处理的玩家举报。' : '该筛选条件下暂无举报记录。')));
        return;
      }

      const table = h('div', 'table-wrap',
        h('table', 'data-table',
          h('thead', null,
            h('tr', null, h('th', null, '单号 / 时间'), h('th', null, '类别'), h('th', null, '被举报对象'), h('th', null, '举报人'), h('th', null, '举报理由与现场内容'), h('th', null, '状态'), h('th', null, '操作'))
          ),
          h('tbody', null,
            ...rows.map(r => {
              const photoCode = r.photo_text || (r.photo ? String(r.photo) : '');
              return h('tr', null,
                h('td', 'mono muted-note', `#${r.id}`, h('div', null, fmtTime(r.created))),
                h('td', null,
                  h('span', 'tag', REPORT_CATEGORIES[r.category] || `类别 ${r.category}`),
                  r.category === 1 && h('div', 'muted-note', CHAT_CHANNELS[r.channel] || '')
                ),
                h('td', null,
                  h('strong', null, r.target_name || '未知角色'),
                  h('div', 'mono muted-note', `UID ${r.target}`)
                ),
                h('td', null,
                  h('span', null, r.reporter_name || '未知'),
                  h('div', 'mono muted-note', `UID ${r.reporter}`)
                ),
                h('td', null,
                  r.reason && h('div', null, h('strong', null, r.reason)),
                  r.content && h('div', 'muted-note', r.content),
                  photoCode && h('div', 'mono', `照片分享码: ${photoCode}`)
                ),
                h('td', null, r.resolved ? h('span', 'tag ok', '已处理') : h('span', 'tag warn', '待处理')),
                h('td', null,
                  !r.resolved && h('div', 'row-actions',
                    photoCode && state.operations['photos.withdraw'] && h('button', {
                      type: 'button', class: 'danger-btn xs',
                      onClick: async () => {
                        if (!window.confirm(`撤回涉事照片（分享码 ${photoCode}）并将工单 #${r.id} 标记为已处理？`)) return;
                        try {
                          await api('photos.withdraw', `{"code":${photoCode}}`, { method: 'POST' });
                          await api('reports.resolve', { id: r.id });
                          notify(`已处理举报 #${r.id}`);
                          ctx.refreshTelemetrySilent();
                          loadReports();
                        } catch (err) { notify(err.message); }
                      },
                    }, '下架照片并结单'),
                    h('button', {
                      type: 'button', class: 'solid-btn xs',
                      onClick: async () => {
                        try {
                          await api('reports.resolve', { id: r.id });
                          notify(`举报工单 #${r.id} 已标记处理`);
                          ctx.refreshTelemetrySilent();
                          loadReports();
                        } catch (err) { notify(err.message); }
                      },
                    }, '标记已处理')
                  )
                )
              );
            })
          )
        )
      );

      const foot = rows.length === 40
        ? h('div', 'panel-foot',
            h('span', 'muted-note', '按举报时间倒序'),
            h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { reportBefore = rows.at(-1).id; loadReports(); } }, '查看更早工单')
          )
        : null;

      panel.replaceChildren(...[head, table, foot].filter(Boolean));
    } catch (err) {
      panel.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
    }
  }

  async function loadPhotos() {
    const panel = h('section', 'panel', h('div', 'panel-body', h('p', 'muted-note', '正在读取公开照片墙…')));
    body.replaceChildren(panel);
    try {
      const q = photoBefore ? `?limit=40&before=${encodeURIComponent(photoBefore)}` : '?limit=40';
      const res = await api(`/admin/v1/operations/photos.list${q}`, undefined, { method: 'GET' });
      const photos = res.photos || [];
      const searchInput = h('input', { type: 'search', placeholder: '筛选标题、作者或分享码…' });
      const tbody = h('tbody');

      async function withdrawPhoto(codeStr, title) {
        if (!window.confirm(`确认从公开照片墙下架「${title || '未命名照片'}」（分享码 ${codeStr}）？`)) return;
        try {
          /* Preserve exact 64-bit integer precision in JSON body */
          await api('photos.withdraw', `{"code":${codeStr}}`, { method: 'POST' });
          notify(`照片 ${codeStr} 已从照片墙撤回`);
          loadPhotos();
        } catch (err) { notify(err.message); }
      }

      function drawRows() {
        const needle = searchInput.value.trim().toLowerCase();
        const shown = photos.filter(p => `${p.title || ''} ${p.author || ''} ${p.code_text || p.code}`.toLowerCase().includes(needle));
        tbody.replaceChildren(
          ...(shown.length
            ? shown.map(p => {
                const codeStr = String(p.code_text || p.code);
                return h('tr', null,
                  h('td', null, h('strong', null, p.title || '未命名作品')),
                  h('td', null, p.author || '—'),
                  h('td', 'mono',
                    codeStr, ' ',
                    h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => copyText(codeStr, `已复制分享码 ${codeStr}`) }, '复制')
                  ),
                  h('td', 'mono muted-note', fmtTime(p.posted_ms)),
                  h('td', null,
                    h('div', 'row-actions',
                      h('button', { type: 'button', class: 'danger-btn xs', onClick: () => withdrawPhoto(codeStr, p.title) }, '撤回下架')
                    )
                  )
                );
              })
            : [h('tr', null, h('td', { colSpan: '5', class: 'muted-note' }, '没有匹配的公开照片。'))])
        );
      }
      searchInput.oninput = drawRows;
      drawRows();

      const head = h('div', 'panel-head',
        h('h2', null, `公开照片墙记录（本页 ${photos.length} 张）`),
        h('div', 'toolbar',
          searchInput,
          photoBefore && h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { photoBefore = null; loadPhotos(); } }, '返回最新'),
          h('button', { type: 'button', class: 'ghost-btn xs', onClick: loadPhotos }, '刷新')
        )
      );

      const foot = photos.length === 40
        ? h('div', 'panel-foot',
            h('span', 'muted-note', '按发布时间倒序'),
            h('button', {
              type: 'button', class: 'ghost-btn sm',
              onClick: () => { photoBefore = String(photos.at(-1).code_text || photos.at(-1).code); loadPhotos(); },
            }, '查看更早照片')
          )
        : null;

      panel.replaceChildren(
        ...[
          head,
          h('div', 'table-wrap',
            h('table', 'data-table',
              h('thead', null, h('tr', null, h('th', null, '作品标题'), h('th', null, '发布作者'), h('th', null, '64 位分享码'), h('th', null, '发布时间'), h('th', null, ''))),
              tbody
            )
          ),
          foot,
        ].filter(Boolean)
      );
    } catch (err) {
      panel.replaceChildren(h('div', 'panel-body', h('p', 'alert-banner danger', err.message)));
    }
  }

  renderHead();
  if (activeTab === 'photos') await loadPhotos();
  else await loadReports();
}
