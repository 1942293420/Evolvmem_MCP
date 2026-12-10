/* Recall delivery, attribution, and evidence share the same filtered cohort. */
(function (root) {
  "use strict";
  const E = root.EvolvMemV2, esc = E.esc;
  const clients = { antigravity: "Antigravity (反重力)", codex: "Codex", dsh: "DSH", unknown: "未记录" };
  const channels = { "session-start": "会话启动", "prompt-submit": "提问线索 (L1)", "context-trigger": "思考/上下文触发 (L1)", "instant-trigger": "报错即时避坑", mcp: "AI 主动查询", mcp_expand: "按需展开 (L2)" };
  const DEFAULT_TUNING = {
    l0_pinned_enabled: true, l0_pinned_limit: 5, l0_pinned_max_chars: 500,
    prompt_limit: 2, prompt_min_similarity: 0.65, prompt_min_keyword_score: 0.55,
    prompt_min_keyword_matches: 3, prompt_relative_floor: 0.52, prompt_relative_margin: 0.03,
    context_trigger_enabled: true, context_limit: 2, context_min_similarity: 0.62,
    context_min_keyword_score: 0.45, context_min_keyword_matches: 2,
    context_relative_floor: 0.48, context_relative_margin: 0.03,
    context_cooldown_seconds: 0, context_max_per_session: 0,
    context_categories: ["前端经验", "系统环境经验", "数据经验", "业务经验"],
    mcp_limit: 3, mcp_min_similarity: 0.60, mcp_min_keyword_score: 0.45, mcp_min_keyword_matches: 2
  };
  const TUNING_CATEGORIES = ["前端经验", "系统环境经验", "数据经验", "业务经验"];
  const verdicts = { recalled: "检索命中", delivered: "确认送达AI", evaluated: "已完成归因核验", adopted: "已采纳", helpful: "真正帮到", failed: "用后失败", not_used: "未使用", inapplicable: "不适用", unused: "未用·不适用", unknown: "待核实", offered_only: "仅检索命中", legacy_unverified: "历史未回执" };
  const sources = { owner_manual_feedback: "人工校准", agent_explicit_report: "智能体回报", archive_rule: "归档规则", llm_semantic_review: "AI 语义复核", pending_unknown: "待核实" };
  const states = { delivered: "已确认送达", offered: "仅检索命中", legacy_unverified: "历史未回执" };
  const stageNames = ["检索命中", "确认送达AI", "已完成归因核验", "AI实际采纳", "实测真正帮到"];
  const stageKeys = ["recalled_total", "delivered_total", "evaluated_total", "adopted_total", "helpful_total"];
  const stageExplanations = {
    recalled: "已通过检索匹配到经验的召回记录，含仅命中及确认送达；历史未回执另计。",
    delivered: "有明确送达回执、确认经验已进入 AI 上下文的记录，不代表 AI 已实际使用。",
    evaluated: "已核验 AI 是否使用经验，包括采纳、未使用和不适用，不等于效果成功。",
    adopted: "已有依据确认 AI 实际使用了经验，包括成功、失败及效果尚未验证。",
    helpful: "有依据确认 AI 实际采纳经验并取得成功效果的记录。",
    offered_only: "经验被检索命中，但尚未确认送达 AI。此类记录不计入送达及后续阶段。",
    unknown: "经验已确认送达，但尚缺少足够的依据判定 AI 是否实际采纳。",
    unused: "经验已确认送达并完成归因核验，但 AI 未使用或判断不适用。",
    legacy_unverified: "历史召回记录缺乏可确认的送达回执，单独统计，不计入五阶段漏斗。",
    failed: "已有依据确认 AI 采纳经验，但使用后未达到预期效果。",
    not_used: "已确认送达，但核验结果为 AI 未使用该经验。",
    inapplicable: "已确认送达，但核验结果为该经验不适用于当轮任务。"
  };
  const sourceExplanations = {
    owner_manual_feedback: "这些送达记录的核验来源为本人主动进行的人工校准。",
    agent_explicit_report: "这些送达记录的核验来源为智能体主动提交的明确回报。",
    archive_rule: "这些送达记录的核验来源为归档规则及已归因记录的规则判断。",
    llm_semantic_review: "这些送达记录的核验来源为 AI 对当轮相关证据的语义复核。",
    pending_unknown: "这些记录已送达 AI，现有资料不足以确认实效核验来源。"
  };
  const series = [["delivered", "确认送达"], ["adopted", "AI 采纳"], ["helpful", "真正帮到"]];
  const n = v => Number.isFinite(Number(v)) ? Number(v) : 0;
  const pct = (a, b) => b > 0 ? (100 * a / b).toLocaleString("zh-CN", { maximumFractionDigits: 1 }) + "%" : "—";
  const empty = msg => '<p class="ra-empty">' + esc(msg) + '</p>';
  const labelOf = (labels, key) => Object.hasOwn(labels, key) ? labels[key] : String(key || "未记录");
  const time = v => v ? E.formatHistoryTime(v) : "—";
  function optionGroup(key, title, values, labels, selected) {
    const choices = [...new Set([...(key === "days" ? [] : ["all"]), ...values, selected])].filter(Boolean);
    return '<label>' + title + '<select id="recall-f-' + key + '" data-recall-filter="' + key + '">' +
      choices.map(v => '<option value="' + esc(v) + '"' + (v === selected ? ' selected' : '') + '>' +
        esc(v === "all" ? "全部" : labelOf(labels, v)) + '</option>').join("") + '</select></label>';
  }
  function filterButton(key, value, label) {
    return '<button type="button" class="ra-link" data-act="recall-filter" data-key="' + key + '" data-value="' + esc(value) + '">' + esc(label) + '</button>';
  }
  function projectFilterControl(data, selected) {
    const o = data.filter_options || {};
    const byProj = {};
    (data.by_project || []).forEach(r => {
      const k = r.key ? String(r.key) : "__empty__";
      byProj[k] = r;
    });
    const choices = [...new Set(["all", ...(o.projects || []), selected])].filter(Boolean);
    const options = choices.map(v => {
      if (v === "all") return { value: "all", label: "全部项目", keywords: "全部 all" };
      if (v === "__empty__") {
        const hit = byProj["__empty__"];
        return { value: "__empty__", label: "未关联项目", meta: hit ? n(hit.delivered_total) + " 送达" : "", keywords: "未关联项目 空 empty" };
      }
      const hit = byProj[v];
      const lbl = (hit && hit.label && hit.label !== v) ? (hit.label + " (" + v + ")") : v;
      return { value: v, label: lbl, meta: hit ? n(hit.delivered_total) + " 送达" : "", keywords: v + " " + (hit?.label || "") };
    });
    if (E.searchableSelect && typeof E.searchableSelect.render === "function") {
      return '<label>项目' + E.searchableSelect.render({
        id: "recall-f-project",
        value: selected || "all",
        options,
        placeholder: "全部项目",
        searchPlaceholder: "搜索项目名或 Key…",
        ariaLabel: "按项目筛选召回实效（支持搜索）",
        className: "ss-full ss-ra",
        dataAttrs: { "recall-filter": "project" },
        onChangeAction: "recall-project-filter",
      }) + '</label>';
    }
    return optionGroup("project","项目",o.projects || [],{__empty__:"未关联项目"},selected);
  }
  if (E.searchableSelect && typeof E.searchableSelect.registerHandler === "function") {
    E.searchableSelect.registerHandler("recall-project-filter", function (val) {
      if (E.applyAction("recall-filter", { key: "project", value: val })) E.renderAll();
    });
  }
  function filters(data) {
    const s = E.state, f = s.recallFilters, o = data.filter_options || {};
    const scope = data.scope || s.recallScope, foreign = data.is_owner === false && !data.can_inspect_owner_ops;
    return '<div class="ra-tools"><div class="ra-tools-head"><div class="ra-switch" aria-label="统计范围">' +
      [["my_agent", "我的 AI 召回实效"], ["library", "本库经验被召回"]].map(([k,t]) =>
        '<button type="button" data-act="recall-scope" data-scope="' + k + '" aria-pressed="' + (scope === k) + '"' +
        (foreign && k === "my_agent" ? " disabled" : "") + '>' + t + '</button>').join("") +
      '</div><div class="ra-tool-actions"><button class="btn btn-sm" data-act="recall-reset">重置</button><button class="btn btn-sm" data-act="recall-refresh">刷新</button></div></div>' +
      '<div class="ra-filter-grid">' + optionGroup("days", "时间范围", ["7", "30", "90", "0"], {"7":"7天","30":"30天","90":"90天","0":"全部"}, f.days) +
      optionGroup("client","AI 客户端",o.clients || [],clients,f.client) +
      optionGroup("channel","触发通道",o.channels || Object.keys(channels),channels,f.channel) +
      projectFilterControl(data, f.project) +
      optionGroup("category","经验类别",o.categories || [],{},f.category) +
      optionGroup("verdict","实效判定",Object.keys(verdicts),verdicts,f.verdict) +
      '<label>搜索<input type="search" id="recall-f-q" autocomplete="off" value="' + esc(f.q) + '" placeholder="搜索经验或会话"></label></div>' +
      (f.noteId ? '<small>经验筛选 · ' + esc(f.noteId) + ' ' + filterButton("noteId","","清除") + '</small>' : "") + '</div>';
  }
  function funnel(f, verification) {
    const counts = stageKeys.map(k => n(f[k]));
    const foot = [
      ["offered_only", "仅命中", n(f.offered_only_total)],
      ["unknown", "待核实", n(f.unknown_total)],
      ["unused", "未用·不适用", n(f.not_used_total)+n(f.inapplicable_total)],
      ["legacy_unverified", "历史未回执", n(f.legacy_unverified_total), "（单列）"]
    ];
    const chip = (stage, title, count, suffix = "", source = "") =>
      '<button type="button" class="ra-chip-btn" data-act="open-recall-stage" data-stage="' + stage + '" data-title="' + esc(title) + '"' +
      (source ? ' data-source="' + esc(source) + '"' : "") + ' aria-label="查看' + esc(title) + ' ' + count + ' 条明细">' +
      esc(title) + ' ' + count + suffix + '</button>';
    return '<section class="ra-panel ra-funnel"><h2>全链路转化漏斗</h2><ol class="ra-stages">' + stageNames.map((name,i) =>
      '<li><button type="button" class="ra-stage-btn" data-act="open-recall-stage" data-stage="' + stageKeys[i].replace("_total","") +
      '" data-title="' + esc(name) + '" aria-label="查看' + esc(name) + ' ' + counts[i] + ' 条明细">' +
      '<span class="ra-stage-label">' + (i+1) + '. ' + name + '</span><strong>' + counts[i] + '</strong><span class="ra-track"><i style="width:' +
      (counts[0] ? Math.min(100,counts[i]*100/counts[0]) : 0) + '%"></i></span><small>' +
      (i ? '较上一步 ' + pct(counts[i],counts[i-1]) : '有回执机制的检索记录') +
      '</small><span class="ra-detail-cue">查看明细 →</span></button></li>').join("") +
      '</ol><div class="ra-foot">' + foot.map(([key,title,count,suffix]) => chip(key,title,count,suffix)).join("") +
      '</div><details><summary>核验来源</summary><div class="ra-foot">' +
      Object.entries(sources).map(([k,t]) => chip("delivered",t,n(verification[k]),"",k)).join("") + '</div></details></section>';
  }
  function kpis(f) {
    const d = n(f.delivered_total), a = n(f.adopted_total), h = n(f.helpful_total);
    const stats = [
      ["真帮到率","helpful",h,d,"帮到 / 送达"], ["AI 实际采纳率","adopted",a,d,"采纳 / 送达"],
      ["送达确认率","delivered",d,n(f.recalled_total),"送达 / 检索"], ["归因核验覆盖率","evaluated",n(f.evaluated_total),d,"核验 / 送达"],
      ["无效曝光/噪音率","unused",n(f.not_used_total)+n(f.inapplicable_total),d,"未用及不适用 / 送达"]
    ];
    const card = (title, stage, content, description) => '<button type="button" class="ra-kpi-btn" data-act="open-recall-stage" data-stage="' +
      stage + '" data-title="' + esc(title) + '" aria-label="查看' + esc(title) + '明细，' + esc(description) + '"><span class="ra-kpi-title">' +
      esc(title) + '</span><strong>' + content + '</strong><span>' + esc(description) + '</span><span class="ra-detail-cue">查看明细 →</span></button>';
    return '<div class="ra-kpis">' + stats.map(([t,stage,num,den,caption]) => card(t,stage,pct(num,den),num + ' / ' + den + ' · ' + caption)).join("") +
      card("覆盖广度","recalled",n(f.distinct_sessions) + '<small> 会话</small>',n(f.distinct_notes) + ' 条不同经验') + '</div>';
  }
  function trend(rows, days) {
    const max = Math.max(1,...rows.map(r => Math.max(...series.map(([k]) => n(r[k])))));
    const x = i => rows.length === 1 ? 310 : 40 + 540 * i / Math.max(1,rows.length-1);
    const y = value => 132 - 109 * value/max;
    const grid = [0,max].map(v => '<line x1="40" x2="580" y1="' + y(v) + '" y2="' + y(v) + '"/><text x="34" y="' + (y(v)+3) + '" text-anchor="end">' + v + '</text>').join("");
    const paths = series.map(([key,seriesLabel]) => '<g class="ra-' + key + '"><polyline points="' +
      rows.map((r,i) => x(i)+','+y(n(r[key]))).join(" ") + '"/>' +
      rows.map((r,i) => '<circle cx="' + x(i) + '" cy="' + y(n(r[key])) + '" r="' + (rows.length > 30 ? 1.75 : 3) + '"><title>' +
      esc(r.date) + ' · ' + seriesLabel + ' ' + n(r[key]) + '</title></circle>').join("") + '</g>').join("");
    return '<section class="ra-panel"><h2>每日召回趋势</h2><small>上海时间' + (Number(days) === 0 ? " · 最近 60 个有记录的日期" : "") + '</small><div class="ra-legend">' +
      series.map(([k,t]) => '<span class="ra-' + k + '">' + t + '</span>').join("") + '</div>' +
      (rows.length ? '<svg viewBox="0 0 604 162" class="ra-chart" role="img" aria-label="每日确认送达、AI 采纳与真正帮到次数"><g class="ra-gridlines">' +
        grid + '</g>' + paths + '<text x="40" y="154">' + esc(rows[0].date) + '</text><text x="580" y="154" text-anchor="end">' +
        esc(rows[rows.length-1].date) + '</text></svg>' : empty("当前范围暂无趋势记录。")) + '</section>';
  }
  function breakdown(data, key, title, labels, bars) {
    const rows = data["by_"+key] || [], max = Math.max(1,...rows.map(r => n(r.delivered_total)));
    return '<section class="ra-panel"><h2>' + title + '</h2>' + (rows.length ?
      '<table class="ra-break"><thead><tr><th>维度</th><th>送达</th><th>采纳</th><th>帮到</th></tr></thead><tbody>' +
      rows.map(r => {
        const value = key === "project" && !r.key ? "__empty__" : r.key;
        const name = Object.hasOwn(labels,value) ? labels[value] : (r.label || value || "未记录");
        return '<tr><th>' + filterButton(key,value,name) + (bars ? '<div class="ra-track"><i style="width:' +
          (100*n(r.delivered_total)/max) + '%"></i></div>' : "") + '</th><td>' + n(r.delivered_total) + '</td><td>' +
          n(r.adopted_total) + '</td><td>' + n(r.helpful_total) + '</td></tr>';
      }).join("") + '</tbody></table>' : empty("暂无分布数据。")) + '</section>';
  }
  function leaderboard(boards) {
    const noise = E.state.recallBoardTab === "noise";
    const rows = (noise ? boards.high_noise : boards.top_helpful) || [];
    return '<section class="ra-panel"><h2>经验排行</h2><div class="ra-switch">' +
      [["helpful","🏆 真正帮到榜"],["noise","🔇 高曝光低采纳降噪榜"]].map(([k,t]) =>
        '<button type="button" data-act="recall-board" data-tab="' + k + '" aria-pressed="' + (noise === (k === "noise")) + '">' + t + '</button>').join("") +
      '</div>' + (rows.length ? '<ol class="ra-board">' + rows.map(r => '<li><div><details><summary>' +
        esc(r.problem || r.note_id) + '</summary><p>' + esc([r.category,r.solution,r.reusable_experience].filter(Boolean).join(" · ") || r.note_id) +
        '</p></details><small>送达 ' + n(r.delivered_total) + ' · 采纳 ' + n(r.adopted_total) + ' · 帮到 ' + n(r.helpful_total) +
        '</small></div>' + filterButton("noteId",r.note_id,"筛选明细") + '</li>').join("") + '</ol>' : empty("当前范围暂无入榜经验。")) + '</section>';
  }
  function statusSteps(r) {
    const delivered = r.delivery_state === "delivered", used = delivered && r.adoption === "used";
    const evaluated = delivered && ["used","not_used","inapplicable"].includes(r.adoption);
    const yes = [r.delivery_state !== "legacy_unverified",delivered,evaluated,used,used && r.outcome === "success"];
    return '<div class="ra-status">' + ["命中","送达","核验","采纳","帮到"].map((t,i) => '<span class="' +
      (yes[i] ? "ra-done" : "") + '" aria-label="' + t + (yes[i] ? "已确认" : "未确认") + '">' + t + '</span>').join("") + '</div>';
  }
  function clientInfo(r) {
    return esc(labelOf(clients,r.resolved_client || r.agent_client)) + (r.client_inferred ? '<small>按会话归档识别</small>' : "");
  }
  function cells(row) {
    const l = E.deliveryLabels(row), fields = [
      esc(time(row.created_at)), clientInfo(row) + '<small>' + esc(labelOf(channels,row.channel)) + '</small>',
      esc(row.project || "未关联项目") + '<small>' + esc(row.session_id || "无会话编号") + '</small>',
      esc(row.problem || row.note_id || "经验已不可用") + '<small>' + esc(E.formatMatchMeta(row)) + '</small>',
      statusSteps(row) + '<small>' + esc(labelOf(states,row.delivery_state)) + '</small>',
      esc(l.reason) + '<small>' + esc(row.note || l.adopted) + '</small>',
      '<button class="btn btn-sm" data-act="open-recall-chain" data-id="' + esc(row.id) + '">查看五步全链路</button>' +
        E.renderHistoryRecallActions(row,"recall-row-note")
    ];
    return '<tr>' + fields.map((cell,i) => '<td data-label="' + traceHeaders[i] + '">' + cell + '</td>').join("") + '</tr>';
  }
  const traceHeaders = ["时间","AI 客户端与入口","项目与会话","召回经验与匹配度","五步状态条","核验依据与说明","查看五步全链路"];
  function traces(page) {
    const rows = page.items || [];
    return '<section id="recall-traces" class="ra-panel ra-traces"><header><h2>单次召回全链路明细</h2><small>共 ' + n(page.total_matching) + ' 条</small></header>' +
      (rows.length ? '<table><thead><tr>' + traceHeaders.map(t => '<th>' + t + '</th>').join("") + '</tr></thead><tbody>' + rows.map(cells).join("") +
        '</tbody></table>' : empty("当前条件下没有召回记录。可扩大时间范围或重置筛选。")) +
      (page.next_before_id ? '<button class="btn" data-act="recall-more" data-before="' + esc(page.next_before_id) + '">加载更早记录</button>' : "") + '</section>';
  }
  function tuningField(key, label, value, attrs, disabled) {
    return '<label class="ra-tuning-field"><span>' + esc(label) + '</span><input class="input" id="rt-' + esc(key) +
      '" data-rt-key="' + esc(key) + '" value="' + esc(value) + '" ' + attrs + (disabled ? ' disabled' : '') + ' /></label>';
  }
  function tuningPanel() {
    const s = E.state, info = s.recallTuning || {}, t = Object.assign({}, DEFAULT_TUNING, info.tuning || {});
    const canEdit = s.apiMode !== "live" ? !!E.canWrite() : !!info.can_edit;
    const disabled = !canEdit || !!s.recallTuningSaving;
    const cats = Array.isArray(t.context_categories) ? t.context_categories : DEFAULT_TUNING.context_categories;
    const maxCapLabel = n(t.context_max_per_session) === 0 ? '不限' : n(t.context_max_per_session) + '次';
    const summaryText = 'L0常驻≤' + n(t.l0_pinned_limit) + '条 · 每次思考触发:' + (t.context_trigger_enabled ? '开' : '关') +
      '(冷却' + n(t.context_cooldown_seconds) + 's/上限' + maxCapLabel + ') · 提问' +
      Number(t.prompt_min_similarity).toFixed(2) + ' / 思考' + Number(t.context_min_similarity).toFixed(2);
    return '<details class="ra-panel ra-tuning-panel" id="ra-tuning-panel"' + (s.recallTuningOpen ? ' open' : '') + '>' +
      '<summary class="ra-tuning-summary"><span><strong>三层披露与召回系数动态调参</strong><small>' + esc(summaryText) + '</small></span>' +
      '<span class="badge">策略 v' + esc(info.policy_version || 1) + '</span></summary>' +
      '<div class="ra-tuning-body"><p class="muted" style="font-size:12.5px;margin-bottom:10px">调整后即时写入全局策略：L0 仅常驻置顶铁律；L1 含首次提问与每次新思考零 token 混合检索；L2 按需展开。桌面客户端随心跳自动同步冷却、上限与开关。</p>' +
      '<div class="ra-tuning-grid">' +
      '<section class="ra-tuning-group"><h3>L0 常驻铁律（置顶）</h3>' +
      '<label class="ra-tuning-chk"><input type="checkbox" id="rt-l0_pinned_enabled"' + (t.l0_pinned_enabled ? ' checked' : '') + (disabled ? ' disabled' : '') + '/> 开启 L0 置顶铁律常驻</label>' +
      tuningField("l0_pinned_limit", "常驻条数上限", t.l0_pinned_limit, 'type="number" min="0" max="20" step="1"', disabled) +
      tuningField("l0_pinned_max_chars", "常驻字符上限", t.l0_pinned_max_chars, 'type="number" min="0" max="2000" step="50"', disabled) +
      '</section>' +
      '<section class="ra-tuning-group"><h3>L1 每次思考/上下文触发 (context-trigger)</h3>' +
      '<label class="ra-tuning-chk"><input type="checkbox" id="rt-context_trigger_enabled"' + (t.context_trigger_enabled ? ' checked' : '') + (disabled ? ' disabled' : '') + '/> 每次新思考自动零 token 召回</label>' +
      '<div class="ra-tuning-cats"><small>监听领域：</small>' + TUNING_CATEGORIES.map(c =>
        '<label><input type="checkbox" class="rt-context-cat" value="' + esc(c) + '"' + (cats.includes(c) ? ' checked' : '') + (disabled ? ' disabled' : '') + '/> ' + esc(c) + '</label>'
      ).join("") + '</div>' +
      '<div class="ra-tuning-pair">' +
      tuningField("context_min_similarity", "向量门槛", t.context_min_similarity, 'type="number" min="0.20" max="0.95" step="0.01"', disabled) +
      tuningField("context_min_keyword_score", "词匹配门槛", t.context_min_keyword_score, 'type="number" min="0.10" max="1.00" step="0.01"', disabled) +
      tuningField("context_min_keyword_matches", "最少命中词数", t.context_min_keyword_matches, 'type="number" min="1" max="10" step="1"', disabled) +
      tuningField("context_relative_floor", "Top1 保底分", t.context_relative_floor, 'type="number" min="0.20" max="0.95" step="0.01"', disabled) +
      tuningField("context_relative_margin", "领先差值", t.context_relative_margin, 'type="number" min="0.00" max="0.30" step="0.01"', disabled) +
      tuningField("context_limit", "单次条数", t.context_limit, 'type="number" min="1" max="10" step="1"', disabled) +
      tuningField("context_cooldown_seconds", "冷却间隔(秒)", t.context_cooldown_seconds, 'type="number" min="0" max="3600" step="10"', disabled) +
      tuningField("context_max_per_session", "单会话上限(0不限)", t.context_max_per_session, 'type="number" min="0" max="200" step="1"', disabled) +
      '</div></section>' +
      '<section class="ra-tuning-group"><h3>L1 提问线索 &amp; AI 主动查询</h3><div class="ra-tuning-pair">' +
      tuningField("prompt_min_similarity", "提问向量门槛", t.prompt_min_similarity, 'type="number" min="0.20" max="0.95" step="0.01"', disabled) +
      tuningField("prompt_min_keyword_score", "提问词门槛", t.prompt_min_keyword_score, 'type="number" min="0.10" max="1.00" step="0.01"', disabled) +
      tuningField("prompt_min_keyword_matches", "提问命中词数", t.prompt_min_keyword_matches, 'type="number" min="1" max="10" step="1"', disabled) +
      tuningField("prompt_relative_floor", "提问 Top1 保底", t.prompt_relative_floor, 'type="number" min="0.20" max="0.95" step="0.01"', disabled) +
      tuningField("prompt_relative_margin", "提问领先差值", t.prompt_relative_margin, 'type="number" min="0.00" max="0.30" step="0.01"', disabled) +
      tuningField("prompt_limit", "提问单次条数", t.prompt_limit, 'type="number" min="1" max="10" step="1"', disabled) +
      tuningField("mcp_min_similarity", "主动向量门槛", t.mcp_min_similarity, 'type="number" min="0.20" max="0.95" step="0.01"', disabled) +
      tuningField("mcp_min_keyword_score", "主动词门槛", t.mcp_min_keyword_score, 'type="number" min="0.10" max="1.00" step="0.01"', disabled) +
      tuningField("mcp_limit", "主动单次条数", t.mcp_limit, 'type="number" min="1" max="10" step="1"', disabled) +
      '</div></section></div>' +
      '<div class="ra-tuning-actions">' +
      (canEdit
        ? '<button type="button" class="btn btn-sm btn-primary" data-act="recall-tuning-save"' + (s.recallTuningSaving ? ' disabled' : '') + '>' + (s.recallTuningSaving ? '保存中…' : '保存并立即生效') + '</button>' +
          '<button type="button" class="btn btn-sm" data-act="recall-tuning-reset"' + (s.recallTuningSaving ? ' disabled' : '') + '>恢复推荐默认</button>'
        : '<small class="muted">当前为非管理员只读视角，仅管理员可修改召回系数。</small>') +
      '</div></div></details>';
  }
  E.views["recall-analytics"] = function () {
    const s = E.state, demo = s.apiMode !== "live" && !E.isProduction();
    if (s.recallStageDrawer?.open) return '<div class="stage-scroll"><div class="ra-page ra-stage-view" id="ra-stage-view">' +
      E.renderRecallStageDrawer(s.recallStageDrawer) + '</div></div>';
    const data = (demo ? E.demoRecallAnalytics() : s.liveRecallAnalytics) || {};
    return '<div class="stage-scroll"><div class="ra-page"><header class="ra-title"><h1>召回实效</h1>' + (demo ? '<span class="badge">沙盒演示数据</span>' : "") +
      '</header>' + filters(data) + tuningPanel() + (s.recallLoading ? '<p role="status">正在读取召回统计…</p>' : "") +
      (data.funnel ? funnel(data.funnel,data.verification_sources || {}) + kpis(data.funnel) +
        '<div class="ra-grid"><div class="ra-wide">' + trend(data.daily_trend || [],data.days) + '</div>' +
        breakdown(data,"client","按 AI 客户端",clients,false) + breakdown(data,"channel","按触发通道",channels,false) +
        breakdown(data,"project","按项目",{__empty__:"未关联项目"},true) + breakdown(data,"category","按经验类别",{},true) + '</div>' +
        leaderboard(data.leaderboards || {}) + traces(data.traces || {}) : empty("暂未取得召回统计。可点击刷新重新读取。")) + '</div></div>';
  };
  function evidence(v) {
    if (v == null || v === "") return "暂无";
    return esc(typeof v === "object" ? JSON.stringify(v,null,2) : v);
  }
  function drawerStep(title, body, step) {
    return '<section class="ra-chain-step"><h3><span>' + step + '</span>' + title + '</h3>' + body + '</section>';
  }
  function stageContext(st, data) {
    const s = E.state, f = s.recallFilters || {};
    const active = v => v && v !== "all";
    const parts = [
      String(f.days || "30") === "0" ? "全部时间" : (f.days || "30") + "天",
      (data.scope || s.recallScope) === "library" ? "本库经验被召回" : "我的 AI 召回实效",
      active(f.client) ? labelOf(clients,f.client) : "",
      active(f.channel) ? labelOf(channels,f.channel) : "",
      active(f.project) ? "项目：" + labelOf({__empty__:"未关联项目"},f.project) : "",
      active(f.category) ? "类别：" + f.category : "",
      f.noteId ? "经验：" + f.noteId : "",
      f.q && !st.searchEdited ? "搜索：" + f.q : ""
    ];
    return parts.filter(Boolean).join(" · ");
  }
  function stagePreview(r) {
    const solution = String(r.solution || "").trim(), reusable = String(r.reusable_experience || "").trim();
    const text = [solution && "解决办法：" + solution, reusable && reusable !== solution && "可复用经验：" + reusable].filter(Boolean).join("\n");
    if (!text) return '<div class="ra-stage-preview"><small>召回内容预览</small><p class="muted">暂无关联经验正文。</p></div>';
    const chars = Array.from(text);
    return '<div class="ra-stage-preview"><small>召回内容预览</small><p>' + esc(chars.slice(0,180).join("") + (chars.length > 180 ? "…" : "")) +
      '</p>' + (chars.length > 180 ? '<details><summary>展开完整关联经验正文</summary><p>' + esc(text) + '</p></details>' : "") + '</div>';
  }
  const drillHeaders = ["时间与来源","项目与会话","召回经验与内容预览","五步状态","核验依据与说明","操作与校准"];
  function stageRow(r) {
    const l = E.deliveryLabels(r);
    const fields = [
      '<div class="ra-drill-time"><strong>' + esc(time(r.created_at)) + '</strong><small>北京时间</small></div>' +
        '<div>' + esc(labelOf(clients,r.resolved_client || r.agent_client)) +
        (r.client_inferred ? ' <span class="badge">按会话归档识别</span>' : "") + '</div><small>' +
        esc(r.model || "未记录模型") + '</small><small>' + esc(labelOf(channels,r.channel)) + '</small>',
      '<strong>' + esc(r.project || "未关联项目") + '</strong><small class="ra-session-id">' + esc(r.session_id || "无会话编号") + '</small>',
      '<div class="ra-drill-heading"><strong>' + esc(r.problem || r.note_id || "经验已不可用") + '</strong><span class="badge">' +
        esc(r.category || "未分类") + '</span></div><small>' + esc(E.formatMatchMeta(r)) + '</small>' + stagePreview(r),
      statusSteps(r) + '<small>' + esc(labelOf(states,r.delivery_state)) + '</small>',
      '<div class="ra-stage-basis">' + (r.verification_source ? '<strong>' + esc(labelOf(sources,r.verification_source)) + '</strong>' : "") +
        '<p>' + esc(l.reason) + '</p>' + (r.review_model ? '<small>' + esc(r.review_model) + '</small>' : "") +
        '<small>' + esc(l.adopted) + ' · ' + esc(l.result) + '</small></div>' +
        (r.note ? '<div class="ra-stage-note"><strong>反馈 / 智能体回报说明</strong><p>' + esc(r.note) + '</p></div>' : ""),
      '<div class="ra-stage-actions"><button type="button" class="btn btn-sm btn-primary" data-act="open-recall-chain" data-id="' +
        esc(r.id) + '" data-from-stage="1">查看五步全链路 →</button>' + E.renderHistoryRecallActions(r,"recall-stage-note") + '</div>'
    ];
    return '<tr>' + fields.map((cell,i) => '<td data-label="' + drillHeaders[i] + '"><div class="ra-drill-cell">' + cell + '</div></td>').join("") + '</tr>';
  }
  function stageTabs(st, overview) {
    const f = overview.funnel || {};
    const counts = stageKeys.map(k => n(f[k]));
    const foot = [
      ["offered_only","仅命中",n(f.offered_only_total)],
      ["unknown","待核实",n(f.unknown_total)],
      ["unused","未用·不适用",n(f.not_used_total)+n(f.inapplicable_total)],
      ["legacy_unverified","历史未回执",n(f.legacy_unverified_total),"（单列）"]
    ];
    const verification = overview.verification_sources || {};
    const selected = key => !st.source && st.stage === key;
    const chip = (key,title,count,suffix = "",source = "") =>
      '<button type="button" class="ra-chip-btn" data-act="open-recall-stage" data-stage="' + key +
      '" data-title="' + esc(title) + '"' + (source ? ' data-source="' + esc(source) + '"' : "") +
      ' aria-pressed="' + (source ? st.source === source : selected(key)) + '"><span>' +
      esc(title) + '</span> <strong>' + count + '</strong>' + suffix + '</button>';
    return '<nav class="ra-stage-tabs" aria-label="切换召回阶段"><ol class="ra-stages ra-stages-compact">' +
      stageNames.map((name,i) => {
        const key = stageKeys[i].replace("_total",""), active = selected(key);
        return '<li><button type="button" class="ra-stage-btn" data-act="open-recall-stage" data-stage="' + key +
          '" data-title="' + esc(name) + '" aria-pressed="' + active + '"><span class="ra-stage-label">' +
          (i+1) + '. ' + name + '</span><strong>' + counts[i] + '</strong><span class="ra-track"><i style="width:' +
          (counts[0] ? Math.min(100,counts[i]*100/counts[0]) : 0) + '%"></i></span><small>' +
          (i ? '较上一步 ' + pct(counts[i],counts[i-1]) : '有回执机制的检索记录') +
          '</small><span class="ra-detail-cue">' + (active ? '当前查看' : '切换查看 →') + '</span></button></li>';
      }).join("") + '</ol><div class="ra-stage-foot-row"><div class="ra-foot">' +
      foot.map(([key,title,count,suffix]) => chip(key,title,count,suffix)).join("") +
      '</div><details class="ra-stage-sources"' + (st.source ? ' open' : "") + '><summary>核验来源</summary><div class="ra-foot">' +
      Object.entries(sources).map(([k,t]) => chip("delivered",t,n(verification[k]),"",k)).join("") +
      '</div></details></div></nav>';
  }
  function stagePills(st, data, key, labels, title) {
    const rows = [...(data["by_" + key] || [])];
    const selected = st[key];
    if (selected && !rows.some(r => r.key === selected)) rows.push({key:selected});
    if (!rows.length) return "";
    const count = r => st.stage === "unused" ? n(r.not_used_total) + n(r.inapplicable_total) :
      n(r[st.stage + "_total"]);
    return '<div class="ra-stage-pills" role="group" aria-label="' + title + '"><small>' + title + '</small>' +
      rows.map(r => '<button type="button" class="ra-chip-btn" data-act="recall-stage-subfilter" data-key="' +
        key + '" data-value="' + esc(r.key) + '" aria-pressed="' + (selected === r.key) + '">' +
        esc(Object.hasOwn(labels,r.key) ? labels[r.key] : r.label || r.key || "未记录") + ' ' + count(r) + '</button>').join("") + '</div>';
  }
  E.renderRecallStageDrawer = function (st) {
    const s = E.state, demo = s.apiMode !== "live" && !E.isProduction();
    const overview = (demo ? E.demoRecallAnalytics() : s.liveRecallAnalytics) || {};
    const data = st.data || {}, page = data.traces || {}, rows = page.items || [], f = overview.funnel || {};
    const title = st.title || labelOf(verdicts,st.stage);
    const overviewCount = st.source ? n(overview.verification_sources?.[st.source]) :
      st.stage === "unused" ? n(f.not_used_total) + n(f.inapplicable_total) : n(f[st.stage + "_total"]);
    const total = page.total_matching == null ? overviewCount : n(page.total_matching);
    const retry = '<button type="button" class="btn btn-sm" data-act="recall-stage-retry">重新读取</button>';
    return '<header class="ra-stage-topbar"' + (st.loading ? ' aria-busy="true"' : "") + '><div class="ra-stage-topbar-row"><div class="ra-stage-header-main">' +
      '<button type="button" class="btn btn-sm" data-act="close-recall-stage">← 返回召回实效总览</button>' +
      '<div class="ra-stage-summary-head"><h1>' + esc(title) + '</h1><strong>共 ' + total + ' 条</strong>' +
      (st.source ? '<span class="badge badge-brand">' + esc(labelOf(sources,st.source)) + '</span>' : "") +
      (demo ? '<span class="badge">沙盒演示数据</span>' : "") + '</div><div class="ra-stage-meta"><p>' +
      esc(sourceExplanations[st.source] || stageExplanations[st.stage] || "查看当前筛选范围内的召回明细。") +
      '</p><small>' + esc(stageContext(st,st.data || overview)) + '</small></div></div>' +
      '<button type="button" class="btn btn-sm" data-act="recall-apply-stage-filter">同步到主页面明细表 ↓</button></div>' +
      stageTabs(st,overview) + '</header>' +
      '<section class="ra-drill-toolbar" aria-label="阶段内筛选">' + stagePills(st, data,"client",clients,"AI 客户端") +
      stagePills(st, data,"channel",channels,"触发通道") +
      '<label for="recall-stage-q">阶段内搜索<input type="search" id="recall-stage-q" autocomplete="off" value="' + esc(st.q || "") +
      '" placeholder="搜索经验、项目或说明…"></label>' +
      (st.client || st.channel || st.q || st.searchEdited ? '<button type="button" class="ra-chip-btn" data-act="recall-stage-subfilter" data-key="reset" data-value="">重置阶段内筛选</button>' : "") + '</section>' +
      (st.loading ? '<p role="status">正在读取该阶段详细数据…</p>' : "") +
      (st.error ? '<p role="alert">' + esc(st.error) + '</p>' + retry : !st.loading && !st.data ?
        '<p role="alert">暂未取得该阶段详细数据。</p>' + retry : "") +
      '<section class="ra-drill-list"><table class="ra-drill-table"><thead><tr>' +
      drillHeaders.map(t => '<th scope="col">' + t + '</th>').join("") + '</tr></thead><tbody>' + rows.map(stageRow).join("") +
      '</tbody></table>' + (!rows.length && st.data && !st.loading ? empty("该阶段暂无符合条件的记录。") : "") +
      (page.next_before_id != null ? '<button type="button" class="btn" data-act="recall-stage-more" data-before="' +
        esc(page.next_before_id) + '"' + (st.loading ? ' disabled' : "") + '>加载更早记录</button>' : "") + '</section>';
  };
  E.renderRecallChainDrawer = function (chain, loading, opts) {
    const st = opts?.fromStage && E.state.recallStageDrawer?.open ? E.state.recallStageDrawer : null;
    const start = '<div class="ra-chain-modal">' +
      (!E.isProduction() ? '<div class="banner banner-warn" role="status">离线演示：内容为示例，不代表现网数据。</div>' : "") +
      (st ? '<div class="ra-chain-origin">来自「' + esc(st.title || labelOf(verdicts,st.stage)) +
      '」详细数据 · 关闭弹窗即返回原列表</div>' : "");
    if (loading) return start + '<p role="status">正在读取五步全链路…</p></div>';
    if (!chain || !chain.impression) return start + empty("无法读取该条召回记录。") + '</div>';
    const i = chain.impression, x = chain.experience || {}, receipt = chain.receipt || {}, d = chain.dialogue || {};
    const r = Object.assign({},i,chain.outcome), l = E.deliveryLabels(r);
    const lines = new Set(d.evidence_lines || r.evidence_lines || []);
    const dialogue = !d.permitted ? empty("当前视角没有读取这段历史对话的权限。") :
      (d.messages || []).map(m => '<article class="ra-message' + (lines.has(m.line) ? " ra-evidence" : "") + '"><strong>' +
        esc(labelOf({user:"用户",assistant:"AI 回复",tool:"工具"},m.role)) + '</strong><small>第 ' + esc(m.line) + ' 行' +
        (lines.has(m.line) ? " · 核验依据" : "") + '</small><p>' + esc(m.text) + '</p></article>').join("") || empty("当前没有可读取的对话摘录。");
    const history = d.permitted && i.session_id ? '<button class="ra-link" data-act="open-delivery-session" data-history-owner="' + esc(i.recipient_id || "") + '" data-session="' + esc(i.session_id) +
      '" data-project="' + esc(i.project) + '" data-impression-id="' + esc(i.id) + '">去历史会话看完整上下文 →</button>' : "";
    return start + '<div class="ra-chain-grid"><div class="ra-chain-col ra-chain-col-left">' +
      drawerStep("触发与匹配",'<p>' + clientInfo(i) + ' · ' + esc(i.model || "未记录模型") + ' · ' + esc(labelOf(channels,i.channel)) +
        '</p><p>' + esc(i.project || "未关联项目") + ' · ' + esc(i.session_id || "无会话编号") + '</p><p>' + esc(time(i.created_at)) + ' · ' + esc(E.formatMatchMeta(i)) + '</p>',1) +
      drawerStep("注入的完整经验正文",'<p class="muted">这里展示关联经验的当前正文。召回时的原文快照未保存。</p><strong>' + esc(x.problem || i.problem || "经验正文不可用") + '</strong>' +
        (receipt.delivery_state !== "delivered" ? '<p>送达尚未确认</p>' : "") +
        [["解决办法",x.solution],["可复用经验",x.reusable_experience]].filter(([,v]) => v).map(([k,v]) => '<h4>' + k + '</h4><p>' + esc(v) + '</p>').join(""),2) +
      drawerStep("送达回执与耗时",'<p>' + esc(labelOf(states,receipt.delivery_state)) + ' · ' + esc(time(receipt.delivered_at)) + '</p><p>耗时 ' +
        (receipt.latency_ms == null ? "—" : esc(receipt.latency_ms) + " ms") + '</p><p>回执编号 ' + esc(receipt.delivery_id || "—") +
        '</p><pre>' + evidence(receipt.delivery_evidence) + '</pre>',3) +
      drawerStep("实效判定与原地人工校准",statusSteps(r) + '<p>' + esc(l.adopted) + ' · ' + esc(l.result) + '</p><p>' +
        esc(l.reason) + (r.review_model ? ' · ' + esc(r.review_model) : "") + '</p><p>' + esc(r.note) +
        '</p>' + E.renderHistoryRecallActions(r,"recall-chain-note"),5) + '</div><div class="ra-chain-col ra-chain-col-right">' +
      drawerStep("当轮对话现场摘录",dialogue + history,4) + '</div></div></div>';
  };
})(typeof window === "undefined" ? globalThis : window);
