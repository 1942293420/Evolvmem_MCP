/* Recall delivery, attribution, and evidence share the same filtered cohort. */
(function (root) {
  "use strict";
  const E = root.EvolvMemV2, esc = E.esc;
  const clients = { antigravity: "Antigravity (反重力)", codex: "Codex", dsh: "DSH", unknown: "未记录" };
  const channels = { "session-start": "会话启动", "prompt-submit": "提问自动召回", "instant-trigger": "报错即时避坑", mcp: "AI 主动查询" };
  const verdicts = { helpful: "真正帮到", failed: "用后失败", adopted: "已采纳", not_used: "未使用", inapplicable: "不适用", unknown: "待核实", offered_only: "仅检索命中" };
  const sources = { owner_manual_feedback: "人工校准", agent_explicit_report: "智能体回报", archive_rule: "归档规则", llm_semantic_review: "AI 语义复核", pending_unknown: "待核实" };
  const states = { delivered: "已确认送达", offered: "仅检索命中", legacy_unverified: "历史未回执" };
  const stageNames = ["检索命中", "确认送达AI", "已完成归因核验", "AI实际采纳", "实测真正帮到"];
  const stageKeys = ["recalled_total", "delivered_total", "evaluated_total", "adopted_total", "helpful_total"];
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
      optionGroup("project","项目",o.projects || [],{__empty__:"未关联项目"},f.project) +
      optionGroup("category","经验类别",o.categories || [],{},f.category) +
      optionGroup("verdict","实效判定",Object.keys(verdicts),verdicts,f.verdict) +
      '<label>搜索<input type="search" id="recall-f-q" value="' + esc(f.q) + '" placeholder="搜索经验或会话"></label></div>' +
      (f.noteId ? '<small>经验筛选 · ' + esc(f.noteId) + ' ' + filterButton("noteId","","清除") + '</small>' : "") + '</div>';
  }
  function funnel(f, verification) {
    const counts = stageKeys.map(k => n(f[k]));
    return '<section class="ra-panel ra-funnel"><h2>全链路转化漏斗</h2><ol class="ra-stages">' + stageNames.map((name,i) =>
      '<li><span>' + (i+1) + '. ' + name + '</span><strong>' + counts[i] + '</strong><div class="ra-track"><i style="width:' +
      (counts[0] ? Math.min(100,counts[i]*100/counts[0]) : 0) + '%"></i></div><small>' +
      (i ? '较上一步 ' + pct(counts[i],counts[i-1]) : '有回执机制的检索记录') + '</small></li>').join("") +
      '</ol><div class="ra-foot"><span>仅命中 ' + n(f.offered_only_total) + '</span><span>待核实 ' + n(f.unknown_total) +
      '</span><span>未用·不适用 ' + (n(f.not_used_total)+n(f.inapplicable_total)) + '</span><span>历史未回执 ' +
      n(f.legacy_unverified_total) + '（单列）</span></div><details><summary>核验来源</summary><div class="ra-foot">' +
      Object.entries(sources).map(([k,t]) => '<span>' + t + ' ' + n(verification[k]) + '</span>').join("") + '</div></details></section>';
  }
  function kpis(f) {
    const d = n(f.delivered_total), a = n(f.adopted_total), h = n(f.helpful_total);
    const stats = [
      ["真帮到率",h,d,"帮到 / 送达"], ["AI 实际采纳率",a,d,"采纳 / 送达"],
      ["送达确认率",d,n(f.recalled_total),"送达 / 检索"], ["归因核验覆盖率",n(f.evaluated_total),d,"核验 / 送达"],
      ["无效曝光/噪音率",n(f.not_used_total)+n(f.inapplicable_total),d,"未用及不适用 / 送达"]
    ];
    return '<div class="ra-kpis">' + stats.map(([t,num,den,caption]) => '<article><h3>' + t + '</h3><strong>' + pct(num,den) +
      '</strong><span>' + num + ' / ' + den + ' · ' + caption + '</span></article>').join("") + '<article><h3>覆盖广度</h3><strong>' +
      n(f.distinct_sessions) + '<small> 会话</small></strong><span>' + n(f.distinct_notes) + ' 条不同经验</span></article></div>';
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
    const yes = [true,delivered,evaluated,used,used && r.outcome === "success"];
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
    return '<section class="ra-panel ra-traces"><header><h2>单次召回全链路明细</h2><small>共 ' + n(page.total_matching) + ' 条</small></header>' +
      (rows.length ? '<table><thead><tr>' + traceHeaders.map(t => '<th>' + t + '</th>').join("") + '</tr></thead><tbody>' + rows.map(cells).join("") +
        '</tbody></table>' : empty("当前条件下没有召回记录。可扩大时间范围或重置筛选。")) +
      (page.next_before_id ? '<button class="btn" data-act="recall-more" data-before="' + esc(page.next_before_id) + '">加载更早记录</button>' : "") + '</section>';
  }
  E.views["recall-analytics"] = function () {
    const s = E.state, demo = s.apiMode !== "live" && !E.isProduction();
    const data = (demo ? E.demoRecallAnalytics() : s.liveRecallAnalytics) || {};
    return '<div class="stage-scroll"><div class="ra-page"><header class="ra-title"><h1>召回实效</h1>' + (demo ? '<span class="badge">沙盒演示数据</span>' : "") +
      '</header>' + filters(data) + (s.recallLoading ? '<p role="status">正在读取召回统计…</p>' : "") +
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
  E.renderRecallChainDrawer = function (chain, loading) {
    if (loading) return '<p role="status">正在读取五步全链路…</p>';
    if (!chain || !chain.impression) return empty("无法读取该条召回记录。");
    const i = chain.impression, x = chain.experience || {}, receipt = chain.receipt || {}, d = chain.dialogue || {};
    const r = Object.assign({},i,chain.outcome), l = E.deliveryLabels(r);
    const lines = new Set(d.evidence_lines || r.evidence_lines || []);
    const dialogue = !d.permitted ? empty("当前视角没有读取这段历史对话的权限。") :
      (d.messages || []).map(m => '<article class="ra-message' + (lines.has(m.line) ? " ra-evidence" : "") + '"><strong>' +
        esc(labelOf({user:"用户",assistant:"AI 回复",tool:"工具"},m.role)) + '</strong><small>第 ' + esc(m.line) + ' 行' +
        (lines.has(m.line) ? " · 核验依据" : "") + '</small><p>' + esc(m.text) + '</p></article>').join("") || empty("当前没有可读取的对话摘录。");
    const history = d.permitted && i.session_id ? '<button class="ra-link" data-act="open-delivery-session" data-history-owner="' + esc(i.recipient_id || "") + '" data-session="' + esc(i.session_id) +
      '" data-project="' + esc(i.project) + '" data-impression-id="' + esc(i.id) + '">去历史会话看完整上下文 →</button>' : "";
    return '<div class="ra-chain">' +
      drawerStep("触发与匹配",'<p>' + clientInfo(i) + ' · ' + esc(i.model || "未记录模型") + ' · ' + esc(labelOf(channels,i.channel)) +
        '</p><p>' + esc(i.project || "未关联项目") + ' · ' + esc(i.session_id || "无会话编号") + '</p><p>' + esc(time(i.created_at)) + ' · ' + esc(E.formatMatchMeta(i)) + '</p>',1) +
      drawerStep("注入的完整经验正文",'<p class="muted">这里展示关联经验的当前正文。召回时的原文快照未保存。</p><strong>' + esc(x.problem || i.problem || "经验正文不可用") + '</strong>' +
        (receipt.delivery_state !== "delivered" ? '<p>送达尚未确认</p>' : "") +
        [["解决办法",x.solution],["可复用经验",x.reusable_experience]].filter(([,v]) => v).map(([k,v]) => '<h4>' + k + '</h4><p>' + esc(v) + '</p>').join(""),2) +
      drawerStep("送达回执与耗时",'<p>' + esc(labelOf(states,receipt.delivery_state)) + ' · ' + esc(time(receipt.delivered_at)) + '</p><p>耗时 ' +
        (receipt.latency_ms == null ? "—" : esc(receipt.latency_ms) + " ms") + '</p><p>回执编号 ' + esc(receipt.delivery_id || "—") +
        '</p><pre>' + evidence(receipt.delivery_evidence) + '</pre>',3) +
      drawerStep("当轮对话现场摘录",dialogue + history,4) +
      drawerStep("实效判定与原地人工校准",statusSteps(r) + '<p>' + esc(l.adopted) + ' · ' + esc(l.result) + '</p><p>' +
        esc(l.reason) + (r.review_model ? ' · ' + esc(r.review_model) : "") + '</p><p>' + esc(r.note) +
        '</p>' + E.renderHistoryRecallActions(r,"recall-chain-note"),5) + '</div>';
  };
})(typeof window === "undefined" ? globalThis : window);
