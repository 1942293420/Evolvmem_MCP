/* EvolvMem Web Console v2 — Views: Overview (Offline), Review Inbox (L1/L2), Experiences & Rollback */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  E.views = E.views || {};
  const esc = E.esc;

  E.catClass = function (cat) {
    if (cat === "系统环境经验") return "sys";
    if (cat === "业务经验") return "biz";
    if (cat === "前端经验") return "fe";
    if (cat === "数据经验") return "data";
    return "sys";
  };

  E.catBadge = function (cat) {
    const cls = E.catClass(cat);
    return `<span class="badge badge-cat-${cls}"><span class="cat-dot cat-dot-${cls}"></span>${esc(cat)}</span>`;
  };

  E.renderExpSubtabs = function (activeSub) {
    const w = E.canWrite();
    const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : w;
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    const title = foreign ? (esc(E.currentLibraryLabel()) + " · 经验库") : "个人经验库";
    const fTotal = E.state.interceptionFunnel && E.state.interceptionFunnel.total_intercepted != null
      ? E.state.interceptionFunnel.total_intercepted
      : E.state.interceptions.length;
    return `
      <div class="page-head">
        <div class="page-head-left">
          <h1>${title}</h1>
          <div class="subtabs" role="tablist">
            <button type="button" class="subtab ${activeSub === "list" ? "active" : ""}" data-act="exp-subtab" data-sub="list">正式经验</button>
            ${canOps ? `<button type="button" class="subtab ${activeSub === "interceptions" ? "active" : ""}" data-act="exp-subtab" data-sub="interceptions">未写入拦截 (${fTotal})</button>` : ""}
            ${canOps ? `<button type="button" class="subtab ${activeSub === "pipelines" ? "active" : ""}" data-act="exp-subtab" data-sub="pipelines">提取流水线</button>` : ""}
            ${w ? `<button type="button" class="subtab ${activeSub === "rollback" ? "active" : ""}" data-act="exp-subtab" data-sub="rollback">按模型回滚</button>` : ""}
          </div>
        </div>
        <div class="topbar-actions">
          <button type="button" class="btn btn-primary" data-act="open-new-exp" ${w ? "" : "disabled"}>+ 手工新增经验</button>
        </div>
      </div>
      ${!w ? `<div class="banner banner-warn">${canOps ? `当前正在只读查看 ${esc(E.currentLibraryLabel())} 的经验库（可筛选全部状态、拦截与提取记录，不可写入）。` : "当前为他人授权只读视角，仅展示生效中（Active）经验。"}</div>` : ""}`;
  };

  E.views.overview = function () {
    const s = E.state;
    const w = E.canWrite();
    const selAgent = s.agents.find(function (a) { return a.agent === s.selectedAgentName; }) || s.agents[0] || { agent: "", title: "尚无可显示的节点", activeProject: "", syncNote: "等待已授权的数据来源返回节点状态。" };
    const m = s.liveMetrics;
    const pendingLive = m ? m.pending_live : s.proposals.filter(function (p) { return p.status === "pending" && p.track === "live"; }).length;
    const pendingBack = m ? m.pending_backfill : s.proposals.filter(function (p) { return p.status === "pending" && p.track === "backfill"; }).length;
    const activeExp = m ? m.active_notes : (739 + s.experiences.filter(function (x) { return x.status === "active"; }).length);
    const activeSkills = s.skills.filter(function (k) { return k.lifecycle === "active"; }).length;
    const leftAgents = s.agents.slice(0, 2);
    const rightAgents = s.agents.slice(2, 4);

    function agentNode(a) {
      const selCls = a.agent === selAgent.agent ? "selected" : "";
      return `<button type="button" class="agent-node ${selCls}" data-act="select-agent" data-name="${esc(a.agent)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px">
          <strong style="font-size:13.5px;display:flex;align-items:center;gap:6px">
            <span class="dot ${a.status === "online" ? "dot-ok" : "dot-warn"}"></span>${esc(a.title)}
          </strong>
          <span class="badge ${a.status === "online" ? "badge-ok" : "badge-warn"}">${a.status === "online" ? "在线" : "限额中"}</span>
        </div>
        <div class="muted" style="font-size:12px;display:flex;justify-content:space-between">
          <span>${esc(a.os)}</span><span>${esc(a.lastSyncAt)}</span>
        </div>
      </button>`;
    }

    return `
      <div class="page-head">
        <div class="page-head-left"><h1>态势总览</h1></div>
        <div class="topbar-actions">
          <button type="button" class="btn btn-evolve" data-act="goto-tab" data-route="review-inbox">处理 ${pendingLive + pendingBack} 条待审 →</button>
          <button type="button" class="btn btn-primary" data-act="simulate-sync" ${w ? "" : "disabled"}>模拟多端增量同步</button>
        </div>
      </div>

      <div class="stage-scroll">
      ${E.session ? `<section class="panel" aria-labelledby="sso-principles-title">
        <h2 id="sso-principles-title">登录与知识库访问</h2>
        <ol class="sso-flow">
          <li><strong>1. 飞书登录总控台</strong>总控台确认当前用户是否获准进入 EvolvMem。</li>
          <li><strong>2. 核对内部权限</strong>EvolvMem 按原账号绑定、启停状态和管理员权限确认身份。</li>
          <li><strong>3. 打开已授权知识库</strong>继续按原有归属和跨库授权查看资料；AI 与整理开关保持原设置。</li>
        </ol>
        <p>退出、账号变更或权限失效后隐藏资料。重新登录会回到当前页面，同一用户可继续原筛选和草稿。</p>
      </section>` : ""}
      <div class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label"><span>协同接入智能体</span><span class="badge badge-ok">在线健康</span></div>
          <div class="kpi-value">${s.agents.filter(function (a) { return a.status === "online"; }).length} / ${s.agents.length}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>双轨审阅待办</span><span class="badge badge-warn">待审</span></div>
          <div class="kpi-value">${pendingLive + pendingBack} 条</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>活跃经验</span><span class="badge badge-ok">权威主库</span></div>
          <div class="kpi-value">${activeExp} 条</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>自动晋升达标</span><span class="badge badge-evolve">阶段 6</span></div>
          <div class="kpi-value">1 / 3</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>共享 Skill</span><span class="badge badge-brand">阶段 7</span></div>
          <div class="kpi-value">${activeSkills} / 3 个</div>
        </div>
      </div>

      <div class="grid-asymmetric">
        <section class="panel">
          <div class="panel-head">
            <h2>多智能体同步拓扑</h2>
            <span class="badge badge-ok">PG 权威中心在线</span>
          </div>

          <div class="topology-wrap">
            <svg class="neural-wires" viewBox="0 0 800 220" preserveAspectRatio="none" aria-hidden="true">
              <path class="wire-base" d="M 220 58 C 310 58, 330 110, 400 110" /><path class="wire-flow" d="M 220 58 C 310 58, 330 110, 400 110" />
              <path class="wire-base" d="M 220 162 C 310 162, 330 110, 400 110" /><path class="wire-flow" d="M 220 162 C 310 162, 330 110, 400 110" />
              <path class="wire-base" d="M 580 58 C 490 58, 470 110, 400 110" /><path class="wire-flow" d="M 580 58 C 490 58, 470 110, 400 110" />
              <path class="wire-base" d="M 580 162 C 490 162, 470 110, 400 110" /><path class="wire-flow" d="M 580 162 C 490 162, 470 110, 400 110" />
            </svg>
            <div class="agent-col">${leftAgents.map(agentNode).join("")}</div>
            <div class="hub-core">
              <strong style="color:var(--brand);font-size:14px">MEMORY HUB</strong>
              <span class="muted" style="font-size:12px;margin-top:3px">PostgreSQL 17<br/>HNSW 向量底座</span>
              <span class="badge badge-ok" style="margin-top:6px">全量在线</span>
            </div>
            <div class="agent-col">${rightAgents.map(agentNode).join("")}</div>
          </div>

          <div class="callout-box" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px">
            <div>
              <div style="font-weight:700;margin-bottom:2px">${esc(selAgent.title)} · ${esc(selAgent.activeProject)}</div>
              <div class="secondary" style="font-size:13.5px">${esc(selAgent.syncNote)}</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-sm" data-act="open-agent-l3" data-name="${esc(selAgent.agent)}" ${selAgent.agent ? "" : "disabled"}>节点技术明细 (L3)</button>
              <button type="button" class="btn btn-primary btn-sm" data-act="goto-tab" data-route="history">前往历史会话</button>
            </div>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>系统七阶框架</h2>
            <span class="badge">Stage 1–7</span>
          </div>
          <div style="display:flex;flex-direction:column;gap:8px;max-height:420px;overflow-y:auto">
            ${s.topoNodes.map(function (n) {
              return `<button type="button" class="stage-flow-row" data-act="open-topo-l3" data-id="${esc(n.id)}">
                <div style="min-width:0">
                  <div style="font-weight:650;font-size:14px;color:var(--ink)">${esc(n.title)}</div>
                  <div class="muted truncate" style="font-size:12.6px">${esc(n.summary)}</div>
                </div>
                <div style="display:flex;align-items:center;gap:8px;flex-shrink:0">
                  ${E.statusBadge(n.status)}
                  <span class="muted">›</span>
                </div>
              </button>`;
            }).join("")}
          </div>
        </section>
      </div>

      <section class="panel">
        <div class="panel-head">
          <h2>近期同步与经验变动</h2>
          <button type="button" class="btn btn-sm" data-act="open-changes-l3">查看游标流水 (L3)</button>
        </div>
        <div style="display:grid;gap:8px">
          ${s.changesStream.slice(0, 3).map(function (c) {
            return `<div style="display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 14px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--line)">
              <span><b>${esc(c.action)}</b> <span class="muted" style="font-size:12.6px">· ${esc(c.model)}</span></span>
              <span class="muted mono" style="font-size:12.5px">${esc(c.ts)}</span>
            </div>`;
          }).join("")}
        </div>
      </section>
      </div>`;
  };

  function reviewSources(p) {
    if (!(p.groupSize > 1)) return "";
    const members = p.sources || [];
    const sourceRows = members.map(member => {
      const references = (member.evidence || []).map(ev => ev.ref
        ? `<button type="button" class="btn btn-sm" data-act="open-evidence" data-ref="${esc(ev.ref)}" data-quote="${esc(ev.quote || "")}">${esc(ev.ref)}</button>`
        : esc(ev.quote || "")).join(" ");
      return `<li><strong>${member.source_track === "live" ? "新会话" : "旧聊天回填"}</strong> · ${esc(member.category)}
        <div class="muted">${esc(member.uid)}${member.session_id ? " · " + esc(member.session_id) : ""}</div>
        ${references || "暂无原文引用"} ${member.evidence_count > 8 ? `（共 ${Number(member.evidence_count)} 条引用，显示前 8 条）` : ""}</li>`;
    }).join("");
    const button = `<button type="button" class="btn btn-sm" data-act="review-sources-toggle" data-uid="${esc(p.uid)}" aria-expanded="${!!p.sourcesOpen}">${p.sourcesOpen ? "收起来源" : "查看同组来源"}（${p.groupSize} 条提案）</button>`;
    if (!p.sourcesOpen) return button;
    return `<section aria-label="同组提案来源" style="overflow-wrap:anywhere">${button}
      ${sourceRows ? "<ul>" + sourceRows + "</ul>" : ""}
      ${p.sourcesError ? `<p role="status">${esc(p.sourcesError)}</p>` : ""}
      ${p.sourcesLoading ? '<span role="status">正在读取来源…</span>' : p.sourcesNext || p.sourcesError
        ? `<button type="button" class="btn btn-sm" data-act="review-sources-more" data-uid="${esc(p.uid)}">${p.sourcesError ? "重试" : "查看更多来源"}</button>` : ""}
    </section>`;
  }

  function reviewRevealBanner(p, listLen, trackPendingCount) {
    const toneClass = p.gateAgreement === true ? " agreed" : p.gateAgreement === false ? " diverged" : "";
    const agreementBadge = p.gateAgreement === true
      ? '<span class="badge badge-ok">与 AI 判断一致</span>'
      : p.gateAgreement === false
        ? '<span class="badge badge-warn">与 AI 判断分歧</span>'
        : '<span class="badge">暂无可比 AI 结论</span>';
    const rawOutcome = E.reviewGates.outcome(p);
    const humanOutcome = p.decisionState === "merged" && p.op === "add"
      ? rawOutcome.replace(/ · 已入库$/, " · 已合并到已有经验")
      : rawOutcome;
    const aiVerdictText = ({ pass: "建议采纳", reject: "建议不入库", merge: "建议合并到已有经验" })[p.gateVerdict] || "尚无系统建议";
    const scoreText = p.confidence != null && Number.isFinite(Number(p.confidence))
      ? "（" + Math.round(Number(p.confidence) * 100) + "%）"
      : "";
    const nextLabel = listLen > 0
      ? "继续审下一条 →" + (typeof trackPendingCount === "number" ? "（剩余 " + trackPendingCount + " 条）" : "")
      : "完成复盘，返回队列";
    return `<section class="review-reveal-banner${toneClass}" aria-label="盲审结果已揭晓">
      <div class="review-reveal-banner-meta">
        <div class="tag-row">
          <strong>盲审已揭晓 · 人工与 AI 对照</strong>
          ${agreementBadge}
        </div>
        <p>你的决定：${esc(humanOutcome)}　｜　AI 原先建议：${esc(aiVerdictText + scoreText)}</p>
      </div>
      <button type="button" class="btn btn-primary" data-act="next-pending-proposal">${esc(nextLabel)}</button>
    </section>`;
  }

  function renderL3Summary(l3Step) {
    if (!l3Step || !l3Step.detail) return "";
    const l3Tag = ({
      pass: ["badge-ok", "通过"],
      merge: ["badge-warn", "建议合并已有经验"],
      reject: ["badge-danger", "建议不入库"]
    })[l3Step.verdict] || ["", l3Step.verdict || "已记录"];
    return `<div class="callout-box" style="border-left-color:var(--ink-secondary);background:var(--bg-subtle)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px">
        <strong style="font-size:12.6px">L3 · 核对与已有经验的关系${l3Step.judge_model ? "（" + esc(l3Step.judge_model) + "）" : ""}</strong>
        <span class="badge ${l3Tag[0]}">${esc(l3Tag[1])}</span>
      </div>
      <div>${esc(l3Step.detail)}</div>
    </div>`;
  }

  E.views["review-inbox"] = function () {
    const s = E.state;
    const w = E.canWrite();
    const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : w;
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    const title = foreign ? (esc(E.currentLibraryLabel()) + " · 双轨经验审阅箱") : "双轨经验审阅箱";
    if (E.isProduction() && !canOps) return `
      <div class="page-head"><div class="page-head-left"><h1>${title}</h1></div></div>
      <section class="panel"><h2>当前为授权只读视角</h2>
        <p>审阅队列仅对库本人或获授权管理员开放。请使用顶栏知识库选择器切回本人库。</p></section>`;
    const list = s.proposals.filter(function (p) { return p.track === s.inboxTrack; });
    const history = s.inboxView === "reviewed";
    const activeReveal = !history && s.revealedProposal && s.revealedProposal.track === s.inboxTrack ? s.revealedProposal : null;
    const sel = activeReveal || list.find(function (p) { return p.uid === s.selectedProposalUid; }) || list[0] || null;
    if (sel && !activeReveal) s.selectedProposalUid = sel.uid;
    const isRevealed = !!(sel && activeReveal && sel.uid === activeReveal.uid);

    const production = E.isProduction();
    const trackCount = track => production ? (s.liveMetrics?.["pending_" + track] ?? "—")
      : s.proposals.filter(p => p.track === track && p.status === "pending").length;
    const livePending = trackCount("live"), backPending = trackCount("backfill");
    const ta = s.trackAgreement || {};
    const curStats = ta[s.inboxTrack] || s.reviewStats;
    const agreedNum = curStats.agreed_total != null ? curStats.agreed_total : curStats.agreed;
    const evalNum = curStats.evaluable_total != null ? curStats.evaluable_total : curStats.total;
    const rate = evalNum ? ((agreedNum / evalNum) * 100).toFixed(1) + "%" : "暂无可比样本";
    const hideGate = sel && s.shadowMode && sel.status === "pending";
    const blindTest = sel && !hideGate && E.reviewGates.lastStep(sel.gateChain, function (d) { return d.layer === "L2a" || d.layer === "L2b"; });
    const l3Step = sel && !hideGate && E.reviewGates.lastStep(sel.gateChain, function (d) { return d.layer === "L3"; });
    const l2ComparisonHtml = blindTest && E.renderL2BlindComparison ? E.renderL2BlindComparison({
      chain: sel.gateChain,
      finalLayer: blindTest.layer,
      isRejected: blindTest.verdict === "reject",
      reasonCode: blindTest.reason_code,
      problem: sel.problem,
      solution: sel.solution,
      reusable: sel.reusable,
      misbelief: sel.misbelief,
      scope: sel.scope,
      proposerModel: sel.model,
      fallbackDetail: ""
    }) : "";
    const isEdit = sel && s.editingUid === sel.uid;
    const submitting = sel && E.api?.reviewSubmitting?.(sel.uid);

    return `
      <div class="page-head">
        <div class="page-head-left">
          <h1>${title}</h1>
          <div class="subtabs" role="group" aria-label="审阅队列筛选">
            <button type="button" id="review-live" class="subtab ${s.inboxTrack === "live" ? "active" : ""}" aria-pressed="${s.inboxTrack === "live"}" data-act="switch-track" data-track="live">新会话队列 (${livePending})</button>
            <button type="button" id="review-backfill" class="subtab ${s.inboxTrack === "backfill" ? "active" : ""}" aria-pressed="${s.inboxTrack === "backfill"}" data-act="switch-track" data-track="backfill">旧聊天回填 (${backPending})</button>
          </div>
        </div>
        <div class="topbar-actions" style="flex-wrap:wrap">
          ${s.selectedProposalUids.length ? `
            <button type="button" class="btn btn-ok btn-sm" data-act="batch-approve" ${w ? "" : "disabled"}>批量通过 (${s.selectedProposalUids.length})</button>
            <button type="button" class="btn btn-danger btn-sm" data-act="batch-reject-open" ${w ? "" : "disabled"}>批量驳回 (${s.selectedProposalUids.length})</button>
          ` : ""}
          ${production ? `<button type="button" class="btn btn-sm" data-act="inbox-view" data-view="${history ? "actionable" : "reviewed"}">${history ? "返回待审" : "已处理记录"}</button>
            <button type="button" class="btn btn-sm" data-act="goto-tab" data-route="experiences" data-sub="interceptions">门控拦截</button>` : ""}
          <label class="badge" style="cursor:pointer;padding:5px 10px;font-size:12.6px">
            <input type="checkbox" id="chk-shadow-mode" ${s.shadowMode ? "checked" : ""} ${w ? "" : "disabled"} />
            &nbsp;影子盲审
          </label>
          <span class="badge badge-brand">${s.inboxTrack === "live" ? "新会话" : "旧聊天"}一致率 ${rate}</span>
        </div>
      </div>

      ${!w ? `<div class="banner banner-warn">当前正在只读查看 ${esc(E.currentLibraryLabel())} 的审阅队列，不可替对方提交通过、修改或驳回操作。</div>` : ""}

      <div class="split-workspace">
        <div class="list-panel">
          <div class="list-head">
            <span style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <strong>${history ? "已处理记录" : "审阅队列"} (${history || !production ? list.length : trackCount(s.inboxTrack)})</strong>
              ${(function () {
                if (!w || history) return "";
                const pendingUids = list.filter(function (p) { return p.status === "pending"; }).map(function (p) { return p.uid; });
                if (!pendingUids.length) return "";
                const allSel = pendingUids.every(function (u) { return s.selectedProposalUids.indexOf(u) >= 0; });
                return `<button type="button" class="btn btn-ghost btn-sm" data-act="toggle-select-all-proposals">${allSel ? "取消全选" : "全选本页 (" + pendingUids.length + ")"}</button>`;
              })()}
            </span>
            ${production && (s.inboxNext || s.inboxCursors?.length) ? `<span>
              <button type="button" class="btn btn-sm" data-act="inbox-prev" ${s.inboxCursors?.length ? "" : "disabled"}>上一页</button>
              <button type="button" class="btn btn-sm" data-act="inbox-next" ${s.inboxNext ? "" : "disabled"}>下一页</button>
            </span>` : ""}
          </div>
          <div id="split-list-scroll" class="list-scroll">
            ${activeReveal ? `<div class="list-entry review-item active review-item-revealed">
              <div class="review-item-open" aria-current="true">
                <span class="list-entry-meta">
                  <span style="display:flex;align-items:center;gap:6px">
                    ${E.catBadge(activeReveal.category)}
                    <span class="badge ${activeReveal.status === "rejected" ? "badge-danger" : "badge-ok"}">${activeReveal.status === "rejected" ? "刚提交 · 已驳回" : "刚提交 · 已采纳"}</span>
                  </span>
                  <span>${esc(E.KIND_ZH[activeReveal.kind] || activeReveal.kind)}</span>
                </span>
                <span class="list-entry-title">${esc(activeReveal.problem)}</span>
              </div>
            </div>` : ""}
            ${list.length === 0 ? `<div style="padding:${activeReveal ? "18px 14px" : "28px"}" class="muted">${activeReveal ? "本队列其余待审已清空。" : "当前队列暂无条目。"}</div>` : list.map(function (p) {
              const checked = s.selectedProposalUids.indexOf(p.uid) >= 0;
              const isAct = !isRevealed && sel && p.uid === sel.uid;
              const stTag = p.status === "closed" ? '<span class="badge">已处理</span>' : p.status === "approved" ? '<span class="badge badge-ok">已采纳</span>'
                : p.status === "rejected" ? '<span class="badge badge-danger">已驳回</span>'
                : '<span class="badge badge-warn">待审阅</span>';
              return `<div class="list-entry review-item ${isAct ? "active" : ""}">
                ${p.status === "pending" ? `<input type="checkbox" id="proposal-check-${esc(p.uid)}" class="prop-check" data-uid="${esc(p.uid)}" aria-label="批量选择：${esc(p.problem)}" ${checked ? "checked" : ""} ${w ? "" : "disabled"} />` : ""}
                <button type="button" id="proposal-open-${esc(p.uid)}" class="review-item-open" data-act="select-proposal" data-uid="${esc(p.uid)}" aria-current="${Boolean(isAct)}">
                <span class="list-entry-meta">
                  <span style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                    ${E.catBadge(p.category)}
                    ${stTag}
                    ${p.confidence != null && !(s.shadowMode && p.status === "pending") ? `<span class="badge">AI 置信 ${esc(Number(p.confidence).toFixed(2))}</span>` : ""}
                    ${p.groupSize > 1 ? `<span class="badge">同一规则 · ${p.groupSize} 条提案</span>` : ""}
                  </span>
                  <span>${esc(E.KIND_ZH[p.kind] || p.kind)}</span>
                </span>
                <span class="list-entry-title">${esc(p.problem)}</span>
                </button>
              </div>`;
            }).join("")}
          </div>
        </div>

        <section id="split-detail-panel" class="detail-panel" aria-label="审阅详情阅读区">
          ${!sel ? `<p class="muted">${list.length === 0 && foreign ? "当前成员（" + esc(E.currentLibraryLabel()) + "）在该轨道下暂无待审经验提议。" : "请从左侧队列选择一条提议查看详情。"}</p>` : `
            ${isRevealed ? reviewRevealBanner(sel, list.length, trackCount(s.inboxTrack)) : ""}
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
              <div class="tag-row">
                ${E.catBadge(sel.category)}
                <span class="badge">${esc(E.KIND_ZH[sel.kind] || sel.kind)}</span>
                <span class="badge ${sel.status === "approved" ? "badge-ok" : sel.status === "rejected" ? "badge-danger" : "badge-warn"}">${esc(E.reviewGates.outcome(sel))}</span>
              </div>
              <span class="muted" style="font-size:12.6px">${sel.track === "live" ? "新会话提炼" : "旧聊天回填"}</span>
            </div>

            ${reviewSources(sel)}
            ${E.reviewGates.recommendation(sel, hideGate, true)}
            ${isRevealed ? l2ComparisonHtml : ""}
            ${isRevealed ? renderL3Summary(l3Step) : ""}
            ${E.isProduction() ? '<div id="review-guidance-' + esc(sel.uid) + '">' + E.reviewGates.guidance(sel) + "</div>" : ""}
            ${sel.review ? "<p><strong>你的审核理由</strong>　" + esc([sel.review.user_reason && E.reviewGates.reasonName(sel.review.user_reason), sel.review.note].filter(Boolean).join(" · ") || "当时没有填写") + "</p>" : ""}

            ${isEdit ? `
              <div data-review-editor="${esc(sel.uid)}" style="display:flex;flex-direction:column;gap:12px">
                <label><div><strong>核心问题描述</strong></div><input type="text" id="edit-prob-${esc(sel.uid)}" maxlength="120" style="width:100%" value="${esc(sel.problem)}" /></label>
                <label><div><strong>验证解决办法</strong></div><textarea id="edit-sol-${esc(sel.uid)}" rows="3" maxlength="240" style="width:100%">${esc(sel.solution)}</textarea></label>
                <label><div><strong>可复用经验准则</strong></div><input type="text" id="edit-reus-${esc(sel.uid)}" maxlength="120" style="width:100%" value="${esc(sel.reusable)}" /></label>
                <div style="display:flex;gap:10px">
                  <button type="button" class="btn btn-primary" data-act="save-edit" data-uid="${esc(sel.uid)}">保存修订</button>
                  <button type="button" class="btn" data-act="cancel-edit">取消</button>
                </div>
              </div>
            ` : `
              <div class="prose-section">
                <h3>问题与触发场景</h3>
                <h2 class="prose-lead">${esc(sel.problem)}</h2>
              </div>
              <div class="prose-section">
                <h3>已验证解决办法</h3>
                <p class="prose-body">${esc(sel.solution)}</p>
              </div>
              <div class="callout-box">
                <div style="font-size:12px;font-weight:700;color:var(--brand);margin-bottom:4px">可复用经验准则</div>
                <div>${esc(sel.reusable)}</div>
              </div>
              ${sel.misbelief ? `<div class="prose-section"><h3>常见认知误区</h3><p class="prose-body secondary">${esc(sel.misbelief)}</p></div>` : ""}
              <div class="tag-row"><span class="muted" style="font-size:12.6px">适用范围：</span>${E.scopeTags(sel.scope)}</div>
              ${!isRevealed ? l2ComparisonHtml : ""}
            `}

            ${sel.status === "pending" && !isEdit ? `
              <fieldset ${submitting ? "disabled" : ""} style="display:grid;gap:12px;min-width:0;border:0;margin:0;padding:0">
              <label><strong>审核理由（选填）</strong><textarea data-review-note="${esc(sel.uid)}" maxlength="1000" rows="2" style="width:100%" placeholder="写下为什么值得存，或需要补什么。">${esc(sel.reasonDraft || "")}</textarea></label>
              <div class="tag-row" aria-label="常用审核理由">${["已有原始证据", "以后还能复用", "已写清适用范围"].map(function (x) { return '<button type="button" class="btn btn-sm" data-act="review-note-choice" data-uid="' + esc(sel.uid) + '" data-note="' + esc(x) + '">' + esc(x) + "</button>"; }).join("")}</div>
              <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">
                <button type="button" class="btn btn-ok" data-act="approve-prop" data-uid="${esc(sel.uid)}" ${w ? "" : "disabled"}>✓ 通过并正式入库</button>
                <button type="button" class="btn" data-act="start-edit" data-uid="${esc(sel.uid)}" ${w ? "" : "disabled"}>✎ 编辑措辞</button>
                <button type="button" class="btn btn-danger" data-act="toggle-reject-box" ${w ? "" : "disabled"}>✕ 驳回提议 ▾</button>
              </div>
              ${s.rejectBoxOpen && w ? `
                <div style="padding:12px 14px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--danger-border);display:flex;flex-direction:column;gap:8px">
                  <div style="font-size:12.6px;font-weight:700;color:var(--danger)">选择驳回原因</div>
                  <div class="tag-row">
                    ${E.REJECT_REASONS.map(function (r) {
                      return `<button type="button" class="btn btn-sm" data-act="reject-prop" data-uid="${esc(sel.uid)}" data-reason="${esc(r[0])}">${esc(r[1])}</button>`;
                    }).join("")}
                  </div>
                </div>
              ` : ""}
              </fieldset>
              ${submitting ? '<span role="status">正在提交…</span>' : ""}
            ` : ""}

            <div class="l3-bar">
              <button type="button" class="btn btn-sm" data-act="open-evidence" data-uid="${esc(sel.uid)}">查看原始对话证据</button>
              ${isRevealed ? `<button type="button" class="btn btn-primary" data-act="next-pending-proposal">${list.length > 0 ? "继续审下一条 →" : "完成复盘，返回队列"}</button>` : ""}
            </div>
          `}
        </section>
      </div>`;
  };

  E.views.experiences = function () {
    const s = E.state;
    if (s.expSubtab === "pipelines") return E.views.pipelines();
    if (s.expSubtab === "interceptions" && E.renderInterceptionsView) return E.renderInterceptionsView();
    const w = E.canWrite();

    if (s.expSubtab === "rollback") {
      const models = ["deepseek-chat", "deepseek-v4-flash", "gpt-5.4", "unknown-experimental", "manual_web"];
      const rb = s.rollbackState;
      return `
        ${E.renderExpSubtabs("rollback")}
        <div class="stage-scroll">
        <section class="panel" style="max-width:860px">
          <div class="panel-head">
            <h2>按模型两步安全回滚</h2>
            <span class="badge badge-warn">两步安全锁</span>
          </div>
          <div class="filter-bar">
            <label style="flex:1;min-width:240px">
              <span class="muted" style="font-size:12.6px;display:block;margin-bottom:4px">来源模型</span>
              <select id="rb-model-sel" style="width:100%" ${w ? "" : "disabled"}>
                ${models.map(function (m) { return `<option value="${esc(m)}" ${rb.model === m ? "selected" : ""}>${esc(m)}</option>`; }).join("")}
              </select>
            </label>
            <div style="display:flex;gap:10px;align-self:flex-end">
              <button type="button" class="btn btn-primary" data-act="rb-dry-run" ${w ? "" : "disabled"}>1. 演练预览影响范围</button>
              <button type="button" class="btn btn-danger" data-act="rb-apply" ${w && rb.previewed && rb.affected.length ? "" : "disabled"}>2. 确认执行回滚 (${rb.affected.length} 条)</button>
            </div>
          </div>
          ${rb.previewed ? `
            <div style="padding:14px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--line);display:flex;flex-direction:column;gap:8px">
              <strong>演练结果：共涉及 ${rb.affected.length} 条活跃经验</strong>
              ${rb.affected.length === 0 ? `<div class="muted">模型 ${esc(rb.model)} 当前没有活跃生效的可回滚经验。</div>`
                : rb.affected.map(function (a) {
                  return `<div style="padding:8px 12px;border-radius:8px;background:var(--surface-solid);border:1px solid var(--line)">
                    ${a.category ? E.catBadge(a.category) + " &nbsp;" : ""}<b>${esc(a.problem)}</b>
                  </div>`;
                }).join("")}
            </div>
          ` : `<div class="muted" style="font-size:13px">先点击「1. 演练预览影响范围」，再解锁确认回滚按钮。</div>`}
        </section>
        </div>`;
    }

    const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : w;
    const f = s.expFilters;
    const basePool = (s.expLoading ? [] : s.experiences).filter(function (x) { return canOps || x.status === "active"; });
    const categories = ["前端经验", "业务经验", "系统环境经验", "数据经验"];
    const counts = s.apiMode === "live" && s.expCategoryCounts
      ? s.expCategoryCounts
      : Object.fromEntries(categories.map(function (category) { return [category, basePool.filter(function (x) { return x.category === category; }).length]; }));
    const catCounts = Object.assign({}, counts, { all: Object.values(counts).reduce(function (sum, n) { return sum + n; }, 0) });
    const effectiveStatus = canOps ? f.status : "active";
    const selectedProj = f.project || "all";
    const noteProjOf = function (x) {
      const sc = x && x.scope;
      return sc && typeof sc === "object" ? String(sc.project || sc.repo || "").trim() : "";
    };
    const visible = basePool.filter(function (x) {
      if (f.category !== "all" && x.category !== f.category) return false;
      if (f.origin !== "all" && x.origin !== f.origin) return false;
      if (effectiveStatus !== "all" && x.status !== effectiveStatus) return false;
      if (selectedProj !== "all" && s.apiMode !== "live") {
        const np = noteProjOf(x);
        if (selectedProj === "__empty__") { if (np) return false; }
        else if (np.toLowerCase() !== selectedProj.toLowerCase()) return false;
      }
      if (f.q && s.apiMode !== "live") {
        const q = f.q.toLowerCase();
        if ((x.problem + x.solution + x.reusable).toLowerCase().indexOf(q) < 0) return false;
      }
      return true;
    });
    const projOptions = (function () {
      const opts = [{ value: "all", label: "全部项目", keywords: "全部 all" }];
      if (s.apiMode === "live") {
        const unscoped = Number(s.expUnscopedCount || 0);
        opts.push({
          value: "__empty__",
          label: "全局通用（未限项目）",
          meta: unscoped ? unscoped + " 条" : "",
          keywords: "全局通用 未限项目 未关联项目 空 empty",
        });
        const rows = Array.isArray(s.expProjects) ? s.expProjects : [];
        const seen = new Set(["all", "__empty__"]);
        rows.forEach(function (r) {
          const k = String(r.project || "").trim();
          if (!k || seen.has(k)) return;
          seen.add(k);
          const lbl = r.display_name && r.display_name !== k ? r.display_name + " (" + k + ")" : k;
          opts.push({
            value: k,
            label: lbl,
            meta: (r.count || 0) + " 条",
            keywords: [k, r.display_name || ""].join(" "),
            group: "按项目筛选",
          });
        });
        if (selectedProj && !seen.has(selectedProj)) {
          opts.push({ value: selectedProj, label: selectedProj, keywords: selectedProj, group: "按项目筛选" });
        }
      } else {
        const map = Object.create(null);
        let unscoped = 0;
        basePool.forEach(function (x) {
          const p = noteProjOf(x);
          if (!p) unscoped++;
          else map[p] = (map[p] || 0) + 1;
        });
        opts.push({ value: "__empty__", label: "全局通用（未限项目）", meta: unscoped + " 条", keywords: "全局通用 未限项目 空" });
        Object.keys(map).sort(function (a, b) { return map[b] - map[a] || a.localeCompare(b); }).forEach(function (p) {
          opts.push({ value: p, label: p, meta: map[p] + " 条", keywords: p, group: "按项目筛选" });
        });
      }
      return opts;
    })();
    const expProjectControl = E.searchableSelect && typeof E.searchableSelect.render === "function"
      ? E.searchableSelect.render({
          id: "exp-f-project",
          value: selectedProj,
          options: projOptions,
          placeholder: "全部项目",
          searchPlaceholder: "搜索经验所属项目…",
          ariaLabel: "按项目筛选经验（支持搜索）",
          className: "ss-exp-filter",
          onChangeAction: "exp-project-filter",
        })
      : `<select id="exp-f-project" aria-label="项目筛选">${projOptions.map(function (o) {
          return `<option value="${esc(o.value)}" ${selectedProj === o.value ? "selected" : ""}>${esc(o.label)}</option>`;
        }).join("")}</select>`;
    const total = s.apiMode === "live" && Number.isInteger(s.expTotal) ? s.expTotal : visible.length;
    const sel = visible.find(function (x) { return x.id === s.selectedExpId; }) || visible[0] || null;
    if (sel) s.selectedExpId = sel.id;

    return `
      ${E.renderExpSubtabs("list")}
      <div class="filter-strip">
        <div class="cat-pills">
          <button type="button" class="cat-pill ${f.category === "all" ? "active" : ""}" data-act="exp-cat" data-val="all">
            <span>全部</span><strong>${catCounts.all ?? 0}</strong>
          </button>
          ${categories.map(function (cat) {
            const cls = E.catClass(cat);
            return `<button type="button" class="cat-pill ${f.category === cat ? "active" : ""}" data-act="exp-cat" data-val="${esc(cat)}">
              <span class="cat-dot cat-dot-${cls}"></span><span>${esc(cat.replace(/经验$/, ""))}</span><strong>${catCounts[cat] ?? 0}</strong>
            </button>`;
          }).join("")}
        </div>
        <div class="filter-bar" style="flex:1;justify-content:flex-end;min-width:260px">
          ${expProjectControl}
          <select id="exp-f-origin" aria-label="来源筛选">
            <option value="all" ${f.origin === "all" ? "selected" : ""}>全部来源</option>
            <option value="manual" ${f.origin === "manual" ? "selected" : ""}>手工录入</option>
            <option value="legacy" ${f.origin === "legacy" ? "selected" : ""}>旧精华迁入</option>
            <option value="pipeline" ${f.origin === "pipeline" ? "selected" : ""}>新会话提炼</option>
            <option value="backfill" ${f.origin === "backfill" ? "selected" : ""}>旧聊天回填</option>
            <option value="agent" ${f.origin === "agent" ? "selected" : ""}>Agent 提议</option>
          </select>
          <select id="exp-f-status" aria-label="状态筛选" ${canOps ? "" : "disabled"}>
            <option value="active" ${effectiveStatus === "active" ? "selected" : ""}>生效中</option>
            ${canOps ? `<option value="probation" ${effectiveStatus === "probation" ? "selected" : ""}>试用观察</option>
            <option value="dormant" ${effectiveStatus === "dormant" ? "selected" : ""}>已休眠</option>
            <option value="retired" ${effectiveStatus === "retired" ? "selected" : ""}>已退役</option>
            <option value="all" ${effectiveStatus === "all" ? "selected" : ""}>全部状态</option>` : ""}
          </select>
          <select id="exp-f-sort" aria-label="排序方式">
            <option value="default" ${(f.sort || "default") === "default" ? "selected" : ""}>默认排序</option>
            <option value="delivered_desc" ${f.sort === "delivered_desc" ? "selected" : ""}>召回次数最多</option>
            <option value="used_desc" ${f.sort === "used_desc" ? "selected" : ""}>确认采用最多</option>
            <option value="noise_desc" ${f.sort === "noise_desc" ? "selected" : ""}>高召回待核实</option>
          </select>
          <input type="search" id="exp-f-q" autocomplete="off" aria-label="搜索经验" placeholder="搜索经验问题、方案或准则…" value="${esc(f.q)}" style="flex:1;min-width:190px;max-width:340px" />
          <span class="badge" role="status" aria-live="polite">${s.expLoading ? "正在搜索…" : total + " 条"}</span>
        </div>
      </div>

      ${s.expDiagnostics && s.expDiagnostics.mode === "keywords_only" && f.q ? `<p class="secondary" role="status" style="margin:0;font-size:12.6px">语义搜索暂不可用，当前显示关键词匹配结果。</p>` : ""}
      <div class="split-workspace" aria-busy="${!!s.expLoading}">
        <div class="list-panel">
          <div class="list-head">
            <strong>经验清单 (${visible.length})</strong>
            ${s.apiMode === "live" && total > 60 ? `<div style="display:flex;align-items:center;gap:6px;font-size:12px">
              <button type="button" class="btn btn-sm" style="min-height:26px;padding:2px 8px" data-act="exp-page" data-offset="${Math.max(0, (s.expOffset || 0) - 60)}" ${!s.expOffset || s.expLoading ? "disabled" : ""}>上页</button>
              <span class="mono muted">${Math.floor((s.expOffset || 0) / 60) + 1}/${Math.ceil(total / 60)}</span>
              <button type="button" class="btn btn-sm" style="min-height:26px;padding:2px 8px" data-act="exp-page" data-offset="${(s.expOffset || 0) + 60}" ${(s.expOffset || 0) + 60 >= total || s.expLoading ? "disabled" : ""}>下页</button>
            </div>` : ""}
          </div>
          <div id="split-list-scroll" class="list-scroll">
            ${visible.length === 0 ? `<div style="padding:28px" class="muted">${s.expLoading ? "正在搜索，请稍候。" : "没有符合当前筛选条件的经验。"}</div>` : visible.map(function (x) {
              const stCls = x.status === "active" ? "badge-ok" : x.status === "probation" ? "badge-warn" : "badge-danger";
              const rs = x.recallStats;
              const deliv = rs ? Number(rs.delivered_count || 0) : 0;
              const adopt = rs ? Number(rs.adopted_count || 0) : 0;
              const succ = rs ? Number(rs.success_count || 0) : 0;
              const chip = deliv > 0
                ? `<div class="exp-recall-chip"><span>交付 ${deliv}</span><span>采用 ${adopt}</span>${succ > 0 ? `<span class="ok">有效 ${succ}</span>` : (deliv >= 5 && adopt === 0 ? '<span class="warn">待核实</span>' : '')}</div>`
                : "";
              return `<button type="button" class="list-entry ${sel && sel.id === x.id ? "active" : ""}" data-act="select-exp" data-id="${esc(x.id)}">
                <div class="list-entry-meta">
                  <span style="display:flex;gap:5px;align-items:center">${E.catBadge(x.category)}<span class="badge ${stCls}">${esc(E.STATUS_ZH[x.status] || x.status)}</span></span>
                  <span class="mono">${esc(x.updatedAt)}</span>
                </div>
                <div class="list-entry-title">${esc(x.problem)}</div>
                ${chip}
              </button>`;
            }).join("")}
          </div>
        </div>

        <section id="split-detail-panel" class="detail-panel" aria-label="经验详情阅读区">
          ${!sel ? `<p class="muted">请从左侧列表选择一条经验进行阅读。</p>` : `
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;padding-bottom:12px;border-bottom:1px solid var(--line)">
              <div class="tag-row">
                ${E.catBadge(sel.category)}
                <span class="badge">${esc(E.ORIGIN_ZH[sel.origin] || sel.origin)}</span>
                <span class="badge ${sel.status === "active" ? "badge-ok" : sel.status === "probation" ? "badge-warn" : ""}">${esc(E.STATUS_ZH[sel.status] || sel.status)}</span>
              </div>
              <div style="display:flex;gap:7px;flex-wrap:wrap">
              ${w && s.apiMode === "live" && ["active", "dormant"].includes(sel.status)
                ? '<button type="button" class="btn btn-sm" data-act="change-recommendation" data-id="' + esc(sel.id) + '" data-rev="' + esc(sel.revision) + '" data-target="' + (sel.status === "active" ? "sleep" : "wake") + '">' + (sel.status === "active" ? "暂停主动推荐" : "唤醒经验") + "</button>" : ""}
              ${E.canEditManualExperience && E.canEditManualExperience(sel) ? `<button type="button" class="btn btn-primary btn-sm" data-act="edit-manual-exp" data-id="${esc(sel.id)}">编辑手工经验</button>` : ""}
              ${sel.status !== "retired"
                ? `<button type="button" class="btn btn-danger btn-sm" data-act="trash-exp" data-id="${esc(sel.id)}" ${w ? "" : "disabled"}>退役</button>`
                : `<button type="button" class="btn btn-ok btn-sm" data-act="restore-exp" data-id="${esc(sel.id)}" ${w ? "" : "disabled"}>恢复生效</button>`}
              </div>
            </div>
            <div class="prose-section">
              <h3>核心问题</h3>
              <h2 class="prose-lead">${esc(sel.problem)}</h2>
            </div>
            <div class="prose-section">
              <h3>已验证解决办法</h3>
              <p class="prose-body">${esc(sel.solution)}</p>
            </div>
            <div class="callout-box">
              <div style="font-size:12px;font-weight:700;color:var(--brand);margin-bottom:4px">可复用原则</div>
              <div>${esc(sel.reusable)}</div>
            </div>
            ${sel.misbelief ? `<div class="prose-section"><h3>常见误区对照</h3><p class="prose-body secondary">${esc(sel.misbelief)}</p></div>` : ""}
            <div class="tag-row"><span class="muted" style="font-size:12.6px">适用场景：</span>${E.scopeTags(sel.scope)}</div>
            ${s.apiMode === "live" ? (function () {
              const rs = sel.recallStats || {};
              const deliv = Number(rs.delivered_count || 0);
              const adopt = Number(rs.adopted_count || 0);
              const succ = Number(rs.success_count || 0);
              const fail = Number(rs.failure_count || 0);
              const inapp = Number(rs.inapplicable_count || 0);
              const notUsed = Number(rs.not_used_count || 0);
              const unk = Number(rs.unknown_count || 0);
              const recallLine = deliv > 0
                ? "累计交付 " + deliv + " 次 · 确认采用 " + adopt + " 次（验证成功 " + succ + " / 失败 " + fail + "）· 不适用 " + inapp + " · 未采用 " + notUsed + " · 未知 " + unk +
                  (sel.useCount ? " · 已验证使用 " + sel.useCount + " 个会话" : "") +
                  (sel.lastUsedAt ? " · 最近使用 " + esc(E.formatHistoryTime ? E.formatHistoryTime(sel.lastUsedAt) : String(sel.lastUsedAt).slice(0, 16)) : "")
                : "尚无已确认的召回交付记录。";
              const confLine = Number.isFinite(sel.betaA) && Number.isFinite(sel.betaB) && sel.betaA + sel.betaB > 2
                ? "可信成功 " + (sel.betaA - 1) + " 次，失败 " + (sel.betaB - 1) + " 次。置信度 " + Math.round(100 * sel.betaA / (sel.betaA + sel.betaB)) + "%。稳定度 " + (sel.stability == null ? "待核对" : Math.round(100 * sel.stability) + "%") + "。"
                : "暂无可计分的效果反馈。";
              return '<div class="prose-section"><h3>召回与实际效果</h3>' +
                '<p class="secondary" style="margin:0 0 4px;font-size:13.5px">' + recallLine + '</p>' +
                '<p class="secondary" style="margin:0;font-size:13.5px">' + confLine + '</p>' +
                (sel.status === "dormant" ? '<p class="secondary" style="margin:4px 0 0;font-size:13px">主动推荐已暂停。唤醒后重新累计反馈，历史记录可继续查看。</p>' : "") + '</div>';
            })() : ""}
            <div class="l3-bar">
              ${s.apiMode === "live" ? `<button type="button" class="btn btn-sm" data-act="open-impressions-l3" data-note-id="${esc(sel.id)}">查看本条召回记录</button>` : ""}
              <button type="button" class="btn btn-sm" data-act="open-exp-meta" data-id="${esc(sel.id)}">查看进化参数与溯源 (L3)</button>
            </div>
          `}
        </section>
      </div>`;
  };
  if (E.searchableSelect && typeof E.searchableSelect.registerHandler === "function") {
    E.searchableSelect.registerHandler("exp-project-filter", function (val) {
      const s = E.state;
      s.expFilters.project = val || "all";
      s.expOffset = 0;
      if (s.apiMode === "live" && E.api) E.api.loadExperiences().then(function () { E.renderAll({ keepHead: true }); });
      else E.renderAll({ keepHead: true });
    });
  }
})(typeof window !== "undefined" ? window : globalThis);
