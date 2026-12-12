/* Version-bound procedure previews. Opening the tab never creates a share or writes a file. */
(function (root) {
  'use strict';
  const E = root.EvolvMemV2, esc = E.esc;

  function view() {
    const s = E.state, v = s.liveEvolution?.workflows;
    return s.apiMode === 'live' && s.route === 'evolution' && s.evoSubtab === 'workflows' &&
      s.ownerId && s.libraryCtx && v?.owner_id === s.libraryCtx ? v : null;
  }
  function owner(v) {
    return v.is_owner === true && v.owner_id === E.state.ownerId && E.canWrite();
  }
  function button(act, label, d, person, primary, disabled) {
    return '<button type="button" class="btn btn-sm' + (primary ? ' btn-primary' : '') +
      '" data-act="wf-' + act + '"' + (disabled ? ' disabled' : '') +
      (d ? ' data-id="' + esc(d.id) + '"' : '') +
      (person ? ' data-viewer="' + esc(person.id) + '"' : '') + '>' + esc(label) + '</button>';
  }
  function sharing(v, d) {
    if (!v.audience?.length) return '<p class="secondary">当前没有已获经验读取权限的成员。</p>';
    return '<details class="wf-sharing"' + (v.pending?.id === d.id ? ' open' : '') +
      '><summary>管理共享 · ' + Object.values(d.shares || {}).filter(row => row.active).length +
      ' 人可见</summary><p class="secondary">只共享这里的步骤和 Skill 草稿。撤回后不能再打开，已下载的副本会保留。</p>' +
      v.audience.map(person => {
        const active = d.shares?.[person.id]?.active === true, name = person.display_name || person.id;
        const selected = v.pending?.id === d.id && v.pending.viewer === person.id;
        const target = active ? '确认撤回' : '确认共享给' + name;
        return '<div class="wf-person"><span>' + esc(name) + ' <small>' + esc(person.id) + '</small></span>' +
          (selected ? button('cancel', '取消', d, person, false, v.busy) + button('confirm', target, d, person, true, v.busy)
                    : button('select', active ? '撤回共享' : '选择共享', d, person, false, v.busy)) + '</div>';
      }).join('') + '</details>';
  }
  function card(v, d) {
    const own = owner(v);
    return '<article class="panel wf-card"><div class="panel-head"><h3>' + esc(d.project) + '</h3>' +
      '<span class="wf-count">' + (own ? esc(d.sessions) + ' 个独立会话' : '只读共享') + '</span></div>' +
      '<ol>' + d.steps.map((step, i) => '<li>' + esc(step) +
        (own && d.sources?.[i] ? '<small>来源 ' + esc(d.sources[i].note_id) + ' · 第 ' +
          esc(d.sources[i].revision) + ' 版</small>' : '') + '</li>').join('') + '</ol>' +
      '<details><summary>预览 SKILL.md</summary><pre>' + esc(d.skill) + '</pre>' +
      button('download', '下载草稿', d) + '</details>' + (own ? sharing(v, d) : '') + '</article>';
  }
  function render() {
    const v = view();
    if (!v) return '<p class="secondary" role="status">正在核对流程和权限…</p>';
    const own = owner(v);
    const note = own ? '近 90 天同一项目中，至少两个独立会话按同一顺序验证了这些步骤。请核对后再使用，系统不会自动执行。'
                     : '这里只显示对方明确共享给你的流程。使用前请核对项目范围和操作权限。';
    return '<section class="panel wf-intro"><div class="panel-head"><h2>操作流程草稿</h2>' +
      button('reload', '重新核对') + '</div><p class="secondary">' + note + '</p>' +
      (v.limited ? '<p>证据超出本次核对范围，部分草稿暂不显示。</p>' : '') + '</section>' +
      (v.drafts.length ? '<div class="wf-grid">' + v.drafts.map(d => card(v, d)).join('') + '</div>'
        : '<section class="panel wf-empty"><h3>' + (own ? '暂时没有符合条件的流程' : '暂无共享流程') +
          '</h3><p class="secondary">' + (own ? '单次成功、顺序冲突或只有助手自报的结果不会生成草稿。' :
            '共享被撤回或来源发生变化时，旧版本会从这里移除。') + '</p></section>');
  }
  async function download(id) {
    const fresh = await E.api.loadEvolutionAndSkills();
    E.renderAll();
    const d = fresh && view()?.drafts.find(x => x.id === id);
    if (!d) return E.toast('流程或权限已变化，请重新核对。', 'warn');
    const url = root.URL.createObjectURL(new root.Blob([d.skill], {type:'text/markdown;charset=utf-8'}));
    try {
      const link = root.document.createElement('a');
      link.href = url;
      link.download = 'SKILL.md';
      link.click();
    } finally { root.setTimeout(() => root.URL.revokeObjectURL(url), 500); }
  }
  async function confirm(v, d, person) {
    const old = d.shares?.[person.id];
    const valid = () => view() === v && owner(v);
    const active = old?.active !== true;
    v.busy = true;
    E.renderAll();
    const res = await E.api.shareWorkflow({owner_id:v.owner_id, draft_id:d.id, viewer_id:person.id,
      grant_revision:person.revision, revision:old?.revision || 0, confirmed:true, active}, valid);
    if (!valid()) return;
    const saved = res.status === 200 && res.data.ok;
    const refreshed = await E.api.loadEvolutionAndSkills();
    E.renderAll();
    if (refreshed && view()?.owner_id === v.owner_id) {
      const current = view().drafts.find(item => item.id === d.id)?.shares?.[person.id];
      if (saved && current?.active === active) E.toast(active ? '已共享给所选成员' : '已撤回共享');
      else E.toast('共享状态未确认，请重新核对流程、权限和版本。', 'warn');
    }
  }
  function act(action, ds) {
    const v = view();
    if (!v || v.busy) return false;
    if (action === 'wf-reload') { E.api.loadTab('evolution'); return false; }
    const d = v.drafts.find(item => item.id === ds.id);
    if (!d) return false;
    if (action === 'wf-download') { download(d.id); return false; }
    if (!owner(v)) return false;
    const person = v.audience?.find(item => item.id === ds.viewer);
    if (!person) return false;
    if (action === 'wf-select') { v.pending = {id:d.id, viewer:person.id}; return true; }
    if (action === 'wf-cancel') { v.pending = null; return true; }
    if (action === 'wf-confirm' && v.pending?.id === d.id && v.pending.viewer === person.id) confirm(v, d, person);
    return false;
  }
  E.workflows = {render, act};
})(globalThis);
