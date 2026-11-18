const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const assets = process.env.CONSOLE_V2_ROOT || path.resolve(__dirname, '../../evolvmem/web_static/v2');

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_EXECUTABLE, args:['--no-sandbox','--no-proxy-server']});
  const page = await browser.newPage({viewport:{width:1280,height:800}, reducedMotion:'reduce'});
  const errors = [], writes = [];
  let authorized = true;
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => {
    const request = route.request();
    const target = new URL(request.url());
    if (target.origin !== 'http://overlay-fixture.test') return route.abort();
    if (request.method() !== 'GET') { writes.push(target.pathname); return route.abort(); }
    if (['/api/auth/me','/auth/ops/status'].includes(target.pathname)) {
      return route.fulfill({status:authorized ? 200 : 401,json:{central_sso:true,authenticated:authorized,user_scope:'scope-overlay',native_status:'ready',name:'测试用户'}});
    }
    if (target.pathname === '/api/console-v2/me') {
      return route.fulfill({json:{ok:true,current_user:{id:'overlay-user'},libraries:[{id:'overlay-user',can_manage_experience:true,can_manage_history:true}]}});
    }
    if (target.pathname.startsWith('/api/')) return route.fulfill({json:{ok:true}});
    const file = path.resolve(assets,target.pathname === '/v2/' ? 'index.html' : target.pathname.replace(/^\/v2\//,''));
    if (file.startsWith(path.resolve(assets)+path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({path:file});
    return route.fulfill({status:404});
  });
  const focused = () => page.evaluate(() => document.activeElement?.id || document.activeElement?.dataset?.act);
  try {
    await page.goto('http://overlay-fixture.test/v2/');
    await page.waitForFunction(() => EvolvMemV2.session.dataReady);
    const launcher=page.locator('[data-act="open-cmd"]');
    await launcher.click();
    assert.equal(await focused(),'cmd-search-input');
    assert.equal(await page.locator('#workspace-main').evaluate(el => el.inert),true);
    await page.locator('#cmd-search-input').fill('历史');
    await page.locator('#cmd-search-input').press('Home');
    await page.locator('#cmd-search-input').press('Delete');
    assert.equal(await page.locator('#cmd-search-input').inputValue(),'史');
    assert.equal(await page.locator('#cmd-search-input').evaluate(el=>el.selectionStart),0);
    assert.match(await page.locator('#cmd-search-results').innerText(),/历史会话/);
    await page.locator('#cmd-search-input').press('ArrowDown');
    assert.equal(await focused(),'cmd-jump');
    await page.keyboard.press('Tab');
    assert.equal(await focused(),'close-modal');
    await page.keyboard.press('Shift+Tab');
    assert.equal(await focused(),'cmd-jump');
    await page.keyboard.press('Escape');
    assert.equal(await focused(),'open-cmd');
    assert.equal(await page.locator('#workspace-main').evaluate(el=>el.inert),false);
    assert.equal(await page.locator('.overlay-releasing').count(),0);

    await page.emulateMedia({reducedMotion:'no-preference'});
    await launcher.click();
    const release = await page.evaluate(() => {
      EvolvMemV2.closeModal();
      const panel = document.getElementById('modal-backdrop');
      return {releasing:panel.classList.contains('overlay-releasing'),content:getComputedStyle(panel.querySelector('[role="dialog"]')).display,
        pointer:getComputedStyle(panel).pointerEvents,active:document.activeElement.dataset.act};
    });
    assert.deepEqual(release,{releasing:true,content:'none',pointer:'none',active:'open-cmd'});
    await page.waitForFunction(() => !document.querySelector('.overlay-releasing'));
    await page.emulateMedia({reducedMotion:'reduce'});

    const settings=page.locator('.topbar-utilities summary');
    await settings.click();await page.locator('[data-act="open-diag"]').click();
    assert.equal(await focused(),'close-drawer');
    await page.keyboard.press('Control+k');
    assert.equal(await focused(),'cmd-search-input');
    await page.keyboard.press('Escape');
    assert.equal(await focused(),'close-drawer');
    assert.equal(await page.locator('#drawer-backdrop').evaluate(el=>el.inert),false);
    await page.keyboard.press('Escape');
    assert.equal(await focused(),'open-diag');
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('.topbar-utilities').evaluate(el=>el.open),false);

    const experience=page.locator('#top-nav [data-route="experiences"]');
    await experience.focus();await page.keyboard.press('Enter');
    await page.waitForFunction(() => document.activeElement?.matches('#top-nav [data-route="experiences"][aria-current="page"]'));
    await page.locator('[data-act="open-new-exp"]').click();
    await page.locator('#new-exp-prob').fill('合成编辑内容');
    await page.keyboard.press('Control+k');
    assert.equal(await page.locator('#new-exp-prob').inputValue(),'合成编辑内容');
    assert.equal(await page.locator('#cmd-search-input').count(),0);
    authorized=false;
    await page.evaluate(() => EvolvMemV2.session.check({resume:false}));
    assert.equal(await page.locator('.topbar').evaluate(el=>el.inert),false);
    assert.equal(await page.locator('#workspace-main').evaluate(el=>el.inert),false);
    assert.equal(await page.locator('#new-exp-prob').count(),0);
    await page.keyboard.press('Control+k');
    assert.equal(await page.locator('#modal-backdrop.open').count(),0);
    assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);
    console.log('Overlay focus loop and dismissal, stable search caret, navigation focus, editor and SSO verified.');
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1;});
