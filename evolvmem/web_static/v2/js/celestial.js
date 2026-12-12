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
  const E = window.EvolvMemV2,
    D = document,
    $ = (q, root = D) => root.querySelector(q),
    all = (q, root = D) => [...root.querySelectorAll(q)],
    x = (v) => E.esc(String(v ?? "")),
    fmt = (v) => (v == null ? "—" : Number(v).toLocaleString("en-US")),
    icon = (name, px = 18) =>
      `<svg class="ai" width="${px}" height="${px}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${window.AT_ICONS[name] || ""}</svg>`;
  const groups = [
    ["业务经验", "业务", "#e6c89c", "BriefcaseBusiness"],
    ["系统环境经验", "系统环境", "#b5c7d0", "Cpu"],
    ["前端经验", "前端", "#b7b9be", "CodeXml"],
    ["数据经验", "数据", "#d49976", "Database"],
  ];
  const labels = {
    overview: ["LayoutDashboard", "记忆总览"],
    history: ["MessagesSquare", "历史会话"],
    projects: ["Folders", "项目管理"],
    experiences: ["BookOpen", "经验库"],
    "review-inbox": ["Inbox", "审阅箱"],
    "recall-analytics": ["ChartNoAxesCombined", "召回实效"],
    evolution: ["Sparkles", "进化工坊"],
    skills: ["Boxes", "Skill 库"],
    control: ["Settings2", "权限与底座"],
  };
  const navAttr = (id) => 'data-act="goto-tab" data-route="' + id + '"';
  const createCache = () => ({
    sky: null,
    projects: null,
    trend: null,
    days: 7,
    graph: "stars",
    feed: "notes",
    focus: -1,
    paused: matchMedia("(prefers-reduced-motion:reduce)").matches,
    slot: "recalled",
    stamp: null,
  });
  let cache = createCache(),
    detailed = false,
    ownerState = null,
    library = "",
    boundCanvas = null,
    selectedNote = null,
    searchHits = [],
    searchSeq = 0,
    searchTimer,
    noteSeq = 0;
  const themeKey = "evolvmem-celestial-theme";
  let activeTheme = "dark";
  try {
    const saved = localStorage.getItem(themeKey);
    if (["dark", "matrix", "light"].includes(saved)) activeTheme = saved;
  } catch {}
  const ready = () =>
    E.state.apiMode === "live" &&
    !!E.state.ownerId &&
    !!E.state.libraryCtx &&
    !E.state.apiError &&
    !E.state.pageLoading &&
    E.state.simMode !== "sso_login" &&
    (!E.session || (E.session.isReady() && E.session.dataReady));
  const own = () => ready() && E.state.libraryCtx === E.state.ownerId;
  // A member's viewing rights are independent of the ability to edit a library.
  const canRead = (scope) => ready() && (own() ||
    (E.isForeignLibrary() && E.currentLibrary()?.["can_read_" + scope] === true));
  const available = () => canRead("experience") && E.state.liveMetrics && !E.state.liveMetrics.experience_restricted;
  const classicOverview = E.views.overview;
  let mounted,
    chartObs,
    prev,
    epoch = 0,
    trendEpoch = 0,
    started = false;
  const panel = $(".topbar"),
    main = $("#workspace-main"),
    body = D.body;
  const oldNav = $("#top-nav"),
    brand = $(".brand"),
    settings = $(".topbar-utilities");
  if (!panel || !settings || !brand || !window.mountSky || !window.AT_ICONS || !E.api.readWorkspacePanel)
    return;
  body.classList.add("atelier");
  // Coordinates in the shared 3×3 celestial atlas. Route order can change independently.
  const skyTiles = {
    overview: 0,
    history: 1,
    projects: 2,
    experiences: 3,
    "review-inbox": 4,
    "recall-analytics": 5,
    evolution: 6,
    skills: 7,
    control: 8,
  };
  function tile(id) {
    const slot = skyTiles[id];
    return `<span class="mini" aria-hidden="true" style="--cell:${(slot % 3) * 50}% ${Math.floor(slot / 3) * 50}%"></span>`;
  }
  const side = D.createElement("div");
  side.id = "sidebar";
  oldNav.before(side);
  side.append(oldNav);
  brand.title = "记忆总览";
  brand.insertAdjacentHTML(
    "beforebegin",
    '<button class="at-icon" data-at="menu" aria-controls="sidebar" aria-expanded="false" aria-label="全部导航">' +
      icon("Menu", 21) +
      "</button>",
  );
  $(".topbar-actions").insertAdjacentHTML(
    "afterbegin",
    `<button data-at="find" class="q-open" title="搜索当前知识库 (Ctrl+K)" aria-label="搜索当前知识库">${icon("Search", 17)}<span>搜索</span><kbd>Ctrl K</kbd></button><button class="at-icon" data-at="theme" title="切换浅银与石墨配色" aria-label="切换浅银与石墨配色"></button>`,
  );
  $("summary", settings).innerHTML = icon("Settings", 18);
  $("summary", settings).className = "at-icon";
  $("#theme-preset").innerHTML =
    '<option value="light">浅银</option><option value="dark">石墨黑</option><option value="matrix">雾灰</option>';
  const utilities = $(".topbar-utility-panel", settings);
  utilities.prepend($("#ctx-lib-sel"));
  utilities.append($(".topbar-jump"), $("#enroll-setup-download"));
  $(".topbar-jump").title = "快速跳转";
  utilities.insertAdjacentHTML("afterbegin", "<strong>工作台设置</strong>");
  utilities.insertAdjacentHTML(
    "beforeend",
    '<button class="btn btn-sm" data-at="detail-mode" hidden>详细总览</button>',
  );
  settings.insertAdjacentHTML(
    "afterend",
    '<button class="readonly" data-at="library" aria-label="切换知识库" hidden><i></i><span></span></button>',
  );
  $("[data-at=library]", panel).addEventListener("click", (ev) => {
    ev.stopPropagation();
    if (!ready()) return;
    settings.open = !settings.open;
    if (settings.open) $("#ctx-lib-sel").focus();
  });
  function syncTools() {
    const visible = ready(),
      selector = $("[data-at=library]", panel),
      detail = $("[data-at=detail-mode]", settings);
    if (!E.session) {
      oldNav.hidden = !visible;
      for (const control of all('#ctx-lib-sel,[data-act="open-cmd"],[data-act="open-diag"]', settings))
        control.hidden = !visible;
    }
    selector.hidden =
      side.hidden =
      $("[data-at=menu]", panel).hidden =
      $("[data-at=find]", panel).hidden =
        !visible;
    detail.hidden = !available();
    detail.textContent = detailed ? "返回记忆星云" : "详细总览";
    const label = visible ? (own() ? "主库" : E.canWrite() ? "共享" : "只读") : "";
    selector.classList.toggle("foreign", visible && !own());
    selector.title = visible ? label + " · " + E.currentLibraryLabel() + " · 切换知识库" : "";
    $("span", selector).textContent = label;
    if (!visible) menu(false);
  }
  body.insertAdjacentHTML(
    "beforeend",
    '<button type="button" aria-label="关闭导航" id="shade" data-at="menu"></button><dialog id="spot"></dialog>',
  );
  const spot = $("#spot");
  function menu(v) {
    body.classList.toggle("flyout", v);
    panel.querySelector("[data-at=menu]").setAttribute("aria-expanded", String(v));
  }
  E.renderTopNav = function () {
    if (!ready()) return "";
    const s = E.state,
      m = s.liveMetrics || {};
    return Object.keys(labels)
      .map((id) => {
        const label = labels[id][1],
          current = ({ pipelines: "experiences", delivery: "evolution" }[s.route] || s.route) === id,
          cnt =
            id === "review-inbox" && m.pending_live != null
              ? Number(m.pending_live) + Number(m.pending_backfill || 0)
              : id === "control"
                ? Number(s.pendingRegCount || 0)
                : 0;
        return `<button type="button" class="nav-tab ${current ? "active" : ""}" ${current ? 'aria-current="page"' : ""} ${navAttr(id)} title="${label}">${tile(id)}<span class="tab-caption">${label}${cnt ? `<em>${cnt > 99 ? "99+" : cnt}</em>` : ""}</span></button>`;
      })
      .join("");
  };
  function dateLabel(v) {
    if (!v) return "—";
    const t = new Date(v);
    if (isNaN(t)) return "—";
    let d = Date.now() - t;
    if (d >= 0 && d < 60000) return "刚刚";
    if (d >= 0 && d < 3600000) return Math.floor(d / 60000) + " 分钟前";
    if (d >= 0 && d < 86400000) return Math.floor(d / 3600000) + " 小时前";
    return t.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric", timeZone: "Asia/Shanghai" });
  }
  function timeLabel() {
    return new Date().toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
      timeZone: "Asia/Shanghai",
    });
  }
  const arrow = (id, name) =>
    `<button class="arrow" ${navAttr(id)}>${name || ""}${icon("ArrowUpRight", 17)}</button>`;
  const loading = (msg) => `<div class="at-empty"><i class="spinner"></i>${msg || "读取中"}</div>`;
  const retry = () =>
    `<div class="at-empty">读取未完成 <button class="text-btn" data-at="sync">重新读取</button></div>`;
  const openBtn = (ico, caption, act, cl = "") =>
    `<button class="${cl || "at-icon"}" title="${caption}" aria-label="${caption}" data-at="${act}">${icon(ico, 16)}</button>`;
  const countOf = (c) => E.state.liveMetrics?._categoryCounts?.[c] ?? 0;
  let immersive = true,
    changing = false;
  const prefersStill = () => matchMedia("(prefers-reduced-motion:reduce)").matches;
  function skyMarkup() {
    const m = E.state.liveMetrics || {},
      isMap = cache.graph === "stars",
      f = cache.focus,
      total = m.active_notes;
    return `<section id="sky" class="sky ${immersive ? "panorama" : "condensed"} ${isMap ? "" : "ratio"}" aria-label="记忆星云">
  <div class="sky-img"><canvas class="points" aria-label="悬停预览，点击亮星查看经验"></canvas><div hidden class="sky-tip"><small></small><strong></strong></div></div>
  <div class="sky-head"><h1>记忆星云</h1>
    <button class="sky-total" data-at="category" data-index="${f}"><strong>${fmt(f < 0 ? total : countOf(groups[f][0]))}</strong><span>条${f < 0 ? "生效经验" : groups[f][0]}</span>${icon("ArrowUpRight", 16)}</button>
  </div>
  <div class="sky-key">${groups.map(([c, n, color], i) => `<button data-at="focus" class="${f === i ? "picked" : ""}" data-index="${i}" aria-pressed="${f === i}" title="聚焦${n}，再次点击显示全部" style="--color:${color}"><i></i><span>${n}</span><b>${fmt(countOf(c))}</b></button>`).join("")}</div>
  ${!isMap ? `<div class="sky-breakdown">${groups.map(([c, n, color], i) => `<button data-at="category" data-index="${i}"><span>${n}</span><div><i style="width:${(100 * countOf(c)) / Math.max(total, 1)}%;background:${color}"></i></div><strong>${total ? ((100 * countOf(c)) / total).toFixed(1) : 0}%</strong></button>`).join("")}</div>` : ""}
  <div class="sky-legend"><button class="sky-info" aria-label="如何阅读星云" title="如何阅读星云" data-at="about">${icon("Info", 15)} <span>${cache.sky === false ? "星点读取失败" : cache.sky?.length === 0 ? "暂无生效经验" : cache.sky ? (isMap ? "点击亮星查看经验" : "点击分类查看经验") : "正在匹配经验"}</span></button><span class="updated"><span id="asof">${cache.stamp ? cache.stamp + (cache.stamp.includes(":") ? " 更新" : "") : "正在同步"}</span>${openBtn("RefreshCw", "刷新数据", "sync")}</span></div>
  <button class="sky-zoom" data-at="expand" aria-expanded="${immersive}" aria-controls="sky"><span>${immersive ? "查看数据" : "展开星云"}</span>${icon("ChevronDown", 17)}</button>
  <div class="sky-tools"><div class="sky-mode">${["星云", "占比"].map((name, i) => `<button class="${(i === 0) === isMap ? "on" : ""}" data-at="graph" aria-pressed="${(i === 0) === isMap}" data-mode="${i === 0 ? "stars" : "bars"}">${icon(i === 0 ? "Orbit" : "ChartPie", 14)}${name}</button>`).join("")}</div>
  ${isMap ? openBtn(cache.paused ? "Play" : "Pause", cache.paused ? "继续动画" : "暂停动画", "pause") : ""}${E.canWrite() ? `<button title="新增经验" aria-label="新增经验" class="at-add" data-act="open-new-exp">${icon("Plus", 15)}<span>新增经验</span></button>` : ""}</div>
 </section>`;
  }
  function setSceneState() {
    const home = main.dataset.page === "overview" && !!$("#sky");
    body.classList.toggle("starmap", home);
    body.classList.toggle("landing", home && immersive);
    for (const row of all(".split-at", main)) row.inert = home && immersive;
    body.classList.toggle("past-sky", home && main.scrollTop > 24);
  }
  function zoom(open) {
    const el = $("#sky");
    if (!el || changing || open === immersive) return;
    main.scrollTop = 0;
    const tracked = all(".sky-head h1,.sky-total,.sky-zoom,.sky-tools,.sky-legend,.sky-breakdown", el);
    const old = tracked.map((b) => b.getBoundingClientRect());
    const oldH = el.offsetHeight,
      zoomBtn = $(".sky-zoom", el);
    const move = !prefersStill() && el.animate;
    const scene = $(".sky-img", el),
      origin = mounted?.anchor();
    let ghost, oldLabels, viewport;
    if (move) {
      changing = true;
      el.classList.add("flying");
      ghost = D.createElement("canvas");
      ghost.className = "sky-ghost";
      ghost.style.height = oldH + "px";
      // Animate frozen projections on the compositor, without repainting every star.
      mounted?.pause(true);
      const a = $(".points", scene);
      ghost.width = a.width;
      ghost.height = a.height;
      const ctx = ghost.getContext("2d");
      for (const layer of all("canvas", scene))
        if (layer.width) ctx.drawImage(layer, 0, 0, ghost.width, ghost.height);
      // Bake the edge into the outgoing snapshot once instead of masking it each frame.
      const edge = ctx.createLinearGradient(0, 0, open ? 0 : ghost.width, open ? ghost.height : 0);
      if (open) {
        edge.addColorStop(0.72, "#000");
        edge.addColorStop(1, "transparent");
      } else {
        edge.addColorStop(0, "transparent");
        edge.addColorStop(0.09, "#000");
        edge.addColorStop(0.91, "#000");
        edge.addColorStop(1, "transparent");
      }
      ctx.globalCompositeOperation = "destination-in";
      ctx.fillStyle = edge;
      ctx.fillRect(0, 0, ghost.width, ghost.height);
      viewport = D.createElement("div");
      viewport.className = "sky-flight";
      scene.before(viewport);
      viewport.append(ghost, scene);
      // Keep both label layouts intact while the four columns fold into two.
      oldLabels = D.createElement("div");
      oldLabels.className = "sky old-labels " + (open ? "condensed" : "panorama");
      oldLabels.style.height = oldH + "px";
      oldLabels.inert = true;
      oldLabels.setAttribute("aria-hidden", "true");
      oldLabels.append($(".sky-key", el).cloneNode(true));
      // A sibling keeps the outgoing labels out of the new layout's selectors.
      el.after(oldLabels);
    }
    immersive = open;
    el.classList.toggle("panorama", open);
    el.classList.toggle("condensed", !open);
    zoomBtn.setAttribute("aria-expanded", String(open));
    $("span", zoomBtn).textContent = open ? "查看数据" : "展开星云";
    setSceneState();
    if (!move) {
      mounted?.resize();
      return;
    }
    const endH = el.offsetHeight,
      ms = 560,
      ease = "cubic-bezier(.22,.79,.24,1)",
      opts = { duration: ms, easing: ease };
    // Slide a fixed overflow edge with the dashboard. Counter its offset on
    // both projections so the central star follows a single uninterrupted path.
    const delta = oldH - endH;
    viewport.style.height = Math.max(oldH, endH) + "px";
    scene.style.height = endH + "px";
    const now = tracked.map((b) => b.getBoundingClientRect());
    const effects = [];
    const shift = open ? 18 : -18;
    const exitY = open ? shift : -delta * 0.45;
    effects.push(
      oldLabels
        .animate([{ opacity: 1 }, { opacity: 0, transform: "translateY(" + exitY + "px)" }], {
          duration: 145,
          fill: "both",
        })
        .finished.catch(() => {}),
    );
    effects.push(
      $(".sky-key", el)
        .animate(
          [
            { opacity: 0, translate: "0 " + -shift + "px" },
            { opacity: 1, translate: "0 0" },
          ],
          { delay: 155, duration: 260, easing: ease, fill: "backwards" },
        )
        .finished.catch(() => {}),
    );
    const animate = (target, from, to) =>
      effects.push(target.animate([from, to], opts).finished.catch(() => {}));
    tracked.forEach((b, i) => {
      let a = old[i],
        z = now[i];
      if (!z.width || !a.width) return;
      const dx = a.left + a.width / 2 - z.left - z.width / 2,
        dy = a.top + a.height / 2 - z.top - z.height / 2;
      const scale = Math.min(2.2, Math.max(0.5, a.height / z.height));
      animate(
        b,
        { transform: "translate(" + dx + "px," + dy + "px) scale(" + scale + ")" },
        { transform: "none" },
      );
    });
    // Match the central star while crossfading between the two projections.
    mounted?.resize();
    const dest = mounted?.anchor();
    const dx = dest && origin ? dest.x - origin.x : 0,
      dy = dest && origin ? dest.y - origin.y : 0;
    const scale = dest && origin ? dest.radius / origin.radius : 1;
    ghost.style.transformOrigin = (origin?.x || 0) + "px " + (origin?.y || 0) + "px";
    scene.style.transformOrigin = (dest?.x || 0) + "px " + (dest?.y || 0) + "px";
    animate(viewport, { transform: "translateY(" + delta + "px)" }, { transform: "none" });
    const opacity = cache.graph === "stars" ? 1 : 0.42;
    animate(
      ghost,
      { transform: "none", opacity },
      { transform: "translate(" + dx + "px," + (dy + delta) + "px) scale(" + scale + ")", opacity: 0 },
    );
    animate(
      scene,
      {
        transform: "translate(" + -dx + "px," + (-dy - delta) + "px) scale(" + 1 / scale + ")",
        opacity: 0,
      },
      { transform: "none", opacity },
    );
    for (const row of all(".split-at", main))
      animate(row, { transform: "translateY(" + delta + "px)" }, { transform: "none" });
    Promise.all(effects).then(() => {
      changing = false;
      el.classList.remove("flying");
      scene.style.height = "";
      viewport.replaceWith(scene);
      oldLabels.remove();
      scene.style.transformOrigin = "";
      if (el.isConnected) mounted?.pause(cache.paused || cache.graph !== "stars");
    });
  }
  main.addEventListener("scroll", () => body.classList.toggle("past-sky", !!$("#sky") && main.scrollTop > 24), {
    passive: true,
  });
  function canShrink() {
    return (
      body.classList.contains("landing") &&
      !changing &&
      !spot.open &&
      !body.classList.contains("flyout") &&
      !$(".drawer.open,.modal.open,details.topbar-utilities[open]")
    );
  }
  main.addEventListener(
    "wheel",
    (e) => {
      if (canShrink() && e.deltaY > 4 && !e.ctrlKey) zoom(false);
    },
    { passive: true },
  );
  let startY = 0;
  main.addEventListener("touchstart", (e) => (startY = e.touches[0].clientY), { passive: true });
  main.addEventListener(
    "touchend",
    (e) => {
      if (canShrink() && startY - e.changedTouches[0].clientY > 48) zoom(false);
    },
    { passive: true },
  );
  D.addEventListener("keydown", (e) => {
    if (
      e.isComposing ||
      e.defaultPrevented ||
      e.target.closest?.("input,textarea,select,[contenteditable],dialog")
    )
      return;
    if (canShrink() && ["PageDown", "ArrowDown"].includes(e.key)) {
      e.preventDefault();
      zoom(false);
    }
    if (body.classList.contains("starmap") && !immersive && !main.scrollTop && e.key === "PageUp") zoom(true);
  });
  function trendMarkup() {
    const data = cache.trend;
    return `<div class="at-head"><h2>召回趋势${arrow("recall-analytics", "")}</h2><div class="seg">${[7, 30, 90].map((n) => `<button class="${cache.days === n ? "on" : ""}" data-at="days" data-index="${n}">${n} 天</button>`).join("")}</div></div>
  ${
    data
      ? `<div class="chart-kpi">${[
          ["recalled", "召回"],
          ["delivered", "送达"],
          ["adopted", "采纳"],
          ["helpful", "有效"],
        ]
          .map(
            ([key, name]) =>
              `<button class="${cache.slot === key ? "on" : ""}" data-at="metric" data-value="${key}"><span><i></i>${name}</span><b>${fmt(data.funnel[key + "_total"])}</b></button>`,
          )
          .join(
            "",
          )}</div><div class="chart-plot" tabindex="0" role="group" aria-label="每日趋势，左右键查看数值"></div>`
      : data === false
        ? retry()
        : loading("读取召回记录")
  }`;
  }
  const projectNames = ["Folder", "FolderClosed", "Folders", "Folder", "FolderOpen"];
  function projectMarkup() {
    if (!canRead("history"))
      return '<div class="at-head"><h2>最近项目</h2></div><p class="at-empty">当前授权仅可查看经验。</p>';
    const projects = cache.projects;
    return `<div class="at-head"><h2>最近项目${projects ? `<small>${projects.length}</small>` : ""}</h2><button class="text-btn" ${navAttr("projects")}>全部项目 ${icon("ChevronRight", 14)}</button></div>
 ${
   projects
     ? `<div class="proj-list">${
         projects
           .slice(0, 5)
           .map(
             (p, i) =>
               `<button class="proj-row" data-at="project" data-key="${x(p.project)}"><span class="square c${i}">${icon(projectNames[i], 17)}</span><span class="at-cut" title="${x(p.display_name)}">${x(p.display_name || p.project)}</span><small>${fmt(p.block_count)} 个会话</small>${icon("ChevronRight", 15)}</button>`,
           )
           .join("") || '<div class="at-empty">暂无项目</div>'
       }</div>`
     : projects === false
       ? retry()
       : loading("读取项目")
 }`;
  }
  function feedBody() {
    const s = E.state;
    if (cache.feed === "models" && !s.overviewReputation?.length)
      return '<div class="at-empty">暂无模型记录</div>';
    if (cache.feed === "changes" && !s.changesStream?.length) return '<div class="at-empty">暂无变更记录</div>';
    if (cache.feed === "models")
      return `<div class="feed-list">${[...(s.overviewReputation || [])]
        .slice(0, 7)
        .map(
          (a) =>
            `<button ${navAttr("control")} data-sub="reputation"><span class="square c1">${icon("Cpu", 16)}</span><b>${x(a.agent_client || a.agent || a.client)}</b><span class="at-cut">${x(a.model)}</span><small>入库 ${fmt(a.accepted ?? a.accepted_count)} 条</small></button>`,
        )
        .join("")}</div>`;
    if (cache.feed === "changes")
      return `<div class="feed-list">${(s.changesStream || [])
        .slice(0, 7)
        .map(
          (a) =>
            `<button data-at="note" data-id="${x(a.noteId)}"><span class="square c2">${icon("GitBranch", 16)}</span><b>${x(a.actor)}</b><span class="at-cut">${x(a.action)} · ${x(a.noteId)}</span><small>${x(a.ts)} UTC</small></button>`,
        )
        .join("")}</div>`;
    if (cache.sky?.length === 0) return '<div class="at-empty">暂无生效经验</div>';
    return cache.sky
      ? `<div class="feed-list">${cache.sky
          .slice(0, 7)
          .map((a) => {
            const j = groups.findIndex((g) => g[0] === a.category);
            return `<button data-at="note" data-id="${x(a.id)}"><span class="square c${j}">${icon(groups[j]?.[3] || "BookOpen", 16)}</span><span class="at-cut" title="${x(a.problem)}">${x(a.problem)}</span><span class="feed-cat">${x(a.category)}</span><small>${dateLabel(a.updated)}</small></button>`;
          })
          .join("")}</div>`
      : cache.sky === false
        ? retry()
        : loading();
  }
  function flowMarkup() {
    const m = E.state.liveMetrics || {};
    return `<div class="at-head"><h2>进化链路</h2>${arrow("evolution", "")}</div><div class="flow-content">${[
      ["History", "历史会话", "history", "浏览原文", "browse"],
      ["Filter", "提炼拦截", "experiences", fmt(m.intercepted_total) + " 条", "interceptions"],
      [
        "Inbox",
        "待审候选",
        "review-inbox",
        fmt(m.pending_live == null ? null : m.pending_live + (m.pending_backfill || 0)) + " 条",
      ],
      ["BookOpen", "生效经验", "experiences", fmt(m.active_notes) + " 条", "list"],
      ["Zap", "自动晋升", "evolution", fmt(m.promoted_groups) + " / 8 组", "metrics"],
      ["Sparkles", "个人习惯", "evolution", fmt(m.active_habits) + " 项", "habits"],
    ]
      .filter(([, , route]) => route !== "history" || canRead("history"))
      .map(
        ([ico, title, id, val, sub]) =>
          `<button ${navAttr(id)} data-sub="${sub || ""}">${icon(ico, 17)}<span>${title}</span><b>${val}</b>${icon("ChevronRight", 14)}</button>`,
      )
      .join("")}</div>`;
  }
  E.views.overview = function () {
    if (!available() && canRead("history") && E.isForeignLibrary() && E.state.liveMetrics) {
      return '<section class="history-landing"><h1>' + x(E.currentLibraryLabel()) + ' 的记忆库</h1>' +
        '<p>你可以只读浏览历史会话和项目。经验星图需要经验读取权限。</p>' +
        '<div><button class="btn btn-primary" ' + navAttr("history") + '>浏览历史会话</button>' +
        '<button class="btn" ' + navAttr("projects") + '>查看项目</button></div></section>';
    }
    if (!available() || detailed) return classicOverview.call(this);
    return `<div class="dash">${skyMarkup()}
 <div class="split-at"><section class="sheet trend">${trendMarkup()}</section><section class="sheet projects-at">${projectMarkup()}</section></div>
 <div class="split-at under"><section class="sheet feed"><div class="at-head"><h2>经验动态</h2><div class="seg">${[
   ["notes", "最近更新"],
   ["changes", "变更流"],
   ["models", "通道与模型"],
 ]
   .map(
     ([id, t]) =>
       `<button data-at="feed" data-value="${id}" class="${cache.feed === id ? "on" : ""}">${t}</button>`,
   )
   .join(
     "",
   )}</div></div><div id="feed-body">${feedBody()}</div></section><section class="sheet flow">${flowMarkup()}</section></div></div>`;
  };
  function chart() {
    chartObs?.disconnect();
    const wrap = $(".chart-plot");
    if (!wrap || !cache.trend) return;
    const rows = cache.trend.daily_trend,
      key = cache.slot,
      label = { recalled: "召回", delivered: "送达", adopted: "采纳", helpful: "有效" }[key],
      values = rows.map((d) => d[key] || 0);
    let idx = rows.length - 1;
    function draw() {
      const W = wrap.clientWidth,
        H = wrap.clientHeight;
      if (W < 80 || H < 50) return;
      const max = Math.max(4, ...values),
        unit = 10 ** Math.floor(Math.log10(max / 4)),
        peak = 4 * Math.ceil(max / 4 / unit) * unit;
      const step = (W - 56) / Math.max(1, rows.length - 1),
        X = (i) => 36 + i * step,
        Y = (v) => H - 24 - ((H - 34) * v) / peak;
      const pts = values.map((v, i) => [X(i), Y(v)]);
      let line = "M" + pts[0];
      pts.slice(1).forEach(([x, y], i) => {
        const m = x - step * 0.5;
        line += " C" + m + "," + pts[i][1] + " " + m + "," + y + " " + x + "," + y;
      });
      const ticks = W < 400 ? 4 : 7;
      wrap.innerHTML = `<svg width="100%" height="100%" aria-label="${label}趋势"><defs><linearGradient id="inkfade" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="var(--plot)" stop-opacity=".23"/><stop offset="100%" stop-color="var(--plot)" stop-opacity=".01"/></linearGradient></defs>
   ${Array.from({ length: 5 }, (_, i) => `<path d="M36 ${Y((peak / 4) * i)} H${W - 18}" stroke="var(--line)" stroke-dasharray="3 4"/><text x="0" y="${Y((peak / 4) * i) + 4}">${(peak / 4) * i}</text>`).join("")}
   <path d="${line} L${X(rows.length - 1)},${H - 24} H36Z" fill="url(#inkfade)"/><path d="${line.slice(0, line.lastIndexOf(" C"))}" stroke="var(--plot)" stroke-width="2.25" fill="none"/><path d="M${pts.at(-2)}${line.slice(line.lastIndexOf(" C"))}" stroke-dasharray="4 3" stroke="var(--plot)" stroke-width="2.25" fill="none"/>
   ${Array.from({ length: ticks }, (_, k) => Math.round((k * (rows.length - 1)) / (ticks - 1)))
     .map(
       (i) =>
         `<text text-anchor="middle" x="${X(i)}" y="${H - 3}">${i === rows.length - 1 ? "今日" : rows[i].date.slice(5).replace("-", "/")}</text>`,
     )
     .join("")}
   ${(rows.length <= 7 ? pts : pts.slice(-1)).map(([x, y]) => `<circle cx="${x}" cy="${y}" r="4" fill="var(--plot)" stroke="var(--surface)" stroke-width="2"/>`).join("")}
   <g id="mark" opacity="0"><path stroke="var(--plot)" stroke-dasharray="4 4"/><circle r="4.5" stroke="var(--surface)" stroke-width="2" fill="var(--plot)"/></g></svg><div class="days-tip" hidden></div>`;
      function show(i) {
        idx = Math.max(0, Math.min(i, rows.length - 1));
        const d = rows[idx],
          cx = X(idx),
          cy = Y(d[key]),
          mark = $("#mark", wrap);
        mark.setAttribute("opacity", 1);
        $("circle", mark).setAttribute("cx", cx);
        $("circle", mark).setAttribute("cy", cy);
        $("path", mark).setAttribute("d", "M" + cx + " 10 V" + (H - 24));
        const t = $(".days-tip", wrap);
        t.hidden = false;
        t.style.left = Math.max(0, Math.min(W - 142, cx > W / 2 ? cx - 150 : cx + 10)) + "px";
        t.style.top = Math.max(0, cy - 92) + "px";
        t.innerHTML =
          "<b>" +
          (idx === rows.length - 1 ? "今日 · 截至 " + timeLabel().slice(0, 5) : x(d.date)) +
          "</b><span>召回 " +
          fmt(d.recalled) +
          " · 采纳 " +
          fmt(d.adopted) +
          "</span><span>送达 " +
          fmt(d.delivered) +
          " · 有效 " +
          fmt(d.helpful) +
          "</span>";
      }
      wrap.onpointermove = (e) => show(Math.round((e.clientX - wrap.getBoundingClientRect().left - 36) / step));
      wrap.onblur = wrap.onpointerleave = () => {
        $("#mark", wrap).setAttribute("opacity", 0);
        $(".days-tip", wrap).hidden = true;
      };
      wrap.onkeydown = (e) => {
        if (["ArrowLeft", "ArrowRight"].includes(e.key)) {
          e.preventDefault();
          show(idx + (e.key === "ArrowLeft" ? -1 : 1));
        }
      };
    }
    chartObs = new ResizeObserver(draw);
    chartObs.observe(wrap);
    draw();
  }
  function bindSky() {
    const canvas = $("#sky .points");
    if (canvas && canvas === boundCanvas) return;
    boundCanvas = canvas;
    mounted?.stop();
    mounted = null;
    const el = $("#sky");
    if (!el) return;
    mounted = window.mountSky(
      el,
      cache.sky || [],
      groups,
      openNote,
      cache.paused || cache.graph !== "stars",
      () => zoom(!immersive),
    );
    mounted.focus(cache.focus);
  }
  function repaintSky() {
    const a = $("#sky");
    if (!a) return;
    if (!mounted || !a.contains(boundCanvas)) {
      a.outerHTML = skyMarkup();
      bindSky();
      return;
    }
    // Data and mode changes leave the current projection and its worker intact.
    const tpl = D.createElement("template");
    tpl.innerHTML = skyMarkup();
    const fresh = tpl.content.firstElementChild;
    a.classList.toggle("ratio", cache.graph !== "stars");
    for (const child of [...a.children]) if (!child.classList.contains("sky-img")) child.remove();
    $(".sky-img", fresh).remove();
    a.append(...fresh.children);
    mounted.update(cache.sky || [], cache.focus, cache.paused || cache.graph !== "stars");
  }
  function repaintTrend() {
    const panel = $(".trend");
    if (panel) {
      panel.innerHTML = trendMarkup();
      chart();
    }
  }
  async function read(part, args = {}, valid = () => true) {
    const source = cache;
    if (!available()) return null;
    const current = () => source === cache && !!available() && valid();
    const data = await E.api.readWorkspacePanel(part, args, current);
    return current() ? data : null;
  }
  async function loadTrend() {
    const batch = ++trendEpoch;
    const data = await read("trend", { days: cache.days }, () => batch === trendEpoch);
    if (batch === trendEpoch) {
      cache.trend = data?.funnel && Array.isArray(data.daily_trend) ? data : false;
      repaintTrend();
    }
  }
  let projectRequest = null;
  async function loadProjects() {
    if (projectRequest) return projectRequest;
    const source = cache;
    const request = read("projects")
      .then((data) => {
        if (cache !== source) return;
        cache.projects = Array.isArray(data?.projects)
          ? data.projects
              .filter((p) => p.status !== "deleted")
              .sort((a, b) => new Date(b.last_at) - new Date(a.last_at))
          : false;
        if ($(".projects-at")) $(".projects-at").innerHTML = projectMarkup();
      })
      .finally(() => {
        if (projectRequest === request) projectRequest = null;
      });
    projectRequest = request;
    return request;
  }
  async function refresh(update = false) {
    if (!available()) return;
    const batch = ++epoch;
    started = true;
    $(".sky-legend [data-at=sync]")?.classList.add("spinning");
    const a = read("stars", {}, () => batch === epoch).then((data) => {
      if (epoch !== batch) return;
      cache.sky = Array.isArray(data?.items) ? data.items : false;
      cache.more = !!data?.has_more;
      if (!changing) repaintSky();
      else if (!$("#sky")) {
        boundCanvas = null;
      } else
        Promise.all(
          $("#sky")
            .getAnimations({ subtree: true })
            .filter((a) => a.effect?.getTiming().iterations !== Infinity)
            .map((a) => a.finished.catch(() => {})),
        ).then(() => {
          if (batch === epoch) repaintSky();
        });
      if ($("#feed-body")) $("#feed-body").innerHTML = feedBody();
    });
    const results = await Promise.allSettled([
      a,
      canRead("history") && loadProjects(),
      loadTrend(),
      update ? E.api.loadOverview() : true,
    ]);
    if (batch !== epoch) return;
    cache.stamp =
      cache.trend && cache.sky && (!canRead("history") || cache.projects) && results[3].value ? timeLabel() : "部分数据未加载";
    if (update && E.state.route === "overview") E.renderAll();
    if ($("#asof")) $("#asof").textContent = cache.stamp + (cache.stamp.includes(":") ? " 更新" : "");
    $(".sky-legend [data-at=sync]")?.classList.remove("spinning");
  }
  function go(route, sub = "") {
    if (spot.open) spot.close();
    menu(false);
    E.closeModal();
    E.closeDrawer();
    E.applyAction("goto-tab", { route, sub });
    E.renderAll();
  }
  const lookup = (id) =>
    (selectedNote && selectedNote.id === id ? selectedNote : null) ||
    searchHits.find((o) => o.id === id) ||
    (cache.sky || []).find((o) => o.id === id);
  E.getVisibleStar = (id) => (available() && lookup(id)) || null;
  async function openNote(star) {
    if (!star?.id || !available()) return;
    if (spot.open) spot.close();
    const seq = ++noteSeq;
    selectedNote = null;
    E.openDrawer(
      star.problem || "经验详情",
      '<div class="sky-pending" role="status">' + loading("读取经验") + "</div>",
      "经验库 / 生效经验",
    );
    const spinner = $("#drawer-body .sky-pending");
    const current = () =>
      seq === noteSeq && !!spinner?.isConnected && $("#drawer-backdrop")?.classList.contains("open");
    const response = await read("stars", { note_id: star.id }, current);
    if (!current()) return;
    const row = response?.item;
    if (!row || row.id !== star.id) {
      spinner.innerHTML = '<div class="at-empty">经验已变更或暂时无法读取，请刷新后重试。</div>';
      return;
    }
    selectedNote = row;
    const detail = (title, text) =>
      text ? `<div class="at-field"><small>${title}</small><p>${x(text)}</p></div>` : "";
    E.openDrawer(
      row.problem,
      `<div class="at-record"><div class="rec-meta">${icon("BookOpen", 16)}${x(row.category)}<span>·</span>${x(String(row.updated || "").slice(0, 10))} 更新</div>${detail("可复用经验", row.reusable)}${detail("解决办法", row.solution)}<div class="rec-actions"><button class="btn btn-primary" data-at="trace" data-id="${x(row.id)}">${icon("GitBranch", 16)}追溯来源</button><button class="btn" data-at="copy" data-id="${x(row.id)}">${icon("Copy", 15)}复制经验</button></div><div class="rec-id">${x(row.id)}</div></div>`,
      "经验库 / 生效经验",
    );
  }
  function project(key, q = "") {
    const s = E.state;
    Object.assign(s, {
      histSubtab: "browse",
      histScope: "projects",
      histGrouping: "project",
      histIncludeChildren: false,
      histSearchRange: "all",
      histSearchProjectFilter: "",
      histGlobalSearchBlocks: null,
      histGlobalSearchProjects: null,
      histQuery: q,
      histSearching: !!q,
      histProjectMode: "sessions",
      selectedProjectKey: key || null,
      selectedBlockId: null,
      historyBlocks: [],
      histDateFrom: "",
      histDateTo: "",
      histSideProjQuery: "",
      histOnlyRecalled: false,
      histSearchMeta: null,
    });
    go("history", "browse");
  }
  function find() {
    if (!ready()) return;
    if (!own()) {
      E.openCmdPalette();
      return;
    }
    if (spot.open) return;
    spot.innerHTML = `<div class="find-input">${icon("Search", 21)}<input placeholder="搜索经验、项目或历史会话…" aria-label="搜索记忆" autocomplete="off" spellcheck="false" maxlength="256"/><button data-at="close-find">Esc</button></div><div class="find-results"></div><div class="find-foot">↑ ↓ 选择 <span>Enter 打开</span><span>Esc 关闭</span></div>`;
    spot.showModal();
    const input = $("input", spot),
      list = $(".find-results", spot);
    input.focus();
    let idx = 0;
    const mark = (i) => {
      let items = all("button", list);
      idx = items.length ? (i + items.length) % items.length : 0;
      items.forEach((b, j) => b.classList.toggle("hi", idx === j));
      items[idx]?.scrollIntoView({ block: "nearest" });
    };
    const results = () => {
      const q = input.value.trim(),
        match = (v) =>
          String(v || "")
            .toLowerCase()
            .includes(q.toLowerCase());
      const pages = Object.entries(labels).filter(([id, p]) => match(p[1]));
      const projects = (cache.projects || [])
        .filter((o) => match(o.project) || match(o.display_name))
        .slice(0, 4);
      const notes = q
        ? [
            ...new Map(
              [...searchHits, ...(cache.sky || []).filter((o) => match(o.problem))].map((o) => [o.id, o]),
            ).values(),
          ].slice(0, 8)
        : [];
      const group = (title, list) => (list.length ? "<small>" + title + "</small>" + list.join("") : "");
      const item = (ico, text, act, key, detail) =>
        `<button data-at="${act}" data-key="${x(key)}" data-id="${x(key)}">${icon(ico, 16)}<span class="at-cut">${x(text)}</span><small>${x(detail)}</small></button>`;
      list.innerHTML =
        (q ? item("ScanSearch", "在全部历史会话中搜索「" + q + "」", "query", q, "跨项目") : "") +
        group(
          "经验",
          notes.map((o) => item("BookOpen", o.problem, "note", o.id, o.category)),
        ) +
        group(
          "项目",
          projects.map((p) =>
            item("Folder", p.display_name || p.project, "project", p.project, p.block_count + " 个会话"),
          ),
        ) +
        group(
          "快速跳转",
          pages.map(([id, [ico, t]]) => item(ico, t, "page", id, "")),
        );
      mark(0);
    };
    const search = () => {
      const term = input.value.trim(),
        seq = ++searchSeq;
      clearTimeout(searchTimer);
      searchHits = [];
      results();
      if (!term) return;
      const current = () => seq === searchSeq && input.isConnected && spot.open && term === input.value.trim();
      searchTimer = setTimeout(async () => {
        const data = await read("stars", { q: term }, current);
        if (!current()) return;
        searchHits = data?.items || [];
        results();
      }, 220);
    };
    input.oninput = (e) => {
      if (!e.isComposing) search();
    };
    input.oncompositionend = search;
    if (!cache.projects)
      loadProjects().then(() => {
        if (input.isConnected && spot.open) results();
      });
    input.onkeydown = (e) => {
      if (e.isComposing) return;
      if (["ArrowDown", "ArrowUp"].includes(e.key)) {
        e.preventDefault();
        mark(idx + (e.key === "ArrowDown" ? 1 : -1));
      }
      if (e.key === "Enter") {
        e.preventDefault();
        all("button", list)[idx]?.click();
      }
    };
    results();
  }
  spot.addEventListener("close", () => {
    if (spot.open) return;
    ++searchSeq;
    clearTimeout(searchTimer);
    searchHits = [];
    spot.replaceChildren();
  });
  spot.onclick = (e) => {
    if (e.target !== spot) return;
    const box = spot.getBoundingClientRect();
    if (e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom)
      spot.close();
  };
  function theme(v) {
    activeTheme = v;
    E.state.theme = v;
    D.documentElement.dataset.theme = v;
    $("#theme-preset").value = v;
    try {
      localStorage.setItem(themeKey, v);
    } catch {}
    $("[data-at=theme]").innerHTML = icon(v === "dark" ? "Sun" : "Moon", 17);
  }
  theme(activeTheme);
  const oldSkill = E.views.skills;
  let skq = "",
    skcat = "",
    skview = "grid";
  function skillItems() {
    const shown = E.state.skills.filter(
      (k) =>
        (!skcat || skcat === k.category) &&
        (!skq ||
          [k.name, k.title, k.summary, k.explanation, k.category, k.originalSummary].join(" ").toLowerCase().includes(skq.trim().toLowerCase())),
    );
    return (
      shown
        .map((k) => {
          const i = ["CodeXml", "Boxes", "WandSparkles", "Layers", "Workflow"],
            ind = [...String(k.category)].reduce((v, c) => v + c.codePointAt(0), 0) % 5;
          return (
            '<button class="at-skill" data-act="open-skill-detail" data-id="' +
            x(k.id) +
            '"><div><span class="square c' +
            ind +
            '">' +
            icon(i[ind], 18) +
            "</span><small>" +
            x(k.category) +
            "</small>" +
            icon("ArrowUpRight", 16) +
            "</div><strong>" +
            x(k.title) +
            (k.name && k.title !== k.name ? '<small class="skill-original">' + x(k.name) + '</small>' : '') +
            "</strong><p>" +
            x(k.summary) +
            "</p><footer>" +
            x(
              { official: "官方目录", windows: "Windows", local: "本地" }[k.catalogSource] ||
                k.catalogSource ||
                "已同步",
            ) +
            (k.fileCount != null ? " · " + fmt(k.fileCount) + " 个文件" : "") +
            "</footer></button>"
          );
        })
        .join("") || '<div class="at-empty">没有匹配的 Skill</div>'
    );
  }
  E.views.skills = function () {
    const s = E.state;
    if (!own() || s.selectedSkillId || !s.skills?.length) return oldSkill();
    const cats = [...new Set(s.skills.map((k) => k.category))];
    return (
      '<div class="page-head"><div class="page-head-left"><h1>Skill 库</h1><span class="badge">' +
      s.skills.length +
      ' 条</span></div><div class="sk-tools"><input type="search" id="skq" placeholder="搜索中文用途或原名" aria-label="搜索 Skill" value="' +
      x(skq) +
      '"><select id="skcat" aria-label="Skill 分类"><option value="">全部分类</option>' +
      cats.map((c) => "<option " + (c === skcat ? "selected" : "") + ">" + x(c) + "</option>").join("") +
      '</select><button data-at="skview" class="btn" aria-label="切换列表和卡片">' +
      icon(skview === "grid" ? "List" : "LayoutGrid", 17) +
      '</button></div></div><div class="stage-scroll"><div class="at-catalog ' +
      skview +
      '">' +
      skillItems() +
      "</div></div>"
    );
  };
  function filterSkills() {
    const el = $(".at-catalog");
    if (el) {
      el.innerHTML = skillItems();
      el.parentElement.scrollTop = 0;
    }
  }
  D.addEventListener("input", (e) => {
    if (e.target.id === "skq" && !e.isComposing) {
      skq = e.target.value;
      filterSkills();
    }
  });
  D.addEventListener("compositionend", (e) => {
    if (e.target.id === "skq") {
      skq = e.target.value;
      filterSkills();
    }
  });
  D.addEventListener("change", (e) => {
    if (e.target.id === "skcat") {
      skcat = e.target.value;
      filterSkills();
    }
  });
  let busy = "",
    pending = 0;
  const prevTab = E.api.loadTab,
    mainView = E.renderMain;
  E.api.loadTab = async function (route) {
    const current = ++pending;
    busy = route === "overview" ? "" : route;
    if (busy && ready()) E.renderAll();
    try {
      return await prevTab.apply(this, arguments);
    } finally {
      if (current === pending) {
        busy = "";
        if (route === E.state.route && route !== "overview") E.renderAll();
      }
    }
  };
  E.renderMain = function () {
    if (ready() && busy && busy === E.state.route && !E.state.apiError && labels[busy])
      return (
        '<div class="at-loading" role="status"><h1>' +
        labels[busy][1] +
        '</h1><p><i class="spinner"></i>正在读取' +
        labels[busy][1] +
        "…</p><div></div><div></div><div></div></div>"
      );
    return mainView.call(this);
  };
  D.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-at]");
    if (!b || !ready()) return;
    if (b.dataset.at === "skview") {
      skview = skview === "grid" ? "lines" : "grid";
      E.renderAll();
    }
    if (b.dataset.at === "intro") {
      const m = JSON.parse(b.dataset.payload);
      const blocks = [
        ["项目简介", m.purpose],
        ["项目事实", m.facts],
        ["运行环境", m.environment],
        ["备注", m.caveat],
        ["简介来源", m.purpose_source],
      ];
      E.openDrawer(
        m.headline || "项目简介",
        blocks
          .filter((p) => p[1])
          .map(
            ([name, v]) =>
              '<div class="at-field"><small>' +
              name +
              "</small><p>" +
              x(Array.isArray(v) ? v.join("\n") : typeof v === "object" ? JSON.stringify(v, null, 2) : v) +
              "</p></div>",
          )
          .join(""),
        "项目管理",
      );
    }
  });
  $("#theme-preset").addEventListener("change", (e) => theme(e.target.value));
  const render = E.renderAll;
  function releaseView() {
    mounted?.stop();
    mounted = boundCanvas = null;
    chartObs?.disconnect();
    chartObs = null;
  }
  E.resetCelestial = function () {
    ++epoch;
    ++trendEpoch;
    ++searchSeq;
    ++noteSeq;
    ++pending;
    clearTimeout(searchTimer);
    searchHits = [];
    selectedNote = null;
    projectRequest = null;
    releaseView();
    menu(false);
    if (spot.open) spot.close();
    spot.replaceChildren();
    settings.open = false;
    body.classList.remove("starmap", "past-sky", "landing");
    window.resetWorkspaceLayout?.(main);
    cache = createCache();
    started = detailed = changing = false;
    immersive = true;
    prev = ownerState = null;
    library = busy = skq = skcat = "";
    skview = "grid";
    syncTools();
  };
  E.renderAll = function (o) {
    const s = E.state,
      id = Object.hasOwn(labels, s.route) ? s.route : s.route || "standard";
    if (ownerState && (ownerState !== s || library !== s.libraryCtx || !ready())) E.resetCelestial();
    if (ready()) {
      ownerState = s;
      library = s.libraryCtx;
    }
    if (prev !== id) {
      main.scrollTop = 0;
      menu(false);
      if (prev === "overview") started = false;
      prev = id;
    }
    const workspace = ready() && E.usesWorkspaceLayout?.();
    const keepFilters = workspace && main.dataset.page === id && !!$("details.extra-filters[open]", main);
    s.theme = activeTheme;
    const libraryView = ready() && (own() || E.isForeignLibrary());
    main.dataset.page = !libraryView || (id === "overview" && (detailed || !available())) ? "standard" : id;
    render.call(this, o);
    syncTools();
    setSceneState();
    if (ready()) {
      if (s.route === "history") for (const p of all(".hist-prov-chip")) p.title = p.textContent;
      window.arrangeWorkspace?.(E, main, icon, x);
      if (keepFilters) {
        const advanced = $("details.extra-filters", main);
        if (advanced) advanced.open = true;
      }
    }
    if (available() && id === "overview" && $("#sky")) {
      if (!started) refresh();
      bindSky();
      if (!$(".chart-plot svg")) chart();
    } else releaseView();
  };
  D.addEventListener(
    "keydown",
    (ev) => {
      if (ev.isComposing) return;
      if (!ready()) return;
      if (
        !$(".modal.open,.drawer.open,.modal-backdrop.open,.drawer-backdrop.open") &&
        (ev.ctrlKey || ev.metaKey) &&
        ev.key.toLowerCase() === "k"
      ) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        find();
      }
      if (ev.key === "Escape") {
        if (spot.open) {
          ev.stopImmediatePropagation();
          spot.close();
          return;
        }
        if (body.classList.contains("flyout")) {
          ev.stopImmediatePropagation();
          menu(false);
          return;
        }
        menu(false);
      }
    },
    true,
  );
  D.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-at]"),
      nav = ev.target.closest('[data-act="goto-tab"]');
    if (nav) {
      menu(false);
      if (nav.dataset.route === "recall-analytics" && E.state.route === "overview") {
        E.state.recallScope = "library";
        E.state.recallFilters = { ...E.defaultRecallFilters(), days: String(cache.days) };
      }
    }
    if (!b) return;
    const { at, key, id, value, index } = b.dataset,
      i = +index,
      s = E.state;
    if (at === "theme") {
      theme(s.theme === "dark" ? "light" : "dark");
      return;
    }
    if (!ready()) return;
    const row = id && lookup(id);
    if (at === "detail-mode" && available()) {
      detailed = !detailed;
      settings.open = false;
      if (E.state.route !== "overview") go("overview");
      else E.renderAll();
    }
    if (at === "menu") menu(!body.classList.contains("flyout"));
    if (at === "sync") refresh(true);
    if (at === "graph") {
      if (cache.graph === b.dataset.mode || changing) return;
      cache.graph = b.dataset.mode;
      repaintSky();
    }
    if (at === "focus") {
      cache.focus = cache.focus === i ? -1 : i;
      const f = cache.focus, total = $("#sky .sky-total");
      for (const button of all("#sky .sky-key [data-at=focus]")) {
        const active = +button.dataset.index === f;
        button.classList.toggle("picked", active);
        button.setAttribute("aria-pressed", String(active));
      }
      total.dataset.index = f;
      $("strong", total).textContent = fmt(f < 0 ? E.state.liveMetrics.active_notes : countOf(groups[f][0]));
      $("span", total).textContent = "条" + (f < 0 ? "生效经验" : groups[f][0]);
      mounted?.focus(f);
    }
    if (at === "category") {
      s.expFilters = {
        ...s.expFilters,
        category: i < 0 ? "all" : groups[i][0],
        project: "all",
        origin: "all",
        status: "active",
        q: "",
      };
      s.expOffset = 0;
      s.selectedExpId = null;
      go("experiences", "list");
    }
    if (at === "note" && id) openNote(row || { id });
    if (at === "trace") showTrace(id);
    if (at === "copy" && row) {
      try {
        await navigator.clipboard.writeText(
          [row.problem, row.solution, row.reusable].filter(Boolean).join("\n"),
        );
        E.toast("已复制经验");
      } catch {
        E.toast("请选中文字后复制");
      }
    }
    if (at === "project") project(key);
    if (at === "query") project(null, key);
    if (at === "page") go(key);
    if (at === "find") {
      menu(false);
      find();
    }
    if (at === "close-find") spot.close();
    if (at === "days") {
      cache.days = i;
      cache.trend = null;
      repaintTrend();
      loadTrend();
    }
    if (at === "metric") {
      cache.slot = value;
      repaintTrend();
    }
    if (at === "pause") {
      cache.paused = !cache.paused;
      mounted?.pause(cache.paused);
      b.innerHTML = icon(cache.paused ? "Play" : "Pause", 16);
      b.title = cache.paused ? "继续动画" : "暂停动画";
      b.setAttribute("aria-label", b.title);
    }
    if (at === "expand") zoom(!immersive);
    if (at === "feed") {
      cache.feed = value;
      all("[data-at=feed]").forEach((a) => a.classList.toggle("on", a === b));
      $("#feed-body").innerHTML = feedBody();
    }
    if (at === "about")
      E.openModal(
        "如何阅读记忆星云",
        '<div class="at-field"><p>可点选的亮星各对应一条生效经验，最多展示最近更新的 1600 条。总数和分类统计覆盖全部生效经验。周围细碎的星尘仅作背景，星点位置不表示经验之间的关联。</p><p>移到亮点上预览问题，点击查看解决办法与原始证据。点击星空空白处可收起或展开星云。选择类别可以聚焦，再次点击取消。点击总数浏览筛选后的列表。</p></div>',
      );
  });
  function showTrace(id) {
    if (E.getVisibleStar(id)) E.applyAction("open-exp-trace", { id });
  }
})();
