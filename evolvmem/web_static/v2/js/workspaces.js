(() => {
  "use strict";
  if (
    typeof window === "undefined" ||
    !window.document?.querySelector ||
    !window.EvolvMemV2?.isProduction?.() ||
    !window.document?.getElementById?.("workspace-main")?.classList ||
    !window.document?.getElementById?.("top-nav")?.before
  )
    return;
  const D = document,
    $ = (q, r = D) => r?.querySelector(q),
    all = (q, r = D) => [...(r?.querySelectorAll(q) || [])];
  let folderWatch,
    icon,
    esc,
    route = "",
    mobileRead = false,
    projectWatch,
    recalls = new Set(),
    recentBlock,
    readingMode = false,
    inboxQuery = "";
  const node = (cls, html = "", tag = "div") => {
    const el = D.createElement(tag);
    el.className = cls;
    el.innerHTML = html;
    return el;
  };
  function action(key, label, i, cls = "") {
    const b = node("tool " + cls, icon(i, 16) + label, "button");
    b.type = "button";
    b.dataset.desk = key;
    return b;
  }
  function labeled(b, name) {
    if (!b) return;
    b.title = b.getAttribute("title") || b.textContent.trim();
    b.textContent = name;
  }
  function move(box, ...args) {
    for (let el of args) if (el) box.append(el);
  }
  function disclosure(label, ico, cls = "") {
    const el = node(
      "fold " + cls,
      "<summary>" + icon(ico, 15) + "<span>" + label + "</span>" + icon("ChevronDown", 13) + "</summary>",
      "details",
    );
    return el;
  }
  function search(input, text) {
    if (!input || input.parentElement.classList.contains("desk-search")) return;
    const box = node("desk-search", icon("Search", 16));
    input.before(box);
    box.append(input);
    input.placeholder = text;
  }
  function heading(main, s) {
    const head = $(".history-heading,.page-head,.pm-head", main);
    if (!head) return;
    const h = $("h1", head);
    if (h)
      h.textContent = {
        history: "历史会话",
        projects: "项目管理",
        experiences: "经验库",
        "review-inbox": "审阅箱",
      }[s.route];
    for (const b of all("[data-act=hist-subtab]", head))
      labeled(
        b,
        { browse: "浏览会话", attribution: "归属编排", capture: "跨端续接" }[b.dataset.sub] || b.textContent,
      );
    for (const b of all("[data-act=exp-subtab]", head))
      labeled(
        b,
        { list: "全部经验", interceptions: "提炼拦截", pipelines: "提取记录", rollback: "模型回滚" }[
          b.dataset.sub
        ] || b.textContent,
      );
    const add = $("[data-act=open-new-exp]", head);
    if (add) add.innerHTML = icon("Plus", 15) + " 新增经验";
  }
  function projects(main) {
    const root = $(".pm-shell", main);
    if (!root) return;
    if (!root.dataset.polish) {
      root.dataset.polish = "1";
      const banner = $(".pm-sync-banner", root),
        kpi = $(".pm-kpi-strip", root);
      if (banner || kpi) {
        const pending = disclosure(
          banner ? "有待同步记录" : "项目统计",
          banner ? "Clock" : "Activity",
          "sync-summary",
        );
        const box = node("sync-more");
        move(box, kpi, banner);
        pending.append(box);
        $(".pm-head-actions", root)?.prepend(pending);
      }
      for (const b of all(".pm-tab", root)) {
        const label = {
          managed: "正式项目",
          unconfirmed: "待确认",
          archived: "已归档与杂项",
          audit: "迁移记录",
        }[b.dataset.tab];
        if (label) {
          b.title = b.textContent.trim();
          b.firstChild.textContent = label + " ";
        }
      }
      search($("#pm-search-input", root), "搜索项目、简介或目录");
      const create = $("[data-act=pm-open-create]", root);
      if (create) create.innerHTML = icon("Plus", 15) + " 新建项目";
      labeled($(".pm-head-actions [data-act=pm-goto-cluster]", root), "聚类编排");
    }
    for (const box of all(".pm-triage-row .pm-triage-actions:not([data-polish])", root)) {
      box.dataset.polish = "1";
      const row = box.closest(".pm-triage-row"),
        items = node("triage-more");
      items.hidden = true;
      for (const el of all("button", box))
        if (!["pm-goto-history"].includes(el.dataset.act) && !el.textContent.trim().startsWith("看记忆"))
          items.append(el);
      if (items.childElementCount) {
        const toggle = action("expand-triage", "", "Ellipsis", "pm-more");
        toggle.title = "管理项目";
        toggle.setAttribute("aria-label", "管理项目");
        toggle.setAttribute("aria-expanded", "false");
        box.append(toggle);
        row.append(items);
      }
    }
    const grid = $(".pm-card-grid", root);
    if (!grid || grid.dataset.polish) return;
    grid.dataset.polish = "1";
    const cards = all(".pm-card", grid);
    if (!cards.length) return;
    grid.prepend(
      node(
        "pm-columns",
        "<span>项目名称</span><span>项目简介</span><span>会话</span><span>演进记忆</span><span>最近记录</span><span>状态</span><span>操作</span>",
      ),
    );
    cards.forEach((card, i) => {
      const title = $(".pm-card-title", card),
        sub = $(".pm-card-sub code", card),
        desc = $(".pm-card-desc", card),
        status = $(".pm-status-badge", card),
        metrics = all(".pm-metric-tag", card),
        history = $("[data-act=pm-goto-history]", card);
      if (!title || !desc || !sub) return;
      const n = title.textContent,
        key = sub.textContent;
      let obj;
      try {
        obj = JSON.parse(desc.textContent);
      } catch {}
      const intro = desc.classList.contains("is-empty") ? "" : obj?.purpose || desc.textContent.trim();
      const row = node("project-row"),
        name = action("expand-project", "", "Folder", "project-name"),
        more = action("expand-project", "", "Ellipsis", "pm-more");
      const hue = [...key].reduce((v, c) => v + c.codePointAt(0), 0) % 5;
      name.innerHTML =
        '<span class="square c' +
        hue +
        '">' +
        icon("Folder", 19) +
        "</span><span><b>" +
        esc(n) +
        "</b><small>" +
        esc(key) +
        "</small></span>";
      name.title = n + " · 展开项目";
      more.title = "展开更多操作";
      more.setAttribute("aria-label", "展开 " + n + " 的操作");
      for (const el of [name, more]) el.setAttribute("aria-expanded", "false");
      const description = node("project-brief", esc(intro || "暂无简介"), "button");
      description.type = "button";
      description.title = intro ? "查看完整简介" : "展开项目";
      if (intro) {
        description.dataset.at = "intro";
        description.dataset.payload = JSON.stringify({ ...obj, headline: n, purpose: intro });
      } else description.dataset.desk = "expand-project";
      const time = metrics[3]?.textContent.trim() || "—",
        date = node("project-date", esc(time.split(/\s*~\s*|\s*～\s*/).at(-1)));
      date.title = time;
      const metric = (v, t) =>
        node("project-count", esc($("strong", v)?.textContent || "0") + "<small>" + t + "</small>");
      const ops = node("project-ops");
      if (history) {
        history.textContent = "查看会话";
        ops.append(history);
      }
      ops.append(more);
      move(row, name, description, metric(metrics[0], "会话"), metric(metrics[1], "记忆"), date, status, ops);
      const details = node("project-more");
      details.hidden = true;
      const origSub = $(".pm-card-sub", card);
      if (origSub) $("code", origSub)?.remove();
      if (intro) {
        desc.textContent = intro;
        desc.classList.add("expanded-copy");
      }
      move(
        details,
        origSub,
        desc,
        $(".pm-card-metrics", card),
        $(".pm-card-links", card),
        $(".pm-card-foot", card),
      );
      card.replaceChildren(row, details);
    });
  }
  function history(main, s) {
    const filters = $(".history-filters", main),
      split = $(".history-split", main);
    if (filters && !$(".history-search", filters)) {
      const bar = $(".filter-bar", filters),
        mode = $(".hist-proj-mode-bar:not(.is-global-search)", main),
        advanced = disclosure("筛选", "SlidersHorizontal", "extra-filters"),
        controls = node("filter-body");
      const input = $("#hist-q", bar),
        side = $("#hist-side-proj-q", main),
        box = node("history-search");
      if (!bar) return;
      if (input) {
        move(box, input, $("#hist-search-range", bar));
        search(input, "搜索标题或对话正文");
      }
      const pills = $(".cat-pills", bar),
        switcher = $(".attr-seg", mode);
      if (switcher) {
        for (const b of all("button", switcher))
          b.firstChild.textContent = b.dataset.val === "sessions" ? "会话原文 " : "演进记忆 ";
      }
      const picker = $("#hist-project-picker", bar);
      const scan = $("[data-act=open-scattered-scan]", mode);
      labeled(scan, "扫描散落会话");
      const opts = $(".hist-list-actions", split),
        provenance = $(".hist-provenance-bar", split);
      move(
        controls,
        $(".hist-group-switch", bar),
        $("[data-act=hist-toggle-children]", bar),
        pills,
        scan,
        opts,
        provenance,
      );
      const organize = $("[data-act=open-attribution-workbench]", bar);
      if (organize) {
        labeled(organize, "打开项目归属编排");
        controls.append(organize);
      }
      if (!switcher && mode) move(controls, mode);
      else mode?.remove();
      advanced.append(controls);
      if (s.histIncludeChildren || s.histGrouping === "workspace" || s.histScope !== "projects")
        advanced.classList.add("filtered");
      const date = $(".history-dates", bar);
      const pick = action("show-folders", "项目", "Folders", "show-folders");
      pick.setAttribute("aria-label", "切换项目");
      if (picker) {
        picker.classList.add("alt-picker");
        controls.prepend(picker);
      }
      move(bar, pick, switcher, box, date, advanced);
      if (side) search(side, "查找项目");
      if (s.histScope !== "projects" && pills) {
        let scope = $(".cat-pill.active", pills);
        if (scope) pick.lastChild.nodeValue = scope.innerText || scope.textContent;
      }
    }
    if (!split) return;
    split.classList.toggle("with-reader", !!$("#history-reader-panel", split));
    for (const card of all(".hist-proj-card:not([data-polish])", split)) {
      card.dataset.polish = "1";
      const meta = $(".hist-proj-meta", card),
        origin = $(".hist-proj-origin", card);
      card.title = [card.title, meta?.textContent, origin?.textContent].filter(Boolean).join(" · ");
      if (meta) {
        const val = $("span", meta)?.textContent;
        if (val) meta.textContent = val;
      }
      if (origin) origin.remove();
      card.prepend(node("folder-glyph", icon("Folder", 16), "span"));
    }
    for (const el of all("[data-act=select-block]:not([data-polish])", split)) {
      el.dataset.polish = "1";
      const list = $(".list-entry-meta", el),
        d = list?.lastElementChild;
      if (d) {
        d.title = d.textContent;
        d.textContent = d.textContent.replace(/^\d{4}-/, "").replace("T", " ");
      }
      const tag = $(".hist-recall-pill", el);
      if (tag) {
        const count = tag.textContent.match(/\d+/)?.[0];
        if (count) {
          tag.innerHTML = icon("Sparkles", 12) + count;
          list?.append(tag);
        }
      }
      const origin = $(".hist-origin-pill", el);
      if (origin) {
        el.title = "来源 · " + origin.textContent;
        origin.remove();
      }
      const tags = $(".hist-entry-tags", el);
      if (tags && !tags.childElementCount) tags.remove();
    }
    const picked = $(".hist-proj-card.active .hist-proj-title", main),
      label = $(".show-folders", main);
    if (label && picked && s.histScope === "projects" && label.lastChild?.nodeType === 3) {
      label.title = picked.textContent;
      const short = node("current-project", esc(picked.textContent), "span");
      label.lastChild.replaceWith(short);
    }
    const reader = $("#history-reader-panel", main);
    if (!reader || reader.dataset.polish) return;
    reader.dataset.polish = "1";
    const head = $(".history-reader-head", reader),
      meta = $(".history-reader-meta", reader),
      toolbar = $(".hist-recall-toolbar", reader);
    if (!head) return;
    for (const p of all(".history-prose", reader)) {
      const t = p.firstChild;
      if (!t || t.nodeType !== 3) continue;
      if (/^---+$/.test(p.textContent.trim())) {
        p.classList.add("chat-divider");
        continue;
      }
      const m = t.nodeValue.match(/^#{1,6}\s+([^\n]+)\n/);
      if (m) {
        const h = D.createElement("h3");
        h.textContent = m[1];
        t.nodeValue = t.nodeValue.slice(m[0].length);
        p.prepend(h);
      }
    }
    const exp = $(".read-export", reader);
    if (exp) {
      exp.title = "导出当前已读内容";
      exp.innerHTML = icon("Download", 14) + " 导出";
      meta?.append(exp);
    }
    labeled($("[data-act=history-source-info]", reader), "来源");
    if (toolbar) {
      const count = $(".hist-recall-toolbar-title", toolbar)?.textContent.match(/\d+/)?.[0];
      const t = action("recall-tools", "召回 " + (count || "") + " 次", "Sparkles", "recall-trigger");
      toolbar.hidden = !s.histRecallContextOnly && !s.histFocusRecallId;
      t.setAttribute("aria-expanded", String(!toolbar.hidden));
      meta?.append(t);
    }
    const block = $("#history-reader-scroll", reader)?.dataset.blockId;
    if (block !== recentBlock) {
      recalls.clear();
      recentBlock = block;
    }
    for (const [i, r] of all(".hist-recall-turn", reader).entries()) {
      const n = all(".hist-recall-item", r).length,
        head = $(".hist-recall-turn-head", r);
      const t = action("inline-recall", "召回了 " + n + " 条经验", "Sparkles", "inline-toggle");
      t.dataset.index = $(".hist-recall-item", r)?.dataset.historyRecallRow || String(i);
      t.innerHTML += icon("ChevronDown", 13);
      r.prepend(t);
      t.title = head?.textContent.trim() || "展开召回记录";
      const open = recalls.has(t.dataset.index) || !!s.histRecallContextOnly || !!$(".hist-recall-card-focus", r);
      t.setAttribute("aria-expanded", String(open));
      r.classList.toggle("opened", open);
    }
    for (const t of all(".chat-time", reader)) {
      t.title = t.textContent;
      t.textContent = t.textContent.replace("记录时间：", "").replace(/^\d{4}-/, "");
    }
    for (const r of all(".chat-role", reader))
      r.prepend(node("chat-pic", icon(r.closest(".user") ? "UserRound" : "Sparkles", 14), "span"));
  }
  function filterInbox(root = D) {
    const q = inboxQuery.toLowerCase().trim();
    let count = 0;
    for (const li of all("#split-list-scroll .review-item", root)) {
      li.hidden = !!q && !li.textContent.toLowerCase().includes(q);
      if (!li.hidden) count++;
    }
    const msg = $(".inbox-no", root);
    if (msg) msg.hidden = !!count;
    const badge = $(".match-count", root);
    if (badge) badge.textContent = q ? count + " 条" : "";
  }
  function knowledge(main, s) {
    const exp = s.route === "experiences",
      split = $(".split-workspace", main),
      panel = $("#split-detail-panel", main);
    if (!split || !panel) return;
    const list = $(".list-panel", split),
      strip = $(".filter-strip", main);
    if (exp && strip && !$(".extra-filters", strip)) {
      const filter = $(".filter-bar", strip),
        input = $("#exp-f-q", filter);
      if (filter && input) {
        const adv = disclosure("筛选", "SlidersHorizontal", "extra-filters"),
          box = node("filter-body");
        const f = s.expFilters || {};
        if (f.origin !== "all" || f.project !== "all" || f.status !== "active") adv.classList.add("filtered");
        const sort = $("#exp-f-sort", filter);
        for (const c of [...filter.children])
          if (c !== input && c !== sort && !c.matches(".badge")) box.append(c);
        adv.append(box);
        move(filter, input, sort, adv);
        search(input, "搜索问题、方案或规则");
        const total = $(".filter-bar>.badge", strip),
          title = $(".list-head>strong", list);
        if (total && title) {
          title.textContent = "经验列表 · " + total.textContent;
          total.remove();
        }
      }
    }
    if (!exp && list && !$(".inbox-search", list) && $(".review-item", list)) {
      const input = node(
        "inbox-search",
        icon("Search", 15) +
          '<input type="search" aria-label="筛选本页提案" id="desk-inbox" placeholder="在本页查找提案" autocomplete="off"/><span class="match-count"></span>',
      );
      $("input", input).value = inboxQuery;
      const scroll = $("#split-list-scroll", list);
      scroll.before(input);
      scroll.append(node("inbox-no", "本页没有匹配的提案"));
      filterInbox(main);
    }
    for (const li of all(".list-entry:not([data-polish])", list)) {
      li.dataset.polish = "1";
      const time = $(".list-entry-meta>.mono", li);
      if (time) {
        time.title = time.textContent;
        time.textContent = time.textContent.split("T")[0];
      }
      const status = $(".list-entry-meta>span:first-child>.badge:nth-child(2)", li);
      if (status && ["生效中", "待审阅", "待审"].includes(status.textContent.trim())) status.remove();
      const chip = $(".exp-recall-chip", li);
      if (chip) {
        li.title = chip.textContent.trim();
        chip.remove();
      }
    }
    if (panel.dataset.polish || !panel.childElementCount) return;
    panel.dataset.polish = "1";
    if (panel.children.length < 2) return;
    const first = panel.firstElementChild;
    if ($(".tag-row", first)) first.classList.add("doc-top");
    const question = $(".prose-lead", panel);
    if (question) question.parentElement.classList.add("question");
    const doc = node("doc-scroll");
    const side = node("decision-pane");
    if (exp) {
      const buttons = $(".doc-top>div:last-child:not(.tag-row)", panel);
      if (buttons && $("button", buttons)) {
        const actions = disclosure("管理", "Ellipsis", "doc-more"),
          box = node("filter-body");
        const edit = $('[data-act="edit-manual-exp"]', buttons);
        if (edit) {
          edit.remove();
          edit.classList.add("edit-note");
          edit.title = "编辑手工经验";
          edit.setAttribute("aria-label", edit.title);
          edit.innerHTML = icon("SquarePen", 14) + "<span>编辑</span>";
        }
        while (buttons.firstChild) box.append(buttons.firstChild);
        if (edit) buttons.append(edit);
        if (box.childElementCount) {
          actions.append(box);
          buttons.append(actions);
        }
      }
      for (const t of all(":scope>.tag-row", panel))
        if (!$(".badge", t) && /适用场景[：:]?$/.test(t.textContent.trim())) t.hidden = true;
      for (const p of all(".prose-section", panel))
        if ($("h3", p)?.textContent.includes("召回与实际效果")) {
          const more = disclosure("召回与实际效果", "Activity", "doc-stats");
          p.before(more);
          $("h3", p).remove();
          more.append(p);
        }
    } else {
      const field = $("fieldset", panel),
        gate = $(".gate-recommendation", panel),
        guide = $("[id^=review-guidance-]", panel);
      if (field && $("[data-act=approve-prop]", field)) {
        side.append(node("decision-title", "<h3>审阅意见</h3>"));

        move(side, field, gate);
        if (guide) {
          side.append(guide);
          guide.classList.add("guide");
        }
      }
    }
    const foot = $(":scope>.l3-bar", panel);
    for (const c of [...panel.childNodes]) if (c !== foot) doc.append(c);
    panel.append(doc);
    if (foot) doc.append(foot);
    if (side.childElementCount) {
      panel.append(side);
      panel.classList.add("with-decision");
    }
  }
  function mobile(main) {
    const split = $(".split-workspace", main),
      panel = $("#split-detail-panel,#history-reader-panel", main);
    main.classList.toggle("reading", !!(mobileRead && panel));
    if (!split || !panel || $(".return-to-list", panel)) return;
    const controls = $(".history-reader-meta,.doc-top", panel);
    if (controls) {
      if ($(".decision-pane", panel))
        controls.append(action("jump-review", "写意见", "SquarePen", "jump-review"));
      const focus = action("reading-mode", "", readingMode ? "Minimize2" : "Maximize2", "reading-mode");
      focus.setAttribute("aria-label", readingMode ? "退出专注阅读" : "专注阅读");
      focus.title = focus.getAttribute("aria-label");
      const inlineTools = $(".doc-more", controls)?.parentNode;
      if (inlineTools) inlineTools.prepend(focus);
      else controls.append(focus);
    } else {
      readingMode = false;
    }
    main.classList.toggle("focusing", readingMode);
    panel.prepend(action("list", "返回列表", "ArrowLeft", "return-to-list"));
  }
  window.resetWorkspaceLayout = function (main) {
    folderWatch?.disconnect();
    projectWatch?.disconnect();
    folderWatch = projectWatch = recentBlock = undefined;
    route = inboxQuery = "";
    mobileRead = readingMode = false;
    recalls.clear();
    main.classList.remove("focusing", "reading", "show-projects");
  };
  // Layout follows the active view. Permissions stay with the data and action handlers.
  const E = window.EvolvMemV2;
  E.usesWorkspaceLayout = function () {
    const s = E.state;
    return !!s.ownerId && (s.libraryCtx === s.ownerId || E.isForeignLibrary()) &&
      ["projects", "history", "experiences", "review-inbox"].includes(s.route);
  };
  // Normalize the detached tree before app-shell compares the path to the live IME input.
  // Moving an active input even within the same document would cancel its composition.
  E.prepareWorkspaceFragment = function (fragment, input) {
    const s = E.state;
    if (!icon || !E.usesWorkspaceLayout() || route !== s.route) return;
    if (route === "history") history(fragment, s);
    else if (route === "projects") projects(fragment);
    else if (route === "experiences" || route === "review-inbox") knowledge(fragment, s);
    if (input.closest("details.extra-filters[open]")) {
      const advanced = $(".extra-filters", fragment);
      if (advanced) advanced.open = true;
    }
  };
  window.arrangeWorkspace = function (E, main, ic, x) {
    icon = ic;
    esc = x;
    const s = E.state;
    if (route !== s.route) {
      route = s.route;
      mobileRead = false;
      readingMode = false;
      main.classList.remove("focusing");
      inboxQuery = "";
      recalls.clear();
      main.classList.remove("reading", "show-projects");
      projectWatch?.disconnect();
      folderWatch?.disconnect();
    }
    if (!E.usesWorkspaceLayout() || $(".at-loading", main))
      return;
    heading(main, s);
    if (route === "projects") {
      projects(main);
      const root = $("#pm-results-wrap", main);
      if (root) {
        projectWatch?.disconnect();
        projectWatch = new MutationObserver(() => projects(main));
        projectWatch.observe(root, { childList: true });
      }
    } else if (route === "history") {
      history(main, s);
      folderWatch?.disconnect();
      const rail = $("#history-proj-scroll", main);
      if (rail) {
        folderWatch = new MutationObserver(() => {
          history(main, s);
          rail.scrollTop = 0;
        });
        folderWatch.observe(rail, { childList: true });
      }
    } else knowledge(main, s);
    mobile(main);
  };
  D.addEventListener("input", (e) => {
    if (e.target.id === "desk-inbox") {
      inboxQuery = e.target.value;
      filterInbox();
    }
  });
  D.addEventListener(
    "click",
    (e) => {
      const main = $("#workspace-main"),
        b = e.target.closest("[data-desk]"),
        a = e.target.closest("[data-act]")?.dataset.act;
      if (!e.target.closest(".history-proj-panel,.show-folders")) main.classList.remove("show-projects");
      for (const box of all(".fold[open]:not(.doc-stats)")) if (!box.contains(e.target)) box.open = false;
      if (["select-block", "select-exp", "select-proposal"].includes(a)) {
        mobileRead = true;
        mobile(main);
      }
      if (["hist-pick-proj", "hist-pick-unassigned", "hist-clear-search-proj-filter"].includes(a))
        main.classList.remove("show-projects");
      if (
        [
          "hist-subtab",
          "hist-scope",
          "goto-tab",
          "exp-subtab",
          "switch-track",
          "inbox-view",
          "exp-cat",
          "exp-page",
        ].includes(a)
      ) {
        mobileRead = false;
        main.classList.remove("reading", "show-projects");
        inboxQuery = "";
      }
      if (
        [
          "hist-proj-mode",
          "hist-subtab",
          "hist-scope",
          "goto-tab",
          "exp-subtab",
          "switch-track",
          "inbox-view",
          "exp-cat",
          "exp-page",
        ].includes(a)
      ) {
        readingMode = false;
        main.classList.remove("focusing");
      }
      if (!b) return;
      const key = b.dataset.desk;
      if (key === "expand-triage") {
        const more = $(".triage-more", b.closest(".pm-triage-row"));
        more.hidden = !more.hidden;
        b.setAttribute("aria-expanded", String(!more.hidden));
      }
      if (key === "reading-mode") {
        readingMode = !readingMode;
        main.classList.toggle("focusing", readingMode);
        b.title = readingMode ? "退出专注阅读" : "专注阅读";
        b.setAttribute("aria-label", b.title);
        b.innerHTML = icon(readingMode ? "Minimize2" : "Maximize2", 16);
      }
      if (key === "expand-project") {
        const row = b.closest(".pm-card"),
          detail = $(".project-more", row);
        detail.hidden = !detail.hidden;
        for (const item of all("[data-desk=expand-project]", row))
          item.setAttribute("aria-expanded", String(!detail.hidden));
        if (!detail.hidden) row.scrollIntoView({ block: "nearest" });
      }
      if (key === "jump-review") {
        const field = $(".decision-pane textarea");
        if (field) {
          field.scrollIntoView({ block: "center" });
          field.focus({ preventScroll: true });
        }
      }
      if (key === "list") {
        mobileRead = false;
        mobile(main);
      }
      if (key === "show-folders") main.classList.toggle("show-projects");
      if (key === "inline-recall") {
        const v = b.parentElement.classList.toggle("opened");
        b.setAttribute("aria-expanded", String(v));
        if (v) recalls.add(b.dataset.index);
        else recalls.delete(b.dataset.index);
      }
      if (key === "recall-tools") {
        const bar = $(".hist-recall-toolbar", main);
        bar.hidden = !bar.hidden;
        b.setAttribute("aria-expanded", String(!bar.hidden));
      }
    },
    true,
  );
  D.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      for (const f of all(".fold[open]:not(.doc-stats)")) f.open = false;
      $("#workspace-main")?.classList.remove("show-projects");
      if (readingMode && !$("dialog[open],.drawer.open,.modal.open")) $(".reading-mode")?.click();
    }
  });
})();
