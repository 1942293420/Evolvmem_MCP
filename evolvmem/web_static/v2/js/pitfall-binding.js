(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  const unbound = new Set(['', 'unknown', '(unknown)', 'unbound', '__unbound__']);
  const requirementNames = new Map([['os','操作系统'], ['tool','工具'], ['client','客户端'],
    ['project','项目'], ['repo','项目'], ['项目','项目']]);
  let sequence = 0;
  const nextToken = () => String(++sequence);
  const lists = new WeakMap();
  function listToken() {
    const data = E.state.liveEvolution;
    if (!lists.has(data)) lists.set(data, nextToken());
    return lists.get(data);
  }
  const hasProject = row => typeof row.project === 'string' && !unbound.has(row.project.trim().toLowerCase());
  const positive = n => Number.isSafeInteger(n) && n > 0;

  function time(value) {
    const label = E.formatHistoryTime(value);
    if (label === '时间未知' || !/(?:Z|[+-]\d\d:?\d\d)$/i.test(value)) return label;
    const seconds = value.match(/[T ]\d{2}:\d{2}:(\d{2})/);
    return label + (seconds ? ':' + seconds[1] : '') + ' 北京时间';
  }

  function ownerView() {
    const s = E.state, data = s.liveEvolution;
    return E.isProduction() && s.apiMode === 'live' && s.simMode === 'normal' && !s.apiError &&
      s.route === 'evolution' && s.evoSubtab === 'errsig' && s.ownerId && s.libraryCtx === s.ownerId &&
      s.currentUser?.id === s.ownerId && E.canWrite() &&
      s.availableLibraries?.some(lib => lib.id === s.ownerId && lib.can_manage_experience === true) &&
      (!E.session || (E.session.isReady() && E.session.dataReady)) &&
      data?.ok === true && data.is_owner === true && data.owner_id === s.ownerId && Array.isArray(data.pitfall_events);
  }

  function usable(row) {
    return row && hasProject(row) && typeof row.session === 'string' && row.session.trim() &&
      /^[a-f0-9]{64}$/.test(row.event_key) && /^[a-f0-9]{12}$/.test(row.fingerprint) && time(row.time) !== '时间未知';
  }

  function rowAction(row) {
    if (!hasProject(row)) return '<small class="muted">需要项目归属</small>';
    if (!ownerView() || !usable(row)) return '';
    return '<button type="button" class="btn btn-sm" data-act="pb-open" data-session="' + esc(row.session) +
      '" data-key="' + esc(row.event_key) + '" data-project="' + esc(row.project) + '" data-fingerprint="' +
      esc(row.fingerprint) + '" data-list="' + listToken() + '" data-owner="' + esc(E.state.ownerId) + '" data-epoch="' +
      esc(E.state.libraryEpoch || 0) + '">关联已有避坑经验</button>';
  }

  function findRow(locator) {
    return ownerView() && E.state.liveEvolution.pitfall_events.find(row => row.session === locator.session &&
      row.event_key === locator.key && row.project === locator.project && row.fingerprint === locator.fingerprint && usable(row));
  }

  function current(v) {
    return !!v && E.state.pitfallBindingView === v && v.scopeCurrent() && findRow(v.locator)?.time === v.time;
  }

  function verified(v, b) {
    if (!b || b.project !== v.locator.project || b.session_id !== v.locator.session ||
        b.event_key !== v.locator.key || b.fingerprint !== v.locator.fingerprint ||
        !Number.isSafeInteger(b.revision) || b.revision < 0 || !Array.isArray(b.choices)) return false;
    const validNote = b.note_id === null ? b.note_revision === null :
      typeof b.note_id === 'string' && !!b.note_id && positive(b.note_revision);
    return validNote && b.choices.every(c => c && typeof c.id === 'string' && c.id && positive(c.revision) &&
      ['problem','solution','reusable_experience'].every(key => typeof c[key] === 'string') &&
      (c.requirements === undefined || (Array.isArray(c.requirements) && c.requirements.every(r =>
        r && typeof r.key === 'string' && r.key.trim() && typeof r.value === 'string' && r.value.trim()))));
  }

  function show(v, changes) {
    Object.assign(v, changes, {token:nextToken()});
    E.renderAll();
  }

  function ready(v, binding, message) {
    const active = binding.choices.find(c => c.id === binding.note_id && c.revision === binding.note_revision);
    show(v, {phase:'ready', binding, selected: active?.id || '', confirming:null, message});
  }

  function failed(v, text, reply) {
    const cause = reply?.data?.error;
    show(v, {phase:'error', binding:null, selected:'', confirming:null,
      message:text + (cause ? '（' + cause + '）' : '')});
  }

  async function load(v, message) {
    show(v, {phase:'loading', binding:null, selected:'', confirming:null, message:''});
    const result = await E.api.pitfallBinding(v.params, () => current(v));
    if (!current(v)) return;
    if (result.status !== 200 || !result.data.ok || !verified(v, result.data.binding)) {
      failed(v, '未能核实这条报错的关联和可选经验。', result);
      return;
    }
    ready(v, result.data.binding, message);
  }

  function open(ds) {
    const s = E.state, epoch = s.libraryEpoch || 0, session = E.session;
    if (!ownerView() || ds.owner !== s.ownerId || ds.epoch !== String(epoch) || ds.list !== listToken()) return;
    const row = findRow(ds);
    if (!row) return;
    const ticket = session?.capture();
    const owner = s.ownerId;
    const view = {locator:{key:row.event_key, session:row.session, project:row.project, fingerprint:row.fingerprint},
      time:row.time, params:{owner_id:owner, session_id:row.session, event_key:row.event_key},
      scopeCurrent:() => s === E.state && s.ownerId === owner && (s.libraryEpoch || 0) === epoch &&
        session === E.session && (!ticket || session.isCurrent(ticket))};
    s.pitfallBindingView = view;
    load(view, '');
    root.document?.getElementById('pb-heading')?.focus();
  }

  const selectedNote = v => v.binding.choices.find(c => c.id === v.selected);
  const linkedNote = b => b.choices.find(c => c.id === b.note_id && c.revision === b.note_revision);
  const canLink = (b, c) => !!c && (b.note_id !== c.id || b.note_revision !== c.revision);

  async function save(v) {
    const b = v.binding, remove = v.confirming === 'remove', note = selectedNote(v);
    if (!(remove ? b.note_id : v.confirming === 'link' && canLink(b,note))) return;
    const payload = {...v.params, expected_revision:b.revision, confirmed:true,
      note_id:remove ? null : note.id, note_revision:remove ? null : note.revision};
    show(v, {phase:'saving', confirming:null, message:''});
    const result = await E.api.savePitfallBinding(payload, () => current(v));
    if (!current(v)) return;
    if (result.status === 409) {
      await load(v, '关联或经验版本已有变动，已重新读取。请重新核对。');
      return;
    }
    const saved = result.data.binding;
    if (result.status !== 200 || !result.data.ok || !verified(v, saved) ||
        saved.note_id !== payload.note_id || saved.note_revision !== payload.note_revision || saved.revision <= b.revision) {
      failed(v, '没有取得可核实的保存结果，请重新读取当前关联。', result);
      return;
    }
    ready(v, saved, remove ? '已解除关联。' : '已关联所选经验。');
  }

  function select(token, value) {
    const v = E.state.pitfallBindingView;
    if (!current(v) || v.token !== token || v.phase !== 'ready' || v.confirming ||
        (value && !v.binding.choices.some(c => c.id === value))) return;
    show(v, {selected:value, message:''});
  }

  function act(action, ds) {
    if (action === 'pb-open') { open(ds); return; }
    const v = E.state.pitfallBindingView;
    if (!current(v) || ds.token !== v.token || v.phase === 'saving') return;
    if (action === 'pb-close') { E.state.pitfallBindingView = null; E.renderAll(); return; }
    if (action === 'pb-reload' && v.phase === 'error') { load(v,''); return; }
    if (v.phase !== 'ready') return;
    if (action === 'pb-confirm' && v.confirming) { save(v); return; }
    if (action === 'pb-cancel' && v.confirming) { show(v,{confirming:null, message:''}); return; }
    if (v.confirming) return;
    if (action === 'pb-link' && canLink(v.binding, selectedNote(v))) show(v,{confirming:'link', message:''});
    if (action === 'pb-unlink' && v.binding.note_id) show(v,{confirming:'remove', message:''});
  }

  function button(v, action, label, primary) {
    return '<button type="button" class="btn btn-sm' + (primary ? ' btn-primary' : '') +
      '" data-act="' + action + '" data-token="' + v.token + '">' + label + '</button>';
  }

  function noteText(n) {
    const conditions = n.requirements?.length ? '<section aria-label="适用条件"><h4>适用条件</h4>' +
      '<p>今后在本项目遇到相同错误时，还须同时满足以下条件。</p><dl class="history-source-fields">' +
      n.requirements.map(r => '<dt>' + esc(requirementNames.get(r.key.trim().toLowerCase()) || '条件（' + r.key + '）') +
        '</dt><dd>' + esc(r.value) + '</dd>').join('') + '</dl></section>' : '';
    return '<h4>经验原文 · ' + (n.manual ? '手工经验' : '避坑经验') + ' · 第 ' + esc(n.revision) + ' 版</h4><dl class="history-source-fields pb-original">' +
      '<dt>经验编号</dt><dd><code>' + esc(n.id) + '</code></dd><dt>问题</dt><dd>' + esc(n.problem) + '</dd><dt>解决办法</dt><dd>' + esc(n.solution) +
      '</dd><dt>可复用经验</dt><dd>' + esc(n.reusable_experience) + '</dd></dl>' + conditions;
  }

  function controls(v) {
    const b = v.binding, linked = linkedNote(b), selected = selectedNote(v);
    let html = b.note_id ? '<p>当前关联的经验为「' + esc(linked?.problem || b.note_id) + '」· 第 ' + esc(b.note_revision) +
      ' 版' + (linked ? '' : '（原版本已不在可选经验中）') + '</p>' : '<p>当前尚未关联经验。</p>';
    if (v.confirming) {
      const remove = v.confirming === 'remove', target = remove ? linked : selected;
      if (target) html += noteText(target);
      return html + '<p>' + (remove ? '确认解除本项目相同错误与当前经验的关联？' : '已核对原会话与这条经验，确认关联？') +
        '</p><div class="pb-actions">' + button(v,'pb-confirm',remove ? '确认解除关联' : '确认关联',true) +
        button(v,'pb-cancel','返回选择') + '</div>';
    }
    if (b.choices.length) {
      html += '<label for="pb-note">选择已有避坑或手工经验</label><select id="pb-note" class="compact-select" data-token="' +
        v.token + '"><option value="">请选择经验</option>' + b.choices.map(c => '<option value="' + esc(c.id) + '"' +
        (c.id === v.selected ? ' selected' : '') + '>' + (c.manual ? '手工经验' : '避坑经验') + ' · ' +
        esc(c.problem) + ' · ' + esc(c.id) + '</option>').join('') + '</select>';
    } else html += '<p>本项目暂时没有可关联的已有避坑或手工经验。</p>';
    if (selected) html += noteText(selected);
    return html + '<div class="pb-actions">' + (canLink(b,selected) ? button(v,'pb-link','核对关联',true) : '') +
      (b.note_id ? button(v,'pb-unlink','解除关联') : '') + '</div>';
  }

  function render() {
    const v = E.state.pitfallBindingView;
    if (!current(v)) return '';
    const row = v.locator;
    return '<section class="pitfall-binding" aria-labelledby="pb-heading"><div class="panel-head"><h3 id="pb-heading" tabindex="-1">关联已有避坑经验</h3>' +
      (v.phase !== 'saving' ? button(v,'pb-close','关闭') : '') + '</div><dl class="history-source-fields">' +
      '<dt>项目</dt><dd>' + esc(row.project) + '</dd><dt>报错时间</dt><dd>' + esc(time(v.time)) + '</dd>' +
      '<dt>原会话</dt><dd><code>' + esc(row.session) + '</code></dd><dt>错误指纹</dt><dd><code>' + esc(row.fingerprint) +
      '</code></dd></dl><p>请先按时间回原会话核对工具报错，再核对所选经验原文。关联仅用于本人在该项目今后遇到的相同错误。本次交付和采用仍按当时的回执统计。</p>' +
      (v.message ? '<p role="status">' + esc(v.message) + '</p>' : '') +
      (v.phase === 'ready' ? controls(v) : v.phase === 'error' ? button(v,'pb-reload','重新读取') :
        '<p role="status">' + (v.phase === 'saving' ? '正在保存关联…' : '正在读取当前关联和可选经验…') + '</p>') + '</section>';
  }

  E.pitfallBinding = {time, rowAction, render, act, select};
})(typeof window !== 'undefined' ? window : globalThis);
