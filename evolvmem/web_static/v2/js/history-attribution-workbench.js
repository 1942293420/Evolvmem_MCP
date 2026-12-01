/* EvolvMem Web Console v2 — Full-Page Drag-and-Drop Project Attribution Workbench */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = function (v) { return typeof E.esc === "function" ? E.esc(v) : String(v == null ? "" : v); };

  function shortDate(iso) {
    const t = String(iso || "").trim();
    return t.length >= 10 ? t.slice(0, 10) : t;
  }

  function ensureState() {
    const s = E.state;
    if (!s.attrLeftTab) s.attrLeftTab = "projects";
    if (!s.attrLeftFilter) s.attrLeftFilter = s.attrLeftTab === "workspaces" ? "unbound" : "unconfirmed";
    if (typeof s.attrLeftQuery !== "string") s.attrLeftQuery = "";
    if (!s.attrLeftSort) s.attrLeftSort = "blocks";
    if (!s.attrRightFilter) s.attrRightFilter = "managed";
    if (typeof s.attrRightQuery !== "string") s.attrRightQuery = "";
    if (!s.attrDropMode) s.attrDropMode = "alias";
    if (!Array.isArray(s.attrSelectedKeys)) s.attrSelectedKeys = [];
    if (!Array.isArray(s.attrPinnedTargets)) s.attrPinnedTargets = [];
    if (typeof s.attrActiveTarget !== "string") s.attrActiveTarget = "";
    return s;
  }

  E.pinAttrTarget = function (projectKey) {
    const s = ensureState();
    const k = String(projectKey || "").trim();
    if (!k) return;
    s.attrPinnedTargets = [k].concat(s.attrPinnedTargets.filter(function (x) { return x !== k; })).slice(0, 15);
    s.attrActiveTarget = k;
  };

  function getFilteredLeftProjects(rules, s) {
    const all = (rules && rules.all_projects) || [];
    const q = (s.attrLeftQuery || "").trim().toLowerCase();
    const filter = s.attrLeftFilter || "unassigned_parent";
    let list = all.filter(function (p) {
      const lc = p.lifecycle || (p.status === "archived" ? "archived" : "active");
      if (filter === "unconfirmed" && (p.managed || p.parent_project || lc === "ignored" || lc === "archived")) return false;
      if (filter === "unassigned_parent" && (p.parent_project || lc === "ignored")) return false;
      if (filter === "children" && !p.parent_project) return false;
      if (filter === "archived" && lc !== "archived" && lc !== "ignored" && String(p.project || "").indexOf("archive-") !== 0) return false;
      if (q) {
        const hay = [p.project, p.display_name, p.parent_project, p.parent_display_name].concat(p.origin_folders || []).join(" ").toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });
    if (s.attrLeftSort === "name") {
      list = list.slice().sort(function (a, b) {
        return String(a.display_name || a.project).localeCompare(String(b.display_name || b.project), "zh-CN");
      });
    } else {
      list = list.slice().sort(function (a, b) {
        return (b.block_count || 0) - (a.block_count || 0) || String(a.project).localeCompare(String(b.project));
      });
    }
    return list;
  }

  function getFilteredLeftWorkspaces(rules, s) {
    const all = (rules && rules.all_workspaces) || [];
    const q = (s.attrLeftQuery || "").trim().toLowerCase();
    const filter = s.attrLeftFilter || "unbound";
    let list = all.filter(function (w) {
      if (filter === "unbound" && (w.bound_project || w.is_generic)) return false;
      if (filter === "bound" && !w.bound_project) return false;
      if (filter === "generic" && !w.is_generic) return false;
      if (q) {
        const hay = [w.name, w.workspace_path, w.workspace_key, w.bound_project, w.bound_project_display_name].join(" ").toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });
    if (s.attrLeftSort === "name") {
      list = list.slice().sort(function (a, b) {
        return String(a.name || "").localeCompare(String(b.name || ""), "zh-CN");
      });
    } else {
      list = list.slice().sort(function (a, b) {
        return (Number(!!a.is_generic) - Number(!!b.is_generic)) || ((b.block_count || 0) - (a.block_count || 0)) || String(a.name || "").localeCompare(String(b.name || ""));
      });
    }
    return list;
  }

  function getFilteredRightTargets(rules, s) {
    const all = (rules && rules.all_projects) || [];
    const q = (s.attrRightQuery || "").trim().toLowerCase();
    const filter = s.attrRightFilter || "focus";
    const pinnedSet = new Set(s.attrPinnedTargets || []);
    if (s.selectedProjectKey && s.histGrouping !== "workspace") pinnedSet.add(s.selectedProjectKey);
    if (s.attrActiveTarget) pinnedSet.add(s.attrActiveTarget);

    let list;
    if (q) {
      // Searching always scans ALL business projects so nothing is hidden
      list = all.filter(function (p) {
        const wsNames = (p.bound_workspaces || []).map(function (w) { return w.name + " " + w.workspace_path; }).join(" ");
        const chNames = (p.child_projects || []).map(function (c) { return c.project + " " + c.display_name; }).join(" ");
        const hay = [p.project, p.display_name, (p.aliases || []).join(" "), wsNames, chNames].join(" ").toLowerCase();
        return hay.indexOf(q) >= 0;
      });
    } else if (filter === "managed") {
      list = all.filter(function (p) { return (p.managed || pinnedSet.has(p.project)) && (p.lifecycle || "active") !== "ignored"; });
      if (!list.length) list = all.filter(function (p) { return p.has_rules || p.is_explicit; });
    } else if (filter === "organized") {
      list = all.filter(function (p) { return p.has_rules || p.is_explicit || pinnedSet.has(p.project); });
    } else if (filter === "all") {
      list = all.slice();
    } else {
      // focus: pinned + organized + explicit + top 18 active non-child projects
      const focusKeys = new Set();
      const chosen = [];
      all.forEach(function (p) {
        if (pinnedSet.has(p.project) || p.has_rules || p.is_explicit) {
          focusKeys.add(p.project);
          chosen.push(p);
        }
      });
      let extra = 0;
      for (let i = 0; i < all.length && extra < 18; i++) {
        const p = all[i];
        if (focusKeys.has(p.project)) continue;
        if (p.parent_project) continue;
        if (p.status === "archived" && String(p.project || "").indexOf("archive-") === 0) continue;
        focusKeys.add(p.project);
        chosen.push(p);
        extra++;
      }
      list = chosen;
    }

    const pinRank = function (pk) {
      const idx = (s.attrPinnedTargets || []).indexOf(pk);
      return idx >= 0 ? idx : 9999;
    };
    return list.slice().sort(function (a, b) {
      const pa = pinRank(a.project), pb = pinRank(b.project);
      if (pa !== pb) return pa - pb;
      const ra = a.has_rules || a.is_explicit ? 1 : 0;
      const rb = b.has_rules || b.is_explicit ? 1 : 0;
      if (ra !== rb) return rb - ra;
      return (b.block_count || 0) - (a.block_count || 0) || String(a.project).localeCompare(String(b.project));
    });
  }

  function getActiveTargetProject(rules, s) {
    const all = (rules && rules.all_projects) || [];
    return all.find(function (p) { return p.project === s.attrActiveTarget; }) ||
      (s.selectedProjectKey && s.histGrouping !== "workspace" ? all.find(function (p) { return p.project === s.selectedProjectKey; }) : null) ||
      all.find(function (p) { return p.has_rules; }) ||
      all[0] ||
      null;
  }

  function getFilteredScattered(s) {
    const scan = s.attrScanData;
    const items = (scan && Array.isArray(scan.items)) ? scan.items : [];
    const filter = s.attrScanFilter || "all";
    return items.filter(function (it) {
      if (filter === "high" && it.confidence !== "high") return false;
      if (filter === "generic_archive" && !it.is_scattered_origin) return false;
      return true;
    });
  }

  function renderLeftListInner(rules, s, canWrite) {
    const selSet = new Set(s.attrSelectedKeys || []);
    if (s.attrLeftTab === "scattered") {
      const targetObj = getActiveTargetProject(rules, s);
      const tgtKey = targetObj ? targetObj.project : "";
      const tgtName = targetObj ? (targetObj.display_name || targetObj.project) : "未选择项目";
      if (s.attrScanLoading && (!s.attrScanData || s.attrScanData.project !== tgtKey)) {
        return { count: 0, selectableKeys: [], html: `<div class="attr-empty">正在为「${esc(tgtName)}」扫描散落会话证据…</div>` };
      }
      const items = getFilteredScattered(s);
      if (!items.length) {
        return {
          count: 0,
          selectableKeys: [],
          html: `<div class="attr-empty">未扫描到符合条件的散落候选会话。<br/>你可以在上方输入补充特征词（如端口、仓库名、业务关键词）后点击「重新扫描」，或在右侧点击其他业务项目切换扫描目标。</div>`,
        };
      }
      const selectableKeys = items.map(function (it) { return it.block_id; });
      const html = '<div class="attr-source-list">' + items.map(function (it) {
        const checked = selSet.has(it.block_id);
        const dragAttr = canWrite ? 'draggable="true"' : 'draggable="false"';
        const confCls = it.confidence === "high" ? "attr-conf-high" : it.confidence === "medium" ? "attr-conf-medium" : "";
        const confText = it.confidence === "high" ? "高置信推荐" : it.confidence === "medium" ? "中置信" : "弱参考";
        const curLabel = (it.current_project_names && it.current_project_names.length) ? it.current_project_names.join(" · ") : "未归属";
        const evTags = (it.evidence || []).map(function (ev) {
          return `<span class="attr-ev-pill">${esc(ev)}</span>`;
        }).join("");
        return `<div class="attr-drag-card ${checked ? "is-selected" : ""}" ${dragAttr} data-drag-kind="block" data-drag-key="${esc(it.block_id)}" data-drag-label="${esc(it.title || it.block_id)}">
          <div class="attr-drag-left">
            <input type="checkbox" class="attr-left-chk" data-key="${esc(it.block_id)}" ${checked ? "checked" : ""} ${!canWrite ? "disabled" : ""} aria-label="勾选散落会话 ${esc(it.title)}" />
            <span class="attr-grip" aria-hidden="true">⋮⋮</span>
          </div>
          <div class="attr-drag-body">
            <div class="attr-drag-title-row">
              <span class="attr-drag-name" title="${esc(it.title)}">💬 ${esc(it.title || it.block_id)}</span>
              <span class="attr-drag-count">${esc(shortDate(it.observed_last_at) || "无日期")} · ${esc(it.turn_count || 0)}轮</span>
            </div>
            <div class="attr-drag-tags">
              <span class="attr-mini-badge ${confCls}">${confText}</span>
              <span class="attr-mini-badge">当前: ${esc(curLabel)}</span>
              ${it.origin_workspace_name ? `<span class="attr-mini-badge">目录: ${esc(it.origin_workspace_name)}</span>` : ""}
              ${evTags}
              ${canWrite && tgtKey ? `<button type="button" class="btn btn-primary btn-sm attr-scan-claim-btn" data-act="attr-claim-one" data-key="${esc(it.block_id)}" data-target="${esc(tgtKey)}">认领到「${esc(tgtName.slice(0, 12))}」</button>` : ""}
            </div>
            ${it.snippet ? `<p class="attr-scan-snippet">${esc(it.snippet)}</p>` : ""}
          </div>
        </div>`;
      }).join("") + "</div>";
      return { count: items.length, selectableKeys: selectableKeys, html: html };
    }

    if (s.attrLeftTab === "workspaces") {
      const items = getFilteredLeftWorkspaces(rules, s);
      if (!items.length) {
        return {
          count: 0,
          selectableKeys: [],
          html: '<div class="attr-empty">当前筛选条件下没有工作区目录。可切换上方筛选或清空搜索词。</div>',
        };
      }
      const selectableKeys = items.filter(function (w) { return !w.is_generic; }).map(function (w) { return w.workspace_key; });
      const html = '<div class="attr-source-list">' + items.map(function (w) {
        const locked = !!w.is_generic;
        const checked = !locked && selSet.has(w.workspace_key);
        const dragAttr = !locked && canWrite ? 'draggable="true"' : 'draggable="false"';
        const boundBadge = w.bound_project
          ? `<span class="attr-mini-badge is-bound">已绑 → ${esc(w.bound_project_display_name || w.bound_project)}${canWrite ? ` <button type="button" class="attr-mini-undo" data-act="attr-unbind-workspace" data-key="${esc(w.workspace_key)}">解绑</button>` : ""}</span>`
          : "";
        const lockBadge = locked
          ? `<span class="attr-mini-badge is-warn" title="公共杂项目录包含多个不相关项目的会话，禁止整目录绑定到单一业务项目">公共目录 · 禁止整目录绑定</span>`
          : "";
        return `<div class="attr-drag-card ${locked ? "is-locked" : ""} ${checked ? "is-selected" : ""}" ${dragAttr} data-drag-kind="workspace" data-drag-key="${esc(w.workspace_key)}" data-drag-path="${esc(w.workspace_path || "")}" data-drag-label="${esc(w.name || w.workspace_key)}">
          <div class="attr-drag-left">
            <input type="checkbox" class="attr-left-chk" data-key="${esc(w.workspace_key)}" ${checked ? "checked" : ""} ${locked || !canWrite ? "disabled" : ""} aria-label="勾选目录 ${esc(w.name)}" />
            <span class="attr-grip" aria-hidden="true">${locked ? "🔒" : "⋮⋮"}</span>
          </div>
          <div class="attr-drag-body">
            <div class="attr-drag-title-row">
              <span class="attr-drag-name" title="${esc(w.name)}">📁 ${esc(w.name || w.workspace_key)}</span>
              <span class="attr-drag-count">${esc(w.block_count || 0)} 会话</span>
            </div>
            <div class="attr-drag-sub">${esc(w.workspace_path || w.workspace_key)}</div>
            ${boundBadge || lockBadge ? `<div class="attr-drag-tags">${boundBadge}${lockBadge}</div>` : ""}
          </div>
        </div>`;
      }).join("") + "</div>";
      return { count: items.length, selectableKeys: selectableKeys, html: html };
    }

    const items = getFilteredLeftProjects(rules, s);
    if (!items.length) {
      return {
        count: 0,
        selectableKeys: [],
        html: '<div class="attr-empty">当前筛选条件下没有散落项目。可切换上方筛选或清空搜索词。</div>',
      };
    }
    const selectableKeys = items.map(function (p) { return p.project; });
    const html = '<div class="attr-source-list">' + items.map(function (p) {
      const checked = selSet.has(p.project);
      const dragAttr = canWrite ? 'draggable="true"' : 'draggable="false"';
      const titleText = p.display_name || p.project;
      const showKey = p.display_name && p.display_name !== p.project;
      const ruleTotal = (p.bound_workspaces || []).length + (p.aliases || []).length + (p.child_projects || []).length;
      const tags = [];
      if (p.parent_project) {
        tags.push(`<span class="attr-mini-badge is-child">子项目 → ${esc(p.parent_display_name || p.parent_project)}${canWrite ? ` <button type="button" class="attr-mini-undo" data-act="attr-unmerge-project" data-key="${esc(p.project)}">拆出</button>` : ""}</span>`);
      }
      if (ruleTotal > 0) {
        tags.push(`<span class="attr-mini-badge is-hub">已聚 ${ruleTotal} 项</span>`);
      }
      if (p.memory_count > 0) {
        tags.push(`<span class="attr-mini-badge">${p.memory_count} 记忆</span>`);
      }
      if (p.status === "archived" || String(p.project || "").indexOf("archive-") === 0) {
        tags.push('<span class="attr-mini-badge is-warn">归档主题</span>');
      }
      if ((p.origin_folders || []).length > 0) {
        const preview = p.origin_folders.slice(0, 3).join(" · ") + (p.origin_folders.length > 3 ? " …" : "");
        tags.push(`<span class="attr-mini-badge" title="${esc(p.origin_folders.join(" / "))}">目录: ${esc(preview)}</span>`);
      }
      return `<div class="attr-drag-card ${checked ? "is-selected" : ""}" ${dragAttr} data-drag-kind="project" data-drag-key="${esc(p.project)}" data-drag-label="${esc(titleText)}">
        <div class="attr-drag-left">
          <input type="checkbox" class="attr-left-chk" data-key="${esc(p.project)}" ${checked ? "checked" : ""} ${!canWrite ? "disabled" : ""} aria-label="勾选项目 ${esc(titleText)}" />
          <span class="attr-grip" aria-hidden="true">⋮⋮</span>
        </div>
        <div class="attr-drag-body">
          <div class="attr-drag-title-row">
            <span class="attr-drag-name" title="${esc(titleText)}">${esc(titleText)}</span>
            <span class="attr-drag-count">${esc(p.block_count || 0)} 会话</span>
          </div>
          ${showKey ? `<div class="attr-drag-sub">${esc(p.project)}</div>` : ""}
          ${tags.length ? `<div class="attr-drag-tags">${tags.join("")}</div>` : ""}
        </div>
      </div>`;
    }).join("") + "</div>";
    return { count: items.length, selectableKeys: selectableKeys, html: html };
  }

  function renderBatchBarInner(rules, s, canWrite) {
    if (!canWrite || !s.attrSelectedKeys || !s.attrSelectedKeys.length) return "";
    const count = s.attrSelectedKeys.length;
    const isWs = s.attrLeftTab === "workspaces";
    const isScat = s.attrLeftTab === "scattered";
    const targetObj = getActiveTargetProject(rules, s);
    const tgtKey = targetObj ? targetObj.project : "";
    const tgtName = targetObj ? (targetObj.display_name || targetObj.project) : "";
    const unitText = isWs ? "目录" : isScat ? "条散落会话" : "个项目";

    return `<div class="attr-batch-bar">
      <div class="attr-batch-info">
        <span>已勾选 ${count} ${unitText} — 直接拖动任意已选卡片即可批量归入</span>
        ${tgtKey ? `<span class="attr-batch-sub">或点右侧按钮快速归入当前选中目标：<strong>${esc(tgtName)}</strong></span>` : ""}
      </div>
      <div class="attr-batch-actions">
        ${tgtKey && isWs ? `<button type="button" class="btn btn-primary btn-sm" data-act="attr-batch-apply" data-mode="bind_workspace" data-target="${esc(tgtKey)}">批量绑定到此项目</button>` : ""}
        ${tgtKey && isScat ? `<button type="button" class="btn btn-primary btn-sm" data-act="attr-batch-apply" data-mode="assign_blocks" data-target="${esc(tgtKey)}">批量认领到此项目</button>` : ""}
        ${tgtKey && !isWs && !isScat ? `<button type="button" class="btn btn-primary btn-sm" data-act="attr-batch-apply" data-mode="alias" data-target="${esc(tgtKey)}">批量合并别名</button><button type="button" class="btn btn-sm" data-act="attr-batch-apply" data-mode="child" data-target="${esc(tgtKey)}">批量挂子项目</button>` : ""}
        <button type="button" class="btn btn-ghost btn-sm" data-act="attr-clear-sel">取消勾选</button>
      </div>
    </div>`;
  }

  function renderRightListInner(rules, s, canWrite) {
    const items = getFilteredRightTargets(rules, s);
    const activeTarget = s.attrActiveTarget || (items[0] && items[0].project) || "";
    const createBar = canWrite
      ? `<div class="attr-drop-create" data-drop-create="1">
          <span>✨ 将左侧目录或项目拖到这里，直接创建新业务项目并自动归入</span>
          <button type="button" class="btn btn-sm" data-act="attr-open-create">+ 新建业务项目</button>
        </div>`
      : "";

    if (!items.length) {
      return {
        count: 0,
        html: createBar + '<div class="attr-empty">未找到匹配的目标业务项目。可清空搜索词，或点上方「+ 新建业务项目」。</div>',
      };
    }

    const cards = items.map(function (p) {
      const titleText = p.display_name || p.project;
      const isActive = p.project === activeTarget;
      const bws = p.bound_workspaces || [];
      const aliases = p.aliases || [];
      const children = p.child_projects || [];
      const claimed = p.claimed_blocks || [];
      const dateSpan = p.first_at && p.last_at
        ? `${shortDate(p.first_at)} ~ ${shortDate(p.last_at)}`
        : (p.last_at ? shortDate(p.last_at) : "暂无会话");

      const wsChips = bws.length
        ? `<div class="attr-rule-group">
            <div class="attr-rule-label">已绑定目录 (${bws.length})</div>
            <div class="attr-chip-list">${bws.map(function (w) {
              return `<span class="attr-chip attr-chip-ws" ${canWrite ? 'draggable="true"' : ""} data-drag-kind="workspace" data-drag-key="${esc(w.workspace_key)}" data-drag-path="${esc(w.workspace_path || "")}" data-drag-label="${esc(w.name || w.workspace_key)}" data-from-chip="1" title="可拖动到其他业务项目重新绑定：${esc(w.workspace_path || w.workspace_key)}">
                <span class="attr-chip-text">📁 ${esc(w.name || w.workspace_key)}</span>
                ${w.workspace_path ? `<span class="attr-chip-sub">${esc(w.workspace_path)}</span>` : ""}
                ${canWrite ? `<button type="button" class="attr-chip-rm" data-act="attr-unbind-workspace" data-key="${esc(w.workspace_key)}" title="解除目录绑定" aria-label="解绑 ${esc(w.name)}">×</button>` : ""}
              </span>`;
            }).join("")}</div>
          </div>`
        : "";

      const aliasChips = aliases.length
        ? `<div class="attr-rule-group">
            <div class="attr-rule-label">同义别名合并 (${aliases.length})</div>
            <div class="attr-chip-list">${aliases.map(function (al) {
              return `<span class="attr-chip attr-chip-alias" title="已同义合并到 ${esc(titleText)}">
                <span class="attr-chip-text">🏷 ${esc(al)}</span>
                ${canWrite ? `<button type="button" class="attr-chip-rm" data-act="attr-unmerge-project" data-key="${esc(al)}" title="撤销合并" aria-label="撤销合并 ${esc(al)}">×</button>` : ""}
              </span>`;
            }).join("")}</div>
          </div>`
        : "";

      const childChips = children.length
        ? `<div class="attr-rule-group">
            <div class="attr-rule-label">下属子项目 (${children.length})</div>
            <div class="attr-chip-list">${children.map(function (c) {
              const cname = c.display_name && c.display_name !== c.project ? `${c.display_name} (${c.project})` : c.project;
              return `<span class="attr-chip attr-chip-child" ${canWrite ? 'draggable="true"' : ""} data-drag-kind="project" data-drag-key="${esc(c.project)}" data-drag-label="${esc(cname)}" data-from-chip="1" title="可拖动到其他项目改挂，或拖到本卡片「合并别名」槽位转为同义合并">
                <span class="attr-chip-text">🌿 ${esc(cname)} (${esc(c.block_count || 0)})</span>
                ${canWrite ? `<button type="button" class="attr-chip-rm" data-act="attr-unmerge-project" data-key="${esc(c.project)}" title="取消子项目挂载" aria-label="拆出子项目 ${esc(c.project)}">×</button>` : ""}
              </span>`;
            }).join("")}</div>
          </div>`
        : "";

      const claimedChips = claimed.length
        ? `<div class="attr-rule-group">
            <div class="attr-rule-label">已认领散落会话 (${claimed.length})</div>
            <div class="attr-chip-list">${claimed.map(function (cb) {
              const shortT = String(cb.title || cb.block_id).slice(0, 32);
              return `<span class="attr-chip attr-chip-block" title="${esc(cb.title || cb.block_id)} (${esc(cb.block_id)})">
                <span class="attr-chip-text">💬 ${esc(shortT)}</span>
                ${cb.observed_last_at ? `<span class="attr-chip-sub">${esc(shortDate(cb.observed_last_at))}</span>` : ""}
                ${canWrite ? `<button type="button" class="attr-chip-rm" data-act="attr-unassign-block" data-key="${esc(cb.block_id)}" title="撤销认领" aria-label="撤销认领 ${esc(shortT)}">×</button>` : ""}
              </span>`;
            }).join("")}</div>
          </div>`
        : "";

      const dropDock = canWrite
        ? `<div class="attr-drop-dock">
            <div class="attr-drop-idle">将左侧项目、工作区目录或散落会话拖放到此卡片</div>
            <div class="attr-drop-ws-slot" data-drop-zone="bind_workspace">📁 松手绑定目录到「${esc(titleText)}」</div>
            <div class="attr-drop-block-slot" data-drop-zone="assign_blocks">💬 松手认领散落会话到「${esc(titleText)}」</div>
            <div class="attr-drop-proj-slots">
              <div class="attr-drop-zone" data-drop-zone="alias">
                <strong>🏷 合并为同义别名</strong>
                <span>合入主项目，统一归档</span>
              </div>
              <div class="attr-drop-zone" data-drop-zone="child">
                <strong>🌿 挂载为子项目</strong>
                <span>保留独立卡片，支持展开</span>
              </div>
            </div>
            <div class="attr-drop-self-msg">不能把项目拖到自身</div>
          </div>`
        : "";

      return `<article class="attr-target-card ${isActive ? "is-active-target" : ""}" data-drop-target="${esc(p.project)}" data-act="attr-select-target" data-key="${esc(p.project)}">
        <div class="attr-target-head">
          <div class="attr-target-ident">
            <h3 class="attr-target-name">${esc(titleText)}</h3>
            <div class="attr-target-meta">
              <code>${esc(p.project)}</code>
              <span>${esc(dateSpan)}</span>
            </div>
          </div>
          <div class="attr-target-btns">
            ${canWrite ? `<button type="button" class="btn btn-ghost btn-sm" data-act="attr-scan-for-target" data-key="${esc(p.project)}" title="扫描可能属于该项目的散落会话">🔍 扫描</button>` : ""}
            ${canWrite ? `<button type="button" class="btn btn-ghost btn-sm" data-act="attr-open-rename" data-key="${esc(p.project)}" data-name="${esc(titleText)}">重命名</button>` : ""}
            <button type="button" class="btn btn-ghost btn-sm" data-act="attr-jump-browse" data-key="${esc(p.project)}">看会话 →</button>
          </div>
        </div>
        <div class="attr-target-kpis">
          <span class="attr-kpi-tag">${esc(p.block_count || 0)} 会话</span>
          ${p.memory_count > 0 ? `<span class="attr-kpi-tag">${esc(p.memory_count)} 演进记忆</span>` : ""}
          ${bws.length ? `<span class="attr-kpi-tag">${bws.length} 目录</span>` : ""}
          ${aliases.length ? `<span class="attr-kpi-tag">${aliases.length} 别名</span>` : ""}
          ${children.length ? `<span class="attr-kpi-tag">${children.length} 子项目</span>` : ""}
          ${claimed.length ? `<span class="attr-kpi-tag">${claimed.length} 认领会话</span>` : ""}
        </div>
        ${dropDock}
        ${wsChips}
        ${aliasChips}
        ${childChips}
        ${claimedChips}
      </article>`;
    }).join("");

    return {
      count: items.length,
      html: createBar + '<div class="attr-target-grid">' + cards + "</div>",
    };
  }

  E.renderAttributionWorkbench = function () {
    const s = ensureState();
    const canWrite = typeof E.canWrite === "function" ? E.canWrite() : true;
    const rules = s.histAttributionRules;

    if (!rules) {
      return `<section class="attr-wb">
        <div class="attr-wb-head">
          <div class="attr-wb-title-block">
            <div class="attr-wb-title-row"><h2>业务项目归属编排工作台</h2></div>
            <p class="attr-wb-tip">正在读取全部业务项目、工作区目录与已生效归属规则…</p>
          </div>
          <div class="attr-wb-actions">
            <button type="button" class="btn btn-sm" data-act="hist-subtab" data-sub="browse">← 返回会话浏览</button>
          </div>
        </div>
        <div class="panel" style="padding:28px;text-align:center;color:var(--ink-muted)">正在加载项目与工作区清单…</div>
      </section>`;
    }

    const allProjs = rules.all_projects || [];
    const allWs = rules.all_workspaces || [];
    const unboundWsCount = allWs.filter(function (w) { return !w.bound_project && !w.is_generic; }).length;
    const unconfirmedProjCount = allProjs.filter(function (p) { const lc = p.lifecycle || "active"; return !p.managed && !p.parent_project && lc !== "ignored" && lc !== "archived"; }).length;
    const ungroupedProjCount = allProjs.filter(function (p) { return !p.parent_project && (p.lifecycle || "active") !== "ignored"; }).length;
    const managedProjCount = allProjs.filter(function (p) { return p.managed && (p.lifecycle || "active") !== "ignored"; }).length;
    const organizedProjCount = allProjs.filter(function (p) { return p.has_rules || p.is_explicit; }).length;

    const leftRes = renderLeftListInner(rules, s, canWrite);
    const rightRes = renderRightListInner(rules, s, canWrite);
    const batchHtml = renderBatchBarInner(rules, s, canWrite);

    const isWsTab = s.attrLeftTab === "workspaces";
    const isScatTab = s.attrLeftTab === "scattered";
    const activeTargetObj = getActiveTargetProject(rules, s);
    const activeTargetKey = activeTargetObj ? activeTargetObj.project : "";
    const activeTargetName = activeTargetObj ? (activeTargetObj.display_name || activeTargetObj.project) : "未选择项目";
    const scanData = s.attrScanData;
    const scanItems = (scanData && Array.isArray(scanData.items)) ? scanData.items : [];
    const scanHighCount = scanData && Number.isInteger(scanData.high_count) ? scanData.high_count : 0;
    const scanScatOriginCount = scanItems.filter(function (x) { return !!x.is_scattered_origin; }).length;

    const leftFilters = isWsTab
      ? [
          ["unbound", "未绑定 (" + unboundWsCount + ")"],
          ["bound", "已绑定 (" + allWs.filter(function (w) { return !!w.bound_project; }).length + ")"],
          ["generic", "公共保护 (" + allWs.filter(function (w) { return !!w.is_generic; }).length + ")"],
          ["all", "全部 (" + allWs.length + ")"],
        ]
      : isScatTab
        ? [
            ["all", "全部候选 (" + scanItems.length + ")"],
            ["high", "高置信推荐 (" + scanHighCount + ")"],
            ["generic_archive", "仅归档/公共目录 (" + scanScatOriginCount + ")"],
          ]
        : [
            ["unconfirmed", "待整理历史 (" + unconfirmedProjCount + ")"],
            ["unassigned_parent", "未归入父项目 (" + ungroupedProjCount + ")"],
            ["all", "全部项目 (" + allProjs.length + ")"],
            ["children", "已挂子项目 (" + allProjs.filter(function (p) { return !!p.parent_project; }).length + ")"],
            ["archived", "归档与杂项"],
          ];

    const rightFilters = [
      ["managed", "正式项目 (" + managedProjCount + ")"],
      ["focus", "重点与已编排"],
      ["organized", "已编排 (" + organizedProjCount + ")"],
      ["all", "全部项目 (" + allProjs.length + ")"],
    ];

    const selSet = new Set(s.attrSelectedKeys || []);
    const allVisibleSelected = leftRes.selectableKeys.length > 0 && leftRes.selectableKeys.every(function (k) { return selSet.has(k); });

    const leftSearchRow = isScatTab
      ? `<div class="attr-scan-banner">
           <span>正在为 <strong>${esc(activeTargetName)}</strong> 扫描散落会话（点右侧任意卡片可切换目标）</span>
           ${scanData && scanData.fingerprints_used && scanData.fingerprints_used.length ? `<span class="muted" title="${esc(scanData.fingerprints_used.join("、"))}">特征词 ${scanData.fingerprints_used.length} 个</span>` : ""}
         </div>
         <div class="attr-search-row">
           <input type="search" id="attr-scan-q" class="attr-search-input" value="${esc(s.attrScanQuery || "")}" placeholder="补充特征词（如 8444、紫鸟、蓝鲸，空格/逗号分隔）…" aria-label="补充扫描特征词" />
           <button type="button" class="btn btn-primary btn-sm" data-act="attr-run-scan" ${s.attrScanLoading ? "disabled" : ""}>${s.attrScanLoading ? "扫描中…" : "🔍 重新扫描"}</button>
         </div>`
      : `<div class="attr-search-row">
           <input type="search" id="attr-left-q" class="attr-search-input" value="${esc(s.attrLeftQuery)}" placeholder="${isWsTab ? "搜索目录名或完整路径（如 Evolvmem、蓝鲸）…" : "搜索散落项目名、Key 或来源目录…"}" aria-label="筛选来源池" />
           <button type="button" class="btn btn-ghost btn-sm" data-act="attr-left-sort" title="切换排序方式">${s.attrLeftSort === "name" ? "按名称 ↑" : "按会话数 ↓"}</button>
         </div>`;

    return `<section class="attr-wb" aria-label="项目归属编排工作台">
      <div class="attr-wb-head">
        <div class="attr-wb-title-block">
          <div class="attr-wb-title-row">
            <h2>业务项目归属编排工作台</h2>
            <div class="attr-wb-stats">
              <span class="attr-stat-pill">业务项目 <strong>${allProjs.length}</strong></span>
              <span class="attr-stat-pill">未绑目录 <strong>${unboundWsCount}</strong> / ${allWs.length}</span>
              <span class="attr-stat-pill is-brand">已绑定目录 <strong>${(rules.workspace_bindings || []).length}</strong></span>
              <span class="attr-stat-pill is-brand">已合并/子项目 <strong>${(rules.merges || []).length}</strong></span>
              <span class="attr-stat-pill is-brand">已认领会话 <strong>${rules.block_overrides_count || 0}</strong></span>
            </div>
          </div>
          <p class="attr-wb-tip">从左侧直接把<strong>散落项目</strong>、<strong>工作区目录</strong>或<strong>扫描出的散落会话</strong>拖到右侧<strong>正式业务项目</strong>卡片上；合并/移动同步更新数据库归属表（支持在「项目管理 → 迁移审计」一键撤回），绝不改动磁盘 CAS 物理文件。</p>
        </div>
        <div class="attr-wb-actions">
          <button type="button" class="btn btn-sm" data-act="goto-tab" data-route="projects">← 项目管理</button>
          ${canWrite ? '<button type="button" class="btn btn-primary btn-sm" data-act="attr-open-create">+ 新建正式项目</button>' : ""}
          <button type="button" class="btn btn-sm" data-act="hist-subtab" data-sub="browse">返回会话浏览</button>
        </div>
      </div>

      <div class="attr-wb-grid">
        <div class="attr-pane attr-pane-left">
          <div class="attr-pane-head">
            <div class="attr-pane-head-row">
              <div class="attr-pane-title">
                <span>待整理来源池</span>
                <span id="attr-left-count" class="attr-pane-count">${leftRes.count} 项</span>
              </div>
              <div class="attr-seg" role="group" aria-label="来源池类型">
                <button type="button" class="attr-seg-btn ${!isWsTab && !isScatTab ? "active" : ""}" data-act="attr-left-tab" data-val="projects">散落项目 <span class="attr-seg-num">${allProjs.length}</span></button>
                <button type="button" class="attr-seg-btn ${isWsTab ? "active" : ""}" data-act="attr-left-tab" data-val="workspaces">工作区目录 <span class="attr-seg-num">${allWs.length}</span></button>
                <button type="button" class="attr-seg-btn ${isScatTab ? "active" : ""}" data-act="attr-left-tab" data-val="scattered">🔍 散落会话扫描</button>
              </div>
            </div>
            ${leftSearchRow}
            <div class="attr-filter-bar">
              <div class="attr-filter-pills">
                ${leftFilters.map(function (f) {
                  const activeVal = isScatTab ? (s.attrScanFilter || "all") : s.attrLeftFilter;
                  const actName = isScatTab ? "attr-scan-filter" : "attr-left-filter";
                  return `<button type="button" class="attr-pill ${activeVal === f[0] ? "active" : ""}" data-act="${actName}" data-val="${f[0]}">${esc(f[1])}</button>`;
                }).join("")}
              </div>
              ${canWrite && leftRes.selectableKeys.length ? `<button type="button" class="btn btn-ghost btn-sm" data-act="attr-toggle-all-visible">${allVisibleSelected ? "取消全选当前" : "全选当前 (" + leftRes.selectableKeys.length + ")"}</button>` : ""}
            </div>
          </div>
          <div id="attr-left-list" class="attr-pane-scroll">${leftRes.html}</div>
          <div id="attr-batch-bar-slot">${batchHtml}</div>
        </div>

        <div class="attr-pane attr-pane-right">
          <div class="attr-pane-head">
            <div class="attr-pane-head-row">
              <div class="attr-pane-title">
                <span>业务项目容器（拖放目标区）</span>
                <span id="attr-right-count" class="attr-pane-count">${rightRes.count} 个</span>
              </div>
              <div class="attr-drop-mode">
                <span>拖入项目默认：</span>
                <div class="attr-seg" role="group" aria-label="拖入项目默认模式">
                  <button type="button" class="attr-seg-btn ${s.attrDropMode !== "child" ? "active" : ""}" data-act="attr-drop-mode" data-val="alias">合并别名</button>
                  <button type="button" class="attr-seg-btn ${s.attrDropMode === "child" ? "active" : ""}" data-act="attr-drop-mode" data-val="child">挂子项目</button>
                </div>
              </div>
            </div>
            <div class="attr-search-row">
              <input type="search" id="attr-right-q" class="attr-search-input" value="${esc(s.attrRightQuery)}" placeholder="搜索任意目标业务项目（支持全部 ${allProjs.length} 个项目、别名、已绑目录）…" aria-label="筛选目标业务项目" />
            </div>
            <div class="attr-filter-bar">
              <div class="attr-filter-pills">
                ${rightFilters.map(function (f) {
                  return `<button type="button" class="attr-pill ${s.attrRightFilter === f[0] ? "active" : ""}" data-act="attr-right-filter" data-val="${f[0]}">${esc(f[1])}</button>`;
                }).join("")}
              </div>
              <span class="muted" style="font-size:11.6px">拖动项目时卡片内会同时亮起「合并别名」和「挂子项目」两个落点</span>
            </div>
          </div>
          <div id="attr-right-list" class="attr-pane-scroll">${rightRes.html}</div>
        </div>
      </div>
    </section>`;
  };

  E.refreshAttributionLeftPane = function () {
    const doc = root.document;
    if (!doc) return;
    const s = ensureState();
    const rules = s.histAttributionRules;
    if (!rules) return;
    const canWrite = typeof E.canWrite === "function" ? E.canWrite() : true;
    const res = renderLeftListInner(rules, s, canWrite);
    const listEl = doc.getElementById("attr-left-list");
    const cntEl = doc.getElementById("attr-left-count");
    const batchEl = doc.getElementById("attr-batch-bar-slot");
    if (listEl) listEl.innerHTML = res.html;
    if (cntEl) cntEl.textContent = res.count + " 项";
    if (batchEl) batchEl.innerHTML = renderBatchBarInner(rules, s, canWrite);
  };

  E.refreshAttributionRightPane = function () {
    const doc = root.document;
    if (!doc) return;
    const s = ensureState();
    const rules = s.histAttributionRules;
    if (!rules) return;
    const canWrite = typeof E.canWrite === "function" ? E.canWrite() : true;
    const res = renderRightListInner(rules, s, canWrite);
    const listEl = doc.getElementById("attr-right-list");
    const cntEl = doc.getElementById("attr-right-count");
    if (listEl) listEl.innerHTML = res.html;
    if (cntEl) cntEl.textContent = res.count + " 个";
  };

  E.openAttrCreateProjectModal = function (pendingDrop) {
    const s = ensureState();
    s.attrPendingDrop = pendingDrop || null;
    const hasDrop = !!(pendingDrop && pendingDrop.keys && pendingDrop.keys.length);
    const isWs = hasDrop && pendingDrop.kind === "workspace";
    const isBlk = hasDrop && pendingDrop.kind === "block";
    const dropUnit = isWs ? "工作区目录" : isBlk ? "条散落会话" : "散落项目";
    const dropBanner = hasDrop
      ? `<div class="banner banner-info">创建完成后，将自动把刚才拖入的 <strong>${pendingDrop.keys.length} ${dropUnit}</strong> 归入这个新业务项目。</div>`
      : "";
    const relField = hasDrop && !isWs && !isBlk
      ? `<label><div><strong>拖入项目的归集方式</strong></div><select id="attr-modal-rel" style="width:100%"><option value="alias" ${s.attrDropMode !== "child" ? "selected" : ""}>同义别名合并（统一并入主项目）</option><option value="child" ${s.attrDropMode === "child" ? "selected" : ""}>挂载为下属子项目（保留独立卡片）</option></select></label>`
      : "";
    E.openModal("新建业务项目", `
      ${dropBanner}
      <div class="attr-form-grid">
        <label><div><strong>项目唯一 Key（建议英文/下划线）</strong></div><input type="text" id="attr-modal-key" placeholder="如：erp_sync 或 bluewhale_hub" autocomplete="off" /></label>
        <label><div><strong>展示名称（中文更直观）</strong></div><input type="text" id="attr-modal-name" placeholder="如：ERP 同步平台" autocomplete="off" /></label>
      </div>
      ${relField}
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:10px">
        <button type="button" class="btn btn-ghost btn-sm" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-primary btn-sm" data-act="attr-submit-create">${hasDrop ? "创建并归入拖入项" : "创建业务项目"}</button>
      </div>
    `);
  };

  E.openAttrRenameProjectModal = function (projectKey, currentName) {
    E.openModal("修改项目显示名称", `
      <p class="muted" style="margin:0 0 8px">项目 Key：<code class="mono">${esc(projectKey)}</code>（只修改界面显示名称，不影响底层历史数据与 Key 引用）</p>
      <label><div><strong>新显示名称</strong></div><input type="text" id="attr-modal-rename-val" value="${esc(currentName || projectKey)}" maxlength="128" style="width:100%" autocomplete="off" /></label>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:10px">
        <button type="button" class="btn btn-ghost btn-sm" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-primary btn-sm" data-act="attr-submit-rename" data-key="${esc(projectKey)}">保存名称</button>
      </div>
    `);
  };

  E.openAttributionWorkbench = function (opts) {
    const s = ensureState();
    const o = opts || {};
    s.route = "history";
    s.histSubtab = "attribution";
    if (o.leftTab === "workspaces" || o.leftTab === "projects" || o.leftTab === "scattered") {
      s.attrLeftTab = o.leftTab;
      if (o.leftTab === "workspaces") s.attrLeftFilter = o.leftFilter || "unbound";
      else if (o.leftTab === "projects") s.attrLeftFilter = o.leftFilter || "unassigned_parent";
      else s.attrScanFilter = o.leftFilter || "all";
      s.attrSelectedKeys = [];
    }
    if (o.presetWorkspaceKey) {
      s.attrLeftTab = "workspaces";
      s.attrLeftFilter = "all";
      s.attrSelectedKeys = [o.presetWorkspaceKey];
    }
    if (o.targetProject) {
      E.pinAttrTarget(o.targetProject);
    } else if (s.histGrouping !== "workspace" && s.selectedProjectKey) {
      E.pinAttrTarget(s.selectedProjectKey);
    }
    if (typeof E.closeDrawer === "function") E.closeDrawer();
    if (s.apiMode === "live" && E.api && typeof E.api.loadAttributionRules === "function") {
      E.api.loadAttributionRules().then(function () {
        if (s.attrLeftTab === "scattered" && typeof E.api.loadScatteredSuggestions === "function") {
          const tgt = s.attrActiveTarget || s.selectedProjectKey || (s.histAttributionRules?.all_projects?.[0]?.project) || "";
          if (tgt) {
            E.api.loadScatteredSuggestions(tgt, s.attrScanQuery || "").then(function () { E.renderAll(); });
            return;
          }
        }
        E.renderAll();
      });
    }
    E.renderAll();
  };

  E.getVisibleSelectableLeftKeys = function () {
    const s = ensureState();
    const rules = s.histAttributionRules;
    if (!rules) return [];
    if (s.attrLeftTab === "scattered") {
      return getFilteredScattered(s).map(function (it) { return it.block_id; });
    }
    if (s.attrLeftTab === "workspaces") {
      return getFilteredLeftWorkspaces(rules, s).filter(function (w) { return !w.is_generic; }).map(function (w) { return w.workspace_key; });
    }
    return getFilteredLeftProjects(rules, s).map(function (p) { return p.project; });
  };

  E.executeAttrDrop = async function (kind, keys, paths, targetProject, relation) {
    const s = ensureState();
    if (!keys || !keys.length || !targetProject) return null;
    E.pinAttrTarget(targetProject);
    const rules = s.histAttributionRules;
    const tgtObj = ((rules && rules.all_projects) || []).find(function (p) { return p.project === targetProject; });
    const tgtLabel = tgtObj ? (tgtObj.display_name || tgtObj.project) : targetProject;

    if (kind === "block") {
      const msg = keys.length > 1
        ? `已认领 ${keys.length} 条散落会话到「${tgtLabel}」`
        : `已认领该散落会话到「${tgtLabel}」`;
      const res = await E.api.mutateHistoryAttribution(
        "assign_blocks",
        { block_ids: keys, target_project: targetProject, reason: "workbench_claim" },
        msg
      );
      if (res) {
        const done = new Set(keys);
        s.attrSelectedKeys = (s.attrSelectedKeys || []).filter(function (k) { return !done.has(k); });
        if (s.attrLeftTab === "scattered" && E.api && typeof E.api.loadScatteredSuggestions === "function") {
          const scanTgt = s.attrActiveTarget || targetProject;
          E.api.loadScatteredSuggestions(scanTgt, s.attrScanQuery || "").then(function () { E.renderAll(); });
        }
      }
      return res;
    }

    if (kind === "workspace") {
      const msg = keys.length > 1
        ? `已将 ${keys.length} 个目录绑定到「${tgtLabel}」`
        : `目录已绑定到「${tgtLabel}」`;
      const res = await E.api.mutateHistoryAttribution(
        "batch_bind_workspaces",
        { workspace_keys: keys, workspace_paths: paths || {}, target_project: targetProject, source: "dnd_workbench" },
        msg
      );
      if (res) {
        const done = new Set(keys);
        s.attrSelectedKeys = (s.attrSelectedKeys || []).filter(function (k) { return !done.has(k); });
      }
      return res;
    }

    const filtered = keys.filter(function (k) { return k.toLowerCase() !== targetProject.toLowerCase(); });
    if (!filtered.length) {
      E.toast("不能把项目拖到自身", "warn");
      return null;
    }
    const rel = relation === "child" ? "child" : "alias";
    const relText = rel === "child" ? "挂载为子项目" : "合并为同义别名";
    const msg = filtered.length > 1
      ? `已将 ${filtered.length} 个项目${relText} → 「${tgtLabel}」`
      : `已将 ${filtered[0]} ${relText} → 「${tgtLabel}」`;
    const res = await E.api.mutateHistoryAttribution(
      "batch_merge_projects",
      { source_projects: filtered, target_project: targetProject, relation: rel },
      msg
    );
    if (res) {
      const done = new Set(filtered);
      s.attrSelectedKeys = (s.attrSelectedKeys || []).filter(function (k) { return !done.has(k); });
    }
    return res;
  };

  // Delegated HTML5 Drag-and-Drop controller (bound once)
  let dndBound = false;
  let activeDrag = null;
  let ghostNode = null;

  function clearDragVisuals(doc) {
    if (!doc) return;
    if (doc.body) doc.body.removeAttribute("data-attr-drag-kind");
    doc.querySelectorAll(".is-dragging, .is-card-over, .is-zone-over, .is-create-over, .is-self-target").forEach(function (el) {
      el.classList.remove("is-dragging", "is-card-over", "is-zone-over", "is-create-over", "is-self-target");
    });
    if (ghostNode && ghostNode.parentNode) ghostNode.parentNode.removeChild(ghostNode);
    ghostNode = null;
  }

  E.bindAttributionWorkbenchDnD = function () {
    const doc = root.document;
    if (!doc || dndBound) return;
    dndBound = true;

    doc.addEventListener("dragstart", function (ev) {
      const el = ev.target && ev.target.closest ? ev.target.closest('[draggable="true"][data-drag-kind][data-drag-key]') : null;
      if (!el) return;
      if (typeof E.canWrite === "function" && !E.canWrite()) {
        ev.preventDefault();
        return;
      }
      const s = ensureState();
      const kind = el.getAttribute("data-drag-kind");
      const key = el.getAttribute("data-drag-key");
      const path = el.getAttribute("data-drag-path") || "";
      const label = el.getAttribute("data-drag-label") || key;
      const fromChip = el.getAttribute("data-from-chip") === "1";

      let keys = [key];
      const paths = {};
      if (path) paths[key] = path;

      const expectedTab = kind === "workspace" ? "workspaces" : kind === "block" ? "scattered" : "projects";
      if (!fromChip && s.attrLeftTab === expectedTab) {
        const sel = s.attrSelectedKeys || [];
        if (sel.length > 1 && sel.indexOf(key) >= 0) {
          keys = sel.slice();
          if (kind === "workspace") {
            const wsList = (s.histAttributionRules && s.histAttributionRules.all_workspaces) || [];
            const byKey = {};
            wsList.forEach(function (w) { byKey[w.workspace_key] = w.workspace_path || ""; });
            keys.forEach(function (wk) { if (byKey[wk]) paths[wk] = byKey[wk]; });
          }
        }
      }

      activeDrag = { kind: kind, keys: keys, paths: paths, fromChip: fromChip };
      el.classList.add("is-dragging");

      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = "move";
        try {
          ev.dataTransfer.setData("text/plain", JSON.stringify({ kind: kind, keys: keys }));
        } catch (_) {}
        if (typeof doc.createElement === "function" && doc.body) {
          ghostNode = doc.createElement("div");
          ghostNode.className = "attr-drag-ghost";
          const kindWord = kind === "workspace" ? "个目录" : kind === "block" ? "条散落会话" : "个项目";
          const iconWord = kind === "workspace" ? "📁" : kind === "block" ? "💬" : "📦";
          ghostNode.textContent = keys.length > 1
            ? `正在拖动 ${keys.length} ${kindWord}`
            : `${iconWord} ${String(label).slice(0, 28)}`;
          doc.body.appendChild(ghostNode);
          try { ev.dataTransfer.setDragImage(ghostNode, 20, 18); } catch (_) {}
        }
      }

      if (doc.body) doc.body.setAttribute("data-attr-drag-kind", kind);
      if (kind === "project" && keys.length === 1) {
        const onlyKey = keys[0].toLowerCase();
        doc.querySelectorAll(".attr-target-card[data-drop-target]").forEach(function (card) {
          if (String(card.getAttribute("data-drop-target") || "").toLowerCase() === onlyKey) {
            card.classList.add("is-self-target");
          }
        });
      }
    });

    doc.addEventListener("dragover", function (ev) {
      if (!activeDrag) return;
      const createBox = ev.target && ev.target.closest ? ev.target.closest("[data-drop-create]") : null;
      const card = ev.target && ev.target.closest ? ev.target.closest(".attr-target-card[data-drop-target]") : null;
      const zone = ev.target && ev.target.closest ? ev.target.closest("[data-drop-zone]") : null;

      doc.querySelectorAll(".is-card-over, .is-zone-over, .is-create-over").forEach(function (n) {
        if (n !== card && n !== zone && n !== createBox) {
          n.classList.remove("is-card-over", "is-zone-over", "is-create-over");
        }
      });

      if (createBox) {
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
        createBox.classList.add("is-create-over");
        return;
      }

      if (card) {
        if (card.classList.contains("is-self-target")) {
          if (ev.dataTransfer) ev.dataTransfer.dropEffect = "none";
          return;
        }
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
        card.classList.add("is-card-over");
        if (zone) zone.classList.add("is-zone-over");
      }
    });

    doc.addEventListener("drop", function (ev) {
      if (!activeDrag) return;
      const drag = activeDrag;
      const createBox = ev.target && ev.target.closest ? ev.target.closest("[data-drop-create]") : null;
      const card = ev.target && ev.target.closest ? ev.target.closest(".attr-target-card[data-drop-target]") : null;
      const zone = ev.target && ev.target.closest ? ev.target.closest("[data-drop-zone]") : null;

      activeDrag = null;
      clearDragVisuals(doc);

      if (createBox) {
        ev.preventDefault();
        E.openAttrCreateProjectModal({ kind: drag.kind, keys: drag.keys, paths: drag.paths });
        return;
      }

      if (!card) return;
      ev.preventDefault();
      const targetKey = card.getAttribute("data-drop-target") || "";
      if (!targetKey) return;
      const zoneType = zone ? zone.getAttribute("data-drop-zone") : "";
      const s = ensureState();
      const rel = (zoneType === "alias" || zoneType === "child") ? zoneType : (s.attrDropMode || "alias");
      E.executeAttrDrop(drag.kind, drag.keys, drag.paths, targetKey, rel);
    });

    doc.addEventListener("dragend", function () {
      activeDrag = null;
      clearDragVisuals(doc);
    });
  };
})(typeof window !== "undefined" ? window : globalThis);
