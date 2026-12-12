// Synthetic HTTP + real Chromium CDP IME composition regression test.
// Verifies Chinese Pinyin IME input never detaches or resets search inputs (#hist-q, #exp-f-q, #recall-f-q, #hist-proj-search, #hist-side-proj-q).
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { execFileSync } = require('node:child_process');

const assets = process.env.CONSOLE_V2_ROOT || path.resolve(__dirname, '../../evolvmem/web_static/v2');
const out = process.env.EVOLVMEM_SCREENSHOTS || path.join(os.tmpdir(), 'evolvmem-chinese-ime-browser');

const historyRequests = [];
const expRequests = [];
const recallRequests = [];
const errors = [];
const checks = [];
let searchDelayMs = 0;

const allBlocks = [
  { block_id: 'b-cfg', title: 'TK每日发货同步配置核对', projects: ['tk-daily'], message_count: 6, turn_count: 3, observed_first_at: '2026-12-10T01:00:00Z', observed_last_at: '2026-12-10T06:00:00Z', workspace_path: 'D:\\Synthetic\\TK' },
  { block_id: 'b-int', title: '集成平台拉取订单异常排查', projects: ['tk-daily'], message_count: 8, turn_count: 4, observed_first_at: '2026-12-10T02:00:00Z', observed_last_at: '2026-12-10T07:00:00Z', workspace_path: 'D:\\Synthetic\\TK' },
  { block_id: 'b-fin', title: '资金日报配置校验记录', projects: ['finance'], message_count: 5, turn_count: 2, observed_first_at: '2026-12-10T02:30:00Z', observed_last_at: '2026-12-10T07:30:00Z', workspace_path: 'D:\\Synthetic\\Finance' },
  { block_id: 'b-oth', title: 'TK Daily Dispatch Sync', projects: ['tk-daily'], message_count: 4, turn_count: 2, observed_first_at: '2026-12-10T03:00:00Z', observed_last_at: '2026-12-10T08:00:00Z', workspace_path: 'D:\\Synthetic\\TK' },
];

const allExps = [
  { id: 'exp-cn-1', category: '系统环境经验', status: 'active', origin: 'manual', problem: '集成接口配置超时导致同步中断', solution: '增加重试与配置校验', reusable_experience: '配置变更前先校验超时参数', updated_at: '2026-12-10T06:00:00Z', revision: 1 },
  { id: 'exp-cn-2', category: '业务经验', status: 'active', origin: 'manual', problem: '每日发货明细字段口径不一致', solution: '统一使用北京时区日期', reusable_experience: '核对账期口径后再导出', updated_at: '2026-12-10T05:00:00Z', revision: 1 },
];

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (url.pathname.startsWith('/api/') || url.pathname === '/auth/ops/status') {
    let data = { ok: true };
    if (url.pathname === '/api/auth/me' || url.pathname === '/auth/ops/status') {
      data = { central_sso: true, authenticated: true, user_scope: 'ime-fixture', native_status: 'ready', name: '中文检索测试用户', csrf_token: 'ime-csrf' };
    } else if (url.pathname.endsWith('/me')) {
      data = { ok: true, current_user: { id: 'owner' }, libraries: [{ id: 'owner', display_name: '本人测试库', can_manage_history: true, can_manage_experience: true }] };
    } else if (url.pathname.endsWith('/overview')) {
      data = { ok: true, metrics: { active_notes: 2, pending_live: 0, pending_backfill: 0 }, recent_events: [] };
    } else if (url.pathname.endsWith('/experiences')) {
      expRequests.push(url.search);
      const q = (url.searchParams.get('q') || '').trim();
      const items = q ? allExps.filter((x) => (x.problem + x.solution + x.reusable_experience).includes(q)) : allExps;
      data = { ok: true, total: items.length, items, category_counts: { all: items.length } };
    } else if (url.pathname.endsWith('/recall-analytics')) {
      recallRequests.push(url.search);
      data = {
        ok: true,
        funnel: { matched_total: 1, delivered_total: 1, adopted_total: 1, success_total: 1 },
        options: { clients: ['antigravity'], channels: ['mcp'], projects: ['tk-daily'], categories: ['系统环境经验'] },
        traces: { items: [], next_before_id: null },
        by_note: [],
        by_project: [],
      };
    } else if (url.pathname.endsWith('/recall-tuning')) {
      data = { ok: true, effective: {}, defaults: {} };
    } else if (url.pathname.endsWith('/history')) {
      historyRequests.push(url.search);
      const view = url.searchParams.get('view');
      if (view === 'projects') {
        data = {
          ok: true,
          projects: [
            { project: 'tk-daily', display_name: 'TK每日发货同步', workspace_path: 'D:\\Synthetic\\TK', block_count: 3 },
            { project: 'finance', display_name: '资金日报自动化', workspace_path: 'D:\\Synthetic\\Finance', block_count: 2 },
            { project: 'unrelated', display_name: '无关归档项目', workspace_path: 'D:\\Synthetic\\Other', block_count: 9 },
          ],
          unassigned_count: 0,
        };
      } else if (view === 'trash') {
        data = { ok: true, items: [] };
      } else if (view === 'project') {
        const pid = url.searchParams.get('project_id') || 'tk-daily';
        data = { ok: true, blocks: allBlocks.filter((b) => (b.projects || []).includes(pid)) };
      } else if (view === 'search') {
        const q = (url.searchParams.get('q') || '').trim();
        const proj = url.searchParams.get('project') || '';
        const hits = allBlocks
          .filter((b) => (!proj || (b.projects || []).includes(proj)) && (b.title.includes(q) || q === '退款'))
          .map((b) => ({
            ...b,
            project_display_name: b.projects[0] === 'finance' ? '资金日报自动化' : 'TK每日发货同步',
            match_modes: b.title.includes(q) ? ['lexical', 'vector'] : ['vector'],
            vector_score: 0.62,
            snippet: '命中摘要：' + b.title,
          }));
        const matchedMap = new Map();
        for (const h of hits) {
          const k = h.projects[0];
          const cur = matchedMap.get(k) || { key: k, title: h.project_display_name, hit_count: 0, best_score: 0.8, vector_score: 0.62, project_matched: false };
          cur.hit_count += 1;
          matchedMap.set(k, cur);
        }
        data = {
          ok: true,
          items: hits,
          total: hits.length,
          query: q,
          search_meta: {
            mode: 'hybrid',
            vector_used: true,
            elapsed_ms: 42.5,
            embed_ms: 18.2,
            matched_projects: proj ? undefined : Array.from(matchedMap.values()),
          },
        };
        if (searchDelayMs > 0) {
          res.setHeader('Content-Type', 'application/json');
          return setTimeout(() => res.end(JSON.stringify(data)), searchDelayMs);
        }
      } else if (view === 'turns') {
        data = { ok: true, messages: [{ ordinal: 0, role: 'user', recorded_at: '2026-12-10T06:00:00Z', content: '测试中文搜索会话原文：' + url.searchParams.get('block_id') }], has_more: false };
      }
    }
    res.setHeader('Content-Type', 'application/json');
    return res.end(JSON.stringify(data));
  }
  const rel = url.pathname === '/v2/' || url.pathname === '/' ? 'index.html' : url.pathname.replace(/^\/v2\//, '');
  const file = path.resolve(assets, rel);
  if (!file.startsWith(path.resolve(assets) + path.sep) || !fs.existsSync(file)) {
    res.statusCode = 404;
    return res.end();
  }
  res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript; charset=utf-8' : file.endsWith('.css') ? 'text/css; charset=utf-8' : 'text/html; charset=utf-8');
  res.end(fs.readFileSync(file));
});

async function composeAndCommit(cdp, steps, committedText) {
  for (const text of steps) {
    await cdp.send('Input.imeSetComposition', { text, selectionStart: text.length, selectionEnd: text.length });
  }
  await cdp.send('Input.insertText', { text: committedText });
}

let browser = null;
let browserPid = null;
const watchdog = setTimeout(() => {
  console.error('Chinese IME E2E test timed out after 45s');
  if (browserPid && process.platform === 'win32') {
    try { execFileSync('taskkill', ['/PID', String(browserPid), '/T', '/F'], { stdio: 'ignore' }); } catch (_) {}
  }
  process.exit(1);
}, 45000);
watchdog.unref();

async function closeBrowserSafely() {
  if (!browser) return;
  const b = browser;
  browser = null;
  try {
    await Promise.race([
      b.close(),
      new Promise((_, reject) => setTimeout(() => reject(new Error('browser.close timeout')), 5000)),
    ]);
  } catch (_) {
    if (browserPid && process.platform === 'win32') {
      try { execFileSync('taskkill', ['/PID', String(browserPid), '/T', '/F'], { stdio: 'ignore' }); } catch (_) {}
    }
  }
}

(async () => {
  fs.mkdirSync(out, { recursive: true });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_EXECUTABLE || undefined,
    headless: true,
    args: ['--no-sandbox', '--no-proxy-server'],
  });
  browserPid = browser.process?.()?.pid || null;
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  page.on('pageerror', (e) => errors.push(e.message));
  const cdp = await context.newCDPSession(page);

  const check = (name, pass, detail) => {
    checks.push({ name, pass, detail });
    assert(pass, name + ': ' + JSON.stringify(detail));
  };

  try {
    const baseUrl = `http://127.0.0.1:${server.address().port}/v2/`;

    // 1. History search (#hist-q): real CDP IME composition + async result render + mid-flight IME race
    await page.goto(baseUrl + '#history');
    await page.waitForSelector('#hist-q');
    await page.waitForFunction(() => EvolvMemV2.state.historyBlocks.length === 3);

    check('hist-q has autocomplete=off', await page.locator('#hist-q').getAttribute('autocomplete') === 'off');
    check('hist-search-range defaults to all projects', await page.locator('#hist-search-range').inputValue() === 'all');

    await page.evaluate(() => { window.__histRef = document.getElementById('hist-q'); });
    await page.locator('#hist-q').click();

    const searchCountBefore = historyRequests.filter((q) => q.includes('view=search')).length;
    const projCountBeforeSearch = historyRequests.filter((q) => q.includes('view=projects')).length;
    for (const py of ['p', 'pe', 'pei', 'peiz', 'peizh', 'peizhi']) {
      await cdp.send('Input.imeSetComposition', { text: py, selectionStart: py.length, selectionEnd: py.length });
      const snap = await page.evaluate(() => ({
        sameNode: document.getElementById('hist-q') === window.__histRef,
        focused: document.activeElement === window.__histRef,
        stateQ: EvolvMemV2.state.histQuery,
      }));
      check('hist-q stays mounted during pinyin "' + py + '"', snap.sameNode && snap.focused && snap.stateQ === '', snap);
    }
    await page.waitForTimeout(350);
    const searchCountMidIme = historyRequests.filter((q) => q.includes('view=search')).length;
    check('no raw pinyin search requests sent while composing', searchCountMidIme === searchCountBefore, { searchCountBefore, searchCountMidIme });

    // Commit Chinese text "配置" -> hits b-cfg (tk-daily) + b-fin (finance), excludes unrelated project in Column 1!
    await cdp.send('Input.insertText', { text: '配置' });
    await page.waitForFunction(() => EvolvMemV2.state.historyBlocks.length === 2 && EvolvMemV2.state.historyBlocks[0].id === 'b-cfg');
    const afterCommit = await page.evaluate(() => ({
      sameNode: document.getElementById('hist-q') === window.__histRef,
      focused: document.activeElement === window.__histRef,
      val: document.getElementById('hist-q').value,
      stateQ: EvolvMemV2.state.histQuery,
      firstTitle: document.querySelector('.list-entry-title')?.textContent?.trim(),
    }));
    check('hist-q commits Chinese, searches, renders result, and preserves DOM node',
      afterCommit.sameNode && afterCommit.focused && afterCommit.val === '配置' && afterCommit.stateQ === '配置' && afterCommit.firstTitle === 'TK每日发货同步配置核对',
      afterCommit);
    const projCountAfterSearch = historyRequests.filter((q) => q.includes('view=projects')).length;
    const lastSearchParams = new URLSearchParams(historyRequests.filter((q) => q.includes('view=search')).at(-1) || '');
    const vecUi = await page.evaluate(() => ({
      statusText: document.querySelector('.hist-search-meta-pill')?.textContent?.trim() || '',
      projPill: document.querySelector('.hist-search-proj-pill')?.textContent?.trim() || '',
      matchPill: document.querySelector('.hist-match-pill')?.textContent?.trim() || '',
      snippet: document.querySelector('.hist-search-snippet')?.textContent?.trim() || '',
      sidebarTitles: Array.from(document.querySelectorAll('#history-proj-scroll .hist-proj-title')).map((el) => el.textContent.trim()),
      toggleText: document.getElementById('hist-proj-toggle')?.textContent?.trim() || '',
      modeSummary: document.querySelector('.hist-global-search-summary')?.textContent?.trim() || '',
    }));
    check('searchOnly skips redundant view=projects reload, links Column 1 matched projects, and renders vector UI',
      projCountAfterSearch === projCountBeforeSearch && !lastSearchParams.has('project') &&
      vecUi.statusText.includes('语义+关键词') && vecUi.projPill === 'TK每日发货同步' &&
      vecUi.matchPill.includes('62%') && vecUi.snippet.includes('命中摘要') &&
      vecUi.sidebarTitles.includes('全部命中业务项目') &&
      vecUi.sidebarTitles.includes('TK每日发货同步') &&
      vecUi.sidebarTitles.includes('资金日报自动化') &&
      !vecUi.sidebarTitles.includes('无关归档项目') &&
      vecUi.toggleText.includes('命中 2 个业务项目') &&
      vecUi.modeSummary.includes('跨全部业务项目检索'),
      { projCountBeforeSearch, projCountAfterSearch, lastSearchParams: lastSearchParams.toString(), vecUi });

    // Click matched project "资金日报自动化" in Column 1 -> filters Column 2 to that project while keeping Column 1 matched list!
    await page.locator('#history-proj-scroll [data-act="hist-pick-proj"][data-key="finance"]').click();
    await page.waitForFunction(() => EvolvMemV2.state.histSearchProjectFilter === 'finance' && EvolvMemV2.state.historyBlocks.length === 1 && EvolvMemV2.state.historyBlocks[0].id === 'b-fin');
    const afterFacet = await page.evaluate(() => ({
      sidebarTitles: Array.from(document.querySelectorAll('#history-proj-scroll .hist-proj-title')).map((el) => el.textContent.trim()),
      firstBlockTitle: document.querySelector('.list-entry-title')?.textContent?.trim() || '',
    }));
    check('clicking a matched project in Column 1 narrows Column 2 while keeping matched projects in Column 1',
      afterFacet.firstBlockTitle === '资金日报配置校验记录' &&
      afterFacet.sidebarTitles.includes('全部命中业务项目') &&
      afterFacet.sidebarTitles.includes('TK每日发货同步') &&
      afterFacet.sidebarTitles.includes('资金日报自动化'),
      afterFacet);

    // Click "全部命中业务项目" -> instantly restores all cross-project hits!
    await page.locator('#history-proj-scroll [data-act="hist-clear-search-proj-filter"]').click();
    await page.waitForFunction(() => !EvolvMemV2.state.histSearchProjectFilter && EvolvMemV2.state.historyBlocks.length === 2);
    await page.screenshot({ path: path.join(out, '01-history-chinese-ime.png'), fullPage: true });

    // Mid-flight async render race: slow search for "同步" arrives WHILE user is composing next Chinese word "核对"
    await page.locator('#hist-q').fill('');
    await page.waitForFunction(() => !EvolvMemV2.state.histQuery && EvolvMemV2.state.historyBlocks.length === 1 && EvolvMemV2.state.selectedProjectKey === 'finance');
    const restoredAllProjs = await page.evaluate(() => Array.from(document.querySelectorAll('#history-proj-scroll .hist-proj-title')).map((el) => el.textContent.trim()));
    check('clearing search restores full project list in Column 1', restoredAllProjs.includes('无关归档项目'), restoredAllProjs);
    await page.locator('#history-proj-scroll [data-act="hist-pick-proj"][data-key="tk-daily"]').click();
    await page.waitForFunction(() => EvolvMemV2.state.selectedProjectKey === 'tk-daily' && EvolvMemV2.state.historyBlocks.length === 3);
    await page.evaluate(() => { window.__histRef2 = document.getElementById('hist-q'); });
    await page.locator('#hist-q').click();
    searchDelayMs = 400;
    await composeAndCommit(cdp, ['t', 'to', 'ton', 'tong'], '同步');
    // Wait until debounced search request for "同步" has been sent, while still in flight
    await page.waitForTimeout(320);
    // Start composing "核对" BEFORE the 400ms delayed response for "同步" resolves and calls renderAll()
    await cdp.send('Input.imeSetComposition', { text: 'hed', selectionStart: 3, selectionEnd: 3 });
    // Wait for delayed "同步" response to return and trigger E.renderAll()
    await page.waitForTimeout(550);
    const midRace = await page.evaluate(() => ({
      sameNode: document.getElementById('hist-q') === window.__histRef2,
      focused: document.activeElement === window.__histRef2,
      val: document.getElementById('hist-q').value,
    }));
    check('async search renderAll never detaches #hist-q or clobbers active IME pinyin',
      midRace.sameNode && midRace.focused && midRace.val === '同步hed',
      midRace);
    searchDelayMs = 0;
    await cdp.send('Input.insertText', { text: '配置' });
    // Now value is "同步配置"; verify Enter submits immediately (without waiting 280ms debounce)
    const beforeEnter = Date.now();
    await page.locator('#hist-q').press('Enter');
    await page.waitForFunction(() => EvolvMemV2.state.histQuery === '同步配置');
    const deadline = Date.now() + 2000;
    while (Date.now() < deadline && !historyRequests.some((q) => new URLSearchParams(q).get('q') === '同步配置')) {
      await page.waitForTimeout(20);
    }
    const elapsed = Date.now() - beforeEnter;
    check('Enter triggers Chinese search for composed query promptly',
      historyRequests.some((q) => new URLSearchParams(q).get('q') === '同步配置') && elapsed < 250,
      { elapsed, queries: historyRequests.filter((q) => q.includes('view=search')) });
    await page.screenshot({ path: path.join(out, '01-history-chinese-ime.png'), fullPage: true });
    // Verify switching range to single folder adds project param cleanly without reloading projects
    const projCountBeforeRange = historyRequests.filter((q) => q.includes('view=projects')).length;
    await page.selectOption('#hist-search-range', 'folder');
    await page.waitForFunction(() => EvolvMemV2.state.histSearchRange === 'folder');
    const deadline2 = Date.now() + 2000;
    while (Date.now() < deadline2 && !historyRequests.some((q) => { const p = new URLSearchParams(q); return p.get('view') === 'search' && p.get('project') === 'tk-daily'; })) {
      await page.waitForTimeout(20);
    }
    check('switching range to folder filters by project without redundant projects reload',
      historyRequests.some((q) => { const p = new URLSearchParams(q); return p.get('view') === 'search' && p.get('project') === 'tk-daily'; }) &&
      historyRequests.filter((q) => q.includes('view=projects')).length === projCountBeforeRange);
    await page.selectOption('#hist-search-range', 'all');
    await page.locator('#hist-q').fill('');
    await page.waitForFunction(() => !EvolvMemV2.state.histQuery);

    // 2. History side project filter (#hist-side-proj-q) & picker (#hist-proj-search)
    await page.locator('#hist-side-proj-q').click();
    await page.evaluate(() => { window.__sideRef = document.getElementById('hist-side-proj-q'); });
    await composeAndCommit(cdp, ['z', 'zi', 'zij'], '资金');
    const sideSnap = await page.evaluate(() => ({
      sameNode: document.getElementById('hist-side-proj-q') === window.__sideRef,
      val: document.getElementById('hist-side-proj-q').value,
      titles: Array.from(document.querySelectorAll('#history-proj-scroll .hist-proj-title')).map((el) => el.textContent.trim()),
    }));
    check('hist-side-proj-q filters Chinese projects cleanly via IME',
      sideSnap.sameNode && sideSnap.val === '资金' && sideSnap.titles.includes('资金日报自动化') && !sideSnap.titles.includes('TK每日发货同步'),
      sideSnap);

    // The full project picker now lives under the history filters on wide screens.
    if (!await page.locator('#hist-proj-toggle').isVisible()) {
      await page.locator('.history-filters details.extra-filters > summary').click();
    }
    await page.locator('#hist-proj-toggle').click();
    await page.evaluate(() => { window.__pickerRef = document.getElementById('hist-proj-search'); });
    await composeAndCommit(cdp, ['f', 'fa', 'fah'], '发货');
    const pickerSnap = await page.evaluate(() => ({
      sameNode: document.getElementById('hist-proj-search') === window.__pickerRef,
      val: document.getElementById('hist-proj-search').value,
      opts: Array.from(document.querySelectorAll('#hist-proj-options [role="option"]')).map((el) => el.textContent.trim()),
    }));
    check('hist-proj-search filters Chinese projects cleanly via IME',
      pickerSnap.sameNode && pickerSnap.val === '发货' && pickerSnap.opts.length === 1 && pickerSnap.opts[0].includes('TK每日发货同步'),
      pickerSnap);
    await page.locator('#hist-proj-search').press('Escape');

    // 3. Experience library search (#exp-f-q)
    await page.locator('#top-nav [data-route="experiences"]').click();
    await page.waitForSelector('#exp-f-q');
    await page.waitForFunction(() => EvolvMemV2.state.experiences.length === 2);
    await page.evaluate(() => { window.__expRef = document.getElementById('exp-f-q'); });
    await page.locator('#exp-f-q').click();
    const expReqBefore = expRequests.length;
    await cdp.send('Input.imeSetComposition', { text: 'jicheng', selectionStart: 7, selectionEnd: 7 });
    const expMid = await page.evaluate(() => ({
      sameNode: document.getElementById('exp-f-q') === window.__expRef,
      focused: document.activeElement === window.__expRef,
      stateQ: EvolvMemV2.state.expFilters.q,
    }));
    check('exp-f-q stays intact during Chinese IME pinyin', expMid.sameNode && expMid.focused && expMid.stateQ === '' && expRequests.length === expReqBefore, expMid);
    await cdp.send('Input.insertText', { text: '集成' });
    await page.waitForFunction(() => EvolvMemV2.state.experiences.length === 1 && EvolvMemV2.state.experiences[0].id === 'exp-cn-1');
    const expAfter = await page.evaluate(() => ({
      sameNode: document.getElementById('exp-f-q') === window.__expRef,
      focused: document.activeElement === window.__expRef,
      val: document.getElementById('exp-f-q').value,
      stateQ: EvolvMemV2.state.expFilters.q,
    }));
    check('exp-f-q commits Chinese and preserves DOM node across loading + results renderAll',
      expAfter.sameNode && expAfter.focused && expAfter.val === '集成' && expAfter.stateQ === '集成',
      expAfter);

    // 4. Recall analytics search (#recall-f-q)
    await page.locator('#top-nav [data-route="recall-analytics"]').click();
    await page.waitForSelector('#recall-f-q');
    await page.evaluate(() => { window.__recRef = document.getElementById('recall-f-q'); });
    await page.locator('#recall-f-q').click();
    await composeAndCommit(cdp, ['p', 'pe', 'pei'], '配置');
    await page.waitForTimeout(350);
    const recAfter = await page.evaluate(() => ({
      sameNode: document.getElementById('recall-f-q') === window.__recRef,
      focused: document.activeElement === window.__recRef,
      val: document.getElementById('recall-f-q').value,
      stateQ: EvolvMemV2.state.recallFilters.q,
    }));
    check('recall-f-q commits Chinese and preserves DOM node across renderAll',
      recAfter.sameNode && recAfter.focused && recAfter.val === '配置' && recAfter.stateQ === '配置',
      recAfter);

    check('no browser console/page errors', errors.length === 0, errors);
    console.log(JSON.stringify({ ok: true, passed: checks.length, checks }, null, 2));
  } catch (err) {
    await page.screenshot({ path: path.join(out, 'failure.png'), fullPage: true }).catch(() => {});
    throw err;
  } finally {
    clearTimeout(watchdog);
    await closeBrowserSafely();
    server.close();
  }
})().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
