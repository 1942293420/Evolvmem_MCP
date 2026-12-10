const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');

function harness(fetchImpl) {
  const timers = new Map();
  const listeners = new Map();
  let seq = 0;
  let renderCount = 0;
  const ctx = vm.createContext({
    console,
    fetch: fetchImpl,
    location: { protocol: 'http:', hash: '#history', search: '' },
    setTimeout: (fn) => { timers.set(++seq, fn); return seq; },
    clearTimeout: (id) => timers.delete(id),
    setInterval: () => 0,
    clearInterval: () => {},
    addEventListener: () => {},
  });
  ctx.window = ctx;
  ctx.document = {
    readyState: 'complete',
    addEventListener: (name, fn) => {
      if (!listeners.has(name)) listeners.set(name, []);
      listeners.get(name).push(fn);
    },
    getElementById: () => null,
  };
  for (const [, raw] of fs.readFileSync(path.join(assets, 'index.html'), 'utf8').matchAll(/<script src="([^"]+)"/g)) {
    const file = raw.split('?')[0];
    if (file.endsWith('sso-session.js') || file.endsWith('enroll-approval.js')) continue;
    vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), ctx, { filename: file });
  }
  const E = ctx.EvolvMemV2;
  E.state.apiMode = 'live';
  E.state.route = 'history';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.selectedProjectKey = 'tk-daily';
  E.state.historyProjects = [{ key: 'tk-daily', title: 'TK每日发货同步', blocks: 17, deleted: false, kind: 'project' }];
  E.canWrite = () => true;
  E.renderAll = () => { renderCount += 1; };
  E.bindEvents();
  const emit = (name, ev) => {
    for (const fn of listeners.get(name) || []) fn(ev);
  };
  const flush = async () => {
    for (const [id, fn] of [...timers]) {
      timers.delete(id);
      fn();
    }
    await new Promise(setImmediate);
    await new Promise(setImmediate);
  };
  return { E, ctx, emit, timers, flush, getRenderCount: () => renderCount };
}

test('IME composition in #hist-q does not trigger renderAll or premature pinyin search', async () => {
  const calls = [];
  const h = harness(async (url) => {
    calls.push(url);
    const u = new URL(url, 'http://fixture');
    const view = u.searchParams.get('view');
    if (view === 'projects') return { status: 200, json: async () => ({ ok: true, projects: [{ project: 'tk-daily', display_name: 'TK每日发货同步', block_count: 17 }] }) };
    if (view === 'trash') return { status: 200, json: async () => ({ ok: true, items: [] }) };
    if (view === 'search') return { status: 200, json: async () => ({ ok: true, items: [{ block_id: 'b1', title: '配置发货同步', projects: ['tk-daily'] }] }) };
    return { status: 200, json: async () => ({ ok: true, messages: [] }) };
  });

  const input = { id: 'hist-q', value: '' };
  h.emit('compositionstart', { target: input });
  for (const pinyin of ['p', 'pe', 'pei', 'peiz', 'peizh', 'peizhi']) {
    input.value = pinyin;
    h.emit('input', { target: input, isComposing: true });
  }
  // Pressing Enter while composing should NOT submit raw pinyin.
  h.emit('keydown', { target: input, key: 'Enter', isComposing: true, preventDefault: () => {} });
  assert.equal(h.E.state.histQuery, '');
  assert.equal(h.getRenderCount(), 0);
  assert.equal(h.timers.size, 0);
  assert.equal(calls.length, 0);

  // Commit Chinese characters via compositionend (followed by Firefox-style trailing input).
  input.value = '配置';
  h.emit('compositionend', { target: input });
  assert.equal(h.E.state.histQuery, '配置');
  assert.equal(h.getRenderCount(), 0, 'live mode #hist-q must not call synchronous renderAll before search completes');
  assert.equal(h.timers.size, 1);

  // Trailing non-composing input with identical committed text should be deduplicated.
  const timerIdsBefore = [...h.timers.keys()];
  h.emit('input', { target: input, isComposing: false });
  assert.deepEqual([...h.timers.keys()], timerIdsBefore);

  await h.flush();
  assert.ok(calls.some((url) => decodeURIComponent(url).includes('view=search') && decodeURIComponent(url).includes('q=配置')));
  assert.ok(!calls.some((url) => decodeURIComponent(url).includes('peizh')));
});

test('IME composition in #exp-f-q defers scheduleExperienceSearch until compositionend', async () => {
  const calls = [];
  const h = harness(async (url) => {
    calls.push(url);
    return { status: 200, json: async () => ({ ok: true, total: 1, items: [] }) };
  });
  h.E.state.route = 'experiences';
  const input = { id: 'exp-f-q', value: '' };

  h.emit('compositionstart', { target: input });
  input.value = 'jic';
  h.emit('input', { target: input, isComposing: true });
  assert.equal(h.E.state.expFilters.q, '');
  assert.equal(h.getRenderCount(), 0);
  assert.equal(h.timers.size, 0);

  input.value = '集成';
  h.emit('compositionend', { target: input });
  assert.equal(h.E.state.expFilters.q, '集成');
  assert.equal(h.timers.size, 1);

  await h.flush();
  assert.equal(calls.length, 1);
  assert.match(decodeURIComponent(calls[0]), /q=集成/);
});
