/* Production views use API facts; file previews retain explicitly labelled demo views. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  const preview = { overview: E.views.overview, evolution: E.views.evolution, skills: E.views.skills, control: E.views.control };
  function value(v, unit) { return v == null ? "待加载" : esc(v) + (unit || ""); }
  function kpi(title, v, badge, sub, isLibraryName) {
    return '<div class="kpi-card"><div class="kpi-label"><span>' + esc(title) + '</span>' +
      (badge ? '<span class="badge">' + esc(badge) + '</span>' : '') +
      '</div><div class="kpi-value' + (isLibraryName ? ' overview-library-value' : '') + '">' + v + '</div>' +
      (sub ? '<div class="kpi-sub">' + esc(sub) + '</div>' : '') + '</div>';
  }

  function catDotClass(cat) {
    if (cat === "系统环境经验") return "cat-dot-sys";
    if (cat === "业务经验") return "cat-dot-biz";
    if (cat === "前端经验") return "cat-dot-fe";
    if (cat === "数据经验") return "cat-dot-data";
    return "cat-dot-sys";
  }

  function personalHabits(data, own) {
    if (!data) return '<section class="panel" role="status"><p>个人习惯数据尚未读到。</p><button class="btn" data-act="reload-habits">重新读取</button></section>';
    function evidenceList(items) {
      return (items || []).map(function (e) {
        return '<li><q>' + esc(e.quote) + '</q><br><small class="muted">会话 ' +
          esc(e.session_id) + ' · ' + esc(e.source) + ' 第 ' + esc(e.event) + ' 条</small></li>';
      }).join("");
    }
    function candidate(item, pending) {
      const examples = evidenceList(item.evidence);
      const field = "habit-reason-" + esc(item.uid);
      const disabled = E.state.habitDecisionUid ? " disabled" : "";
      return '<article class="habit-item"><h3>' + esc(item.rule) + '</h3><p class="muted" style="font-size:12.6px">' + esc(item.project) +
        ' · ' + esc(item.count) + ' 个独立会话</p><details><summary>查看用户纠正的原话</summary><ol>' + examples +
        '</ol></details>' + (pending ? '<label for="' + field + '">审核理由（选填）</label><input id="' + field + '" maxlength="1000">' +
        '<div class="history-actions"><button class="btn btn-primary btn-sm" data-act="review-habit-accept" data-id="' + esc(item.uid) + '"' + disabled +
        '>确认并生效</button><button class="btn btn-sm" data-act="review-habit-reject" data-id="' + esc(item.uid) + '"' + disabled + '>驳回候选</button></div>' :
        (item.note ? '<p class="secondary" style="font-size:13px">我的审核理由 · ' + esc(item.note) + '</p>' : "")) + '</article>';
    }
    let html = "";
    if (own) {
      html += '<section class="panel"><div class="panel-head"><h2>待我确认 (' + esc(data.pending.length) + ')</h2><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><span class="badge">单次纠偏观察 ' + esc(data.single_rules) + ' 条</span><button type="button" class="btn btn-primary btn-sm" data-act="create-explicit-habit">明确指定个人习惯</button></div></div>' +
        (data.pending.length ? data.pending.map(function (h) { return candidate(h, true); }).join("") : '<p class="muted">目前没有待确认的习惯。</p>') + '</section>';
    }
    const origins = { explicit: "用户明确指定", confirmed_inference: "重复纠偏后由本人确认", historical: "历史习惯" };
    html += '<section class="panel"><h2>已生效的个人习惯 (' + esc(data.active.length) + ')</h2>' + (data.active.length ? data.active.map(function (h) {
      return '<article class="habit-item"><h3>' + esc(h.rule) + '</h3><p class="muted" style="font-size:12.6px">' + esc(origins[h.origin] || "历史习惯") + ' · ' +
        esc(h.project || "个人通用") + '</p><details><summary>查看经验原文</summary><p>问题 · ' + esc(h.problem) +
        '</p><p>做法 · ' + esc(h.solution) + '</p><p>可复用经验 · ' + esc(h.rule) + '</p></details>' +
        (own && h.evidence?.length ? '<details><summary>查看形成这条习惯的原话</summary><ol>' + evidenceList(h.evidence) + '</ol></details>' : "") + '</article>';
    }).join("") : '<p class="muted">目前没有已生效的个人习惯。</p>') + '</section>';
    if (own && data.rejected?.length) {
      html += '<section class="panel"><details><summary>已驳回的候选（' +
        esc(data.rejected.length) + '）</summary>' + data.rejected.map(function (h) { return candidate(h, false); }).join("") + '</details></section>';
    }
    return html;
  }

  E.views.overview = function () {
    if (!E.isProduction()) return preview.overview();
    const s = E.state, m = s.liveMetrics || {};
    const total = m.pending_live == null || m.pending_backfill == null ? null : m.pending_live + m.pending_backfill;
    const flow = [
      ["原文采集与上传", "多端会话原文归档", "history"],
      ["原文检索与阅读", "文件夹、关键词与日期筛选", "history"],
      ["提炼与门禁", "实时与历史回填双轨处理", "pipelines"],
      ["人工审阅", "核对建议与原文后入库", "review-inbox"],
      ["正式经验", "四分类经验与可逆休眠", "experiences"],
      ["按需检索", "混合检索与主动交付", "experiences"]
    ];
    const library = (s.availableLibraries || []).find(function (item) { return item.id === s.libraryCtx; });
    return '<div class="page-head"><div class="page-head-left"><h1>记忆与经验总览</h1></div>' +
      '<div class="overview-actions" role="group" aria-label="常用入口">' +
      '<button type="button" class="btn btn-primary btn-sm" data-act="goto-tab" data-route="history">浏览会话历史</button>' +
      '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="experiences">查找经验</button>' +
      (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">处理待审候选</button>' : "") + '</div></div>' +
      '<div class="stage-scroll">' +
      '<div class="kpi-grid overview-kpis">' +
      kpi("有效经验", value(m.active_notes, " 条"), "", "") +
      kpi("待审阅候选", value(total, " 条"), "", "新会话 " + value(m.pending_live, " 条") + " · 回填 " + value(m.pending_backfill, " 条")) +
      kpi("当前知识库", esc(library && (library.display_name || library.id) || "待加载"), E.canWrite() ? "本人" : "只读", "", true) + '</div>' +
      '<div class="overview-workspace"><section class="panel"><div class="panel-head"><h2>系统工作流程</h2></div>' +
      '<div class="overview-flow" aria-label="原文到经验的工作流程">' + flow.map(function (step, i) {
        return '<button type="button" class="stage-flow-row" data-act="goto-tab" data-route="' + step[2] + '"><span><span class="flow-step-num">0' + (i + 1) + '</span><br><b>' + step[0] + '</b><br><span class="muted" style="font-size:12.4px">' + step[1] + '</span></span></button>';
      }).join("") + '</div></section>' +
      '<section class="panel"><div class="panel-head"><h2>最近经验变更</h2><button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">审阅箱</button></div>' +
      (s.changesStream.length ? '<div class="table-wrap"><table><thead><tr><th>时间</th><th>操作</th><th>来源</th></tr></thead><tbody>' + s.changesStream.map(function (x) {
        return '<tr><td class="mono">' + esc(x.ts) + '</td><td>' + esc(x.action) + '</td><td>' + esc(x.actor) + '</td></tr>';
      }).join("") + '</tbody></table></div>' : '<p class="muted">当前暂无变更记录。</p>') + '</section></div>' +
      '<details class="panel overview-help" aria-label="会话阅读与文件夹管理说明"><summary>会话阅读与文件夹管理</summary><p>可按文件夹、关键词与北京时间的最近记录日筛选。打开结果后读取完整会话，消息按真实角色展示，系统注入默认折叠。移入回收站会影响整个文件夹，确认页面显示完整影响数量。</p></details>' +
      (E.session ? '<details class="panel overview-help"><summary>登录与知识库访问</summary><p>通过飞书登录总控台，沿用内部账号绑定与权限，打开获授权的知识库。退出或权限失效后隐藏资料；同一用户重新登录后回到当前页面。</p></details>' : "") +
      '</div>';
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
    const start = '<section class="panel" aria-label="按类别自动晋升与回退"><div class="panel-head"><h2>按类别自动晋升与回退</h2>' +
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

  function pitfallLog(data, own) {
    if (!own) return '<section class="panel"><h2>报错避坑记录</h2><p>工具调用记录仅本人可见。</p></section>';
    if (!Array.isArray(data)) return '<section class="panel" role="status"><h2>报错避坑记录</h2><p>尚未读取报错记录。</p><button class="btn" data-act="evo-subtab" data-sub="errsig">重新读取</button></section>';
    const help = '<section class="panel"><div class="panel-head"><h2>报错避坑记录</h2><span class="badge">最近 ' + esc(data.length) + ' 条</span></div>';
    if (!data.length) return help + '<p role="status" class="muted">启用后还没有记录到可识别的工具失败。</p></section>';
    const kinds = { module: "缺少模块", code: "错误代码", mechanism: "错误原因", diagnostic: "诊断信息" };
    const states = { silent: "未发提醒", offered: "已匹配，等待交付回执", delivered: "已交付" };
    return help + E.pitfallBinding.render() + '<div class="table-wrap"><table><thead><tr><th>发生时间</th><th>项目与会话</th><th>报错类型与指纹</th><th>当时的提醒情况</th><th>经验关联</th></tr></thead><tbody>' +
      data.map(function (row) {
        const note = row.note_id ? '<br><button type="button" class="usage-note-link" data-act="open-delivery-note" data-id="' +
          esc(row.note_id) + '">' + esc(row.problem || "查看经验原文") + '</button>' : "";
        return '<tr><td class="mono">' + esc(E.pitfallBinding.time(row.time)) + '</td><td>' +
          esc(row.project || "项目未绑定") + '<br><small class="muted mono">' + esc(row.session) + '</small></td><td>' +
          esc(kinds[row.kind] || "其他") + (row.fingerprint ? '<br><code>' + esc(row.fingerprint) + '</code>' : "") +
          '</td><td>' + esc(states[row.state] || "交付待核实") + note + '</td><td>' + E.pitfallBinding.rowAction(row) + '</td></tr>';
      }).join("") + '</tbody></table></div></section>';
  }

  E.views.evolution = function () {
    if (!E.isProduction()) return preview.evolution();
    const s = E.state, tabs = [["metrics", "进化指标与自动晋升"], ["habits", "个人习惯"], ["handbook", "常驻手册"], ["errsig", "报错避坑"]];
    const head = '<div class="page-head"><div class="page-head-left"><h1>进化工坊</h1>' +
      '<div class="subtabs" role="tablist">' + tabs.map(function (t) {
        return '<button type="button" class="subtab ' + (s.evoSubtab === t[0] ? "active" : "") + '" data-act="evo-subtab" data-sub="' + t[0] + '">' + t[1] + '</button>';
      }).join("") + '</div></div></div>';
    if (s.evoSubtab === "habits") return head + '<div class="stage-scroll">' + personalHabits(s.liveEvolution?.personal_habits, E.canWrite() && s.libraryCtx === s.ownerId) + '</div>';
    if (s.evoSubtab === "handbook") return head + '<div class="stage-scroll">' + E.handbook.render() + '</div>';
    if (s.evoSubtab === "errsig") return head + '<div class="stage-scroll">' + pitfallLog(s.liveEvolution?.pitfall_events, E.canWrite() && s.libraryCtx === s.ownerId) + '</div>';
    return head + '<div class="stage-scroll">' + categoryGates(s.liveEvolution?.category_gates) +
      E.effectMetrics.render() +
      '<div class="grid-2">' +
        '<section class="panel"><div class="panel-head"><h2>经验采用情况</h2><button type="button" class="btn btn-sm" data-act="open-impressions-l3">查看曝光与采用记录</button></div><p class="secondary" style="font-size:13.5px">每次交付单独记录采用情况和效果，点击经验标题可核对原文。</p></section>' +
        '<section class="panel"><div class="panel-head"><h2>休眠池与置信度</h2>' +
          (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="view-dormant">查看休眠经验</button>' : "") +
          '</div><p class="secondary" style="font-size:13.5px">至少有三个会话可计分且稳定度低于 45% 时，仅暂停主动推荐、绝不删除；置顶经验保留推荐。</p></section>' +
      '</div></div>';
  };

  E.views.skills = function () {
    if (!E.isProduction()) return preview.skills();
    const s = E.state;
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
