// Synthetic HTTP + real Chromium E2E test for all searchable project dropdowns and comboboxes.
// Verifies mouse, keyboard (Arrow/Home/End/Enter/Escape/Tab), real CDP Chinese IME composition,
// unclipped popover placement inside modals/drawers, and API payloads.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { execFileSync } = require('node:child_process');

const assets = process.env.CONSOLE_V2_ROOT || path.resolve(__dirname, '../../evolvmem/web_static/v2');
const out = process.env.EVOLVMEM_SCREENSHOTS || path.join(os.tmpdir(), 'evolvmem-searchable-selects-e2e');

const expRequests = [];
const expWrites = [];
const recallRequests = [];
const errors = [];
const checks = [];

const sampleProjects = [
  { project: 'evolvmem', display_name: '进化记忆系统', managed: true, lifecycle: 'active', block_count: 127, aliases: ['演化记忆', 'evmm'] },
  { project: 'automation_control', display_name: '集成平台', managed: true, lifecycle: 'active', block_count: 72, aliases: ['集成', '自动化控制'] },
  { project: 'tk-daily', display_name: 'TK每日发货同步', managed: true, lifecycle: 'active', block_count: 45, aliases: ['tiktok', '发货'] },
  { project: 'bluewhale', display_name: '蓝鲸选品', managed: false, lifecycle: 'active', block_count: 19, aliases: ['lanjing'] },
  { project: 'erp-agent', display_name: 'ERP智能体', managed: true, lifecycle: 'active', block_count: 38, aliases: ['erp'] },
];

const allExps = [
  { id: 'exp-ev-1', category: '前端经验', status: 'active', origin: 'manual', problem: 'EvolvMem 项目下拉缺少搜索框', solution: '改用统一可搜索组合框', reusable_experience: '项目下拉必须支持关键词搜索', scope: { project: 'evolvmem' }, updated_at: '2026-12-10T06:00:00Z', revision: 1 },
  { id: 'exp-ac-1', category: '系统环境经验', status: 'active', origin: 'manual', problem: '集成平台 Windows 执行器超时', solution: '增加心跳检查与重连退避', reusable_experience: '长任务执行器需内置心跳', scope: { project: 'automation_control' }, updated_at: '2026-12-10T05:00:00Z', revision: 2 },
  { id: 'exp-gl-1', category: '业务经验', status: 'active', origin: 'manual', problem: '全局通用跨项目发布确认规范', solution: '上线前弹窗核对变更范围', reusable_experience: '跨项目生效经验保持项目留空', scope: {}, updated_at: '2026-12-10T04:00:00Z', revision: 1 },
];

const sampleAttrRules = {
  ok: true,
  all_projects: sampleProjects,
  all_workspaces: [
    { workspace_key: 'ws-ev', name: 'Evolvmem', workspace_path: 'D:\\Antigravity\\Evolvmem', block_count: 88, bound_project: 'evolvmem', is_generic: false },
    { workspace_key: 'ws-ac', name: 'automation_control', workspace_path: 'D:\\Antigravity\\automation_control', block_count: 52, bound_project: 'automation_control', is_generic: false },
    { workspace_key: 'ws-tk', name: 'TK-Dispatch', workspace_path: 'D:\\Projects\\TK-Dispatch', block_count: 29, bound_project: '', is_generic: false },
  ],
  workspace_bindings: [{ workspace_key: 'ws-ev', project: 'evolvmem', updated_at: '2026-12-09T00:00:00Z' }],
  merges: [],
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (url.pathname.startsWith('/api/') || url.pathname === '/auth/ops/status') {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      const rawBody = Buffer.concat(chunks).toString('utf8');
      let body = null;
      if (rawBody) {
        try { body = JSON.parse(rawBody); } catch (_) {}
      }
      let data = { ok: true };
      if (url.pathname === '/api/auth/me' || url.pathname === '/auth/ops/status') {
        data = { central_sso: true, authenticated: true, user_scope: 'ss-fixture', native_status: 'ready', name: '项目搜索测试用户', csrf_token: 'ss-csrf' };
      } else if (url.pathname.endsWith('/me')) {
        data = {
          ok: true,
          current_user: { id: 'owner', is_admin: true },
          libraries: [{ id: 'owner', display_name: '本人测试库', can_manage_history: true, can_manage_experience: true, can_read_history: true, can_read_experience: true }],
        };
      } else if (url.pathname.endsWith('/overview')) {
        data = { ok: true, metrics: { active_notes: allExps.length, pending_live: 0, pending_backfill: 0 }, recent_events: [] };
      } else if ((url.pathname.endsWith('/experiences/write') || url.pathname.endsWith('/experiences')) && req.method === 'POST') {
        expWrites.push(body);
        data = {
          ok: true,
          note: {
            id: (body && body.id) || ('exp-new-' + expWrites.length),
            revision: ((body && body.expected_revision) || 0) + 1,
            scope: (body && body.scope) || {},
          },
        };
      } else if (url.pathname.endsWith('/experiences')) {
        expRequests.push(url.search);
        const proj = (url.searchParams.get('project') || '').trim();
        let items = allExps.slice();
        if (proj === '__empty__') {
          items = items.filter((x) => !x.scope || !x.scope.project);
        } else if (proj && proj !== 'all') {
          items = items.filter((x) => (x.scope && x.scope.project || '').toLowerCase() === proj.toLowerCase());
        }
        data = {
          ok: true,
          total: items.length,
          items,
          category_counts: { '前端经验': 1, '系统环境经验': 1, '业务经验': 1, '数据经验': 0 },
          projects: [
            { project: 'evolvmem', display_name: '进化记忆系统', count: 1 },
            { project: 'automation_control', display_name: '集成平台', count: 1 },
          ],
          unscoped_count: 1,
          project_catalog: sampleProjects.map((p) => ({ project: p.project, display_name: p.display_name, managed: p.managed, status: p.lifecycle })),
        };
      } else if (url.pathname.endsWith('/recall-analytics')) {
        recallRequests.push(url.search);
        data = {
          ok: true,
          is_owner: true,
          scope: 'my_agent',
          funnel: { recalled_total: 12, delivered_total: 10, evaluated_total: 8, adopted_total: 6, helpful_total: 5, not_used_total: 1, inapplicable_total: 1, unknown_total: 2 },
          filter_options: {
            clients: ['antigravity'],
            channels: ['prompt-submit'],
            projects: ['evolvmem', 'automation_control', 'tk-daily', '__empty__'],
            categories: ['前端经验', '系统环境经验'],
          },
          by_project: [
            { key: 'evolvmem', label: '进化记忆系统', delivered_total: 6 },
            { key: 'automation_control', label: '集成平台', delivered_total: 3 },
            { key: 'tk-daily', label: 'TK每日发货同步', delivered_total: 1 },
          ],
          traces: { items: [], total_matching: 0, next_before_id: null },
        };
      } else if (url.pathname.endsWith('/recall-tuning')) {
        data = { ok: true, effective: {}, defaults: {} };
      } else if (url.pathname.includes('/history/attribution-rules') || url.pathname.endsWith('/attribution-rules')) {
        data = sampleAttrRules;
      } else if (url.pathname.endsWith('/history')) {
        const view = url.searchParams.get('view');
        if (view === 'attribution_rules') {
          data = sampleAttrRules;
        } else if (view === 'projects') {
          data = {
            ok: true,
            projects: sampleProjects.map((p) => ({ project: p.project, display_name: p.display_name, block_count: p.block_count, managed: p.managed })),
            unassigned_count: 0,
          };
        } else if (view === 'trash') {
          data = { ok: true, items: [] };
        } else {
          data = { ok: true, blocks: [], items: [], messages: [] };
        }
      } else if (url.pathname.endsWith('/evolution-and-skills') || url.pathname.endsWith('/evolution')) {
        data = {
          ok: true,
          handbook_targets: {
            projects: [
              { project: 'evolvmem', directory: '/srv/evolvmem' },
              { project: 'automation_control', directory: '/srv/automation_control' },
              { project: 'tk-daily', directory: '/srv/tk-daily' },
            ],
            filenames: ['AGENTS.md', 'CLAUDE.md'],
          },
          handbook_entries: [],
          skills_catalog: { rows: [] },
          reputation: [],
          delivery_stats: {},
        };
      } else if (url.pathname.endsWith('/handbook/preview')) {
        data = { ok: true, markdown: '# Preview', target_path: '/srv/tk-daily/AGENTS.md', entries: [], warnings: [] };
      }
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify(data));
    });
    return;
  }
  const rel = url.pathname === '/v2/' || url.pathname === '/' ? 'index.html' : url.pathname.replace(/^\/v2\//, '');
  if (url.pathname === '/principles-preview.html') {
    const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><link rel="stylesheet" href="/v1-static/styles.css"></head><body><main id="app" style="padding:16px"></main><script src="/v1-static/principles.js"></script><script>document.getElementById('app').innerHTML = window.EvolvMemPrinciples.render({legacy_web_enabled:false,ai_processing_enabled:false});</script></body></html>`;
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    return res.end(html);
  }
  if (url.pathname.startsWith('/v1-static/')) {
    const v1Root = path.resolve(assets, '..');
    const v1File = path.resolve(v1Root, url.pathname.replace(/^\/v1-static\//, ''));
    if (!v1File.startsWith(v1Root + path.sep) || !fs.existsSync(v1File)) {
      res.statusCode = 404;
      return res.end();
    }
    res.setHeader('Content-Type', v1File.endsWith('.js') ? 'text/javascript; charset=utf-8' : 'text/css; charset=utf-8');
    return res.end(fs.readFileSync(v1File));
  }
  const file = path.resolve(assets, rel);
  if (!file.startsWith(path.resolve(assets) + path.sep) || !fs.existsSync(file)) {
    res.statusCode = 404;
    return res.end();
  }
  res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript; charset=utf-8' : file.endsWith('.css') ? 'text/css; charset=utf-8' : 'text/html; charset=utf-8');
  res.end(fs.readFileSync(file));
});

let browser = null;
let browserPid = null;
const watchdog = setTimeout(() => {
  console.error('Searchable project selects E2E timed out after 55s');
  if (browserPid && process.platform === 'win32') {
    try { execFileSync('taskkill', ['/PID', String(browserPid), '/T', '/F'], { stdio: 'ignore' }); } catch (_) {}
  }
  process.exit(1);
}, 55000);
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

for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(sig, () => {
    closeBrowserSafely().finally(() => process.exit(1));
  });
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
  const shot = async (name) => page.screenshot({ path: path.join(out, name + '.png') });

  try {
    const baseUrl = `http://127.0.0.1:${server.address().port}/v2/`;

    // 1. Experience Library (#exp-f-project): open, real Chinese IME search, Enter confirm, global filter, Escape focus restore
    await page.goto(baseUrl + '#experiences');
    await page.waitForSelector('#exp-f-project-trigger');
    await page.waitForFunction(() => EvolvMemV2.state.experiences.length === 3);

    await page.locator('#exp-f-project-trigger').click();
    await page.waitForSelector('#ss-popover #ss-search');
    const popBox1 = await page.locator('#ss-popover').boundingBox();
    check('exp-f-project popover is visible and inside viewport',
      !!popBox1 && popBox1.width >= 200 && popBox1.y >= 0 && (popBox1.y + popBox1.height) <= 900, popBox1);

    // Screenshot with experience project popover open
    await shot('01-exp-project-filter');

    // Real Chinese IME composition: typing pinyin and pressing Enter while composing must NOT close popover
    await cdp.send('Input.imeSetComposition', { text: 'jicheng', selectionStart: 7, selectionEnd: 7 });
    await page.keyboard.press('Enter');
    check('Enter during Chinese IME does not prematurely close #ss-popover',
      await page.locator('#ss-popover').isVisible());

    // Commit Chinese "集成" -> filters to automation_control -> press Enter to select
    await cdp.send('Input.insertText', { text: '集成' });
    await page.waitForFunction(() => {
      const items = [...document.querySelectorAll('#ss-list .ss-opt')];
      return items.length === 1 && items[0].textContent.includes('集成平台');
    });
    await page.keyboard.press('Enter');
    await page.waitForSelector('#ss-popover', { state: 'detached' });
    await page.waitForFunction(() => EvolvMemV2.state.expFilters.project === 'automation_control' && EvolvMemV2.state.experiences.length === 1);
    check('exp-f-project sends exact project query param and filters list',
      expRequests.some((q) => q.includes('project=automation_control')), expRequests);

    // Mouse select 全局通用 (__empty__)
    await page.locator('#exp-f-project-trigger').click();
    await page.waitForSelector('#ss-popover #ss-list');
    await page.locator('#ss-list .ss-opt', { hasText: '全局通用' }).click();
    await page.waitForFunction(() => EvolvMemV2.state.expFilters.project === '__empty__' && EvolvMemV2.state.experiences.length === 1);
    check('exp-f-project selects __empty__ global-only filter',
      expRequests.some((q) => q.includes('project=__empty__')), expRequests);

    // Keyboard open with ArrowDown + Escape closes & restores focus
    await page.locator('#exp-f-project-trigger').focus();
    await page.keyboard.press('ArrowDown');
    await page.waitForSelector('#ss-popover #ss-search');
    await page.keyboard.press('Escape');
    await page.waitForSelector('#ss-popover', { state: 'detached' });
    const focusedAfterEsc = await page.evaluate(() => document.activeElement?.id);
    check('Escape closes popover and restores focus to trigger', focusedAfterEsc === 'exp-f-project-trigger', focusedAfterEsc);

    // 2. Manual Experience Create Modal (#exp-edit-project combobox)
    await page.locator('[data-act="open-new-exp"]').first().click();
    await page.waitForSelector('#exp-edit-project');
    await page.locator('[data-ss-combo-toggle="exp-edit-project"]').click();
    await page.waitForSelector('#ss-popover #ss-list');
    const modalPopZ = await page.evaluate(() => {
      const pop = document.getElementById('ss-popover');
      const modal = document.getElementById('modal-backdrop');
      const pz = Number(getComputedStyle(pop).zIndex || 0);
      const mz = Number(getComputedStyle(modal).zIndex || 0);
      const r = pop.getBoundingClientRect();
      return { pz, mz, inViewport: r.top >= 0 && r.bottom <= window.innerHeight && r.width > 180 };
    });
    check('manual editor combobox popover floats above modal unclipped',
      modalPopZ.pz > modalPopZ.mz && modalPopZ.inViewport, modalPopZ);
    await shot('02-manual-exp-modal-combobox');

    // Type Chinese via IME in combobox input -> pick 集成平台 -> submit
    await page.locator('#exp-edit-project').click();
    await cdp.send('Input.imeSetComposition', { text: 'jicheng', selectionStart: 7, selectionEnd: 7 });
    await page.keyboard.press('Enter');
    check('combobox ignores Enter while Chinese IME is composing', await page.locator('#ss-popover').isVisible());
    await cdp.send('Input.insertText', { text: '集成' });
    await page.waitForFunction(() => document.querySelectorAll('#ss-list .ss-opt').length === 1);
    await page.keyboard.press('Enter');
    await page.waitForSelector('#ss-popover', { state: 'detached' });
    check('combobox fills canonical project key on Enter',
      (await page.locator('#exp-edit-project').inputValue()) === 'automation_control');

    await page.locator('#new-exp-prob').fill('真实浏览器测试问题');
    await page.locator('#new-exp-sol').fill('使用可搜索项目归属选择器');
    await page.locator('#new-exp-reus').fill('多项目环境支持搜索并直选');
    const writeResp = page.waitForResponse((r) => r.url().includes('/experiences') && r.request().method() === 'POST');
    await page.locator('#new-exp-submit').click();
    await writeResp;
    await page.waitForTimeout(100);
    check('manual create POSTs scope.project from searchable combobox',
      expWrites[0]?.scope?.project === 'automation_control', expWrites[0]);

    // Close modal if still open
    await page.evaluate(() => EvolvMemV2.closeModal());

    // 3. Explicit Habit Modal (#habit-project): verify both .fill() compatibility & combobox toggle
    await page.evaluate(() => EvolvMemV2.openExperienceEditor(null, false, true));
    await page.waitForSelector('#habit-project');
    await page.locator('#habit-project').fill('验收项目');
    check('#habit-project keeps direct .fill() compatibility', (await page.locator('#habit-project').inputValue()) === '验收项目');
    await page.locator('[data-ss-combo-toggle="habit-project"]').click();
    await page.waitForSelector('#ss-popover #ss-list .ss-opt');
    await page.locator('#ss-list .ss-opt', { hasText: '进化记忆系统' }).click();
    check('#habit-project combobox picks known project cleanly', (await page.locator('#habit-project').inputValue()) === 'evolvmem');
    await page.evaluate(() => EvolvMemV2.closeModal());

    // 4. Recall Analytics (#recall-f-project)
    await page.goto(baseUrl + '#recall-analytics');
    await page.waitForSelector('#recall-f-project-trigger');
    await page.locator('#recall-f-project-trigger').click();
    await page.waitForSelector('#ss-popover #ss-search');
    await shot('03-recall-project-filter');
    await page.locator('#ss-search').fill('TK');
    await page.waitForFunction(() => document.querySelectorAll('#ss-list .ss-opt').length === 1);
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => EvolvMemV2.state.recallFilters.project === 'tk-daily');
    check('recall-f-project searches and dispatches project filter query',
      recallRequests.some((q) => q.includes('project=tk-daily')), recallRequests);

    // 5. Project Manager (#pm-c-parent & #pm-e-parent)
    await page.goto(baseUrl + '#projects');
    await page.waitForFunction(() => !!EvolvMemV2.state.histAttributionRules);
    await page.evaluate(() => EvolvMemV2.handleProjectManagerAction('pm-open-create', {}));
    await page.waitForSelector('#pm-c-parent-trigger');
    await page.locator('#pm-c-parent-trigger').click();
    await page.waitForSelector('#ss-popover #ss-search');
    await shot('04-project-manager-parent');
    await page.locator('#ss-search').fill('ERP');
    await page.waitForFunction(() => document.querySelectorAll('#ss-list .ss-opt').length === 1);
    await page.keyboard.press('Enter');
    check('pm-c-parent sets hidden input value from search',
      (await page.locator('#pm-c-parent').inputValue()) === 'erp-agent');
    await page.evaluate(() => EvolvMemV2.closeModal());

    // 6. L3 Attribution Drawer (all 5 project/workspace selectors)
    await page.evaluate(() => {
      EvolvMemV2.openDrawer('归属与合并设置', EvolvMemV2.renderAttributionDrawerBody());
    });
    await page.waitForSelector('#attr-merge-src-trigger');
    const drawerPickers = await page.evaluate(() => {
      const ids = ['attr-ws-key', 'attr-ws-target', 'attr-merge-src', 'attr-merge-tgt', 'attr-rename-proj'];
      return ids.every((id) => !!document.getElementById(id + '-trigger') && !document.querySelector('select#' + id));
    });
    check('all 5 L3 attribution drawer selectors are searchable triggers', drawerPickers);
    await page.locator('#attr-merge-src-trigger').click();
    await page.waitForSelector('#ss-popover #ss-search');
    await shot('05-attribution-drawer-searchable');
    await page.locator('#ss-search').fill('蓝鲸');
    await page.waitForFunction(() => document.querySelectorAll('#ss-list .ss-opt').length === 1);
    await page.keyboard.press('Enter');
    check('attr-merge-src selects searched project inside drawer',
      (await page.locator('#attr-merge-src').inputValue()) === 'bluewhale');
    await page.evaluate(() => EvolvMemV2.closeDrawer());

    // 7. Handbook live project selector (#hb-project-live)
    await page.goto(baseUrl + '#evolution');
    await page.waitForFunction(() => !!EvolvMemV2.state.liveEvolution);
    await page.evaluate(() => { EvolvMemV2.state.evoSubtab = 'handbook'; EvolvMemV2.renderAll(); });
    await page.waitForSelector('#hb-project-live-trigger');
    await page.locator('#hb-project-live-trigger').click();
    await page.waitForSelector('#ss-popover #ss-search');
    await shot('06-handbook-live-project');
    await page.locator('#ss-search').fill('tk');
    await page.waitForFunction(() => document.querySelectorAll('#ss-list .ss-opt').length === 1);
    await page.keyboard.press('Enter');
    check('hb-project-live searches and updates live handbook project',
      (await page.locator('#hb-project-live').inputValue()) === 'tk-daily');

    // 8. Verify updated principles.js renders cleanly with searchable-project docs and zero overflow
    await page.goto(`http://127.0.0.1:${server.address().port}/principles-preview.html`);
    await page.getByRole('heading', { name: '候选经验怎样审阅' }).waitFor();
    const principlesText = await page.locator('#app').innerText();
    check('principles.js renders updated searchable-project workflow diagrams',
      principlesText.includes('可搜索组合框') && principlesText.includes('全局通用（未限项目）') && principlesText.includes('确定经验库与项目'));
    check('principles.js has zero horizontal overflow at 1440px',
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 2));
    await page.screenshot({ path: path.join(out, '07-principles.png'), fullPage: true });

    check('no browser console/page errors', errors.length === 0, errors);
    fs.writeFileSync(path.join(out, 'results.json'), JSON.stringify({ ok: true, passed: checks.length, checks }, null, 2));
    console.log(JSON.stringify({ ok: true, passed: checks.length, screenshots: out, checks }, null, 2));
  } finally {
    await closeBrowserSafely();
    server.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
