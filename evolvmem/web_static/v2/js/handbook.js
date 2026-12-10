/* Owner-scoped instruction-file preview. Only the confirmation button sends a write. */
(function (root) {
  'use strict';
  const E = root.EvolvMemV2, esc = E.esc;
  const H = E.handbook = {};
  const errors = {
    handbook_stale_preview: '文件、来源或发布版本已经变化，请重新生成差异。',
    handbook_ambiguous_markers: '文件中的受管标记不完整或重复，请先核对原文件。',
    handbook_unsafe_file: '目标是链接或特殊文件，无法用作手册。',
    handbook_encoding: '规则文件需要使用 UTF-8 编码。',
    handbook_file_too_large: '规则文件超过可安全预览的 4 MiB。',
    handbook_target_unavailable: '当前项目尚未绑定发布目录。',
    handbook_invalid_configuration: '服务端的项目目录配置无效。',
    handbook_filesystem_unavailable: 'Linux 项目目录或目标文件当前无法访问。',
    handbook_readback_mismatch: '文件读回与已确认内容不一致，请重新预览并核对。',
    handbook_no_changes: '目标文件已经与草稿一致。'
  };
  const own = s => !!s.ownerId && s.libraryCtx === s.ownerId && E.canWrite();
  function view(s, targets) {
    if (!s.handbookView) s.handbookView = {project:targets.projects[0]?.project, filename:'AGENTS.md'};
    return s.handbookView;
  }
  function receipt(r) {
    if (!r) return '';
    return '<section class="panel" aria-label="最近发布"><h2>最近发布</h2><p>版本 ' + esc(r.revision) + ' · ' +
      esc(r.published_at) + ' · ' + esc(r.source_count) + ' 条来源</p><p>' +
      (r.file_matches ? '当前文件与发布回执一致。' : '当前文件或绑定目录与上次回执有差异。') +
      '</p><p class="mono" style="overflow-wrap:anywhere">SHA-256 ' + esc(r.after_sha256) + '</p></section>';
  }
  function sources(items) {
    if (!items.length) return '<p>本次没有可写入的规则。</p>';
    return '<ol>' + items.map(x => {
      const basis = x.basis === 'explicit' ? '本人明确指定的习惯' : x.basis === 'confirmed' ? '本人审核确认的习惯' :
        '采用后验证成功 ' + esc(x.successes) + ' 个会话，失败 ' + esc(x.failures) + ' 个会话';
      const refs = (x.proof || []).map(p => '交付 #' + p.impression_id + ' / 归档 ' + p.archive_id);
      if (x.proposal_uid) refs.push('提议 ' + x.proposal_uid);
      return '<li><p>' + esc(x.rule) + '</p><small style="overflow-wrap:anywhere">' + basis + ' · ' +
        esc(x.id) + '（修订 ' + esc(x.revision) + '）' + (refs.length ? ' · ' + esc(refs.join('，')) : '') + '</small></li>';
    }).join('') + '</ol>';
  }
  H.render = function () {
    const s = E.state, targets = s.liveEvolution?.handbook_targets;
    if (!own(s) || targets?.restricted) return '<section class="panel"><h2>常驻手册</h2><p>进入本人的经验库可预览并发布项目手册。</p></section>';
    if (!targets) return '<section class="panel"><h2>常驻手册</h2><p>尚未读到项目目录配置。</p><button class="btn" data-act="reload-habits">重新读取</button></section>';
    const counts = '另有 ' + esc(targets.unconfigured_projects ?? 0) + ' 个经验所属项目尚未配置目录。' +
      esc(targets.unscoped_notes ?? 0) + ' 条生效记录未指定项目，不进入项目手册。';
    if (!targets.projects?.length) return '<section class="panel"><h2>常驻手册</h2><p>' +
      esc(errors[targets.error] || '当前账号尚未配置 Linux 项目发布目录。') + '</p><p>' + counts + '</p></section>';
    const v = view(s, targets), target = targets.projects.find(p => p.project === v.project);
    if (!target) { s.handbookView = null; return H.render(); }
    const d = v.draft, disabled = v.busy ? ' disabled' : '';
    const options = (rows, selected) => rows.map(x => '<option value="' + esc(x) + '"' +
      (x === selected ? ' selected' : '') + '>' + esc(x) + '</option>').join('');
    const projectControl = E.searchableSelect && typeof E.searchableSelect.render === 'function'
      ? E.searchableSelect.render({
          id: 'hb-project-live',
          value: v.project,
          options: targets.projects.map(p => ({
            value: p.project,
            label: p.project,
            sub: p.directory || '',
            keywords: p.project + ' ' + (p.directory || ''),
          })),
          placeholder: '选择项目…',
          searchPlaceholder: '搜索项目名或 Linux 路径…',
          ariaLabel: '选择发布手册的项目（支持搜索）',
          disabled: !!v.busy,
          onChangeAction: 'hb-project-live',
        })
      : '<select id="hb-project-live"' + disabled + '>' + options(targets.projects.map(p => p.project), v.project) + '</select>';
    let html = '<section class="panel" aria-label="项目手册"><h2>项目手册</h2>' +
      '<p>选取本项目已确认的个人习惯，以及在至少两个独立会话中采用并验证成功、成功次数多于失败次数的经验。</p>' +
      '<div class="history-actions"><label>项目 ' + projectControl + '</label>' +
      '<label>规则文件 <select id="hb-file-live"' + disabled + '>' + options(targets.filenames, v.filename) +
      '</select></label><button type="button" class="btn" data-act="hb-preview"' + disabled + '>生成草稿与差异</button></div>' +
      '<p>Linux 目标 <code style="overflow-wrap:anywhere">' + esc(target.directory + '/' + v.filename) +
      '</code></p><p class="muted">' + counts + '</p>' +
      (v.busy ? '<p role="status">' + (v.busy === 'publish' ? '正在发布并读回文件…' : '正在读取来源和目标文件…') + '</p>' : '') +
      (v.message ? '<p role="status">' + esc(v.message) + '</p>' : '') + '</section>';
    if (!d) return html + receipt(v.published);
    html += '<section class="panel" aria-label="文件差异"><h2>文件差异</h2><p>受管区段 token 上界 ' +
      esc(d.token_upper_bound) + ' / ' + esc(d.token_limit) + '（按 UTF-8 字节保守计数，包含标记和换行）。</p>' +
      (d.changed ? '<pre class="codebox" style="overflow:auto;max-width:100%">' + esc(d.diff) + '</pre>' :
        '<p>' + (d.preserved_previous ? '本次没有可写入的规则，原有受管区段保留。' : '当前文件与草稿之间没有差异。') + '</p>') +
      (d.awaiting_receipt || d.changed ? '<button type="button" class="btn btn-primary" data-act="hb-confirm"' + disabled + '>' +
        (d.awaiting_receipt ? '确认补记已写入文件的回执' : '确认发布至 ' + esc(d.filename)) + '</button>' : '') + '</section>';
    return html + '<section class="panel"><h2>草稿来源（' + d.sources.length + ' 条）</h2>' + sources(d.sources) +
      (d.omitted.budget ? '<p>预算容纳不下 ' + esc(d.omitted.budget) + ' 条完整规则。</p>' : '') +
      (d.omitted.invalid_rule ? '<p>另有 ' + esc(d.omitted.invalid_rule) + ' 条规则为空或含受管标记。</p>' : '') +
      '</section>' + receipt(d.last_publication || v.published);
  };
  H.select = function (field, value) {
    const s = E.state, t = s.liveEvolution?.handbook_targets;
    if (!own(s) || !t?.projects?.length || s.handbookView?.busy) return;
    if (field === 'project' ? !t.projects.some(p => p.project === value) : !t.filenames.includes(value)) return;
    const old = view(s, t);
    s.handbookView = {project:old.project, filename:old.filename, [field]:value};
    E.renderAll();
  };
  if (E.searchableSelect && typeof E.searchableSelect.registerHandler === 'function') {
    E.searchableSelect.registerHandler('hb-project-live', function (val) {
      H.select('project', val);
    });
  }
  H.act = function (act) {
    const s = E.state, t = s.liveEvolution?.handbook_targets;
    if (!own(s) || s.apiMode !== 'live' || !t?.projects?.length) return false;
    const v = view(s, t), publishing = act === 'hb-confirm', d = v.draft;
    if (v.busy || !t.projects.some(p => p.project === v.project) || !t.filenames.includes(v.filename)) return false;
    if (publishing && (!d || d.project !== v.project || d.filename !== v.filename || !(d.changed || d.awaiting_receipt))) return false;
    const params = {owner_id:s.ownerId, project:v.project, filename:v.filename};
    const current = () => E.state === s && s.handbookView === v && s.libraryCtx === s.ownerId;
    v.busy = publishing ? 'publish' : 'preview'; v.message = '';
    E.renderAll();
    (async () => {
      if (publishing) {
        const res = await E.api.handbookPublish({...params, confirmed:true, preview_id:d.awaiting_receipt?.preview_id || d.preview_id}, current);
        if (!current()) return;
        if (!res.data?.ok) {
          if (res.status === 409) v.draft = null;
          v.message = errors[res.data?.error] || '未取得发布回执，可重新预览或重试同一笔确认。';
          return;
        }
        v.published = res.data.publication;
        v.message = v.published.file_matches ? '版本 ' + v.published.revision + ' 已发布，文件读回一致。' : '已找到原发布回执，当前文件有后续变化。';
      }
      v.draft = null;
      const res = await E.api.handbookPreview(params, current);
      if (!current()) return;
      if (res.data?.ok) v.draft = res.data.preview;
      else v.message += (v.message ? ' ' : '') + (errors[res.data?.error] || '暂时无法读取手册草稿，请重试。');
    })().catch(() => {
      if (current()) v.message = '请求未取得结果，请重新核对目标文件和发布回执。';
    }).finally(() => {
      if (current()) { v.busy = ''; E.renderAll(); }
    });
    return false;
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
