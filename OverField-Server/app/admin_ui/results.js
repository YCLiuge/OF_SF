import { api, state, h, fmtNum, fmtTime, copyText, notify } from './api.js';

const REPORT_CATEGORIES = ['昵称违规', '聊天违规', '广告刷屏', '欺诈交易', '作弊外挂', '个性签名', '其他举报', '家园摆设', '照片墙作品'];
const CHAT_CHANNELS = ['默认频道', '聊天室', '私聊', '系统', '公告', '队伍', '公会', '喇叭'];

export async function renderNoticesHub(host, ctx) {
  let before = null;
  let editingNotice = null;
  let showComposer = false;
  let showReleaseForm = false;

  const header = h('div', 'wb-header',
    h('div', null,
      h('h1', 'wb-title', '公告与版本分发'),
      h('p', 'wb-sub', '管理游戏登录界面与公告栏图文通知，托管校验客户端更新压缩包')
    ),
    h('div', 'wb-actions',
      h('button', {
        type: 'button', class: 'solid-btn sm',
        onClick: () => { editingNotice = null; showComposer = !showComposer; draw(); },
      }, '+ 发布新公告'),
      h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => load() }, '刷新')
    )
  );
  const content = h('div', 'grid-split');
  host.replaceChildren(header, content);

  let feedData = { notices: [], release: null };

  async function load() {
    try {
      feedData = await api('maintenance.list', { limit: 30, before: before || undefined });
      draw();
    } catch (err) {
      content.replaceChildren(h('div', 'alert-banner danger', err.message));
    }
  }

  function buildNoticeForm() {
    const isEdit = !!editingNotice;
    const titleInput = h('input', { type: 'text', id: 'field-title', required: true, value: editingNotice?.title || '', placeholder: '输入公告标题…' });
    const bodyInput = h('textarea', { id: 'field-body', rows: '5', required: true, placeholder: '输入公告正文（纯文本，支持多段落换行）…' }, editingNotice?.content || '');
    const imgInput = h('textarea', { id: 'field-images', class: 'mono', rows: '2', placeholder: '可选：每行填写 1 个宿主机本地图片路径（最多 4 张，自动转 PNG 入库）' });
    const clearCheck = h('input', { type: 'checkbox', id: 'clear-images' });
    if (isEdit) {
      clearCheck.onchange = () => { imgInput.disabled = clearCheck.checked; };
    }
    const submitBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, isEdit ? '保存公告修改' : '立即发布公告');

    const form = h('form', 'drawer',
      h('div', 'toolbar',
        h('strong', null, isEdit ? `编辑公告 #${editingNotice.id}` : '撰写新公告'),
        isEdit && editingNotice.images?.length > 0 && h('span', 'tag', `当前含附图 ${editingNotice.images.length} 张`)
      ),
      h('div', 'field-grid',
        h('label', 'field span-2', h('span', null, '公告标题 *'), titleInput),
        h('label', 'field span-2', h('span', null, '公告正文 *'), bodyInput),
        h('label', 'field span-2', h('span', null, isEdit ? '替换附图路径（留空保持原附图不变）' : '本地附图路径（可选，最多 4 张）'), imgInput),
        isEdit && h('label', 'check-line span-2', clearCheck, h('span', null, '清空移除该公告原有的全部附图'))
      ),
      h('div', 'preset-chips',
        submitBtn,
        h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { editingNotice = null; showComposer = false; draw(); } }, '取消')
      )
    );

    form.onsubmit = async e => {
      e.preventDefault();
      submitBtn.disabled = true;
      try {
        const lines = imgInput.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
        if (isEdit) {
          const payload = { id: editingNotice.id, title: titleInput.value.trim(), body: bodyInput.value };
          if (clearCheck.checked) payload.images = [];
          else if (lines.length) payload.images = lines;
          await api('notice.edit', payload);
          notify(`公告 #${editingNotice.id} 修改已保存`);
        } else {
          const payload = { title: titleInput.value.trim(), body: bodyInput.value };
          if (lines.length) payload.images = lines;
          await api('notice.publish', payload);
          notify('新公告已发布上线');
        }
        editingNotice = null;
        showComposer = false;
        await load();
      } catch (err) {
        notify(err.message);
        submitBtn.disabled = false;
      }
    };
    return form;
  }

  function buildReleasePanel() {
    const rel = feedData.release;
    const verInput = h('input', { type: 'text', class: 'mono', placeholder: '例如 1.1.13', required: true });
    const fileInput = h('input', { type: 'text', class: 'mono', placeholder: '宿主机上的压缩包路径 (.zip/.7z/.exe)', required: true });
    const shaInput = h('input', { type: 'text', class: 'mono', pattern: '[a-fA-F0-9]{64}', placeholder: '完整 64 位 SHA-256 摘要', required: true });
    const notesInput = h('textarea', { rows: '3', placeholder: '版本更新说明…', required: true });
    const pubBtn = h('button', { type: 'submit', class: 'solid-btn sm' }, '校验并发布版本');

    const form = showReleaseForm && h('form', 'drawer',
      h('strong', null, '发布客户端更新包'),
      h('div', 'field-grid',
        h('label', 'field', h('span', null, '版本号 *'), verInput),
        h('label', 'field', h('span', null, '宿主机文件路径 *'), fileInput),
        h('label', 'field span-2', h('span', null, 'SHA-256 校验值 *'), shaInput),
        h('label', 'field span-2', h('span', null, '更新说明 *'), notesInput)
      ),
      h('div', 'preset-chips',
        pubBtn,
        h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { showReleaseForm = false; draw(); } }, '取消')
      )
    );
    if (form) {
      form.onsubmit = async e => {
        e.preventDefault();
        pubBtn.disabled = true;
        try {
          await api('release.publish', {
            version: verInput.value.trim(),
            file: fileInput.value.trim(),
            sha256: shaInput.value.trim().toLowerCase(),
            notes: notesInput.value,
          });
          showReleaseForm = false;
          notify('客户端版本包已校验并发布');
          await load();
        } catch (err) {
          notify(err.message);
          pubBtn.disabled = false;
        }
      };
    }

    return h('aside', 'panel',
      h('div', 'panel-head',
        h('h2', null, '客户端版本托管'),
        h('div', 'row-actions',
          h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { showReleaseForm = !showReleaseForm; draw(); } }, showReleaseForm ? '收起表单' : '发布新包'),
          rel && h('button', {
            type: 'button', class: 'danger-btn xs',
            onClick: async () => {
              if (!window.confirm(`确认撤回当前托管的客户端版本 v${rel.version}？`)) return;
              try {
                await api('release.withdraw', {});
                notify('已撤回托管的客户端版本');
                load();
              } catch (err) { notify(err.message); }
            },
          }, '撤回版本')
        )
      ),
      h('div', 'panel-body',
        form,
        rel
          ? h('dl', 'kv-list',
              h('div', 'kv-row', h('dt', null, '当前版本'), h('dd', 'mono', `v${rel.version}`)),
              h('div', 'kv-row', h('dt', null, '文件名'), h('dd', 'mono', rel.filename)),
              h('div', 'kv-row', h('dt', null, '体积'), h('dd', 'mono', `${(Number(rel.size) / 1048576).toFixed(2)} MiB`)),
              h('div', 'kv-row', h('dt', null, '发布时间'), h('dd', 'mono', fmtTime(rel.published))),
              h('div', 'kv-row', h('dt', null, 'SHA-256'), h('dd', 'mono', `${rel.sha256.slice(0, 16)}…`)),
              h('div', 'kv-row', h('dt', null, '说明'), h('dd', null, rel.notes))
            )
          : h('p', 'muted-note', '当前未在区服托管客户端更新包（玩家登陆器通过独立仓库发布或由此处分发补丁）。')
      )
    );
  }

  function draw() {
    const notices = feedData.notices || [];
    const noticesPanel = h('section', 'panel',
      h('div', 'panel-head',
        h('h2', null, `在线公告列表（当前页 ${notices.length} 篇，客户端展示最新 12 篇）`),
        before && h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { before = null; load(); } }, '返回最新')
      ),
      h('div', 'panel-body',
        (showComposer || editingNotice) && buildNoticeForm(),
        notices.length === 0
          ? h('p', 'muted-note', '暂无已发布公告，点击右上角「+ 发布新公告」即可创建。')
          : h('div', 'world-rows',
              ...notices.map(n =>
                h('div', 'world-row',
                  h('div', 'world-row-main',
                    h('div', 'world-row-title',
                      h('span', 'mono muted-note', `#${n.id}`),
                      h('strong', null, n.title),
                      n.images?.length > 0 && h('span', 'tag accent', `附图 ${n.images.length}`)
                    ),
                    h('small', 'mono muted-note', fmtTime(n.published)),
                    h('p', { class: 'world-row-desc', style: undefined }, n.content)
                  ),
                  h('div', 'row-actions',
                    h('button', {
                      type: 'button', class: 'ghost-btn xs',
                      onClick: () => { editingNotice = n; showComposer = true; draw(); },
                    }, '编辑'),
                    h('button', {
                      type: 'button', class: 'danger-btn xs',
                      onClick: async () => {
                        if (!window.confirm(`确认撤回公告「${n.title}」？`)) return;
                        try {
                          await api('notice.withdraw', { id: n.id });
                          notify('公告已撤回');
                          load();
                        } catch (err) { notify(err.message); }
                      },
                    }, '撤回')
                  )
                )
              )
            )
      ),
      notices.length === 30 && h('div', 'panel-foot',
        h('span', 'muted-note', '分页浏览历史公告'),
        h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => { before = notices.at(-1).id; load(); } }, '加载更早公告')
      )
    );

    content.replaceChildren(buildReleasePanel(), noticesPanel);
  }

  await load();
}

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
                          await fetch('/admin/v1/operations/photos.withdraw', {
                            method: 'POST',
                            headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
                            body: `{"code":${photoCode}}`,
                          });
                        } catch {}
                        try {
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
          const resp = await fetch('/admin/v1/operations/photos.withdraw', {
            method: 'POST',
            headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
            body: `{"code":${codeStr}}`,
            credentials: 'omit',
          });
          const bodyJson = await resp.json();
          if (!resp.ok || !bodyJson.ok) throw Error(bodyJson.error?.message || 'HTTP ' + resp.status);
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
