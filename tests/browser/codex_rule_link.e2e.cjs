// Synthetic only. Intercept all browser requests, including static resources.
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const assets = path.resolve(process.env.CONSOLE_V2_ROOT || path.join(__dirname, "../../evolvmem/web_static/v2"));
const out = process.env.EVOLVMEM_SCREENSHOTS;
const exp = "exp-" + "a".repeat(26), manual = "manual-" + "b".repeat(32);
const origin = "http://127.0.0.1:18961";
const link = (owner, id) => origin + "/v2/?rule=" + owner + "/" + id + "#experiences";
const calls = [], errors = [], writes = [];
let missing = false, wrongOwner = false, loggedIn = true;

async function intercept(route) {
  const req = route.request(), url = new URL(req.url());
  const p = url.pathname, owner = url.searchParams.get("owner_id") || "alice";
  if (req.method() !== "GET" || url.origin !== origin) {
    writes.push(req.method()); return route.abort();
  }
  const json = (data, status=200) => route.fulfill({status,json:data});
  if (p === "/api/auth/me" || p === "/auth/ops/status") {
    return json({central_sso:true,authenticated:loggedIn,user_scope:"test-rule-scope",native_status:"ready",name:"隔离测试"},loggedIn?200:401);
  }
  if (p.endsWith("/me")) return json({ok:true,current_user:{id:"alice"},libraries:[
    {id:"alice",display_name:"我的经验",can_manage_experience:true},
    {id:"peer",display_name:"授权库",can_read_experience:true},
    {id:"limited",can_read_history:true,can_read_experience:false}
  ]});
  if (p.endsWith("/trace")) {
    const id = p.split("/").at(-2);
    calls.push({owner,id});
    if (missing) return json({ok:false,error:"experience_not_found"},404);
    return json({ok:true,owner_id:wrongOwner?"incorrect":owner,note:{id,category:"系统环境经验",revision:2,
      problem:"如何核对网页更新？",solution:"检查正在运行的版本和页面资源。",
      reusable_experience:"用发布包中的文件复测，不在正式库写入测试记录。"}});
  }
  if (p.startsWith("/api/")) return json({ok:true,owner_id:owner,metrics:{},items:[],total:0});
  const f = p === "/principles.js" ? path.resolve(assets,"../principles.js")
    : path.resolve(assets,p==="/v2/"?"index.html":p.replace(/^\/v2\//,""));
  if ((!f.startsWith(assets+path.sep) && p!=="/principles.js") || !fs.existsSync(f)) return route.fulfill({status:404});
  return route.fulfill({path:f});
}

(async()=>{
  let browser, context;
  try {
    browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_EXECUTABLE});
    context = await browser.newContext({viewport:{width:1440,height:900},serviceWorkers:"block"});
    await context.route("**/*",intercept);
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    page.on("pageerror",e=>errors.push(e.message));
    if(out) fs.mkdirSync(out,{recursive:true});
    const body=page.locator("#drawer-backdrop.open #drawer-body");
    const open=async(owner,id)=>{
      await page.goto(link(owner,id));
      await body.locator(".usage-original").waitFor();
      await page.evaluate(async () => {
        await document.fonts.ready;
        const drawer = document.getElementById("drawer-backdrop");
        await Promise.allSettled(drawer.getAnimations({subtree:true}).map(a=>a.finished));
      });
      assert.deepEqual(calls.at(-1),{owner,id});
      assert.match(await body.innerText(),/用发布包中的文件复测/);
      assert.equal(await page.evaluate(()=>EvolvMemV2.state.route),"experiences");
      assert.equal(await page.evaluate(()=>EvolvMemV2.state.libraryCtx),owner);
      assert.equal(await page.evaluate(()=>EvolvMemV2.canWrite()),owner==="alice");
      assert.ok(await body.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    };
    await open("alice",exp);
    if(out) await page.screenshot({path:path.join(out,"rule.png")});
    await page.reload();await body.locator(".usage-original").waitFor();
    assert.equal(calls.length,2);
    await page.keyboard.press("Escape");
    assert.equal(new URL(page.url()).searchParams.has("rule"),false);
    await page.reload();await page.waitForFunction(()=>window.EvolvMemV2?.session.dataReady);
    assert.equal(calls.length,2);
    await page.setViewportSize({width:390,height:844});
    await open("peer",manual);
    if(out) await page.screenshot({path:path.join(out,"mobile.png")});
    await page.goto(link("limited",exp));
    await body.getByText(/没有这条规则的阅读权限/).waitFor();
    await page.goto(link("peer","bad"));
    await body.getByText(/格式有误/).waitFor();
    assert.equal(calls.length,3);
    missing=true;
    await page.goto(link("alice",exp));
    await body.getByText(/暂时无法读取/).waitFor();
    assert.equal(await page.evaluate(()=>EvolvMemV2.state.apiError),null);
    missing=false;wrongOwner=true;
    await page.goto(link("peer",manual));
    await body.getByText(/暂时无法读取/).waitFor();
    assert.equal(await body.locator(".usage-original").count(),0);
    wrongOwner=false;loggedIn=false;
    const url=link("alice",exp);
    await page.goto(url);
    await page.waitForFunction(()=>window.EvolvMemV2?.session.status==="login");
    const next=await page.evaluate(()=>EvolvMemV2.session.loginURL());
    assert.equal(new URL(next,origin).searchParams.get("next"),url.slice(origin.length));
    assert.equal(calls.length,5);
    loggedIn=true;
    await page.evaluate(()=>EvolvMemV2.session.check());
    await body.locator(".usage-original").waitFor();
    assert.deepEqual(calls.at(-1),{owner:"alice",id:exp});
    loggedIn=false;
    await page.evaluate(()=>EvolvMemV2.session.check());
    assert.equal(await page.locator(".usage-original").count(),0);
    assert.deepEqual(errors,[]);assert.deepEqual(writes,[]);
    console.log("PASS owner, reload, close, mobile, read-only, denied, invalid, missing, mismatched owner, login return, revocation");
  } finally {
    try { await context?.close(); } finally { await browser?.close(); }
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
