// Isolated tests.stage5 v2_live_server fixture only. No real logins or user data.
// Set CELESTIAL_FIXTURE_URL to its loopback origin and EVOLVMEM_SYNTHETIC_FIXTURE=1.
const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const url = process.env.CELESTIAL_FIXTURE_URL;
if (
  !url ||
  !/^http:\/\/127\.0\.0\.1:\d+$/.test(url) ||
  new URL(url).port === "9377" ||
  process.env.EVOLVMEM_SYNTHETIC_FIXTURE !== "1"
)
  throw Error("isolated test server required");
(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE });
  try {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: "zh-CN" });
    await ctx.addCookies([{ name: "evolvmem_session", value: "tok-owner-v2", url }]);
    await ctx.route("**/*", (route) => {
      const req = route.request();
      if (new URL(req.url()).origin !== url) return route.abort();
      if (
        req.method() !== "GET" &&
        !(
          req.method() === "POST" &&
          new URL(req.url()).pathname === "/api/console-v2/review-inbox/decide" &&
          req.postDataJSON()?.user_verdict === "reject"
        )
      )
        return route.abort();
      return route.continue();
    });
    const p = await ctx.newPage(),
      errors = [];
    p.setDefaultTimeout(9500);
    p.on("pageerror", (err) => errors.push(err.message));
    const wait = (ms) => p.waitForTimeout(ms);
    const home = async (path) => {
      await p.goto(url + path);
      await p.waitForFunction(() => window.EvolvMemV2?.state?.liveMetrics);
    };
    const click = (sel) => p.locator(sel).first().click();
    const snap = async (name) => {
      if (process.env.EVOLVMEM_SCREENSHOTS) {
        fs.mkdirSync(process.env.EVOLVMEM_SCREENSHOTS, { recursive: true });
        await p.screenshot({ path: path.join(process.env.EVOLVMEM_SCREENSHOTS, name + ".png") });
      }
    };
    const check = (flag, name) => {
      if (!flag) throw Error(name);
      console.log("PASS", name);
    };
    const waitFor = (sel) => p.locator(sel).first().waitFor({ timeout: 6000 });
    const nav = async (id) => {
      await click('#top-nav [data-route="' + id + '"]');
      await p.waitForFunction(
        (id) => EvolvMemV2.state.route === id && !document.querySelector(".at-loading"),
        id,
      );
      await wait(400);
    };
    let state = "ready",
      scope = "owner-fixture",
      writes = [];
    let disabledResponses = 0;
    const status = (route) => {
      if (state === "disabled") disabledResponses++;
      return route.fulfill({
        status: 200,
        json: {
          central_sso: true,
          authenticated: true,
          native_status: state,
          user_scope: scope,
          name: "测试用户",
          csrf_token: scope === "owner-fixture" ? "csrf-owner-v2-token" : "csrf-peer-v2-token",
        },
      });
    };
    await p.route("**/api/auth/me", status);
    await p.route("**/auth/ops/status", status);
    p.on("request", (r) => {
      if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    try {
      await home("/v2/#review-inbox");
      await waitFor("button[data-act=approve-prop]");
      assert.equal(await p.evaluate(() => EvolvMemV2.state.ownerId), "admin_owner");
      assert.match(await p.innerText("#split-detail-panel"), /prop-req-live-inbox-001/);
      check(await p.isEnabled("[data-act=approve-prop]"), "owner can review");
      await p.fill("[data-review-note]", "合成测试，无原始依据");
      await click("[data-act=toggle-reject-box]");
      await waitFor("[data-act=reject-prop]");
      const rec = p.waitForResponse(
        (r) => r.request().method() === "POST" && r.url().endsWith("/review-inbox/decide"),
      );
      await click("[data-act=reject-prop][data-reason=weak_evidence]");
      const result = await rec;
      const info = await result.json();
      check(result.status() === 200 && info.ok, "submit synthetic rejection");
      await wait(650);
      check(writes.length === 1, "one click one verdict");
      await nav("overview");
      await waitFor("#sky");
      await p.locator(".feed-list [data-at=note]").first().waitFor({ state: "attached" });
      const widths = [320, 390, 768, 1024, 1123, 1280, 1440, 1920];
      for (const width of widths) {
        await p.setViewportSize({ width, height: width === 1123 ? 1209 : width < 500 ? 812 : 910 });
        await wait(120);
        const mobile = await p.locator(".topbar [data-at=menu]").isVisible();
        if (mobile) await click(".topbar [data-at=menu]");
        await waitFor("#top-nav .mini");
        const layout = await p.evaluate(() => {
          const tabs = [...document.querySelectorAll("#top-nav .nav-tab")],
            rects = tabs.map((tab) => tab.getBoundingClientRect());
          const visible = rects.every(
            (r, i) =>
              r.left >= 0 &&
              r.right <= innerWidth + 1 &&
              r.width > 30 &&
              r.height >= 38 &&
              tabs[i].contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)),
          );
          const atlas = new Set(
            tabs.map((el) => getComputedStyle(el.querySelector(".mini")).getPropertyValue("--cell").trim()),
          );
          return {
            visible,
            buttons: tabs.length,
            tiles: atlas.size,
            width: document.documentElement.scrollWidth,
          };
        });
        assert(
          layout.visible && layout.buttons === 9 && layout.tiles === 9 && layout.width <= width + 1,
          JSON.stringify({ width, layout }),
        );
        if (mobile) await p.keyboard.press("Escape");
      }
      check(true, "navigation at " + widths.join(", ") + " px");
      await p.setViewportSize({ width: 1440, height: 960 });
      await wait(250);
      await click(".sky-zoom");
      await wait(980);
      await waitFor("#sky.condensed");
      await waitFor(".feed-list [data-at=note]");
      await click("[data-at=graph][data-mode=bars]");
      await waitFor(".sky-breakdown");
      await click("[data-at=graph][data-mode=stars]");
      await waitFor(".chart-plot svg");
      await click('[data-at=days][data-index="30"]');
      await waitFor(".chart-plot svg");
      await click(".sky-zoom");
      await wait(980);
      await waitFor("#sky.panorama");
      await click("[data-at=theme]");
      assert.equal(await p.getAttribute("html", "data-theme"), "light");
      await click("[data-at=theme]");
      await click(".topbar-utilities summary");
      await click("[data-at=detail-mode]");
      assert.equal(await p.locator("#sky").count(), 0);
      await click(".topbar-utilities summary");
      await click("[data-at=detail-mode]");
      await waitFor("#sky");
      check(true, "zoom, breakdown, trends, theme and detailed overview");
      const bounds = await p.locator("#sky .points").boundingBox();
      await p.mouse.click(bounds.x + bounds.width / 2, bounds.y + bounds.height * (0.448 - 0.089 * 0.287));
      await waitFor(".at-record");
      await click("[data-at=trace]");
      await p.waitForFunction(() => document.querySelector("#drawer-body")?.innerText.includes("rev.1"));
      check(
        !/undefined|NaN/.test(await p.locator("#drawer-body").innerText()),
        "revision from authorized trace",
      );
      await p.keyboard.press("Escape");
      await click("[data-at=find]");
      await p.fill("#spot input", "pg_dumpall");
      await waitFor("#spot [data-at=note]");
      await p.context().addCookies([{ name: "evolvmem_session", value: "tok-peer-v2", url }]);
      scope = "peer-fixture";
      await p.evaluate(() => EvolvMemV2.session.check());
      await waitFor("#sky");
      check(
        await p.evaluate(
          () =>
            !document.querySelector("#spot").open &&
            !document.querySelector("#spot").childElementCount &&
            !document.querySelector("#drawer-body").textContent &&
            !document.body.innerText.includes("PG RLS") &&
            EvolvMemV2.state.ownerId === "peer_viewer" &&
            EvolvMemV2.state.liveMetrics.active_notes === 0,
        ),
        "SSO switch clears prior notes, search and drawer",
      );
      await click("[data-at=library]");
      await p.selectOption("#ctx-lib-sel", "admin_owner");
      await waitFor(".foreign-lib-bar");
      await p.keyboard.press("Escape");
      await waitFor("#sky");
      await p.waitForFunction(() => document.querySelector("#feed-body")?.textContent.includes("PG RLS"));
      check(
        (await p.locator("#sky").count()) === 1 && !(await p.evaluate(() => EvolvMemV2.canWrite())) &&
          !(await p.locator("#sky .at-add").count()),
        "authorized foreign library remains read-only",
      );
      await nav("experiences");
      check(!(await p.locator("[data-act=edit-manual-exp]:visible:enabled").count()), "no peer edit");
      await click("[data-act=switch-lib-self]");
      await p.waitForFunction(
        () => EvolvMemV2.state.libraryCtx === "peer_viewer" && EvolvMemV2.session.dataReady,
      );
      await nav("overview");
      await waitFor("#sky");
      state = "disabled";
      // check() joins a five-second poll if one is in flight. In that case the
      // fixture may already have replied "ready" before the simulated revocation.
      await p.evaluate(() => EvolvMemV2.session.check());
      if (!disabledResponses) {
        console.log("Joined a pre-revocation status check; requesting the disabled response");
        await p.evaluate(() => EvolvMemV2.session.check());
      }
      assert.ok(disabledResponses, "the fixture delivered a disabled response");
      check(
        await p.evaluate(
          () =>
            !document.querySelector("#sky") &&
            !document.querySelector("#top-nav").childElementCount &&
            !document.querySelector("#spot").childElementCount &&
            EvolvMemV2.session.status === "disabled",
        ),
        "authorization lost hides work area",
      );
      check(writes.length === 1, "no other writes");
      assert.deepEqual(errors, []);
    } catch (e) {
      console.log("page errors", errors);
      await snap("failure-acl");
      throw e;
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
