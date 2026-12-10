const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');

function createHarness(fetchImpl) {
  const listeners = new Map();
  const elements = new Map();
  let appendedPopover = null;
  let lastFocused = null;
  const ctx = vm.createContext({
    console,
    fetch: fetchImpl || (async () => ({ status: 200, json: async () => ({ ok: true }) })),
    location: { protocol: 'http:', hash: '#experiences', search: '', pathname: '/v2/' },
    innerWidth: 1440,
    innerHeight: 900,
    setTimeout,
    clearTimeout,
    setInterval: () => 0,
    clearInterval: () => {},
    addEventListener: () => {},
  });
  ctx.window = ctx;

  function makeFakePopover() {
    const attrs = {};
    const searchEl = {
      id: 'ss-search',
      value: '',
      attrs: {},
      setAttribute(k, v) { this.attrs[k] = String(v); },
      removeAttribute(k) { delete this.attrs[k]; },
      getAttribute(k) { return this.attrs[k] ?? null; },
      closest() { return null; },
      focus() { lastFocused = this; },
    };
    const countEl = { id: 'ss-count', textContent: '' };
    const listEl = { id: 'ss-list', innerHTML: '', querySelector: () => null };
    const pop = {
      id: 'ss-popover',
      className: '',
      style: {},
      innerHTML: '',
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k] ?? null; },
      contains(target) { return target === pop || target === searchEl || target === listEl || (target && target._inPopover); },
      remove() {
        appendedPopover = null;
        elements.delete('ss-popover');
        elements.delete('ss-search');
        elements.delete('ss-count');
        elements.delete('ss-list');
      },
      _searchEl: searchEl,
      _countEl: countEl,
      _listEl: listEl,
    };
    return pop;
  }

  ctx.document = {
    readyState: 'complete',
    body: {
      appendChild(node) {
        appendedPopover = node;
        elements.set('ss-popover', node);
        elements.set('ss-search', node._searchEl);
        elements.set('ss-count', node._countEl);
        elements.set('ss-list', node._listEl);
      },
    },
    createElement() {
      return makeFakePopover();
    },
    getElementById(id) {
      return elements.get(id) || null;
    },
    querySelector() {
      return null;
    },
    querySelectorAll() {
      return [];
    },
    addEventListener(name, fn) {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
    },
  };

  const index = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
  for (const [, raw] of index.matchAll(/<script src="([^"]+)"/g)) {
    const file = raw.split('?')[0];
    if (file.endsWith('sso-session.js') || file.endsWith('enroll-approval.js')) continue;
    vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), ctx, { filename: file });
  }
  const E = ctx.EvolvMemV2;
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.canWrite = () => true;
  E.renderAll = () => {};
  E.openModal = (title, html) => { E.lastModal = { title, html }; };
  E.bindEvents();

  const emit = (name, ev) => {
    for (const fn of listeners.get(name) || []) fn(ev);
  };
  return {
    E,
    ctx,
    elements,
    emit,
    getPopover: () => appendedPopover,
    getLastFocused: () => lastFocused,
  };
}

test('searchableSelect.filter ranks exact, prefix, multi-term substring, and subsequence matches', () => {
  const { E } = createHarness();
  const opts = [
    { value: 'bluewhale', label: '蓝鲸 (bluewhale)', keywords: 'lanjing xuanpin' },
    { value: 'automation_control', label: '集成平台 (automation_control)', keywords: '自动化平台 windows执行器' },
    { value: 'TK每日发货同步', label: 'TK每日发货同步', keywords: 'tiktok 发货' },
    { value: 'evolvmem', label: '进化记忆系统 (evolvmem)', keywords: 'memory' },
  ];
  const plain = v => JSON.parse(JSON.stringify(v));
  assert.deepEqual(plain(E.searchableSelect.filter(opts, '集成').map(o => o.value)), ['automation_control']);
  assert.deepEqual(plain(E.searchableSelect.filter(opts, 'lanjing').map(o => o.value)), ['bluewhale']);
  assert.deepEqual(plain(E.searchableSelect.filter(opts, 'tk 发货').map(o => o.value)), ['TK每日发货同步']);
  assert.deepEqual(plain(E.searchableSelect.filter(opts, 'evmm').map(o => o.value)), ['evolvmem']);
  assert.deepEqual(plain(E.searchableSelect.filter(opts, '不存在项目')), []);
});

test('all 8 upgraded project dropdowns and 2 experience project pickers render searchable controls', () => {
  const { E, ctx } = createHarness();
  const sampleRules = {
    all_projects: [
      { project: 'automation_control', display_name: '集成平台', managed: true, lifecycle: 'active', block_count: 72, aliases: ['集成平台'] },
      { project: 'evolvmem', display_name: '进化记忆系统', managed: true, lifecycle: 'active', block_count: 127, aliases: ['演化记忆'] },
      { project: 'tk-daily', display_name: 'TK每日发货同步', managed: false, lifecycle: 'active', block_count: 18, aliases: [] },
    ],
    all_workspaces: [
      { workspace_key: 'ws-1', name: 'Evolvmem', workspace_path: 'D:\\Antigravity\\Evolvmem', block_count: 40, bound_project: 'evolvmem' },
    ],
    workspace_bindings: [],
    merges: [],
  };
  E.state.histAttributionRules = sampleRules;
  E.state.expProjects = [
    { project: 'evolvmem', display_name: '进化记忆系统', count: 54 },
    { project: 'automation_control', display_name: '集成平台', count: 17 },
  ];
  E.state.expUnscopedCount = 228;
  E.state.expProjectCatalog = sampleRules.all_projects;

  // 1. Recall analytics #recall-f-project
  E.state.liveRecallAnalytics = {
    is_owner: true, scope: 'my_agent', funnel: {},
    filter_options: { clients: ['antigravity'], channels: ['prompt-submit'], projects: ['evolvmem', 'automation_control'], categories: ['业务经验'] },
    by_project: [{ key: 'evolvmem', label: '进化记忆系统', delivered_total: 10 }],
    traces: { items: [], total_matching: 0 },
  };
  const raHtml = E.views['recall-analytics']();
  assert.match(raHtml, /id="recall-f-project"[^>]*data-recall-filter="project"/);
  assert.match(raHtml, /data-ss-trigger="recall-f-project"/);
  assert.doesNotMatch(raHtml, /<select[^>]+id="recall-f-project"/);

  // 2. Project manager create & edit parent pickers
  E.handleProjectManagerAction('pm-open-create', {});
  assert.match(E.lastModal.html, /id="pm-c-parent"/);
  assert.match(E.lastModal.html, /data-ss-trigger="pm-c-parent"/);
  assert.doesNotMatch(E.lastModal.html, /<select[^>]+id="pm-c-parent"/);

  E.handleProjectManagerAction('pm-open-edit', { key: 'automation_control' });
  assert.match(E.lastModal.html, /id="pm-e-parent"/);
  assert.match(E.lastModal.html, /data-ss-trigger="pm-e-parent"/);
  assert.doesNotMatch(E.lastModal.html, /<select[^>]+id="pm-e-parent"/);

  // 3. L3 attribution drawer (all 5 dropdowns)
  const attrHtml = E.renderAttributionDrawerBody();
  for (const id of ['attr-ws-key', 'attr-ws-target', 'attr-merge-src', 'attr-merge-tgt', 'attr-rename-proj']) {
    assert.match(attrHtml, new RegExp('data-ss-trigger="' + id + '"'), id + ' must use searchable select');
    assert.doesNotMatch(attrHtml, new RegExp('<select[^>]+id="' + id + '"'), id + ' must not be plain select');
  }

  // 4. Handbook #hb-project-live
  E.state.liveEvolution = {
    handbook_targets: {
      projects: [{ project: 'evolvmem', directory: '/srv/evolvmem' }, { project: 'automation_control', directory: '/srv/ac' }],
      filenames: ['AGENTS.md', 'CLAUDE.md'],
    },
  };
  const hbHtml = E.handbook.render();
  assert.match(hbHtml, /data-ss-trigger="hb-project-live"/);
  assert.doesNotMatch(hbHtml, /<select[^>]+id="hb-project-live"/);

  // 5. Pipeline Track B project backfill #bf-scope-val (offline/sandbox Track B selector)
  ctx.location.protocol = 'file:';
  E.state.apiMode = 'sandbox';
  E.state.backfillScopeMode = 'project';
  E.state.backfillScopeVal = 'evolvmem';
  const pipeHtml = E.views.pipelines();
  assert.match(pipeHtml, /data-ss-trigger="bf-scope-val"/);
  assert.doesNotMatch(pipeHtml, /<select[^>]+id="bf-scope-val"/);
  ctx.location.protocol = 'http:';
  E.state.apiMode = 'live';

  // 6. Experience Library #exp-f-project
  E.state.expSubtab = 'list';
  const expHtml = E.views.experiences();
  assert.match(expHtml, /data-ss-trigger="exp-f-project"/);
  assert.match(expHtml, /id="exp-f-project"/);

  // 7. Manual experience & explicit habit searchable comboboxes
  E.openExperienceEditor();
  assert.match(E.lastModal.html, /id="exp-edit-project"[^>]*data-ss-combo-input="exp-edit-project"/);
  assert.match(E.lastModal.html, /data-ss-combo-toggle="exp-edit-project"/);

  E.openExperienceEditor(null, false, true);
  assert.match(E.lastModal.html, /id="habit-project"[^>]*data-ss-combo-input="habit-project"/);
  assert.match(E.lastModal.html, /data-ss-combo-toggle="habit-project"/);
});

test('combobox semantics separate keyboard navigation, confirmation, dismissal, and Chinese IME composition', () => {
  const h = createHarness();
  const picked = [];
  h.E.searchableSelect.registerHandler('test-pick', (val, opt) => picked.push({ val, label: opt.label }));
  h.E.searchableSelect.render({
    id: 'test-proj',
    value: 'all',
    options: [
      { value: 'all', label: '全部项目' },
      { value: 'evolvmem', label: '进化记忆系统', keywords: 'evolvmem' },
      { value: 'automation_control', label: '集成平台', keywords: 'automation_control' },
    ],
    onChangeAction: 'test-pick',
  });

  const lblEl = { textContent: '全部项目' };
  const hiddenInput = { id: 'test-proj', value: 'all' };
  const trigAttrs = { 'data-ss-trigger': 'test-proj', 'aria-expanded': 'false' };
  const triggerBtn = {
    id: 'test-proj-trigger',
    disabled: false,
    getAttribute: k => trigAttrs[k] ?? null,
    setAttribute: (k, v) => { trigAttrs[k] = String(v); },
    closest: sel => (sel === '[data-ss-trigger]' ? triggerBtn : null),
    querySelector: sel => (sel === '.ss-trigger-label' ? lblEl : null),
    getBoundingClientRect: () => ({ left: 100, top: 100, bottom: 136, width: 220 }),
    focus() { triggerBtn._focused = true; },
  };
  h.elements.set('test-proj', hiddenInput);
  h.elements.set('test-proj-trigger', triggerBtn);

  // 1) Keyboard open via ArrowDown on focused trigger
  let prevented = false;
  h.emit('keydown', { key: 'ArrowDown', target: triggerBtn, preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(h.E.searchableSelect.isOpen(), true);
  assert.equal(trigAttrs['aria-expanded'], 'true');
  const pop = h.getPopover();
  assert.ok(pop);
  assert.equal(pop._searchEl.getAttribute('aria-activedescendant'), 'ss-opt-0');

  // 2) Chinese IME composition: typing pinyin and pressing Enter while composing must NOT filter or confirm
  h.emit('compositionstart', { target: pop._searchEl });
  pop._searchEl.value = 'jicheng';
  h.emit('input', { target: pop._searchEl, isComposing: true });
  h.emit('keydown', { key: 'Enter', target: pop._searchEl, isComposing: true, preventDefault: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), true, 'Enter during IME must not close or pick');
  assert.equal(picked.length, 0);

  // Commit Chinese via compositionend -> filters to 集成平台
  pop._searchEl.value = '集成';
  h.emit('compositionend', { target: pop._searchEl });
  assert.match(pop._listEl.innerHTML, /集成平台/);
  assert.doesNotMatch(pop._listEl.innerHTML, /进化记忆系统/);

  // 3) Keyboard confirm via Enter (outside IME) selects 集成平台
  h.emit('keydown', { key: 'Enter', target: pop._searchEl, isComposing: false, preventDefault: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), false);
  assert.equal(hiddenInput.value, 'automation_control');
  assert.equal(lblEl.textContent, '集成平台');
  assert.deepEqual(picked, [{ val: 'automation_control', label: '集成平台' }]);

  // 4) Mouse open highlights currently selected item (index 2) -> ArrowDown wraps to 0 -> ArrowUp back to 2 -> Escape closes & restores focus
  h.emit('click', { target: triggerBtn, preventDefault: () => {}, stopPropagation: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), true);
  const pop2 = h.getPopover();
  assert.equal(pop2._searchEl.getAttribute('aria-activedescendant'), 'ss-opt-2');
  h.emit('keydown', { key: 'ArrowDown', target: pop2._searchEl, preventDefault: () => {} });
  assert.equal(pop2._searchEl.getAttribute('aria-activedescendant'), 'ss-opt-0');
  h.emit('keydown', { key: 'ArrowUp', target: pop2._searchEl, preventDefault: () => {} });
  assert.equal(pop2._searchEl.getAttribute('aria-activedescendant'), 'ss-opt-2');
  h.emit('keydown', { key: 'Escape', target: pop2._searchEl, preventDefault: () => {}, stopPropagation: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), false);
  assert.equal(triggerBtn._focused, true);
  assert.equal(picked.length, 1);
});

test('combobox mode supports typing, Chinese IME guard, keyboard picking, and custom project names', () => {
  const h = createHarness();
  h.E.searchableSelect.renderCombobox({
    id: 'exp-edit-project',
    value: '',
    options: [
      { value: '', label: '（全局通用 — 不限项目）', keywords: '全局' },
      { value: 'evolvmem', label: '进化记忆系统 (evolvmem)', keywords: 'evolvmem memory' },
      { value: 'automation_control', label: '集成平台 (automation_control)', keywords: '集成平台 自动化' },
    ],
  });
  const inpAttrs = { 'data-ss-combo-input': 'exp-edit-project', 'aria-expanded': 'false' };
  const wrap = { getBoundingClientRect: () => ({ left: 50, top: 200, bottom: 236, width: 300 }) };
  const comboInp = {
    id: 'exp-edit-project',
    value: '',
    disabled: false,
    getAttribute: k => inpAttrs[k] ?? null,
    setAttribute: (k, v) => { inpAttrs[k] = String(v); },
    removeAttribute: k => { delete inpAttrs[k]; },
    closest: sel => (sel === '[data-ss-combo-input]' ? comboInp : sel === '[data-ss-combo-wrap]' ? wrap : null),
    focus() { comboInp._focused = true; },
  };
  h.elements.set('exp-edit-project', comboInp);

  // Open on click, type Chinese via IME (Enter ignored while composing), commit, Enter selects automation_control
  h.emit('click', { target: comboInp, preventDefault: () => {}, stopPropagation: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), true);
  h.emit('compositionstart', { target: comboInp });
  comboInp.value = 'jicheng';
  h.emit('input', { target: comboInp, isComposing: true });
  h.emit('keydown', { key: 'Enter', target: comboInp, isComposing: true, preventDefault: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), true);
  comboInp.value = '集成';
  h.emit('compositionend', { target: comboInp });
  assert.match(h.getPopover()._listEl.innerHTML, /automation_control/);
  h.emit('keydown', { key: 'Enter', target: comboInp, isComposing: false, preventDefault: () => {} });
  assert.equal(h.E.searchableSelect.isOpen(), false);
  assert.equal(comboInp.value, 'automation_control');
});

test('experience list API sends project filter and manual editor sends scope.project on create/edit', async () => {
  const requests = [];
  const h = createHarness(async (url) => {
    requests.push(url);
    return {
      status: 200,
      json: async () => ({
        ok: true,
        total: 1,
        items: [],
        category_counts: { '系统环境经验': 1, '业务经验': 0, '前端经验': 0, '数据经验': 0 },
        projects: [{ project: 'evolvmem', display_name: '进化记忆系统', count: 1 }],
        unscoped_count: 2,
        project_catalog: [{ project: 'evolvmem', display_name: '进化记忆系统', managed: true, status: 'active' }],
      }),
    };
  });
  h.E.state.route = 'experiences';
  h.E.state.expFilters.project = 'evolvmem';
  await h.E.api.loadExperiences();
  assert.ok(requests.some(u => decodeURIComponent(u).includes('project=evolvmem')));
  assert.equal(h.E.state.expProjects.length, 1);
  assert.equal(h.E.state.expUnscopedCount, 2);

  h.E.state.expFilters.project = '__empty__';
  await h.E.api.loadExperiences();
  assert.ok(requests.some(u => decodeURIComponent(u).includes('project=__empty__')));

  // Manual editor create & edit project scope
  const writes = [];
  h.E.api.writeExperience = async (payload) => { writes.push(payload); return { ok: true, note: { id: 'm1', revision: 2 } }; };
  h.E.api.refreshExperienceViews = async () => true;
  for (const id of ['new-exp-cat', 'new-exp-prob', 'new-exp-sol', 'new-exp-reus', 'exp-edit-project', 'new-exp-status', 'new-exp-submit']) {
    h.elements.set(id, { id, value: '', disabled: false, textContent: '', setAttribute() {}, focus() {} });
  }
  h.E.openExperienceEditor();
  h.elements.get('new-exp-cat').value = '前端经验';
  h.elements.get('new-exp-prob').value = '项目下拉框过长';
  h.elements.get('new-exp-sol').value = '改用可搜索组合框';
  h.elements.get('new-exp-reus').value = '项目多时下拉必须支持搜索';
  h.elements.get('exp-edit-project').value = 'evolvmem';
  await h.E.submitExperienceEditor();
  assert.deepEqual(JSON.parse(JSON.stringify(writes[0].scope)), { project: 'evolvmem' });

  // Edit manual note: clear project back to global (empty) while preserving other scope keys
  const existing = {
    id: 'm1', revision: 2, origin: 'manual', status: 'active', category: '前端经验',
    problem: '原问题', solution: '原解法', reusable: '原规则',
    scope: { project: 'evolvmem', os: 'Windows' },
  };
  h.E.openExperienceEditor(existing);
  h.elements.get('exp-edit-project').value = '';
  await h.E.submitExperienceEditor();
  assert.equal(writes[1].action, 'update');
  assert.deepEqual(JSON.parse(JSON.stringify(writes[1].scope)), { os: 'Windows' });
});
