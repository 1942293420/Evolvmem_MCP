// Only run with the isolated live-server fixture, never with a production cookie.
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const url = process.env.CELESTIAL_FIXTURE_URL;
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(url) && new URL(url).port !== "9377" && process.env.EVOLVMEM_SYNTHETIC_FIXTURE === "1");
const out = process.env.EVOLVMEM_SCREENSHOTS;
async function check(browser) {
  const ctx = await browser.newContext({viewport:{width:1440,height:900}, locale:"zh-CN"});
  try {
    await ctx.addCookies([{name:"evolvmem_session",value:"tok-owner-v2",url}]);
    await ctx.route("**/*", r => new URL(r.request().url()).origin === url && r.request().method()==="GET" ? r.continue() : r.abort());
    const p = await ctx.newPage(), errors=[];
    p.on("pageerror", e=>errors.push(e.message));
    p.setDefaultTimeout(8500);
    if(out) fs.mkdirSync(out,{recursive:true});
    const verify=async (tone,where) => {
      await p.waitForFunction(()=>!document.querySelector(".at-loading"));
      const el=p.locator(".topbar .brand-mark").first();
      await p.waitForFunction(tone=>{
        const mark=document.querySelector(".topbar .brand-mark");
        return mark && getComputedStyle(mark).backgroundImage.includes("galaxy-"+tone+".webp");
      },tone);
      const width=await el.evaluate(async mark=>{
        const s=getComputedStyle(mark), image=new Image();
        image.src=s.backgroundImage.split('"')[1];
        await image.decode();
        await document.fonts.ready;
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
        if(image.naturalWidth!==160 || s.filter!=="none" || !mark.getBoundingClientRect().height) throw Error("Logo missing or filtered");
        return mark.getBoundingClientRect().width;
      });
      assert(width>=34 && width<=52);
      const point=await el.boundingBox();
      assert(point && point.x>=0 && point.x+point.width<=p.viewportSize().width && point.y>=0);
      if(out) await p.locator(".topbar .brand").first().screenshot({path:path.join(out,where+".png")});
      console.log("PASS",where,tone,width);
    };
    const go=async route=>{
      await p.evaluate(r=>{location.hash=r},route);
      await p.waitForFunction(r=>document.querySelector("#workspace-main")?.dataset.page===r,route);
    };
    const theme=async t=>p.selectOption("#theme-preset",t,{force:true});
    await p.goto(url+"/v2/#overview");
    await p.locator("#sky").waitFor();
    await verify("dark","sky");
    await theme("light");
    await verify("dark","silver-sky");
    await go("history");
    await verify("light","history");
    await p.locator("[data-at=theme]").click();
    await verify("dark","history-dark");
    await theme("matrix");
    await verify("light","mist");
    await p.reload();
    await p.waitForFunction(()=>document.documentElement.dataset.theme==="matrix");
    await verify("light","restored");
    for(const route of ["projects","experiences","review-inbox","recall-analytics","evolution","skills","control"]) {
      await go(route);
      await verify("light",route);
    }
    await go("overview");
    await p.locator("#sky").waitFor();
    await verify("dark","mist-sky");
    await p.setViewportSize({width:375,height:820});
    await verify("dark","phone-sky");
    await go("projects");
    await verify("light","phone-projects");
    await p.goto(url+"/v1/");
    const img=p.locator(".brand-mark img").first();
    await img.waitFor();
    assert.match(await img.getAttribute("src"),/galaxy-dark\.webp$/);
    assert.equal(await img.evaluate(async el=>{await el.decode();return el.naturalWidth}),160);
    if(out) await img.screenshot({path:path.join(out,"v1.png")});
    assert.deepEqual(errors,[]);
  } finally {await ctx.close();}
}
(async()=>{
  let server, closing;
  const close=()=>closing ||= (async()=>{
    const kill=setTimeout(()=>server?.kill(),5000);
    try {await server?.close();} finally {clearTimeout(kill);}
  })();
  const abort=()=>close().finally(()=>process.exit(1));
  for(const sig of ["SIGINT","SIGTERM","SIGHUP"]) process.once(sig,abort);
  const timer=setTimeout(abort,95000);
  try {
    server=await chromium.launchServer({headless:true,executablePath:process.env.CHROMIUM_EXECUTABLE});
    await check(await chromium.connect(server.wsEndpoint()));
  } finally {clearTimeout(timer);await close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
