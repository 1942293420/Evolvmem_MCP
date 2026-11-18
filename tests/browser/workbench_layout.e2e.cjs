const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const assets = path.resolve(process.env.CONSOLE_V2_ROOT || path.join(__dirname, '../../evolvmem/web_static/v2'));
const screenshots = process.env.EVOLVMEM_SCREENSHOTS;
const origin = 'http://fixture-workbench.test';
const library = {id:'owner',display_name:'测试知识库：一个用于窄屏验收的长名字',can_manage_history:true,can_manage_experience:true};
const signedIn = {central_sso:true,authenticated:true,user_scope:'layout-fixture',native_status:'ready',name:'隔离验收账号',csrf_token:'fixture'};

async function serve(request) {
  const url = new URL(request.request().url());
  if (url.origin !== origin || request.request().method() !== 'GET') return request.abort();
  if (url.pathname === '/api/auth/me' || url.pathname === '/auth/ops/status') return request.fulfill({json:signedIn});
  if (url.pathname === '/api/console-v2/me') return request.fulfill({json:{ok:true,current_user:{id:'owner'},libraries:[library]}});
  if (url.pathname === '/api/console-v2/history') {
    const view = url.searchParams.get('view');
    if (view === 'projects') return request.fulfill({json:{ok:true,projects:[{project:'fixture',display_name:'验收文件夹',block_count:1}],unassigned_count:161}});
    if (view === 'project') return request.fulfill({json:{ok:true,blocks:[{block_id:'block-1',title:'测试会话',projects:['fixture'],message_count:1}]}});
    if (view === 'turns') return request.fulfill({json:{ok:true,messages:[{role:'user',content:'只读验收，不使用真实会话。'}],has_more:false}});
  }
  if (url.pathname.startsWith('/api/')) return request.fulfill({json:{ok:true,metrics:{active_notes:123,pending_live:2,pending_backfill:3}}});
  const file = path.resolve(assets, url.pathname.slice('/v2/'.length) || 'index.html');
  if (!file.startsWith(assets + path.sep) || !fs.existsSync(file)) return request.fulfill({status:404});
  return request.fulfill({path:file});
}

async function run() {
  const browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_EXECUTABLE,args:['--no-sandbox','--no-proxy-server']});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:900},reducedMotion:'reduce'});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', serve);
    await page.goto(origin + '/v2/#overview');
    await page.locator('.kpi-card .kpi-value').filter({hasText:'123 条'}).waitFor();
    const checks = [];
    if (screenshots) fs.mkdirSync(screenshots, {recursive:true});
    for (const width of [320,390,768,1024,1280,1440,1920]) {
      await page.setViewportSize({width,height:900});
      const result = await page.evaluate(() => {
        const rect = selector => document.querySelector(selector).getBoundingClientRect();
        const nav = rect('#top-nav');
        const bodyWidth = document.documentElement.scrollWidth;
        const visibleRoutes = [...document.querySelectorAll('#top-nav .nav-tab')].filter(button => {
          const size = button.getBoundingClientRect();
          return size.width > 0 && size.left >= nav.left - 1 && size.right <= nav.right + 1;
        }).length;
        return {bodyWidth,visibleRoutes,header:Math.round(rect('.topbar').height),workspace:Math.round(rect('#workspace-main').width),kpiFit:Math.abs(rect('.kpi-grid').right-document.querySelector('.kpi-card:last-child').getBoundingClientRect().right)};
      });
      assert.ok(result.bodyWidth <= width + 1, `horizontal overflow at ${width}: ${JSON.stringify(result)}`);
      assert.equal(result.visibleRoutes, 7, `all primary routes visible at ${width}: ${JSON.stringify(result)}`);
      if (width <= 390) assert.ok(result.header <= 158, `compact mobile masthead at ${width}: ${JSON.stringify(result)}`);
      if (width >= 1440) assert.ok(result.kpiFit <= 2, `overview cards fill their row at ${width}: ${JSON.stringify(result)}`);
      if (width === 1920) assert.ok(result.workspace >= 1800, `large screens use available width: ${JSON.stringify(result)}`);
      checks.push({width,...result});
      if (screenshots && [390,1440,1920].includes(width)) await page.screenshot({path:path.join(screenshots,`workbench-overview-${width}.png`),fullPage:true});
    }
    await page.setViewportSize({width:390,height:900});
    await page.locator('.topbar-utilities > summary').click();
    await page.locator('#theme-preset').waitFor();
    for (const theme of ['light','dark','matrix']) {
      if (!await page.locator('#theme-preset').isVisible()) await page.locator('.topbar-utilities > summary').click();
      await page.selectOption('#theme-preset', theme);
      await page.waitForFunction(expected => document.documentElement.dataset.theme === expected, theme);
      await page.evaluate(() => EvolvMemV2.openModal('隔离验收', '<button type="button" class="btn btn-primary" id="fixture-primary">确认</button>'));
      const contrast = async () => page.locator('#fixture-primary').evaluate(button => {
        const [foreground,background] = [getComputedStyle(button).color,getComputedStyle(button).backgroundColor];
        const luminance = value => (value.match(/\d+/g)||[]).slice(0, 3).map(channel => Number(channel)/255).reduce((sum, channel, index) => sum + [0.2126,0.7152,0.0722][index] * (channel <= 0.04045 ? channel/12.92 : ((channel+0.055)/1.055)**2.4), 0);
        const levels = [luminance(foreground),luminance(background)].sort((left,right) => right-left);
        return (levels[0]+0.05)/(levels[1]+0.05);
      });
      const before = await contrast();
      await page.hover('#fixture-primary');
      const hover = await contrast();
      assert.ok(before >= 4.5 && hover >= 4.5, `primary text contrast in ${theme}: ${before} / ${hover}`);
      const modal = await page.locator('.modal').evaluate(element => ({left:element.getBoundingClientRect().left,right:element.getBoundingClientRect().right,motion:getComputedStyle(element).animationName}));
      assert.ok(modal.left >= 12 && modal.right <= 378, `modal keeps mobile gutters in ${theme}: ${JSON.stringify(modal)}`);
      assert.equal(modal.motion, 'none', 'respects prefers-reduced-motion');
      if (screenshots && theme !== 'light') await page.screenshot({path:path.join(screenshots,`workbench-modal-${theme}-390.png`)});
      await page.locator('[data-act="close-modal"]').click();
      checks.push({theme,before,hover,modal});
    }
    await page.locator('.topbar-utilities > summary').evaluate(element => { element.parentElement.open=false; });
    await page.locator('#top-nav [data-route="history"]').click();
    await page.waitForSelector('.chat-bubble');
    for (const width of [320,390,768,1024,1280,1920]) {
      await page.setViewportSize({width,height:900});
      await page.locator('.history-dates > summary').click();
      const dates = await page.evaluate(() => {
        const panel = document.querySelector('.history-dates-panel');
        const bounds = panel.getBoundingClientRect();
        const dateFields = [...panel.querySelectorAll('input')].map(field => ({type:field.type,height:field.getBoundingClientRect().height}));
        const clipped = [...panel.querySelectorAll('button,input')].some(control => {
          const controlBounds = control.getBoundingClientRect();
          return controlBounds.left < bounds.left || controlBounds.right > bounds.right;
        });
        return {left:bounds.left,right:bounds.right,bottom:bounds.bottom,doc:document.documentElement.scrollWidth,dateFields,clipped};
      });
      assert.ok(dates.left >= 8 && dates.right <= width - 8 && dates.bottom <= 892 && !dates.clipped && dates.doc <= width + 1, `date filters fit ${width}: ${JSON.stringify(dates)}`);
      assert.ok(dates.dateFields.every(field => field.type === 'date' && field.height >= 40));
      if (screenshots && [320,1280].includes(width)) await page.screenshot({path:path.join(screenshots,`workbench-history-dates-${width}.png`)});
      await page.locator('#hist-date-from').press('Escape');
      assert.equal(await page.locator('.history-dates').getAttribute('open'), null);
      checks.push({width,dates});
    }
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({checks,errors},null,2));
  } finally { await browser.close(); }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
