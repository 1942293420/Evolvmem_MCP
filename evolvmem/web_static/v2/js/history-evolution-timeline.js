/* EvolvMem Web Console v2 — Project Evolution Memory Timeline (7–11月 milestones from em_runtime.context_items) */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = function (v) { return typeof E.esc === "function" ? E.esc(v) : String(v == null ? "" : v); };

  const TYPE_LABELS = {
    session_summary: ["会话摘要", "is-teal"],
    workstream_checkpoint: ["工作流里程碑", "is-ok"],
    fact: ["事实", "is-brand"],
    decision: ["架构决策", "is-purple"],
    project_summary: ["项目摘要", "is-brand"],
    constraint: ["约束规范", "is-warn"],
    experience: ["经验沉淀", "is-ok"],
    reference: ["参考线索", "is-muted"],
    playbook: ["操作手册", "is-purple"],
    preference: ["偏好习惯", "is-muted"],
    user_profile: ["用户画像", "is-muted"],
  };

  const STATUS_LABELS = {
    superseded: "已迭代",
    archived: "已归档",
    candidate: "候选",
  };

  function typeInfo(ct) {
    return TYPE_LABELS[String(ct || "").toLowerCase()] || [ct || "记忆", "is-muted"];
  }

  function formatMonthLabel(ym) {
    const m = /^(\d{4})-(\d{2})$/.exec(String(ym || ""));
    return m ? `${m[1]} 年 ${Number(m[2])} 月` : (ym || "未知月份");
  }

  function shortDateTime(ts) {
    const t = String(ts || "").trim().replace("T", " ");
    return t.length >= 16 ? t.slice(0, 16) : t;
  }

  E.renderProjectMemoryTimeline = function (selectedProject) {
    const s = E.state;
    const data = s.histMemoriesData;
    const loading = !!s.histMemoriesLoading;
    const projTitle = (selectedProject && selectedProject.title) || s.selectedProjectKey || "当前项目";

    if (!selectedProject && !s.selectedProjectKey) {
      return '<section class="mem-tl-wrap"><div class="attr-empty">请先在左侧选择一个业务项目，再查看该项目的演进记忆时间线。</div></section>';
    }

    const activeTotal = data && Number.isInteger(data.active_total) ? data.active_total : (selectedProject ? (selectedProject.memoryCount || 0) : 0);
    const historyTotal = data && Number.isInteger(data.history_total) ? data.history_total : activeTotal;
    const items = (data && Array.isArray(data.items)) ? data.items : [];
    const total = data && Number.isInteger(data.total) ? data.total : items.length;
    const typeCounts = (data && data.type_counts) || {};
    const firstAt = data && data.first_at ? data.first_at.slice(0, 10) : "";
    const lastAt = data && data.last_at ? data.last_at.slice(0, 10) : "";
    const curType = s.histMemType || "";
    const incHist = !!s.histMemIncludeHistory;
    const asc = s.histMemOrder === "asc";

    const typeEntries = Object.keys(typeCounts).sort(function (a, b) { return (typeCounts[b] || 0) - (typeCounts[a] || 0); });
    const typePills = [
      `<button type="button" class="attr-pill ${!curType ? "active" : ""}" data-act="hist-mem-type" data-val="">全部 (${incHist ? historyTotal : activeTotal})</button>`,
    ].concat(typeEntries.map(function (ct) {
      const info = typeInfo(ct);
      return `<button type="button" class="attr-pill ${curType === ct ? "active" : ""}" data-act="hist-mem-type" data-val="${esc(ct)}">${esc(info[0])} (${typeCounts[ct]})</button>`;
    })).join("");

    // Group visible items by YYYY-MM preserving server order
    const monthGroups = [];
    const byMonth = {};
    items.forEach(function (it) {
      const mk = it.month || "未知月份";
      if (!byMonth[mk]) {
        byMonth[mk] = { month: mk, items: [] };
        monthGroups.push(byMonth[mk]);
      }
      byMonth[mk].items.push(it);
    });

    let bodyHtml = "";
    if (loading && !items.length) {
      bodyHtml = '<div class="attr-empty">正在读取该项目的演进记忆时间线…</div>';
    } else if (!items.length) {
      bodyHtml = `<div class="attr-empty">当前筛选条件下没有演进记忆。${!incHist && historyTotal > activeTotal ? `可尝试勾选上方「包含已迭代历史 (${historyTotal})」查看全部历史里程碑。` : ""}</div>`;
    } else {
      bodyHtml = monthGroups.map(function (grp) {
        const mTotal = (data && data.month_counts && data.month_counts[grp.month]) || grp.items.length;
        return `<div class="mem-month-group">
          <div class="mem-month-head">
            <span class="mem-month-dot"></span>
            <strong>${esc(formatMonthLabel(grp.month))}</strong>
            <span class="attr-pane-count">${mTotal} 条记忆</span>
          </div>
          <div class="mem-month-cards">
            ${grp.items.map(function (it) {
              const info = typeInfo(it.content_type);
              const stLabel = STATUS_LABELS[it.status] || "";
              const summaryText = it.l1 || it.l0 || "";
              const hasFullL2 = !!(it.l2 && it.l2.trim() && it.l2.trim() !== summaryText.trim());
              const childBadge = it.via_child_project
                ? `<span class="hist-child-pill">子项目: ${esc(it.via_child_display_name || it.via_child_project)}</span>`
                : "";
              const statusBadge = stLabel
                ? `<span class="mem-status-pill">${esc(stLabel)}</span>`
                : "";
              const tagList = (it.tags || []).slice(0, 5).map(function (t) {
                return `<span class="mem-tag">${esc(t)}</span>`;
              }).join("");
              return `<article class="mem-card ${it.status !== "active" ? "is-historical" : ""}">
                <div class="mem-card-top">
                  <div class="mem-card-badges">
                    <span class="mem-type-pill ${info[1]}">${esc(info[0])}</span>
                    ${statusBadge}
                    ${childBadge}
                  </div>
                  <time class="mem-card-time">${esc(shortDateTime(it.occurred_at))}</time>
                </div>
                <h3 class="mem-card-title">${esc(it.title)}</h3>
                ${summaryText ? `<p class="mem-card-body">${esc(summaryText)}</p>` : ""}
                ${hasFullL2 ? `<details class="mem-l2-details"><summary>展开完整详情 (L2)</summary><div class="mem-l2-body">${esc(it.l2)}</div></details>` : ""}
                ${tagList ? `<div class="mem-card-tags">${tagList}</div>` : ""}
              </article>`;
            }).join("")}
          </div>
        </div>`;
      }).join("");

      if (data && data.has_more) {
        bodyHtml += `<div class="mem-load-more-row">
          <button type="button" class="btn btn-sm" data-act="hist-mem-load-more" ${loading ? "disabled" : ""}>${loading ? "正在加载…" : `加载更多演进记忆（已显示 ${items.length} / 共 ${total} 条）`}</button>
        </div>`;
      }
    }

    return `<section class="mem-tl-wrap" aria-label="项目演进记忆时间线">
      <div class="mem-tl-head">
        <div class="mem-tl-head-top">
          <div class="mem-tl-ident">
            <h2>🧭 ${esc(projTitle)} · 演进记忆时间线</h2>
            <span class="muted">${firstAt && lastAt ? `${esc(firstAt)} ~ ${esc(lastAt)}` : "暂无时间跨度"} · 活跃 <strong>${activeTotal}</strong> 条 · 含历史迭代共 <strong>${historyTotal}</strong> 条${s.histIncludeChildren ? "（已含子项目）" : ""}</span>
            <p class="mem-tl-note">演进记忆：系统以前自动从聊天里提炼出来的“笔记卡片”（项目摘要、架构决策、交付进度、工作流检查点——平时新开对话时 AI 自动读取的长期记忆就是这些卡片）。</p>
          </div>
          <div class="mem-tl-controls">
            <input type="search" id="hist-mem-q" autocomplete="off" class="attr-search-input mem-search-input" value="${esc(s.histMemQuery || "")}" placeholder="搜索演进里程碑、事实、决策…" aria-label="搜索演进记忆" />
            <button type="button" class="cat-pill ${incHist ? "active" : ""}" aria-pressed="${incHist}" data-act="hist-mem-toggle-history" title="展开历史已迭代（superseded/archived）记忆快照，还原完整演进轨迹"><span>含已迭代历史</span><strong>${historyTotal}</strong></button>
            <button type="button" class="btn btn-sm" data-act="hist-mem-toggle-order" title="切换时间排序方向">${asc ? "从最早看起 ↑" : "最新优先 ↓"}</button>
          </div>
        </div>
        <div class="attr-filter-pills">${typePills}</div>
      </div>
      <div id="hist-mem-scroll" class="mem-tl-scroll">${bodyHtml}</div>
    </section>`;
  };
})(typeof window !== "undefined" ? window : globalThis);
