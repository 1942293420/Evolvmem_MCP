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
  { id: "historyonly", display_name: "仅历史", can_read_history: true, can_read_experience: false },
  { id: "notesonly", display_name: "仅经验", can_read_history: false, can_read_experience: true },
];
function effectFixture() {
  const measured = (n, d, observed = d) => ({
    numerator: n, denominator: d, observed, value: d ? 100 * n / d : null,
  });
  const evidence = (delivered, known, failed) => ({
    delivered, assessable: known, unknown: delivered - known, coverage_pct: 100 * known / delivered,
    adopted: known, not_used: 0, signature_only: known, succeeded: known - failed, failed,
    outcome_unknown: 0, user_confirmed: 0, owner_verdicts: 0, report_disagreements: 0, agent_reports: 0, inapplicable: 0,
  });
  const cost = (numerator, denominator, observed, missing_usage_calls) => ({
    numerator, denominator, observed, missing_usage_calls, status: "unrecorded", value: null,
  });
  const total = evidence(1872, 15, 2);
  const end = "2026-12-12T14:43:00Z";
  const gap = { recent_sessions: 0, last_seen: "2026-12-03T14:36:00Z" };
  return {
    window: { days: 30, start: "2026-11-12T14:43:00Z", end },
    delivery_evidence: {
      total, tracks: { live: evidence(829, 11, 1), backfill: evidence(906, 4, 1), untracked: evidence(137, 0, 0) },
      clients: { "测试客户端": total },
    },
    observation_health: { pitfall: { ...gap, archive_last_seen: end }, correction: gap },
    rework_windows: {
      split_at: "2026-11-27T14:43:00Z", days_per_period: 15,
      repeat_correction: { previous: measured(0, 2), recent: measured(0, 0) },
      repeat_pitfall: { previous: measured(0, 43), recent: measured(0, 1) },
    },
    metrics: [
      ["repeat_correction", "重复纠正率", measured(0, 2), measured(0, 0)],
      ["repeat_pitfall", "重复踩坑率", measured(0, 44), measured(4, 25)],
      ["injection_use", "已核实样本采用率", measured(11, 11, 829), measured(4, 4, 906)],
      ["tokens_per_entry", "单条入库成本", cost(4453214, 228, 3706, 23), cost(1894734, 36, 2444, 1)],
      ["model_pass", "模型通过率", measured(232, 713, 880), measured(36, 127, 147)],
    ].map(([key, label, live, backfill]) => ({
      key, label, live, backfill, unit: key === "tokens_per_entry" ? "token/条" : "%",
      numerator_label: "样例计数", denominator_label: "样本数", source: "example_source", basis: "按记录时间",
    })),
    untracked_injections: 137, meter_start: "2026-11-19T00:00:00Z",
    models: [{ track: "live", client: "测试客户端", model: "模型甲", ...measured(232, 713) }],
    gate_control: { force_review: false, revision: 0 },
  };
}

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
      return {
        ok: true,
        category_counts: { 业务经验: 1 },
        metrics: { active_notes: 1, pending_live: 1, pending_backfill: 0 },
      };
    case "stars":
      assert.notEqual(owner, "historyonly");
      return { ok: true, owner_id: owner, items: [{ ...note, id: owner + "-star" }] };
    case "recall-analytics":
      return {
        ok: true,
        owner_id: owner,
        scope: "library",
        days: 30,
        funnel: {
          recalled_total: 1,
          delivered_total: 1,
          evaluated_total: 1,
          adopted_total: 1,
          helpful_total: 1,
        },
        traces: {
          items: [
            {
              ...note,
              id: "trace-1",
              note_id: "n1",
              problem: "核对仓库交易记录前如何确认业务日？",
              project: "示例项目",
              created_at: "2026-12-11T08:30:00Z",
              client: "codex",
              channel: "mcp",
              note: "已核实业务时区，按当地日期汇总当日记录。",
              solution: "先确认数据所属的业务日，再按日期逐条核对来源。".repeat(9),
            },
          ],
          total_matching: 1,
        },
        daily_trend: [{ day: "2026-12-11", recalled: 1 }],
      };
    case "evolution-and-skills":
      return {
        ok: true,
        owner_id: owner, is_owner: owner === "self", category_gates: { enabled: false }, experience_effectiveness: [],
        effects: q.get("include_effects") === "1" && owner === "self" ? effectFixture() : null,
        skills_catalog:
          owner === "self" && admin
            ? {
                rows: [
                  {
                    name: "daily-check",
                    description: "Check data",
                    presentation: {
                      title_zh: "日报核对",
                      summary_zh: "核对日报的日期与来源。",
                      content_zh: "先确认业务日，再核对明细。",
                    },
                    categories: [{ label: "数据处理" }],
                  },
                  { name: "fallback", description: "Original text" },
                  {
                    name: "Microsoft Playwright CLI",
                    description: "Automate browser interactions, test web pages.",
                  },
                  { name: "ziniao-department", description: "查询部门信息。" },
                  { name: "browser-lifecycle", description: "Edited original, no longer matches." },
                ],
              }
            : { restricted: true },
      };
    case "control":
      return {
        ok: true,
        current_user: { id: "self", is_admin: admin },
        users: libraries.slice(0, 2).map((l) => ({ ...l, is_admin: l.id === "self", enabled: true })),
        grants: [{ viewer_id: "self", owner_id: "member", experience_read: true, history_read: true }],
        team_access: {
          history_dbs: { member: "history_workspace_member" },
          mcp_url: origin + "/mcp",
          web_url: origin,
          member_status: { member: { state: "connected", history_db: { exists: true, block_count: 19 } } },
          credentials: [],
        },
      };
    case "experiences":
      return { ok: true, items: [note], total: 1 };
    case "review-inbox":
      return { ok: true, items: [{ ...note, uid: "p1", state: "review", source_track: "live" }] };
    case "history":
      switch (q.get("view")) {
        case "projects":
          return { ok: true, projects, unassigned_count: 0 };
        case "attribution_rules":
          return {
            ok: true,
            all_projects: projects.map((pr, i) => ({
              ...pr,
              managed: i < 8,
              is_explicit: i < 8,
              aliases: i < 5 ? ["历史名称", "归档目录"] : [],
              origin_folders: ["示例工作区"],
            })),
          };
        case "project":
          return {
            ok: true,
            blocks: Array.from({ length: 19 }, (_, i) => ({
              block_id: owner + i,
              title: label + "会话 " + (i + 1),
              message_count: 2,
              observed_last_at: "2026-12-11T08:20:00Z",
            })),
          };
        case "turns":
          return {
            ok: true,
            messages: [
              { ordinal: 0, role: "user", content: label + "原文", recorded_at: "2026-12-11T08:20:00Z" },
              {
                ordinal: 1,
                role: "assistant",
                content:
                  "已核对业务日期和来源。\n\n**核对结果**\n\n今天的记录已按仓库分组，可以逐条查看明细。",
                recorded_at: "2026-12-11T08:21:00Z",
              },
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
      const bubbles = await p.locator(".chat-bubble").evaluateAll((nodes) =>
        nodes.map((n) => {
          const c = getComputedStyle(n);
          return [
            c.borderLeftWidth,
            c.backgroundColor,
            getComputedStyle(n.querySelector(".history-message")).fontSize,
          ];
        }),
      );
      check(
        bubbles.length === 2 &&
          bubbles.every(([w, b, f]) => parseFloat(w) > 0 && !b.endsWith(", 0)") && parseFloat(f) >= 16) &&
          bubbles[0][1] !== bubbles[1][1],
        "distinct message boundaries",
        bubbles,
      );
      check(
        await $(".brand-mark").evaluate((el, theme) =>
          getComputedStyle(el).backgroundImage.includes("galaxy-" + theme + ".webp") &&
          getComputedStyle(el).filter === "none", admin ? "light" : "dark",
        ),
        "library mark follows its masthead",
      );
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
      await nav("overview", "#sky");
      await p.waitForFunction(() => EvolvMemV2.getVisibleStar("member-star"));
      await p.evaluate(() => document.fonts.ready);
      await p.waitForTimeout(700);
      assert.equal(await $("#sky .at-add").count(), 0);
      for (const width of [390, 1440]) {
        await p.setViewportSize({ width, height: width === 390 ? 844 : 900 });
        await p.waitForTimeout(170);
        const bar = await $(".foreign-lib-bar").boundingBox(),
          top = await $(".topbar").boundingBox(),
          sky = await $(".sky-head").boundingBox();
        check(
          bar.y >= top.y + top.height - 1 &&
            (bar.y + bar.height <= sky.y || bar.x + bar.width <= sky.x) &&
            bar.x + bar.width <= width + 1,
          "member banner " + width,
          { bar, top, sky },
        );
        if (width === 1440) await p.waitForTimeout(600);
        await shot("member-sky-" + width);
      }
      await $(".sky-zoom").click();
      await p.waitForFunction(() => document.querySelector("#sky.condensed:not(.flying)"));
      await shot("member-condensed");
      await nav("history", ".history-proj-panel");
      await $("[data-act=switch-lib-self]").click();
      await $(".foreign-lib-bar").waitFor({ state: "detached" });
      await $(".history-proj-panel").waitFor();
      await $("[data-act=hist-proj-mode][data-val=memories]").click();
      await $(".mem-card").waitFor({ state: "attached" });
      await layout("own-timeline", [".history-proj-panel", ".mem-tl-wrap"]);
      assert.equal(await p.evaluate(() => EvolvMemV2.canWrite()), true);
      assert.match(await $(".mem-tl-wrap").innerText(), /本人记录/);
      await $("[data-act=hist-subtab][data-sub=attribution]").click();
      await $(".attr-target-card").waitFor();
      await shot("organize");
      await $(".attr-target-card details summary").click();
      assert(await $(".attr-target-card .attr-chip-alias").isVisible());
      await $("#attr-right-q").fill("库存核对");
      await p.waitForFunction(() => document.querySelectorAll(".attr-target-card").length === 1);
      await p.setViewportSize({ width: 390, height: 844 });
      for (const id of ["#attr-left-list", "#attr-right-list"]) {
        const rect = await $(id).boundingBox();
        check(rect.height >= 140 && rect.x + rect.width <= 391, "attribution mobile pane " + id, rect);
      }
      await shot("organize-mobile");
      await p.setViewportSize({ width: 1700, height: 980 });
      await nav("recall-analytics", ".ra-stage-btn");
      await $(".ra-stage-btn").click();
      await $(".ra-stage-preview p").waitFor();
      check(
        await $(".ra-stage-preview p").evaluate((el) => parseFloat(getComputedStyle(el).fontSize) >= 14),
        "recall font",
      );
      await shot("recall");
      await p.setViewportSize({ width: 1440, height: 900 });
      await nav("overview", "#sky");
      await p.waitForFunction(() => EvolvMemV2.getVisibleStar("self-star"));
      assert.equal(await p.evaluate(() => EvolvMemV2.getVisibleStar("member-star")), null);
      for (const owner of ["notesonly", "historyonly", "self"]) {
        await $("[data-at=library]").click();
        await p.selectOption("#ctx-lib-sel", owner);
        await p.keyboard.press("Escape");
        await p.waitForFunction(
          (id) =>
            EvolvMemV2.state.libraryCtx === id &&
            EvolvMemV2.session.dataReady &&
            !!EvolvMemV2.state.liveMetrics,
          owner,
        );
        if (owner === "historyonly") assert.equal(await $("#sky").count(), 0);
        else {
          await p.waitForFunction((id) => EvolvMemV2.getVisibleStar(id + "-star"), owner);
          if (owner === "notesonly") assert.equal(await $(".projects-at [data-at=project]").count(), 0);
        }
      }
      await nav("evolution", ".effect-summary");
      const metrics = $(".effect-dashboard");
      assert.match(await metrics.innerText(), /0\.8%/);
      assert.match(await metrics.innerText(), /1,857/);
      assert.match(await metrics.innerText(), /样本不足/);
      assert.match(await metrics.innerText(), /未记录/);
      for (const width of [2700, 1440, 1024, 768, 390, 320]) {
        await p.setViewportSize({ width, height: width === 2700 ? 1360 : 950 });
        await p.evaluate(() => document.fonts.ready);
        const sizes = await metrics.evaluate((el) => {
          const rect = (sel) => el.querySelector(sel).getBoundingClientRect();
          const table = rect(".effect-comparison");
          const header = document.querySelector("#workspace-main .page-head").getBoundingClientRect();
          const aligned = Math.abs(header.x - el.getBoundingClientRect().x) <= 2;
          const aside = rect(".effect-context");
          const clipped = [el, el.parentElement, ...el.querySelectorAll("td, th, dt, dd, strong, .metric-value")]
            .filter((n) => n.clientWidth && n.scrollWidth > n.clientWidth + 1)
            .map((n) => [n.tagName, n.className, n.scrollWidth, n.clientWidth]);
          return { clipped, aligned, side: table.right <= aside.left + 1, stacked: table.bottom <= aside.top + 1 };
        });
        check(sizes.aligned && !sizes.clipped.length && (width >= 1024 ? sizes.side : sizes.stacked), "metrics " + width, sizes);
        console.log("metrics", width, JSON.stringify(sizes));
        if ([2700, 1440, 390].includes(width)) await shot("evolution-" + width);
      }
      for (const item of await p.locator(".effect-details summary, .rework-comparison summary").all()) {
        await item.click();
        assert(await item.evaluate((el) => el.parentElement.open));
        check(await metrics.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "metrics disclosure", await item.innerText());
        await item.click();
      }
      await p.setViewportSize({ width: 1440, height: 900 });
      await $(".effect-breakdown summary").click();
      await p.getByText("测试客户端", { exact: true }).first().waitFor();
      await shot("evolution-evidence");
      await $(".effect-breakdown summary").click();
      assert(await $("[data-act=force-gate-review]").isVisible());
      if (admin) {
        await nav("skills", ".at-skill");
        assert.match(await $(".at-skill").innerText(), /日报核对/);
        const catalog = await $(".at-catalog").innerText();
        assert.match(catalog, /浏览器自动化/);
        assert.match(catalog, /紫鸟 · 部门管理/);
        assert.match(catalog, /Edited original/);
        await $("#skq").fill("Playwright");
        await shot("skills");
        await $("#skq").fill("daily-check");
        assert.equal(await p.locator(".at-skill").count(), 1);
        await $("#skq").fill("日期与来源");
        assert.equal(await p.locator(".at-skill").count(), 1);
        await $("[data-at=skview]").click();
        await $(".at-skill").click();
        await p.getByText("先确认业务日，再核对明细。", { exact: true }).waitFor();
        await shot("skill-detail");
        await nav("control", ".team-row-ops");
        await shot("members");
        await $(".team-devices summary").click();
        assert(await $("[data-act=team-open-issue]").isVisible());
        await $(".team-manage summary").click();
        assert(await $("[data-act=team-open-cleanup]").isVisible());
        await p.setViewportSize({ width: 390, height: 844 });
        await shot("members-mobile");
        await p.setViewportSize({ width: 1440, height: 900 });
        assert(!(await $("#fleet-pol-id").isVisible()));
        await $("[data-team-pane=grants]").click();
        assert.equal(await p.locator("[data-act=team-toggle-grant]:visible").count(), 4);
        await shot("grants");
        await $("[data-team-pane=fleet]").click();
        await $("#fleet-pol-id").waitFor();
        await shot("fleet");
        await $("[data-at=theme]").click();
        await $("[data-team-pane=members]").click();
        await shot("members-dark");
        await $("[data-team-pane=grants]").click();
        await shot("grants-dark");
      }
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
