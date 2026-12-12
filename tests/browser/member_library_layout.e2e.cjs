// Exercise the shipped v2 page and controls. No network requests leave the synthetic context.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = path.resolve(__dirname, "../../evolvmem/web_static");
const origin = "http://member-layout.test";
const out = process.env.EVOLVMEM_SCREENSHOTS;
const errors = [],
  failures = [];
const libraries = [
  { id: "self", display_name: "我的主库", can_manage_experience: true, can_manage_history: true },
  { id: "member", display_name: "Lin 林晓明", can_read_experience: true, can_read_history: true },
];
function fixture(url, admin) {
  const q = url.searchParams,
    owner = q.get("owner_id") || "self";
  const label = owner === "member" ? "成员" : "本人";
  const projects = Array.from({ length: 22 }, (_, i) => ({
    project: owner + i,
    managed: true,
    display_name: ["库存核对", "每日发货", "数据报表", "订单同步", "客服平台"][i] || "业务项目 " + (i + 1),
    block_count: 19,
    memory_count: 3,
    last_at: "2026-12-11T08:20:00Z",
    description: "核对每日记录和项目进度。",
  }));
  const note = {
    id: "n1",
    category: "业务经验",
    problem: label + "经验",
    solution: "先确认数据所属的业务日。",
    reusable_experience: "检查时区。",
  };
  if (["/api/auth/me", "/auth/ops/status"].includes(url.pathname))
    return {
      central_sso: true,
      authenticated: true,
      user_scope: "member-fixture",
      native_status: "ready",
      name: "示例用户",
      csrf_token: "fixture",
    };
  switch (url.pathname.split("/").pop()) {
    case "me":
      return { ok: true, current_user: { id: "self", is_admin: admin }, libraries };
    case "overview":
      return { ok: true, metrics: { active_notes: 1, pending_live: 1, pending_backfill: 0 } };
    case "experiences":
      return { ok: true, items: [note], total: 1 };
    case "review-inbox":
      return { ok: true, items: [{ ...note, uid: "p1", state: "review", source_track: "live" }] };
    case "history":
      switch (q.get("view")) {
        case "projects":
          return { ok: true, projects, unassigned_count: 0 };
        case "attribution_rules":
          return { ok: true, all_projects: projects };
        case "project":
          return {
            ok: true,
            blocks: Array.from({ length: 19 }, (_, i) => ({
              block_id: owner + i,
              title: label + "会话 " + (i + 1),
              message_count: 1,
              observed_last_at: "2026-12-11T08:20:00Z",
            })),
          };
        case "turns":
          return {
            ok: true,
            messages: [
              { ordinal: 0, role: "user", content: label + "原文", recorded_at: "2026-12-11T08:20:00Z" },
            ],
            has_more: false,
          };
        case "memories":
          return {
            ok: true,
            project: q.get("project_id"),
            active_total: 3,
            history_total: 3,
            total: 3,
            first_at: "2026-11-25",
            last_at: "2026-11-27",
            type_counts: { project_summary: 3 },
            items: ["核对库存记录", "补齐仓库信息", "确认统计范围"].map((title, i) => ({
              title,
              content_type: "project_summary",
              status: "active",
              month: "2026-11",
              occurred_at: "2026-11-" + (27 - i) + "T10:00:00Z",
              l1: label + "记录 · 已完成本次核对，保留来源和核对日期。",
              l2: "详情".repeat(160),
            })),
          };
      }
  }
  return { ok: true };
}
async function run(browser, admin) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
  try {
    await ctx.route("**/*", (route) => {
      const req = route.request(),
        u = new URL(req.url());
      if (u.origin !== origin || req.method() !== "GET") {
        errors.push(req.method() + " " + u.pathname);
        return route.abort();
      }
      if (/^\/(api|auth)\//.test(u.pathname)) return route.fulfill({ json: fixture(u, admin) });
      const file = path.resolve(root, "." + u.pathname + (u.pathname === "/v2/" ? "index.html" : ""));
      if (!file.startsWith(root + path.sep) || !fs.existsSync(file))
        return route.fulfill({ status: 404, body: "" });
      return route.fulfill({ path: file });
    });
    const p = await ctx.newPage();
    p.setDefaultTimeout(5000);
    p.on("pageerror", (err) => errors.push(err.message));
    await p.addInitScript(
      (theme) => localStorage.setItem("evolvmem-celestial-theme", theme),
      admin ? "light" : "dark",
    );
    const $ = (sel) => p.locator(sel).first();
    const shot = async (name) => {
      if (out)
        await p.screenshot({
          path: path.join(out, admin ? "light" : "dark", name + ".png"),
          animations: "disabled",
        });
    };
    const check = (ok, name, info) => {
      if (!ok) failures.push({ name, info });
    };
    const layout = async (name, selectors) => {
      await p.evaluate(() => document.fonts.ready);
      const rects = await p.evaluate(
        (sels) =>
          sels.map((s) => {
            const el = document.querySelector(s),
              r = el.getBoundingClientRect();
            return [r.x, r.y, r.width, r.height].map((v) => Math.round(v));
          }),
        selectors,
      );
      const { width, height } = p.viewportSize();
      console.log(name, width, JSON.stringify(rects));
      check(
        rects.every(
          ([x, y, w, h], i) =>
            w > 110 &&
            h > 150 &&
            y + h <= height + 2 &&
            x + w <= width + 2 &&
            (!i || (Math.abs(y - rects[0][1]) < 2 && x >= rects[i - 1][0] + rects[i - 1][2] - 1)),
        ),
        name,
        rects,
      );
      await shot(name + "-" + width);
    };
    const nav = async (id, selector) => {
      await $('#top-nav [data-route="' + id + '"]').click();
      await $(selector).waitFor();
    };
    try {
      await p.goto(origin + "/v2/#history");
      await $(".chat-bubble").waitFor();
      await $("[data-at=library]").click();
      await p.selectOption("#ctx-lib-sel", "member");
      await $(".foreign-lib-bar").waitFor();
      await p.keyboard.press("Escape");
      await p.getByText("成员原文", { exact: true }).first().waitFor();
      assert.equal(await p.evaluate(() => EvolvMemV2.canWrite()), false);
      assert.equal(await $("[data-act=open-scattered-scan]").count(), 0);
      await layout("member-sessions", [".history-proj-panel", ".list-panel", "#history-reader-panel"]);
      await $("#hist-q").focus();
      assert(
        await $("#hist-q").evaluate((input) => {
          input.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
          EvolvMemV2.renderAll();
          const kept = input === document.activeElement;
          input.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
          return kept;
        }),
        "Chinese composition keeps focus on refresh",
      );
      await $(".extra-filters summary").click();
      await p.evaluate(() => EvolvMemV2.renderAll());
      assert(await $(".extra-filters[open]").isVisible());
      await p.keyboard.press("Escape");
      await $("[data-act=hist-proj-mode][data-val=memories]").click();
      await $(".mem-card").waitFor({ state: "attached" });
      for (const [width, height] of [
        [3696, 1980],
        [2738, 1456],
        [1440, 900],
        [1280, 720],
        [1024, 768],
        [390, 844],
        [375, 667],
        [320, 568],
      ]) {
        await p.setViewportSize({ width, height });
        await layout(
          "member-timeline",
          width > 1060 ? [".history-proj-panel", ".mem-tl-wrap"] : [".mem-tl-wrap"],
        );
        const box = await $(".mem-tl-scroll").boundingBox();
        console.log("timeline content", width, Math.round(box?.height || 0));
        check(
          await $(".mem-tl-wrap").evaluate((e) => e.scrollWidth <= e.clientWidth + 1),
          "timeline width " + width,
        );
        check(box && box.height > 100, "timeline readable " + width, box);
        check(await $("[data-act=switch-lib-self]").isVisible(), "return control " + width);
      }
      await $(".mem-l2-details summary").click();
      await $(".mem-l2-body").waitFor();
      await p.locator(".mem-card").last().scrollIntoViewIfNeeded();
      check(
        await p
          .locator(".mem-card")
          .last()
          .evaluate((e) => {
            const r = e.getBoundingClientRect();
            return (
              r.top < innerHeight &&
              r.bottom > 0 &&
              e.contains(document.elementFromPoint(r.left + 24, r.bottom - 22))
            );
          }),
        "last memory reachable",
      );
      await $(".show-folders").click();
      await $(".history-proj-panel").waitFor();
      await $(".history-proj-panel .hist-proj-card:nth-child(2)").click();
      await $(".history-proj-panel").waitFor({ state: "hidden" });
      await p.waitForFunction(() =>
        document.querySelector(".mem-tl-ident h2")?.textContent.includes("每日发货"),
      );
      await $("[data-act=hist-proj-mode][data-val=sessions]").click();
      await $("[data-act=select-block]").click();
      await $("#history-reader-panel .chat-bubble").waitFor();
      await $(".return-to-list").click();
      await $(".list-panel").waitFor();
      await p.setViewportSize({ width: 1440, height: 900 });
      await nav("projects", ".pm-card");
      check(
        (await $("[data-act=pm-goto-history]").isVisible()) &&
          (await $(".pm-card").evaluate((e) => e.getBoundingClientRect().height < 110)),
        "project list rows fit",
      );
      assert.equal(await $("[data-act=pm-open-create]").count(), 0);
      await shot("member-projects");
      await nav("experiences", "#split-detail-panel");
      await layout("member-experiences", [".list-panel", "#split-detail-panel"]);
      assert.equal(await $("[data-act=edit-manual-exp]:enabled").count(), 0);
      check(
        !!(await $("#split-detail-panel .doc-scroll").count()),
        "experience details scroll independently",
      );
      check(
        !(await $(".doc-more").count()) && !(await $("[data-act=open-new-exp]").count()),
        "no read-only management controls",
      );
      await nav("review-inbox", admin ? "#split-detail-panel" : "#workspace-main .panel");
      if (admin) {
        await layout("member-review", [".list-panel", "#split-detail-panel"]);
        check(!(await $("[data-review-note]:enabled").count()), "read-only review has no active editor");
      } else assert.equal(await $("#split-detail-panel").count(), 0);
      assert.equal(await $("[data-act=approve-prop]:enabled").count(), 0);
      assert.equal(await $(".prop-check").count(), 0);
      await nav("history", ".history-proj-panel");
      await $("[data-act=switch-lib-self]").click();
      await $(".foreign-lib-bar").waitFor({ state: "detached" });
      await $(".history-proj-panel").waitFor();
      await $("[data-act=hist-proj-mode][data-val=memories]").click();
      await $(".mem-card").waitFor({ state: "attached" });
      await layout("own-timeline", [".history-proj-panel", ".mem-tl-wrap"]);
      assert.equal(await p.evaluate(() => EvolvMemV2.canWrite()), true);
      assert.match(await $(".mem-tl-wrap").innerText(), /本人记录/);
    } catch (e) {
      await shot("failure");
      console.log(
        errors,
        failures,
        await p
          .locator("main")
          .innerText()
          .then((s) => s.slice(0, 220)),
      );
      throw e;
    }
  } finally {
    await ctx.close();
  }
}
(async () => {
  let server;
  const stop = async () => {
    const fallback = setTimeout(() => server?.kill(), 5000);
    try {
      await server?.close();
    } finally {
      clearTimeout(fallback);
    }
  };
  const abort = () => stop().finally(() => process.exit(1));
  const timer = setTimeout(abort, 90000);
  for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.once(sig, abort);
  try {
    server = await chromium.launchServer({ headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE });
    const browser = await chromium.connect(server.wsEndpoint());
    await run(browser, true);
    await run(browser, false);
    assert.deepEqual(errors, []);
    assert.deepEqual(failures, []);
    console.log("PASS member and own library layouts, read-only permissions");
  } finally {
    clearTimeout(timer);
    await stop();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
