import { h, fmtTime, notify, state } from '../../api.js';
import { mountBanners } from './banners.js';

export async function renderNoticesHub(host, ctx) {
  const api = ctx.api;
  const can = name => Boolean(state.operations[name]);
  let before = null;
  let editingNotice = null;
  let showComposer = false;
  let showReleaseForm = false;

  const header = h('div', 'wb-header',
    h('div', null,
      h('h1', 'wb-title', '公告与版本分发'),
      h('p', 'wb-sub', '向在线玩家广播横幅，管理登录公告与客户端更新包')
    ),
    h('div', 'wb-actions',
      can('notice.publish') && can('maintenance.list') && h('button', {
        type: 'button', class: 'solid-btn sm',
        onClick: () => { editingNotice = null; showComposer = !showComposer; draw(); },
      }, '+ 发布新公告'),
      can('maintenance.list') && h('button', { type: 'button', class: 'ghost-btn sm', onClick: () => load() }, '刷新')
    )
  );
  const content = h('div', 'grid-split');
  const banners = h('section', 'panel');
  const showBanners = ['banner.publish','banner.list','update-warning'].some(can);
  host.replaceChildren(header, ...(showBanners ? [banners] : []), content);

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
          can('release.publish') && h('button', { type: 'button', class: 'ghost-btn xs', onClick: () => { showReleaseForm = !showReleaseForm; draw(); } }, showReleaseForm ? '收起表单' : '发布新包'),
          rel && can('release.withdraw') && h('button', {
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
                    can('notice.edit') && h('button', {
                      type: 'button', class: 'ghost-btn xs',
                      onClick: () => { editingNotice = n; showComposer = true; draw(); },
                    }, '编辑'),
                    can('notice.withdraw') && h('button', {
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

  await Promise.all([showBanners && mountBanners(banners,ctx), can('maintenance.list') && load()]);
}
