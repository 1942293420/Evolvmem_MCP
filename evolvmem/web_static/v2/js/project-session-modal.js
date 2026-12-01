/* EvolvMem Web Console v2 — Floating Project Session Viewer & Unified Right-Side AI Classified Workbench */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = function (v) { return typeof E.esc === "function" ? E.esc(v) : String(v == null ? "" : v); };

  const OVERLAY_ID = "pm-session-overlay";
  const PAGE_SIZE = 100;
  const TRUNCATE_LEN = 1600;
  const AI_COLORS = ["#215990", "#d97706", "#0f766e", "#7c3aed", "#be123c", "#0369a1", "#4d7c0f", "#a21caf"];
  const AI_NEUTRAL_COLOR = "#64748b";
  const META_WRAPPER_RE = /^\s*<(external_codex_apps_\w+|environment_context|turn_aborted|user_instructions)\b/i;

  const modalState = {
    open: false,
    epoch: 0,
    projectKey: "",
    projectTitle: "",
    activeTab: "sessions", // "sessions" | "memories"
    initialTabForced: false,
    isCurrentUnconfirmed: false,
    shellRetired: false,
    loadingBlocks: false,
    loadingMsgs: false,
    submitting: false,
    blocks: [],
    blockQuery: "",
    selectedBlockId: "",
    messages: [],
    totalMessages: 0,
    hasMore: false,
    nextOffset: 0,
    selectedOrds: new Set(),
    anchorOrd: null,
    lastClickedOrd: null,
    expandedOrds: new Set(),
    targetProject: "",
    customTitle: "",
    dirty: false,
    // Layout & Unified AI Classified Workbench state
    railOpen: null,
    aiLoading: false,
    aiError: "",
    aiPlansByBlock: {},
    aiActiveView: false, // true = render classified groups directly in main right message area
    aiViewMode: "by_project", // "by_project" | "timeline"
    aiDensity: "digest", // "digest" (User + Assistant conclusion) | "full" (all raw messages)
    aiModelMode: "accurate", // "accurate" (deepseek-chat) | "fast" (deepseek-v4-flash)
    aiHintOpen: false,
    aiHint: "",
    // Multi-session selection & project-wide batch AI classification state
    checkedBlockIds: new Set(),
    lastCheckedBlockIdx: null,
    batchAiView: false,
    batchAiLoading: false,
    batchAiProgress: "",
    batchAiError: "",
    batchAiPlan: null,
    batchAiViewMode: "by_project", // "by_project" | "list"
    batchAiHintOpen: false,
    batchAiHint: "",
    // Memory Triage Workbench state (per-memory assign/delete, ZERO alias binding)
    loadingMemories: false,
    memories: [],
    memQuery: "",
    memTypeFilter: "all",
    memSelectedIds: new Set(),
    memExpandedIds: new Set(),
    memPlanById: {},
    memDraftNewNames: new Set(),
    memBatchTarget: "",
    memCustomNewName: "",
    memAiLoading: false,
    memAiError: "",
    memAiSummary: "",
    memAiModel: "",
    memAiElapsedMs: 0,
    memAiHintOpen: false,
    memAiHint: "",
  };

  const EVOLVED_MEMORY_NOTE = "演进记忆：系统以前自动从聊天里提炼出来的“笔记卡片”（项目摘要、架构决策、交付进度、工作流检查点——平时新开对话时 AI 自动读取的长期记忆就是这些卡片）。";

  const MEM_TYPE_LABELS = {
    project_summary: "项目摘要",
    decision: "架构决策",
    fact: "事实记录",
    workstream_checkpoint: "续接检查点",
    pitfall: "避坑经验",
    experience: "工程经验",
    preference: "偏好约定",
  };

  function memTypeLabel(ct) {
    const k = String(ct || "fact").trim().toLowerCase();
    return MEM_TYPE_LABELS[k] || k || "记忆";
  }

  function shortDate(iso) {
    const t = String(iso || "").trim();
    return t.length >= 10 ? t.slice(0, 10) : t;
  }

  function fmtTime(iso) {
    if (typeof E.formatHistoryTime === "function" && iso) {
      return E.formatHistoryTime(iso);
    }
    const t = String(iso || "").trim();
    return t ? t.replace("T", " ").slice(0, 16) : "";
  }

  function roleInfo(role) {
    const r = String(role || "").toLowerCase();
    if (r === "user") return { cls: "is-user", cardCls: "role-user", label: "用户" };
    if (r === "assistant") return { cls: "is-assistant", cardCls: "role-assistant", label: "助手" };
    return { cls: "is-other", cardCls: "role-other", label: role || "系统" };
  }

  function detectMetaTag(content) {
    const m = String(content || "").match(META_WRAPPER_RE);
    return m ? m[1] : "";
  }

  function scopeBadgeInfo(scopeType) {
    const st = String(scopeType || "").toLowerCase();
    if (st === "business_skill") return { cls: "is-skill", label: "🧩 业务口径/Skill" };
    if (st === "platform_core") return { cls: "is-platform", label: "⚙ 平台底座" };
    if (st === "ops_env") return { cls: "is-ops", label: "🖥 系统运维" };
    return { cls: "is-other", label: "💬 通用对话" };
  }

  function getTargetGroups() {
    const rules = E.state && E.state.histAttributionRules;
    const all = (rules && rules.all_projects) || [];
    const formal = [];
    const others = [];
    all.forEach(function (p) {
      const lc = p.lifecycle || (p.status === "archived" ? "archived" : "active");
      if (lc === "ignored") return;
      if (p.managed && lc !== "archived") formal.push(p);
      else others.push(p);
    });
    formal.sort(function (a, b) {
      return (b.block_count || 0) - (a.block_count || 0) || String(a.display_name || a.project).localeCompare(String(b.display_name || b.project), "zh-CN");
    });
    others.sort(function (a, b) {
      return (b.block_count || 0) - (a.block_count || 0) || String(a.project).localeCompare(String(b.project));
    });
    return { formal: formal, others: others };
  }

  function formatProjectOptionLabel(p) {
    const dname = String(p.display_name || "").trim();
    const key = String(p.project || "").trim();
    let label = key;
    if (dname && dname !== key) {
      label = dname.toLowerCase().indexOf(key.toLowerCase()) >= 0 ? dname : (dname + " (" + key + ")");
    }
    return label + (key === modalState.projectKey ? " [当前]" : "");
  }

  function findProjectShortName(key) {
    if (!key) return "";
    if (key === "__keep__") return "留在原项目";
    if (key.indexOf("__new__:") === 0) return "新建：" + key.slice(8);
    const rules = E.state && E.state.histAttributionRules;
    const all = (rules && rules.all_projects) || [];
    const found = all.find(function (p) { return p.project === key; });
    const raw = found ? (found.display_name || found.project) : key;
    const stripped = String(raw).replace(/[（(][^()（）]+[)）]\s*$/, "").trim();
    return stripped || raw;
  }

  function defaultTargetProject() {
    const groups = getTargetGroups();
    const cur = modalState.targetProject;
    if (cur && cur.indexOf("__new__:") === 0 && cur.slice(8).trim()) return cur;
    const all = groups.formal.concat(groups.others);
    if (cur && all.some(function (p) { return p.project === cur; })) return cur;
    const otherFormal = groups.formal.find(function (p) { return p.project !== modalState.projectKey; });
    if (otherFormal) return otherFormal.project;
    if (groups.formal[0]) return groups.formal[0].project;
    const otherAny = groups.others.find(function (p) { return p.project !== modalState.projectKey; });
    return otherAny ? otherAny.project : (groups.others[0] ? groups.others[0].project : "");
  }

  function collectDraftNewNames() {
    const out = [];
    const seen = new Set();
    const add = function (raw) {
      const s = String(raw || "").trim();
      if (!s) return;
      const nm = s.indexOf("__new__:") === 0 ? s.slice(8).trim() : s;
      if (nm && !seen.has(nm.toLowerCase())) {
        seen.add(nm.toLowerCase());
        out.push(nm);
      }
    };
    if (modalState.memDraftNewNames) modalState.memDraftNewNames.forEach(add);
    if (modalState.memBatchTarget && modalState.memBatchTarget.indexOf("__new__:") === 0) add(modalState.memBatchTarget);
    if (modalState.targetProject && modalState.targetProject.indexOf("__new__:") === 0) add(modalState.targetProject);
    Object.values(modalState.memPlanById || {}).forEach(function (p) {
      if (p && p.suggestedNew) add(p.suggestedNew);
      if (p && p.selectedValue && p.selectedValue.indexOf("__new__:") === 0) add(p.selectedValue);
    });
    const plan = currentAiPlan();
    if (plan && Array.isArray(plan.turns)) {
      plan.turns.forEach(function (t) {
        if (t && t.suggested_new_project) add(t.suggested_new_project);
        if (t && t.selectedValue && t.selectedValue.indexOf("__new__:") === 0) add(t.selectedValue);
      });
    }
    if (modalState.batchAiPlan && Array.isArray(modalState.batchAiPlan.items)) {
      modalState.batchAiPlan.items.forEach(function (it) {
        if (it && it.suggested_new_project) add(it.suggested_new_project);
        if (it && it.selectedValue && it.selectedValue.indexOf("__new__:") === 0) add(it.selectedValue);
      });
    }
    return out;
  }

  function renderSearchablePicker(opts) {
    if (E.pmPicker && typeof E.pmPicker.renderTrigger === "function") {
      return E.pmPicker.renderTrigger(Object.assign({ draftNewNames: collectDraftNewNames(), allowNew: true }, opts || {}));
    }
    return `<select class="compact-select">${renderTargetOptionsHtml(opts && opts.value)}</select>`;
  }

  function filteredBlocks() {
    const q = (modalState.blockQuery || "").trim().toLowerCase();
    if (!q) return modalState.blocks;
    return modalState.blocks.filter(function (b) {
      const hay = [b.title, b.block_id, b.origin_workspace_name, b.origin_workspace_path, b.adapter].join(" ").toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }

  function currentBlock() {
    return modalState.blocks.find(function (b) { return b.block_id === modalState.selectedBlockId; }) || null;
  }

  function currentAiPlan() {
    if (!modalState.selectedBlockId) return null;
    return modalState.aiPlansByBlock[modalState.selectedBlockId] || null;
  }

  function isAiClassifiedMode() {
    return !!(modalState.aiActiveView && currentAiPlan());
  }

  function isBatchAiMode() {
    return !!(modalState.batchAiView && (modalState.batchAiPlan || modalState.batchAiLoading || modalState.batchAiError));
  }

  function isRailVisible() {
    if (modalState.railOpen === true) return true;
    if (modalState.railOpen === false) return false;
    if (modalState.blocks.length <= 1) return false;
    if (isAiClassifiedMode() || modalState.aiLoading || isBatchAiMode()) return false;
    return true;
  }

  function renderTargetOptionsHtml(selectedVal) {
    const groups = getTargetGroups();
    const fmtOpt = function (p) {
      return `<option value="${esc(p.project)}" ${p.project === selectedVal ? "selected" : ""}>${esc(formatProjectOptionLabel(p))}</option>`;
    };
    const parts = [];
    if (groups.formal.length) {
      parts.push('<optgroup label="★ 正式项目">' + groups.formal.map(fmtOpt).join("") + "</optgroup>");
    }
    if (groups.others.length) {
      parts.push('<optgroup label="待确认 / 其他项目">' + groups.others.map(fmtOpt).join("") + "</optgroup>");
    }
    if (!parts.length) return '<option value="">暂无可选目标项目</option>';
    return parts.join("");
  }

  function renderAssignOptionsHtml(selectedVal, suggestedNew, fallbackLabel) {
    const sel = selectedVal || "__keep__";
    const groups = getTargetGroups();
    const parts = [];
    parts.push(`<option value="__keep__" ${sel === "__keep__" ? "selected" : ""}>— 保留在原项目（不移动） —</option>`);
    const newNames = new Set();
    if (suggestedNew) newNames.add(suggestedNew);
    if (sel.indexOf("__new__:") === 0) newNames.add(sel.slice(8));
    newNames.forEach(function (nm) {
      if (!nm) return;
      const nv = "__new__:" + nm;
      parts.push(`<option value="${esc(nv)}" ${sel === nv ? "selected" : ""}>✨ 新建正式项目「${esc(nm)}」并归入</option>`);
    });
    const fmtOpt = function (p) {
      return `<option value="${esc(p.project)}" ${p.project === sel ? "selected" : ""}>${esc(formatProjectOptionLabel(p))}</option>`;
    };
    if (groups.formal.length) {
      parts.push('<optgroup label="★ 正式项目">' + groups.formal.map(fmtOpt).join("") + "</optgroup>");
    }
    if (groups.others.length) {
      parts.push('<optgroup label="待确认 / 其他项目">' + groups.others.map(fmtOpt).join("") + "</optgroup>");
    }
    const knownKeys = new Set(groups.formal.concat(groups.others).map(function (p) { return p.project; }));
    if (sel && sel !== "__keep__" && sel.indexOf("__new__:") !== 0 && !knownKeys.has(sel)) {
      parts.push(`<option value="${esc(sel)}" selected>${esc(fallbackLabel || sel)}</option>`);
    }
    return parts.join("");
  }

  function formatOrdinalRanges(ordinals) {
    if (!Array.isArray(ordinals) || !ordinals.length) return "";
    const sorted = ordinals.slice().sort(function (a, b) { return a - b; });
    const spans = [];
    let s = sorted[0], prev = sorted[0];
    for (let i = 1; i < sorted.length; i++) {
      if (sorted[i] <= prev + 1) {
        prev = sorted[i];
      } else {
        spans.push(s === prev ? "#" + s : "#" + s + "~#" + prev);
        s = sorted[i];
        prev = sorted[i];
      }
    }
    spans.push(s === prev ? "#" + s : "#" + s + "~#" + prev);
    if (spans.length <= 3) return spans.join("、");
    return spans.slice(0, 2).join("、") + " 等 " + spans.length + " 处";
  }

  function confBadgeInfo(conf) {
    const n = Math.round((Number(conf) || 0) * 100);
    if (n >= 85) return { cls: "is-high", text: "高 " + n + "%" };
    if (n >= 65) return { cls: "is-mid", text: "中 " + n + "%" };
    return { cls: "is-low", text: "低 " + n + "%" };
  }

  function computeColorMapForTurns(turns) {
    const map = {};
    let idx = 0;
    (turns || []).forEach(function (t) {
      const k = t.selectedValue || "__keep__";
      if (!k || k === "__keep__" || k === modalState.projectKey) {
        map[k] = AI_NEUTRAL_COLOR;
      } else if (!map[k]) {
        map[k] = AI_COLORS[idx % AI_COLORS.length];
        idx += 1;
      }
    });
    return map;
  }

  function computeDisplayGroups(plan, viewMode) {
    const turns = (plan && Array.isArray(plan.turns)) ? plan.turns : [];
    const colorMap = computeColorMapForTurns(turns);
    const groups = [];

    if (viewMode === "timeline") {
      turns.forEach(function (t) {
        const val = t.selectedValue || "__keep__";
        if (groups.length && groups[groups.length - 1].selectedValue === val) {
          groups[groups.length - 1].turns.push(t);
        } else {
          groups.push({
            groupKey: "tl-" + (groups.length + 1) + "-" + val,
            selectedValue: val,
            turns: [t],
          });
        }
      });
    } else {
      // Group by target project (directly previews the exact final project buckets!)
      const byVal = {};
      turns.forEach(function (t) {
        const val = t.selectedValue || "__keep__";
        if (!byVal[val]) {
          byVal[val] = {
            groupKey: "proj-" + val,
            selectedValue: val,
            turns: [],
          };
          groups.push(byVal[val]);
        }
        byVal[val].turns.push(t);
      });
      // Keep "__keep__" at the end so actionable moves appear first
      groups.sort(function (a, b) {
        const aKeep = !a.selectedValue || a.selectedValue === "__keep__" || a.selectedValue === modalState.projectKey;
        const bKeep = !b.selectedValue || b.selectedValue === "__keep__" || b.selectedValue === modalState.projectKey;
        if (aKeep !== bKeep) return aKeep ? 1 : -1;
        return 0;
      });
    }

    return groups.map(function (g) {
      const val = g.selectedValue || "__keep__";
      const isKeep = !val || val === "__keep__" || val === modalState.projectKey;
      const isNew = val.indexOf("__new__:") === 0;
      const tgtKey = isNew ? val.slice(8).trim() : (isKeep ? "" : val);
      const ords = [];
      let skillCount = 0, platformCount = 0, opsCount = 0;
      let checkedTurns = 0;
      const checkedOrds = [];
      let suggestedNew = "";
      g.turns.forEach(function (t) {
        (t.ordinals || []).forEach(function (o) { ords.push(o); });
        if (t.scope_type === "business_skill") skillCount += 1;
        else if (t.scope_type === "platform_core") platformCount += 1;
        else if (t.scope_type === "ops_env") opsCount += 1;
        if (t.suggested_new_project && !suggestedNew) suggestedNew = t.suggested_new_project;
        if (t.checked && !isKeep) {
          checkedTurns += 1;
          (t.ordinals || []).forEach(function (o) { checkedOrds.push(o); });
        }
      });
      const uniqOrds = Array.from(new Set(ords)).sort(function (a, b) { return a - b; });
      const uniqCheckedOrds = Array.from(new Set(checkedOrds)).sort(function (a, b) { return a - b; });
      const defaultTitle = g.turns[0] ? (g.turns[0].topic_title || g.turns[0].user_excerpt || "") : "";
      const title = (plan.groupTitles && plan.groupTitles[g.groupKey] != null)
        ? plan.groupTitles[g.groupKey]
        : (g.turns.length > 1 ? defaultTitle + " 等" + g.turns.length + "轮" : defaultTitle);
      return {
        groupKey: g.groupKey,
        selectedValue: val,
        isKeep: isKeep,
        isNew: isNew,
        targetProject: tgtKey,
        shortName: isKeep ? "留在原项目" : (isNew ? tgtKey : findProjectShortName(tgtKey)),
        suggestedNew: suggestedNew,
        color: colorMap[val] || AI_NEUTRAL_COLOR,
        turns: g.turns,
        ordinals: uniqOrds,
        checkedOrds: uniqCheckedOrds,
        messageCount: uniqOrds.length,
        turnCount: g.turns.length,
        checkedTurnCount: checkedTurns,
        allChecked: !isKeep && checkedTurns === g.turns.length && g.turns.length > 0,
        skillCount: skillCount,
        platformCount: platformCount,
        opsCount: opsCount,
        title: title,
      };
    });
  }

  function buildExecutionPayload(plan, viewMode, onlyGroupKey) {
    const displayGroups = computeDisplayGroups(plan, viewMode);
    const out = [];
    let totalMsgs = 0;
    displayGroups.forEach(function (g) {
      if (onlyGroupKey && g.groupKey !== onlyGroupKey) return;
      if (g.isKeep || !g.targetProject || !g.checkedOrds.length) return;
      out.push({
        target_project: g.targetProject,
        display_name: g.shortName,
        create_new_project: g.isNew,
        new_project_name: g.isNew ? g.targetProject : "",
        ordinals: g.checkedOrds,
        title: String(g.title || "").trim().slice(0, 160),
      });
      totalMsgs += g.checkedOrds.length;
    });
    return { groups: out, totalMessages: totalMsgs };
  }

  function renderRawMessageCard(m, canWrite, fullIdx) {
    const ri = roleInfo(m.role);
    const checked = modalState.selectedOrds.has(m.ordinal);
    const isAnchor = modalState.anchorOrd === m.ordinal;
    const rawText = String(m.content || "");
    const metaTag = detectMetaTag(rawText);
    const expanded = modalState.expandedOrds.has(m.ordinal);

    if (metaTag && !expanded) {
      return `<article class="pm-msg-card is-meta-folded ${checked ? "is-selected" : ""}" data-ord="${m.ordinal}">
        <div class="pm-msg-head">
          <div class="pm-msg-head-left">
            ${canWrite ? `<input type="checkbox" class="pm-msg-chk" data-ord="${m.ordinal}" ${checked ? "checked" : ""} aria-label="选择消息 #${m.ordinal}" />` : ""}
            <span class="pm-msg-ord">#${m.ordinal}</span>
            <span class="pm-msg-time">系统上下文标签（${esc(metaTag)}）</span>
          </div>
          <div class="pm-msg-tools">
            <button type="button" class="pm-msg-tool-btn" data-pms-act="toggle-expand" data-ord="${m.ordinal}">展开原文</button>
          </div>
        </div>
      </article>`;
    }

    const isLong = rawText.length > TRUNCATE_LEN;
    const displayText = isLong && !expanded ? rawText.slice(0, 1400) + "\n…（内容较长，点击下方展开全文）" : rawText;
    const atts = Array.isArray(m.attachments) ? m.attachments : [];
    return `<article class="pm-msg-card ${ri.cardCls} ${checked ? "is-selected" : ""} ${isAnchor ? "is-anchor" : ""}" data-ord="${m.ordinal}">
      <div class="pm-msg-head">
        <div class="pm-msg-head-left">
          ${canWrite ? `<input type="checkbox" class="pm-msg-chk" data-ord="${m.ordinal}" ${checked ? "checked" : ""} aria-label="选择消息 #${m.ordinal}" />` : ""}
          <span class="pm-msg-ord">#${m.ordinal}</span>
          <span class="pm-msg-role ${ri.cls}">${esc(ri.label)}</span>
          ${m.recorded_at ? `<span class="pm-msg-time">${esc(fmtTime(m.recorded_at))}</span>` : ""}
          ${atts.length ? `<span class="pm-mini-chip">🖼 附件 ×${atts.length}</span>` : ""}
          ${isAnchor ? '<span class="pm-status-badge pm-status-ignored">起点</span>' : ""}
        </div>
        ${canWrite ? `<div class="pm-msg-tools">
          ${metaTag ? `<button type="button" class="pm-msg-tool-btn" data-pms-act="toggle-expand" data-ord="${m.ordinal}">折叠标签</button>` : ""}
          ${String(m.role || "").toLowerCase() === "user" && !metaTag && fullIdx >= 0 ? `<button type="button" class="pm-msg-tool-btn" data-pms-act="select-turn" data-idx="${fullIdx}">选本轮</button>` : ""}
          <button type="button" class="pm-msg-tool-btn ${isAnchor ? "is-anchor-btn" : ""}" data-pms-act="set-anchor" data-ord="${m.ordinal}">${isAnchor ? "取消起点" : "设起点"}</button>
          ${modalState.anchorOrd != null && !isAnchor ? `<button type="button" class="pm-msg-tool-btn" data-pms-act="select-to-anchor" data-ord="${m.ordinal}">选到此条</button>` : ""}
        </div>` : ""}
      </div>
      <div class="pm-msg-body">${esc(displayText)}</div>
      ${isLong ? `<div class="pm-msg-expand"><button type="button" class="btn btn-ghost btn-sm" data-pms-act="toggle-expand" data-ord="${m.ordinal}">${expanded ? "收起长内容" : "展开全文 (" + rawText.length + " 字)"}</button></div>` : ""}
    </article>`;
  }

  function renderTurnCardInGroup(turn, msgByOrd, plan, canWrite) {
    const sb = scopeBadgeInfo(turn.scope_type);
    const cb = confBadgeInfo(turn.confidence);
    const isKeep = !turn.selectedValue || turn.selectedValue === "__keep__" || turn.selectedValue === modalState.projectKey;
    const showFullRaw = modalState.aiDensity === "full" || (plan.expandedTurns && plan.expandedTurns.has(turn.turn_id));

    const turnMsgs = (turn.ordinals || []).map(function (o) { return msgByOrd[o]; }).filter(Boolean);
    const substantiveUsers = turnMsgs.filter(function (m) { return String(m.role || "").toLowerCase() === "user" && !detectMetaTag(m.content); });
    const asstMsgs = turnMsgs.filter(function (m) { return String(m.role || "").toLowerCase() === "assistant" && String(m.content || "").trim(); });

    let contentHtml = "";
    if (showFullRaw && turnMsgs.length) {
      contentHtml = `<div class="pm-turn-raw-list">
        ${turnMsgs.map(function (m) { return renderRawMessageCard(m, false, -1); }).join("")}
      </div>`;
      if (modalState.aiDensity !== "full") {
        contentHtml += `<div class="pm-turn-expand-bar">
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="toggle-turn-raw" data-turn-id="${turn.turn_id}">▴ 收起回问答精华</button>
        </div>`;
      }
    } else {
      const userBody = substantiveUsers.length
        ? substantiveUsers.map(function (m) { return String(m.content || ""); }).join("\n")
        : (turn.user_excerpt || "[用户消息]");
      const asstBody = asstMsgs.length
        ? String(asstMsgs[asstMsgs.length - 1].content || "")
        : (turn.assistant_excerpt || "");
      const uTrim = userBody.length > 650 ? userBody.slice(0, 650) + "…" : userBody;
      const aTrim = asstBody.length > 800 ? asstBody.slice(0, 800) + "…" : asstBody;
      contentHtml = `<div class="pm-turn-qa">
        ${uTrim ? `<div class="pm-turn-bubble is-user">
          <div class="pm-turn-bubble-head"><span class="pm-msg-role is-user">用户提问</span>${substantiveUsers[0] ? `<span class="pm-msg-ord">#${substantiveUsers[0].ordinal}</span>` : ""}</div>
          <div class="pm-turn-bubble-text">${esc(uTrim)}</div>
        </div>` : ""}
        ${aTrim ? `<div class="pm-turn-bubble is-asst">
          <div class="pm-turn-bubble-head"><span class="pm-msg-role is-assistant">助手最终结论</span>${asstMsgs.length ? `<span class="pm-msg-ord">#${asstMsgs[asstMsgs.length - 1].ordinal}</span>` : ""}${asstMsgs.length > 1 ? `<span class="pm-msg-time">共 ${asstMsgs.length} 条回复</span>` : ""}</div>
          <div class="pm-turn-bubble-text">${esc(aTrim)}</div>
        </div>` : ""}
      </div>`;
      if (turnMsgs.length > 2 || userBody.length > 650 || asstBody.length > 800) {
        contentHtml += `<div class="pm-turn-expand-bar">
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="toggle-turn-raw" data-turn-id="${turn.turn_id}">▸ 展开本轮全部 ${turn.message_count} 条原始消息</button>
          <span class="pm-msg-time">消息 #${turn.start_ordinal}~#${turn.end_ordinal}</span>
        </div>`;
      }
    }

    return `<div class="pm-turn-card ${turn.scope_type === "business_skill" ? "is-skill" : ""}" data-turn-id="${turn.turn_id}">
      <div class="pm-turn-head">
        <div class="pm-turn-head-left">
          ${canWrite ? `<input type="checkbox" class="pm-turn-chk" data-turn-id="${turn.turn_id}" ${turn.checked && !isKeep ? "checked" : ""} ${isKeep ? "disabled" : ""} aria-label="勾选第 ${turn.turn_id} 轮" />` : ""}
          <span class="pm-turn-id">T${turn.turn_id < 10 ? "0" + turn.turn_id : turn.turn_id}</span>
          <span class="pm-ai-range">#${turn.start_ordinal}~#${turn.end_ordinal} · ${turn.message_count}条</span>
          <span class="pm-scope-badge ${sb.cls}">${esc(sb.label)}</span>
          <span class="pm-turn-topic">${esc(turn.topic_title || "")}</span>
          ${turn.affected_skill_or_module ? `<span class="pm-skill-module-chip" title="可能影响的业务Skill或模块">🎯 ${esc(turn.affected_skill_or_module)}</span>` : ""}
          <span class="pm-ai-conf ${cb.cls}">${esc(cb.text)}</span>
          ${turn.first_at ? `<span class="pm-msg-time">${esc(fmtTime(turn.first_at))}</span>` : ""}
        </div>
        ${canWrite ? `<div class="pm-turn-head-right">
          <span class="pm-turn-reassign-lbl">改归属→</span>
          ${renderSearchablePicker({
            ctx: "ai-turn",
            itemId: turn.turn_id,
            value: turn.selectedValue,
            mode: "turn",
            keepLabel: "留在原项目",
            fallbackLabel: turn.target_display_name || "",
            className: "pm-turn-reassign",
            ariaLabel: "修改第 " + turn.turn_id + " 轮归属项目",
          })}
        </div>` : ""}
      </div>
      ${turn.reason ? `<div class="pm-turn-reason">判断依据：${esc(turn.reason)}</div>` : ""}
      ${contentHtml}
    </div>`;
  }

  function renderClassifiedWorkspaceHtml(plan, canWrite, totalAll) {
    const displayGroups = computeDisplayGroups(plan, modalState.aiViewMode);
    const execPayload = buildExecutionPayload(plan, modalState.aiViewMode, null);
    const remainingAfter = Math.max(0, (plan.total_messages || totalAll) - execPayload.totalMessages);
    const elapsedSec = ((Number(plan.elapsed_ms) || 0) / 1000).toFixed(1);
    const showHint = !!(modalState.aiHintOpen || modalState.aiHint);

    const msgByOrd = {};
    modalState.messages.forEach(function (m) { msgByOrd[m.ordinal] = m; });

    const jumpPillsHtml = displayGroups.map(function (g) {
      return `<button type="button" class="pm-ai-jump-pill" style="--pm-ai-color:${g.color}" data-pms-act="jump-group" data-grp-key="${esc(g.groupKey)}">
        <span class="pm-ai-color-dot" style="--pm-ai-color:${g.color}"></span>
        <span>${g.isNew ? "✨新建 " : ""}${esc(g.shortName)} · ${g.messageCount}条 (${g.turnCount}轮)</span>
      </button>`;
    }).join("");

    const dockHtml = `<div class="pm-ai-dock">
      <div class="pm-ai-dock-row">
        <div class="pm-ai-dock-left">
          <div class="pm-seg-switch" role="tablist" aria-label="分类视图">
            <button type="button" class="pm-seg-switch-btn ${modalState.aiViewMode === "by_project" ? "is-active" : ""}" data-pms-act="set-ai-view" data-val="by_project">📂 按归属项目分组</button>
            <button type="button" class="pm-seg-switch-btn ${modalState.aiViewMode === "timeline" ? "is-active" : ""}" data-pms-act="set-ai-view" data-val="timeline">🕒 按时间线分段</button>
          </div>
          <div class="pm-seg-switch" role="tablist" aria-label="内容展开">
            <button type="button" class="pm-seg-switch-btn ${modalState.aiDensity === "digest" ? "is-active" : ""}" data-pms-act="set-ai-density" data-val="digest">💬 问答精华</button>
            <button type="button" class="pm-seg-switch-btn ${modalState.aiDensity === "full" ? "is-active" : ""}" data-pms-act="set-ai-density" data-val="full">📜 全部原文</button>
          </div>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="ai-toggle-hint">${showHint ? "收起规则" : "+ 补充规则重判"}</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="ai-exit">返回原始消息流</button>
        </div>
        <div class="pm-ai-dock-right">
          ${canWrite ? `<button type="button" class="btn btn-primary btn-sm" data-pms-act="ai-exec-all" ${modalState.submitting || !execPayload.groups.length ? "disabled" : ""}>${modalState.submitting ? "正在落库…" : "🚀 一键执行拆分落库（" + execPayload.groups.length + " 组 · " + execPayload.totalMessages + " 条" + (remainingAfter ? "，留原 " + remainingAfter + " 条" : "") + "）"}</button>` : ""}
        </div>
      </div>
      <div class="pm-ai-jump-strip">
        <div class="pm-ai-jump-pills">${jumpPillsHtml}</div>
        <span class="pm-ai-meta-tag">${esc(plan.model || "LLM")} · ${elapsedSec}s · ${plan.total_turns}轮/${plan.total_messages}条</span>
      </div>
      ${showHint ? `<div class="pm-ai-hint-bar">
        <input type="text" id="pm-ai-hint" class="pm-ai-hint-input" value="${esc(modalState.aiHint)}" maxlength="300" placeholder="输入你的业务区分规则后回车重判（例：美客多/各平台日发货口径归「总日发货」，WB/Ozon 利润异常归「wb-俄罗斯API」）" />
        <button type="button" class="btn btn-primary btn-sm" data-pms-act="ai-reclassify" ${modalState.submitting ? "disabled" : ""}>按规则重判</button>
      </div>` : ""}
    </div>`;

    const groupsHtml = displayGroups.map(function (g) {
      const collapsed = plan.collapsedGroups && plan.collapsedGroups.has(g.groupKey);
      const rangeStr = formatOrdinalRanges(g.ordinals);
      const scopeBadges = [];
      if (g.skillCount > 0) scopeBadges.push(`<span class="pm-scope-badge is-skill">🧩 含 ${g.skillCount} 轮业务口径/Skill</span>`);
      if (g.platformCount > 0) scopeBadges.push(`<span class="pm-scope-badge is-platform">⚙ ${g.platformCount} 轮平台底座</span>`);
      if (g.opsCount > 0) scopeBadges.push(`<span class="pm-scope-badge is-ops">🖥 ${g.opsCount} 轮系统运维</span>`);

      return `<section class="pm-grp-card ${g.isKeep ? "is-keep" : ""}" style="--pm-ai-color:${g.color}" data-grp-key="${esc(g.groupKey)}">
        <header class="pm-grp-head">
          <div class="pm-grp-head-top">
            <div class="pm-grp-head-left">
              ${canWrite ? `<input type="checkbox" class="pm-grp-chk" data-grp-key="${esc(g.groupKey)}" ${g.allChecked ? "checked" : ""} ${g.isKeep ? "disabled" : ""} aria-label="勾选整组 ${esc(g.shortName)}" />` : ""}
              <span class="pm-ai-color-dot" style="--pm-ai-color:${g.color}"></span>
              ${renderSearchablePicker({
                ctx: "ai-grp",
                itemId: g.groupKey,
                value: g.selectedValue,
                mode: "turn",
                keepLabel: "留在原项目",
                fallbackLabel: g.shortName || "",
                disabled: !canWrite,
                className: "pm-grp-target-select",
                ariaLabel: "整组目标项目",
              })}
              <input type="text" class="pm-grp-title-input" data-grp-title="${esc(g.groupKey)}" value="${esc(g.title)}" maxlength="160" placeholder="拆分后会话片段标题" ${!canWrite || g.isKeep ? "disabled" : ""} />
            </div>
            <div class="pm-grp-head-right">
              ${canWrite && !g.isKeep && g.checkedOrds.length ? `<button type="button" class="btn btn-sm" data-pms-act="ai-exec-group" data-grp-key="${esc(g.groupKey)}" ${modalState.submitting ? "disabled" : ""}>仅拆此组 (${g.checkedOrds.length}条)</button>` : ""}
              <button type="button" class="btn btn-ghost btn-sm" data-pms-act="toggle-grp-collapse" data-grp-key="${esc(g.groupKey)}">${collapsed ? "展开 (" + g.turnCount + "轮) ▾" : "收起 ▴"}</button>
            </div>
          </div>
          <div class="pm-grp-meta-row">
            <span class="pm-ai-range">${esc(rangeStr)}</span>
            <span><strong>${g.messageCount}</strong> 条消息 · <strong>${g.turnCount}</strong> 轮对话</span>
            ${scopeBadges.join("")}
          </div>
        </header>
        ${collapsed ? "" : `<div class="pm-grp-body">
          ${g.turns.map(function (t) { return renderTurnCardInGroup(t, msgByOrd, plan, canWrite); }).join("")}
        </div>`}
      </section>`;
    }).join("");

    return dockHtml + `<div id="pm-sess-msgs-scroll" class="pm-sess-msgs">${groupsHtml}</div>`;
  }

  function computeBatchBlockGroups(plan) {
    const items = (plan && Array.isArray(plan.items)) ? plan.items : [];
    const colorMap = {};
    let colorIdx = 0;
    const byVal = {};
    const groups = [];

    items.forEach(function (it) {
      const val = it.selectedValue || "__keep__";
      const isKeep = !val || val === "__keep__" || val === modalState.projectKey;
      if (isKeep) {
        colorMap[val] = AI_NEUTRAL_COLOR;
      } else if (!colorMap[val]) {
        colorMap[val] = AI_COLORS[colorIdx % AI_COLORS.length];
        colorIdx += 1;
      }
      if (!byVal[val]) {
        byVal[val] = { groupKey: "bproj-" + val, selectedValue: val, items: [] };
        groups.push(byVal[val]);
      }
      byVal[val].items.push(it);
    });

    groups.sort(function (a, b) {
      const aKeep = !a.selectedValue || a.selectedValue === "__keep__" || a.selectedValue === modalState.projectKey;
      const bKeep = !b.selectedValue || b.selectedValue === "__keep__" || b.selectedValue === modalState.projectKey;
      if (aKeep !== bKeep) return aKeep ? 1 : -1;
      return b.items.length - a.items.length;
    });

    return groups.map(function (g) {
      const val = g.selectedValue || "__keep__";
      const isKeep = !val || val === "__keep__" || val === modalState.projectKey;
      const isNew = val.indexOf("__new__:") === 0;
      const tgtKey = isNew ? val.slice(8).trim() : (isKeep ? "" : val);
      let checkedCnt = 0;
      let totalMsgs = 0;
      let skillCnt = 0, platformCnt = 0, opsCnt = 0, mixedCnt = 0;
      g.items.forEach(function (it) {
        totalMsgs += Number(it.message_count || 0);
        if (it.scope_type === "business_skill") skillCnt += 1;
        else if (it.scope_type === "platform_core") platformCnt += 1;
        else if (it.scope_type === "ops_env") opsCnt += 1;
        if (it.is_mixed) mixedCnt += 1;
        if (it.checked && !isKeep) checkedCnt += 1;
      });
      return {
        groupKey: g.groupKey,
        selectedValue: val,
        isKeep: isKeep,
        isNew: isNew,
        targetProject: tgtKey,
        shortName: isKeep ? "留在原项目" : (isNew ? tgtKey : findProjectShortName(tgtKey)),
        color: colorMap[val] || AI_NEUTRAL_COLOR,
        items: g.items,
        blockCount: g.items.length,
        checkedCount: checkedCnt,
        allChecked: !isKeep && checkedCnt === g.items.length && g.items.length > 0,
        totalMessages: totalMsgs,
        skillCount: skillCnt,
        platformCount: platformCnt,
        opsCount: opsCnt,
        mixedCount: mixedCnt,
      };
    });
  }

  function buildBatchBlocksExecOps(plan, onlyGroupKey) {
    const groups = computeBatchBlockGroups(plan);
    const ops = [];
    let movedBlocks = 0;
    let activeGroups = 0;
    groups.forEach(function (g) {
      if (onlyGroupKey && g.groupKey !== onlyGroupKey) return;
      if (g.isKeep || !g.targetProject) return;
      let grpMoved = 0;
      g.items.forEach(function (it) {
        if (!it.checked) return;
        ops.push({
          block_id: it.block_id,
          action: g.isNew ? "create_and_move" : "move",
          target_project: g.targetProject,
          create_new_project: g.isNew,
          new_project_name: g.isNew ? g.targetProject : "",
        });
        movedBlocks += 1;
        grpMoved += 1;
      });
      if (grpMoved > 0) activeGroups += 1;
    });
    return { operations: ops, movedBlocks: movedBlocks, groupCount: activeGroups };
  }

  function renderBatchBlockCardHtml(it, accentColor, canWrite) {
    const sb = scopeBadgeInfo(it.scope_type);
    const cb = confBadgeInfo(it.confidence);
    const isKeep = !it.selectedValue || it.selectedValue === "__keep__" || it.selectedValue === modalState.projectKey;
    return `<article class="pm-blk-triage-card ${it.is_mixed ? "is-mixed" : ""} ${isKeep ? "is-keep" : ""}" style="--pm-ai-color:${accentColor}" data-bid="${esc(it.block_id)}">
      <div class="pm-blk-triage-head">
        <div class="pm-blk-triage-left">
          ${canWrite ? `<input type="checkbox" class="pm-bitem-chk" data-bid="${esc(it.block_id)}" ${it.checked && !isKeep ? "checked" : ""} ${isKeep ? "disabled" : ""} aria-label="勾选会话 ${esc(it.title || it.block_id)}" />` : ""}
          <button type="button" class="pm-blk-triage-title" data-pms-act="batch-open-block" data-bid="${esc(it.block_id)}" title="点击进入该会话查看详情或按轮细拆">${esc(it.title || it.block_id)}</button>
        </div>
        <div class="pm-blk-triage-right">
          ${canWrite ? `<span class="pm-turn-reassign-lbl">改归属→</span>
          ${renderSearchablePicker({
            ctx: "batch-item",
            itemId: it.block_id,
            value: it.selectedValue,
            mode: "turn",
            keepLabel: "留在原项目",
            fallbackLabel: it.target_display_name || "",
            className: "pm-turn-reassign",
            ariaLabel: "修改会话归属项目",
          })}` : ""}
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-open-block" data-bid="${esc(it.block_id)}" title="进入单会话视图查看消息或按轮 AI 拆分">${it.is_mixed ? "✂ 进会话细拆" : "查看 →"}</button>
        </div>
      </div>
      <div class="pm-blk-triage-meta">
        <span><strong>${esc(it.message_count || 0)}</strong> 消息 · <strong>${esc(it.turn_count || 0)}</strong> 轮</span>
        ${it.observed_last_at ? `<span>${esc(shortDate(it.observed_last_at))}</span>` : ""}
        ${it.origin_workspace_name ? `<span>📁 ${esc(it.origin_workspace_name)}</span>` : ""}
        <code>${esc(it.adapter || "codex")}</code>
        <span class="pm-scope-badge ${sb.cls}">${esc(sb.label)}</span>
        ${it.is_mixed ? '<span class="pm-status-badge pm-status-maintenance" title="AI 检测到本会话可能包含多个不相关主题，可点右侧「进会话细拆」做按轮拆分">⚠ 多主题·可细拆</span>' : ""}
        ${it.affected_skill_or_module ? `<span class="pm-skill-module-chip">🎯 ${esc(it.affected_skill_or_module)}</span>` : ""}
        <span class="pm-ai-conf ${cb.cls}">${esc(cb.text)}</span>
      </div>
      ${it.reason ? `<div class="pm-turn-reason">✨ AI 依据：${esc(it.reason)}</div>` : ""}
      ${it.user_excerpt ? `<div class="pm-blk-triage-excerpt">首条提问：${esc(it.user_excerpt)}</div>` : ""}
    </article>`;
  }

  function renderBatchBlocksWorkbenchHtml(canWrite) {
    const plan = modalState.batchAiPlan;
    const showHint = !!(modalState.batchAiHintOpen || modalState.batchAiHint);

    if (modalState.batchAiLoading) {
      const selN = modalState.checkedBlockIds.size || modalState.blocks.length;
      return `<div class="pm-sess-reader-head">
        <div class="pm-sess-reader-top">
          <div class="pm-sess-reader-info">
            <h3 class="pm-sess-reader-title">✨ 项目级批量 AI 会话分类</h3>
            <div class="pm-sess-reader-meta"><span>正在批量分析 <strong>${selN}</strong> 段会话的项目归属…</span></div>
          </div>
          <div class="pm-sess-reader-actions">
            <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-ai-exit">返回单会话</button>
          </div>
        </div>
      </div>
      <div class="pm-ai-loading-banner" style="margin:14px 16px">
        <div style="display:flex;align-items:center;gap:10px">
          <span class="pm-ai-spinner" aria-hidden="true"></span>
          <span><strong>✨ AI（${modalState.aiModelMode === "fast" ? "极速模式" : "精准模式 deepseek-chat"}）${esc(modalState.batchAiProgress || ("正在批量分类 " + selN + " 段会话…"))}</strong> 逐段判别归属并标出多主题会话</span>
        </div>
      </div>`;
    }

    if (modalState.batchAiError && !plan) {
      return `<div class="pm-sess-reader-head">
        <div class="pm-sess-reader-top">
          <div class="pm-sess-reader-info">
            <h3 class="pm-sess-reader-title">✨ 项目级批量 AI 会话分类</h3>
          </div>
          <div class="pm-sess-reader-actions">
            <button type="button" class="btn btn-primary btn-sm" data-pms-act="batch-ai-reclassify">重试</button>
            <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-ai-exit">返回单会话</button>
          </div>
        </div>
      </div>
      <div class="pm-ai-loading-banner" style="margin:14px 16px;background:color-mix(in srgb, var(--danger) 8%, var(--surface-solid));border-color:var(--danger)">
        <span style="color:var(--danger);font-weight:650">批量 AI 分类失败：${esc(modalState.batchAiError)}</span>
      </div>`;
    }

    if (!plan) return "";

    const groups = computeBatchBlockGroups(plan);
    const execInfo = buildBatchBlocksExecOps(plan, null);
    const totalAnalyzed = (plan.items || []).length;
    const remainingCount = Math.max(0, totalAnalyzed - execInfo.movedBlocks);
    const elapsedSec = ((Number(plan.elapsed_ms) || 0) / 1000).toFixed(1);

    const jumpPillsHtml = groups.map(function (g) {
      return `<button type="button" class="pm-ai-jump-pill" style="--pm-ai-color:${g.color}" data-pms-act="batch-jump-group" data-grp-key="${esc(g.groupKey)}">
        <span class="pm-ai-color-dot" style="--pm-ai-color:${g.color}"></span>
        <span>${g.isNew ? "✨新建 " : ""}${esc(g.shortName)} · ${g.blockCount}段</span>
      </button>`;
    }).join("");

    const dockHtml = `<div class="pm-ai-dock">
      <div class="pm-ai-dock-row">
        <div class="pm-ai-dock-left">
          <div class="pm-seg-switch" role="tablist" aria-label="批量分类视图">
            <button type="button" class="pm-seg-switch-btn ${modalState.batchAiViewMode !== "list" ? "is-active" : ""}" data-pms-act="set-batch-ai-view" data-val="by_project">📂 按归属项目分组</button>
            <button type="button" class="pm-seg-switch-btn ${modalState.batchAiViewMode === "list" ? "is-active" : ""}" data-pms-act="set-batch-ai-view" data-val="list">📋 全部会话列表</button>
          </div>
          <select id="pm-ai-model-mode" class="pm-ai-model-select" aria-label="AI 分类精度" ${modalState.batchAiLoading ? "disabled" : ""}>
            <option value="accurate" ${modalState.aiModelMode !== "fast" ? "selected" : ""}>精准模式 (deepseek-chat)</option>
            <option value="fast" ${modalState.aiModelMode === "fast" ? "selected" : ""}>极速模式 (flash)</option>
          </select>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-ai-toggle-hint">${showHint ? "收起规则" : "+ 补充规则重判"}</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-ai-reclassify" ${modalState.submitting ? "disabled" : ""}>🔄 重新分析</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-ai-exit">返回单会话视图</button>
        </div>
        <div class="pm-ai-dock-right">
          ${canWrite ? `<button type="button" class="btn btn-primary btn-sm" data-pms-act="batch-ai-exec-all" ${modalState.submitting || !execInfo.movedBlocks ? "disabled" : ""}>${modalState.submitting ? "正在落库…" : "🚀 一键执行批量落库（移 " + execInfo.movedBlocks + " 段 / " + execInfo.groupCount + " 组" + (remainingCount ? "，留原 " + remainingCount + " 段" : "") + "）"}</button>` : ""}
        </div>
      </div>
      <div class="pm-ai-jump-strip">
        <div class="pm-ai-jump-pills">${jumpPillsHtml}</div>
        <span class="pm-ai-meta-tag">${esc(plan.model || "deepseek-chat")} · ${elapsedSec}s · 共 ${totalAnalyzed} 段会话${plan.mixed_count ? " · 含 " + plan.mixed_count + " 段多主题" : ""}</span>
      </div>
      ${plan.overall_summary ? `<div class="pm-mem-ai-summary" style="margin:0"><span>✨ <strong>AI 预判：</strong>${esc(plan.overall_summary)}</span></div>` : ""}
      ${showHint ? `<div class="pm-ai-hint-bar">
        <input type="text" id="pm-batch-ai-hint" class="pm-ai-hint-input" value="${esc(modalState.batchAiHint)}" maxlength="300" placeholder="输入项目级批量区分规则后回车重判（例：所有 DSH 审阅与记忆召回顾 EvolvMem，飞书多维表归飞书开发）" />
        <button type="button" class="btn btn-primary btn-sm" data-pms-act="batch-ai-reclassify" ${modalState.submitting ? "disabled" : ""}>按规则重判</button>
      </div>` : ""}
    </div>`;

    let bodyHtml = "";
    if (modalState.batchAiViewMode === "list") {
      const colorByVal = {};
      groups.forEach(function (g) { colorByVal[g.selectedValue] = g.color; });
      bodyHtml = (plan.items || []).map(function (it) {
        return renderBatchBlockCardHtml(it, colorByVal[it.selectedValue || "__keep__"] || AI_NEUTRAL_COLOR, canWrite);
      }).join("");
    } else {
      bodyHtml = groups.map(function (g) {
        const collapsed = plan.collapsedGroups && plan.collapsedGroups.has(g.groupKey);
        const scopeBadges = [];
        if (g.skillCount > 0) scopeBadges.push(`<span class="pm-scope-badge is-skill">🧩 含 ${g.skillCount} 段业务口径/Skill</span>`);
        if (g.platformCount > 0) scopeBadges.push(`<span class="pm-scope-badge is-platform">⚙ ${g.platformCount} 段平台底座</span>`);
        if (g.opsCount > 0) scopeBadges.push(`<span class="pm-scope-badge is-ops">🖥 ${g.opsCount} 段系统运维</span>`);
        if (g.mixedCount > 0) scopeBadges.push(`<span class="pm-status-badge pm-status-maintenance">⚠ ${g.mixedCount} 段含多主题</span>`);

        return `<section class="pm-grp-card ${g.isKeep ? "is-keep" : ""}" style="--pm-ai-color:${g.color}" data-bgrp-key="${esc(g.groupKey)}">
          <header class="pm-grp-head">
            <div class="pm-grp-head-top">
              <div class="pm-grp-head-left">
                ${canWrite ? `<input type="checkbox" class="pm-bgrp-chk" data-grp-key="${esc(g.groupKey)}" ${g.allChecked ? "checked" : ""} ${g.isKeep ? "disabled" : ""} aria-label="勾选整组 ${esc(g.shortName)}" />` : ""}
                <span class="pm-ai-color-dot" style="--pm-ai-color:${g.color}"></span>
                ${renderSearchablePicker({
                  ctx: "batch-grp",
                  itemId: g.groupKey,
                  value: g.selectedValue,
                  mode: "turn",
                  keepLabel: "留在原项目",
                  fallbackLabel: g.shortName || "",
                  disabled: !canWrite,
                  className: "pm-grp-target-select",
                  ariaLabel: "修改整组目标项目",
                })}
                <span class="muted" style="font-size:12px">共 <strong>${g.blockCount}</strong> 段会话 · ${g.totalMessages} 条消息</span>
              </div>
              <div class="pm-grp-head-right">
                ${canWrite && !g.isKeep && g.checkedCount > 0 ? `<button type="button" class="btn btn-sm" data-pms-act="batch-ai-exec-group" data-grp-key="${esc(g.groupKey)}" ${modalState.submitting ? "disabled" : ""}>仅移此组 (${g.checkedCount}段)</button>` : ""}
                <button type="button" class="btn btn-ghost btn-sm" data-pms-act="batch-toggle-grp-collapse" data-grp-key="${esc(g.groupKey)}">${collapsed ? "展开 (" + g.blockCount + "段) ▾" : "收起 ▴"}</button>
              </div>
            </div>
            ${scopeBadges.length ? `<div class="pm-grp-meta-row">${scopeBadges.join("")}</div>` : ""}
          </header>
          ${collapsed ? "" : `<div class="pm-grp-body">
            ${g.items.map(function (it) { return renderBatchBlockCardHtml(it, g.color, canWrite); }).join("")}
          </div>`}
        </section>`;
      }).join("");
    }

    return dockHtml + `<div id="pm-sess-msgs-scroll" class="pm-sess-msgs">${bodyHtml}</div>`;
  }

  function getMemPlan(mid) {
    return modalState.memPlanById[mid] || { selectedValue: "__keep__", suggestedNew: "", scope_type: "", affected_skill_or_module: "", confidence: 0, reason: "" };
  }

  function setMemPlanValue(mid, val, extra) {
    const cur = getMemPlan(mid);
    const next = Object.assign({}, cur, extra || {}, { selectedValue: val || "__keep__" });
    if (next.selectedValue.indexOf("__new__:") === 0) {
      const nm = next.selectedValue.slice(8).trim();
      next.suggestedNew = nm;
      if (nm && modalState.memDraftNewNames) modalState.memDraftNewNames.add(nm);
    }
    modalState.memPlanById[mid] = next;
  }

  function filteredMemories() {
    const q = (modalState.memQuery || "").trim().toLowerCase();
    const tf = (modalState.memTypeFilter || "all").toLowerCase();
    return (modalState.memories || []).filter(function (m) {
      if (tf !== "all" && String(m.content_type || "fact").toLowerCase() !== tf) return false;
      if (!q) return true;
      const hay = [m.title, m.identity_key, m.l0, m.l1, m.content_type, (m.tags || []).join(" ")].join(" ").toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }

  function renderMemAssignOptionsHtml(selectedVal, suggestedNew) {
    const sel = selectedVal || "__keep__";
    const groups = getTargetGroups();
    const parts = [];
    parts.push(`<option value="__keep__" ${sel === "__keep__" ? "selected" : ""}>保留</option>`);
    parts.push(`<option value="__delete__" ${sel === "__delete__" ? "selected" : ""}>🗑 作废（可撤回）</option>`);
    const newNames = new Set();
    if (suggestedNew) newNames.add(suggestedNew);
    if (sel.indexOf("__new__:") === 0) newNames.add(sel.slice(8));
    newNames.forEach(function (nm) {
      if (!nm) return;
      const nv = "__new__:" + nm;
      parts.push(`<option value="${esc(nv)}" ${sel === nv ? "selected" : ""}>✨ 新建正式项目「${esc(nm)}」并归入</option>`);
    });
    const fmtOpt = function (p) {
      if (p.project === modalState.projectKey) return "";
      return `<option value="${esc(p.project)}" ${p.project === sel ? "selected" : ""}>${esc(formatProjectOptionLabel(p))}</option>`;
    };
    const formalOpts = groups.formal.map(fmtOpt).filter(Boolean).join("");
    const otherOpts = groups.others.map(fmtOpt).filter(Boolean).join("");
    if (formalOpts) parts.push('<optgroup label="★ 正式项目">' + formalOpts + "</optgroup>");
    if (otherOpts) parts.push('<optgroup label="待确认 / 其他项目">' + otherOpts + "</optgroup>");
    const knownKeys = new Set(groups.formal.concat(groups.others).map(function (p) { return p.project; }));
    if (sel && sel !== "__keep__" && sel !== "__delete__" && sel.indexOf("__new__:") !== 0 && !knownKeys.has(sel)) {
      parts.push(`<option value="${esc(sel)}" selected>${esc(sel)}</option>`);
    }
    return parts.join("");
  }

  function computeMemTriageSummary() {
    const moveBuckets = {};
    const ops = [];
    let moveCount = 0;
    let delCount = 0;
    let keepCount = 0;
    let colorIdx = 0;
    const colorMap = {};

    (modalState.memories || []).forEach(function (m) {
      const p = getMemPlan(m.id);
      const val = p.selectedValue || "__keep__";
      if (!val || val === "__keep__" || val === modalState.projectKey) {
        keepCount += 1;
        return;
      }
      if (val === "__delete__") {
        delCount += 1;
        ops.push({ item_id: m.id, action: "delete" });
        return;
      }
      moveCount += 1;
      if (!colorMap[val]) {
        colorMap[val] = AI_COLORS[colorIdx % AI_COLORS.length];
        colorIdx += 1;
      }
      const isNew = val.indexOf("__new__:") === 0;
      const nm = isNew ? val.slice(8).trim() : val;
      if (!moveBuckets[val]) {
        moveBuckets[val] = {
          key: val,
          label: isNew ? ("新建「" + nm + "」") : (findProjectShortName(nm) || nm),
          count: 0,
          color: colorMap[val],
        };
      }
      moveBuckets[val].count += 1;
      ops.push({
        item_id: m.id,
        action: isNew ? "create_and_move" : "move",
        target_project: nm,
        create_new_project: isNew,
        new_project_name: isNew ? nm : "",
      });
    });

    return {
      ops: ops,
      moveCount: moveCount,
      delCount: delCount,
      keepCount: keepCount,
      moveBuckets: Object.values(moveBuckets),
      colorMap: colorMap,
    };
  }

  function renderEmptyShellBannerHtml(contextTab) {
    const memCnt = modalState.memories.length;
    const blkCnt = modalState.blocks.length;
    if (modalState.shellRetired) {
      return `<div class="pm-shell-done-box is-done">
        <div class="pm-shell-done-title">🎉 已全部分拣完毕，空壳已自动收尾退场</div>
        <p class="pm-shell-done-desc">该项目下已无剩余会话与演进记忆，系统已将其从「待确认历史项目」自动收尾，且<strong>未绑定任何单项目别名</strong>（随时可在「迁移审计与撤回」一键恢复）。</p>
        <div class="pm-shell-done-actions">
          <button type="button" class="btn btn-primary btn-sm" data-pms-act="close">关闭并返回项目管理</button>
        </div>
      </div>`;
    }
    if (contextTab === "sessions" && blkCnt === 0 && memCnt > 0) {
      return `<div class="pm-shell-done-box is-next">
        <div class="pm-shell-done-title">💬 会话已全部移空，还剩 ${memCnt} 条历史演进记忆待分拣</div>
        <p class="pm-shell-done-desc">无需点「归入…」整桶绑定单个项目；直接切换到「演进记忆」页签，逐条分给各自项目或清理旧混合摘要，完成后空壳会自动退场。</p>
        <div class="pm-shell-done-actions">
          <button type="button" class="btn btn-primary btn-sm" data-pms-act="switch-tab" data-tab="memories">🧠 切换到「演进记忆 (${memCnt})」继续分拣 →</button>
        </div>
      </div>`;
    }
    if (contextTab === "memories" && memCnt === 0 && blkCnt > 0) {
      return `<div class="pm-shell-done-box is-next">
        <div class="pm-shell-done-title">🧠 演进记忆已全部处理完毕，还剩 ${blkCnt} 段会话</div>
        <p class="pm-shell-done-desc">可以切回「会话」页签继续拆分剩余历史会话。</p>
        <div class="pm-shell-done-actions">
          <button type="button" class="btn btn-primary btn-sm" data-pms-act="switch-tab" data-tab="sessions">💬 切换到「会话 (${blkCnt})」→</button>
        </div>
      </div>`;
    }
    if (blkCnt === 0 && memCnt === 0 && modalState.isCurrentUnconfirmed) {
      return `<div class="pm-shell-done-box is-ready">
        <div class="pm-shell-done-title">✓ 会话与演进记忆均已清空</div>
        <p class="pm-shell-done-desc">该历史桶已无剩余会话和演进记忆，可一键收尾退场（<strong>不绑定单项目别名</strong>，随时可撤回）。</p>
        <div class="pm-shell-done-actions">
          <button type="button" class="btn btn-primary btn-sm" data-pms-act="retire-empty-shell" ${modalState.submitting ? "disabled" : ""}>${modalState.submitting ? "收尾中…" : "✓ 收尾此空壳（退场，不绑别名）"}</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="close">关闭</button>
        </div>
      </div>`;
    }
    return "";
  }

  function renderMemoryCardHtml(m, colorMap, canWrite) {
    const p = getMemPlan(m.id);
    const val = p.selectedValue || "__keep__";
    const isDel = val === "__delete__";
    const isMove = val && val !== "__keep__" && !isDel && val !== modalState.projectKey;
    const accent = isDel ? "var(--danger)" : (isMove ? (colorMap[val] || "var(--brand)") : "var(--line-strong)");
    const isChecked = modalState.memSelectedIds.has(m.id);
    const isExpanded = modalState.memExpandedIds.has(m.id);
    const hasDetail = !!((m.l1 && m.l1 !== m.l0) || m.l2);
    const ts = shortDate(m.updated_at || m.occurred_at || m.created_at || "");
    const scopeInfo = p.scope_type ? scopeBadgeInfo(p.scope_type) : null;
    const conf = p.confidence > 0 ? confBadgeInfo(p.confidence) : null;
    const cardStateCls = isDel ? "is-delete" : (isMove ? "is-move" : "is-keep");

    return `<article class="pm-mem-card ${cardStateCls} ${isChecked ? "is-checked" : ""}" style="--pm-mem-accent:${accent}" data-mid="${m.id}">
      <div class="pm-mem-card-head">
        <div class="pm-mem-card-left">
          ${canWrite ? `<input type="checkbox" class="pm-mem-chk" data-mid="${m.id}" ${isChecked ? "checked" : ""} aria-label="勾选记忆 ${m.id}" />` : ""}
          <span class="pm-mem-type-badge">${esc(memTypeLabel(m.content_type))}</span>
          ${ts ? `<span class="pm-mem-date">${esc(ts)}</span>` : ""}
          ${scopeInfo ? `<span class="pm-scope-badge ${scopeInfo.cls}">${scopeInfo.label}</span>` : ""}
          ${p.affected_skill_or_module ? `<span class="pm-module-chip">🎯 ${esc(p.affected_skill_or_module)}</span>` : ""}
          ${conf ? `<span class="pm-ai-conf ${conf.cls}">${conf.text}</span>` : ""}
        </div>
        ${canWrite ? `<div class="pm-mem-card-actions">
          <span class="pm-turn-reassign-lbl">去向→</span>
          ${renderSearchablePicker({
            ctx: "mem-card",
            itemId: m.id,
            value: val,
            mode: "mem-card",
            excludeKey: modalState.projectKey,
            keepLabel: "保留",
            disabled: modalState.submitting,
            className: "pm-mem-target-select",
            ariaLabel: "记忆 " + m.id + " 目标去向",
          })}
          <button type="button" class="btn ${isDel ? "btn-danger" : "btn-danger-ghost"} btn-sm" data-pms-act="mem-toggle-delete" data-mid="${m.id}" title="${isDel ? "取消作废标记" : "标记为作废/清理（可撤回）"}">${isDel ? "↩ 取消作废" : "🗑"}</button>
        </div>` : ""}
      </div>
      <div class="pm-mem-card-body">
        ${m.title && m.title !== m.l0 ? `<div class="pm-mem-title">${esc(m.title)}</div>` : ""}
        <div class="pm-mem-l0">${esc(m.l0 || m.l1 || m.identity_key || "（无摘要）")}</div>
        ${p.reason ? `<div class="pm-mem-ai-reason">✨ AI 依据：${esc(p.reason)}</div>` : ""}
        ${hasDetail ? `<div class="pm-mem-detail-toggle">
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="mem-toggle-expand" data-mid="${m.id}">${isExpanded ? "收起 ▴" : "详情 ▾"}</button>
          <code class="pm-mem-ik" title="${esc(m.identity_key || "")}">${esc(m.identity_key || "")}</code>
        </div>` : `<div class="pm-mem-detail-toggle"><code class="pm-mem-ik" title="${esc(m.identity_key || "")}">${esc(m.identity_key || "")}</code></div>`}
        ${isExpanded && hasDetail ? `<div class="pm-mem-detail-box">
          ${m.l1 && m.l1 !== m.l0 ? `<div class="pm-mem-layer"><strong>L1 概览</strong><div class="pm-mem-layer-text">${esc(m.l1)}</div></div>` : ""}
          ${m.l2 ? `<div class="pm-mem-layer"><strong>L2 详情</strong><div class="pm-mem-layer-text">${esc(String(m.l2).slice(0, 3000))}</div></div>` : ""}
        </div>` : ""}
      </div>
    </article>`;
  }

  function renderMemoriesWorkspaceHtml(canWrite) {
    if (modalState.loadingMemories && !modalState.memories.length) {
      return `<div class="pm-empty" style="margin:24px">正在读取该项目下的演进记忆…</div>`;
    }
    if (!modalState.memories.length) {
      const banner = renderEmptyShellBannerHtml("memories");
      return banner || `<div class="pm-empty" style="margin:24px">该项目下当前没有活跃演进记忆。</div>`;
    }

    const visible = filteredMemories();
    const summary = computeMemTriageSummary();
    const totalPending = summary.moveCount + summary.delCount;
    const selCount = Array.from(modalState.memSelectedIds).filter(function (id) {
      return modalState.memories.some(function (m) { return m.id === id; });
    }).length;
    const allVisSel = visible.length > 0 && visible.every(function (m) { return modalState.memSelectedIds.has(m.id); });

    // Distinct content types for filter chips
    const typeCounts = {};
    modalState.memories.forEach(function (m) {
      const ct = String(m.content_type || "fact").toLowerCase();
      typeCounts[ct] = (typeCounts[ct] || 0) + 1;
    });
    const typeChips = ['<button type="button" class="pm-seg-switch-btn ' + (modalState.memTypeFilter === "all" ? "is-active" : "") + '" data-pms-act="mem-type-filter" data-val="all">全部 (' + modalState.memories.length + ')</button>']
      .concat(Object.keys(typeCounts).map(function (ct) {
        return '<button type="button" class="pm-seg-switch-btn ' + (modalState.memTypeFilter === ct ? "is-active" : "") + '" data-pms-act="mem-type-filter" data-val="' + esc(ct) + '">' + esc(memTypeLabel(ct)) + ' (' + typeCounts[ct] + ')</button>';
      })).join("");

    const batchTargetVal = modalState.memBatchTarget || defaultTargetProject();
    const planPills = [];
    summary.moveBuckets.forEach(function (b) {
      planPills.push(`<span class="pm-ai-jump-pill" style="--pm-ai-color:${b.color};cursor:default"><span class="pm-ai-color-dot" style="--pm-ai-color:${b.color}"></span><span>${esc(b.label)} · ${b.count}条</span></span>`);
    });
    if (summary.delCount > 0) {
      planPills.push(`<span class="pm-ai-jump-pill" style="--pm-ai-color:var(--danger);cursor:default"><span class="pm-ai-color-dot" style="--pm-ai-color:var(--danger)"></span><span>作废 · ${summary.delCount}条</span></span>`);
    }

    const aiStatusHtml = modalState.memAiLoading
      ? `<div class="pm-ai-loading-banner">
          <div style="display:flex;align-items:center;gap:10px">
            <span class="pm-ai-spinner" aria-hidden="true"></span>
            <span><strong>✨ AI（${modalState.aiModelMode === "fast" ? "极速模式" : "精准模式 deepseek-chat"}）正在逐条判断 ${modalState.memories.length} 条演进记忆的归属…</strong> 严格按项目独立分拣，不捆绑单项目别名</span>
          </div>
        </div>`
      : modalState.memAiError
        ? `<div class="pm-ai-loading-banner" style="background:color-mix(in srgb, var(--danger) 8%, var(--surface-solid));border-color:var(--danger)">
            <span style="color:var(--danger);font-weight:650">AI 判断失败：${esc(modalState.memAiError)}</span>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn btn-primary btn-sm" data-pms-act="mem-ai-run">重试</button>
              <button type="button" class="btn btn-ghost btn-sm" data-pms-act="mem-ai-clear-err">关闭</button>
            </div>
          </div>`
        : modalState.memAiSummary
          ? `<div class="pm-mem-ai-summary">
              <span>✨ <strong>AI 预判：</strong>${esc(modalState.memAiSummary)}</span>
              <span class="pm-ai-meta-tag">${esc(modalState.memAiModel || "deepseek-chat")} · ${(modalState.memAiElapsedMs / 1000).toFixed(1)}s</span>
            </div>`
          : "";

    const batchBarHtml = (canWrite && selCount > 0)
      ? `<div class="pm-mem-batch-bar">
          <span class="pm-mem-batch-count">已勾选 <strong>${selCount}</strong> 条记忆</span>
          ${renderSearchablePicker({
            ctx: "mem-batch",
            value: batchTargetVal,
            mode: "target",
            excludeKey: modalState.projectKey,
            className: "pm-picker-sm",
            ariaLabel: "批量目标项目（支持搜索或新建）",
          })}
          <button type="button" class="btn btn-sm" data-pms-act="mem-batch-apply" ${!batchTargetVal ? "disabled" : ""}>应用去向到所选</button>
          <input type="text" id="pm-mem-new-name" class="pm-mem-new-input" value="${esc(modalState.memCustomNewName)}" maxlength="40" placeholder="或输入新项目名…" />
          <button type="button" class="btn btn-sm" data-pms-act="mem-batch-new">✨ 设为新建项目</button>
          <button type="button" class="btn btn-danger-ghost btn-sm" data-pms-act="mem-batch-delete">🗑 标为作废所选</button>
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="mem-batch-keep">重置保留</button>
        </div>`
      : "";

    const listCardsHtml = !visible.length
      ? '<div class="pm-empty">当前筛选条件下没有匹配的演进记忆</div>'
      : visible.map(function (m) { return renderMemoryCardHtml(m, summary.colorMap, canWrite); }).join("");

    return `
      <div class="pm-mem-toolbar">
        <div class="pm-mem-toolbar-top">
          <div class="pm-mem-toolbar-left">
            <input type="search" id="pm-mem-search" class="pm-mem-search" value="${esc(modalState.memQuery)}" placeholder="搜索演进记忆摘要、详情或标识…" aria-label="搜索演进记忆" />
            <div class="pm-seg-switch">${typeChips}</div>
            <span id="pm-mem-filter-count" class="muted" style="font-size:11.6px">显示 ${visible.length} / ${modalState.memories.length}</span>
          </div>
          <div class="pm-mem-toolbar-right">
            <select id="pm-ai-model-mode" class="pm-ai-model-select" aria-label="AI 精度" ${modalState.memAiLoading ? "disabled" : ""}>
              <option value="accurate" ${modalState.aiModelMode !== "fast" ? "selected" : ""}>精准模式 (deepseek-chat)</option>
              <option value="fast" ${modalState.aiModelMode === "fast" ? "selected" : ""}>极速模式 (flash)</option>
            </select>
            <button type="button" class="btn btn-primary btn-sm" data-pms-act="mem-ai-run" ${modalState.memAiLoading || modalState.submitting ? "disabled" : ""}>${modalState.memAiLoading ? "✨ 分析中…" : (modalState.memAiSummary ? "🔄 重新 AI 帮判" : "✨ AI 逐条帮判归属")}</button>
            <button type="button" class="btn btn-ghost btn-sm" data-pms-act="mem-ai-toggle-hint">+ 补充规则</button>
          </div>
        </div>
        ${modalState.memAiHintOpen ? `<div class="pm-ai-hint-bar">
          <input type="text" id="pm-mem-ai-hint" class="pm-ai-hint-input" value="${esc(modalState.memAiHint)}" maxlength="300" placeholder="补充归属规则（回车重判）…" />
          <button type="button" class="btn btn-primary btn-sm" data-pms-act="mem-ai-run" ${modalState.memAiLoading ? "disabled" : ""}>按规则重判</button>
        </div>` : ""}
        <div class="pm-mem-note-bar">${esc(EVOLVED_MEMORY_NOTE)}</div>
      </div>
      ${aiStatusHtml}
      <div class="pm-mem-dock">
        <div class="pm-mem-dock-left">
          ${canWrite ? `<button type="button" class="btn btn-ghost btn-sm" data-pms-act="mem-toggle-sel-all">${allVisSel ? "取消全选" : "全选 (" + visible.length + ")"}</button>` : ""}
          ${canWrite ? `<button type="button" class="btn btn-danger-ghost btn-sm" data-pms-act="mem-mark-all-delete" title="标为作废，点击执行落库后生效（可撤回）">🗑 全部作废</button>` : ""}
          ${canWrite && totalPending > 0 ? `<button type="button" class="btn btn-ghost btn-sm" data-pms-act="mem-reset-all">↺ 重置</button>` : ""}
          ${planPills.length ? `<div class="pm-ai-jump-pills">${planPills.join("")}</div>` : ""}
        </div>
        <div class="pm-mem-dock-right">
          <span class="pm-mem-safe-chip" title="仅逐条迁移或作废记忆，不写入整桶项目别名">🛡 不绑别名</span>
          ${canWrite ? `<button type="button" class="btn btn-primary btn-sm" data-pms-act="mem-exec-triage" ${modalState.submitting || totalPending === 0 ? "disabled" : ""}>${modalState.submitting ? "落库中…" : (totalPending > 0 ? "🚀 执行落库（移 " + summary.moveCount + " · 作废 " + summary.delCount + "）" : "🚀 执行落库")}</button>` : ""}
        </div>
      </div>
      ${batchBarHtml}
      <div id="pm-mem-list-scroll" class="pm-mem-list">
        ${listCardsHtml}
      </div>
    `;
  }

  function renderOverlayHtml() {
    const canWrite = typeof E.canWrite === "function" ? E.canWrite() : true;
    const isMemTab = modalState.activeTab === "memories";
    const blocks = filteredBlocks();
    const blk = currentBlock();
    const selCount = modalState.selectedOrds.size;
    const totalLoaded = modalState.messages.length;
    const totalAll = Math.max(modalState.totalMessages, totalLoaded);
    const willMoveWhole = selCount > 0 && totalAll > 0 && selCount >= totalAll;
    const tgtVal = defaultTargetProject();
    modalState.targetProject = tgtVal;

    const plan = currentAiPlan();
    const aiMode = isAiClassifiedMode();
    const batchMode = isBatchAiMode();
    const railShow = !isMemTab && isRailVisible();
    const checkedVisCount = blocks.filter(function (b) { return modalState.checkedBlockIds.has(b.block_id); }).length;
    const allBlocksVisChecked = blocks.length > 0 && checkedVisCount === blocks.length;
    const totalCheckedBlocks = modalState.blocks.filter(function (b) { return modalState.checkedBlockIds.has(b.block_id); }).length;
    const batchItemByBid = {};
    if (modalState.batchAiPlan && Array.isArray(modalState.batchAiPlan.items)) {
      modalState.batchAiPlan.items.forEach(function (it) { batchItemByBid[it.block_id] = it; });
    }

    const leftRailHtml = railShow ? `<aside class="pm-sess-left">
      <div class="pm-sess-left-top">
        <input type="search" id="pm-sess-search" class="pm-sess-search" value="${esc(modalState.blockQuery)}" placeholder="搜索会话标题或目录…" aria-label="搜索会话" />
        <div id="pm-sess-select-bar" class="pm-sess-select-bar">
          ${blocks.length > 0 ? `<button type="button" class="btn btn-ghost btn-sm pm-sess-selall-btn" data-pms-act="toggle-select-all-blocks">${allBlocksVisChecked ? "取消全选" : "全选 (" + blocks.length + ")"}</button>` : ""}
          <span id="pm-sess-list-count" class="muted" style="font-size:11.2px">${totalCheckedBlocks > 0 ? "已选 " + totalCheckedBlocks + " / " + modalState.blocks.length + " 段" : "显示 " + blocks.length + " / " + modalState.blocks.length + " 段"}</span>
          ${totalCheckedBlocks > 0 ? `<button type="button" class="btn btn-ghost btn-sm pm-sess-selall-btn" data-pms-act="clear-block-selection">清空</button>` : ""}
        </div>
        ${modalState.blocks.length > 0 ? `<div id="pm-sess-batch-bar" class="pm-sess-batch-bar">
          <button type="button" class="btn btn-primary btn-sm pm-sess-batch-btn" data-pms-act="batch-ai-run" ${modalState.batchAiLoading || modalState.submitting ? "disabled" : ""}>${modalState.batchAiLoading ? "✨ 批量分析中…" : (totalCheckedBlocks > 0 ? "✨ AI 分类所选 (" + totalCheckedBlocks + "段)" : "✨ AI 分类全部 (" + blocks.length + "段)")}</button>
          ${modalState.batchAiPlan && !batchMode ? `<button type="button" class="btn btn-ghost btn-sm pm-sess-selall-btn" data-pms-act="batch-ai-enter" title="回到已完成的批量分类结果">结果</button>` : ""}
        </div>` : ""}
      </div>
      <div id="pm-sess-list-scroll" class="pm-sess-list">
        ${modalState.loadingBlocks
          ? '<div class="pm-empty" style="margin:12px">正在读取会话列表…</div>'
          : !blocks.length
            ? '<div class="pm-empty" style="margin:12px">暂无会话</div>'
            : blocks.map(function (b, idx) {
                const isAct = !batchMode && b.block_id === modalState.selectedBlockId;
                const isBlkChecked = modalState.checkedBlockIds.has(b.block_id);
                const isSplit = b.kind === "split_segment" || String(b.block_id || "").indexOf("split-") === 0;
                const hasAi = !!modalState.aiPlansByBlock[b.block_id];
                const bPlanItem = batchItemByBid[b.block_id];
                const bPlanTag = bPlanItem && bPlanItem.selectedValue && bPlanItem.selectedValue !== "__keep__" && bPlanItem.selectedValue !== modalState.projectKey
                  ? `<span class="pm-mini-chip pm-sess-plan-chip" title="批量 AI 预判去向">→ ${esc(findProjectShortName(bPlanItem.selectedValue))}</span>`
                  : "";
                return `<div class="pm-sess-item ${isAct ? "active" : ""} ${isBlkChecked ? "is-checked" : ""}">
                  <input type="checkbox" class="pm-sess-blk-chk" data-bid="${esc(b.block_id)}" data-idx="${idx}" ${isBlkChecked ? "checked" : ""} aria-label="勾选会话 ${esc(b.title || b.block_id)}" />
                  <button type="button" class="pm-sess-item-btn" data-pms-act="select-block" data-bid="${esc(b.block_id)}">
                    <div class="pm-sess-item-title">${isSplit ? '<span class="pm-mini-chip" style="margin-right:4px">拆分</span>' : ""}${hasAi ? '<span class="pm-mini-chip" style="margin-right:4px;border-color:var(--brand-border);color:var(--brand)">✨</span>' : ""}${esc(b.title || b.block_id)}</div>
                    <div class="pm-sess-item-meta">
                      <span>${esc(b.message_count || 0)} 消息 · ${esc(b.turn_count || 0)} 轮</span>
                      ${b.observed_last_at ? `<span>${esc(shortDate(b.observed_last_at))}</span>` : ""}
                      ${bPlanTag}
                    </div>
                  </button>
                </div>`;
              }).join("")}
      </div>
    </aside>` : "";

    let rightHtml = "";
    if (isMemTab) {
      rightHtml = renderMemoriesWorkspaceHtml(canWrite);
    } else if (batchMode) {
      rightHtml = renderBatchBlocksWorkbenchHtml(canWrite);
    } else if (!blk) {
      if (modalState.loadingBlocks) {
        rightHtml = `<div class="pm-empty" style="margin:24px">正在加载会话…</div>`;
      } else {
        const banner = renderEmptyShellBannerHtml("sessions");
        rightHtml = banner || `<div class="pm-empty" style="margin:24px">该项目下当前没有可显示的历史会话</div>`;
      }
    } else {
      const loadedAllSelected = totalLoaded > 0 && modalState.messages.every(function (m) { return modalState.selectedOrds.has(m.ordinal); });
      const manualMoveBarHtml = (!aiMode && canWrite && selCount > 0)
        ? `<div class="pm-sess-move-bar">
            <div class="pm-sess-move-left">
              <strong>手动已选 ${selCount} / ${totalAll} 条</strong>
              <span class="pm-status-badge ${willMoveWhole ? "pm-status-maintenance" : "pm-status-active"}">${willMoveWhole ? "将整段移入" : "拆分为独立片段"}</span>
              ${modalState.anchorOrd != null ? `<span class="pm-mini-chip">起点 #${modalState.anchorOrd}</span>` : ""}
            </div>
            <div class="pm-sess-move-right">
              ${!willMoveWhole ? `<input type="text" id="pm-sess-split-title" class="pm-sess-title-input" value="${esc(modalState.customTitle)}" maxlength="160" placeholder="拆分后标题（留空自动取首条提问）" />` : ""}
              ${renderSearchablePicker({
                ctx: "sess-target",
                value: tgtVal,
                mode: "target",
                excludeKey: modalState.projectKey,
                className: "pm-picker-sm",
                ariaLabel: "目标项目（支持搜索或新建）",
              })}
              <button type="button" class="btn btn-primary btn-sm" data-pms-act="submit-move" ${modalState.submitting || !tgtVal ? "disabled" : ""}>${modalState.submitting ? "落库中…" : "📦 移动选中"}</button>
              <button type="button" class="btn btn-ghost btn-sm" data-pms-act="clear-selection">清空</button>
            </div>
          </div>`
        : "";

      let bodyWorkspaceHtml = "";
      if (modalState.aiLoading) {
        bodyWorkspaceHtml = `<div class="pm-ai-loading-banner">
          <div style="display:flex;align-items:center;gap:10px">
            <span class="pm-ai-spinner" aria-hidden="true"></span>
            <span><strong>✨ AI（${modalState.aiModelMode === "fast" ? "极速模式" : "精准模式 deepseek-chat"}）正在逐轮分析全部 ${totalAll} 条消息…</strong> 严格区分「集成平台底座」与「具体业务口径/Skill」（约 3~10 秒）</span>
          </div>
        </div>` + renderManualMessagesScroll(totalLoaded, totalAll, canWrite);
      } else if (modalState.aiError) {
        bodyWorkspaceHtml = `<div class="pm-ai-loading-banner" style="background:color-mix(in srgb, var(--danger) 8%, var(--surface-solid));border-color:var(--danger)">
          <span style="color:var(--danger);font-weight:650">AI 分类失败：${esc(modalState.aiError)}</span>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-primary btn-sm" data-pms-act="ai-reclassify">重试</button>
            <button type="button" class="btn btn-ghost btn-sm" data-pms-act="ai-clear-err">关闭</button>
          </div>
        </div>` + renderManualMessagesScroll(totalLoaded, totalAll, canWrite);
      } else if (aiMode && plan) {
        bodyWorkspaceHtml = renderClassifiedWorkspaceHtml(plan, canWrite, totalAll);
      } else {
        bodyWorkspaceHtml = renderManualMessagesScroll(totalLoaded, totalAll, canWrite);
      }

      rightHtml = `
        <div class="pm-sess-reader-head">
          <div class="pm-sess-reader-top">
            <div class="pm-sess-reader-info">
              <h3 class="pm-sess-reader-title" title="${esc(blk.title || blk.block_id)}">${esc(blk.title || blk.block_id)}</h3>
              <div class="pm-sess-reader-meta">
                <span><strong>${totalAll}</strong> 条消息 · <strong>${esc(blk.turn_count || 0)}</strong> 轮</span>
                ${blk.observed_first_at || blk.observed_last_at ? `<span>${esc(shortDate(blk.observed_first_at))} ~ ${esc(shortDate(blk.observed_last_at))}</span>` : ""}
                ${blk.origin_workspace_name ? `<span title="${esc(blk.origin_workspace_path || blk.origin_workspace_name)}">📁 ${esc(blk.origin_workspace_name)}</span>` : ""}
                <code>${esc(blk.adapter || "codex")}</code>
              </div>
            </div>
            <div class="pm-sess-reader-actions">
              ${totalAll > 0 ? `<select id="pm-ai-model-mode" class="pm-ai-model-select" aria-label="AI 分类精度" ${modalState.aiLoading || modalState.batchAiLoading ? "disabled" : ""}>
                <option value="accurate" ${modalState.aiModelMode !== "fast" ? "selected" : ""}>精准模式 (deepseek-chat)</option>
                <option value="fast" ${modalState.aiModelMode === "fast" ? "selected" : ""}>极速模式 (flash)</option>
              </select>` : ""}
              ${totalAll > 0 ? `<button type="button" class="btn btn-primary btn-sm" data-pms-act="ai-run-or-enter" ${modalState.aiLoading || modalState.batchAiLoading || modalState.submitting ? "disabled" : ""}>${modalState.aiLoading ? "✨ 分析中…" : (aiMode ? "🔄 重新分类本会话" : (plan ? "✨ 进入本会话分类" : "✨ AI 分类本会话"))}</button>` : ""}
              ${modalState.blocks.length > 1 ? `<button type="button" class="btn btn-sm pm-btn-batch-ai" data-pms-act="batch-ai-run" ${modalState.aiLoading || modalState.batchAiLoading || modalState.submitting ? "disabled" : ""} title="全选或按左侧勾选的会话批量进行项目级 AI 分类">${modalState.batchAiLoading ? "✨ 批量分析中…" : (totalCheckedBlocks > 0 ? "✨ AI 分类所选 (" + totalCheckedBlocks + "段)" : (modalState.batchAiPlan ? "✨ 批量分类结果 (" + (modalState.batchAiPlan.items || []).length + "段)" : "✨ AI 分类全项目 (" + modalState.blocks.length + "段)"))}</button>` : ""}
              ${!aiMode && canWrite && selCount === 0 ? `<div class="pm-sess-inline-whole">
                ${renderSearchablePicker({
                  ctx: "sess-target",
                  value: tgtVal,
                  mode: "target",
                  excludeKey: modalState.projectKey,
                  className: "pm-picker-inline",
                  ariaLabel: "整段移动目标项目（支持搜索或新建）",
                })}
                <button type="button" class="btn btn-sm" data-pms-act="move-whole-block" ${modalState.submitting || !tgtVal ? "disabled" : ""}>整段移入</button>
              </div>` : ""}
              ${!aiMode && canWrite && totalLoaded > 0 ? `<button type="button" class="btn btn-ghost btn-sm" data-pms-act="toggle-select-loaded">${loadedAllSelected ? "取消全选" : "全选(" + totalLoaded + ")"}</button>` : ""}
              ${canWrite ? `<button type="button" class="btn btn-danger-ghost btn-sm" data-pms-act="delete-block" ${modalState.submitting ? "disabled" : ""} title="将此会话移入回收站（不影响已拆走的消息和项目演进记忆，可恢复）">🗑 删除此会话</button>` : ""}
            </div>
          </div>
          ${manualMoveBarHtml}
        </div>
        ${bodyWorkspaceHtml}
      `;
    }

    return `<div class="pm-sess-sheet" role="dialog" aria-modal="true" aria-label="项目会话与演进记忆分拣">
      <div class="pm-sess-head">
        <div class="pm-sess-head-left">
          ${!isMemTab && modalState.blocks.length > 1 ? `<button type="button" class="btn btn-ghost btn-sm" data-pms-act="toggle-rail">${railShow ? "◂ 收起列表" : "☰ 会话列表 (" + modalState.blocks.length + ")"}</button>` : ""}
          <div class="pm-sess-title-row">
            <h2>${isMemTab ? "🧠" : "💬"} ${esc(modalState.projectTitle || modalState.projectKey)}</h2>
            <code>${esc(modalState.projectKey)}</code>
          </div>
          <div class="pm-modal-tabs" role="tablist">
            <button type="button" role="tab" class="pm-modal-tab ${!isMemTab ? "is-active" : ""}" data-pms-act="switch-tab" data-tab="sessions" aria-selected="${!isMemTab ? "true" : "false"}">💬 会话 <span>${modalState.blocks.length}</span></button>
            <button type="button" role="tab" class="pm-modal-tab ${isMemTab ? "is-active" : ""}" data-pms-act="switch-tab" data-tab="memories" aria-selected="${isMemTab ? "true" : "false"}" title="${esc(EVOLVED_MEMORY_NOTE)}">🧠 演进记忆 <span>${modalState.memories.length}</span></button>
          </div>
        </div>
        <div class="pm-sess-head-right">
          <button type="button" class="btn btn-ghost btn-sm" data-pms-act="open-full-history">在「历史会话」打开 ↗</button>
          <button type="button" class="btn btn-sm" data-pms-act="close">✕ 关闭</button>
        </div>
      </div>
      <div class="pm-sess-body ${railShow ? "has-rail" : ""}">
        ${leftRailHtml}
        <section class="pm-sess-right">
          ${rightHtml}
        </section>
      </div>
    </div>`;
  }

  function renderManualMessagesScroll(totalLoaded, totalAll, canWrite) {
    const msgsHtml = modalState.loadingMsgs && !totalLoaded
      ? '<div class="pm-empty">正在读取会话消息…</div>'
      : !totalLoaded
        ? '<div class="pm-empty">该会话暂无可显示的消息记录</div>'
        : modalState.messages.map(function (m, idx) {
            return renderRawMessageCard(m, canWrite, idx);
          }).join("") + (modalState.hasMore ? `<div class="pm-sess-loadmore">
            <button type="button" class="btn btn-sm" data-pms-act="load-more" ${modalState.loadingMsgs ? "disabled" : ""}>${modalState.loadingMsgs ? "正在加载…" : "加载后续消息（已加载 " + totalLoaded + " / " + totalAll + "）"}</button>
            <button type="button" class="btn btn-ghost btn-sm" data-pms-act="load-all" ${modalState.loadingMsgs ? "disabled" : ""}>加载全部消息</button>
          </div>` : "");
    return `<div id="pm-sess-msgs-scroll" class="pm-sess-msgs">${msgsHtml}</div>`;
  }

  function renderOverlay() {
    const doc = root.document;
    if (!doc) return;
    let host = doc.getElementById(OVERLAY_ID);
    if (!modalState.open) {
      if (host) host.remove();
      return;
    }
    const prevLeftY = doc.getElementById("pm-sess-list-scroll")?.scrollTop || 0;
    const prevRightY = doc.getElementById("pm-sess-msgs-scroll")?.scrollTop || 0;
    const prevMemY = doc.getElementById("pm-mem-list-scroll")?.scrollTop || 0;
    const activeId = doc.activeElement?.id || "";
    const selStart = doc.activeElement?.selectionStart;
    const selEnd = doc.activeElement?.selectionEnd;

    if (!host) {
      host = doc.createElement("div");
      host.id = OVERLAY_ID;
      host.className = "pm-sess-backdrop";
      doc.body.appendChild(host);
    }
    host.innerHTML = renderOverlayHtml();

    const nl = doc.getElementById("pm-sess-list-scroll");
    const nr = doc.getElementById("pm-sess-msgs-scroll");
    const nm = doc.getElementById("pm-mem-list-scroll");
    if (nl) nl.scrollTop = prevLeftY;
    if (nr) nr.scrollTop = prevRightY;
    if (nm) nm.scrollTop = prevMemY;

    if (activeId && (activeId === "pm-sess-search" || activeId === "pm-sess-split-title" || activeId === "pm-ai-hint" || activeId === "pm-batch-ai-hint" || activeId === "pm-mem-search" || activeId === "pm-mem-ai-hint" || activeId === "pm-mem-new-name")) {
      const el = doc.getElementById(activeId);
      if (el) {
        el.focus({ preventScroll: true });
        if (typeof selStart === "number" && el.setSelectionRange) el.setSelectionRange(selStart, selEnd);
      }
    }
  }

  async function loadMessages(blockId, append, loadAll) {
    if (!blockId || !E.api || typeof E.api.fetchBlockTurns !== "function") return;
    const ep = modalState.epoch;
    modalState.loadingMsgs = true;
    if (!append) {
      modalState.messages = [];
      modalState.totalMessages = 0;
      modalState.hasMore = false;
      modalState.nextOffset = 0;
      modalState.selectedOrds = new Set();
      modalState.anchorOrd = null;
      modalState.lastClickedOrd = null;
      modalState.expandedOrds = new Set();
      modalState.customTitle = "";
      modalState.aiError = "";
      modalState.aiLoading = false;
      modalState.aiActiveView = !!modalState.aiPlansByBlock[blockId];
    }
    renderOverlay();

    let offset = append ? modalState.nextOffset : 0;
    const maxLoops = loadAll ? 30 : 1;
    for (let step = 0; step < maxLoops; step++) {
      const res = await E.api.fetchBlockTurns(blockId, offset, loadAll ? 200 : PAGE_SIZE);
      if (!modalState.open || modalState.epoch !== ep || modalState.selectedBlockId !== blockId) return;
      if (!res || !res.ok) {
        modalState.loadingMsgs = false;
        E.toast("读取会话消息失败：" + ((res && res.error) || "未知错误"), "danger");
        renderOverlay();
        return;
      }
      const incoming = Array.isArray(res.messages) ? res.messages : [];
      const seen = new Set(modalState.messages.map(function (m) { return m.ordinal; }));
      incoming.forEach(function (m) {
        if (!seen.has(m.ordinal)) {
          seen.add(m.ordinal);
          modalState.messages.push(m);
        }
      });
      modalState.totalMessages = Number(res.total_messages != null ? res.total_messages : modalState.messages.length);
      modalState.hasMore = !!res.has_more;
      modalState.nextOffset = Number(res.next_offset != null ? res.next_offset : modalState.messages.length);
      offset = modalState.nextOffset;
      if (!modalState.hasMore) break;
    }
    modalState.loadingMsgs = false;
    renderOverlay();
  }

  async function loadProjectBlocks(keepBlockId) {
    if (!modalState.projectKey || !E.api || typeof E.api.fetchProjectBlocks !== "function") return;
    const ep = modalState.epoch;
    modalState.loadingBlocks = true;
    renderOverlay();
    const res = await E.api.fetchProjectBlocks(modalState.projectKey);
    if (!modalState.open || modalState.epoch !== ep) return;
    modalState.loadingBlocks = false;
    if (!res || !res.ok) {
      modalState.blocks = [];
      modalState.selectedBlockId = "";
      E.toast("读取项目会话列表失败：" + ((res && res.error) || "未知错误"), "danger");
      renderOverlay();
      return;
    }
    modalState.blocks = Array.isArray(res.blocks) ? res.blocks : [];
    const validBids = new Set(modalState.blocks.map(function (b) { return b.block_id; }));
    modalState.checkedBlockIds = new Set(Array.from(modalState.checkedBlockIds).filter(function (bid) { return validBids.has(bid); }));
    if (modalState.batchAiPlan && Array.isArray(modalState.batchAiPlan.items)) {
      modalState.batchAiPlan.items = modalState.batchAiPlan.items.filter(function (it) { return validBids.has(it.block_id); });
      if (!modalState.batchAiPlan.items.length) {
        modalState.batchAiPlan = null;
        modalState.batchAiView = false;
      }
    }
    const targetBid = keepBlockId && modalState.blocks.some(function (b) { return b.block_id === keepBlockId; })
      ? keepBlockId
      : (modalState.blocks[0] ? modalState.blocks[0].block_id : "");
    modalState.selectedBlockId = targetBid;
    if (!modalState.initialTabForced && modalState.activeTab === "sessions" && !modalState.blocks.length && modalState.memories.length > 0) {
      modalState.activeTab = "memories";
    }
    renderOverlay();
    if (targetBid) {
      await loadMessages(targetBid, false, false);
    } else {
      modalState.messages = [];
      modalState.totalMessages = 0;
      modalState.hasMore = false;
      renderOverlay();
    }
  }

  async function loadProjectMemories() {
    if (!modalState.projectKey || !E.api || typeof E.api.fetchProjectMemories !== "function") return;
    const ep = modalState.epoch;
    modalState.loadingMemories = true;
    renderOverlay();
    const res = await E.api.fetchProjectMemories(modalState.projectKey, { includeHistory: false, limit: 200 });
    if (!modalState.open || modalState.epoch !== ep) return;
    modalState.loadingMemories = false;
    if (!res || !res.ok) {
      modalState.memories = [];
      renderOverlay();
      return;
    }
    const items = Array.isArray(res.items) ? res.items : [];
    modalState.memories = items;
    const validIds = new Set(items.map(function (m) { return m.id; }));
    modalState.memSelectedIds = new Set(Array.from(modalState.memSelectedIds).filter(function (id) { return validIds.has(id); }));
    Object.keys(modalState.memPlanById).forEach(function (k) {
      if (!validIds.has(Number(k))) delete modalState.memPlanById[k];
    });
    if (!modalState.initialTabForced && modalState.activeTab === "sessions" && !modalState.loadingBlocks && !modalState.blocks.length && items.length > 0) {
      modalState.activeTab = "memories";
    }
    renderOverlay();
  }

  async function runMemAiClassify() {
    if (!modalState.projectKey || !modalState.memories.length || !E.api || typeof E.api.postHistoryManage !== "function") return;
    const ep = modalState.epoch;
    modalState.memAiLoading = true;
    modalState.memAiError = "";
    renderOverlay();

    const res = await E.api.postHistoryManage("ai_classify_memories", {
      source_project: modalState.projectKey,
      item_ids: modalState.memories.map(function (m) { return m.id; }),
      hint: (modalState.memAiHint || "").trim(),
      model_mode: modalState.aiModelMode || "accurate",
    });
    if (!modalState.open || modalState.epoch !== ep) return;

    modalState.memAiLoading = false;
    if (!res || !res.ok) {
      const errMsg = (res && (res.detail || res.error)) || "AI 记忆归属分析失败";
      modalState.memAiError = String(errMsg);
      E.toast("AI 记忆分析失败：" + errMsg, "danger");
      renderOverlay();
      return;
    }

    const items = Array.isArray(res.items) ? res.items : [];
    items.forEach(function (it) {
      let selVal = "__keep__";
      if (it.action === "delete") {
        selVal = "__delete__";
      } else if (it.action === "move" && it.target_project && it.target_project !== modalState.projectKey) {
        selVal = it.target_project;
      } else if (it.action === "create_and_move" && it.suggested_new_project) {
        selVal = "__new__:" + it.suggested_new_project;
      }
      setMemPlanValue(Number(it.item_id), selVal, {
        suggestedNew: it.suggested_new_project || "",
        scope_type: it.scope_type || "",
        affected_skill_or_module: it.affected_skill_or_module || "",
        confidence: Number(it.confidence || 0),
        reason: it.reason || "",
      });
    });

    modalState.memAiSummary = res.overall_summary || "";
    modalState.memAiModel = res.model || "";
    modalState.memAiElapsedMs = Number(res.elapsed_ms || 0);
    E.toast("✨ AI 已完成 " + items.length + " 条演进记忆的逐条预判，可微调后一键落库（绝不绑别名）");
    renderOverlay();
  }

  async function executeMemBatchTriage() {
    if (!modalState.projectKey || !E.api || typeof E.api.postHistoryManage !== "function") return;
    const summary = computeMemTriageSummary();
    if (!summary.ops.length) {
      E.toast("请先为至少一条演进记忆选择目标项目或标为作废", "warn");
      return;
    }
    modalState.submitting = true;
    renderOverlay();

    const res = await E.api.postHistoryManage("batch_triage_memories", {
      source_project: modalState.projectKey,
      operations: summary.ops,
      auto_retire_empty: true,
    });

    modalState.submitting = false;
    if (!res || !res.ok) {
      E.toast("记忆分拣落库失败：" + ((res && res.error) || "请求错误"), "danger");
      renderOverlay();
      return;
    }

    modalState.dirty = true;
    modalState.memSelectedIds = new Set();
    modalState.memPlanById = {};
    modalState.memAiSummary = "";
    modalState.memAiError = "";
    if (res.retired_empty_shell) {
      modalState.shellRetired = true;
    }

    const parts = [];
    if (res.moved_count) parts.push("移动 " + res.moved_count + " 条");
    if (res.deleted_count) parts.push("作废 " + res.deleted_count + " 条");
    if (res.workstreams_moved) parts.push("同步续接流 " + res.workstreams_moved + " 条");
    const createdSuffix = (res.created_projects && res.created_projects.length)
      ? "，并新建正式项目「" + res.created_projects.map(function (p) { return p.display_name || p.project; }).join("、") + "」"
      : "";
    const retireSuffix = res.retired_empty_shell ? "；原空壳已自动收尾退场" : "";
    E.toast("✨ 演进记忆分拣落库成功：" + (parts.join(" · ") || "已更新") + createdSuffix + retireSuffix + "（未绑定别名，可撤回）");

    if (E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules();
    }
    await Promise.all([loadProjectMemories(), loadProjectBlocks("")]);
  }

  async function executeRetireEmptyShell() {
    if (!modalState.projectKey || !E.api || typeof E.api.postHistoryManage !== "function") return;
    modalState.submitting = true;
    renderOverlay();
    const res = await E.api.postHistoryManage("retire_empty_project", {
      project: modalState.projectKey,
    });
    modalState.submitting = false;
    if (!res || !res.ok) {
      E.toast("收尾空壳失败：" + ((res && res.error) || "请求错误"), "danger");
      renderOverlay();
      return;
    }
    modalState.dirty = true;
    modalState.shellRetired = true;
    E.toast("✓ 已收尾空壳历史项目「" + (modalState.projectTitle || modalState.projectKey) + "」（未绑定别名，可撤回）");
    if (E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules();
    }
    renderOverlay();
  }

  async function runAiClassify(forceRefresh) {
    const blk = currentBlock();
    if (!blk || !E.api || typeof E.api.postHistoryManage !== "function") return;
    if (!forceRefresh && modalState.aiPlansByBlock[blk.block_id]) {
      modalState.aiActiveView = true;
      modalState.aiError = "";
      renderOverlay();
      return;
    }
    const ep = modalState.epoch;
    const bid = blk.block_id;
    modalState.aiLoading = true;
    modalState.aiError = "";
    renderOverlay();

    // Ensure all messages of this block are loaded in parallel so every classified group immediately displays its real content!
    const loadAllPromise = modalState.hasMore ? loadMessages(bid, true, true) : Promise.resolve();
    const aiPromise = E.api.postHistoryManage("ai_classify_block", {
      block_id: bid,
      source_project: modalState.projectKey,
      hint: (modalState.aiHint || "").trim(),
      model_mode: modalState.aiModelMode || "accurate",
    });

    const res = await aiPromise;
    await loadAllPromise;
    if (!modalState.open || modalState.epoch !== ep || modalState.selectedBlockId !== bid) return;

    modalState.aiLoading = false;
    if (!res || !res.ok) {
      const errMsg = (res && (res.detail || res.error)) || "AI 分类请求失败";
      modalState.aiError = String(errMsg);
      E.toast("AI 分类失败：" + errMsg, "danger");
      renderOverlay();
      return;
    }

    const rawTurns = Array.isArray(res.turns) ? res.turns : [];
    const editableTurns = rawTurns.map(function (t) {
      let selVal = "__keep__";
      if (t.action === "move" && t.target_project && t.target_project !== modalState.projectKey) {
        selVal = t.target_project;
      } else if (t.action === "create_and_move" && t.suggested_new_project) {
        selVal = "__new__:" + t.suggested_new_project;
      }
      return {
        turn_id: Number(t.turn_id || 0),
        ordinals: Array.isArray(t.ordinals) ? t.ordinals : [],
        start_ordinal: Number(t.start_ordinal || 0),
        end_ordinal: Number(t.end_ordinal || 0),
        message_count: Number(t.message_count || (t.ordinals ? t.ordinals.length : 0)),
        first_at: t.first_at || "",
        last_at: t.last_at || "",
        user_excerpt: t.user_excerpt || "",
        assistant_excerpt: t.assistant_excerpt || "",
        scope_type: t.scope_type || "other",
        affected_skill_or_module: t.affected_skill_or_module || "",
        topic_title: t.topic_title || "",
        target_display_name: t.target_display_name || "",
        suggested_new_project: t.suggested_new_project || "",
        confidence: Number(t.confidence || 0.78),
        reason: t.reason || "",
        selectedValue: selVal,
        checked: !!t.checked && selVal !== "__keep__",
      };
    });

    modalState.aiPlansByBlock[bid] = {
      block_id: bid,
      total_messages: Number(res.total_messages || modalState.totalMessages || 0),
      total_turns: Number(res.total_turns || editableTurns.length),
      overall_summary: res.overall_summary || "",
      model: res.model || "",
      elapsed_ms: Number(res.elapsed_ms || 0),
      turns: editableTurns,
      groupTitles: {},
      collapsedGroups: new Set(),
      expandedTurns: new Set(),
    };
    modalState.aiActiveView = true;
    const grps = computeDisplayGroups(modalState.aiPlansByBlock[bid], modalState.aiViewMode);
    E.toast("✨ 已在右侧按 " + grps.length + " 个项目分组整理完毕，可直接核对并单轮微调");
    renderOverlay();
  }

  async function executeAiBatchSplit(onlyGroupKey) {
    const blk = currentBlock();
    const plan = currentAiPlan();
    if (!blk || !plan || !E.api || typeof E.api.postHistoryManage !== "function") return;
    const execPayload = buildExecutionPayload(plan, modalState.aiViewMode, onlyGroupKey || null);
    if (!execPayload.groups.length) {
      E.toast("请先勾选至少一个待移动项目组或轮次", "warn");
      return;
    }

    modalState.submitting = true;
    renderOverlay();

    const res = await E.api.postHistoryManage("batch_split_block_messages", {
      source_block_id: blk.block_id,
      groups: execPayload.groups.map(function (g) {
        return {
          target_project: g.target_project,
          ordinals: g.ordinals,
          title: g.title,
          create_new_project: !!g.create_new_project,
          new_project_name: g.new_project_name || "",
        };
      }),
    });

    modalState.submitting = false;
    if (!res || !res.ok) {
      E.toast("拆分落库失败：" + ((res && res.error) || "请求错误"), "danger");
      renderOverlay();
      return;
    }

    modalState.dirty = true;
    modalState.selectedOrds = new Set();
    modalState.anchorOrd = null;
    modalState.lastClickedOrd = null;
    modalState.customTitle = "";
    modalState.aiActiveView = false;
    delete modalState.aiPlansByBlock[blk.block_id];

    const createdSuffix = (res.created_projects && res.created_projects.length)
      ? "，并新建正式项目「" + res.created_projects.map(function (p) { return p.display_name || p.project; }).join("、") + "」"
      : "";
    const retiredList = Array.isArray(res.retired_empty_projects) ? res.retired_empty_projects : [];
    if (retiredList.some(function (k) { return String(k).toLowerCase() === String(modalState.projectKey).toLowerCase(); })) {
      modalState.shellRetired = true;
    }
    const retireSuffix = modalState.shellRetired ? "；原空壳已自动收尾退场" : "";
    if (res.moved_whole_block) {
      E.toast("✨ 已完成 " + (res.group_count || execPayload.groups.length) + " 组拆分，全部 " + (res.total_messages_moved || execPayload.totalMessages) + " 条消息已落库" + createdSuffix + retireSuffix + "（物理文件零改动，可撤回）");
    } else {
      E.toast("✨ 已完成 " + (res.group_count || execPayload.groups.length) + " 组拆分，共移动 " + (res.total_messages_moved || execPayload.totalMessages) + " 条消息（原会话保留 " + (res.remaining_count || 0) + " 条" + createdSuffix + "，可撤回）");
    }

    if (E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules();
    }
    await loadProjectBlocks(res.moved_whole_block ? "" : blk.block_id);
  }

  async function runBatchAiClassify(forceRefresh) {
    if (!modalState.projectKey || !modalState.blocks.length || !E.api || typeof E.api.postHistoryManage !== "function") return;
    const visBlocks = filteredBlocks();
    let targetIds = modalState.blocks
      .filter(function (b) { return modalState.checkedBlockIds.has(b.block_id); })
      .map(function (b) { return b.block_id; });

    if (!forceRefresh && !targetIds.length && modalState.batchAiPlan && (modalState.batchAiPlan.items || []).length) {
      modalState.batchAiView = true;
      modalState.batchAiError = "";
      renderOverlay();
      return;
    }

    if (!targetIds.length) {
      // Auto-select all currently visible blocks so "全选 + AI 分类" works in 1 click!
      const srcList = visBlocks.length ? visBlocks : modalState.blocks;
      srcList.forEach(function (b) { modalState.checkedBlockIds.add(b.block_id); });
      targetIds = srcList.map(function (b) { return b.block_id; });
    }
    if (!targetIds.length) {
      E.toast("当前项目暂无可分类的会话", "warn");
      return;
    }

    const ep = modalState.epoch;
    modalState.batchAiView = true;
    modalState.batchAiLoading = true;
    modalState.batchAiError = "";
    modalState.batchAiProgress = "正在批量分类 " + targetIds.length + " 段会话…";
    renderOverlay();

    const CHUNK = 60;
    const mergedItems = [];
    const summaries = [];
    let totalElapsed = 0;
    let totalMixed = 0;
    let usedModel = "";

    for (let offset = 0; offset < targetIds.length; offset += CHUNK) {
      const slice = targetIds.slice(offset, offset + CHUNK);
      if (targetIds.length > CHUNK) {
        modalState.batchAiProgress = "正在批量分类 " + Math.min(offset + slice.length, targetIds.length) + " / " + targetIds.length + " 段会话…";
        renderOverlay();
      }
      const res = await E.api.postHistoryManage("ai_classify_blocks", {
        source_project: modalState.projectKey,
        block_ids: slice,
        hint: (modalState.batchAiHint || "").trim(),
        model_mode: modalState.aiModelMode || "accurate",
      });
      if (!modalState.open || modalState.epoch !== ep) return;
      if (!res || !res.ok) {
        const errMsg = (res && (res.detail || res.error)) || "批量 AI 分类请求失败";
        modalState.batchAiLoading = false;
        modalState.batchAiProgress = "";
        modalState.batchAiError = String(errMsg);
        E.toast("批量 AI 分类失败：" + errMsg, "danger");
        renderOverlay();
        return;
      }
      usedModel = res.model || usedModel;
      totalElapsed += Number(res.elapsed_ms || 0);
      totalMixed += Number(res.mixed_count || 0);
      if (res.overall_summary) summaries.push(String(res.overall_summary).trim());
      const rawBlocks = Array.isArray(res.blocks) ? res.blocks : [];
      rawBlocks.forEach(function (it) {
        let selVal = "__keep__";
        if (it.action === "move" && it.target_project && it.target_project !== modalState.projectKey) {
          selVal = it.target_project;
        } else if (it.action === "create_and_move" && it.suggested_new_project) {
          selVal = "__new__:" + it.suggested_new_project;
          if (modalState.memDraftNewNames) modalState.memDraftNewNames.add(it.suggested_new_project);
        }
        mergedItems.push({
          block_id: String(it.block_id || ""),
          title: it.title || it.block_id || "",
          adapter: it.adapter || "codex",
          message_count: Number(it.message_count || 0),
          turn_count: Number(it.turn_count || 0),
          observed_first_at: it.observed_first_at || "",
          observed_last_at: it.observed_last_at || "",
          origin_workspace_name: it.origin_workspace_name || "",
          user_excerpt: it.user_excerpt || "",
          scope_type: it.scope_type || "other",
          affected_skill_or_module: it.affected_skill_or_module || "",
          target_display_name: it.target_display_name || "",
          suggested_new_project: it.suggested_new_project || "",
          is_mixed: !!it.is_mixed,
          confidence: Number(it.confidence || 0.78),
          reason: it.reason || "",
          selectedValue: selVal,
          checked: !!it.checked && selVal !== "__keep__",
        });
      });
    }

    modalState.batchAiLoading = false;
    modalState.batchAiProgress = "";
    modalState.batchAiPlan = {
      items: mergedItems,
      overall_summary: Array.from(new Set(summaries)).join("；").slice(0, 280),
      model: usedModel,
      elapsed_ms: totalElapsed,
      mixed_count: totalMixed,
      collapsedGroups: new Set(),
    };
    modalState.batchAiView = true;
    const grps = computeBatchBlockGroups(modalState.batchAiPlan);
    E.toast("✨ 已完成 " + mergedItems.length + " 段会话批量 AI 分类（共 " + grps.length + " 个项目分组），可核对微调后一键落库");
    renderOverlay();
  }

  async function executeBatchAiTriage(onlyGroupKey) {
    const plan = modalState.batchAiPlan;
    if (!plan || !E.api || typeof E.api.postHistoryManage !== "function") return;
    const execInfo = buildBatchBlocksExecOps(plan, onlyGroupKey || null);
    if (!execInfo.operations.length) {
      E.toast("请先勾选至少一段待移动的会话", "warn");
      return;
    }

    modalState.submitting = true;
    renderOverlay();

    const res = await E.api.postHistoryManage("batch_triage_blocks", {
      source_project: modalState.projectKey,
      operations: execInfo.operations,
      auto_retire_empty: true,
    });

    modalState.submitting = false;
    if (!res || !res.ok) {
      E.toast("批量落库失败：" + ((res && (res.detail || res.error)) || "请求错误"), "danger");
      renderOverlay();
      return;
    }

    modalState.dirty = true;
    const movedSet = new Set(execInfo.operations.map(function (o) { return o.block_id; }));
    movedSet.forEach(function (bid) {
      modalState.checkedBlockIds.delete(bid);
      delete modalState.aiPlansByBlock[bid];
    });
    if (modalState.batchAiPlan && Array.isArray(modalState.batchAiPlan.items)) {
      modalState.batchAiPlan.items = modalState.batchAiPlan.items.filter(function (it) { return !movedSet.has(it.block_id); });
      if (!modalState.batchAiPlan.items.length || !onlyGroupKey) {
        modalState.batchAiPlan = null;
        modalState.batchAiView = false;
      }
    }
    if (res.retired_empty_shell) {
      modalState.shellRetired = true;
      modalState.batchAiView = false;
    }

    const createdSuffix = (res.created_projects && res.created_projects.length)
      ? "，并新建正式项目「" + res.created_projects.map(function (p) { return p.display_name || p.project; }).join("、") + "」"
      : "";
    const retireSuffix = res.retired_empty_shell ? "；原空壳已自动收尾退场" : "";
    E.toast("✨ 批量归类落库完成：已移动 " + (res.moved_count || execInfo.movedBlocks) + " 段会话至 " + (res.group_count || execInfo.groupCount) + " 个项目" + createdSuffix + retireSuffix + "（物理文件零改动，可撤回）");

    if (E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules();
    }
    await loadProjectBlocks(movedSet.has(modalState.selectedBlockId) ? "" : modalState.selectedBlockId);
  }

  async function executeSplitMove(ordinals, forceWhole) {
    const blk = currentBlock();
    let tgt = modalState.targetProject;
    if (!blk || !tgt || !E.api || typeof E.api.postHistoryManage !== "function") return;
    const isNew = tgt.indexOf("__new__:") === 0;
    const newName = isNew ? tgt.slice(8).trim() : "";
    if (isNew && !newName) return;
    const tgtName = isNew ? newName : (findProjectShortName(tgt) || tgt);

    modalState.submitting = true;
    renderOverlay();

    if (isNew) {
      const cRes = await E.api.postHistoryManage("create_project", {
        project: newName,
        display_name: newName,
        lifecycle: "active",
      });
      if (!cRes || !cRes.ok) {
        modalState.submitting = false;
        E.toast("新建正式项目失败：" + ((cRes && cRes.error) || "请求错误"), "danger");
        renderOverlay();
        return;
      }
      tgt = cRes.project || newName;
      modalState.targetProject = tgt;
    }

    let res;
    if (forceWhole) {
      res = await E.api.postHistoryManage("assign_blocks", {
        block_ids: [blk.block_id],
        target_project: tgt,
        reason: "session_modal_move_whole",
      });
    } else {
      res = await E.api.postHistoryManage("split_block_messages", {
        source_block_id: blk.block_id,
        ordinals: ordinals,
        target_project: tgt,
        title: (modalState.customTitle || "").trim(),
      });
    }

    modalState.submitting = false;
    if (!res || !res.ok) {
      E.toast("移动失败：" + ((res && res.error) || "请求错误"), "danger");
      renderOverlay();
      return;
    }

    modalState.dirty = true;
    modalState.selectedOrds = new Set();
    modalState.anchorOrd = null;
    modalState.lastClickedOrd = null;
    modalState.customTitle = "";
    modalState.aiActiveView = false;
    delete modalState.aiPlansByBlock[blk.block_id];

    const movedAll = forceWhole || res.mode === "moved_whole_block";
    if (movedAll) {
      E.toast("已将整段会话移入「" + tgtName + "」（物理文件零改动，可撤回）");
    } else {
      E.toast("已将 " + (res.moved_count || ordinals.length) + " 条消息拆入「" + tgtName + "」（原会话保留 " + (res.remaining_count || 0) + " 条，可撤回）");
    }

    if (E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules();
    }
    await loadProjectBlocks(movedAll ? "" : blk.block_id);
  }

  async function executeDeleteBlock() {
    const blk = currentBlock();
    if (!blk || !E.api || typeof E.api.postHistoryManage !== "function") return;
    if (typeof root.confirm === "function") {
      const ok = root.confirm(
        "确定要删除这段会话吗？\n\n" +
        "会话：「" + (blk.title || blk.block_id) + "」（当前剩余 " + Math.max(modalState.totalMessages, modalState.messages.length) + " 条消息）\n\n" +
        "说明：只会将此会话移入回收站，不会影响你已拆移到其他项目的消息，也不会删除该项目的演进记忆，可随时从回收站恢复。"
      );
      if (!ok) return;
    }
    modalState.submitting = true;
    renderOverlay();
    const res = await E.api.postHistoryManage("delete", {
      kind: "block",
      project: modalState.projectKey,
      key: blk.block_id,
      title: blk.title || blk.block_id,
    });
    modalState.submitting = false;
    if (!res || !res.ok) {
      E.toast("删除会话失败：" + ((res && res.error) || "请求错误"), "danger");
      renderOverlay();
      return;
    }
    modalState.dirty = true;
    modalState.selectedOrds = new Set();
    modalState.anchorOrd = null;
    modalState.lastClickedOrd = null;
    modalState.aiActiveView = false;
    delete modalState.aiPlansByBlock[blk.block_id];
    E.toast("已将该会话移入回收站（已拆走的消息与项目记忆均完好保留）");
    if (E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules();
    }
    await loadProjectBlocks("");
  }

  function selectRangeBetween(ordA, ordB) {
    const lo = Math.min(ordA, ordB);
    const hi = Math.max(ordA, ordB);
    modalState.messages.forEach(function (m) {
      if (m.ordinal >= lo && m.ordinal <= hi) modalState.selectedOrds.add(m.ordinal);
    });
  }

  E.openProjectSessionModal = function (projectKey, initialTab) {
    const key = String(projectKey || "").trim();
    if (!key) return;
    const allProjs = (E.state && E.state.histAttributionRules && E.state.histAttributionRules.all_projects) || [];
    const proj = allProjs.find(function (p) { return p.project === key; });
    const lc = proj ? (proj.lifecycle || proj.status || "active") : "active";
    const initForced = initialTab === "memories" || initialTab === "sessions";
    let startTab = "sessions";
    if (initialTab === "memories") {
      startTab = "memories";
    } else if (initialTab === "sessions") {
      startTab = "sessions";
    } else if (proj && Number(proj.block_count || 0) === 0 && Number(proj.memory_count || 0) > 0) {
      startTab = "memories";
    }

    modalState.open = true;
    modalState.epoch += 1;
    modalState.projectKey = key;
    modalState.projectTitle = proj ? (proj.display_name || proj.project) : key;
    modalState.activeTab = startTab;
    modalState.initialTabForced = initForced;
    modalState.isCurrentUnconfirmed = !!(proj && !proj.managed && lc !== "archived" && lc !== "ignored");
    modalState.shellRetired = false;
    modalState.blocks = [];
    modalState.blockQuery = "";
    modalState.selectedBlockId = "";
    modalState.messages = [];
    modalState.totalMessages = 0;
    modalState.hasMore = false;
    modalState.nextOffset = 0;
    modalState.selectedOrds = new Set();
    modalState.anchorOrd = null;
    modalState.lastClickedOrd = null;
    modalState.expandedOrds = new Set();
    modalState.customTitle = "";
    modalState.dirty = false;
    modalState.railOpen = null;
    modalState.aiLoading = false;
    modalState.aiError = "";
    modalState.aiPlansByBlock = {};
    modalState.aiActiveView = false;
    modalState.aiViewMode = "by_project";
    modalState.aiDensity = "digest";
    modalState.aiHintOpen = false;
    modalState.aiHint = "";
    // Reset multi-session batch AI state
    modalState.checkedBlockIds = new Set();
    modalState.lastCheckedBlockIdx = null;
    modalState.batchAiView = false;
    modalState.batchAiLoading = false;
    modalState.batchAiProgress = "";
    modalState.batchAiError = "";
    modalState.batchAiPlan = null;
    modalState.batchAiViewMode = "by_project";
    modalState.batchAiHintOpen = false;
    modalState.batchAiHint = "";
    // Reset memory triage state
    modalState.loadingMemories = false;
    modalState.memories = [];
    modalState.memQuery = "";
    modalState.memTypeFilter = "all";
    modalState.memSelectedIds = new Set();
    modalState.memExpandedIds = new Set();
    modalState.memPlanById = {};
    modalState.memDraftNewNames = new Set();
    modalState.memBatchTarget = "";
    modalState.memCustomNewName = "";
    modalState.memAiLoading = false;
    modalState.memAiError = "";
    modalState.memAiSummary = "";
    modalState.memAiModel = "";
    modalState.memAiElapsedMs = 0;
    modalState.memAiHintOpen = false;
    modalState.memAiHint = "";
    renderOverlay();
    loadProjectBlocks("");
    loadProjectMemories();
  };

  E.closeProjectSessionModal = function () {
    if (E.pmPicker && typeof E.pmPicker.close === "function") E.pmPicker.close();
    if (!modalState.open) return false;
    const wasDirty = modalState.dirty;
    modalState.open = false;
    modalState.epoch += 1;
    modalState.dirty = false;
    modalState.aiLoading = false;
    modalState.batchAiLoading = false;
    renderOverlay();
    if (wasDirty && E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules().then(function () { if (typeof E.renderAll === "function") E.renderAll(); });
    }
    return true;
  };

  E.isProjectSessionModalOpen = function () {
    return !!modalState.open;
  };

  E._renderProjectSessionModalForTest = function (stateOverride) {
    Object.assign(modalState, stateOverride || {});
    return renderOverlayHtml();
  };

  E._computeDisplayGroupsForTest = function (plan, viewMode) {
    return computeDisplayGroups(plan, viewMode);
  };

  E._computeBatchBlockGroupsForTest = function (plan) {
    return computeBatchBlockGroups(plan);
  };

  E.bindProjectSessionModalEvents = function () {
    const doc = root.document;
    if (!doc) return;

    if (E.pmPicker && typeof E.pmPicker.registerHandler === "function") {
      E.pmPicker.registerHandler("sessionModal", function (ctx, itemId, val) {
        if (!modalState.open) return;
        const nextVal = val || "__keep__";
        if (nextVal.indexOf("__new__:") === 0 && modalState.memDraftNewNames) {
          const nm = nextVal.slice(8).trim();
          if (nm) modalState.memDraftNewNames.add(nm);
        }
        if (ctx === "mem-batch") {
          modalState.memBatchTarget = val || "";
          renderOverlay();
        } else if (ctx === "mem-card") {
          const mid = Number(itemId || 0);
          if (mid > 0) {
            setMemPlanValue(mid, nextVal);
            renderOverlay();
          }
        } else if (ctx === "sess-target") {
          modalState.targetProject = val || "";
          renderOverlay();
        } else if (ctx === "ai-grp") {
          const plan = currentAiPlan();
          if (plan && itemId) {
            const grps = computeDisplayGroups(plan, modalState.aiViewMode);
            const grp = grps.find(function (g) { return g.groupKey === itemId; });
            if (grp) {
              const isKeep = !nextVal || nextVal === "__keep__" || nextVal === modalState.projectKey;
              grp.turns.forEach(function (turn) {
                turn.selectedValue = nextVal;
                turn.checked = !isKeep;
              });
              renderOverlay();
            }
          }
        } else if (ctx === "ai-turn") {
          const tid = Number(itemId || 0);
          const plan = currentAiPlan();
          if (plan && tid) {
            const turn = (plan.turns || []).find(function (x) { return x.turn_id === tid; });
            if (turn) {
              const isKeep = !nextVal || nextVal === "__keep__" || nextVal === modalState.projectKey;
              turn.selectedValue = nextVal;
              turn.checked = !isKeep;
              E.toast("已将 T" + (tid < 10 ? "0" + tid : tid) + " 移至「" + findProjectShortName(nextVal) + "」分组");
              renderOverlay();
            }
          }
        } else if (ctx === "batch-grp") {
          const bplan = modalState.batchAiPlan;
          if (bplan && itemId) {
            const grps = computeBatchBlockGroups(bplan);
            const grp = grps.find(function (g) { return g.groupKey === itemId; });
            if (grp) {
              const isKeep = !nextVal || nextVal === "__keep__" || nextVal === modalState.projectKey;
              grp.items.forEach(function (it) {
                it.selectedValue = nextVal;
                it.checked = !isKeep;
              });
              renderOverlay();
            }
          }
        } else if (ctx === "batch-item") {
          const bplan = modalState.batchAiPlan;
          if (bplan && itemId) {
            const it = (bplan.items || []).find(function (x) { return x.block_id === itemId; });
            if (it) {
              const isKeep = !nextVal || nextVal === "__keep__" || nextVal === modalState.projectKey;
              it.selectedValue = nextVal;
              it.checked = !isKeep;
              E.toast("已将会话移至「" + findProjectShortName(nextVal) + "」分组");
              renderOverlay();
            }
          }
        }
      });
    }

    doc.addEventListener("click", function (ev) {
      if (!modalState.open) return;
      const host = doc.getElementById(OVERLAY_ID);
      if (!host) return;
      if (ev.target === host) {
        E.closeProjectSessionModal();
        return;
      }
      if (!host.contains(ev.target)) return;

      // Left sidebar session block multi-select checkbox (supports Shift range select)
      const blkChk = ev.target.closest && ev.target.closest(".pm-sess-blk-chk");
      if (blkChk) {
        const bid = blkChk.getAttribute("data-bid") || "";
        const idx = Number(blkChk.getAttribute("data-idx"));
        if (bid) {
          const vis = filteredBlocks();
          if (ev.shiftKey && modalState.lastCheckedBlockIdx != null && Number.isFinite(idx)) {
            const lo = Math.min(modalState.lastCheckedBlockIdx, idx);
            const hi = Math.max(modalState.lastCheckedBlockIdx, idx);
            for (let i = lo; i <= hi; i++) {
              if (vis[i]) {
                if (blkChk.checked) modalState.checkedBlockIds.add(vis[i].block_id);
                else modalState.checkedBlockIds.delete(vis[i].block_id);
              }
            }
          } else if (blkChk.checked) {
            modalState.checkedBlockIds.add(bid);
          } else {
            modalState.checkedBlockIds.delete(bid);
          }
          if (Number.isFinite(idx)) modalState.lastCheckedBlockIdx = idx;
          renderOverlay();
        }
        return;
      }

      // Batch AI group checkbox
      const bgrpChk = ev.target.closest && ev.target.closest(".pm-bgrp-chk");
      if (bgrpChk) {
        const gKey = bgrpChk.getAttribute("data-grp-key") || "";
        const bplan = modalState.batchAiPlan;
        if (bplan && gKey) {
          const grps = computeBatchBlockGroups(bplan);
          const grp = grps.find(function (g) { return g.groupKey === gKey; });
          if (grp) {
            grp.items.forEach(function (it) { it.checked = !!bgrpChk.checked; });
            renderOverlay();
          }
        }
        return;
      }

      // Batch AI single session item checkbox
      const bitemChk = ev.target.closest && ev.target.closest(".pm-bitem-chk");
      if (bitemChk) {
        const bid = bitemChk.getAttribute("data-bid") || "";
        const bplan = modalState.batchAiPlan;
        if (bplan && bid) {
          const it = (bplan.items || []).find(function (x) { return x.block_id === bid; });
          if (it) {
            it.checked = !!bitemChk.checked;
            renderOverlay();
          }
        }
        return;
      }

      // Manual message checkbox
      const chk = ev.target.closest && ev.target.closest(".pm-msg-chk");
      if (chk) {
        const rawOrd = chk.getAttribute("data-ord");
        const ord = rawOrd !== null && rawOrd !== "" ? Number(rawOrd) : NaN;
        if (Number.isFinite(ord) && ord >= 0) {
          if (ev.shiftKey && modalState.lastClickedOrd != null) {
            selectRangeBetween(modalState.lastClickedOrd, ord);
          } else if (chk.checked) {
            modalState.selectedOrds.add(ord);
          } else {
            modalState.selectedOrds.delete(ord);
          }
          modalState.lastClickedOrd = ord;
          renderOverlay();
        }
        return;
      }

      // Whole group checkbox
      const grpChk = ev.target.closest && ev.target.closest(".pm-grp-chk");
      if (grpChk) {
        const gKey = grpChk.getAttribute("data-grp-key") || "";
        const plan = currentAiPlan();
        if (plan && gKey) {
          const grps = computeDisplayGroups(plan, modalState.aiViewMode);
          const grp = grps.find(function (g) { return g.groupKey === gKey; });
          if (grp) {
            grp.turns.forEach(function (t) { t.checked = !!grpChk.checked; });
            renderOverlay();
          }
        }
        return;
      }

      // Single turn checkbox
      const turnChk = ev.target.closest && ev.target.closest(".pm-turn-chk");
      if (turnChk) {
        const tid = Number(turnChk.getAttribute("data-turn-id") || 0);
        const plan = currentAiPlan();
        if (plan && tid) {
          const t = (plan.turns || []).find(function (x) { return x.turn_id === tid; });
          if (t) {
            t.checked = !!turnChk.checked;
            renderOverlay();
          }
        }
        return;
      }

      // Memory card checkbox
      const memChk = ev.target.closest && ev.target.closest(".pm-mem-chk");
      if (memChk) {
        const mid = Number(memChk.getAttribute("data-mid") || 0);
        if (mid > 0) {
          if (memChk.checked) modalState.memSelectedIds.add(mid);
          else modalState.memSelectedIds.delete(mid);
          renderOverlay();
        }
        return;
      }

      const btn = ev.target.closest && ev.target.closest("[data-pms-act]");
      if (!btn) return;
      const act = btn.getAttribute("data-pms-act");

      if (act === "close") { E.closeProjectSessionModal(); return; }
      if (act === "switch-tab") {
        const nextTab = btn.getAttribute("data-tab") === "memories" ? "memories" : "sessions";
        modalState.activeTab = nextTab;
        modalState.initialTabForced = true;
        renderOverlay();
        return;
      }
      if (act === "retire-empty-shell") {
        executeRetireEmptyShell();
        return;
      }
      if (act === "mem-type-filter") {
        modalState.memTypeFilter = btn.getAttribute("data-val") || "all";
        renderOverlay();
        return;
      }
      if (act === "mem-toggle-expand") {
        const mid = Number(btn.getAttribute("data-mid") || 0);
        if (mid > 0) {
          if (modalState.memExpandedIds.has(mid)) modalState.memExpandedIds.delete(mid);
          else modalState.memExpandedIds.add(mid);
          renderOverlay();
        }
        return;
      }
      if (act === "mem-toggle-delete") {
        const mid = Number(btn.getAttribute("data-mid") || 0);
        if (mid > 0) {
          const cur = getMemPlan(mid);
          setMemPlanValue(mid, cur.selectedValue === "__delete__" ? "__keep__" : "__delete__");
          renderOverlay();
        }
        return;
      }
      if (act === "mem-toggle-sel-all") {
        const vis = filteredMemories();
        const allSel = vis.length > 0 && vis.every(function (m) { return modalState.memSelectedIds.has(m.id); });
        if (allSel) {
          vis.forEach(function (m) { modalState.memSelectedIds.delete(m.id); });
        } else {
          vis.forEach(function (m) { modalState.memSelectedIds.add(m.id); });
        }
        renderOverlay();
        return;
      }
      if (act === "mem-batch-apply") {
        const tgt = modalState.memBatchTarget || defaultTargetProject();
        if (!tgt || tgt === modalState.projectKey) {
          E.toast("请选择一个不同于当前项目的目标项目", "warn");
          return;
        }
        modalState.memSelectedIds.forEach(function (mid) { setMemPlanValue(mid, tgt); });
        E.toast("已将所选 " + modalState.memSelectedIds.size + " 条记忆预置去向为「" + findProjectShortName(tgt) + "」");
        renderOverlay();
        return;
      }
      if (act === "mem-batch-new") {
        const nm = String(modalState.memCustomNewName || "").trim();
        if (!nm) { E.toast("请先输入要新建的正式项目名称", "warn"); return; }
        const val = "__new__:" + nm;
        if (modalState.memDraftNewNames) modalState.memDraftNewNames.add(nm);
        modalState.memBatchTarget = val;
        modalState.memSelectedIds.forEach(function (mid) { setMemPlanValue(mid, val, { suggestedNew: nm }); });
        modalState.memCustomNewName = "";
        E.toast("已预置为新建正式项目「" + nm + "」，点右上角「🚀 执行落库」后正式建档");
        renderOverlay();
        return;
      }
      if (act === "mem-batch-delete") {
        modalState.memSelectedIds.forEach(function (mid) { setMemPlanValue(mid, "__delete__"); });
        E.toast("已将所选 " + modalState.memSelectedIds.size + " 条记忆标为作废（点「一键执行分拣落库」后生效）");
        renderOverlay();
        return;
      }
      if (act === "mem-batch-keep") {
        modalState.memSelectedIds.forEach(function (mid) { setMemPlanValue(mid, "__keep__"); });
        renderOverlay();
        return;
      }
      if (act === "mem-mark-all-delete") {
        modalState.memories.forEach(function (m) { setMemPlanValue(m.id, "__delete__"); });
        E.toast("已将全部 " + modalState.memories.length + " 条旧记忆标为作废，确认后点右侧「一键执行分拣落库」生效（可撤回）");
        renderOverlay();
        return;
      }
      if (act === "mem-reset-all") {
        modalState.memories.forEach(function (m) { setMemPlanValue(m.id, "__keep__"); });
        renderOverlay();
        return;
      }
      if (act === "mem-ai-run") {
        runMemAiClassify();
        return;
      }
      if (act === "mem-ai-clear-err") {
        modalState.memAiError = "";
        renderOverlay();
        return;
      }
      if (act === "mem-ai-toggle-hint") {
        modalState.memAiHintOpen = !modalState.memAiHintOpen;
        renderOverlay();
        if (modalState.memAiHintOpen) {
          const inp = doc.getElementById("pm-mem-ai-hint");
          if (inp) inp.focus();
        }
        return;
      }
      if (act === "mem-exec-triage") {
        executeMemBatchTriage();
        return;
      }
      if (act === "toggle-rail") {
        modalState.railOpen = !isRailVisible();
        renderOverlay();
        return;
      }
      if (act === "open-full-history") {
        const pk = modalState.projectKey;
        const bid = modalState.selectedBlockId;
        E.closeProjectSessionModal();
        E.state.histGrouping = "project";
        E.state.histSubtab = "browse";
        E.state.histScope = "project";
        E.state.selectedProjectKey = pk;
        E.state.selectedBlockId = bid || null;
        try { if (typeof localStorage !== "undefined") localStorage.setItem("evolvmem.histGrouping", "project"); } catch (_) {}
        if (E.applyAction("goto-tab", { route: "history", sub: "browse" })) E.renderAll();
        return;
      }
      if (act === "toggle-select-all-blocks") {
        const vis = filteredBlocks();
        const allVis = vis.length > 0 && vis.every(function (b) { return modalState.checkedBlockIds.has(b.block_id); });
        if (allVis) {
          vis.forEach(function (b) { modalState.checkedBlockIds.delete(b.block_id); });
        } else {
          vis.forEach(function (b) { modalState.checkedBlockIds.add(b.block_id); });
        }
        modalState.lastCheckedBlockIdx = null;
        renderOverlay();
        return;
      }
      if (act === "clear-block-selection") {
        modalState.checkedBlockIds = new Set();
        modalState.lastCheckedBlockIdx = null;
        renderOverlay();
        return;
      }
      if (act === "batch-ai-run") {
        runBatchAiClassify(false);
        return;
      }
      if (act === "batch-ai-enter") {
        if (modalState.batchAiPlan) {
          modalState.batchAiView = true;
          renderOverlay();
        }
        return;
      }
      if (act === "batch-ai-reclassify") {
        runBatchAiClassify(true);
        return;
      }
      if (act === "batch-ai-exit") {
        modalState.batchAiView = false;
        renderOverlay();
        return;
      }
      if (act === "batch-ai-toggle-hint") {
        modalState.batchAiHintOpen = !modalState.batchAiHintOpen;
        renderOverlay();
        if (modalState.batchAiHintOpen) {
          const inp = doc.getElementById("pm-batch-ai-hint");
          if (inp) inp.focus();
        }
        return;
      }
      if (act === "set-batch-ai-view") {
        const v = btn.getAttribute("data-val") || "by_project";
        modalState.batchAiViewMode = v === "list" ? "list" : "by_project";
        renderOverlay();
        return;
      }
      if (act === "batch-jump-group") {
        const gKey = btn.getAttribute("data-grp-key") || "";
        const bplan = modalState.batchAiPlan;
        if (bplan && gKey && bplan.collapsedGroups && bplan.collapsedGroups.has(gKey)) {
          bplan.collapsedGroups.delete(gKey);
          renderOverlay();
        }
        const cards = doc.querySelectorAll("#" + OVERLAY_ID + " [data-bgrp-key]");
        for (let i = 0; i < cards.length; i++) {
          if (cards[i].getAttribute("data-bgrp-key") === gKey) {
            cards[i].scrollIntoView({ behavior: "smooth", block: "start" });
            break;
          }
        }
        return;
      }
      if (act === "batch-toggle-grp-collapse") {
        const gKey = btn.getAttribute("data-grp-key") || "";
        const bplan = modalState.batchAiPlan;
        if (bplan && gKey) {
          if (!bplan.collapsedGroups) bplan.collapsedGroups = new Set();
          if (bplan.collapsedGroups.has(gKey)) bplan.collapsedGroups.delete(gKey);
          else bplan.collapsedGroups.add(gKey);
          renderOverlay();
        }
        return;
      }
      if (act === "batch-open-block") {
        const bid = btn.getAttribute("data-bid") || "";
        if (bid) {
          modalState.batchAiView = false;
          if (bid !== modalState.selectedBlockId) {
            modalState.selectedBlockId = bid;
            loadMessages(bid, false, false);
          } else {
            renderOverlay();
          }
        }
        return;
      }
      if (act === "batch-ai-exec-group") {
        executeBatchAiTriage(btn.getAttribute("data-grp-key") || "");
        return;
      }
      if (act === "batch-ai-exec-all") {
        executeBatchAiTriage(null);
        return;
      }
      if (act === "select-block") {
        const bid = btn.getAttribute("data-bid") || "";
        if (bid) {
          const wasBatch = modalState.batchAiView;
          modalState.batchAiView = false;
          if (bid !== modalState.selectedBlockId) {
            modalState.selectedBlockId = bid;
            loadMessages(bid, false, false);
          } else if (wasBatch) {
            renderOverlay();
          }
        }
        return;
      }
      if (act === "ai-run-or-enter") {
        if (isAiClassifiedMode()) {
          runAiClassify(true);
        } else if (currentAiPlan()) {
          modalState.aiActiveView = true;
          renderOverlay();
        } else {
          runAiClassify(true);
        }
        return;
      }
      if (act === "ai-reclassify") {
        runAiClassify(true);
        return;
      }
      if (act === "ai-exit") {
        modalState.aiActiveView = false;
        renderOverlay();
        return;
      }
      if (act === "ai-clear-err") {
        modalState.aiError = "";
        renderOverlay();
        return;
      }
      if (act === "ai-toggle-hint") {
        modalState.aiHintOpen = !modalState.aiHintOpen;
        renderOverlay();
        if (modalState.aiHintOpen) {
          const inp = doc.getElementById("pm-ai-hint");
          if (inp) inp.focus();
        }
        return;
      }
      if (act === "set-ai-view") {
        const v = btn.getAttribute("data-val") || "by_project";
        modalState.aiViewMode = v === "timeline" ? "timeline" : "by_project";
        renderOverlay();
        return;
      }
      if (act === "set-ai-density") {
        const v = btn.getAttribute("data-val") || "digest";
        modalState.aiDensity = v === "full" ? "full" : "digest";
        renderOverlay();
        return;
      }
      if (act === "jump-group") {
        const gKey = btn.getAttribute("data-grp-key") || "";
        const plan = currentAiPlan();
        if (plan && gKey && plan.collapsedGroups && plan.collapsedGroups.has(gKey)) {
          plan.collapsedGroups.delete(gKey);
          renderOverlay();
        }
        const cards = doc.querySelectorAll("#" + OVERLAY_ID + " .pm-grp-card");
        for (let i = 0; i < cards.length; i++) {
          if (cards[i].getAttribute("data-grp-key") === gKey) {
            cards[i].scrollIntoView({ behavior: "smooth", block: "start" });
            break;
          }
        }
        return;
      }
      if (act === "toggle-grp-collapse") {
        const gKey = btn.getAttribute("data-grp-key") || "";
        const plan = currentAiPlan();
        if (plan && gKey) {
          if (!plan.collapsedGroups) plan.collapsedGroups = new Set();
          if (plan.collapsedGroups.has(gKey)) plan.collapsedGroups.delete(gKey);
          else plan.collapsedGroups.add(gKey);
          renderOverlay();
        }
        return;
      }
      if (act === "toggle-turn-raw") {
        const tid = Number(btn.getAttribute("data-turn-id") || 0);
        const plan = currentAiPlan();
        if (plan && tid) {
          if (!plan.expandedTurns) plan.expandedTurns = new Set();
          if (plan.expandedTurns.has(tid)) plan.expandedTurns.delete(tid);
          else plan.expandedTurns.add(tid);
          renderOverlay();
        }
        return;
      }
      if (act === "ai-exec-group") {
        executeAiBatchSplit(btn.getAttribute("data-grp-key") || "");
        return;
      }
      if (act === "ai-exec-all") {
        executeAiBatchSplit(null);
        return;
      }
      if (act === "toggle-expand") {
        const ord = Number(btn.getAttribute("data-ord") || 0);
        if (modalState.expandedOrds.has(ord)) modalState.expandedOrds.delete(ord);
        else modalState.expandedOrds.add(ord);
        renderOverlay();
        return;
      }
      if (act === "set-anchor") {
        const ord = Number(btn.getAttribute("data-ord") || 0);
        modalState.anchorOrd = modalState.anchorOrd === ord ? null : ord;
        if (modalState.anchorOrd != null) modalState.selectedOrds.add(ord);
        renderOverlay();
        return;
      }
      if (act === "select-to-anchor") {
        const rawOrd = btn.getAttribute("data-ord");
        const ord = rawOrd !== null && rawOrd !== "" ? Number(rawOrd) : NaN;
        if (modalState.anchorOrd != null && Number.isFinite(ord) && ord >= 0) {
          selectRangeBetween(modalState.anchorOrd, ord);
          modalState.anchorOrd = null;
          renderOverlay();
        }
        return;
      }
      if (act === "select-turn") {
        const startIdx = Number(btn.getAttribute("data-idx") || -1);
        if (startIdx >= 0 && startIdx < modalState.messages.length) {
          modalState.selectedOrds.add(modalState.messages[startIdx].ordinal);
          for (let i = startIdx + 1; i < modalState.messages.length; i++) {
            if (String(modalState.messages[i].role || "").toLowerCase() === "user") break;
            modalState.selectedOrds.add(modalState.messages[i].ordinal);
          }
          renderOverlay();
        }
        return;
      }
      if (act === "toggle-select-loaded") {
        const allSel = modalState.messages.length > 0 && modalState.messages.every(function (m) { return modalState.selectedOrds.has(m.ordinal); });
        if (allSel) modalState.selectedOrds = new Set();
        else modalState.messages.forEach(function (m) { modalState.selectedOrds.add(m.ordinal); });
        modalState.anchorOrd = null;
        renderOverlay();
        return;
      }
      if (act === "clear-selection") {
        modalState.selectedOrds = new Set();
        modalState.anchorOrd = null;
        renderOverlay();
        return;
      }
      if (act === "load-more") {
        loadMessages(modalState.selectedBlockId, true, false);
        return;
      }
      if (act === "load-all") {
        loadMessages(modalState.selectedBlockId, true, true);
        return;
      }
      if (act === "move-whole-block") {
        executeSplitMove([], true);
        return;
      }
      if (act === "delete-block") {
        executeDeleteBlock();
        return;
      }
      if (act === "submit-move") {
        const ords = Array.from(modalState.selectedOrds).sort(function (a, b) { return a - b; });
        if (!ords.length) { E.toast("请先勾选要移动的消息", "warn"); return; }
        executeSplitMove(ords, false);
        return;
      }
    });

    function refreshSessionListOnly() {
      const listEl = doc.getElementById("pm-sess-list-scroll");
      const selBar = doc.getElementById("pm-sess-select-bar");
      const batchBar = doc.getElementById("pm-sess-batch-bar");
      if (listEl && typeof doc.createElement === "function") {
        const prevY = listEl.scrollTop || 0;
        const tpl = doc.createElement("template");
        tpl.innerHTML = renderOverlayHtml();
        const freshList = tpl.content.getElementById("pm-sess-list-scroll");
        const freshSelBar = tpl.content.getElementById("pm-sess-select-bar");
        const freshBatchBar = tpl.content.getElementById("pm-sess-batch-bar");
        if (freshList) listEl.innerHTML = freshList.innerHTML;
        if (selBar && freshSelBar) selBar.innerHTML = freshSelBar.innerHTML;
        if (batchBar && freshBatchBar) batchBar.innerHTML = freshBatchBar.innerHTML;
        listEl.scrollTop = prevY;
        return;
      }
      renderOverlay();
    }

    function refreshMemListOnly() {
      const listEl = doc.getElementById("pm-mem-list-scroll");
      const cntEl = doc.getElementById("pm-mem-filter-count");
      if (listEl && typeof doc.createElement === "function") {
        const prevY = listEl.scrollTop || 0;
        const tpl = doc.createElement("template");
        tpl.innerHTML = renderOverlayHtml();
        const freshList = tpl.content.getElementById("pm-mem-list-scroll");
        const freshCnt = tpl.content.getElementById("pm-mem-filter-count");
        if (freshList) listEl.innerHTML = freshList.innerHTML;
        if (cntEl && freshCnt) cntEl.textContent = freshCnt.textContent;
        listEl.scrollTop = prevY;
        return;
      }
      renderOverlay();
    }

    let sessSearchComposing = false;
    let memSearchComposing = false;
    doc.addEventListener("compositionstart", function (ev) {
      if (ev.target && ev.target.id === "pm-sess-search") sessSearchComposing = true;
      if (ev.target && ev.target.id === "pm-mem-search") memSearchComposing = true;
    });
    doc.addEventListener("compositionend", function (ev) {
      if (!modalState.open) return;
      if (ev.target && ev.target.id === "pm-sess-search") {
        sessSearchComposing = false;
        modalState.blockQuery = ev.target.value;
        refreshSessionListOnly();
      } else if (ev.target && ev.target.id === "pm-mem-search") {
        memSearchComposing = false;
        modalState.memQuery = ev.target.value;
        refreshMemListOnly();
      }
    });

    doc.addEventListener("input", function (ev) {
      if (!modalState.open) return;
      const t = ev.target;
      if (!t) return;
      if (t.id === "pm-sess-search") {
        if (ev.isComposing || sessSearchComposing) return;
        modalState.blockQuery = t.value;
        refreshSessionListOnly();
      } else if (t.id === "pm-mem-search") {
        if (ev.isComposing || memSearchComposing) return;
        modalState.memQuery = t.value;
        refreshMemListOnly();
      } else if (t.id === "pm-mem-ai-hint") {
        modalState.memAiHint = t.value;
      } else if (t.id === "pm-mem-new-name") {
        modalState.memCustomNewName = t.value;
      } else if (t.id === "pm-sess-split-title") {
        modalState.customTitle = t.value;
      } else if (t.id === "pm-ai-hint") {
        modalState.aiHint = t.value;
      } else if (t.id === "pm-batch-ai-hint") {
        modalState.batchAiHint = t.value;
      } else if (t.hasAttribute && t.hasAttribute("data-grp-title")) {
        const gKey = t.getAttribute("data-grp-title") || "";
        const plan = currentAiPlan();
        if (plan && gKey) {
          if (!plan.groupTitles) plan.groupTitles = {};
          plan.groupTitles[gKey] = t.value;
        }
      }
    });

    doc.addEventListener("change", function (ev) {
      if (!modalState.open) return;
      const t = ev.target;
      if (!t) return;
      if (t.id === "pm-sess-target") {
        modalState.targetProject = t.value || "";
      } else if (t.id === "pm-mem-batch-target") {
        modalState.memBatchTarget = t.value || "";
      } else if (t.id === "pm-ai-model-mode") {
        modalState.aiModelMode = t.value === "fast" ? "fast" : "accurate";
      } else if (t.hasAttribute && t.hasAttribute("data-mem-target")) {
        const mid = Number(t.getAttribute("data-mem-target") || 0);
        const nextVal = t.value || "__keep__";
        if (mid > 0) {
          setMemPlanValue(mid, nextVal);
          renderOverlay();
        }
      } else if (t.hasAttribute && t.hasAttribute("data-grp-target")) {
        const gKey = t.getAttribute("data-grp-target") || "";
        const nextVal = t.value || "__keep__";
        const plan = currentAiPlan();
        if (plan && gKey) {
          const grps = computeDisplayGroups(plan, modalState.aiViewMode);
          const grp = grps.find(function (g) { return g.groupKey === gKey; });
          if (grp) {
            const isKeep = !nextVal || nextVal === "__keep__" || nextVal === modalState.projectKey;
            grp.turns.forEach(function (turn) {
              turn.selectedValue = nextVal;
              turn.checked = !isKeep;
            });
            renderOverlay();
          }
        }
      } else if (t.hasAttribute && t.hasAttribute("data-turn-target")) {
        const tid = Number(t.getAttribute("data-turn-target") || 0);
        const nextVal = t.value || "__keep__";
        const plan = currentAiPlan();
        if (plan && tid) {
          const turn = (plan.turns || []).find(function (x) { return x.turn_id === tid; });
          if (turn) {
            const isKeep = !nextVal || nextVal === "__keep__" || nextVal === modalState.projectKey;
            turn.selectedValue = nextVal;
            turn.checked = !isKeep;
            E.toast("已将 T" + (tid < 10 ? "0" + tid : tid) + " 移至「" + findProjectShortName(nextVal) + "」分组");
            renderOverlay();
          }
        }
      }
    });

    doc.addEventListener("keydown", function (ev) {
      if (!modalState.open) return;
      if (ev.key === "Enter" && ev.target && ev.target.id === "pm-ai-hint") {
        ev.preventDefault();
        runAiClassify(true);
        return;
      }
      if (ev.key === "Enter" && ev.target && ev.target.id === "pm-batch-ai-hint") {
        ev.preventDefault();
        runBatchAiClassify(true);
        return;
      }
      if (ev.key === "Enter" && ev.target && ev.target.id === "pm-mem-ai-hint") {
        ev.preventDefault();
        runMemAiClassify();
        return;
      }
      if (ev.key === "Escape") {
        if (E.pmPicker && typeof E.pmPicker.isOpen === "function" && E.pmPicker.isOpen()) {
          return;
        }
        ev.preventDefault();
        ev.stopPropagation();
        E.closeProjectSessionModal();
      }
    }, true);
  };
})(typeof window !== "undefined" ? window : globalThis);
