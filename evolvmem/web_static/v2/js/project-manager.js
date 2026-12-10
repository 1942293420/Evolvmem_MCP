/* EvolvMem Web Console v2 — Project Management Hub (#projects) */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = function (v) { return typeof E.esc === "function" ? E.esc(v) : String(v == null ? "" : v); };

  const LIFECYCLE_LABELS = {
    active: "活跃中",
    maintenance: "维护中",
    archived: "已归档",
    ignored: "杂项忽略",
  };

  const CATEGORY_PRESETS = ["业务系统", "基础平台", "数据与报表", "工具脚本", "运维与排查", "实验原型"];

  const EVOLVED_MEMORY_NOTE = "演进记忆：系统以前自动从聊天里提炼出来的“笔记卡片”（项目摘要、架构决策、交付进度、工作流检查点——平时新开对话时 AI 自动读取的长期记忆就是这些卡片）。";
  const MEM_ONLY_NOTE = "会话已清空，仅剩系统以前自动从聊天里提炼出来的“笔记卡片”（项目摘要、架构决策、交付进度、工作流检查点——平时新开对话时 AI 自动读取的长期记忆就是这些卡片）。";

  const ACTION_LABELS = {
    merge_alias: "合并同义项目（迁库）",
    sync_alias: "历史别名同步落库",
    bind_workspace: "绑定工作区目录（迁库）",
    assign_blocks: "认领/移动整段会话（迁库）",
    split_messages: "拆分会话消息（迁库）",
    reassign_memories: "逐条分配演进记忆（不绑别名）",
    delete_memories: "作废旧演进记忆（可撤回）",
    retire_empty_shell: "收尾空壳历史项目（不绑别名）",
  };

  function shortDate(iso) {
    const t = String(iso || "").trim();
    return t.length >= 10 ? t.slice(0, 10) : t;
  }

  function shortTime(iso) {
    const t = String(iso || "").trim();
    if (!t) return "";
    return t.replace("T", " ").slice(0, 16);
  }

  E.formatDbSyncSummary = function (ds) {
    if (!ds || typeof ds !== "object") return "";
    const parts = [];
    if (ds.messages_moved) parts.push("消息 " + ds.messages_moved + " 条");
    if (ds.block_projects_moved) parts.push("会话块 " + ds.block_projects_moved);
    if (ds.context_items_moved) parts.push("演进记忆 " + ds.context_items_moved);
    if (ds.resolutions_moved) parts.push("解析记录 " + ds.resolutions_moved);
    if (ds.workstreams_moved) parts.push("续接流 " + ds.workstreams_moved);
    if (!parts.length) return "";
    return "（已同步落库：" + parts.join(" · ") + "，磁盘物理文件未改动）";
  };

  function ensurePmState() {
    const s = E.state;
    if (!s.pmTab) s.pmTab = "managed";
    if (typeof s.pmSearch !== "string") s.pmSearch = "";
    if (!s.pmStatusFilter) s.pmStatusFilter = "active_all";
    if (!s.pmHistoryFilter) s.pmHistoryFilter = "all";
    if (!s.pmArchiveFilter) s.pmArchiveFilter = "all";
    if (!s.pmSort) s.pmSort = "blocks";
    if (!Array.isArray(s.pmSelectedKeys)) s.pmSelectedKeys = [];
    if (typeof s.pmBatchTarget !== "string") s.pmBatchTarget = "";
    return s;
  }

  function splitProjects(rules) {
    const all = (rules && rules.all_projects) || [];
    const managed = [];
    const unconfirmed = [];
    const archived = [];
    all.forEach(function (p) {
      const lc = p.lifecycle || (p.status === "archived" ? "archived" : "active");
      if (lc === "archived" || lc === "ignored") {
        archived.push(p);
        if (p.managed && lc === "archived") managed.push(p);
      } else if (p.managed) {
        managed.push(p);
      } else {
        unconfirmed.push(p);
      }
    });
    return { all: all, managed: managed, unconfirmed: unconfirmed, archived: archived };
  }

  function sortList(list, sortBy) {
    const copy = list.slice();
    if (sortBy === "memories") {
      copy.sort(function (a, b) { return (b.memory_count || 0) - (a.memory_count || 0) || (b.block_count || 0) - (a.block_count || 0); });
    } else if (sortBy === "recent") {
      copy.sort(function (a, b) { return String(b.last_at || "").localeCompare(String(a.last_at || "")) || (b.block_count || 0) - (a.block_count || 0); });
    } else if (sortBy === "name") {
      copy.sort(function (a, b) { return String(a.display_name || a.project).localeCompare(String(b.display_name || b.project), "zh-CN"); });
    } else {
      copy.sort(function (a, b) { return (b.block_count || 0) - (a.block_count || 0) || (b.memory_count || 0) - (a.memory_count || 0) || String(a.project).localeCompare(String(b.project)); });
    }
    return copy;
  }

  function matchesQuery(p, q) {
    if (!q) return true;
    const ws = (p.bound_workspaces || []).map(function (w) { return (w.name || "") + " " + (w.workspace_path || ""); }).join(" ");
    const hay = [
      p.project, p.display_name, p.description, p.category,
      p.parent_project, p.parent_display_name,
      (p.aliases || []).join(" "),
      (p.origin_folders || []).join(" "),
      ws,
    ].join(" ").toLowerCase();
    return hay.indexOf(q) >= 0;
  }

  function getFilteredManaged(groups, s) {
    const q = (s.pmSearch || "").trim().toLowerCase();
    const f = s.pmStatusFilter || "active_all";
    const list = groups.managed.filter(function (p) {
      const lc = p.lifecycle || "active";
      if (f === "active_all" && lc === "archived") return false;
      if (f === "active" && lc !== "active") return false;
      if (f === "maintenance" && lc !== "maintenance") return false;
      if (f === "archived" && lc !== "archived") return false;
      return matchesQuery(p, q);
    });
    return sortList(list, s.pmSort);
  }

  function getFilteredUnconfirmed(groups, s) {
    const q = (s.pmSearch || "").trim().toLowerCase();
    const f = s.pmHistoryFilter || "all";
    const list = groups.unconfirmed.filter(function (p) {
      const bc = p.block_count || 0;
      const mc = p.memory_count || 0;
      if (f === "high_value" && !(bc >= 5 || mc >= 10)) return false;
      if (f === "small" && bc > 2) return false;
      if (f === "archive_topic" && String(p.project || "").indexOf("archive-topic-") !== 0) return false;
      return matchesQuery(p, q);
    });
    return sortList(list, s.pmSort);
  }

  function getFilteredArchived(groups, s) {
    const q = (s.pmSearch || "").trim().toLowerCase();
    const f = s.pmArchiveFilter || "all";
    const list = groups.archived.filter(function (p) {
      const lc = p.lifecycle || "archived";
      if (f === "archived" && lc !== "archived") return false;
      if (f === "ignored" && lc !== "ignored") return false;
      return matchesQuery(p, q);
    });
    return sortList(list, s.pmSort);
  }

  function renderManagedCards(items, canWrite) {
    if (!items.length) {
      return `<div class="pm-empty">
        <strong>还没有符合条件的正式项目</strong><br/>
        点击右上角「+ 新建正式项目」，或切换到「待确认历史项目」勾选你认可的旧项目一键「转正」。
      </div>`;
    }
    return '<div class="pm-card-grid">' + items.map(function (p) {
      const title = p.display_name || p.project;
      const lc = p.lifecycle || "active";
      const lcText = LIFECYCLE_LABELS[lc] || lc;
      const bws = p.bound_workspaces || [];
      const rbs = p.repo_bindings || [];
      const aliases = p.aliases || [];
      const children = p.child_projects || [];
      const span = p.first_at && p.last_at ? shortDate(p.first_at) + " ~ " + shortDate(p.last_at) : (p.last_at ? shortDate(p.last_at) : "暂无会话");
      const chips = [];
      bws.slice(0, 3).forEach(function (w) {
        chips.push(`<span class="pm-mini-chip" title="${esc(w.workspace_path || w.workspace_key)}">📁 ${esc(w.name || w.workspace_key)}</span>`);
      });
      if (rbs.length) {
        chips.push(`<span class="pm-mini-chip" title="${esc(rbs.map(function (r) { return r.root_commit.slice(0, 10) + " " + (r.remote_hint || ""); }).join("\n"))}">🔗 Git 锚点 ×${rbs.length}</span>`);
      }
      if (aliases.length) {
        chips.push(`<span class="pm-mini-chip" title="已合并同义别名：${esc(aliases.join("、"))}">🏷 别名 ×${aliases.length}</span>`);
      }
      if (children.length) {
        chips.push(`<span class="pm-mini-chip" title="下属子项目：${esc(children.map(function (c) { return c.display_name || c.project; }).join("、"))}">🌿 子项目 ×${children.length}</span>`);
      }
      return `<article class="pm-card ${lc === "archived" ? "is-archived" : ""}">
        <div class="pm-card-head">
          <div class="pm-card-title-wrap">
            <h3 class="pm-card-title">${esc(title)}</h3>
            <div class="pm-card-sub">
              <code>${esc(p.project)}</code>
              ${p.category ? `<span class="pm-mini-chip">${esc(p.category)}</span>` : ""}
              ${p.parent_project ? `<span class="pm-mini-chip">上级：${esc(p.parent_display_name || p.parent_project)}</span>` : ""}
            </div>
          </div>
          <span class="pm-status-badge pm-status-${esc(lc)}">${esc(lcText)}</span>
        </div>
        <p class="pm-card-desc ${p.description ? "" : "is-empty"}">${esc(p.description || "尚未填写项目简介，点「编辑资料」可补充定位与范围。")}</p>
        <div class="pm-card-metrics">
          <span class="pm-metric-tag"><strong>${esc(p.block_count || 0)}</strong> 会话</span>
          <span class="pm-metric-tag pm-term-tip" data-tip="${esc(EVOLVED_MEMORY_NOTE)}" title="${esc(EVOLVED_MEMORY_NOTE)}"><strong>${esc(p.memory_count || 0)}</strong> 演进记忆<i class="pm-tip-q" aria-hidden="true">?</i></span>
          <span class="pm-metric-tag"><strong>${bws.length}</strong> 目录</span>
          <span class="pm-metric-tag">${esc(span)}</span>
        </div>
        ${chips.length ? `<div class="pm-card-links">${chips.join("")}</div>` : ""}
        <div class="pm-card-foot">
          <div class="pm-card-btns">
            <button type="button" class="btn btn-primary btn-sm" data-act="pm-goto-cluster" data-key="${esc(p.project)}">去聚类 →</button>
            <button type="button" class="btn btn-sm" data-act="pm-goto-history" data-key="${esc(p.project)}">看会话</button>
            ${canWrite ? `<button type="button" class="btn btn-ghost btn-sm" data-act="pm-open-edit" data-key="${esc(p.project)}">编辑资料</button>` : ""}
          </div>
          ${canWrite ? `<div class="pm-card-btns">
            ${lc === "archived"
              ? `<button type="button" class="btn btn-ghost btn-sm" data-act="pm-restore-one" data-key="${esc(p.project)}">恢复活跃</button>`
              : `<button type="button" class="btn btn-ghost btn-sm" data-act="pm-archive-one" data-key="${esc(p.project)}" title="归档此正式项目（保留全部会话和记忆）">归档</button>`}
            <button type="button" class="btn btn-ghost btn-sm" data-act="pm-demote-one" data-key="${esc(p.project)}" title="退回待确认历史项目列表">退回待确认</button>
            <button type="button" class="btn btn-danger-ghost btn-sm" data-act="pm-open-purge" data-key="${esc(p.project)}" title="彻底删除该项目及源数据（不可恢复）">删除</button>
          </div>` : ""}
        </div>
      </article>`;
    }).join("") + "</div>";
  }

  function pruneSelectedUnconfirmedKeys(s, rules) {
    const validSet = new Set(splitProjects(rules).unconfirmed.map(function (p) { return p.project; }));
    const cleaned = (s.pmSelectedKeys || []).filter(function (k) { return validSet.has(k); });
    if (cleaned.length !== (s.pmSelectedKeys || []).length) {
      s.pmSelectedKeys = cleaned;
    }
    return cleaned;
  }

  function removeSelectedKey(s, key) {
    if (!key || !Array.isArray(s.pmSelectedKeys)) return;
    s.pmSelectedKeys = s.pmSelectedKeys.filter(function (k) { return k !== key; });
  }

  function renderUnconfirmedList(items, managedActive, s, canWrite) {
    const validKeys = pruneSelectedUnconfirmedKeys(s, s.histAttributionRules);
    const selSet = new Set(validKeys);
    const visibleKeys = items.map(function (p) { return p.project; });
    const selCount = validKeys.length;
    const allVisSelected = visibleKeys.length > 0 && visibleKeys.every(function (k) { return selSet.has(k); });
    const defaultTarget = s.pmBatchTarget && managedActive.some(function (m) { return m.project === s.pmBatchTarget; })
      ? s.pmBatchTarget
      : (managedActive[0] ? managedActive[0].project : "");

    const batchBar = canWrite && selCount > 0
      ? `<div class="pm-batch-bar">
          <div class="pm-batch-left">
            <span>已勾选 ${selCount} 个历史项目</span>
            <button type="button" class="btn btn-ghost btn-sm" data-act="pm-clear-sel">清空选择</button>
          </div>
          <div class="pm-batch-right">
            <button type="button" class="btn btn-primary btn-sm" data-act="pm-batch-promote">✓ 批量转正为正式项目</button>
            ${E.pmPicker.renderTrigger({
              ctx: "pm-batch",
              value: defaultTarget,
              hiddenInputId: "pm-batch-target",
              formalOnly: true,
              allowNew: false,
              disabled: !managedActive.length,
              className: "pm-picker-sm",
              placeholder: managedActive.length ? "选择目标正式项目…" : "请先新建正式项目",
              ariaLabel: "目标正式项目",
            })}
            <button type="button" class="btn btn-sm" data-act="pm-batch-merge" ${!managedActive.length ? "disabled" : ""} title="合并到目标正式项目并同步迁库（可撤回）">合并归入（迁库）</button>
            <button type="button" class="btn btn-sm" data-act="pm-batch-child" ${!managedActive.length ? "disabled" : ""}>挂为子项目</button>
            <button type="button" class="btn btn-ghost btn-sm" data-act="pm-batch-ignore">标为杂项忽略</button>
            <button type="button" class="btn btn-danger-ghost btn-sm" data-act="pm-batch-purge" title="彻底删除已选项目的数据库与源归档数据（不可恢复）">彻底删除所选</button>
          </div>
        </div>`
      : "";

    if (!items.length) {
      return { batchHtml: batchBar, bodyHtml: `<div class="pm-empty">当前筛选条件下没有待确认的历史项目 🎉</div>` };
    }

    const rows = items.map(function (p) {
      const checked = selSet.has(p.project);
      const title = p.display_name || p.project;
      const showKey = p.display_name && p.display_name !== p.project;
      const folders = (p.origin_folders || []).slice(0, 3);
      const span = p.last_at ? "最近活跃 " + shortDate(p.last_at) : "无活跃日期";
      const bc = Number(p.block_count || 0);
      const mc = Number(p.memory_count || 0);
      const isEmptyShell = bc === 0 && mc === 0;
      const isMemOnly = bc === 0 && mc > 0;
      return `<div class="pm-triage-row ${checked ? "is-selected" : ""}">
        <div class="pm-triage-main">
          <input type="checkbox" class="pm-triage-chk" data-key="${esc(p.project)}" ${checked ? "checked" : ""} ${!canWrite ? "disabled" : ""} aria-label="选择 ${esc(title)}" />
          <div class="pm-triage-info">
            <div class="pm-triage-title">
              <span>${esc(title)}</span>
              ${showKey ? `<code>${esc(p.project)}</code>` : ""}
              ${p.parent_project ? `<span class="pm-mini-chip">子项目 → ${esc(p.parent_display_name || p.parent_project)}</span>` : ""}
              ${String(p.project || "").indexOf("archive-topic-") === 0 ? `<span class="pm-mini-chip">旧话题归档</span>` : ""}
              ${isMemOnly ? `<span class="pm-mini-chip pm-term-tip" style="border-color:var(--brand-border);color:var(--brand)" data-tip="${esc(MEM_ONLY_NOTE)}" title="${esc(MEM_ONLY_NOTE)}">仅剩演进记忆<i class="pm-tip-q" aria-hidden="true">?</i></span>` : ""}
              ${isEmptyShell ? `<span class="pm-mini-chip">空壳可收尾</span>` : ""}
            </div>
            <div class="pm-triage-meta">
              <span><strong>${esc(bc)}</strong> 会话</span>
              <span class="pm-term-tip" data-tip="${esc(EVOLVED_MEMORY_NOTE)}" title="${esc(EVOLVED_MEMORY_NOTE)}"><strong>${esc(mc)}</strong> 演进记忆<i class="pm-tip-q" aria-hidden="true">?</i></span>
              <span>${esc(span)}</span>
              ${folders.length ? `<span>目录：${esc(folders.join(" · "))}</span>` : ""}
            </div>
          </div>
        </div>
        <div class="pm-triage-actions">
          ${canWrite ? `<button type="button" class="btn btn-danger-ghost btn-sm" data-act="pm-open-purge" data-key="${esc(p.project)}" title="彻底删除该项目及源数据（不可恢复）">删除</button>` : ""}
          ${canWrite && isEmptyShell ? `<button type="button" class="btn btn-primary btn-sm" data-act="pm-retire-empty" data-key="${esc(p.project)}" title="该历史桶已无会话和记忆，收尾退场（不绑别名，可撤回）">✓ 收尾空壳</button>` : ""}
          ${canWrite && !isEmptyShell ? `<button type="button" class="btn btn-primary btn-sm" data-act="pm-promote-one" data-key="${esc(p.project)}">转正</button>` : ""}
          ${canWrite ? `<button type="button" class="btn btn-sm" data-act="pm-open-quick-merge" data-key="${esc(p.project)}" ${!managedActive.length ? "disabled title=\"请先转正或新建正式项目\"" : "title=\"整桶合并为单个正式项目的永久别名（若桶内含多个项目，请点「看会话/分拣记忆」逐条拆分，勿整桶归入）\""}>归入…</button>` : ""}
          ${canWrite ? `<button type="button" class="btn btn-ghost btn-sm" data-act="pm-ignore-one" data-key="${esc(p.project)}">忽略</button>` : ""}
          ${mc > 0 ? `<button type="button" class="btn ${isMemOnly ? "btn-primary" : "btn-ghost"} btn-sm" data-act="pm-goto-memories" data-key="${esc(p.project)}" title="${esc(EVOLVED_MEMORY_NOTE)}">${isMemOnly ? "🧠 分拣记忆 (" + mc + ")" : "看记忆 (" + mc + ")"}</button>` : ""}
          ${bc > 0 || !mc ? `<button type="button" class="btn btn-ghost btn-sm" data-act="pm-goto-history" data-key="${esc(p.project)}">看会话</button>` : ""}
        </div>
      </div>`;
    }).join("");

    const selAllRow = canWrite
      ? `<div class="pm-filter-row">
           <span class="muted" style="font-size:12.5px">当前显示 ${items.length} 项待确认历史项目</span>
           <button type="button" class="btn btn-ghost btn-sm" data-act="pm-toggle-select-all">${allVisSelected ? "取消全选当前" : "全选当前 (" + items.length + ")"}</button>
         </div>`
      : "";

    return { batchHtml: batchBar, bodyHtml: selAllRow + '<div class="pm-triage-list">' + rows + "</div>" };
  }

  function renderArchivedList(items, managedActive, canWrite) {
    if (!items.length) {
      return `<div class="pm-empty">当前筛选条件下没有已归档或杂项忽略的项目。</div>`;
    }
    return '<div class="pm-triage-list">' + items.map(function (p) {
      const title = p.display_name || p.project;
      const lc = p.lifecycle || "archived";
      const lcText = LIFECYCLE_LABELS[lc] || lc;
      return `<div class="pm-triage-row">
        <div class="pm-triage-main">
          <div class="pm-triage-info">
            <div class="pm-triage-title">
              <span>${esc(title)}</span>
              <code>${esc(p.project)}</code>
              <span class="pm-status-badge pm-status-${esc(lc)}">${esc(lcText)}</span>
            </div>
            <div class="pm-triage-meta">
              <span><strong>${esc(p.block_count || 0)}</strong> 会话</span>
              <span class="pm-term-tip" data-tip="${esc(EVOLVED_MEMORY_NOTE)}" title="${esc(EVOLVED_MEMORY_NOTE)}"><strong>${esc(p.memory_count || 0)}</strong> 演进记忆<i class="pm-tip-q" aria-hidden="true">?</i></span>
              ${p.last_at ? `<span>最近活跃 ${esc(shortDate(p.last_at))}</span>` : ""}
            </div>
          </div>
        </div>
        <div class="pm-triage-actions">
          ${canWrite ? `<button type="button" class="btn btn-danger-ghost btn-sm" data-act="pm-open-purge" data-key="${esc(p.project)}" title="彻底删除该项目及源数据（不可恢复）">删除</button>` : ""}
          ${canWrite ? `<button type="button" class="btn btn-primary btn-sm" data-act="pm-promote-one" data-key="${esc(p.project)}">恢复为正式项目</button>` : ""}
          ${canWrite ? `<button type="button" class="btn btn-sm" data-act="pm-demote-one" data-key="${esc(p.project)}">移回待确认</button>` : ""}
          ${canWrite && managedActive.length ? `<button type="button" class="btn btn-ghost btn-sm" data-act="pm-open-quick-merge" data-key="${esc(p.project)}">合并到…</button>` : ""}
          <button type="button" class="btn btn-ghost btn-sm" data-act="pm-goto-history" data-key="${esc(p.project)}">看会话</button>
        </div>
      </div>`;
    }).join("") + "</div>";
  }

  function renderAuditList(moves, canWrite) {
    const info = `<div class="pm-guide-box">
      迁库仅更新数据库归属表，<strong>磁盘 CAS 原始归档文件零改动</strong>，每笔操作均可一键撤回。
    </div>`;
    if (!moves.length) {
      return info + `<div class="pm-empty">尚无数据库迁库记录。当你执行「合并归入（迁库）」或「一键同步历史别名落库」后，每笔记录与一键撤回按钮会显示在这里。</div>`;
    }
    return info + '<div class="pm-audit-list">' + moves.map(function (mv) {
      const rolled = !!mv.rolled_back_at;
      const c = mv.counts || {};
      const actLabel = ACTION_LABELS[mv.action] || mv.action;
      const srcDesc = mv.action === "split_messages"
        ? (mv.source_block_title ? mv.source_block_title.slice(0, 32) : mv.source_block_id)
        : (mv.source_project
          ? mv.source_project
          : (mv.workspace_key ? "目录 " + mv.workspace_key : "会话块"));
      const tgtDesc = mv.target_project === "__deleted__"
        ? "已作废（可撤回）"
        : mv.target_project === "__retired__"
          ? "空壳收尾退场（未绑别名）"
          : (mv.target_display_name && mv.target_display_name !== mv.target_project
            ? mv.target_display_name + " (" + mv.target_project + ")"
            : mv.target_project);
      return `<div class="pm-audit-row ${rolled ? "is-rolled" : ""}">
        <div class="pm-audit-info">
          <div class="pm-audit-title">
            <span class="pm-status-badge ${rolled ? "pm-status-archived" : "pm-status-active"}">${rolled ? "已撤回" : "已落库"}</span>
            <span>${esc(actLabel)}：<code>${esc(srcDesc)}</code> → <strong>${esc(tgtDesc)}</strong></span>
          </div>
          <div class="pm-audit-counts">
            ${c.messages_moved ? `<span>拆分消息 <strong>${esc(c.messages_moved)}</strong> 条</span>` : ""}
            <span>会话块 <strong>${esc(c.block_projects_moved || 0)}</strong></span>
            <span>演进记忆 <strong>${esc(c.context_items_moved || 0)}</strong></span>
            <span>解析记录 <strong>${esc(c.resolutions_moved || 0)}</strong></span>
            <span>续接流 <strong>${esc(c.workstreams_moved || 0)}</strong></span>
            <span>磁盘物理文件 <strong>0</strong></span>
            <span>时间 ${esc(shortTime(mv.created_at))}</span>
            ${rolled ? `<span>撤回于 ${esc(shortTime(mv.rolled_back_at))}</span>` : ""}
          </div>
        </div>
        <div class="pm-triage-actions">
          ${canWrite && !rolled ? `<button type="button" class="btn btn-sm" data-act="pm-rollback-move" data-id="${esc(mv.move_id)}">↶ 撤回此迁库</button>` : ""}
        </div>
      </div>`;
    }).join("") + "</div>";
  }

  E.views = E.views || {};
  E.views.projects = function () {
    const s = ensurePmState();
    const canWrite = typeof E.canWrite === "function" ? E.canWrite() : true;
    const rules = s.histAttributionRules;

    if (!rules) {
      return `<section class="pm-shell">
        <div class="pm-head">
          <div class="pm-head-main">
            <div class="pm-head-title-row"><h1>${typeof E.isForeignLibrary === 'function' && E.isForeignLibrary() ? ('项目管理 · ' + esc(E.currentLibraryLabel())) : '项目管理'}</h1></div>
            <p class="pm-head-desc">正在读取正式项目档案、待确认历史项目与数据库迁移审计…</p>
          </div>
        </div>
        <div class="pm-empty">正在加载项目清单…</div>
      </section>`;
    }

    const groups = splitProjects(rules);
    const managedActive = groups.managed.filter(function (p) { return (p.lifecycle || "active") !== "archived"; });
    const dbMoves = rules.db_moves || [];
    const activeMovesCount = dbMoves.filter(function (m) { return !m.rolled_back_at; }).length;
    const pend = rules.pending_db_sync || { total_rows: 0 };

    const syncBanner = pend.total_rows > 0
      ? `<div class="pm-sync-banner">
          <div class="pm-sync-banner-text">
            <strong>发现 ${esc(pend.alias_count)} 个此前已合并的别名尚有 ${esc(pend.total_rows)} 条底层库记录未同步落库</strong>
            <small>包含：会话块 ${esc(pend.block_projects || 0)} · 演进记忆 ${esc(pend.context_items || 0)} · 解析记录 ${esc(pend.resolutions || 0)} · 续接流 ${esc(pend.workstreams || 0)}（同步时不动磁盘 CAS 物理文件，且生成可撤回审计）。</small>
          </div>
          ${canWrite ? `<button type="button" class="btn btn-primary btn-sm" data-act="pm-sync-existing">一键同步落库（可撤回）</button>` : ""}
        </div>`
      : "";

    let subFilterHtml = "";
    let dockedBatchHtml = "";
    let stageHtml = "";
    if (s.pmTab === "managed") {
      const mActive = groups.managed.filter(function (p) { return (p.lifecycle || "active") === "active"; }).length;
      const mMaint = groups.managed.filter(function (p) { return p.lifecycle === "maintenance"; }).length;
      const mArch = groups.managed.filter(function (p) { return p.lifecycle === "archived"; }).length;
      const filtered = getFilteredManaged(groups, s);
      subFilterHtml = `<div class="pm-pills">
        <button type="button" class="pm-pill ${s.pmStatusFilter === "active_all" ? "active" : ""}" data-act="pm-status-filter" data-val="active_all">全部在用 (${mActive + mMaint})</button>
        <button type="button" class="pm-pill ${s.pmStatusFilter === "active" ? "active" : ""}" data-act="pm-status-filter" data-val="active">活跃中 (${mActive})</button>
        <button type="button" class="pm-pill ${s.pmStatusFilter === "maintenance" ? "active" : ""}" data-act="pm-status-filter" data-val="maintenance">维护中 (${mMaint})</button>
        <button type="button" class="pm-pill ${s.pmStatusFilter === "archived" ? "active" : ""}" data-act="pm-status-filter" data-val="archived">已归档 (${mArch})</button>
      </div>`;
      stageHtml = renderManagedCards(filtered, canWrite);
    } else if (s.pmTab === "unconfirmed") {
      const hvCnt = groups.unconfirmed.filter(function (p) { return (p.block_count || 0) >= 5 || (p.memory_count || 0) >= 10; }).length;
      const smCnt = groups.unconfirmed.filter(function (p) { return (p.block_count || 0) <= 2; }).length;
      const atCnt = groups.unconfirmed.filter(function (p) { return String(p.project || "").indexOf("archive-topic-") === 0; }).length;
      const filtered = getFilteredUnconfirmed(groups, s);
      subFilterHtml = `<div class="pm-pills">
        <button type="button" class="pm-pill ${s.pmHistoryFilter === "all" ? "active" : ""}" data-act="pm-history-filter" data-val="all">全部待确认 (${groups.unconfirmed.length})</button>
        <button type="button" class="pm-pill ${s.pmHistoryFilter === "high_value" ? "active" : ""}" data-act="pm-history-filter" data-val="high_value">高价值 ≥5会话/≥10记忆 (${hvCnt})</button>
        <button type="button" class="pm-pill ${s.pmHistoryFilter === "small" ? "active" : ""}" data-act="pm-history-filter" data-val="small">轻量 ≤2会话 (${smCnt})</button>
        <button type="button" class="pm-pill ${s.pmHistoryFilter === "archive_topic" ? "active" : ""}" data-act="pm-history-filter" data-val="archive_topic">旧话题桶 (${atCnt})</button>
      </div>`;
      const uncRes = renderUnconfirmedList(filtered, managedActive, s, canWrite);
      dockedBatchHtml = uncRes.batchHtml;
      stageHtml = uncRes.bodyHtml;
    } else if (s.pmTab === "archived") {
      const aCnt = groups.archived.filter(function (p) { return (p.lifecycle || "archived") === "archived"; }).length;
      const iCnt = groups.archived.filter(function (p) { return p.lifecycle === "ignored"; }).length;
      const filtered = getFilteredArchived(groups, s);
      subFilterHtml = `<div class="pm-pills">
        <button type="button" class="pm-pill ${s.pmArchiveFilter === "all" ? "active" : ""}" data-act="pm-archive-filter" data-val="all">全部 (${groups.archived.length})</button>
        <button type="button" class="pm-pill ${s.pmArchiveFilter === "archived" ? "active" : ""}" data-act="pm-archive-filter" data-val="archived">已归档 (${aCnt})</button>
        <button type="button" class="pm-pill ${s.pmArchiveFilter === "ignored" ? "active" : ""}" data-act="pm-archive-filter" data-val="ignored">杂项忽略 (${iCnt})</button>
      </div>`;
      stageHtml = renderArchivedList(filtered, managedActive, canWrite);
    } else {
      stageHtml = renderAuditList(dbMoves, canWrite);
    }

    return `<section class="pm-shell">
      <div class="pm-head">
        <div class="pm-head-main">
          <div class="pm-head-title-row">
            <h1>${typeof E.isForeignLibrary === 'function' && E.isForeignLibrary() ? ('项目管理 · ' + esc(E.currentLibraryLabel())) : '项目管理'}</h1>
            <div class="pm-kpi-strip">
              <span class="pm-kpi-pill is-accent">正式项目 <strong>${managedActive.length}</strong></span>
              <span class="pm-kpi-pill">待确认历史 <strong>${groups.unconfirmed.length}</strong></span>
              <span class="pm-kpi-pill">已归档/杂项 <strong>${groups.archived.length}</strong></span>
              <span class="pm-kpi-pill">已落库迁库 <strong>${activeMovesCount}</strong></span>
              <span class="pm-kpi-pill is-ok" title="原始对话归档按 SHA-256 内容寻址存放，迁库绝不移动或改写磁盘物理文件">磁盘物理文件变动 <strong>0</strong></span>
            </div>
          </div>
        </div>
        <div class="pm-head-actions">
          ${canWrite ? `<button type="button" class="btn btn-primary btn-sm" data-act="pm-open-create">+ 新建正式项目</button>` : ""}
          <button type="button" class="btn btn-sm" data-act="pm-goto-cluster">进入聚类编排 →</button>
        </div>
      </div>

      ${syncBanner}

      <div class="pm-toolbar">
        <div class="pm-tabs" role="tablist">
          <button type="button" role="tab" class="pm-tab ${s.pmTab === "managed" ? "active" : ""}" data-act="pm-tab" data-tab="managed">正式项目 <span class="pm-tab-count">${managedActive.length}</span></button>
          <button type="button" role="tab" class="pm-tab ${s.pmTab === "unconfirmed" ? "active" : ""}" data-act="pm-tab" data-tab="unconfirmed">待确认历史项目 <span class="pm-tab-count">${groups.unconfirmed.length}</span></button>
          <button type="button" role="tab" class="pm-tab ${s.pmTab === "archived" ? "active" : ""}" data-act="pm-tab" data-tab="archived">已归档与杂项 <span class="pm-tab-count">${groups.archived.length}</span></button>
          <button type="button" role="tab" class="pm-tab ${s.pmTab === "audit" ? "active" : ""}" data-act="pm-tab" data-tab="audit">迁移审计与撤回 <span class="pm-tab-count">${activeMovesCount}</span></button>
        </div>
        ${s.pmTab !== "audit" ? `<div class="pm-controls">
          <input type="search" id="pm-search-input" class="pm-search" value="${esc(s.pmSearch)}" placeholder="搜索项目名、Key、简介或目录…" aria-label="搜索项目" />
          <select id="pm-sort-select" class="compact-select" aria-label="排序方式">
            <option value="blocks" ${s.pmSort === "blocks" ? "selected" : ""}>按会话数 ↓</option>
            <option value="memories" ${s.pmSort === "memories" ? "selected" : ""}>按演进记忆 ↓</option>
            <option value="recent" ${s.pmSort === "recent" ? "selected" : ""}>按最近活跃 ↓</option>
            <option value="name" ${s.pmSort === "name" ? "selected" : ""}>按名称 A-Z</option>
          </select>
        </div>` : ""}
      </div>

      <div id="pm-results-wrap" style="display:contents">
        ${subFilterHtml ? `<div class="pm-filter-row">${subFilterHtml}</div>` : ""}

        ${dockedBatchHtml}

        <div id="pm-stage-scroll" class="pm-stage stage-scroll">
          ${stageHtml}
        </div>
      </div>
    </section>`;
  };

  function openPmCreateModal() {
    const rules = E.state.histAttributionRules;
    const managedActive = splitProjects(rules).managed.filter(function (p) { return (p.lifecycle || "active") !== "archived"; });
    const parentItems = [{ value: "", label: "（无 — 作为顶级正式项目）", keywords: "无 顶级 独立" }].concat(
      managedActive.map(function (m) {
        return {
          value: m.project,
          label: (m.display_name || m.project) + " (" + m.project + ")",
          meta: (m.block_count || 0) + " 会话",
          keywords: [m.project, m.display_name, ...(m.aliases || [])].join(" "),
        };
      })
    );
    const parentControl = E.searchableSelect
      ? E.searchableSelect.render({
          id: "pm-c-parent",
          value: "",
          options: parentItems,
          placeholder: "（无 — 作为顶级正式项目）",
          searchPlaceholder: "搜索正式项目名、Key 或别名…",
          ariaLabel: "选择上级主项目（支持搜索）",
          className: "ss-full",
        })
      : `<select id="pm-c-parent">${parentItems.map(function (it) { return `<option value="${esc(it.value)}">${esc(it.label)}</option>`; }).join("")}</select>`;
    const catList = CATEGORY_PRESETS.map(function (c) { return `<option value="${esc(c)}"></option>`; }).join("");
    E.openModal("新建正式业务项目", `
      <div class="pm-form">
        <div class="pm-field-row">
          <div class="pm-field">
            <label for="pm-c-name">项目中文名称 *</label>
            <input type="text" id="pm-c-name" maxlength="128" placeholder="例如：跨境物流履约平台" />
          </div>
          <div class="pm-field">
            <label for="pm-c-key">稳定项目 Key（英文/下划线，可选）</label>
            <input type="text" id="pm-c-key" maxlength="128" placeholder="留空则默认同中文名，推荐如 logistics_platform" />
          </div>
        </div>
        <div class="pm-field">
          <label for="pm-c-desc">项目定位与简介</label>
          <textarea id="pm-c-desc" maxlength="1000" placeholder="一句话说明这个项目负责什么业务/系统，便于后续聚类与 AI 检索定位…"></textarea>
        </div>
        <div class="pm-field-row">
          <div class="pm-field">
            <label for="pm-c-cat">分类标签</label>
            <input type="text" id="pm-c-cat" list="pm-cat-presets" maxlength="64" placeholder="如：业务系统 / 基础平台 / 工具脚本" />
            <datalist id="pm-cat-presets">${catList}</datalist>
          </div>
          <div class="pm-field">
            <label for="pm-c-lc">状态</label>
            <select id="pm-c-lc">
              <option value="active" selected>活跃中</option>
              <option value="maintenance">维护中</option>
              <option value="archived">已归档</option>
            </select>
          </div>
        </div>
        <div class="pm-field">
          <label for="pm-c-parent-trigger">上级主项目（可选，支持搜索）</label>
          ${parentControl}
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" class="btn btn-primary" data-act="pm-create-submit">创建并加入正式项目</button>
        </div>
      </div>
    `);
  }

  function openPmEditModal(projectKey) {
    const rules = E.state.histAttributionRules;
    const all = (rules && rules.all_projects) || [];
    const proj = all.find(function (p) { return p.project === projectKey; });
    if (!proj) return;
    const managedActive = splitProjects(rules).managed.filter(function (p) {
      return p.project !== projectKey && (p.lifecycle || "active") !== "archived";
    });
    const parentItems = [{ value: "", label: "（无 — 独立顶级项目）", keywords: "无 顶级 独立" }].concat(
      managedActive.map(function (m) {
        return {
          value: m.project,
          label: (m.display_name || m.project) + " (" + m.project + ")",
          meta: (m.block_count || 0) + " 会话",
          keywords: [m.project, m.display_name, ...(m.aliases || [])].join(" "),
        };
      })
    );
    const parentControl = E.searchableSelect
      ? E.searchableSelect.render({
          id: "pm-e-parent",
          value: proj.parent_project || "",
          options: parentItems,
          placeholder: "（无 — 独立顶级项目）",
          searchPlaceholder: "搜索正式项目名、Key 或别名…",
          ariaLabel: "选择上级主项目（支持搜索）",
          className: "ss-full",
        })
      : `<select id="pm-e-parent">${parentItems.map(function (it) { return `<option value="${esc(it.value)}" ${it.value === (proj.parent_project || "") ? "selected" : ""}>${esc(it.label)}</option>`; }).join("")}</select>`;
    const catList = CATEGORY_PRESETS.map(function (c) { return `<option value="${esc(c)}"></option>`; }).join("");
    const anchorJson = JSON.stringify({ version: 1, project: proj.project }, null, 2);
    const lc = proj.lifecycle || "active";

    E.openModal("编辑项目资料 · " + (proj.display_name || proj.project), `
      <div class="pm-form">
        <div class="pm-field-row">
          <div class="pm-field">
            <label for="pm-e-name">显示名称 *</label>
            <input type="text" id="pm-e-name" maxlength="128" value="${esc(proj.display_name || proj.project)}" />
          </div>
          <div class="pm-field">
            <label>稳定项目 Key（不可改，保证历史指针稳定）</label>
            <input type="text" value="${esc(proj.project)}" disabled />
          </div>
        </div>
        <div class="pm-field">
          <label for="pm-e-desc">项目定位与简介</label>
          <textarea id="pm-e-desc" maxlength="1000" placeholder="说明项目核心职责与边界…">${esc(proj.description || "")}</textarea>
        </div>
        <div class="pm-field-row">
          <div class="pm-field">
            <label for="pm-e-cat">分类标签</label>
            <input type="text" id="pm-e-cat" list="pm-cat-presets-e" maxlength="64" value="${esc(proj.category || "")}" placeholder="如：业务系统 / 基础平台" />
            <datalist id="pm-cat-presets-e">${catList}</datalist>
          </div>
          <div class="pm-field">
            <label for="pm-e-lc">状态</label>
            <select id="pm-e-lc">
              <option value="active" ${lc === "active" ? "selected" : ""}>活跃中</option>
              <option value="maintenance" ${lc === "maintenance" ? "selected" : ""}>维护中</option>
              <option value="archived" ${lc === "archived" ? "selected" : ""}>已归档</option>
              <option value="ignored" ${lc === "ignored" ? "selected" : ""}>杂项忽略</option>
            </select>
          </div>
        </div>
        <div class="pm-field">
          <label for="pm-e-parent-trigger">上级主项目（支持搜索）</label>
          ${parentControl}
        </div>
        <div class="pm-anchor-box">
          <div><strong>项目根目录锚点（.evolvmem.json）</strong>：放到该项目的本地/服务器根目录，Codex 与 MCP 自动归集到本项目。</div>
          <pre>${esc(anchorJson)}</pre>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" class="btn btn-primary" data-act="pm-edit-submit" data-key="${esc(proj.project)}">保存资料</button>
        </div>
      </div>
    `);
  }

  function openPmQuickMergeModal(sourceKey) {
    const rules = E.state.histAttributionRules;
    const all = (rules && rules.all_projects) || [];
    const src = all.find(function (p) { return p.project === sourceKey; });
    const managedActive = splitProjects(rules).managed.filter(function (p) {
      return p.project !== sourceKey && (p.lifecycle || "active") !== "archived";
    });
    if (!managedActive.length) {
      E.toast("请先新建或转正至少 1 个正式项目", "warn");
      return;
    }
    const firstTarget = managedActive[0] ? managedActive[0].project : "";
    const srcTitle = src ? (src.display_name || src.project) : sourceKey;
    E.openModal("归入正式项目 · " + srcTitle, `
      <div class="pm-form">
        <div class="pm-guide-box">
          来源历史项目：<strong>${esc(srcTitle)}</strong>（<code>${esc(sourceKey)}</code>，${esc(src ? src.block_count : 0)} 会话 · ${esc(src ? src.memory_count : 0)} 演进记忆）
        </div>
        <div class="pm-field">
          <label for="pm-qm-target">选择目标正式项目（支持搜索）</label>
          ${E.pmPicker.renderTrigger({
            ctx: "pm-qm",
            value: firstTarget,
            hiddenInputId: "pm-qm-target",
            excludeKey: sourceKey,
            formalOnly: true,
            allowNew: false,
            className: "pm-picker-full",
            ariaLabel: "选择目标正式项目",
          })}
        </div>
        <div class="pm-field">
          <label for="pm-qm-rel">归入方式</label>
          <select id="pm-qm-rel">
            <option value="alias" selected>合并为同一项目（同步迁库：会话块、演进记忆、解析记录、续接流，物理文件不动，可撤回）</option>
            <option value="child">挂载为下属子项目（保留独立项目 Key，归属到主项目层级下）</option>
          </select>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" class="btn btn-primary" data-act="pm-quick-merge-submit" data-key="${esc(sourceKey)}">确认归入</button>
        </div>
      </div>
    `);
  }

  function fmtBytes(bytes) {
    const n = Number(bytes || 0);
    if (n <= 0) return "0 B";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(2) + " MB";
  }

  let pendingPurgePreview = null;

  async function openPmPurgeModal(projectKeys) {
    const keys = Array.isArray(projectKeys) ? projectKeys.filter(Boolean) : [projectKeys].filter(Boolean);
    if (!keys.length || !E.api || typeof E.api.postHistoryManage !== "function") return;
    pendingPurgePreview = null;
    E.openModal("彻底删除项目及源数据 · 正在核验影响范围…", `<div class="pm-empty">正在扫描该项目关联的独占会话、原始消息、演进记忆、源归档与孤立磁盘文件…</div>`);
    const res = await E.api.postHistoryManage("purge_project_preview", { projects: keys });
    if (!res || !res.ok) {
      E.openModal("无法预览删除影响", `<div class="pm-purge-warn">预览失败：${esc((res && res.error) || "请求失败")}</div><div style="display:flex;justify-content:flex-end;margin-top:10px"><button type="button" class="btn" data-act="close-modal">关闭</button></div>`);
      return;
    }
    pendingPurgePreview = res;
    const c = res.counts || {};
    const namesHtml = (res.projects || []).map(function (pk, i) {
      const dn = (res.display_names && res.display_names[i]) || pk;
      return `<code>${esc(dn !== pk ? dn + " (" + pk + ")" : pk)}</code>`;
    }).join(" ");

    if (!res.can_purge) {
      const blockLines = Object.entries(res.blocking_children || {}).map(function (pair) {
        return `<li><strong>${esc(pair[0])}</strong> 下仍挂载子项目：${pair[1].map(function (k) { return "<code>" + esc(k) + "</code>"; }).join("、")}</li>`;
      }).join("");
      E.openModal("需先解除子项目挂载", `
        <div class="pm-form">
          <div class="pm-purge-warn">
            <strong>无法直接彻底删除</strong>：以下项目下仍挂载着下属子项目。请先在「编辑资料」或「聚类编排」中解除子项目挂载，或同时勾选子项目一起删除。
            <ul style="margin:6px 0 0 18px;padding:0">${blockLines}</ul>
          </div>
          <div style="display:flex;justify-content:flex-end"><button type="button" class="btn" data-act="close-modal">我知道了</button></div>
        </div>
      `);
      return;
    }

    const expectedToken = res.is_high_risk
      ? (res.projects.length === 1 ? res.projects[0] : "DELETE")
      : "CONFIRM_PURGE";
    const confirmControl = res.is_high_risk
      ? `<div class="pm-field">
          <label for="pm-purge-confirm-input">高影响项目保护：请输入 <code>${esc(expectedToken)}</code> 以解锁彻底删除</label>
          <input type="text" id="pm-purge-confirm-input" data-expected="${esc(expectedToken)}" placeholder="输入 ${esc(expectedToken)}" autocomplete="off" />
        </div>`
      : `<label class="pm-purge-check">
          <input type="checkbox" id="pm-purge-confirm-chk" />
          <span><strong>我确认彻底删除以上源数据</strong>（永久删除、不可撤回；与其他保留项目共享的会话和归档不会被误删）</span>
        </label>`;

    E.openModal("彻底删除项目及源数据（不可恢复）", `
      <div class="pm-form">
        <div class="pm-purge-warn">
          <strong>高危操作警告：此操作将永久删除目标项目及其独占源数据，不可撤回！</strong><br/>
          待删除项目（${esc(c.projects || 1)} 项）：${namesHtml}
        </div>
        <div class="pm-purge-grid">
          <div class="pm-purge-stat"><span>独占历史会话（将永久删除）</span><strong>${esc(c.exclusive_blocks || 0)} 段</strong></div>
          <div class="pm-purge-stat"><span>原始对话消息（将永久删除）</span><strong>${esc(c.messages || 0)} 条</strong></div>
          <div class="pm-purge-stat"><span>演进记忆条目（将永久删除）</span><strong>${esc(c.context_items || 0)} 条</strong></div>
          <div class="pm-purge-stat"><span>跨端续接工作流（将永久删除）</span><strong>${esc(c.workstreams || 0)} 条</strong></div>
          <div class="pm-purge-stat"><span>源归档与上传记录（将永久删除）</span><strong>${esc(c.session_archives || 0)} 份</strong></div>
          <div class="pm-purge-stat"><span>共享会话（仅解绑，保留原内容）</span><strong>${esc(c.shared_blocks_unlinked || 0)} 段</strong></div>
        </div>
        <label class="pm-purge-check">
          <input type="checkbox" id="pm-purge-phys-chk" checked />
          <span>同时删除服务端磁盘上无其他引用的原始归档文件（预计 <strong>${esc(c.physical_files || 0)}</strong> 个文件，约 <strong>${esc(fmtBytes(c.physical_bytes || 0))}</strong>；仅删 EvolvMem 服务端归档，<strong>绝不删除你电脑上的本地代码目录</strong>）</span>
        </label>
        ${confirmControl}
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" id="pm-purge-submit-btn" class="btn btn-danger" data-act="pm-purge-submit" disabled>确认彻底删除（不可恢复）</button>
        </div>
      </div>
    `);
  }

  E.handleProjectManagerAction = function (act, ds, setRenderOpts) {
    const s = ensurePmState();
    const doc = root.document;

    if (act === "pm-tab") {
      s.pmTab = ds.tab || "managed";
      s.pmSelectedKeys = [];
      if (setRenderOpts) setRenderOpts({ keepHead: false });
      return true;
    }
    if (act === "pm-status-filter") { s.pmStatusFilter = ds.val || "active_all"; return true; }
    if (act === "pm-history-filter") { s.pmHistoryFilter = ds.val || "all"; s.pmSelectedKeys = []; return true; }
    if (act === "pm-archive-filter") { s.pmArchiveFilter = ds.val || "all"; return true; }
    if (act === "pm-clear-sel") { s.pmSelectedKeys = []; return true; }

    if (act === "pm-toggle-select-all") {
      const groups = splitProjects(s.histAttributionRules);
      const visible = getFilteredUnconfirmed(groups, s).map(function (p) { return p.project; });
      const selSet = new Set(s.pmSelectedKeys || []);
      const allSel = visible.length > 0 && visible.every(function (k) { return selSet.has(k); });
      s.pmSelectedKeys = allSel ? [] : visible;
      return true;
    }

    if (act === "pm-goto-cluster") {
      if (ds.key && typeof E.pinAttrTarget === "function") E.pinAttrTarget(ds.key);
      s.attrRightFilter = "managed";
      s.attrLeftTab = "projects";
      s.attrLeftFilter = "unconfirmed";
      return E.applyAction("goto-tab", { route: "history", sub: "attribution" });
    }

    if (act === "pm-goto-history") {
      if (ds.key && typeof E.openProjectSessionModal === "function") {
        E.openProjectSessionModal(ds.key);
        return false;
      }
      s.histGrouping = "project";
      s.histSubtab = "browse";
      s.histScope = "project";
      if (ds.key) s.selectedProjectKey = ds.key;
      s.selectedBlockId = null;
      try { if (typeof localStorage !== "undefined") localStorage.setItem("evolvmem.histGrouping", "project"); } catch (_) {}
      return E.applyAction("goto-tab", { route: "history", sub: "browse" });
    }

    if (act === "pm-goto-memories") {
      if (ds.key && typeof E.openProjectSessionModal === "function") {
        E.openProjectSessionModal(ds.key, "memories");
        return false;
      }
      return false;
    }

    if (act === "pm-retire-empty") {
      if (ds.key && E.api) {
        removeSelectedKey(s, ds.key);
        E.api.mutateHistoryAttribution("retire_empty_project", { project: ds.key }, "已收尾空壳历史项目「" + ds.key + "」（未绑定别名，可撤回）");
      }
      return false;
    }

    if (act === "pm-open-create") { openPmCreateModal(); return false; }
    if (act === "pm-open-edit") { openPmEditModal(ds.key); return false; }
    if (act === "pm-open-quick-merge") { openPmQuickMergeModal(ds.key); return false; }

    if (act === "pm-create-submit") {
      const name = String(doc?.getElementById("pm-c-name")?.value || "").trim();
      const rawKey = String(doc?.getElementById("pm-c-key")?.value || "").trim();
      const key = rawKey || name;
      const desc = String(doc?.getElementById("pm-c-desc")?.value || "").trim();
      const cat = String(doc?.getElementById("pm-c-cat")?.value || "").trim();
      const lc = String(doc?.getElementById("pm-c-lc")?.value || "active").trim();
      const parent = String(doc?.getElementById("pm-c-parent")?.value || "").trim();
      if (!name || !key) { E.toast("请填写项目名称", "warn"); return false; }
      E.closeModal();
      if (E.api) {
        E.api.mutateHistoryAttribution("create_project", {
          project: key, display_name: name, description: desc, category: cat, lifecycle: lc, parent_project: parent,
        }, "已创建正式项目「" + name + "」").then(function (ok) {
          if (ok) { s.pmTab = "managed"; E.renderAll(); }
        });
      }
      return false;
    }

    if (act === "pm-edit-submit") {
      const key = ds.key || "";
      const name = String(doc?.getElementById("pm-e-name")?.value || "").trim();
      const desc = String(doc?.getElementById("pm-e-desc")?.value || "").trim();
      const cat = String(doc?.getElementById("pm-e-cat")?.value || "").trim();
      const lc = String(doc?.getElementById("pm-e-lc")?.value || "active").trim();
      const parent = String(doc?.getElementById("pm-e-parent")?.value || "").trim();
      if (!key || !name) { E.toast("显示名称不能为空", "warn"); return false; }
      E.closeModal();
      if (E.api) {
        E.api.mutateHistoryAttribution("update_project", {
          project: key, display_name: name, description: desc, category: cat, lifecycle: lc, managed: lc !== "ignored", parent_project: parent,
        }, "已保存项目资料「" + name + "」");
      }
      return false;
    }

    if (act === "pm-promote-one" && ds.key && E.api) {
      removeSelectedKey(s, ds.key);
      E.api.mutateHistoryAttribution("update_project", { project: ds.key, managed: true, lifecycle: "active" }, "已转正为正式项目：" + ds.key);
      return false;
    }
    if (act === "pm-archive-one" && ds.key && E.api) {
      removeSelectedKey(s, ds.key);
      E.api.mutateHistoryAttribution("update_project", { project: ds.key, lifecycle: "archived" }, "已归档项目：" + ds.key);
      return false;
    }
    if (act === "pm-restore-one" && ds.key && E.api) {
      removeSelectedKey(s, ds.key);
      E.api.mutateHistoryAttribution("update_project", { project: ds.key, managed: true, lifecycle: "active" }, "已恢复为活跃项目：" + ds.key);
      return false;
    }
    if (act === "pm-ignore-one" && ds.key && E.api) {
      removeSelectedKey(s, ds.key);
      E.api.mutateHistoryAttribution("update_project", { project: ds.key, managed: false, lifecycle: "ignored" }, "已标为杂项忽略：" + ds.key);
      return false;
    }
    if (act === "pm-demote-one" && ds.key && E.api) {
      removeSelectedKey(s, ds.key);
      E.api.mutateHistoryAttribution("update_project", { project: ds.key, managed: false, lifecycle: "active" }, "已移回待确认历史项目：" + ds.key);
      return false;
    }

    if (act === "pm-quick-merge-submit" && ds.key && E.api) {
      const tgt = String(doc?.getElementById("pm-qm-target")?.value || "").trim();
      const rel = String(doc?.getElementById("pm-qm-rel")?.value || "alias").trim();
      if (!tgt) { E.toast("请选择目标正式项目", "warn"); return false; }
      removeSelectedKey(s, ds.key);
      E.closeModal();
      E.api.mutateHistoryAttribution("merge_project", {
        source_project: ds.key, target_project: tgt, relation: rel,
      }, rel === "alias" ? "已合并归入「" + tgt + "」" : "已挂为「" + tgt + "」的子项目");
      return false;
    }

    if (act === "pm-batch-promote" && E.api) {
      const keys = pruneSelectedUnconfirmedKeys(s, s.histAttributionRules).slice();
      if (!keys.length) return false;
      E.api.mutateHistoryAttribution("batch_update_projects", {
        projects: keys, managed: true, lifecycle: "active",
      }, "已批量转正 " + keys.length + " 个正式项目").then(function (ok) {
        if (ok) { s.pmSelectedKeys = []; E.renderAll(); }
      });
      return false;
    }

    if (act === "pm-batch-ignore" && E.api) {
      const keys = pruneSelectedUnconfirmedKeys(s, s.histAttributionRules).slice();
      if (!keys.length) return false;
      E.api.mutateHistoryAttribution("batch_update_projects", {
        projects: keys, managed: false, lifecycle: "ignored",
      }, "已批量标为杂项忽略 " + keys.length + " 项").then(function (ok) {
        if (ok) { s.pmSelectedKeys = []; E.renderAll(); }
      });
      return false;
    }

    if ((act === "pm-batch-merge" || act === "pm-batch-child") && E.api) {
      const keys = pruneSelectedUnconfirmedKeys(s, s.histAttributionRules).slice();
      const tgt = String(doc?.getElementById("pm-batch-target")?.value || s.pmBatchTarget || "").trim();
      if (!keys.length || !tgt) { E.toast("请先勾选项目并选择目标正式项目", "warn"); return false; }
      const rel = act === "pm-batch-child" ? "child" : "alias";
      E.api.mutateHistoryAttribution("batch_merge_projects", {
        source_projects: keys, target_project: tgt, relation: rel,
      }, (rel === "alias" ? "已批量合并 " : "已批量挂子项目 ") + keys.length + " 项到「" + tgt + "」").then(function (ok) {
        if (ok) { s.pmSelectedKeys = []; E.renderAll(); }
      });
      return false;
    }

    if (act === "pm-sync-existing" && E.api) {
      E.api.mutateHistoryAttribution("sync_existing_merges", {}, "已完成历史已合并别名同步落库");
      return false;
    }

    if (act === "pm-rollback-move" && ds.id && E.api) {
      E.api.mutateHistoryAttribution("rollback_db_move", { move_id: ds.id, cleanup_rule: true }, "已撤回迁库并完整恢复原归属");
      return false;
    }

    if (act === "pm-open-purge" && ds.key) {
      openPmPurgeModal([ds.key]);
      return false;
    }

    if (act === "pm-batch-purge") {
      const keys = pruneSelectedUnconfirmedKeys(s, s.histAttributionRules).slice();
      if (!keys.length) { E.toast("请先勾选要删除的待确认项目", "warn"); return false; }
      openPmPurgeModal(keys);
      return false;
    }

    if (act === "pm-purge-submit" && pendingPurgePreview && E.api) {
      const preview = pendingPurgePreview;
      const physChk = doc?.getElementById("pm-purge-phys-chk");
      const delPhys = physChk ? !!physChk.checked : true;
      let token = "";
      if (preview.is_high_risk) {
        token = String(doc?.getElementById("pm-purge-confirm-input")?.value || "").trim();
      } else {
        const chk = doc?.getElementById("pm-purge-confirm-chk");
        token = chk && chk.checked ? "CONFIRM_PURGE" : "";
      }
      if (!token) { E.toast("请先完成确认项", "warn"); return false; }
      const btn = doc?.getElementById("pm-purge-submit-btn");
      if (btn) { btn.disabled = true; btn.textContent = "正在彻底删除…"; }
      E.api.postHistoryManage("purge_project", {
        projects: preview.projects,
        confirm_token: token,
        delete_physical_files: delPhys,
      }).then(function (res) {
        if (!res || !res.ok) {
          E.toast("彻底删除失败：" + ((res && res.error) || "请求错误"), "danger");
          if (btn) { btn.disabled = false; btn.textContent = "确认彻底删除（不可恢复）"; }
          return;
        }
        pendingPurgePreview = null;
        E.closeModal();
        s.pmSelectedKeys = (s.pmSelectedKeys || []).filter(function (k) {
          return !(preview.projects || []).includes(k);
        });
        const dc = res.deleted_counts || {};
        const pc = res.physical_cleanup || {};
        E.toast(
          "已彻底删除 " + (dc.projects || 1) + " 个项目：" +
          (dc.exclusive_blocks || 0) + " 会话、" +
          (dc.messages || 0) + " 消息、" +
          (dc.context_items || 0) + " 演进记忆、" +
          (dc.session_archives || 0) + " 源归档" +
          (pc.files_deleted ? "，释放磁盘 " + pc.files_deleted + " 文件（" + fmtBytes(pc.bytes_freed) + "）" : "")
        );
        Promise.all([E.api.loadHistory(), E.api.loadAttributionRules()]).then(function () { E.renderAll(); });
      });
      return false;
    }

    return false;
  };

  function refreshProjectManagerResults() {
    const doc = root.document;
    if (!doc) return;
    const wrap = doc.getElementById("pm-results-wrap");
    if (wrap && typeof doc.createElement === "function" && E.views && typeof E.views.projects === "function") {
      const prevScroll = doc.getElementById("pm-stage-scroll")?.scrollTop || 0;
      const tpl = doc.createElement("template");
      tpl.innerHTML = E.views.projects();
      const fresh = tpl.content.getElementById("pm-results-wrap");
      if (fresh) {
        wrap.innerHTML = fresh.innerHTML;
        const nextScroll = doc.getElementById("pm-stage-scroll");
        if (nextScroll) nextScroll.scrollTop = prevScroll;
        return;
      }
    }
    if (typeof E.renderAll === "function") E.renderAll();
  }

  /* ==================== Searchable Project Combobox (Chinese IME-Safe) ==================== */
  const PICKER_POPOVER_ID = "pm-picker-popover";
  const pickerState = {
    open: false,
    triggerEl: null,
    ctx: "",
    itemId: "",
    mode: "target", // "target" | "mem-card" | "turn"
    excludeKey: "",
    formalOnly: false,
    allowNew: true,
    hiddenInputId: "",
    keepLabel: "保留",
    currentValue: "",
    draftNewNames: [],
    query: "",
    activeIndex: 0,
    composing: false,
    handlers: {},
  };

  function pickerProjectLabel(p, currentKey) {
    const dname = String((p && p.display_name) || "").trim();
    const key = String((p && p.project) || "").trim();
    let label = key;
    if (dname && dname !== key) {
      label = dname.toLowerCase().indexOf(key.toLowerCase()) >= 0 ? dname : (dname + " (" + key + ")");
    }
    return label + (currentKey && key === currentKey ? " [当前]" : "");
  }

  function pickerAllGroups(excludeKey, formalOnly) {
    const rules = E.state && E.state.histAttributionRules;
    const all = (rules && rules.all_projects) || [];
    const formal = [];
    const others = [];
    all.forEach(function (p) {
      if (!p || !p.project) return;
      if (excludeKey && p.project === excludeKey) return;
      const lc = p.lifecycle || (p.status === "archived" ? "archived" : "active");
      if (lc === "ignored") return;
      if (p.managed && lc !== "archived") formal.push(p);
      else if (!formalOnly) others.push(p);
    });
    formal.sort(function (a, b) {
      return (b.block_count || 0) - (a.block_count || 0) || (b.memory_count || 0) - (a.memory_count || 0) || String(a.display_name || a.project).localeCompare(String(b.display_name || b.project), "zh-CN");
    });
    others.sort(function (a, b) {
      return (b.block_count || 0) - (a.block_count || 0) || (b.memory_count || 0) - (a.memory_count || 0) || String(a.project).localeCompare(String(b.project));
    });
    return { formal: formal, others: others };
  }

  function pickerMatches(p, q) {
    if (!q) return true;
    const hay = [p.project, p.display_name, p.category, (p.aliases || []).join(" ")].join(" ").toLowerCase();
    return hay.indexOf(q) >= 0;
  }

  function pickerFormatValue(val, opts) {
    const o = opts || {};
    const v = String(val || "").trim();
    if (!v) return o.placeholder || "选择目标项目…";
    if (v === "__keep__") return o.keepLabel || "保留";
    if (v === "__delete__") return "🗑 作废（可撤回）";
    if (v.indexOf("__new__:") === 0) return "✨ 新建「" + v.slice(8) + "」";
    const rules = E.state && E.state.histAttributionRules;
    const all = (rules && rules.all_projects) || [];
    const found = all.find(function (p) { return p.project === v; });
    if (found) return pickerProjectLabel(found, o.markCurrentKey || "");
    return o.fallbackLabel || v;
  }

  function buildPickerFlatOptions() {
    const q = (pickerState.query || "").trim();
    const ql = q.toLowerCase();
    const groups = pickerAllGroups(pickerState.excludeKey, pickerState.formalOnly);
    const sections = [];
    const flat = [];
    const pushOpt = function (sec, opt) {
      opt._idx = flat.length;
      flat.push(opt);
      sec.items.push(opt);
    };

    // 1. Special mode actions (keep / delete)
    if (pickerState.mode === "mem-card" || pickerState.mode === "turn") {
      const sec = { label: "", items: [] };
      if (!ql || (pickerState.keepLabel || "保留").toLowerCase().indexOf(ql) >= 0 || "keep".indexOf(ql) >= 0) {
        pushOpt(sec, { value: "__keep__", label: pickerState.keepLabel || "保留", meta: "", kind: "keep" });
      }
      if (pickerState.mode === "mem-card" && (!ql || "作废清理删除delete".indexOf(ql) >= 0)) {
        pushOpt(sec, { value: "__delete__", label: "🗑 作废（可撤回）", meta: "软删除", kind: "delete" });
      }
      if (sec.items.length) sections.push(sec);
    }

    // 2. Draft newly-staged projects (e.g. 新建「妙搭知识库」)
    const draftNames = [];
    const draftSeen = new Set();
    (pickerState.draftNewNames || []).forEach(function (nm) {
      const s = String(nm || "").trim();
      if (s && !draftSeen.has(s.toLowerCase())) {
        draftSeen.add(s.toLowerCase());
        draftNames.push(s);
      }
    });
    if (pickerState.currentValue.indexOf("__new__:") === 0) {
      const curNm = pickerState.currentValue.slice(8).trim();
      if (curNm && !draftSeen.has(curNm.toLowerCase())) {
        draftSeen.add(curNm.toLowerCase());
        draftNames.push(curNm);
      }
    }
    const matchingDrafts = draftNames.filter(function (nm) {
      return !ql || nm.toLowerCase().indexOf(ql) >= 0 || "新建".indexOf(ql) >= 0;
    });
    if (matchingDrafts.length) {
      const sec = { label: "✨ 待落库新建项目（点右上角「执行落库」后正式建档）", items: [] };
      matchingDrafts.forEach(function (nm) {
        pushOpt(sec, { value: "__new__:" + nm, label: "✨ 新建「" + nm + "」", meta: "待落库", kind: "new" });
      });
      sections.push(sec);
    }

    // 3. Formal projects
    const formalHits = groups.formal.filter(function (p) { return pickerMatches(p, ql); });
    if (formalHits.length) {
      const sec = { label: "★ 正式项目", items: [] };
      formalHits.forEach(function (p) {
        const meta = (p.block_count || 0) + "会话" + (p.memory_count ? " · " + p.memory_count + "记忆" : "");
        pushOpt(sec, { value: p.project, label: pickerProjectLabel(p, ""), meta: meta, kind: "formal" });
      });
      sections.push(sec);
    }

    // 4. Other / unconfirmed projects
    const otherHits = groups.others.filter(function (p) { return pickerMatches(p, ql); });
    if (otherHits.length) {
      const sec = { label: "待确认 / 其他项目", items: [] };
      otherHits.forEach(function (p) {
        const meta = (p.block_count || 0) + "会话" + (p.memory_count ? " · " + p.memory_count + "记忆" : "");
        pushOpt(sec, { value: p.project, label: pickerProjectLabel(p, ""), meta: meta, kind: "other" });
      });
      sections.push(sec);
    }

    // 5. Inline "Create New Project" option when search query doesn't match an exact existing/draft project
    if (pickerState.allowNew && q) {
      const exactExisting = groups.formal.concat(groups.others).some(function (p) {
        return String(p.project || "").toLowerCase() === ql || String(p.display_name || "").toLowerCase() === ql;
      });
      const exactDraft = draftSeen.has(ql);
      if (!exactExisting && !exactDraft) {
        const sec = { label: "快速新建", items: [] };
        pushOpt(sec, { value: "__new__:" + q, label: "✨ 新建正式项目「" + q + "」并归入", meta: "落库时自动建档", kind: "create" });
        sections.push(sec);
      }
    }

    return { sections: sections, flat: flat };
  }

  function renderPickerListInner() {
    const built = buildPickerFlatOptions();
    if (!built.flat.length) {
      return '<div class="pm-picker-empty">没有匹配的项目</div>';
    }
    if (pickerState.activeIndex >= built.flat.length) pickerState.activeIndex = 0;
    if (pickerState.activeIndex < 0) pickerState.activeIndex = 0;

    return built.sections.map(function (sec) {
      const head = sec.label ? `<div class="pm-picker-sec-lbl">${esc(sec.label)}</div>` : "";
      const items = sec.items.map(function (opt) {
        const isSel = opt.value === pickerState.currentValue;
        const isAct = opt._idx === pickerState.activeIndex;
        const kindCls = opt.kind === "delete" ? "is-del" : (opt.kind === "new" || opt.kind === "create" ? "is-new" : "");
        return `<button type="button" class="pm-picker-opt ${kindCls} ${isSel ? "is-selected" : ""} ${isAct ? "is-active" : ""}" data-pk-opt="${esc(opt.value)}" data-pk-idx="${opt._idx}">
          <span class="pm-picker-opt-lbl">${esc(opt.label)}</span>
          ${opt.meta ? `<span class="pm-picker-opt-meta">${esc(opt.meta)}</span>` : ""}
        </button>`;
      }).join("");
      return head + items;
    }).join("");
  }

  function refreshPickerListDom() {
    const doc = root.document;
    if (!doc) return;
    const listEl = doc.getElementById("pm-picker-list");
    if (listEl) listEl.innerHTML = renderPickerListInner();
  }

  function closePickerPopover() {
    const doc = root.document;
    pickerState.open = false;
    pickerState.triggerEl = null;
    pickerState.composing = false;
    if (doc) {
      const pop = doc.getElementById(PICKER_POPOVER_ID);
      if (pop) pop.remove();
    }
  }

  function openPickerPopover(triggerEl) {
    const doc = root.document;
    if (!doc || !triggerEl || triggerEl.disabled) return;
    if (pickerState.open && pickerState.triggerEl === triggerEl) {
      closePickerPopover();
      return;
    }
    closePickerPopover();

    let drafts = [];
    try {
      const raw = triggerEl.getAttribute("data-pk-drafts") || "";
      if (raw) drafts = JSON.parse(raw);
      if (!Array.isArray(drafts)) drafts = [];
    } catch (_) { drafts = []; }

    pickerState.open = true;
    pickerState.triggerEl = triggerEl;
    pickerState.ctx = triggerEl.getAttribute("data-pk-ctx") || "";
    pickerState.itemId = triggerEl.getAttribute("data-pk-id") || "";
    pickerState.mode = triggerEl.getAttribute("data-pk-mode") || "target";
    pickerState.excludeKey = triggerEl.getAttribute("data-pk-exclude") || "";
    pickerState.formalOnly = triggerEl.getAttribute("data-pk-formal-only") === "1";
    pickerState.allowNew = triggerEl.getAttribute("data-pk-allow-new") === "1";
    pickerState.hiddenInputId = triggerEl.getAttribute("data-pk-hidden") || "";
    pickerState.keepLabel = triggerEl.getAttribute("data-pk-keep-lbl") || "保留";
    pickerState.currentValue = triggerEl.getAttribute("data-pk-val") || "";
    pickerState.draftNewNames = drafts;
    pickerState.query = "";
    pickerState.activeIndex = 0;
    pickerState.composing = false;

    const pop = doc.createElement("div");
    pop.id = PICKER_POPOVER_ID;
    pop.className = "pm-picker-popover";
    pop.setAttribute("role", "listbox");
    pop.innerHTML = `
      <div class="pm-picker-search-wrap">
        <input type="search" id="pm-picker-search" class="pm-picker-search" placeholder="${pickerState.allowNew ? "搜索项目名 / Key，或输入新项目名…" : "搜索正式项目名、Key 或别名…"}" autocomplete="off" />
      </div>
      <div id="pm-picker-list" class="pm-picker-list">${renderPickerListInner()}</div>
    `;
    doc.body.appendChild(pop);

    // Position cleanly using viewport coords (never clipped by overflow containers)
    if (typeof triggerEl.getBoundingClientRect === "function") {
      const rect = triggerEl.getBoundingClientRect();
      const vw = root.innerWidth || 1280;
      const vh = root.innerHeight || 800;
      const popW = Math.min(Math.max(rect.width, 300), Math.min(380, vw - 24));
      const popMaxH = 340;
      let left = rect.left;
      if (left + popW > vw - 12) left = Math.max(12, vw - popW - 12);
      const spaceBelow = vh - rect.bottom - 12;
      const spaceAbove = rect.top - 12;
      pop.style.width = popW + "px";
      pop.style.left = left + "px";
      if (spaceBelow < 240 && spaceAbove > spaceBelow) {
        pop.style.bottom = (vh - rect.top + 4) + "px";
        pop.style.maxHeight = Math.min(popMaxH, Math.max(160, spaceAbove - 4)) + "px";
      } else {
        pop.style.top = (rect.bottom + 4) + "px";
        pop.style.maxHeight = Math.min(popMaxH, Math.max(160, spaceBelow - 4)) + "px";
      }
    }

    const inp = doc.getElementById("pm-picker-search");
    if (inp) inp.focus();
  }

  function selectPickerOption(val) {
    const doc = root.document;
    const ctx = pickerState.ctx;
    const itemId = pickerState.itemId;
    const hiddenId = pickerState.hiddenInputId;
    const triggerEl = pickerState.triggerEl;
    const keepLbl = pickerState.keepLabel;
    closePickerPopover();

    if (hiddenId && doc) {
      const hid = doc.getElementById(hiddenId);
      if (hid) hid.value = val;
    }
    if (triggerEl) {
      triggerEl.setAttribute("data-pk-val", val);
      const lblEl = triggerEl.querySelector && triggerEl.querySelector(".pm-picker-btn-label");
      if (lblEl) lblEl.textContent = pickerFormatValue(val, { keepLabel: keepLbl });
    }
    if (ctx === "pm-batch") {
      E.state.pmBatchTarget = val || "";
    }
    Object.keys(pickerState.handlers).forEach(function (hk) {
      try { pickerState.handlers[hk](ctx, itemId, val, triggerEl); } catch (_) {}
    });
  }

  E.pmPicker = {
    formatValue: pickerFormatValue,
    isOpen: function () { return !!pickerState.open; },
    close: closePickerPopover,
    registerHandler: function (name, fn) {
      if (name && typeof fn === "function") pickerState.handlers[name] = fn;
    },
    renderTrigger: function (opts) {
      const o = opts || {};
      const val = String(o.value || "");
      const label = pickerFormatValue(val, {
        keepLabel: o.keepLabel || "保留",
        placeholder: o.placeholder || "选择目标项目…",
        fallbackLabel: o.fallbackLabel || "",
        markCurrentKey: o.markCurrentKey || "",
      });
      const stateCls = val === "__delete__" ? "is-del" : (val.indexOf("__new__:") === 0 ? "is-new" : (val === "__keep__" ? "is-keep" : ""));
      const draftsJson = Array.isArray(o.draftNewNames) && o.draftNewNames.length ? JSON.stringify(o.draftNewNames) : "";
      const hidHtml = o.hiddenInputId ? `<input type="hidden" id="${esc(o.hiddenInputId)}" value="${esc(val)}" />` : "";
      return `${hidHtml}<button type="button" class="pm-picker-btn ${stateCls} ${esc(o.className || "")}" data-pm-picker="1" data-pk-ctx="${esc(o.ctx || "")}" data-pk-id="${esc(o.itemId == null ? "" : o.itemId)}" data-pk-val="${esc(val)}" data-pk-mode="${esc(o.mode || "target")}" data-pk-exclude="${esc(o.excludeKey || "")}" data-pk-formal-only="${o.formalOnly ? "1" : "0"}" data-pk-allow-new="${o.allowNew !== false ? "1" : "0"}" data-pk-hidden="${esc(o.hiddenInputId || "")}" data-pk-keep-lbl="${esc(o.keepLabel || "保留")}" data-pk-drafts="${esc(draftsJson)}" aria-label="${esc(o.ariaLabel || "选择目标项目")}" title="${esc(label)}" ${o.disabled ? "disabled" : ""}><span class="pm-picker-btn-label">${esc(label)}</span><span class="pm-picker-caret" aria-hidden="true">▾</span></button>`;
    },
    _filterForTest: function (query, opts) {
      Object.assign(pickerState, {
        query: String(query || ""),
        excludeKey: (opts && opts.excludeKey) || "",
        formalOnly: !!(opts && opts.formalOnly),
        allowNew: opts && opts.allowNew !== undefined ? !!opts.allowNew : true,
        mode: (opts && opts.mode) || "target",
        draftNewNames: (opts && opts.draftNewNames) || [],
        currentValue: (opts && opts.currentValue) || "",
      });
      return buildPickerFlatOptions();
    },
  };

  let pickerEventsBound = false;
  function bindPickerEvents(doc) {
    if (pickerEventsBound || !doc) return;
    pickerEventsBound = true;

    doc.addEventListener("click", function (ev) {
      const optBtn = ev.target && ev.target.closest && ev.target.closest("#" + PICKER_POPOVER_ID + " [data-pk-opt]");
      if (optBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        selectPickerOption(optBtn.getAttribute("data-pk-opt") || "");
        return;
      }
      const trig = ev.target && ev.target.closest && ev.target.closest("[data-pm-picker='1']");
      if (trig) {
        ev.preventDefault();
        ev.stopPropagation();
        openPickerPopover(trig);
        return;
      }
      if (pickerState.open) {
        const pop = doc.getElementById(PICKER_POPOVER_ID);
        if (!pop || !pop.contains(ev.target)) {
          closePickerPopover();
          if (ev.target && (ev.target.id === "pm-session-overlay" || ev.target.id === "modal-overlay")) {
            ev.stopPropagation();
          }
        }
      }
    }, true);

    doc.addEventListener("compositionstart", function (ev) {
      if (ev.target && ev.target.id === "pm-picker-search") pickerState.composing = true;
    });
    doc.addEventListener("compositionend", function (ev) {
      if (ev.target && ev.target.id === "pm-picker-search") {
        pickerState.composing = false;
        pickerState.query = ev.target.value;
        pickerState.activeIndex = 0;
        refreshPickerListDom();
      }
    });
    doc.addEventListener("input", function (ev) {
      if (ev.target && ev.target.id === "pm-picker-search") {
        if (ev.isComposing || pickerState.composing) return;
        pickerState.query = ev.target.value;
        pickerState.activeIndex = 0;
        refreshPickerListDom();
      }
    });
    doc.addEventListener("keydown", function (ev) {
      if (!pickerState.open) return;
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        closePickerPopover();
        return;
      }
      if (ev.target && ev.target.id === "pm-picker-search") {
        if (ev.isComposing || pickerState.composing) return;
        const built = buildPickerFlatOptions();
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          if (built.flat.length) {
            pickerState.activeIndex = (pickerState.activeIndex + 1) % built.flat.length;
            refreshPickerListDom();
          }
        } else if (ev.key === "ArrowUp") {
          ev.preventDefault();
          if (built.flat.length) {
            pickerState.activeIndex = (pickerState.activeIndex - 1 + built.flat.length) % built.flat.length;
            refreshPickerListDom();
          }
        } else if (ev.key === "Enter") {
          ev.preventDefault();
          const chosen = built.flat[pickerState.activeIndex] || built.flat[0];
          if (chosen) selectPickerOption(chosen.value);
        }
      }
    }, true);

    if (typeof root.addEventListener === "function") {
      root.addEventListener("resize", function () { if (pickerState.open) closePickerPopover(); });
    }
  }

  E.bindProjectManagerEvents = function () {
    const doc = root.document;
    if (!doc) return;
    bindPickerEvents(doc);
    let pmSearchComposing = false;
    doc.addEventListener("compositionstart", function (ev) {
      if (ev.target && ev.target.id === "pm-search-input") pmSearchComposing = true;
    });
    doc.addEventListener("compositionend", function (ev) {
      if (ev.target && ev.target.id === "pm-search-input") {
        pmSearchComposing = false;
        E.state.pmSearch = ev.target.value;
        refreshProjectManagerResults();
      }
    });
    doc.addEventListener("input", function (ev) {
      const t = ev.target;
      if (!t) return;
      if (t.id === "pm-search-input") {
        if (ev.isComposing || pmSearchComposing) return;
        E.state.pmSearch = t.value;
        refreshProjectManagerResults();
      } else if (t.id === "pm-purge-confirm-input") {
        const expected = t.getAttribute("data-expected") || "";
        const btn = doc.getElementById("pm-purge-submit-btn");
        if (btn) btn.disabled = String(t.value || "").trim() !== expected;
      }
    });
    doc.addEventListener("change", function (ev) {
      const t = ev.target;
      if (!t) return;
      if (t.id === "pm-sort-select") {
        E.state.pmSort = t.value || "blocks";
        E.renderAll();
      } else if (t.id === "pm-batch-target") {
        E.state.pmBatchTarget = t.value || "";
      } else if (t.id === "pm-purge-confirm-chk") {
        const btn = doc.getElementById("pm-purge-submit-btn");
        if (btn) btn.disabled = !t.checked;
      } else if (t.classList && t.classList.contains("pm-triage-chk")) {
        const key = t.getAttribute("data-key") || "";
        const cur = new Set(E.state.pmSelectedKeys || []);
        if (t.checked && key) cur.add(key);
        else cur.delete(key);
        E.state.pmSelectedKeys = Array.from(cur);
        E.renderAll();
      }
    });
  };
})(typeof window !== "undefined" ? window : globalThis);
