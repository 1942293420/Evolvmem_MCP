/* Production views use API facts; file previews retain explicitly labelled demo views. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  const preview = { overview: E.views.overview, evolution: E.views.evolution, skills: E.views.skills, control: E.views.control };
  function value(v, unit) { return v == null ? "待加载" : esc(v) + (unit || ""); }
  function kpi(title, v, dotColor, badge, actAttr, isLibraryName) {
    const tag = actAttr ? "button" : "div";
    const extra = actAttr ? ' type="button" ' + actAttr : "";
    return '<' + tag + ' class="kpi-card"' + extra + '><div class="kpi-label"><span>' + esc(title) + '</span>' +
      (badge ? '<span class="badge">' + esc(badge) + '</span>' :
        (dotColor ? '<span class="metric-accent-dot" style="background:' + dotColor + '"></span>' : '')) +
      '</div><div class="kpi-value' + (isLibraryName ? ' overview-library-value' : '') + '">' + v + '</div></' + tag + '>';
  }

  const OBS_CATEGORIES = ["系统环境经验", "业务经验", "前端经验", "数据经验"];
  const OBS_CAT_META = {
    "系统环境经验": { short: "系统环境", code: "SYS", color: "var(--cat-sys)", lensColor: "var(--cat-sys-lens)", cx: 215, cy: 86, rx: 144, ry: 50, seed: 20261119 },
    "业务经验": { short: "业务", code: "BIZ", color: "var(--cat-biz)", lensColor: "var(--cat-biz-lens)", cx: 545, cy: 86, rx: 140, ry: 50, seed: 20271091 },
    "前端经验": { short: "前端", code: "FE", color: "var(--cat-fe)", lensColor: "var(--cat-fe-lens)", cx: 235, cy: 158, rx: 134, ry: 40, seed: 20282063 },
    "数据经验": { short: "数据", code: "DATA", color: "var(--cat-data)", lensColor: "var(--cat-data-lens)", cx: 545, cy: 158, rx: 130, ry: 40, seed: 20293037 }
  };

  function mulberry32(seed) {
    return function () {
      let t = (seed += 0x6d2b79f5);
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  let cachedStarsKey = "";
  let cachedStars = null;
  function getLiveClusterStars(byCat) {
    const key = OBS_CATEGORIES.map(function (c) { return byCat[c] || 0; }).join(",");
    if (cachedStars && cachedStarsKey === key) return cachedStars;
    const out = [];
    OBS_CATEGORIES.forEach(function (cat) {
      const c = OBS_CAT_META[cat];
      const rand = mulberry32(c.seed);
      const count = Math.max(0, Math.min(220, Number(byCat[cat]) || 0));
      for (let i = 0; i < count; i++) {
        const angle = rand() * Math.PI * 2;
        const dist = Math.pow(rand(), 0.62);
        const x = Math.max(28, Math.min(752, c.cx + Math.cos(angle) * c.rx * dist));
        const y = Math.max(22, Math.min(200, c.cy + Math.sin(angle) * c.ry * dist));
        const r = 1.3 + rand() * 1.6;
        out.push({ x: x.toFixed(1), y: y.toFixed(1), r: r.toFixed(2), cat: cat });
      }
    });
    cachedStarsKey = key;
    cachedStars = out;
    return out;
  }

  function getLiveCategoryCounts(s) {
    const src = (s.liveMetrics && s.liveMetrics._categoryCounts) || s.expCategoryCounts || null;
    const byCat = { "系统环境经验": 0, "业务经验": 0, "前端经验": 0, "数据经验": 0 };
    if (src && typeof src === "object") {
      OBS_CATEGORIES.forEach(function (cat) { byCat[cat] = Math.max(0, Number(src[cat]) || 0); });
    }
    const catSum = OBS_CATEGORIES.reduce(function (acc, cat) { return acc + byCat[cat]; }, 0);
    const activeTotal = s.liveMetrics && s.liveMetrics.active_notes != null ? Number(s.liveMetrics.active_notes) || 0 : catSum;
    return { byCat: byCat, total: src ? catSum : activeTotal, hasBreakdown: !!src };
  }

  function getOverviewLandmarks(s) {
    const pool = (Array.isArray(s.overviewNotes) && s.overviewNotes.length)
      ? s.overviewNotes
      : (Array.isArray(s.experiences) ? s.experiences.filter(function (x) { return x.status === "active"; }) : []);
    const perCatIdx = { "系统环境经验": 0, "业务经验": 0, "前端经验": 0, "数据经验": 0 };
    const offsets = [
      [0, 0], [-56, -16], [54, 14], [-34, 24], [48, -22], [-78, 10],
      [78, -6], [-18, -26], [24, 26], [-64, 22], [68, 20], [10, -14]
    ];
    return pool.slice(0, 12).map(function (note) {
      const cat = OBS_CAT_META[note.category] ? note.category : "系统环境经验";
      const m = OBS_CAT_META[cat];
      const idx = perCatIdx[cat]++;
      const off = offsets[idx % offsets.length];
      const x = Math.max(46, Math.min(734, m.cx + off[0]));
      const y = Math.max(34, Math.min(188, m.cy + off[1]));
      return { note: note, x: x, y: y };
    });
  }

  E.renderLiveStarDockInner = function (note, activeTotal) {
    if (!note) {
      const msg = activeTotal > 0
        ? "当前知识库共有 " + esc(activeTotal) + " 条有效经验，可按四分类检索或新增结构化经验。"
        : "当前知识库暂无有效经验；审阅入库或手工新增后将在此实时点亮记忆星云。";
      return '<div style="min-width:0;flex:1"><div class="star-dock-title">' + msg + '</div></div>' +
        '<button type="button" class="btn btn-primary btn-sm" style="flex-shrink:0" data-act="goto-tab" data-route="experiences">进入经验库 →</button>';
    }
    const meta = OBS_CAT_META[note.category] || OBS_CAT_META["系统环境经验"];
    const stabTxt = note.stability != null ? "稳定度 " + Math.round(Number(note.stability) * 100) + "%" : "待首次验证";
    const sub = note.reusable ? note.reusable + " · " + stabTxt : stabTxt;
    return '<div style="display:flex;align-items:center;gap:9px;min-width:0;flex:1">' +
      '<span style="display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:4px;background:rgba(255,255,255,0.09);color:' + meta.lensColor + ';font-size:11.5px;font-weight:660;flex-shrink:0">' +
      '<span class="dot" style="background:' + meta.lensColor + '"></span>' + esc(meta.short) + '</span>' +
      '<div style="min-width:0;flex:1"><div class="star-dock-title truncate">' + esc(note.problem) + '</div>' +
      '<div class="star-dock-meta truncate">' + esc(sub) + '</div></div></div>' +
      '<button type="button" class="btn btn-primary btn-sm" style="flex-shrink:0" data-act="click-star" data-expid="' + esc(note.id) + '">阅读详情 →</button>';
  };

  function renderLiveObservatory(s) {
    const catStats = getLiveCategoryCounts(s);
    const filterCat = s.starCatFilter || "all";
    const mode = s.obsViewMode || "constellation";

    if (mode === "distribution") {
      const denom = Math.max(1, catStats.total);
      return '<div class="cat-dist-stack">' + OBS_CATEGORIES.map(function (cat) {
        const m = OBS_CAT_META[cat];
        const cnt = catStats.byCat[cat] || 0;
        const pct = catStats.total > 0 ? Math.round((cnt / denom) * 100) : 0;
        return '<button type="button" class="cat-dist-row" data-act="jump-exp-cat" data-val="' + esc(cat) + '">' +
          '<span style="display:inline-flex;align-items:center;gap:6px;font-weight:640">' +
          '<span class="dot" style="background:' + m.color + '"></span>' + esc(m.short) + '</span>' +
          '<div class="cat-dist-track"><div class="cat-dist-fill" style="width:' + pct + '%;background:' + m.color + '"></div></div>' +
          '<span class="mono" style="text-align:right;font-weight:660;color:var(--ink-secondary)">' + cnt + ' <small class="muted">(' + pct + '%)</small></span></button>';
      }).join("") + '</div>';
    }

    const bgStars = getLiveClusterStars(catStats.byCat);
    const landmarkNodes = getOverviewLandmarks(s);
    const hovered = landmarkNodes.find(function (ln) { return ln.note.id === s.overviewHoveredStarId; }) || landmarkNodes[0] || null;
    const edges = [];
    for (let i = 0; i < landmarkNodes.length; i++) {
      for (let j = i + 1; j < landmarkNodes.length; j++) {
        const a = landmarkNodes[i], b = landmarkNodes[j];
        const dx = a.x - b.x, dy = a.y - b.y;
        const dist = Math.hypot(dx, dy);
        if ((a.note.category === b.note.category && dist < 190) || (edges.length < 9 && dist < 240)) {
          edges.push([i, j]);
          if (edges.length >= 10) break;
        }
      }
      if (edges.length >= 10) break;
    }

    return '<div class="observatory-lens">' +
      '<svg class="observatory-svg" viewBox="0 0 780 222" role="img" aria-label="四分类进化记忆星云观测台">' +
      '<defs><radialGradient id="liveJadeCoreGlow" cx="50%" cy="50%" r="52%">' +
      '<stop offset="0%" stop-color="#34d399" stop-opacity="0.16" />' +
      '<stop offset="65%" stop-color="#0c6957" stop-opacity="0.06" />' +
      '<stop offset="100%" stop-color="#0a1612" stop-opacity="0" />' +
      '</radialGradient></defs>' +
      '<ellipse cx="390" cy="111" rx="315" ry="96" fill="url(#liveJadeCoreGlow)" />' +
      '<ellipse cx="390" cy="111" rx="284" ry="84" fill="none" stroke="var(--lens-grid)" stroke-dasharray="3 6" />' +
      '<ellipse cx="390" cy="111" rx="166" ry="50" fill="none" stroke="var(--lens-grid)" stroke-dasharray="2 5" />' +
      '<line x1="26" y1="111" x2="754" y2="111" stroke="var(--lens-grid)" stroke-opacity="0.55" />' +
      '<line x1="390" y1="14" x2="390" y2="208" stroke="var(--lens-grid)" stroke-opacity="0.55" />' +
      '<text x="42" y="28" fill="var(--lens-muted)" font-size="10" font-family="var(--font-mono)" opacity="0.74">SYS · ' + catStats.byCat["系统环境经验"] + '</text>' +
      '<text x="738" y="28" text-anchor="end" fill="var(--lens-muted)" font-size="10" font-family="var(--font-mono)" opacity="0.74">BIZ · ' + catStats.byCat["业务经验"] + '</text>' +
      '<text x="42" y="206" fill="var(--lens-muted)" font-size="10" font-family="var(--font-mono)" opacity="0.74">FE · ' + catStats.byCat["前端经验"] + '</text>' +
      '<text x="738" y="206" text-anchor="end" fill="var(--lens-muted)" font-size="10" font-family="var(--font-mono)" opacity="0.74">DATA · ' + catStats.byCat["数据经验"] + '</text>' +
      '<g>' + bgStars.map(function (st) {
        const meta = OBS_CAT_META[st.cat] || OBS_CAT_META["系统环境经验"];
        const dim = filterCat !== "all" && filterCat !== st.cat;
        return '<circle cx="' + st.x + '" cy="' + st.y + '" r="' + st.r + '" fill="' + meta.lensColor + '" opacity="' + (dim ? "0.10" : "0.48") + '" />';
      }).join("") + '</g>' +
      '<g>' + edges.map(function (pair) {
        const a = landmarkNodes[pair[0]], b = landmarkNodes[pair[1]];
        const dim = filterCat !== "all" && filterCat !== a.note.category && filterCat !== b.note.category;
        return '<line class="synapse-link" x1="' + a.x + '" y1="' + a.y + '" x2="' + b.x + '" y2="' + b.y + '" stroke="#6ee7b7" stroke-opacity="' + (dim ? "0.08" : "0.34") + '" stroke-width="1.15" stroke-dasharray="4 5" />';
      }).join("") + '</g>' +
      '<g>' + landmarkNodes.map(function (ln) {
        const n = ln.note;
        const meta = OBS_CAT_META[n.category] || OBS_CAT_META["系统环境经验"];
        const dim = filterCat !== "all" && filterCat !== n.category;
        const isSel = hovered && hovered.note.id === n.id;
        const r = n.pinned ? 6.2 : 5.1;
        return '<g class="star-node" tabindex="0" role="button" aria-label="' + esc(n.problem) + '" data-act="click-star" data-expid="' + esc(n.id) + '" data-star-hover="' + esc(n.id) + '" style="opacity:' + (dim ? "0.22" : "1") + '">' +
          '<circle cx="' + ln.x + '" cy="' + ln.y + '" r="14" fill="transparent" />' +
          '<circle class="star-halo" cx="' + ln.x + '" cy="' + ln.y + '" r="12.5" fill="' + meta.lensColor + '" opacity="' + (isSel ? "0.28" : "0") + '" />' +
          '<circle class="star-ring" cx="' + ln.x + '" cy="' + ln.y + '" r="9.5" fill="none" stroke="' + meta.lensColor + '" stroke-width="1.2" opacity="' + (isSel ? "0.8" : "0") + '" />' +
          '<circle class="star-core" cx="' + ln.x + '" cy="' + ln.y + '" r="' + r + '" fill="' + meta.lensColor + '" stroke="#081410" stroke-width="1.8" /></g>';
      }).join("") + '</g>' +
      '</svg>' +
      '<div class="star-dock" id="star-dock">' + E.renderLiveStarDockInner(hovered ? hovered.note : null, catStats.total) + '</div>' +
      '</div>' +
      '<div class="observatory-footer">' +
        '<div class="obs-pill-group">' +
          '<button type="button" class="btn btn-sm ' + (filterCat === "all" ? "btn-primary" : "") + '" data-act="star-cat" data-val="all">全部 (' + catStats.total + ')</button>' +
          OBS_CATEGORIES.map(function (cat) {
            const m = OBS_CAT_META[cat];
            const cnt = catStats.byCat[cat] || 0;
            return '<button type="button" class="btn btn-sm ' + (filterCat === cat ? "btn-primary" : "") + '" data-act="star-cat" data-val="' + esc(cat) + '">' +
              '<span class="dot" style="background:' + m.color + '"></span>' + esc(m.short) + ' (' + cnt + ')</button>';
          }).join("") +
        '</div>' +
        '<span class="obs-hint">悬停亮点预览 · 点击直达经验阅读</span>' +
      '</div>';
  }

  function renderLiveRightPulsePanel(s, libraryName) {
    const rep = Array.isArray(s.overviewReputation) ? s.overviewReputation : [];
    const circuits = Array.isArray(s.overviewCircuits) ? s.overviewCircuits : [];
    const changes = Array.isArray(s.changesStream) ? s.changesStream : [];
    const tab = s.overviewHubTab || ((rep.length || circuits.length) ? "agents" : "changes");
    const m = s.liveMetrics || {};

    if (tab === "changes") {
      return (changes.length
        ? '<div class="change-feed">' + changes.slice(0, 6).map(function (c) {
            return '<div class="change-item"><div style="min-width:0;flex:1">' +
              '<div style="font-weight:620;color:var(--ink);line-height:1.42">' + esc(c.action) + '</div>' +
              '<div class="muted mono" style="font-size:11.4px">' + esc(c.actor || "system") + (c.model && c.model !== "unknown" ? " · " + esc(c.model) : "") + '</div></div>' +
              '<span class="muted mono" style="font-size:11.4px;white-space:nowrap">' + esc(c.ts) + '</span></div>';
          }).join("") + '</div>'
        : '<div class="hub-banner"><div style="font-weight:660;font-size:13.2px">PostgreSQL 17 权威记忆库</div>' +
          '<span class="badge ' + (E.canWrite() ? "badge-brand" : "") + '">' + (E.canWrite() ? "本人可读写" : "授权只读") + '</span></div>' +
          '<p class="muted" style="font-size:13px;padding:6px 2px">当前暂无近期经验变更记录。</p>') +
        '<div class="hub-foot"><span class="truncate muted">近期记录 ' + esc(changes.length) + ' 条</span>' +
        (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">审阅箱 →</button>' :
          '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="experiences">经验库 →</button>') + '</div>';
    }

    const trackNames = { live: "新会话提炼通道", backfill: "历史回填通道" };
    const maxRepRows = circuits.length ? 3 : 5;
    return '<div class="hub-banner">' +
      '<div style="font-weight:700;font-size:13.4px;color:var(--ink)">PostgreSQL 17 权威记忆库</div>' +
      '<span class="badge ' + (s.r9Tripped ? "badge-danger" : (E.canWrite() ? "badge-ok" : "")) + '">' +
      (s.r9Tripped ? "存在熔断暂停" : (E.canWrite() ? "本人可读写" : "授权只读")) + '</span></div>' +
      '<div class="hub-list">' +
      (rep.length ? rep.slice(0, maxRepRows).map(function (r) {
        const throttled = r.alert === "low_acceptance_rate";
        return '<div class="hub-row"><div style="display:flex;align-items:center;gap:8px;min-width:0">' +
          '<span class="dot ' + (throttled ? "dot-warn" : "dot-ok") + '"></span>' +
          '<div style="min-width:0"><div class="truncate" style="font-weight:640;font-size:13px;color:var(--ink)">' + esc(r.agent_client) + '</div>' +
          '<div class="muted mono truncate" style="font-size:11.4px">' + esc(r.model) + ' · 提议 ' + esc(r.proposed) + ' · 入库 ' + esc(r.accepted) + '</div></div></div>' +
          '<span class="badge ' + (throttled ? "badge-warn" : "badge-brand") + '" style="flex-shrink:0">' + (throttled ? "限流" : "配额 " + esc(r.effective_quota)) + '</span></div>';
      }).join("") : "") +
      (circuits.length ? circuits.map(function (c) {
        return '<div class="hub-row"><div style="display:flex;align-items:center;gap:8px;min-width:0">' +
          '<span class="dot ' + (c.paused ? "dot-warn" : "dot-ok") + '"></span>' +
          '<span class="truncate" style="font-weight:620;font-size:13px">' + esc(trackNames[c.track] || c.track) + '</span></div>' +
          '<span class="badge ' + (c.paused ? "badge-danger" : "badge-ok") + '">' + (c.paused ? "已暂停" : "运行中") + '</span></div>';
      }).join("") : "") +
      (!rep.length && !circuits.length ? '<p class="muted" style="font-size:13px;padding:6px 2px">当前库尚无模型提炼或管线记录。</p>' : "") +
      '</div>' +
      '<div class="hub-foot"><div class="truncate"><strong>' + esc(libraryName) + '</strong>' +
      (m.intercepted_total ? ' <span class="muted">· 已拦截 ' + esc(m.intercepted_total) + ' · 救回 ' + esc(m.rescued_total || 0) + '</span>' : '') +
      '</div><button type="button" class="btn btn-sm" style="flex-shrink:0" data-act="goto-tab" data-route="control">权限底座 →</button></div>';
  }

  function catDotClass(cat) {
    if (cat === "系统环境经验") return "cat-dot-sys";
    if (cat === "业务经验") return "cat-dot-biz";
    if (cat === "前端经验") return "cat-dot-fe";
    if (cat === "数据经验") return "cat-dot-data";
    return "cat-dot-sys";
  }

  function personalHabits(data, canInspect, canWrite) {
    if (!data) return '<section class="panel" role="status"><p>个人习惯数据尚未读到。</p><button class="btn" data-act="reload-habits">重新读取</button></section>';
    function evidenceList(items) {
      return (items || []).map(function (e) {
        const context = e.context || {};
        const adjacent = [[context.before,"纠正前"],[context.after,"后续回复"],[context.confirmation,"用户反馈"]]
          .filter(([idx]) => Number.isInteger(idx) && idx > 0).map(([idx,name]) => name + " 第 " + idx + " 条");
        const links = adjacent.length ? '<br>' + esc(context.source || e.source) + ' · ' + adjacent.join(' · ') : '';
        return '<li><q>' + esc(e.quote) + '</q><br><small class="muted">会话 ' +
          esc(e.session_id) + ' · ' + esc(e.source) + ' 第 ' + esc(e.event) + ' 条' + links + '</small></li>';
      }).join("");
    }
    function candidate(item, pending) {
      const examples = evidenceList(item.evidence);
      const field = "habit-reason-" + esc(item.uid);
      const disabled = E.state.habitDecisionUid ? " disabled" : "";
      return '<article class="habit-item"><h3>' + esc(item.rule) + '</h3><p class="muted" style="font-size:12.6px">' + esc(item.project) +
        ' · ' + esc(item.count) + ' 个独立会话</p><details><summary>查看用户纠正的原话</summary><ol>' + examples +
        '</ol></details>' + (pending && canWrite ? '<label for="' + field + '">审核理由（选填）</label><input id="' + field + '" maxlength="1000">' +
        '<div class="history-actions"><button class="btn btn-primary btn-sm" data-act="review-habit-accept" data-id="' + esc(item.uid) + '"' + disabled +
        '>确认并生效</button><button class="btn btn-sm" data-act="review-habit-reject" data-id="' + esc(item.uid) + '"' + disabled + '>驳回候选</button></div>' :
        (item.note ? '<p class="secondary" style="font-size:13px">审核理由 · ' + esc(item.note) + '</p>' : "")) + '</article>';
    }
    let html = "";
    if (canInspect) {
      const pendingList = Array.isArray(data.pending) ? data.pending : [];
      html += '<section class="panel"><div class="panel-head"><h2>' + (canWrite ? '待我确认' : '待确认习惯候选') + ' (' + esc(pendingList.length) + ')</h2><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><span class="badge">单次纠偏观察 ' + esc(data.single_rules ?? 0) + ' 条</span>' + (canWrite ? '<button type="button" class="btn btn-primary btn-sm" data-act="create-explicit-habit">明确指定个人习惯</button>' : '') + '</div></div>' +
        (pendingList.length ? pendingList.map(function (h) { return candidate(h, true); }).join("") : '<p class="muted">目前没有待确认的习惯。</p>') + '</section>';
    }
    const origins = { explicit: "用户明确指定", confirmed_inference: "重复纠偏后由本人确认", historical: "历史习惯" };
    html += '<section class="panel"><h2>已生效的个人习惯 (' + esc(data.active.length) + ')</h2>' + (data.active.length ? data.active.map(function (h) {
      return '<article class="habit-item"><h3>' + esc(h.rule) + '</h3><p class="muted" style="font-size:12.6px">' + esc(origins[h.origin] || "历史习惯") + ' · ' +
        esc(h.project || "个人通用") + '</p><details><summary>查看经验原文</summary><p>问题 · ' + esc(h.problem) +
        '</p><p>做法 · ' + esc(h.solution) + '</p><p>可复用经验 · ' + esc(h.rule) + '</p></details>' +
        (canInspect && h.evidence?.length ? '<details><summary>查看形成这条习惯的原话</summary><ol>' + evidenceList(h.evidence) + '</ol></details>' : "") + '</article>';
    }).join("") : '<p class="muted">目前没有已生效的个人习惯。</p>') + '</section>';
    if (canInspect && data.rejected?.length) {
      html += '<section class="panel"><details><summary>已驳回的候选（' +
        esc(data.rejected.length) + '）</summary>' + data.rejected.map(function (h) { return candidate(h, false); }).join("") + '</details></section>';
    }
    return html;
  }

  E.views.principles = function () {
    return '<div class="stage-scroll principles-doc">' + root.EvolvMemPrinciples.render(E.state.livePolicy || {}) + '</div>';
  };
  const recallAnalyticsLink = '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="recall-analytics">召回实效统计 →</button>';
  E.views.overview = function () {
    if (!E.isProduction()) return preview.overview();
    const s = E.state, m = s.liveMetrics || {};
    const totalPending = m.pending_live == null || m.pending_backfill == null ? null : m.pending_live + m.pending_backfill;
    const library = (s.availableLibraries || []).find(function (item) { return item.id === s.libraryCtx; });
    const libraryName = (library && (library.display_name || library.id)) || "待加载";
    const obsMode = s.obsViewMode || "constellation";
    const rep = Array.isArray(s.overviewReputation) ? s.overviewReputation : [];
    const circuits = Array.isArray(s.overviewCircuits) ? s.overviewCircuits : [];
    const changes = Array.isArray(s.changesStream) ? s.changesStream : [];
    const hubTab = s.overviewHubTab || ((rep.length || circuits.length) ? "agents" : "changes");

    const flow = [
      { num: "01", title: "多端采集", meta: "原文归档", desc: "多端会话原文加密上传", act: 'data-act="goto-tab" data-route="history"' },
      { num: "02", title: "对话历史", meta: "三栏阅读", desc: "文件夹、关键词与日期筛选", act: 'data-act="goto-tab" data-route="history"' },
      { num: "03", title: "提炼门禁", meta: m.intercepted_total != null ? esc(m.intercepted_total) + " 拦截" : "双轨门禁", desc: "实时与回填双轨过滤拦截", act: 'data-act="goto-exp-sub" data-sub="interceptions"' },
      { num: "04", title: "人工审阅", meta: totalPending != null ? esc(totalPending) + " 待审" : "双轨审阅", desc: "核对建议与原文后入库", act: 'data-act="goto-tab" data-route="review-inbox"' },
      { num: "05", title: "四类经验", meta: m.active_notes != null ? esc(m.active_notes) + " 条" : "正式库", desc: "四分类混合检索与可逆休眠", act: 'data-act="goto-tab" data-route="experiences"' },
      { num: "06", title: "自动进化", meta: m.promoted_groups != null ? esc(m.promoted_groups) + "/8 组" : "进化闭环", desc: "晋升校准、习惯与手册", act: 'data-act="goto-tab" data-route="evolution"' }
    ];

    const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite();
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    return '<div class="page-head"><div class="page-head-left"><h1>' + (foreign ? ('记忆与经验总览 · ' + esc(libraryName)) : '记忆与经验总览') + '</h1></div>' +
      '<div class="overview-actions" role="group" aria-label="常用入口">' +
      '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="principles">工作原理</button>' +
      (m.experience_restricted ? "" : recallAnalyticsLink) +
      (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="open-new-exp">+ 新增经验</button>' : "") +
      (canOps ? '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">审阅待办' + (totalPending != null ? ' (' + esc(totalPending) + ')' : '') + ' →</button>' : "") +
      '<button type="button" class="btn btn-primary btn-sm" data-act="goto-tab" data-route="history">浏览会话历史</button></div></div>' +
      '<div class="stage-scroll">' +
      '<div class="kpi-grid overview-kpis" aria-label="核心运行指标">' +
      kpi("生效经验", value(m.active_notes, " 条"), "var(--ok)", "", 'data-act="goto-tab" data-route="experiences"') +
      kpi("待审候选", value(totalPending, " 条"), totalPending ? "var(--warn)" : "var(--ink-muted)", "", 'data-act="goto-tab" data-route="review-inbox"') +
      kpi("自动晋升", m.promoted_groups != null ? esc(m.promoted_groups) + " / 8 <small>组</small>" : "—", "var(--evolve)", "", 'data-act="goto-tab" data-route="evolution"') +
      kpi("个人习惯", m.active_habits != null ? esc(m.active_habits) + " <small>项</small>" : "—", "var(--cat-data)", "", 'data-act="goto-evo-sub" data-sub="habits"') +
      kpi("当前知识库", esc(libraryName), "", E.canWrite() ? "本人" : "只读", "", true) + '</div>' +
      '<div class="grid-observatory">' +
        '<section class="panel"><div class="panel-head"><h2>记忆星云</h2>' +
          '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">' +
            '<div class="subtabs" role="tablist">' +
              '<button type="button" class="subtab ' + (obsMode !== "distribution" ? "active" : "") + '" style="min-height:26px;padding:3px 9px;font-size:12px" data-act="obs-mode" data-val="constellation">星云拓扑</button>' +
              '<button type="button" class="subtab ' + (obsMode === "distribution" ? "active" : "") + '" style="min-height:26px;padding:3px 9px;font-size:12px" data-act="obs-mode" data-val="distribution">分类占比</button>' +
            '</div>' +
            '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="experiences">经验库 →</button>' +
          '</div></div>' + renderLiveObservatory(s) + '</section>' +
        '<section class="panel"><div class="panel-head"><h2>实时脉搏与变更</h2>' +
          '<div class="subtabs" role="tablist">' +
            '<button type="button" class="subtab ' + (hubTab === "agents" ? "active" : "") + '" style="min-height:26px;padding:3px 9px;font-size:12px" data-act="hub-tab" data-val="agents">通道与模型' + (rep.length ? ' (' + rep.length + ')' : '') + '</button>' +
            '<button type="button" class="subtab ' + (hubTab === "changes" ? "active" : "") + '" style="min-height:26px;padding:3px 9px;font-size:12px" data-act="hub-tab" data-val="changes">变更流' + (changes.length ? ' (' + changes.length + ')' : '') + '</button>' +
          '</div></div>' + renderLiveRightPulsePanel(s, libraryName) + '</section>' +
      '</div>' +
      '<section class="panel"><div class="panel-head"><h2>记忆进化链路</h2><button type="button" class="btn btn-sm" data-act="goto-tab" data-route="experiences">进入经验库 →</button></div>' +
      '<div class="pipeline-rail" aria-label="原文到经验的工作流程">' + flow.map(function (st) {
        return '<button type="button" class="pipeline-node stage-flow-row" ' + st.act + '>' +
          '<div class="pipeline-node-head"><span>' + st.num + '</span><span class="muted">' + st.meta + '</span></div>' +
          '<strong>' + st.title + '</strong><span class="pipeline-node-desc">' + st.desc + '</span></button>';
      }).join("") + '</div></section>' +
      '<div class="overview-help-strip">' +
      '<details class="panel overview-help" aria-label="会话阅读与文件夹管理说明"><summary>会话阅读与文件夹管理</summary><p>可按文件夹、关键词与北京时间的最近记录日筛选。打开会话后先看到最新消息，向上翻到顶部可加载更早的记录。消息按真实角色展示，系统注入默认折叠。移入回收站会影响整个文件夹，确认页面显示完整影响数量。</p></details>' +
      (E.session ? '<details class="panel overview-help"><summary>登录与知识库访问</summary><p>通过飞书登录总控台，沿用内部账号绑定与权限，打开获授权的知识库。退出或权限失效后隐藏资料；同一用户重新登录后回到当前页面。</p></details>' : "") +
      '</div></div>';
  };

  const gateModes = { review: "人工审核", partial: "部分自动", auto: "自动处理" };
  const gateTracks = { live: "新会话", backfill: "历史回填" };
  function agreement(agreed, count) {
    return count ? agreed + "/" + count + "（" + (agreed / count * 100).toFixed(1).replace(/\.0$/, "") + "%）" : "暂无可比样本";
  }

  function renderPromoRow(g, levels) {
    const stage = g.mode === "auto" ? 3 : g.mode === "partial" ? 2 : 1;
    const badgeCls = stage === 3 ? "badge-ok" : stage === 2 ? "badge-brand" : "";
    const target = stage === 1 ? (levels.partial || [20, 80, 75]) : (levels.auto || [50, 90, 85]);
    const targetSamples = target[0], targetRate = target[1], targetRecent = target[2];
    const evaluable = Number(g.evaluable) || 0;
    const agreed = Number(g.agreed) || 0;
    const recentDen = Math.min(20, evaluable);
    const recentAgreed = Number(g.recent_agreed) || 0;
    const cumPct = evaluable > 0 ? Math.round((agreed / evaluable) * 1000) / 10 : 0;
    const recentPct = recentDen > 0 ? Math.round((recentAgreed / recentDen) * 1000) / 10 : 0;
    const cumLabel = evaluable > 0 ? String(cumPct).replace(/\.0$/, "") + "%" : "—";
    const rateMet = evaluable > 0 && cumPct >= targetRate;
    const recentMet = recentDen > 0 && recentPct >= targetRecent;
    const samplesMet = evaluable >= targetSamples;
    const allMet = samplesMet && rateMet && recentMet;

    let statusText = "", statusCls = "gap";
    if (!g.evaluated_at) {
      statusText = "待首次评估 · 晋升门槛 " + targetSamples + " 条样本 / " + targetRate + "%";
    } else if (stage === 3) {
      statusText = "已达最高自动档 · 持续监控近 20 条一致率";
      statusCls = "maxed";
    } else if (evaluable === 0) {
      statusText = "暂无可比样本 · 还差 " + targetSamples + " 条样本";
    } else if (allMet) {
      statusText = "满足晋升门槛，等待评估晋升至下一档";
      statusCls = "ready";
    } else {
      const gaps = [];
      if (!samplesMet) gaps.push("样本还差 " + (targetSamples - evaluable) + " 条");
      if (!rateMet) gaps.push("累计一致率差 " + (Math.round((targetRate - cumPct) * 10) / 10) + "%");
      if (!recentMet) gaps.push("近20条差 " + (Math.round((targetRecent - recentPct) * 10) / 10) + "%");
      statusText = gaps.join(" · ");
    }

    return '<tr class="promo-stage-card"><td class="promo-stage-cell">' +
      '<div class="promo-card-top">' +
        '<span class="promo-cat-title"><span class="cat-dot ' + catDotClass(g.category) + '"></span>' + esc(g.category) +
        ' <span class="promo-track-pill">' + esc(gateTracks[g.source_track] || g.source_track) + '</span></span>' +
        '<span class="badge ' + badgeCls + '">' + esc(gateModes[g.mode] || g.mode) + '</span>' +
      '</div>' +
      '<div class="stage-stepper" aria-label="三档晋升进度">' +
        '<div class="stage-step reached ' + (stage === 1 ? 'current' : '') + '"><span class="stage-circle">1</span><span class="stage-step-label">人工审核</span></div>' +
        '<div class="stage-connector ' + (stage >= 2 ? 'reached' : '') + '"></div>' +
        '<div class="stage-step ' + (stage >= 2 ? 'reached ' : '') + (stage === 2 ? 'current' : '') + '"><span class="stage-circle">2</span><span class="stage-step-label">部分自动</span></div>' +
        '<div class="stage-connector ' + (stage >= 3 ? 'reached' : '') + '"></div>' +
        '<div class="stage-step ' + (stage >= 3 ? 'reached ' : '') + (stage === 3 ? 'current' : '') + '"><span class="stage-circle">3</span><span class="stage-step-label">自动处理</span></div>' +
      '</div>' +
      '<div class="threshold-bar-wrap">' +
        '<div class="threshold-track">' +
          '<div class="threshold-fill ' + ((stage === 3 || allMet || rateMet) ? 'met' : '') + '" style="width:' + Math.min(100, Math.max(0, cumPct)) + '%"></div>' +
          '<div class="threshold-tick" style="left:' + Math.min(100, targetRate) + '%" title="累计一致率门槛 ' + targetRate + '%"></div>' +
        '</div>' +
        '<div class="threshold-meta">' +
          '<span>人机一致率 <strong class="mono">' + esc(cumLabel) + '</strong></span>' +
          '<span class="muted mono">门槛 ' + esc(targetRate) + '% · ' + esc(evaluable) + '/' + esc(targetSamples) + ' 样本</span>' +
        '</div>' +
      '</div>' +
      '<div class="promo-status-line ' + statusCls + '">' + esc(statusText) + '</div>' +
      '<div class="promo-stats-foot mono">' +
        '<span>已审 ' + (g.evaluated_at ? esc(g.reviewed) : "待首次评估") + '</span>' +
        '<span>累计 ' + esc(agreement(agreed, evaluable)) + '</span>' +
        '<span>近20条 ' + esc(agreement(recentAgreed, recentDen)) + '</span>' +
      '</div>' +
    '</td></tr>';
  }

  function categoryGates(data) {
    const start = '<section class="panel ' + (data?.enabled ? 'effect-gates' : 'effect-policy') + '" aria-label="按类别自动晋升与回退"><div class="panel-head"><h2>按类别自动晋升与回退</h2>' +
      (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">前往审阅箱</button>' : '') + '</div>';
    if (!data) return start + '<p>尚未取得校准记录。</p></section>';
    if (!data.enabled) return start + '<p>当前使用固定入库策略。</p></section>';
    const time = function (stamp) { return esc(E.formatHistoryTime(stamp)); };
    const reasons = { threshold_met: "人工样本与一致率达标", rolling_decline: "最近 20 条一致率跌破门槛", cumulative_decline: "累计样本或一致率低于门槛", owner_downgrade: "本人将自动入库转为人工审核" };
    const warning = (data.events || []).find(function (e) { return e.to_mode === "review"; });
    const levels = data.thresholds || { partial: [20, 80, 75], auto: [50, 90, 85] };
    const groups = data.groups || [];
    const stamps = groups.map(function (g) { return g.evaluated_at; }).filter(Boolean).sort();

    return start +
      (warning ? '<div class="banner banner-warn" role="status">最近回退提醒 · ' + time(warning.created_at) + ' · ' +
        esc(gateTracks[warning.source_track]) + ' / ' + esc(warning.category) + ' 已退回人工审核。' +
        esc(reasons[warning.reason]) + '，当时最近 20 条一致 ' + agreement(warning.recent_agreed, Math.min(20, warning.evaluable)) + '。</div>' : "") +
      '<table class="promo-card-table" aria-label="自动晋升分组状态"><thead class="sr-only"><tr><th>分组晋升进度</th></tr></thead><tbody>' +
      groups.map(function (g) { return renderPromoRow(g, levels); }).join("") +
      '</tbody></table>' +
      (data.sample_window_start || stamps.length ? '<p class="muted" style="font-size:12px">' +
        (data.sample_window_start ? '本轮样本起于 ' + time(data.sample_window_start) + '（北京时间）' : "") +
        (data.sample_window_start && stamps.length ? ' · ' : "") +
        (stamps.length ? '最近评估 ' + time(stamps[stamps.length - 1]) : "") + '</p>' : "") +
      '<div style="display:flex;flex-wrap:wrap;gap:14px">' +
      '<details><summary style="cursor:pointer;font-size:13px;color:var(--brand);font-weight:600">档位与计算规则</summary>' +
      '<p style="margin-top:8px;font-size:13px" class="secondary">部分自动至少需要 ' + levels.partial[0] + ' 条可比人工样本，累计一致率达到 ' + levels.partial[1] +
        '%、最近 20 条达到 ' + levels.partial[2] + '%。自动处理至少需要 ' + levels.auto[0] + ' 条，对应门槛为 ' + levels.auto[1] +
        '% 和 ' + levels.auto[2] + '%。每次最多升一档，跌破当前门槛即退回人工审核。</p>' +
      '<p style="margin-top:6px;font-size:13px" class="secondary">部分自动可放行高置信的独立新经验或合并高度相似的重复证据。自动处理继续执行已有门禁。两个自动档均保留约十分之一的候选供人工抽查，置顶或高重要性的候选继续人工审阅。</p>' +
      '<p style="margin-top:6px;font-size:13px" class="secondary">只比较明确的系统建议与你的人工决定。审阅箱每次提交重新计算，后台每五分钟复核一次。</p></details>' +
      '<details><summary style="cursor:pointer;font-size:13px;color:var(--ink-secondary);font-weight:600">档位变更记录 (' + esc((data.events || []).length) + ')</summary>' +
      ((data.events || []).length ? '<ul style="margin:8px 0 0;padding-left:18px;font-size:13px">' + data.events.map(function (e) {
        return '<li>' + time(e.created_at) + ' · ' + esc(gateTracks[e.source_track]) + ' / ' + esc(e.category) + ' · ' +
          esc(gateModes[e.from_mode]) + ' → ' + esc(gateModes[e.to_mode]) + ' · ' + esc(reasons[e.reason]) + '</li>';
      }).join("") + '</ul>' : '<p class="muted" style="margin-top:8px;font-size:13px">尚无档位变更记录。</p>') + '</details></div></section>';
  }

  function pitfallLog(data, canInspect, canWrite) {
    if (!canInspect) return '<section class="panel"><h2>报错避坑记录</h2><p>工具调用记录仅库本人或获授权管理员可见。</p></section>';
    if (!Array.isArray(data)) return '<section class="panel" role="status"><h2>报错避坑记录</h2><p>尚未读取报错记录。</p><button class="btn" data-act="evo-subtab" data-sub="errsig">重新读取</button></section>';
    const help = '<section class="panel"><div class="panel-head"><h2>报错避坑记录</h2><span class="badge">最近 ' + esc(data.length) + ' 条</span></div>';
    if (!data.length) return help + '<p role="status" class="muted">启用后还没有记录到可识别的工具失败。</p></section>';
    const kinds = { module: "缺少模块", code: "错误代码", mechanism: "错误原因", diagnostic: "诊断信息" };
    const states = { silent: "未发提醒", offered: "已匹配，等待交付回执", delivered: "已交付" };
    return help + (canWrite ? E.pitfallBinding.render() : '') + '<div class="table-wrap"><table><thead><tr><th>发生时间</th><th>项目与会话</th><th>报错类型与指纹</th><th>当时的提醒情况</th><th>经验关联</th></tr></thead><tbody>' +
      data.map(function (row) {
        const note = row.note_id ? '<br><button type="button" class="usage-note-link" data-act="open-delivery-note" data-id="' +
          esc(row.note_id) + '">' + esc(row.problem || "查看经验原文") + '</button>' : "";
        return '<tr><td class="mono">' + esc(E.pitfallBinding.time(row.time)) + '</td><td>' +
          esc(row.project || "项目未绑定") + '<br><small class="muted mono">' + esc(row.session) + '</small></td><td>' +
          esc(kinds[row.kind] || "其他") + (row.fingerprint ? '<br><code>' + esc(row.fingerprint) + '</code>' : "") +
          '</td><td>' + esc(states[row.state] || "交付待核实") + note + '</td><td>' + (canWrite ? E.pitfallBinding.rowAction(row) : (row.note_id ? '已关联' : '—')) + '</td></tr>';
      }).join("") + '</tbody></table></div></section>';
  }

  function renderEffectivenessBoard(items) {
    const head = '<section class="panel" aria-label="经验召回与实际效果排行"><div class="panel-head"><h2>经验召回与实际效果排行</h2>' +
      recallAnalyticsLink +
      '<button type="button" class="btn btn-sm" data-act="open-impressions-l3">查看全部交付流水</button></div>';
    if (!Array.isArray(items)) return head + '<p class="muted">尚未读取经验召回排行数据。</p></section>';
    if (!items.length) return head + '<p class="muted">当前还没有已确认交付的经验召回记录。</p></section>';
    const rows = items.map(function (r) {
      const deliv = Number(r.delivered_count || 0);
      const adopt = Number(r.adopted_count || 0);
      const succ = Number(r.success_count || 0);
      const fail = Number(r.failure_count || 0);
      const inapp = Number(r.inapplicable_count || 0);
      const notUsed = Number(r.not_used_count || 0);
      const unk = Number(r.unknown_count || 0);
      let sigCls = "", sigTxt = "观察中";
      if (fail > 0 && fail >= succ) { sigCls = "badge-danger"; sigTxt = "存在失败"; }
      else if (succ > 0) { sigCls = "badge-ok"; sigTxt = "已验证有效"; }
      else if (deliv >= 5 && adopt === 0) { sigCls = "badge-warn"; sigTxt = "高召回待核实"; }
      else if (adopt > 0) { sigCls = "badge-brand"; sigTxt = "已采用待验证"; }
      return '<tr>' +
        '<td><button type="button" class="usage-note-link" data-act="open-delivery-note" data-id="' + esc(r.note_id) + '">' + esc(r.problem || r.note_id) + '</button>' +
        '<br><small class="muted mono">' + esc(r.note_id) + (r.use_count ? ' · 已验证使用 ' + esc(r.use_count) + ' 个会话' : '') + '</small></td>' +
        '<td>' + esc(r.category || '') + '</td>' +
        '<td class="mono"><strong>' + esc(deliv) + '</strong></td>' +
        '<td class="mono">' + esc(adopt) + ' <small class="muted">(成 ' + esc(succ) + ' / 败 ' + esc(fail) + ')</small></td>' +
        '<td class="mono"><small>不适用 ' + esc(inapp) + ' · 未用 ' + esc(notUsed) + ' · 未知 ' + esc(unk) + '</small></td>' +
        '<td><span class="badge ' + sigCls + '">' + esc(sigTxt) + '</span></td>' +
        '<td><button type="button" class="btn btn-sm" data-act="open-impressions-l3" data-note-id="' + esc(r.note_id) + '">核对记录</button></td>' +
      '</tr>';
    }).join('');
    return head + '<p class="secondary" style="margin:0 0 10px;font-size:13px">按每条经验汇总已确认交付次数、采用与成败结果；点击「核对记录」可逐次人工校准、AI 语义复核或跳转当时会话。</p>' +
      '<div class="table-wrap"><table><thead><tr><th>经验</th><th>分类</th><th>交付</th><th>采用（成/败）</th><th>其他状态</th><th>效果信号</th><th>操作</th></tr></thead><tbody>' +
      rows + '</tbody></table></div></section>';
  }

  E.views.evolution = function () {
    if (!E.isProduction()) return preview.evolution();
    const s = E.state, tabs = [["metrics", "进化指标与自动晋升"], ["habits", "个人习惯"], ["workflows", "流程草稿"], ["handbook", "常驻手册"], ["errsig", "报错避坑"]];
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    const isOwn = E.canWrite() && s.libraryCtx === s.ownerId;
    const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : isOwn;
    const head = '<div class="page-head"><div class="page-head-left"><h1>' + (foreign ? ('进化工坊 · ' + esc(E.currentLibraryLabel())) : '进化工坊') + '</h1>' +
      '<div class="subtabs" role="tablist">' + tabs.map(function (t) {
        return '<button type="button" class="subtab ' + (s.evoSubtab === t[0] ? "active" : "") + '" data-act="evo-subtab" data-sub="' + t[0] + '">' + t[1] + '</button>';
      }).join("") + '</div></div></div>';
    if (s.evoSubtab === "workflows") return head + '<div class="stage-scroll">' + E.workflows.render() + '</div>';
    if (s.evoSubtab === "habits") return head + '<div class="stage-scroll">' + personalHabits(s.liveEvolution?.personal_habits, canOps, isOwn) + '</div>';
    if (s.evoSubtab === "handbook") return head + '<div class="stage-scroll">' + E.handbook.render() + '</div>';
    if (s.evoSubtab === "errsig") return head + '<div class="stage-scroll">' + pitfallLog(s.liveEvolution?.pitfall_events, canOps, isOwn) + '</div>';
    return head + '<div class="stage-scroll evolution-stage">' + categoryGates(s.liveEvolution?.category_gates) +
      E.effectMetrics.render() +
      renderEffectivenessBoard(s.liveEvolution?.experience_effectiveness) +
      '<div class="grid-2">' +
        '<section class="panel"><div class="panel-head"><h2>经验采用情况</h2><button type="button" class="btn btn-sm" data-act="open-impressions-l3">查看曝光与采用记录</button></div><p class="secondary" style="font-size:13.5px">每次交付单独记录采用情况、说明和效果；支持本人一键校准、AI 语义复核及一键回看当时会话。</p></section>' +
        '<section class="panel"><div class="panel-head"><h2>休眠池与置信度</h2>' +
          (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="view-dormant">查看休眠经验</button>' : "") +
          '</div><p class="secondary" style="font-size:13.5px">至少有三个会话可计分且稳定度低于 45% 时，仅暂停主动推荐、绝不删除；置顶经验保留推荐。</p></section>' +
      '</div></div>';
  };

  E.views.skills = function () {
    if (!E.isProduction()) return preview.skills();
    const s = E.state;
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    if (foreign || s.liveEvolution?.skills_catalog?.global_catalog_omitted === true) {
      const cands = Array.isArray(s.liveEvolution?.habit_and_skill_candidates) ? s.liveEvolution.habit_and_skill_candidates : [];
      const headF = '<div class="page-head"><div class="page-head-left"><h1>Skill 候选 · ' + esc(E.currentLibraryLabel()) + '</h1></div>' +
        '<span class="badge">' + esc(cands.length) + ' 条候选</span></div>';
      const note = '<section class="panel"><div class="panel-head"><h2>全站官方 Skill 目录属于平台共享资产</h2>' +
        '<button type="button" class="btn btn-sm" data-act="switch-lib-self">← 返回我的主库查看全站目录</button></div>' +
        '<p class="secondary" style="margin:0">为防止混淆成员个人库与全站配置，在查看同事库时不显示全站官方 Skill 目录；下方仅展示该成员自身的个人 Skill 候选记录。</p></section>';
      const listHtml = cands.length
        ? '<div class="skill-grid">' + cands.map(function (c) {
            return '<article class="skill-card"><span class="badge" style="align-self:flex-start">' + esc(c.category || c.kind || "候选") + '</span><h3>' +
              esc(c.problem || "") + '</h3><p>' + esc(c.reusable_experience || "") + '</p><span class="muted" style="font-size:12.4px">出现 ' +
              esc(c.occurrence_count || 0) + ' 次 · 重要度 ' + esc(c.importance || 0) + '</span></article>';
          }).join("") + '</div>'
        : '<section class="panel"><p class="muted" style="margin:0">该成员当前暂无满足条件的个人 Skill 候选。</p></section>';
      return headF + '<div class="stage-scroll">' + note + listHtml + '</div>';
    }
    const head = '<div class="page-head"><div class="page-head-left"><h1>Skill 目录</h1></div>' +
      (s.liveEvolution?.skills_catalog && !s.liveEvolution.skills_catalog.restricted ? '<span class="badge">已同步 ' + esc(s.skills.length) + ' 条</span>' : "") + '</div>';
    if (s.liveEvolution?.skills_catalog?.restricted === true) {
      return head + '<div class="stage-scroll"><section class="panel"><h2>Skill 目录仅向管理员开放</h2><p>当前账号没有目录查看权限。</p></section></div>';
    }
    if (!s.liveEvolution?.skills_catalog) {
      return head + '<div class="stage-scroll">' + E.unavailablePanel("Skill 目录暂未读到", "尚未取得目录结果，请稍后重新加载。") + '</div>';
    }
    if (s.selectedSkillId) {
      const k = s.skills.find(function (item) { return item.id === s.selectedSkillId; });
      const back = '<div><button type="button" class="btn btn-sm" data-act="close-skill-detail">← 返回 Skill 目录</button></div>';
      if (!k) return head + '<div class="stage-scroll">' + back + E.unavailablePanel("未找到该 Skill", "目录已更新，请返回重新选择。") + '</div>';
      return head + '<div class="stage-scroll">' + back +
        '<section class="panel"><div class="panel-head"><h2>' + esc(k.title) + '</h2><span class="badge">已同步目录</span></div><p class="prose-body">' + esc(k.summary) + '</p>' +
        (k.explanation ? '<p class="prose-body skill-explanation">' + esc(k.explanation) + '</p>' : '') +
        (k.name && k.title !== k.name ? '<p class="secondary">原名 <code>' + esc(k.name) + '</code></p>' : '') +
        (k.originalSummary && k.originalSummary !== k.summary ? '<details><summary>原文说明</summary><p class="prose-body">' + esc(k.originalSummary) + '</p></details>' : '') +
        '<div class="kv-grid"><div class="kv-cell"><span>来源</span><b>' + esc(k.catalogSource || "未提供") + '</b></div><div class="kv-cell"><span>文件数量</span><b>' + value(k.fileCount) + '</b></div></div>' +
        '<p class="secondary" style="font-size:13px">这里只展示目录说明，未加载 SKILL.md 原文；安装、分发和运行效果未核验。</p></section>' +
        E.unavailablePanel("自动 Skill 生命周期与评测", "当前目录条目不等于自动生成并评测通过的 Skill。没有真实评测报告时不显示节省比例。") +
        '<div style="display:flex;gap:8px;flex-wrap:wrap">' + E.plannedButton("反事实评测") + " " + E.plannedButton("试用与正式发布") + '</div></div>';
    }
    return head + '<div class="stage-scroll">' +
      (s.skills.length ? '<div class="skill-grid">' + s.skills.map(function (k) {
        return '<button type="button" class="skill-card" data-act="open-skill-detail" data-id="' + esc(k.id) + '"><span class="badge" style="align-self:flex-start">' + esc(k.category) + '</span><h3>' + esc(k.title) + '</h3><p>' + esc(k.summary) + '</p><span class="muted" style="font-size:12.4px;margin-top:auto">查看目录说明 →</span></button>';
      }).join("") + '</div>' : '<section class="panel"><p class="muted">当前暂无 Skill 目录记录。</p></section>') + '</div>';
  };

  E.views.control = function () {
    if (!E.isProduction() || E.state.ctrlSubtab !== "infra") return preview.control();
    const s = E.state;
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    if (foreign) {
      const uid = s.libraryCtx;
      const hdbs = (s.teamAccess && s.teamAccess.history_dbs) || {};
      const dbName = hdbs[uid] || hdbs[String(uid).toLowerCase()] || ("evolvmem_history_" + uid);
      return '<div class="page-head"><div class="page-head-left"><h1>权限与底座 · ' + esc(E.currentLibraryLabel()) + '</h1>' +
        '<div class="subtabs" role="tablist">' +
        '<button type="button" class="subtab" data-act="ctrl-subtab" data-sub="users">成员档案与授权</button>' +
        '<button type="button" class="subtab" data-act="ctrl-subtab" data-sub="reputation">Agent 信誉与配额</button>' +
        '<button type="button" class="subtab active" data-act="ctrl-subtab" data-sub="infra">存储与隔离状态</button>' +
        '</div></div></div><div class="stage-scroll">' +
        '<section class="panel"><div class="panel-head"><h2>成员专属数据隔离底座</h2>' +
        '<button type="button" class="btn btn-sm" data-act="switch-lib-self">← 返回我的主库查看全站配置</button></div>' +
        '<div class="kv-grid">' +
        '<div class="kv-cell"><span>成员账号 ID</span><b class="mono">' + esc(uid) + '</b></div>' +
        '<div class="kv-cell"><span>独立历史库 (PostgreSQL)</span><b class="mono">' + esc(dbName) + '</b></div>' +
        '<div class="kv-cell"><span>经验库隔离键</span><b class="mono">owner_id = ' + esc(uid) + ' (FORCE RLS)</b></div>' +
        '<div class="kv-cell"><span>当前访问模式</span><b>授权只读视角</b></div>' +
        '</div></section></div>';
    }
    return '<div class="page-head"><div class="page-head-left"><h1>权限与底座</h1>' +
      '<div class="subtabs" role="tablist">' +
      '<button type="button" class="subtab" data-act="ctrl-subtab" data-sub="users">成员与跨库授权</button>' +
      '<button type="button" class="subtab" data-act="ctrl-subtab" data-sub="reputation">Agent 信誉与配额</button>' +
      '<button type="button" class="subtab active" data-act="ctrl-subtab" data-sub="infra">数据底座与配置</button>' +
      '</div></div></div><div class="stage-scroll">' +
      '<section class="panel"><h2>当前配置</h2><div class="table-wrap"><table><thead><tr><th>配置项</th><th>值</th></tr></thead><tbody>' +
      E.state.policyLocks.map(function (x) {
        return '<tr><td class="mono">' + esc(x.key) + '</td><td class="mono">' + esc(typeof x.val === "object" ? JSON.stringify(x.val) : x.val) + '</td></tr>';
      }).join("") +
      '</tbody></table></div></section>' +
      E.unavailablePanel("运行健康与灾备监测", "数据库句柄、备份完成时间及恢复演练最新结果尚未接入本页实时核验，不以固定数字表示健康。") + '</div>';
  };
})(typeof window !== "undefined" ? window : globalThis);
