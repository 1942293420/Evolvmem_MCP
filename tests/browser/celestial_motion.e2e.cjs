// Run the real console with local assets and synthetic panel responses only.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const assets = path.resolve(__dirname, "../../evolvmem/web_static");
const origin = "http://127.0.0.1:39257";
const cats = ["业务经验", "系统环境经验", "前端经验", "数据经验"];
const items = Array.from({ length: 1600 }, (_, i) => ({
  id: "item-" + i, category: cats[i % 4], problem: "合成经验 " + i, updated: "2026-12-12",
}));

async function respond(route) {
  const url = new URL(route.request().url()), file = url.pathname;
  if (url.origin !== origin || route.request().method() !== "GET") return route.abort();
  if (file.startsWith("/v2/") || file === "/principles.js") {
    const local = path.resolve(assets, "." + (file === "/v2/" ? "/v2/index.html" : file));
    if (!local.startsWith(assets + path.sep) || !fs.existsSync(local)) return route.abort();
    return route.fulfill({ path: local });
  }
  const json = { ok: true };
  if (file === "/api/auth/me" || file === "/auth/ops/status")
    Object.assign(json, { central_sso: true, authenticated: true, native_status: "ready", user_scope: "sky-fixture", name: "测试用户" });
  else if (file.endsWith("/me"))
    Object.assign(json, { current_user: { id: "owner" }, libraries: [{ id: "owner", display_name: "测试库" }] });
  else if (file.endsWith("/overview"))
    Object.assign(json, { metrics: { active_notes: items.length }, category_counts: Object.fromEntries(cats.map(c => [c, 400])) });
  else if (file.endsWith("/overview/stars")) {
    const id = url.searchParams.get("note_id");
    if (id) json.item = items.find(item => item.id === id);
    else json.items = items;
  } else if (file.endsWith("/history")) json.projects = [];
  else if (file.endsWith("/recall-analytics")) Object.assign(json, { funnel: {}, daily_trend: Array.from({ length: 7 }, (_, i) => ({ date: "2026-12-0" + (i + 1), recalled: i + 1 })) });
  return route.fulfill({ json });
}

async function measure(page) {
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(7000);
  await page.context().route("**/*", respond);
  await page.addInitScript(() => {
    const clear = CanvasRenderingContext2D.prototype.clearRect;
    const draw = CanvasRenderingContext2D.prototype.drawImage;
    window.backgrounds = [];
    CanvasRenderingContext2D.prototype.drawImage = function (image, ...rest) {
      if (this.canvas.classList.contains("backdrop") && image instanceof ImageBitmap)
        backgrounds.push([image.width, image.height]);
      return draw.call(this, image, ...rest);
    };
    window.draws = [];
    CanvasRenderingContext2D.prototype.clearRect = function (...args) {
      if (this.canvas.classList.contains("points")) draws.push(performance.now());
      return clear.apply(this, args);
    };
    window.longTasks = [];
    new PerformanceObserver(list => {
      for (const t of list.getEntries()) longTasks.push(Math.round(t.duration));
    }).observe({ type: "longtask", buffered: true });
  });
  await page.goto(origin + "/v2/#overview");
  await page.waitForSelector(".feed-list [data-at=note]", { state: "attached" });
  await page.evaluate(() => document.fonts.ready);
  const sample = () => page.evaluate(async () => {
    const next = () => new Promise(requestAnimationFrame);
    let prev = await next();
    const frames = [], start = draws.length;
    do {
      const t = await next();
      frames.push(Math.round(t - prev));
      prev = t;
    } while (frames.length < 48);
    const gaps = draws.slice(start + 1).map((t, i) => t - draws[start + i]).sort((a, b) => a - b);
    return { frames: frames.length, draws: draws.length - start, p50: Math.round(gaps[gaps.length >> 1]), maxGap: Math.max(...frames) };
  });
  const initial = await sample();
  async function zoom() {
    return page.evaluate(async () => {
      const el = document.querySelector("#sky"), btn = el.querySelector(".sky-zoom");
      await new Promise(requestAnimationFrame);
      const start = performance.now();
      btn.click();
      const sync = Math.round(performance.now() - start), count = draws.length;
      let prev = start, gap = 0, frames = 0;
      do {
        await new Promise(requestAnimationFrame);
        const now = performance.now();
        gap = Math.max(now - prev, gap);
        prev = now;
        frames++;
      } while (el.classList.contains("flying"));
      return { sync, frames, draws: draws.length - count, maxGap: Math.round(gap), expanded: btn.ariaExpanded };
    });
  }
  const collapse = await zoom();
  await page.waitForTimeout(450);
  if (process.env.EVOLVMEM_SCREENSHOTS) {
    fs.mkdirSync(process.env.EVOLVMEM_SCREENSHOTS, { recursive: true });
    await page.screenshot({ path: path.join(process.env.EVOLVMEM_SCREENSHOTS, "data.png") });
  }
  const expand = await zoom();
  const retained = await page.evaluate(() => {
    const before = document.querySelector("#sky .points");
    const btn = () => document.querySelector("#sky [data-at=focus]");
    btn().click();
    const pressed = btn().getAttribute("aria-pressed");
    btn().click();
    return before === document.querySelector("#sky .points") && pressed === "true" && btn().getAttribute("aria-pressed") === "false";
  });
  console.log(JSON.stringify({ initial, collapse, expand, retained, longTasks: await page.evaluate(() => longTasks), errors }));
  if (process.env.EVOLVMEM_SCREENSHOTS) {
    fs.mkdirSync(process.env.EVOLVMEM_SCREENSHOTS, { recursive: true });
    await page.screenshot({ path: path.join(process.env.EVOLVMEM_SCREENSHOTS, "stars.png") });
  }
  assert.deepEqual(errors, []);
  assert.equal(collapse.expanded, "false");
  assert.equal(expand.expanded, "true");
  assert(initial.draws >= initial.frames - 2, "foreground skipped animation frames");
  assert(retained, "category changes must not replace the sky");
  assert(collapse.draws <= 2 && expand.draws <= 2, "zoom must not redraw all the points on each frame");
  await page.waitForFunction(() => backgrounds.some(([w, h]) => w === innerWidth && h === innerHeight));
  await page.waitForFunction(() => document.querySelectorAll("#sky .backdrop").length === 1);
  await page.locator("[data-mode=bars]").click();
  await page.waitForSelector(".sky-breakdown");
  await page.locator("[data-mode=stars]").click();
  assert((await sample()).draws >= 46, "foreground did not resume after chart mode");
  await page.locator("#sky [data-at=pause]").click();
  await page.waitForTimeout(100);
  const count = await page.evaluate(() => draws.length);
  await page.waitForTimeout(180);
  assert.equal(await page.evaluate(() => draws.length), count, "pause must stop drawing");
  const box = await page.locator("#sky .points").boundingBox();
  await page.mouse.click(box.x + box.width / 2, box.y + box.height * (0.448 - 0.089 * 0.287));
  await page.waitForSelector(".at-record");
  assert.equal(await page.innerText(".rec-id"), items[0].id);
  await page.keyboard.press("Escape");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.reload();
  await page.waitForSelector(".feed-list [data-at=note]", { state: "attached" });
  assert.equal((await sample()).draws, 0);
  assert.equal((await zoom()).frames, 1);
  await page.setViewportSize({ width: 960, height: 700 });
  await page.setViewportSize({ width: 390, height: 812 });
  await page.locator(".sky-zoom").click();
  await page.waitForFunction(() => backgrounds.at(-1)?.join() === "390,812");
  assert.equal(await page.locator("#sky .points").count(), 1);
  if (process.env.EVOLVMEM_SCREENSHOTS)
    await page.screenshot({ path: path.join(process.env.EVOLVMEM_SCREENSHOTS, "mobile.png") });
  await page.addInitScript(() => { window.Worker = undefined; });
  await page.reload();
  await page.waitForSelector(".feed-list [data-at=note]", { state: "attached" });
  assert(await page.evaluate(() => document.querySelector("#sky .backdrop")
    .getContext("2d").getImageData(0, 0, 1, 1).data[3] > 0), "no local fallback sky");
  assert.deepEqual(errors, []);
}

(async () => {
  let server, browser, closing;
  function close() {
    return closing ||= (async () => {
      const timeout = setTimeout(() => server?.kill(), 5000);
      try { await browser?.close(); await server?.close(); }
      finally { clearTimeout(timeout); }
    })();
  }
  const abort = () => close().finally(() => process.exit(1));
  for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) process.once(signal, abort);
  const timer = setTimeout(abort, 65000);
  try {
    server = await chromium.launchServer({ headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE });
    browser = await chromium.connect(server.wsEndpoint());
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, reducedMotion: "no-preference" });
    await measure(page);
    await page.context().close();
  } finally {
    clearTimeout(timer);
    await close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
