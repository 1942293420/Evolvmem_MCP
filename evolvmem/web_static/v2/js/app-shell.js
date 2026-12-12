/* EvolvMem Web Console v2 — Top Navigation Shell, Zero-Jitter Scoped Renderer, Event Dispatcher & Overlays */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = E.esc;
  function currentResponse() { const ticket = E.session ? E.session.capture() : null; return function () { return !ticket || (E.session && E.session.isCurrent(ticket)); }; }

  function formatRemain(sec) {
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    return h + "h " + (m < 10 ? "0" : "") + m + "m";
  }

  const overlayLaunchers = {};
  const focusable = 'button, a[href], input:not([type="hidden"]), select, textarea, summary, [tabindex], [contenteditable="true"]';
  const backdrop = function (kind) { return root.document?.getElementById(kind + "-backdrop"); };
  const overlayOpen = function (kind) { return !!backdrop(kind)?.classList.contains("open"); };
  const topOverlay = function () { return overlayOpen("modal") ? "modal" : overlayOpen("drawer") ? "drawer" : null; };

  function rememberFocus(element) {
    if (!element) return null;
    const keys = Object.entries(element.dataset || {});
    return { element: element, id: element.id, keys: keys, tag: element.tagName, start: element.selectionStart, end: element.selectionEnd };
  }

  function canFocus(element) {
    return !!(element?.isConnected && !element.disabled && !element.closest?.("[inert], [hidden]") && element.getClientRects?.().length);
  }

  function restoreFocus(target, fallback) {
    const doc = root.document;
    let node = target?.element;
    if (!canFocus(node) && target?.id) node = doc.getElementById(target.id);
    if (!canFocus(node) && target?.keys.length) {
      node = Array.from(doc.querySelectorAll("[data-act], [data-uid]")).find(function (candidate) {
        return canFocus(candidate) && candidate.tagName === target.tag &&
          target.keys.every(function (pair) { return candidate.dataset[pair[0]] === pair[1]; });
      });
    }
    if (!canFocus(node)) node = target?.element.closest?.("details")?.querySelector("summary");
    if (!canFocus(node)) node = fallback;
    if (!canFocus(node) || doc.activeElement === node) return;
    node.focus({ preventScroll: true });
    if (typeof target?.start === "number" && node === doc.getElementById(target.id) && node.setSelectionRange) {
      node.setSelectionRange(target.start, target.end);
    }
  }

  function dialogFocusables(kind) {
    const dialog = backdrop(kind)?.querySelector?.('[role="dialog"]');
    const items = Array.from(dialog?.querySelectorAll(focusable) || []).filter(function (el) { return el.tabIndex !== -1 && canFocus(el); });
    return { dialog: dialog, items: items };
  }

  function syncOverlay() {
    const doc = root.document;
    const kind = topOverlay(), active = !!kind;
    for (const element of [doc.querySelector?.(".topbar"), doc.getElementById("workspace-main")]) {
      if (element) element.inert = active;
    }
    const drawer = backdrop("drawer");
    if (drawer) drawer.inert = kind === "modal";
    doc.documentElement?.classList?.toggle("overlay-open", active);
  }

  function activateOverlay(kind) {
    const panel = backdrop(kind);
    if (!panel) return;
    if (!overlayOpen(kind)) overlayLaunchers[kind] = rememberFocus(root.document.activeElement);
    panel.classList.remove("overlay-releasing");
    panel.classList.add("open");
    syncOverlay();
    if (topOverlay() !== kind) return;
    const found = dialogFocusables(kind);
    const preferred = found.dialog?.querySelector?.("#cmd-search-input, #new-exp-cat, #rescue-cat");
    (canFocus(preferred) ? preferred : (found.items[0] || found.dialog))?.focus({ preventScroll: true });
  }

  function dismissOverlay(kind) {
    if (!overlayOpen(kind)) return;
    const wasTop = topOverlay() === kind;
    const panel = backdrop(kind);
    panel.classList.remove("open");
    if (wasTop && root.matchMedia && !root.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      panel.classList.add("overlay-releasing");
    }
    const target = overlayLaunchers[kind];
    delete overlayLaunchers[kind];
    syncOverlay();
    if (wasTop) {
      const remaining = topOverlay();
      const found = remaining ? dialogFocusables(remaining) : { items: [] };
      restoreFocus(target, found.items[0] || found.dialog || root.document.getElementById("workspace-main"));
    }
  }

  let recallStageSearchTimer = null;
  E.cancelRecallStageSearch = function () {
    clearTimeout(recallStageSearchTimer);
    recallStageSearchTimer = null;
  };
  function clearRecallStage() {
    E.cancelRecallStageSearch();
    E.state.recallStageDrawer = null;
  }

  // The shared data reset lives in state-and-data.js. Clear the shell's search
  // timer as well, including when a caller resets live data directly.
  const clearLiveData = E.clearLiveData;
  if (typeof clearLiveData === "function") {
    E.clearLiveData = function () {
      clearRecallStage();
      if (E.state.selectedRecallChainId != null) E.closeModal();
      return clearLiveData();
    };
  }

  E.resetOverlays = function () {
    clearRecallStage();
    E.state.selectedRecallChainId = E.state.recallChainDetail = null;
    E.state.recallChainLoading = false;
    E.pendingHistoryDelete = null;
    E.drawerEpoch = (E.drawerEpoch || 0) + 1;
    E.modalEpoch = (E.modalEpoch || 0) + 1;
    if (!root.document) return;
    for (const kind of ["modal", "drawer"]) {
      backdrop(kind)?.classList.remove("open");
      backdrop(kind)?.classList.remove("overlay-releasing");
      delete overlayLaunchers[kind];
    }
    syncOverlay();
  };

  E.openDrawer = function (title, html, subLabel) {
    E.drawerEpoch = (E.drawerEpoch || 0) + 1;
    if (typeof root.document === "undefined") return;
    const subEl = root.document.getElementById("drawer-sub");
    if (subEl) subEl.textContent = subLabel || "三级溯源 · 技术明细";
    root.document.getElementById("drawer-title").textContent = title;
    root.document.getElementById("drawer-body").innerHTML = html;
    activateOverlay("drawer");
  };

  E.closeDrawer = function () {
    E.drawerEpoch = (E.drawerEpoch || 0) + 1;
    if (root.location?.search && root.history?.replaceState) {
      const url = new URL(root.location.href);
      if (url.searchParams.has("rule")) {
        url.searchParams.delete("rule");
        root.history.replaceState(root.history.state, "", url.pathname + url.search + url.hash);
      }
    }
    if (E.searchableSelect) E.searchableSelect.close();
    if (typeof root.document === "undefined") return;
    dismissOverlay("drawer");
  };

  E.openModal = function (title, html) {
    E.modalEpoch = (E.modalEpoch || 0) + 1;
    E.state.selectedRecallChainId = E.state.recallChainDetail = null;
    E.state.recallChainLoading = false;
    if (typeof root.document === "undefined") return;
    root.document.getElementById("modal-title").textContent = title;
    root.document.getElementById("modal-body").innerHTML = html;
    activateOverlay("modal");
  };

  E.closeModal = function () {
    E.modalEpoch = (E.modalEpoch || 0) + 1;
    E.state.selectedRecallChainId = E.state.recallChainDetail = null;
    E.state.recallChainLoading = false;
    E.pendingHistoryDelete = null;
    if (E.searchableSelect) E.searchableSelect.close();
    if (E.session && E.captureExperienceEditorDraft && E.captureExperienceEditorDraft()?.unknown) E.session.save();
    if (typeof root.document === "undefined") return;
    dismissOverlay("modal");
  };

  E.renderTopNav = function () {
    const s = E.state;
    const activeTab = s.route === "principles" ? "overview" : s.route === "pipelines" ? "experiences" : s.route === "delivery" ? "evolution" : s.route;
    const pendingTotal = s.proposals.filter(function (p) { return p.status === "pending"; }).length;
    const activeExps = s.experiences.filter(function (x) { return x.status === "active"; }).length;
    const draftSkills = s.skills.filter(function (k) { return k.lifecycle === "draft"; }).length;

    return E.NAV_TABS.map(function (t) {
      const dimmed = (s.stageFilter === "1-5" && t.plan) || (s.stageFilter === "6-7" && !t.plan);
      let badge = "";
      if (t.id === "review-inbox") badge = `<span class="nav-count ${pendingTotal ? "warn" : ""}">${pendingTotal}</span>`;
      else if (t.id === "experiences") badge = `<span class="nav-count">${activeExps}</span>`;
      else if (t.id === "skills") badge = `<span class="nav-count">${draftSkills} 草</span>`;
      if (E.isProduction()) {
        const m = s.liveMetrics;
        const pSum = m && m.pending_live != null && m.pending_backfill != null ? m.pending_live + m.pending_backfill : null;
        const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
        if (t.id === "review-inbox") badge = '<span class="nav-count' + (pSum ? " warn" : "") + '">' + (pSum != null ? pSum : "—") + "</span>";
        else if (t.id === "experiences") badge = '<span class="nav-count">' + (m && !m.experience_restricted && m.active_notes != null ? m.active_notes : "—") + "</span>";
        else if (t.id === "skills") {
          const skCnt = foreign
            ? (s.liveEvolution && Array.isArray(s.liveEvolution.habit_and_skill_candidates) ? s.liveEvolution.habit_and_skill_candidates.length : "—")
            : (s.liveEvolution ? s.skills.length : "—");
          badge = '<span class="nav-count">' + skCnt + "</span>";
        }
        else if (t.id === "projects" && s.histAttributionRules) {
          const mgd = (s.histAttributionRules.all_projects || []).filter(function (p) { return p.managed && (p.lifecycle || "active") !== "archived" && (p.lifecycle || "active") !== "ignored"; }).length;
          badge = '<span class="nav-count">' + mgd + "</span>";
        }
        else if (t.id === "control" && Number(s.pendingRegCount || 0) > 0) {
          badge = '<span class="nav-count warn">' + Number(s.pendingRegCount) + "</span>";
        }
      }
      return `<button type="button" class="nav-tab ${activeTab === t.id ? "active" : ""} ${dimmed ? "dimmed" : ""}" data-act="goto-tab" data-route="${t.id}"${activeTab === t.id ? ' aria-current="page"' : ""}>
        ${t.icon}<span>${esc(t.label)}</span>${badge}
      </button>`;
    }).join("");
  };

  E.renderMain = function () {
    const s = E.state;
    if (E.session && (!E.session.isReady() || !E.session.dataReady)) return E.session.panel();
    if (E.isProduction() && s.simMode !== "sso_login") {
      if (s.apiMode === "loading") return '<section class="panel" role="status"><h1>正在连接 EvolvMem</h1><p>正在读取当前账号和页面数据。</p></section>';
      if (s.apiError || s.apiMode === "error") return '<section class="panel" role="alert"><h1>页面数据加载失败</h1><p class="secondary">' + esc(s.apiError || "暂时无法连接服务，请重试。") + '</p><button type="button" class="btn btn-primary" data-act="retry-api">重新加载</button></section>';
      if (s.pageLoading) return '<section class="panel" role="status"><h1>正在读取当前库</h1><p>读取完成后显示所选库的数据。</p></section>';
    }
    if (s.simMode === "pg_503") {
      return `<div class="panel" style="max-width:680px;margin:48px auto;border-color:var(--danger)">
        <span class="badge badge-danger mono" style="align-self:flex-start">HTTP 503 · pg_control_unavailable</span>
        <h1 style="margin:0;font-size:22px">PostgreSQL 权威库暂不可用（Fail-Closed 安全阻断）</h1>
        <p class="secondary">严格遵守主库单权威红线：当 PG 主集群不可达且重试耗尽时，服务端明确阻断并返回 503，<b>绝不静默降级或写入已封存的 0400 旧 SQLite</b>。</p>
        <div><button type="button" class="btn btn-primary" data-act="set-sim" data-mode="normal">恢复正常连通状态</button></div>
      </div>`;
    }
    if (s.simMode === "sso_login") {
      return `<div class="panel" style="max-width:460px;margin:48px auto">
        <span class="badge badge-ok mono" style="align-self:flex-start">FEISHU OAUTH // 8h NON-SLIDING</span>
        <h1 style="margin:0;font-size:22px">登录 EvolvMem 记忆工作台</h1>
        <p class="secondary">仅允许控制库已登记的启用账户通过飞书身份鉴权；新建网页会话固定有效期 8 小时，停用账户同事务吊销全量凭证。</p>
        <div style="display:flex;gap:10px;flex-wrap:wrap">
          ${s.apiMode === "live"
            ? `<a class="btn btn-primary" href="/auth/login">飞书登录</a>`
            : `<button type="button" class="btn btn-primary" data-act="set-sim" data-mode="normal">授权登录 (个人主库管理员)</button>`}
          ${E.isProduction() ? "" : '<button type="button" class="btn" data-act="set-sim" data-mode="normal">返回控制台</button>'}
        </div>
      </div>`;
    }
    const viewKey = s.route === "pipelines" ? "pipelines" : s.route === "delivery" ? "evolution" : s.route;
    if (s.route === "delivery" && s.evoSubtab !== "handbook") s.evoSubtab = "handbook";
    if (s.route === "pipelines") s.expSubtab = "pipelines";
    let scopeBar = "";
    if (typeof E.isForeignLibrary === "function" && E.isForeignLibrary() && s.apiMode === "live") {
      const curLib = E.currentLibrary && E.currentLibrary();
      const permLabel = curLib
        ? (curLib.can_read_experience && curLib.can_read_history ? "只读 · 经验+历史"
          : (curLib.can_read_history ? "只读 · 仅历史" : (curLib.can_read_experience ? "只读 · 仅经验" : "授权只读")))
        : "授权只读";
      scopeBar = `<div class="foreign-lib-bar" role="status">
        <div class="foreign-lib-meta">
          <span class="badge badge-warn">${esc(permLabel)}</span>
          <span class="foreign-lib-owner"><strong>${esc(E.currentLibraryLabel())}</strong> 的记忆库 <code class="mono">${esc(s.libraryCtx)}</code></span>
        </div>
        <button type="button" class="btn btn-sm" data-act="switch-lib-self">← 返回我的主库</button>
      </div>`;
    }
    const fn = E.views[viewKey] || E.views.overview;
    return (E.isProduction() ? "" : '<div class="banner banner-warn" role="status">离线演示：以下为示例数据，操作不会写入正式系统。</div>') + scopeBar + fn();
  };

  const jumpDescriptions = {
    overview: "查看知识库统计与系统流程",
    "review-inbox": "审阅本人库的新会话与旧会话候选",
    experiences: "按分类、来源与关键词查找经验",
    "recall-analytics": "核对经验的送达、采纳、实际效果与当轮对话",
    history: "按业务项目或文件夹检索、分页阅读原文",
    attribution: "全屏拖拽工作台：将散落项目与工作目录归入统一业务项目",
    evolution: "查看进化能力、自动晋升与采用记录",
    skills: "浏览有权限访问的 Skill 目录",
    control: "查看成员、授权与当前配置",
    pipelines: "查看可读的流水线记录与调用汇总",
    delivery: "预览项目手册与发布记录"
  };

  function commandResults(value) {
    const query = String(value || "").trim().toLowerCase();
    const routes = E.NAV_TABS.map(function (tab) { return [tab.id, tab.label]; });
    if (E.canWrite()) routes.push(["pipelines", "提取流水线"]);
    routes.push(["attribution", "项目归属编排"]);
    routes.push(["delivery", "常驻手册"]);
    const hits = routes.filter(function (pair) { return (pair[1] + jumpDescriptions[pair[0]]).toLowerCase().includes(query); });
    const notes = query ? E.state.experiences.filter(function (note) {
      return note.status !== "retired" && [note.problem, note.solution, note.reusable, note.id].join(" ").toLowerCase().includes(query);
    }).slice(0, 4) : [];
    return `<p class="muted" role="status">${hits.length} 个页面${notes.length ? ` · ${notes.length} 条已加载经验` : ""}</p>` +
      hits.map(function (pair) { return `<button type="button" class="stage-flow-row" data-act="cmd-jump" data-route="${pair[0]}"><span><strong>${esc(pair[1])}</strong><br><span class="muted">${esc(jumpDescriptions[pair[0]])}</span></span></button>`; }).join("") +
      notes.map(function (note) { return `<button type="button" class="stage-flow-row" data-act="cmd-jump" data-route="experiences" data-expid="${esc(note.id)}"><span><span class="badge">${esc(note.category)}</span> ${esc(note.problem)}</span></button>`; }).join("") +
      (!hits.length && !notes.length ? '<p class="muted">没有匹配的页面或已加载经验。</p>' : "");
  }

  E.openCmdPalette = function () {
    const doc = root.document;
    if (!doc || (E.session && (!E.session.isReady() || !E.session.dataReady))) return;
    if (overlayOpen("modal")) {
      doc.getElementById("cmd-search-input")?.focus({ preventScroll: true });
      return;
    }
    E.openModal("快速跳转", `
      <label for="cmd-search-input">查找页面或已加载的经验</label>
      <input type="search" id="cmd-search-input" placeholder="输入页面名称或经验关键词…" aria-describedby="cmd-search-scope" />
      <p class="muted" id="cmd-search-scope">完整检索请到经验库或历史会话。</p>
      <div id="cmd-search-results" class="drawer-body">${commandResults("")}</div>`);
  };

  E.openNewExpModal = function () {
    if (E.state.apiMode === "live" && E.openExperienceEditor) return E.openExperienceEditor();
    const reqId = "req-" + Date.now().toString(36);
    const projOptions = typeof E.collectKnownProjects === "function"
      ? E.collectKnownProjects({ includeGlobalOption: true, globalLabel: "（全局通用 — 不限项目）" })
      : [{ value: "", label: "（全局通用 — 不限项目）" }];
    const projControl = E.searchableSelect && typeof E.searchableSelect.renderCombobox === "function"
      ? E.searchableSelect.renderCombobox({
          id: "exp-edit-project",
          value: "",
          options: projOptions,
          maxLength: 200,
          placeholder: "输入搜索已有项目，或留空表示全局通用…",
          ariaLabel: "适用项目（可选，支持搜索）",
        })
      : `<input type="text" id="exp-edit-project" maxlength="200" style="width:100%" placeholder="留空表示全局通用" />`;
    E.openModal("新增结构化经验", `
      <div class="banner banner-info">受主库唯一写入口与 request_id 幂等保护，确保同内容重放不会重复写库。</div>
      <label><div><strong>适用项目（可选，留空表示全局通用，支持搜索）</strong></div>${projControl}</label>
      <div class="grid-2">
        <label><div><strong>经验分类</strong></div><select id="new-exp-cat" style="width:100%"><option>系统环境经验</option><option>业务经验</option><option>前端经验</option><option>数据经验</option></select></label>
        <label><div><strong>幂等键 (request_id)</strong></div><input type="text" id="new-exp-reqid" value="${esc(reqId)}" style="width:100%" /></label>
      </div>
      <label><div><strong>核心问题描述（<=120 字）</strong></div><input type="text" id="new-exp-prob" maxlength="120" style="width:100%" placeholder="在什么场景或条件下遇到了什么问题？" /></label>
      <label><div><strong>已验证解决办法（<=240 字）</strong></div><textarea id="new-exp-sol" rows="3" maxlength="240" style="width:100%" placeholder="经过实测验证通过的标准解法…"></textarea></label>
      <label><div><strong>可复用经验准则（<=120 字）</strong></div><input type="text" id="new-exp-reus" maxlength="120" style="width:100%" placeholder="日后遇到类似问题应遵循的原则…" /></label>
      <div style="display:flex;gap:8px;justify-content:flex-end"><button type="button" class="btn btn-primary" data-act="submit-new-exp">提交并写入正式库</button></div>
    `);
  };

  const composingTargets = new WeakSet();
  const lastCompositionCommit = new WeakMap();

  function isPreservableEditable(el) {
    if (!el || !el.id || !el.isConnected) return false;
    if (el.tagName === "TEXTAREA") return true;
    if (el.tagName !== "INPUT") return false;
    const type = String(el.type || "text").toLowerCase();
    return type === "search" || type === "text" || type === "url" || type === "email" || type === "tel" || type === "password" || type === "number";
  }

  function syncElementAttributes(liveEl, nextEl, skipValue) {
    if (!liveEl || !nextEl || !liveEl.attributes || !nextEl.attributes) return;
    const nextNames = new Set();
    for (const attr of Array.from(nextEl.attributes)) {
      const name = attr.name;
      if (skipValue && name === "value") continue;
      nextNames.add(name);
      if (liveEl.getAttribute(name) !== attr.value) liveEl.setAttribute(name, attr.value);
    }
    for (const attr of Array.from(liveEl.attributes)) {
      const name = attr.name;
      if (skipValue && name === "value") continue;
      if (!nextNames.has(name)) liveEl.removeAttribute(name);
    }
    if (skipValue && (liveEl.tagName === "INPUT" || liveEl.tagName === "TEXTAREA")) {
      liveEl.disabled = nextEl.hasAttribute("disabled");
      liveEl.readOnly = nextEl.hasAttribute("readonly");
    }
  }

  function findByIdInFragment(fragment, id) {
    if (!fragment || !id) return null;
    if (typeof fragment.getElementById === "function") return fragment.getElementById(id);
    if (typeof fragment.querySelector === "function") {
      return fragment.querySelector('[id="' + String(id).replace(/["\\]/g, "\\$&") + '"]');
    }
    return null;
  }

  // Patch a container's DOM around an actively focused text/search input or textarea
  // without detaching it, so browser IME composition (e.g. Chinese Pinyin) and cursor
  // state are never aborted by synchronous or async re-renders.
  E.patchContainerPreservingActiveInput = function (container, nextHtml, liveNode) {
    const doc = root.document;
    if (!doc || typeof doc.createElement !== "function" || !container || !isPreservableEditable(liveNode)) return false;
    if (!container.contains || !container.contains(liveNode)) return false;
    const tpl = doc.createElement("template");
    tpl.innerHTML = nextHtml;
    if (container.id === "workspace-main" && E.prepareWorkspaceFragment) {
      E.prepareWorkspaceFragment(tpl.content, liveNode);
    }
    const nextNode = findByIdInFragment(tpl.content, liveNode.id);
    if (!nextNode || nextNode.tagName !== liveNode.tagName) return false;
    const livePath = [];
    for (let cur = liveNode; cur; cur = cur.parentNode) {
      livePath.push(cur);
      if (cur === container) break;
    }
    if (livePath[livePath.length - 1] !== container) return false;
    const nextPath = [];
    for (let cur = nextNode; cur; cur = cur.parentNode) {
      nextPath.push(cur);
      if (cur === tpl.content) break;
    }
    if (nextPath[nextPath.length - 1] !== tpl.content || livePath.length !== nextPath.length || livePath.length < 2) return false;
    for (let i = 1; i < livePath.length - 1; i++) {
      if (livePath[i].tagName !== nextPath[i].tagName || (livePath[i].id || "") !== (nextPath[i].id || "")) return false;
    }
    for (let i = livePath.length - 1; i >= 1; i--) {
      const liveParent = livePath[i];
      const liveChild = livePath[i - 1];
      const nextParent = nextPath[i];
      const nextChild = nextPath[i - 1];
      if (i < livePath.length - 1) syncElementAttributes(liveParent, nextParent, false);
      while (liveChild.previousSibling) liveParent.removeChild(liveChild.previousSibling);
      while (nextParent.firstChild && nextParent.firstChild !== nextChild) liveParent.insertBefore(nextParent.firstChild, liveChild);
      while (liveChild.nextSibling) liveParent.removeChild(liveChild.nextSibling);
      while (nextChild.nextSibling) liveParent.appendChild(nextChild.nextSibling);
    }
    syncElementAttributes(liveNode, nextNode, true);
    return true;
  };

  function syncHeadInPlace(liveHead, nextHead) {
    if (!liveHead || !nextHead || liveHead.className !== nextHead.className) return false;
    const liveH1 = liveHead.querySelector("h1"), nextH1 = nextHead.querySelector("h1");
    if (!liveH1 || !nextH1 || liveH1.textContent !== nextH1.textContent) return false;
    const liveTabs = liveHead.querySelectorAll(".subtab"), nextTabs = nextHead.querySelectorAll(".subtab");
    if (liveTabs.length !== nextTabs.length) return false;
    for (let i = 0; i < liveTabs.length; i++) {
      if (liveTabs[i].getAttribute("data-sub") !== nextTabs[i].getAttribute("data-sub") ||
          liveTabs[i].getAttribute("data-track") !== nextTabs[i].getAttribute("data-track")) return false;
    }
    for (let i = 0; i < liveTabs.length; i++) {
      liveTabs[i].classList.toggle("active", nextTabs[i].classList.contains("active"));
      if (nextTabs[i].hasAttribute("aria-pressed")) liveTabs[i].setAttribute("aria-pressed", nextTabs[i].getAttribute("aria-pressed"));
      if (liveTabs[i].textContent !== nextTabs[i].textContent) liveTabs[i].textContent = nextTabs[i].textContent;
    }
    const liveActions = liveHead.querySelector(".topbar-actions");
    const nextActions = nextHead.querySelector(".topbar-actions");
    if (liveActions && nextActions) {
      if (liveActions.innerHTML !== nextActions.innerHTML) liveActions.innerHTML = nextActions.innerHTML;
    } else if (Boolean(liveActions) !== Boolean(nextActions)) {
      return false;
    }
    return true;
  }

  let lastTopNavHtml = null;
  let lastRenderRoute = null;
  let lastRenderLibrary = null;
  let pendingRenderOpts = null;

  function rememberReader(reader) {
    if (!reader) return null;
    const first = reader.querySelector("[data-message-index]");
    const expanded = new Map();
    for (const el of reader.querySelectorAll("details[open]")) {
      const bubble = el.closest("[data-message-index]");
      if (bubble) expanded.set(bubble.dataset.messageIndex, Array.from(bubble.querySelectorAll("details"), d => d.open));
    }
    return {
      ...reader.dataset, y: reader.scrollTop, expanded,
      noteOpen: reader.querySelector(".hist-recall-noclock")?.open,
      first: first?.dataset.messageIndex,
      top: first && first.getBoundingClientRect().top - reader.getBoundingClientRect().top
    };
  }

  function restoreReader(reader, previous, options) {
    if (!reader || reader.dataset.start === "") return;
    const same = previous && previous.blockId === reader.dataset.blockId &&
      previous.start !== "" && previous.revision === reader.dataset.revision;
    if (same) {
      for (const [index, open] of previous.expanded) {
        reader.querySelectorAll(`[data-message-index="${index}"] details`).forEach((el, i) => { el.open = !!open[i]; });
      }
      const note = reader.querySelector(".hist-recall-noclock");
      if (note) note.open = !!previous.noteOpen;
      reader.scrollTop = previous.y;
    }
    const prepend = same && Number(reader.dataset.start) < Number(previous.start);
    if (options.focusRecall || (same && !options.openLatest && !prepend)) return;
    // The workspace decorates and collapses recall cards after renderAll.
    // Measure the final layout before paint, without moving the other columns.
    queueMicrotask(() => {
      if (!reader.isConnected) return;
      if (prepend && previous.first != null) {
        const anchor = reader.querySelector(`[data-message-index="${previous.first}"]`);
        if (anchor) reader.scrollTop += anchor.getBoundingClientRect().top - reader.getBoundingClientRect().top - previous.top;
      } else {
        reader.scrollTop = reader.scrollHeight;
      }
    });
  }

  E.renderAll = function (opts) {
    if (typeof root.document === "undefined") return;
    const doc = root.document;
    const s = E.state;
    const o = opts || pendingRenderOpts || {};
    pendingRenderOpts = null;
    if (lastRenderLibrary !== null && lastRenderLibrary !== s.libraryCtx) {
      s.histSideProjQuery = "";
    }
    const actEl = doc.activeElement;
    doc.documentElement.setAttribute("data-theme", s.theme);
    const thSel = doc.getElementById("theme-preset");
    if (thSel && thSel.value !== s.theme) thSel.value = s.theme;
    const ctxSel = doc.getElementById("ctx-lib-sel");
    if (ctxSel) ctxSel.disabled = E.isProduction() && s.apiMode !== "live";
    if (ctxSel && ctxSel.value !== s.libraryCtx) ctxSel.value = s.libraryCtx;
    const navEl = doc.getElementById("top-nav");
    const mainEl = doc.getElementById("workspace-main");
    const focusInfo = navEl?.contains(actEl) || mainEl?.contains(actEl) ? rememberFocus(actEl) : null;

    // 1. Diff-guard top navigation bar to prevent zero-change rebuild flicker
    if (navEl) {
      const nextTopNav = E.renderTopNav();
      if (nextTopNav !== lastTopNavHtml || !navEl.innerHTML) {
        navEl.innerHTML = nextTopNav;
        lastTopNavHtml = nextTopNav;
      }
    }

    if (mainEl) {
      const oldProj = doc.getElementById("history-proj-scroll");
      const oldReader = doc.getElementById("history-reader-scroll");
      const oldList = doc.getElementById("history-list-scroll");
      const oldSplitList = doc.getElementById("split-list-scroll");
      const oldStage = mainEl.querySelector?.(".stage-scroll");
      const same = mainEl.dataset.historyLibrary === s.libraryCtx;
      const previous = same ? rememberReader(oldReader) : null;
      const projY = o.resetProjScroll ? 0 : (oldProj && same ? oldProj.scrollTop : 0);
      const listY = o.resetListScroll ? 0 : (oldList && same ? oldList.scrollTop : 0);
      const splitListY = oldSplitList && same ? oldSplitList.scrollTop : 0;
      const stageY = o.stageScrollTop ?? (oldStage && same && lastRenderRoute === s.route ? oldStage.scrollTop : 0);

      const isNormalLive = (!E.session || (E.session.isReady() && E.session.dataReady)) &&
        s.simMode === "normal" &&
        !(E.isProduction() && (s.apiMode === "loading" || s.apiError || s.apiMode === "error" || s.pageLoading));
      const isHistWorkspace = s.route === "history" && (s.histSubtab === "browse" || s.histSubtab === "attribution") && s.apiMode === "live" && (!E.session || E.session.dataReady);
      mainEl.classList.toggle("history-workspace", isHistWorkspace);
      mainEl.classList.toggle("app-frame-locked", isNormalLive && !isHistWorkspace);

      const nextHtml = E.renderMain();
      const canPatchDom = typeof doc.createElement === "function" && lastRenderRoute === s.route && lastRenderLibrary === s.libraryCtx && isNormalLive;
      let patched = false;

      if (canPatchDom && o.onlyDetail) {
        const tpl = doc.createElement("template");
        tpl.innerHTML = nextHtml;
        const liveList = doc.getElementById("split-list-scroll") || doc.getElementById("history-list-scroll");
        const nextList = tpl.content.querySelector("#split-list-scroll, #history-list-scroll");
        const liveDetail = doc.getElementById("split-detail-panel") || doc.getElementById("history-reader-panel");
        const nextDetail = tpl.content.querySelector("#split-detail-panel, #history-reader-panel");
        if (liveList && nextList && liveDetail && nextDetail && !(isPreservableEditable(actEl) && liveDetail.contains(actEl))) {
          const liveRows = liveList.querySelectorAll(".list-entry");
          const nextRows = nextList.querySelectorAll(".list-entry");
          if (liveRows.length === nextRows.length) {
            for (let i = 0; i < liveRows.length; i++) {
              liveRows[i].classList.toggle("active", nextRows[i].classList.contains("active"));
              const lb = liveRows[i].querySelector(".review-item-open"), nb = nextRows[i].querySelector(".review-item-open");
              if (lb && nb && nb.hasAttribute("aria-current")) lb.setAttribute("aria-current", nb.getAttribute("aria-current"));
            }
            liveDetail.replaceWith(nextDetail);
            patched = true;
          }
        }
      }
      if (!patched && canPatchDom && isPreservableEditable(actEl) && mainEl.contains(actEl)) {
        patched = E.patchContainerPreservingActiveInput(mainEl, nextHtml, actEl);
      }
      if (!patched && canPatchDom && o.keepHead) {
        const tpl = doc.createElement("template");
        tpl.innerHTML = nextHtml;
        const liveHead = mainEl.firstElementChild;
        const nextHead = tpl.content.firstElementChild;
        if (liveHead && nextHead && (liveHead.classList.contains("page-head") || liveHead.classList.contains("history-heading")) && syncHeadInPlace(liveHead, nextHead)) {
          while (liveHead.nextSibling) mainEl.removeChild(liveHead.nextSibling);
          nextHead.remove();
          mainEl.appendChild(tpl.content);
          patched = true;
        }
      }

      if (!patched) {
        const editor = o.preserveReviewEditor && s.route === "review-inbox" && mainEl.querySelector("[data-review-editor]");
        mainEl.innerHTML = nextHtml;
        if (editor) {
          const nextEditor = mainEl.querySelector("[data-review-editor]");
          if (nextEditor && nextEditor.dataset.reviewEditor === editor.dataset.reviewEditor) nextEditor.replaceWith(editor);
        }
      }
      mainEl.dataset.historyLibrary = s.libraryCtx;
      lastRenderRoute = s.route;
      lastRenderLibrary = s.libraryCtx;

      const nextReader = doc.getElementById("history-reader-scroll");
      restoreReader(nextReader, previous, o);
      const nextProj = doc.getElementById("history-proj-scroll"); if (nextProj) nextProj.scrollTop = projY;
      const nextList = doc.getElementById("history-list-scroll"); if (nextList) nextList.scrollTop = listY;
      const nextSplitList = doc.getElementById("split-list-scroll"); if (nextSplitList && !o.onlyDetail) nextSplitList.scrollTop = splitListY;
      const nextStage = mainEl.querySelector?.(".stage-scroll"); if (nextStage && !o.keepHead) nextStage.scrollTop = stageY;
      const bar = doc.querySelector(".topbar");
      if (bar && bar.getBoundingClientRect) doc.documentElement.style.setProperty("--history-topbar-height", bar.getBoundingClientRect().height + "px");
    }

    if (E.isProduction() && mainEl) {
      mainEl.querySelectorAll("[data-act]").forEach(function (el) {
        if (E.isPlannedAction(el.getAttribute("data-act"))) {
          el.disabled = true;
          el.title = "待开发，尚未接通后台";
          el.textContent = el.textContent.replace(/ · 待开发$/, "") + " · 待开发";
        }
      });
    }
    if (E.session) E.session.syncHeader();
    else if (E.setWorkspaceReady) E.setWorkspaceReady(s.apiMode === "live" && s.simMode === "normal" && !!s.currentUser?.id);
    if (focusInfo && !topOverlay()) restoreFocus(focusInfo, mainEl);
  };

  E.isPlannedAction = function (act) {
    return /^(promote-cat|demote-cat|toggle-dormant|publish-handbook|habit-confirm|habit-dismiss|eval-skill|skill-stage|simulate-sync|reset-demo|set-sim|restore-exp)$/.test(act);
  };

  E.applyAction = function (act, ds) {
    const s = E.state;
    const current = currentResponse();
    if (act === "auth-logout") { if (E.session) E.session.logout(); return false; }
    if (act === "auth-retry") { if (E.session) E.session.check(); return false; }
    if (act === "auth-submit-reg") { if (E.session && E.session.submitRegistration) E.session.submitRegistration(); return false; }
    if (act === "close-drawer") { E.closeDrawer(); return false; }
    if (act === "close-modal") { E.closeModal(); return false; }
    if (act === "retry-api") { if (E.api) E.api.bootstrap(); return false; }
    if (act === "switch-lib-self") {
      if (E.api && s.ownerId) {
        Promise.resolve(E.api.switchLibrary(s.ownerId)).then(function () { E.renderAll(); });
      }
      return false;
    }
    if (E.isProduction() && E.isPlannedAction(act)) { E.toast("该功能待开发，尚未接通后台。", "warn"); return false; }
    if (E.session && (!E.session.isReady() || !E.session.dataReady)) return false;
    if (!E.canWrite() && /^(approve-prop|reject-prop|batch-approve|batch-reject-apply|trash-exp|restore-exp|submit-new-exp|rb-dry-run|rb-apply|toggle-user|toggle-grant|toggle-r9|toggle-proj-del|confirm-history-delete|attr-bind-workspace|attr-unbind-workspace|attr-merge-project|attr-unmerge-project|attr-rename-project|attr-create-project|attr-open-create|attr-submit-create|attr-open-rename|attr-submit-rename|attr-batch-apply|attr-claim-one|attr-unassign-block|pm-open-create|pm-create-submit|pm-open-edit|pm-edit-submit|pm-open-quick-merge|pm-quick-merge-submit|pm-promote-one|pm-archive-one|pm-restore-one|pm-ignore-one|pm-demote-one|pm-batch-promote|pm-batch-merge|pm-batch-child|pm-batch-ignore|pm-sync-existing|pm-rollback-move|pm-open-purge|pm-batch-purge|pm-purge-submit)$/.test(act)) {
      E.toast("只读权限不可执行写操作", "danger");
      return false;
    }
    if (act === "toggle-r9" && E.isProduction() && !s.currentUser?.is_admin) {
      E.toast("只有管理员可以复位提炼轨道。", "warn");
      return false;
    }
    if (act === "goto-tab" || act === "goto-module") {
      if (E.searchableSelect) E.searchableSelect.close();
      s.pitfallBindingView = null;
      s.revealedProposal = null;
      const r = ds.route || "overview";
      if (r === "pipelines") { s.route = "experiences"; s.expSubtab = "pipelines"; }
      else if (r === "delivery") { s.route = "evolution"; s.evoSubtab = "handbook"; }
      else if (r === "attribution") { s.route = "history"; s.histSubtab = "attribution"; }
      else {
        s.route = r;
        if (ds.sub && r === "experiences") s.expSubtab = ds.sub;
        if (ds.sub && r === "evolution") s.evoSubtab = ds.sub;
        if (ds.sub && r === "control") s.ctrlSubtab = ds.sub;
        if (ds.sub && r === "history") s.histSubtab = ds.sub;
      }
      if (ds.expid) { s.expSubtab = "list"; s.selectedExpId = ds.expid; }
      s.simMode = "normal";
      if (s.route !== "recall-analytics") {
        clearRecallStage();
        if (s.selectedRecallChainId != null) E.closeModal();
      }
      E.closeDrawer();
      if (!ds.fromHash && typeof root.location !== "undefined") root.location.hash = "#" + s.route;
      if (s.apiMode === "live" && E.api) E.api.loadTab(s.route);
      return true;
    }
    if (act === "set-sim") { if (E.session) return false; s.simMode = ds.mode || "normal"; clearRecallStage(); E.closeDrawer(); return true; }
    if (act === "recall-board") { s.recallBoardTab = ds.tab === "noise" ? "noise" : "helpful"; return true; }
    if (act === "close-recall-stage") {
      const st = s.recallStageDrawer;
      if (!st?.open) return false;
      pendingRenderOpts = {stageScrollTop: st.overviewScrollTop || 0};
      clearRecallStage();
      return true;
    }
    if (["recall-stage-subfilter", "recall-stage-more", "recall-stage-retry", "recall-apply-stage-filter"].includes(act)) {
      const st = s.recallStageDrawer;
      if (!st?.open) return false;
      if (act === "recall-stage-subfilter") {
        E.cancelRecallStageSearch();
        if (ds.key === "reset") Object.assign(st, {client: "", channel: "", q: "", searchEdited: false});
        else if (["client", "channel"].includes(ds.key)) st[ds.key] = st[ds.key] === ds.value ? "" : (ds.value || "");
        else return false;
        E.reloadRecallStageDrawer();
      } else if (act === "recall-stage-more") {
        if (!st.loading && ds.before != null && String(st.data?.traces?.next_before_id) === String(ds.before)) {
          E.reloadRecallStageDrawer({beforeId: ds.before});
        }
      } else if (act === "recall-stage-retry") {
        E.reloadRecallStageDrawer();
      } else {
        const stage = st.stage;
        clearRecallStage();
        if (["all", "recalled", "delivered", "evaluated", "adopted", "helpful", "failed", "not_used",
          "inapplicable", "unused", "unknown", "offered_only", "legacy_unverified"].includes(stage)) {
          s.recallFilters.verdict = stage;
        }
        const scrollToTraces = () => {
          if (current() && s.route === "recall-analytics") {
            root.document?.getElementById("recall-traces")?.scrollIntoView?.({behavior: "smooth", block: "start"});
          }
        };
        if (s.apiMode === "live") Promise.resolve(E.api.loadRecallAnalytics()).then(scrollToTraces);
        else { E.renderAll(); scrollToTraces(); }
      }
      return false;
    }
    if (["recall-filter", "recall-scope", "recall-reset", "recall-refresh", "recall-more"].includes(act)) {
      if (act === "recall-filter" && Object.hasOwn(s.recallFilters, ds.key)) s.recallFilters[ds.key] = ds.value;
      if (act === "recall-scope") s.recallScope = ds.scope === "library" ? "library" : "my_agent";
      if (act === "recall-reset") s.recallFilters = E.defaultRecallFilters();
      if (act === "recall-more" && s.recallLoading) return false;
      if (s.apiMode === "live") E.api.loadRecallAnalytics({beforeId: act === "recall-more" ? ds.before : null});
      return true;
    }
    if (act === "recall-tuning-save" || act === "recall-tuning-reset") {
      if (!E.api || typeof E.api.saveRecallTuning !== "function") return false;
      if (act === "recall-tuning-reset") {
        s.recallTuningOpen = true;
        E.api.saveRecallTuning({ scope_type: "global", reset: true }, "召回系数已恢复默认");
        return false;
      }
      const doc = root.document;
      const num = (id, fallback) => {
        const el = doc.getElementById("rt-" + id);
        const v = el ? Number(el.value) : NaN;
        return Number.isFinite(v) ? v : fallback;
      };
      const payload = {
        l0_pinned_enabled: !!doc.getElementById("rt-l0_pinned_enabled")?.checked,
        l0_pinned_limit: Math.round(num("l0_pinned_limit", 5)),
        l0_pinned_max_chars: Math.round(num("l0_pinned_max_chars", 500)),
        context_trigger_enabled: !!doc.getElementById("rt-context_trigger_enabled")?.checked,
        context_categories: Array.from(doc.querySelectorAll(".rt-context-cat:checked")).map(el => el.value),
        context_min_similarity: num("context_min_similarity", 0.62),
        context_min_keyword_score: num("context_min_keyword_score", 0.45),
        context_min_keyword_matches: Math.round(num("context_min_keyword_matches", 2)),
        context_relative_floor: num("context_relative_floor", 0.48),
        context_relative_margin: num("context_relative_margin", 0.03),
        context_limit: Math.round(num("context_limit", 2)),
        context_cooldown_seconds: Math.round(num("context_cooldown_seconds", 0)),
        context_max_per_session: Math.round(num("context_max_per_session", 0)),
        prompt_min_similarity: num("prompt_min_similarity", 0.65),
        prompt_min_keyword_score: num("prompt_min_keyword_score", 0.55),
        prompt_min_keyword_matches: Math.round(num("prompt_min_keyword_matches", 3)),
        prompt_relative_floor: num("prompt_relative_floor", 0.52),
        prompt_relative_margin: num("prompt_relative_margin", 0.03),
        prompt_limit: Math.round(num("prompt_limit", 2)),
        mcp_min_similarity: num("mcp_min_similarity", 0.60),
        mcp_min_keyword_score: num("mcp_min_keyword_score", 0.45),
        mcp_limit: Math.round(num("mcp_limit", 3)),
      };
      s.recallTuningOpen = true;
      E.api.saveRecallTuning({ scope_type: "global", tuning: payload }, "召回系数已保存并立即生效");
      return false;
    }
    if (act === "select-agent") { s.selectedAgentName = ds.name; return true; }
    if (act === "obs-mode") { s.obsViewMode = ds.val === "distribution" ? "distribution" : "constellation"; pendingRenderOpts = { keepHead: true }; return true; }
    if (act === "star-cat") { s.starCatFilter = ds.val || "all"; pendingRenderOpts = { keepHead: true }; return true; }
    if (act === "hub-tab") { s.overviewHubTab = ds.val === "changes" ? "changes" : "agents"; pendingRenderOpts = { keepHead: true }; return true; }
    if (act === "click-star") {
      Object.assign(s.expFilters, { category: "all", origin: "all", q: "", status: "active" });
      s.expOffset = 0;
      return E.applyAction("goto-tab", { route: "experiences", sub: "list", expid: ds.expid });
    }
    if (act === "jump-exp-cat") {
      Object.assign(s.expFilters, { category: ds.val || "all", origin: "all", q: "", status: "active" });
      s.expOffset = 0;
      return E.applyAction("goto-tab", { route: "experiences", sub: "list" });
    }
    if (act === "goto-evo-sub") {
      return E.applyAction("goto-tab", { route: "evolution", sub: ds.sub || "metrics" });
    }
    if (act === "goto-exp-sub") {
      return E.applyAction("goto-tab", { route: "experiences", sub: ds.sub || "list" });
    }
    if (act === "select-proposal") {
      const hadReveal = !!s.revealedProposal;
      s.revealedProposal = null;
      s.selectedProposalUid = ds.uid;
      if (s.apiMode === "live") E.api.loadReviewGuidance(ds.uid);
      s.editingUid = null; s.rejectBoxOpen = false;
      if (!hadReveal) pendingRenderOpts = { onlyDetail: true };
      return true;
    }
    if (act === "next-pending-proposal") {
      s.revealedProposal = null;
      const nextItem = s.proposals.find(function (p) { return p.track === s.inboxTrack; }) || null;
      s.selectedProposalUid = nextItem ? nextItem.uid : null;
      s.editingUid = null; s.rejectBoxOpen = false;
      E.closeDrawer();
      if (nextItem && s.apiMode === "live" && E.api) E.api.loadReviewGuidance(nextItem.uid);
      return true;
    }
    if (act === "toggle-reject-box") { s.rejectBoxOpen = !s.rejectBoxOpen; pendingRenderOpts = { onlyDetail: true }; return true; }
    if (act === "exp-subtab") {
      s.expSubtab = ds.sub;
      if (s.apiMode === "live" && E.api) E.api.loadTab(s.route);
      pendingRenderOpts = { keepHead: true }; return true;
    }
    if (act === "view-dormant" && E.canWrite()) {
      Object.assign(s.expFilters, { category: "all", origin: "all", q: "", status: "dormant" });
      s.expOffset = 0;
      return E.applyAction("goto-tab", { route: "experiences", sub: "list" });
    }
    if (act === "change-recommendation" && E.canWrite() && s.apiMode === "live") {
      const note = s.experiences.find(function (x) { return x.id === ds.id; });
      if (!note || note.revision !== Number(ds.rev) ||
          !((ds.target === "wake" && note.status === "dormant") || (ds.target === "sleep" && note.status === "active"))) return false;
      const payload = {
        action: ds.target, note_id: note.id, owner_id: s.ownerId, expected_revision: note.revision,
        request_id: "web-confidence-" + ds.target + "-" + note.id + "-" + note.revision
      };
      E.api.writeExperience(payload).then(function (r) {
        if (r?.ok) E.toast(ds.target === "wake" ? "经验已唤醒，开始新一轮反馈。" : "已暂停主动推荐。");
      });
      return false;
    }
    if (act === "exp-page") { s.expOffset = Number(ds.offset) || 0; if (E.api) E.api.loadExperiences().then(function () { E.renderAll(); }); return false; }
    if (act === "exp-cat") {
      s.expFilters.category = ds.val; s.expOffset = 0;
      if (s.apiMode === "live" && E.api) E.api.loadExperiences().then(function () { E.renderAll({ keepHead: true }); });
      pendingRenderOpts = { keepHead: true }; return true;
    }
    if (act === "select-exp") { s.selectedExpId = ds.id; pendingRenderOpts = { onlyDetail: true }; return true; }
    if (act === "int-layer") {
      s.intFilters.layer = ds.val || "all";
      if (s.apiMode === "live" && E.api) E.api.loadInterceptions().then(function () { E.renderAll({ keepHead: true }); });
      pendingRenderOpts = { keepHead: true }; return true;
    }
    if (act === "select-int") { s.selectedIntId = ds.id; pendingRenderOpts = { onlyDetail: true }; return true; }
    if (act === "rescue-open") {
      if (!E.canWrite()) { E.toast("只读权限不可救回", "danger"); return false; }
      const it = (s.interceptions || []).find(function (x) { return x.id === ds.id; });
      if (it && E.openRescueModal) E.openRescueModal(it);
      return false;
    }
    if (act === "rescue-submit") {
      if (!E.canWrite()) { E.toast("只读权限不可操作", "danger"); return false; }
      const doc = root.document;
      const catEl = doc && doc.getElementById("rescue-cat");
      const probEl = doc && doc.getElementById("rescue-prob");
      const solEl = doc && doc.getElementById("rescue-sol");
      const reusEl = doc && doc.getElementById("rescue-reus");
      const noteEl = doc && doc.getElementById("rescue-note");
      const payload = {
        category: catEl ? catEl.value : "系统环境经验",
        problem: probEl ? probEl.value.trim() : "",
        solution: solEl ? solEl.value.trim() : "",
        reusable_experience: reusEl ? reusEl.value.trim() : ""
      };
      const note = noteEl ? noteEl.value.trim() : "";
      if (!payload.problem || !payload.solution) { E.toast("Problem 与 Solution 不能为空", "warn"); return false; }
      if (s.apiMode === "live" && E.api) {
        E.api.rescueInterception(ds.id, payload, note).then(function (ok) { if (current() && ok && E.closeModal) E.closeModal(); });
        return false;
      }
      const it = (s.interceptions || []).find(function (x) { return x.id === ds.id; });
      const newId = "exp-rescue-" + String(Date.now()).slice(-4);
      if (it) { it.rescued_note_id = newId; it.rescuable = false; }
      if (s.interceptionFunnel) s.interceptionFunnel.rescued_total = (s.interceptionFunnel.rescued_total || 0) + 1;
      s.experiences.unshift({
        id: newId, category: payload.category, kind: (it && it.kind) || "pitfall",
        origin: "manual_rescue", model: (it && it.model) || "human-rescue",
        status: "active", revision: 1, problem: payload.problem, solution: payload.solution,
        reusable: payload.reusable_experience, misbelief: (it && it.misbelief) || "",
        scope: { rescued_from: (it && it.layer) || "gate" },
        evidence: (it && it.evidence) || [], evidenceCount: (it && it.evidence && it.evidence.length) || 0,
        occurrenceCount: 1, importance: 7, pinned: false, betaA: 1, betaB: 0, stability: 0.92,
        updatedAt: "2026-11-15 17:00"
      });
      if (E.closeModal) E.closeModal();
      E.toast("已签发 Ticket 人工救回并写入经验库：" + newId);
      return true;
    }
    if (act === "history-source-info") {
      const b = s.historyBlocks.find(function (x) { return x.id === ds.id; }); if (!b) return false;
      const p = s.historyProjects.find(function (x) { return x.key === b.project; });
      const lineage = [["原生会话 ID", b.nativeSessionId], ["父会话 ID", b.parentSessionId]].filter(function (pair) { return pair[1]; })
        .map(function (pair) { return `<dt>${pair[0]}</dt><dd class="mono">${esc(pair[1])}</dd>`; }).join("");
      const isProjGrp = (s.histGrouping || "project") === "project";
      const srcMap = { block_override: "手工单条归属", workspace_binding: "工作目录绑定", project_alias: "同义项目别名合并", direct_project: "原始项目登记", unassigned: "未归属" };
      const attrNote = isProjGrp ? `<dt>业务项目归属</dt><dd>${esc(p?.title || (b.relatedOnly ? "关联记录" : "未归属"))}${b.attributionSource ? `（${esc(srcMap[b.attributionSource] || b.attributionSource)}）` : ""}</dd>` : `<dt>文件夹</dt><dd>${esc(p?.title || (b.relatedOnly ? "关联记录未返回文件夹" : "未归属"))}</dd>`;
      E.openModal("来源与记录信息", `<dl class="history-source-fields">${attrNote}<dt>原始工作目录</dt><dd>${esc(b.originWorkspacePath || b.workspacePath || p?.workspacePath || b.originWorkspaceName || "没有可靠目录信息")}</dd><dt>归档指针</dt><dd class="mono">${esc(b.sourceRef || b.id)}</dd>${lineage}<dt>${b.timeBasis === "archive_fallback" ? "归档入库时间" : "记录开始"}</dt><dd>${esc(E.formatHistoryTime(b.firstAt))}</dd><dt>最近记录</dt><dd>${esc(E.formatHistoryTime(b.lastAt))}</dd></dl><p class="muted">${b.timeBasis === "archive_fallback" ? "原对话时间未保留；入库时间不能代替发生时间。" : "有明确时区的时间统一显示北京时间；未注明时区的来源保留原值。"}</p><p class="muted">当前接口未提供可核验的分项检索评分，此处只展示已读取的来源信息。</p>`);
      return false;
    }
    function openLatest(block) {
      if (s.apiMode !== "live" || !E.api || !block || block._turnsLoading) return;
      E.api.loadBlockTurns(block.id, false, true).then(function () {
        if (current() && s.selectedBlockId === block.id && s.historyBlocks.includes(block)) {
          E.renderAll({ onlyDetail: true });
        }
      });
    }
    if (act === "history-latest") {
      const reader = root.document.getElementById("history-reader-scroll");
      if (reader) reader.scrollTop = reader.scrollHeight;
      openLatest(s.historyBlocks.find(b => b.id === s.selectedBlockId));
      return false;
    }
    if (act === "history-load-more") {
      if (s.apiMode === "live" && E.api) {
        const work = E.api.loadBlockTurns(ds.id, true);
        E.renderAll({ onlyDetail: true });
        work.then(function () { if (current()) E.renderAll({ onlyDetail: true }); });
      }
      return false;
    }
    if (act === "hist-subtab") {
      s.histSubtab = ds.sub;
      if (ds.sub === "attribution" && s.apiMode === "live" && E.api && typeof E.api.loadAttributionRules === "function") {
        E.api.loadAttributionRules().then(function () { E.renderAll(); });
      } else if (ds.sub === "browse" && s.apiMode === "live" && E.api && typeof E.api.loadHistory === "function") {
        E.api.loadHistory().then(function () { E.renderAll(); });
      }
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "hist-pick-proj") {
      const project = (s.historyProjects || []).find(function (p) { return !p.deleted && p.key === ds.key; });
      if (!project) return false;
      const qNow = (s.histQuery || "").trim();
      s.histScope = "projects";
      s.selectedProjectKey = project.key;
      s.histProjectOpen = false;
      s.histFocusRecallId = null;
      s.histRecallContextOnly = false;
      if (qNow && s.histSearchRange === "all") {
        s.histSearchProjectFilter = project.key;
        if (Array.isArray(s.histGlobalSearchBlocks)) {
          const pre = s.histGlobalSearchBlocks.filter(function (b) { return b.project === project.key; });
          s.historyBlocks = pre;
          s.selectedBlockId = pre[0] ? pre[0].id : null;
        } else {
          s.historyBlocks = [];
          s.selectedBlockId = null;
        }
        s.histSearching = true;
        pendingRenderOpts = { resetListScroll: true };
        if (s.apiMode === "live" && E.api) {
          E.api.loadHistory({ searchOnly: true }).then(function () {
            if (E.state.route === "history") E.renderAll({ resetListScroll: true });
          }).catch(function () { if (E.state === s) E.toast("项目内检索失败，请重试。", "danger"); });
        }
        return true;
      }
      s.histSearchProjectFilter = "";
      s.historyBlocks = [];
      s.selectedBlockId = null;
      s.libraryEpoch = (s.libraryEpoch || 0) + 1;
      const epoch = s.libraryEpoch, ticket = E.session ? E.session.capture() : null;
      pendingRenderOpts = { resetListScroll: true };
      if (s.apiMode === "live" && E.api) {
        E.api.loadHistory({ searchOnly: !!qNow }).then(function () {
          if (E.state !== s || s.libraryEpoch !== epoch || (ticket && !E.session?.isCurrent(ticket))) return;
          E.renderAll({ resetListScroll: true });
        }).catch(function () { if (E.state === s && s.libraryEpoch === epoch) E.toast("项目会话读取失败，请重试。", "danger"); });
      }
      return true;
    }
    if (act === "hist-clear-search-proj-filter") {
      if (!s.histSearchProjectFilter) return false;
      s.histSearchProjectFilter = "";
      s.histFocusRecallId = null;
      s.histRecallContextOnly = false;
      pendingRenderOpts = { resetListScroll: true };
      if (Array.isArray(s.histGlobalSearchBlocks)) {
        s.historyBlocks = s.histGlobalSearchBlocks.slice();
        s.selectedBlockId = s.historyBlocks[0] ? s.historyBlocks[0].id : null;
        if (s.selectedBlockId && s.apiMode === "live" && E.api) {
          E.api.loadBlockTurns(s.selectedBlockId).then(function () {
            if (E.state.route === "history") E.renderAll({ onlyDetail: true });
          });
        }
        return true;
      }
      if (s.apiMode === "live" && E.api) {
        E.api.loadHistory({ searchOnly: true }).then(function () {
          if (E.state.route === "history") E.renderAll({ resetListScroll: true });
        });
      }
      return true;
    }
    if (act === "hist-enter-project") {
      const project = (s.historyProjects || []).find(function (p) { return !p.deleted && p.key === ds.key; });
      if (!project) return false;
      s.histQuery = "";
      s.histSearchProjectFilter = "";
      s.histGlobalSearchBlocks = null;
      s.histGlobalSearchProjects = null;
      s.histSearchMeta = null;
      s.histSearching = false;
      s.histScope = "projects";
      s.selectedProjectKey = project.key;
      s.histProjectMode = "sessions";
      s.histFocusRecallId = null;
      s.histRecallContextOnly = false;
      s.historyBlocks = [];
      s.selectedBlockId = null;
      pendingRenderOpts = { resetListScroll: true };
      if (s.apiMode === "live" && E.api) {
        E.api.loadHistory({ searchOnly: true }).then(function () {
          if (E.state.route === "history") E.renderAll({ resetListScroll: true });
        });
      }
      return true;
    }
    if (act === "hist-clear-search") {
      s.histQuery = "";
      s.histSearchProjectFilter = "";
      s.histGlobalSearchBlocks = null;
      s.histGlobalSearchProjects = null;
      s.histSearchMeta = null;
      s.histSearching = false;
      pendingRenderOpts = { resetListScroll: true, resetProjScroll: true };
      if (s.apiMode === "live" && E.api) {
        E.api.loadHistory({ searchOnly: true }).then(function () {
          if (E.state.route === "history") E.renderAll({ resetListScroll: true, resetProjScroll: true });
        });
      }
      return true;
    }
    if (act === "hist-pick-unassigned") {
      return E.applyAction("hist-scope", { val: "unassigned" });
    }
    if (act === "hist-grouping") {
      const next = ds.val === "workspace" ? "workspace" : "project";
      if (s.histGrouping === next) return false;
      s.histGrouping = next;
      if (s.histScope === "trash") s.histScope = "projects";
      try { if (typeof localStorage !== "undefined") localStorage.setItem("evolvmem.histGrouping", next); } catch (_) {}
      s.selectedProjectKey = null;
      s.selectedBlockId = null;
      s.historyBlocks = [];
      s.histProjectOpen = false;
      s.histCurrentProjectMeta = null;
      s.libraryEpoch = (s.libraryEpoch || 0) + 1;
      if (s.apiMode === "live" && E.api) { E.api.loadHistory().then(function () { E.renderAll(); }); }
      return true;
    }
    if (act === "hist-toggle-children") {
      s.histIncludeChildren = !s.histIncludeChildren;
      s.historyBlocks = [];
      s.selectedBlockId = null;
      s.histMemoriesData = null;
      s.libraryEpoch = (s.libraryEpoch || 0) + 1;
      if (s.apiMode === "live" && E.api) { E.api.loadHistory().then(function () { E.renderAll(); }); }
      return true;
    }
    if (act === "hist-proj-mode") {
      const next = ds.val === "memories" ? "memories" : "sessions";
      if (s.histProjectMode === next) return false;
      s.histProjectMode = next;
      if (next === "memories" && s.apiMode === "live" && E.api && typeof E.api.loadProjectMemories === "function") {
        E.api.loadProjectMemories(false).then(function () { E.renderAll(); });
      }
      return true;
    }
    if (act === "hist-mem-toggle-history") {
      s.histMemIncludeHistory = !s.histMemIncludeHistory;
      if (s.apiMode === "live" && E.api) E.api.loadProjectMemories(false).then(function () { E.renderAll(); });
      return true;
    }
    if (act === "hist-mem-toggle-order") {
      s.histMemOrder = s.histMemOrder === "asc" ? "desc" : "asc";
      if (s.apiMode === "live" && E.api) E.api.loadProjectMemories(false).then(function () { E.renderAll(); });
      return true;
    }
    if (act === "hist-mem-type") {
      s.histMemType = ds.val || "";
      if (s.apiMode === "live" && E.api) E.api.loadProjectMemories(false).then(function () { E.renderAll(); });
      return true;
    }
    if (act === "hist-mem-load-more") {
      if (s.apiMode === "live" && E.api) E.api.loadProjectMemories(true).then(function () { E.renderAll(); });
      return false;
    }
    if (act === "open-scattered-scan") {
      if (typeof E.openAttributionWorkbench === "function") {
        E.openAttributionWorkbench({ leftTab: "scattered", targetProject: ds.key || s.selectedProjectKey || "" });
      }
      return false;
    }
    if (act === "attr-bind-workspace") {
      const wk = document.getElementById("attr-ws-key")?.value || "";
      const tgt = document.getElementById("attr-ws-target")?.value || "";
      if (!wk || !tgt) { E.toast("请选择目录和目标项目", "warn"); return false; }
      E.api.mutateHistoryAttribution("bind_workspace", { workspace_key: wk, target_project: tgt }, "目录已绑定到项目 " + tgt);
      return false;
    }
    if (act === "attr-unbind-workspace") {
      if (!ds.key) return false;
      E.api.mutateHistoryAttribution("unbind_workspace", { workspace_key: ds.key }, "已解除目录绑定");
      return false;
    }
    if (act === "attr-merge-project") {
      const src = document.getElementById("attr-merge-src")?.value || "";
      const rel = document.getElementById("attr-merge-rel")?.value || "alias";
      const tgt = document.getElementById("attr-merge-tgt")?.value || "";
      if (!src || !tgt) { E.toast("请选择源项目与目标项目", "warn"); return false; }
      E.api.mutateHistoryAttribution("merge_project", { source_project: src, target_project: tgt, relation: rel }, "已将 " + src + (rel === "child" ? " 挂载为子项目" : " 合并到 " + tgt));
      return false;
    }
    if (act === "attr-unmerge-project") {
      if (!ds.key) return false;
      E.api.mutateHistoryAttribution("unmerge_project", { source_project: ds.key }, "已撤销合并规则：" + ds.key);
      return false;
    }
    if (act === "attr-rename-project") {
      const proj = document.getElementById("attr-rename-proj")?.value || "";
      const dname = (document.getElementById("attr-rename-val")?.value || "").trim();
      if (!proj || !dname) { E.toast("请输入新的项目显示名称", "warn"); return false; }
      E.api.mutateHistoryAttribution("rename_project", { project: proj, display_name: dname }, "项目显示名已更新");
      return false;
    }
    if (act === "attr-create-project") {
      const proj = (document.getElementById("attr-new-key")?.value || "").trim();
      const dname = (document.getElementById("attr-new-name")?.value || "").trim();
      if (!proj) { E.toast("请输入新项目 Key", "warn"); return false; }
      E.api.mutateHistoryAttribution("create_project", { project: proj, display_name: dname }, "已创建业务项目 " + proj);
      return false;
    }
    if (act === "attr-left-tab") {
      const next = (ds.val === "workspaces" || ds.val === "scattered") ? ds.val : "projects";
      if (s.attrLeftTab !== next) {
        s.attrLeftTab = next;
        if (next === "workspaces") s.attrLeftFilter = "unbound";
        else if (next === "projects") s.attrLeftFilter = "unassigned_parent";
        else s.attrScanFilter = "all";
        s.attrSelectedKeys = [];
      }
      if (next === "scattered" && s.apiMode === "live" && E.api && typeof E.api.loadScatteredSuggestions === "function") {
        const tgt = s.attrActiveTarget || s.selectedProjectKey || (s.histAttributionRules?.all_projects?.[0]?.project) || "";
        if (tgt) E.api.loadScatteredSuggestions(tgt, s.attrScanQuery || "").then(function () { E.renderAll(); });
      }
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-scan-filter") {
      s.attrScanFilter = ds.val || "all";
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-run-scan") {
      const qv = (root.document?.getElementById("attr-scan-q")?.value || s.attrScanQuery || "").trim();
      s.attrScanQuery = qv;
      const tgt = s.attrActiveTarget || s.selectedProjectKey || (s.histAttributionRules?.all_projects?.[0]?.project) || "";
      if (tgt && s.apiMode === "live" && E.api) {
        E.api.loadScatteredSuggestions(tgt, qv).then(function () { E.renderAll(); });
      }
      return true;
    }
    if (act === "attr-scan-for-target") {
      if (!ds.key) return false;
      E.pinAttrTarget(ds.key);
      s.attrLeftTab = "scattered";
      s.attrScanFilter = "all";
      s.attrSelectedKeys = [];
      if (s.apiMode === "live" && E.api) {
        E.api.loadScatteredSuggestions(ds.key, s.attrScanQuery || "").then(function () { E.renderAll(); });
      }
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-claim-one") {
      if (!ds.key || !ds.target) return false;
      if (typeof E.executeAttrDrop === "function") E.executeAttrDrop("block", [ds.key], {}, ds.target, "assign_blocks");
      return false;
    }
    if (act === "attr-unassign-block") {
      if (!ds.key) return false;
      E.api.mutateHistoryAttribution("unassign_blocks", { block_ids: [ds.key] }, "已撤销散落会话认领").then(function (ok) {
        if (ok && s.attrLeftTab === "scattered" && E.api && typeof E.api.loadScatteredSuggestions === "function") {
          const tgt = s.attrActiveTarget || s.selectedProjectKey || "";
          if (tgt) E.api.loadScatteredSuggestions(tgt, s.attrScanQuery || "").then(function () { E.renderAll(); });
        }
      });
      return false;
    }
    if (act === "attr-left-filter") {
      s.attrLeftFilter = ds.val || (s.attrLeftTab === "workspaces" ? "unbound" : "unassigned_parent");
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-left-sort") {
      s.attrLeftSort = s.attrLeftSort === "name" ? "blocks" : "name";
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-toggle-all-visible") {
      const visible = typeof E.getVisibleSelectableLeftKeys === "function" ? E.getVisibleSelectableLeftKeys() : [];
      const cur = new Set(s.attrSelectedKeys || []);
      const allIn = visible.length > 0 && visible.every(function (k) { return cur.has(k); });
      if (allIn) visible.forEach(function (k) { cur.delete(k); });
      else visible.forEach(function (k) { cur.add(k); });
      s.attrSelectedKeys = Array.from(cur);
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-clear-sel") {
      s.attrSelectedKeys = [];
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-right-filter") {
      s.attrRightFilter = ds.val || "focus";
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    if (act === "attr-drop-mode") {
      s.attrDropMode = ds.val === "child" ? "child" : "alias";
      pendingRenderOpts = { keepHead: true };
      return true;
    }
    // Native disclosure must not change the scan target of the surrounding card.
    if (act === "attr-inspect") return false;
    if (act === "attr-select-target") {
      if (!ds.key || s.attrActiveTarget === ds.key) return false;
      s.attrActiveTarget = ds.key;
      const doc = root.document;
      if (doc) {
        doc.querySelectorAll(".attr-target-card").forEach(function (c) {
          c.classList.toggle("is-active-target", c.getAttribute("data-drop-target") === ds.key);
        });
        if (s.attrLeftTab === "scattered" && s.apiMode === "live" && E.api && typeof E.api.loadScatteredSuggestions === "function") {
          E.api.loadScatteredSuggestions(ds.key, s.attrScanQuery || "").then(function () { E.renderAll(); });
        } else if (typeof E.refreshAttributionLeftPane === "function") {
          E.refreshAttributionLeftPane();
        }
      }
      return false;
    }
    if (act === "attr-jump-browse") {
      if (!ds.key) return false;
      s.histGrouping = "project";
      s.histScope = "projects";
      s.selectedProjectKey = ds.key;
      s.histSubtab = "browse";
      s.historyBlocks = [];
      s.selectedBlockId = null;
      try { if (typeof localStorage !== "undefined") localStorage.setItem("evolvmem.histGrouping", "project"); } catch (_) {}
      if (s.apiMode === "live" && E.api) E.api.loadHistory().then(function () { E.renderAll(); });
      return true;
    }
    if (act === "attr-open-create") {
      if (typeof E.openAttrCreateProjectModal === "function") E.openAttrCreateProjectModal(null);
      return false;
    }
    if (act === "attr-submit-create") {
      const doc = root.document;
      const proj = (doc?.getElementById("attr-modal-key")?.value || "").trim();
      const dname = (doc?.getElementById("attr-modal-name")?.value || "").trim();
      const rel = doc?.getElementById("attr-modal-rel")?.value || s.attrDropMode || "alias";
      if (!proj) { E.toast("请输入项目 Key", "warn"); return false; }
      const pending = s.attrPendingDrop;
      s.attrPendingDrop = null;
      E.pinAttrTarget(proj);
      E.closeModal();
      E.api.mutateHistoryAttribution("create_project", { project: proj, display_name: dname }, "已创建业务项目 " + (dname || proj)).then(function (created) {
        if (created && pending && pending.keys && pending.keys.length && typeof E.executeAttrDrop === "function") {
          E.executeAttrDrop(pending.kind, pending.keys, pending.paths, proj, rel);
        }
      });
      return false;
    }
    if (act === "attr-open-rename") {
      if (ds.key && typeof E.openAttrRenameProjectModal === "function") E.openAttrRenameProjectModal(ds.key, ds.name || ds.key);
      return false;
    }
    if (act === "attr-submit-rename") {
      const doc = root.document;
      const dname = (doc?.getElementById("attr-modal-rename-val")?.value || "").trim();
      if (!ds.key || !dname) { E.toast("请输入新的项目显示名称", "warn"); return false; }
      E.closeModal();
      E.api.mutateHistoryAttribution("rename_project", { project: ds.key, display_name: dname }, "显示名称已更新为「" + dname + "」");
      return false;
    }
    if (act === "attr-batch-apply") {
      const keys = (s.attrSelectedKeys || []).slice();
      const target = ds.target || s.attrActiveTarget || "";
      if (!keys.length || !target) { E.toast("请先勾选项目/目录并选择右侧目标项目", "warn"); return false; }
      const kind = s.attrLeftTab === "workspaces" ? "workspace" : s.attrLeftTab === "scattered" ? "block" : "project";
      const paths = {};
      if (kind === "workspace") {
        ((s.histAttributionRules && s.histAttributionRules.all_workspaces) || []).forEach(function (w) { paths[w.workspace_key] = w.workspace_path || ""; });
      }
      if (typeof E.executeAttrDrop === "function") {
        E.executeAttrDrop(kind, keys, paths, target, ds.mode || s.attrDropMode || "alias");
      }
      return false;
    }
    if (act === "hist-scope") {
      s.histScope = ds.val;
      s.histFocusRecallId = null;
      s.histRecallContextOnly = false;
      if (s.apiMode === "live" && E.api) { E.api.loadHistory().then(function () { E.renderAll(); }); return true; }
      return true;
    }
    if (act === "history-relative") {
      const origin = s.historyBlocks.find(function (b) { return b.id === s.selectedBlockId; });
      const target = origin && E.historyRelatives(origin).find(function (item) { return item.id === ds.id; });
      if (!target) return false;
      if (!s.historyBlocks.some(function (b) { return b.id === target.id; })) {
        s.historyBlocks = s.historyBlocks.filter(function (b) { return !b.relatedOnly; });
        s.historyBlocks.push({ id: target.id, relatedOnly: true, title: target.label, sourceRef: "pg:" + target.id, transcript: [] });
      }
    }
    if (act === "select-block" || act === "history-relative") {
      s.selectedBlockId = ds.id;
      s.histFocusRecallId = null;
      s.histRecallContextOnly = false;
      const inGlobalSearch = !!(s.histQuery || "").trim() && s.histScope === "projects" && s.histSearchRange === "all" && !s.histSearchProjectFilter;
      openLatest(s.historyBlocks.find(b => b.id === ds.id));
      pendingRenderOpts = { onlyDetail: !inGlobalSearch, openLatest: true }; return true;
    }
    if (act.startsWith("wf-")) return E.workflows.act(act, ds);
    if (act === "hb-preview" || act === "hb-confirm") return E.handbook.act(act);
    if (act.startsWith("pb-")) { E.pitfallBinding.act(act, ds); return false; }
    if (act === "reload-habits") { E.api.loadEvolutionAndSkills().then(function () { if (current()) E.renderAll(); }); return false; }
    if (["force-gate-review", "resume-gate-evaluation", "confirm-gate-resume"].includes(act)) {
      const data = s.liveEvolution?.effects?.gate_control;
      if (!data || s.gateControlPending || s.apiMode !== "live" || !s.ownerId || s.ownerId !== s.libraryCtx ||
          s.liveEvolution.is_owner === false || !E.canWrite()) return false;
      if (act === "force-gate-review" && !data.force_review) E.api.setGateControl("force_review", data.revision);
      if (act === "resume-gate-evaluation" && data.force_review) {
        E.openModal("恢复按规则评估", "<p>各组保持人工档。新增的可比人工样本达到原有门槛后，才会逐档晋升。</p>" +
          '<div class="history-actions"><button type="button" class="btn" data-act="close-modal">保持人工审核</button>' +
          '<button type="button" class="btn btn-primary" data-act="confirm-gate-resume" data-owner="' + esc(s.ownerId) +
          '" data-version="' + esc(data.revision) + '">确认恢复评估</button></div>');
      }
      if (act === "confirm-gate-resume" && data.force_review && ds.owner === s.ownerId && Number(ds.version) === data.revision) {
        E.closeModal();
        E.api.setGateControl("resume", data.revision);
      }
      return false;
    }
    if (act === "create-explicit-habit" && E.canWrite() && s.libraryCtx === s.ownerId && s.apiMode === "live") {
      E.openExperienceEditor(null, false, true);
      return false;
    }
    if (act === "review-habit-accept" || act === "review-habit-reject") {
      if (s.apiMode !== "live" || !E.canWrite() || s.libraryCtx !== s.ownerId || s.habitDecisionUid) return false;
      if (!s.liveEvolution?.personal_habits?.pending.some(function (h) { return h.uid === ds.id; })) return false;
      const note = (document.getElementById("habit-reason-" + ds.id)?.value || "").trim();
      const accept = act === "review-habit-accept";
      s.habitDecisionUid = ds.id;
      E.api.decideProposal(ds.id, accept ? "accept" : "reject", accept ? null : "other", null, note)
        .then(async function (ok) {
          if (!current()) return;
          const refreshed = await E.api.loadEvolutionAndSkills();
          if (current() && ok) {
            const message = accept ? "已确认，个人习惯已生效。" : "候选已驳回。";
            E.toast(message + (refreshed ? "" : "页面读取失败，请重新读取。"));
          }
        }).finally(function () { s.habitDecisionUid = null; if (current()) E.renderAll(); });
      return false;
    }
    if (act === "evo-subtab") {
      s.pitfallBindingView = null;
      const leavingWorkflows = s.evoSubtab === "workflows";
      if (leavingWorkflows) s.liveEvolution = null;
      s.evoSubtab = ds.sub;
      if (s.apiMode === "live" && (leavingWorkflows || ["metrics", "errsig", "workflows"].includes(ds.sub))) E.api.loadTab(s.route);
      pendingRenderOpts = { keepHead: true }; return true;
    }
    if (act === "team-pane") {
      const box = root.document?.querySelector(".team-console");
      if (!box || !["members", "grants", "fleet"].includes(ds.teamPane) ||
          !box.querySelector("#team-" + ds.teamPane)) return false;
      s.teamPane = ds.teamPane;
      box.querySelectorAll("[data-team-pane]").forEach(b =>
        b.setAttribute("aria-pressed", String(b.dataset.teamPane === s.teamPane)));
      box.querySelectorAll(".team-content").forEach(p => { p.hidden = p.id !== "team-" + s.teamPane; });
      box.scrollTop = 0;
      return false;
    }
    if (act === "ctrl-subtab") { s.ctrlSubtab = ds.sub; pendingRenderOpts = { keepHead: true }; return true; }
    if (act === "open-skill-detail") { s.selectedSkillId = ds.id; return true; }
    if (act === "close-skill-detail") { s.selectedSkillId = null; return true; }
    if (act === "simulate-sync") {
      s.changesCursor += 1;
      s.changesStream.unshift({ seq: s.changesCursor, actor: "codex-win-01", model: "gpt-5.4", noteId: "exp-sync-" + s.changesCursor, action: "跨端实时写入推送已完成确认", ts: "刚刚" });
      E.toast("已触发多端增量同步推送 · cursor=#" + s.changesCursor);
      return true;
    }
    if (["switch-track", "inbox-view", "inbox-next", "inbox-prev"].includes(act)) {
      if (act === "inbox-next" && !s.inboxNext) return false;
      if (act === "inbox-prev" && !s.inboxCursors?.length) return false;
      if (act === "inbox-next") s.inboxCursors = (s.inboxCursors || []).concat(s.inboxNext);
      else if (act === "inbox-prev") s.inboxCursors.pop();
      else s.inboxCursors = [];
      if (act === "switch-track") s.inboxTrack = ds.track;
      if (act === "inbox-view") s.inboxView = ds.view;
      s.revealedProposal = null;
      s.selectedProposalUid = null;
      s.selectedProposalUids = [];
      s.rejectBoxOpen = false;
      s.editingUid = null;
      s.inboxNext = null;
      if (s.apiMode === "live" && E.api) {
        s.proposals = [];
        E.api.loadInbox().then(function () { if (current()) E.renderAll(); });
      }
      return true;
    }
    if (act === "review-sources-toggle" || act === "review-sources-more") {
      const p = E.findInboxProposal ? E.findInboxProposal(ds.uid) : s.proposals.find(row => row.uid === ds.uid);
      if (!p || !E.canWrite() || p.groupSize < 2) return false;
      if (act === "review-sources-toggle") p.sourcesOpen = !p.sourcesOpen;
      if (p.sourcesOpen && (!p.sources || act === "review-sources-more")) {
        E.api.loadReviewSources(p, p.sourcesNext || "");
      }
      pendingRenderOpts = {onlyDetail:true};
      return true;
    }
    if (act === "start-edit") { s.editingUid = ds.uid; s.rejectBoxOpen = false; pendingRenderOpts = { onlyDetail: true }; return true; }
    if (act === "cancel-edit") { s.editingUid = null; pendingRenderOpts = { onlyDetail: true }; return true; }
    if (act === "save-edit") {
      const p = s.proposals.find(function (x) { return x.uid === ds.uid; });
      if (p && typeof root.document !== "undefined") {
        p.problem = root.document.getElementById("edit-prob-" + ds.uid).value.trim();
        p.solution = root.document.getElementById("edit-sol-" + ds.uid).value.trim();
        p.reusable = root.document.getElementById("edit-reus-" + ds.uid).value.trim();
        p._edited = true;
        p.l0Warnings = []; s.editingUid = null; E.toast("已保存修订内容");
      }
      return true;
    }
    if (act === "review-note-choice") {
      const p = s.proposals.find(function (x) { return x.uid === ds.uid; });
      if (p && p.status === "pending") {
        const parts = (p.reasonDraft || "").split("；").filter(Boolean);
        if (!parts.includes(ds.note)) parts.push(ds.note);
        p.reasonDraft = parts.join("；").slice(0, 1000);
      }
      pendingRenderOpts = { onlyDetail: true }; return true;
    }
    if (act === "approve-prop") {
      const p = s.proposals.find(function (x) { return x.uid === ds.uid; });
      if (p && p.status === "pending") {
        if (s.apiMode === "live" && E.api) {
          E.api.decideProposal(p.uid, p._edited ? "edit_accept" : "accept", null, p._edited ? { problem: p.problem, solution: p.solution, reusable_experience: p.reusable } : null, p.reasonDraft || "", { revealInPlace: !ds.batch });
          return false;
        }
        p.status = "approved";
        if (p.gateVerdict === "pass" || p.gateVerdict === "accept") {
          s.reviewStats.agreed += 1;
          if (s.trackAgreement && s.trackAgreement[p.track]) s.trackAgreement[p.track].agreed_total += 1;
        }
        s.reviewStats.total += 1;
        if (s.trackAgreement && s.trackAgreement[p.track]) {
          s.trackAgreement[p.track].evaluable_total += 1;
          s.trackAgreement[p.track].reviewed_total += 1;
        }
        s.rejectBoxOpen = false;
        s.experiences.unshift({
          id: "exp-" + p.uid, category: p.category, origin: p.track, model: p.model, status: "active", kind: p.kind, revision: 1,
          problem: p.problem, solution: p.solution, reusable: p.reusable, misbelief: p.misbelief, scope: p.scope,
          evidenceCount: 1, betaA: 2, betaB: 0, stability: 0.72, updatedAt: "刚刚"
        });
        E.toast("已通过并正式写入个人经验库");
      }
      return true;
    }
    if (act === "reject-prop") {
      const p = s.proposals.find(function (x) { return x.uid === ds.uid; });
      if (p && p.status === "pending") {
        if (s.apiMode === "live" && E.api) {
          E.api.decideProposal(p.uid, "reject", ds.reason, null, p.reasonDraft || "", { revealInPlace: !ds.batch });
          return false;
        }
        p.status = "rejected"; p.rejectReason = ds.reason; s.rejectBoxOpen = false;
        if (p.gateVerdict === "reject") {
          s.reviewStats.agreed += 1;
          if (s.trackAgreement && s.trackAgreement[p.track]) s.trackAgreement[p.track].agreed_total += 1;
        }
        s.reviewStats.total += 1;
        if (s.trackAgreement && s.trackAgreement[p.track]) {
          s.trackAgreement[p.track].evaluable_total += 1;
          s.trackAgreement[p.track].reviewed_total += 1;
        }
        E.toast("已驳回提议 · 原因：" + ds.reason, "warn");
      }
      return true;
    }
    if (act === "toggle-select-all-proposals") {
      const pendingUids = s.proposals
        .filter(function (p) { return p.track === s.inboxTrack && p.status === "pending"; })
        .map(function (p) { return p.uid; });
      const allSel = pendingUids.length > 0 && pendingUids.every(function (u) { return s.selectedProposalUids.indexOf(u) >= 0; });
      if (allSel) {
        s.selectedProposalUids = s.selectedProposalUids.filter(function (u) { return pendingUids.indexOf(u) < 0; });
      } else {
        pendingUids.forEach(function (u) { if (s.selectedProposalUids.indexOf(u) < 0) s.selectedProposalUids.push(u); });
      }
      return true;
    }
    if (act === "batch-approve") { s.selectedProposalUids.slice().forEach(function (uid) { E.applyAction("approve-prop", { uid: uid, batch: true }); }); s.selectedProposalUids = []; return true; }
    if (act === "batch-reject-open") {
      E.openModal("批量选择驳回原因", `<div class="tag-row">${E.REJECT_REASONS.map(function (r) {
        return `<button type="button" class="btn btn-danger btn-sm" data-act="batch-reject-apply" data-reason="${r[0]}">${esc(r[1])}</button>`;
      }).join("")}</div>`);
      return false;
    }
    if (act === "batch-reject-apply") { s.selectedProposalUids.slice().forEach(function (uid) { E.applyAction("reject-prop", { uid: uid, reason: ds.reason, batch: true }); }); s.selectedProposalUids = []; E.closeModal(); return true; }
    if (act === "trash-exp") {
      if (s.apiMode === "live" && E.api) {
        E.api.writeExperience({ action: "retire", note_id: ds.id }).then(function (ok) { if (current() && ok) E.toast("已退居 retired 归档态", "warn"); });
        return false;
      }
      const x = s.experiences.find(function (i) { return i.id === ds.id; });
      if (x) x.status = "retired";
      E.toast("已退居 retired 归档态", "warn");
      return true;
    }
    if (act === "restore-exp") { const x = s.experiences.find(function (i) { return i.id === ds.id; }); if (x) x.status = "active"; E.toast("已恢复为 active 生效态"); return true; }
    if (act === "refresh-manual-record") { if (E.refreshExperienceEditor) E.refreshExperienceEditor(); return false; }
    if (act === "edit-manual-exp") { const note = s.experiences.find(function (x) { return x.id === ds.id; }); if (E.openExperienceEditor) E.openExperienceEditor(note); return false; }
    if (act === "open-new-exp") { E.openNewExpModal(); return false; }
    if (act === "submit-new-exp") {
      if (s.apiMode === "live" && E.submitExperienceEditor) { E.submitExperienceEditor(); return false; }
      const doc = root.document;
      const reqId = doc.getElementById("new-exp-reqid").value.trim();
      const cat = doc.getElementById("new-exp-cat").value;
      const prob = doc.getElementById("new-exp-prob").value.trim() || "新建手工结构化经验";
      const sol = doc.getElementById("new-exp-sol").value.trim() || "通过快速通道原子写入个人经验库。";
      const reus = doc.getElementById("new-exp-reus").value.trim() || "保持规范积累与定期复用。";
      const projEl = doc.getElementById("exp-edit-project");
      const proj = projEl ? String(projEl.value || "").trim() : "";
      if (s.apiMode === "live" && E.api) {
        const body = { action: "create", request_id: reqId, category: cat, kind: "procedure", problem: prob, solution: sol, reusable_experience: reus };
        if (proj) body.scope = { project: proj };
        E.api.writeExperience(body)
          .then(function (ok) { if (current() && ok) { E.closeModal(); E.toast("已签发 Ticket 写入正式经验库"); } });
        return false;
      }
      if (s.experiences.some(function (x) { return x.reqId === reqId; })) { E.toast("命中幂等键去重：仅写入一次"); E.closeModal(); return false; }
      const nid = "manual-" + Date.now().toString(16);
      const demoScope = proj ? { project: proj, mode: "手工快速录入" } : { mode: "手工快速录入" };
      s.experiences.unshift({
        id: nid, reqId: reqId, category: cat, origin: "manual", model: "manual_web", status: "active", kind: "procedure", revision: 1,
        problem: prob, solution: sol, reusable: reus,
        misbelief: "", scope: demoScope, evidenceCount: 1, betaA: 3, betaB: 0, stability: 0.85, updatedAt: "刚刚"
      });
      s.expSubtab = "list"; s.selectedExpId = nid; E.closeModal(); E.toast("经验已保存并写入经验库"); return true;
    }
    if (act === "rb-dry-run") {
      const sel = root.document && root.document.getElementById("rb-model-sel");
      if (sel) s.rollbackState.model = sel.value;
      if (s.apiMode === "live" && E.api) {
        E.api.rollbackDryRun(s.rollbackState.model).then(function (res) {
          if (!current()) return;
          if (res.status === 200 && res.data.ok) {
            s.rollbackState.plan = res.data.plan;
            const ops = (res.data.plan && res.data.plan.operations) || [];
            s.rollbackState.affected = ops.map(function (op) {
              const hit = s.experiences.find(function (e) { return e.id === op.note_id; });
              return hit || { id: op.note_id, problem: (op.action || "rollback") + " · " + op.note_id, model: s.rollbackState.model };
            });
            s.rollbackState.previewed = true;
            E.renderAll({ keepHead: true });
          } else E.toast("预演失败", "danger");
        });
        return false;
      }
      s.rollbackState.affected = s.experiences.filter(function (x) { return x.model === s.rollbackState.model && x.status === "active"; });
      s.rollbackState.previewed = true; pendingRenderOpts = { keepHead: true }; return true;
    }
    if (act === "rb-apply") {
      if (E.isProduction() && !s.rollbackState.plan) { E.toast("请先完成回滚预演，当前未执行回滚。", "warn"); return false; }
      if (s.apiMode === "live" && E.api && s.rollbackState.plan) {
        E.api.rollbackExecute(s.rollbackState.plan).then(function (res) {
          if (!current()) return;
          if (res.status === 200 && res.data.ok) {
            s.rollbackState.previewed = false; s.rollbackState.affected = []; s.rollbackState.plan = null;
            E.api.loadExperiences().then(function () { E.renderAll(); });
            E.toast("回滚执行成功", "warn");
          } else E.toast("回滚失败", "danger");
        });
        return false;
      }
      const n = s.rollbackState.affected.length;
      s.rollbackState.affected.forEach(function (a) { a.status = "retired"; });
      s.rollbackState.previewed = false; s.rollbackState.affected = [];
      E.toast("回滚执行成功：已退役 " + n + " 条受影响经验", "warn"); return true;
    }
    if (act === "toggle-r9") {
      if (s.apiMode === "live" && E.api) {
        if (s.r9Tripped) { E.api.resetCircuit("live"); }
        else { E.toast("当前实时提炼调度运行正常", "info"); }
        return false;
      }
      s.r9Tripped = !s.r9Tripped;
      E.toast(s.r9Tripped ? "已模拟触发 R9 自动成本熔断" : "已恢复增量提取调度", s.r9Tripped ? "danger" : "info");
      return true;
    }
    if (act === "toggle-proj-del") {
      const p = s.historyProjects.find(function (i) { return i.key === ds.key; });
      if (!p) return false;
      if (!p.deleted) {
        E.pendingHistoryDelete = { key: p.key, title: p.title, blocks: p.blocks, kind: p.kind, library: s.libraryCtx, state: s, ticket: E.session ? E.session.capture() : null };
        E.openModal("管理" + (p.kind === "workspace" ? "文件夹" : "项目") + " · " + p.title, `<p>将整个${p.kind === "workspace" ? "文件夹" : "项目"} <strong>${esc(p.title)}</strong> 移入回收站？</p><p>影响该分组下的 <strong>${esc(p.blocks ?? "数量未知")} 个会话片段</strong>，不是仅处理当前会话。可从回收站恢复，不会删除本地文件夹或会话原文。</p><div class="history-actions"><button type="button" class="btn" data-act="close-modal">取消</button><button type="button" class="btn btn-danger" data-act="confirm-history-delete">确认将整个分组移入回收站</button></div>`);
        return false;
      }
      if (s.apiMode === "live" && E.api) { E.api.manageHistoryProject("restore", p.key, p.title); return false; }
      if (p) { p.deleted = !p.deleted; E.toast(p.deleted ? "项目已移入回收站" : "项目已恢复正常展示"); }
      return true;
    }
    if (act === "confirm-history-delete") {
      const pending = E.pendingHistoryDelete;
      if (!pending || pending.state !== s || pending.library !== s.libraryCtx || !E.canWrite() || (pending.ticket && !E.session?.isCurrent(pending.ticket))) return false;
      const p = s.historyProjects.find(function (x) { return x.key === pending.key && !x.deleted; });
      if (!p || p.blocks !== pending.blocks || p.title !== pending.title || p.kind !== pending.kind) {
        E.pendingHistoryDelete = null; E.closeModal(); E.toast("分组信息已变化，请重新打开管理窗口。", "warn"); return false;
      }
      E.pendingHistoryDelete = null; E.closeModal();
      if (s.apiMode === "live" && E.api) E.api.manageHistoryProject("delete", p.key, p.title);
      else { p.deleted = true; return true; }
      return false;
    }
    if (act === "promote-cat") { const c = s.categoriesEvo.find(function (i) { return i.category === ds.cat; }); if (c) { c.mode = c.mode === "review" ? "partial" : "auto"; E.toast(c.category + " 已推进至 " + c.mode); } return true; }
    if (act === "demote-cat") { const c = s.categoriesEvo.find(function (i) { return i.category === ds.cat; }); if (c) { c.mode = "review"; c.liveConcordance = 0.72; E.toast(c.category + " 一致率回落，已退回人工审阅", "danger"); } return true; }
    if (act === "toggle-dormant") { const x = s.experiences.find(function (i) { return i.id === ds.id; }); if (x) { x.status = x.status === "retired" ? "active" : "retired"; E.toast("已切换状态为 " + x.status); } return true; }
    if (act === "publish-handbook") { s.handbookPublishedCount += 1; E.toast("已发布更新至 " + s.handbookTarget + " (#" + s.handbookPublishedCount + ")"); return true; }
    if (act === "habit-confirm") { const h = s.habits.find(function (i) { return i.id === ds.id; }); if (h) h.status = "active"; E.toast("已采纳为个人工程习惯"); return true; }
    if (act === "habit-dismiss") { const h = s.habits.find(function (i) { return i.id === ds.id; }); if (h) h.status = "dismissed"; return true; }
    if (act === "err-preset") { s.errorInput = ds.text; pendingRenderOpts = { keepHead: true }; return true; }
    if (act === "skill-filter") { s.skillFilter = ds.val; pendingRenderOpts = { keepHead: true }; return true; }
    if (act === "eval-skill") { const k = s.skills.find(function (i) { return i.id === ds.id; }); if (k) { k.evalReport = { sessions: 10, errorDropPct: -72, tokenSavePct: 31 }; E.toast("反事实回放评测完成：报错率 -72%，Token 节省 +31%"); } return true; }
    if (act === "skill-stage") { const k = s.skills.find(function (i) { return i.id === ds.id; }); if (k) { k.lifecycle = ds.next; E.toast("Skill 状态已更新为 " + ds.next); } return true; }
    if (act === "toggle-user") {
      const u = s.controlUsers.find(function (i) { return i.id === ds.id; });
      if (s.apiMode === "live" && E.api && u) { E.api.postControlAction({ action: "update_user", id: u.id, enabled: !u.enabled, revision: u.revision }); return false; }
      if (u) { u.enabled = !u.enabled; if (!u.enabled) u.activeSessions = 0; E.toast(u.enabled ? "成员已启用" : "成员已停用并吊销会话", "warn"); }
      return true;
    }
    if (act === "toggle-grant") {
      const g = s.grants[Number(ds.idx)];
      if (s.apiMode === "live" && E.api && g) {
        const nextHist = ds.field === "historyRead" ? !g.historyRead : g.historyRead;
        const nextExp = ds.field === "experienceRead" ? !g.experienceRead : g.experienceRead;
        E.api.postControlAction({ action: "set_grant", viewer_id: g.viewer, owner_id: g.owner, history_read: nextHist, experience_read: nextExp, revision: g.revision });
        return false;
      }
      if (g) { g[ds.field] = !g[ds.field]; g.revision += 1; }
      return true;
    }
    if (act === "cmd-jump") { E.closeModal(); return E.applyAction("goto-tab", ds); }
    if (act === "hist-toggle-recalled") {
      s.histOnlyRecalled = !s.histOnlyRecalled;
      return true;
    }
    if (act === "hist-toggle-recall-context") {
      s.histRecallContextOnly = !s.histRecallContextOnly;
      pendingRenderOpts = { onlyDetail: true };
      return true;
    }
    if (act === "hist-recall-drawer-filter") {
      s.histRecallDrawerFilter = ds.val || "all";
      if (typeof E.refreshHistoryRecallDrawer === "function") E.refreshHistoryRecallDrawer();
      return false;
    }
    function focusInlineRecallCard(targetId) {
      const doc = root.document;
      if (!doc || !targetId) return;
      doc.querySelectorAll(".hist-recall-card-focus").forEach(function (el) { el.classList.remove("hist-recall-card-focus"); });
      const card = doc.getElementById("hist-recall-" + targetId);
      if (card) {
        card.classList.add("hist-recall-card-focus");
        if (typeof card.scrollIntoView === "function") card.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }
    if (act === "hist-recall-step") {
      const block = (s.historyBlocks || []).find(function (b) { return b.id === (ds.id || s.selectedBlockId); });
      const recalls = Array.isArray(block && block.experienceRecalls) ? block.experienceRecalls : [];
      if (!recalls.length) return false;
      const curIdx = s.histFocusRecallId
        ? recalls.findIndex(function (r) { return Number(r.id) === Number(s.histFocusRecallId); })
        : -1;
      const dir = ds.dir === "-1" ? -1 : 1;
      const nextIdx = curIdx < 0
        ? (dir < 0 ? recalls.length - 1 : 0)
        : (curIdx + dir + recalls.length) % recalls.length;
      const targetId = Number(recalls[nextIdx].id);
      s.histFocusRecallId = targetId;
      if (s.apiMode === "live" && E.api && typeof E.api.ensureHistoryRecallLoaded === "function") {
        E.api.ensureHistoryRecallLoaded(block.id, targetId).then(function (placed) {
          if (!current()) return;
          E.renderAll({ onlyDetail: true, focusRecall: placed });
          focusInlineRecallCard(targetId);
          if (!placed) E.toast("该召回所在轮次暂无精确时间戳，可在「召回目录」核对", "info");
        });
        return false;
      }
      E.renderAll({ onlyDetail: true });
      focusInlineRecallCard(targetId);
      return false;
    }
    if (act === "jump-history-recall" || act === "scroll-history-recall") {
      const targetId = Number(ds.id);
      if (!targetId) return false;
      if (act === "jump-history-recall") E.closeDrawer();
      s.histFocusRecallId = targetId;
      const block = (s.historyBlocks || []).find(function (b) { return b.id === s.selectedBlockId; });
      if (block && s.apiMode === "live" && E.api && typeof E.api.ensureHistoryRecallLoaded === "function") {
        E.api.ensureHistoryRecallLoaded(block.id, targetId).then(function (placed) {
          if (!current()) return;
          E.renderAll({ onlyDetail: true, focusRecall: placed });
          focusInlineRecallCard(targetId);
          if (!placed) E.toast("原消息缺少独立时间戳，请点击工具栏右侧或折叠区查看", "info");
        });
        return false;
      }
      E.renderAll({ onlyDetail: true });
      focusInlineRecallCard(targetId);
      return false;
    }
    if (act === "hist-load-all-recalls") {
      const bid = ds.id || s.selectedBlockId;
      if (s.apiMode === "live" && E.api && typeof E.api.loadRemainingHistoryRecalls === "function" && bid) {
        E.api.loadRemainingHistoryRecalls(bid).then(function () {
          if (current()) E.renderAll({ onlyDetail: true });
        });
      }
      return false;
    }
    if (act === "open-delivery-session") {
      if (s.apiMode === "live" && E.api && typeof E.api.openHistorySession === "function") {
        E.closeModal();
        E.closeDrawer();
        E.toast("正在定位当时会话…", "info");
        E.api.openHistorySession(ds.session || "", ds.project || "", ds.impressionId || "", ds.historyOwner).then(function (r) {
          if (!current() || !r) return;
          if (!r.found) E.toast("历史归档中暂未找到该会话（可能尚未同步归档或来自未接入归档的客户端）", "warn");
        });
      }
      return false;
    }
    if (act === "rate-delivery") {
      if (!E.canWrite() || s.apiMode !== "live" || !E.api) return false;
      const impId = Number(ds.id);
      if (!impId) return false;
      const doc = root.document;
      const noteEl = doc && ((ds.noteInput && doc.getElementById(ds.noteInput)) || doc.getElementById("delivery-note-" + impId) || doc.getElementById("hist-delivery-note-" + impId) || doc.getElementById("hist-summary-note-" + impId));
      const noteText = noteEl ? noteEl.value.trim() : "";
      E.api.submitDeliveryFeedback(impId, ds.verdict || "", noteText).then(function (res) {
        if (!current() || !res) return;
        if (!res.ok) { E.toast("校准保存失败：" + (res.error || "未知错误"), "danger"); return; }
        if (res.item && typeof E.updateDeliveryRow === "function") E.updateDeliveryRow(res.item);
        E.toast("已保存你的反馈校准" + (res.confidence_updated ? "，经验置信度已同步更新" : ""));
      });
      return false;
    }
    if (act === "ai-review-delivery") {
      if (!E.canWrite() || s.apiMode !== "live" || !E.api) return false;
      const impId = Number(ds.id);
      if (!impId) return false;
      E.toast("正在调用轻量模型复核本次对话片段…", "info");
      E.api.aiReviewDelivery(impId, ds.force === "1").then(function (res) {
        if (!current() || !res) return;
        if (!res.ok) { E.toast("AI 复核未完成：" + (res.error || "未知错误"), "warn"); return; }
        if (res.item && typeof E.updateDeliveryRow === "function") E.updateDeliveryRow(res.item);
        E.toast("AI 语义复核完成（仅供参考，可随时点击上方按钮人工校准）");
      });
      return false;
    }
    if (act === "open-cmd") { E.openCmdPalette(); return false; }
    if (act === "reset-demo") { clearRecallStage(); E.state = E.createInitialState(); E.closeDrawer(); E.toast("演示状态已恢复默认"); return true; }
    if (act.indexOf("pm-") === 0 && typeof E.handleProjectManagerAction === "function") {
      return E.handleProjectManagerAction(act, ds, function (opts) { pendingRenderOpts = opts; });
    }
    if (act.indexOf("team-") === 0 && typeof E.handleTeamAccessAction === "function") {
      return E.handleTeamAccessAction(act, ds);
    }
    if (act.indexOf("open-") === 0) { if (E.openL3Drawer) E.openL3Drawer(act, ds); return false; }
    return false;
  };

  E.bindEvents = function () {
    const doc = root.document;
    if (!doc) return;
    if (E.searchableSelect && typeof E.searchableSelect.bindEvents === "function") {
      E.searchableSelect.bindEvents();
      E.searchableSelect.registerHandler("bf-scope-val", function (val) {
        E.state.backfillScopeVal = val;
        E.renderAll({ keepHead: true });
      });
    }
    doc.addEventListener("animationend", function (ev) {
      if (ev.animationName === "overlay-scrim-out") ev.target.classList.remove("overlay-releasing");
    });
    doc.addEventListener("click", function (ev) {
      if (ev.target?.id === topOverlay() + "-backdrop") {
        if (topOverlay() === "drawer") E.closeDrawer(); else E.closeModal();
        return;
      }
      const utilities = doc.querySelector(".topbar-utilities[open]");
      if (utilities && !topOverlay() && !utilities.contains(ev.target)) utilities.open = false;
      if (ev.target && ev.target.classList && (ev.target.classList.contains("prop-check") || ev.target.classList.contains("attr-left-chk"))) return;
      const el = ev.target.closest("[data-act]");
      if (!el) return;
      if (el.tagName === "A") ev.preventDefault();
      if (E.applyAction(el.getAttribute("data-act"), el.dataset || {})) E.renderAll();
    });
    doc.addEventListener("change", function (ev) {
      const s = E.state;
      const t = ev.target;
      if (t.dataset?.recallFilter) {
        if (E.applyAction("recall-filter", {key: t.dataset.recallFilter, value: t.value})) E.renderAll();
        return;
      }
      if (t.id === "ctx-lib-sel") {
        if (E.session && !E.session.isReady()) return;
        if (s.apiMode === "live" && E.api) { E.api.switchLibrary(t.value); return; }
        s.libraryCtx = t.value;
        E.toast("切换视角：" + t.options[t.selectedIndex].text);
        E.renderAll();
      }
      else if (t.id === "theme-preset") { s.theme = t.value; E.renderAll(); }
      else if (t.id === "stage-filter-sel") { s.stageFilter = t.value; E.renderAll(); }
      else if (t.id === "chk-shadow-mode") { s.shadowMode = t.checked; E.renderAll({ onlyDetail: true }); }
      else if (t.classList.contains("prop-check")) {
        const uid = t.getAttribute("data-uid");
        if (t.checked && s.selectedProposalUids.indexOf(uid) < 0) s.selectedProposalUids.push(uid);
        else s.selectedProposalUids = s.selectedProposalUids.filter(function (i) { return i !== uid; });
        E.renderAll();
      }
      else if (t.id === "exp-f-project") { s.expFilters.project = t.value || "all"; s.expOffset = 0; if (s.apiMode === "live" && E.api) E.api.loadExperiences().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "exp-f-origin") { s.expFilters.origin = t.value; s.expOffset = 0; if (s.apiMode === "live" && E.api) E.api.loadExperiences().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "exp-f-status") { s.expFilters.status = t.value; s.expOffset = 0; if (s.apiMode === "live" && E.api) E.api.loadExperiences().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "exp-f-sort") { s.expFilters.sort = t.value; s.expOffset = 0; if (s.apiMode === "live" && E.api) E.api.loadExperiences().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "int-f-track") { s.intFilters.track = t.value; if (s.apiMode === "live" && E.api) E.api.loadInterceptions().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "int-f-cat") { s.intFilters.category = t.value; if (s.apiMode === "live" && E.api) E.api.loadInterceptions().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "int-f-q") { s.intFilters.q = t.value; if (s.apiMode === "live" && E.api) E.api.loadInterceptions().then(function () { E.renderAll({ keepHead: true }); }); else E.renderAll({ keepHead: true }); }
      else if (t.id === "bf-scope-mode") { s.backfillScopeMode = t.value; s.backfillScopeVal = t.value === "month" ? "2026-10" : "evolvmem-pg-prod"; E.renderAll({ keepHead: true }); }
      else if (t.id === "bf-scope-val") { s.backfillScopeVal = t.value; E.renderAll({ keepHead: true }); }
      else if (t.id === "hist-proj-sel") { s.selectedProjectKey = t.value; if (s.apiMode === "live" && E.api) E.api.loadHistory().then(function () { E.renderAll(); }); else E.renderAll(); }
      else if (t.id === "hist-search-range") {
        s.histSearchRange = t.value;
        s.histSearchProjectFilter = "";
        s.histGlobalSearchBlocks = null;
        s.histGlobalSearchProjects = null;
        s.histSearching = !!(s.histQuery || "").trim();
        E.renderAll({ resetListScroll: true, resetProjScroll: true });
        if (s.apiMode === "live" && E.api) {
          E.api.loadHistory({ searchOnly: true }).then(function () {
            if (E.state.route === "history") E.renderAll({ resetListScroll: true, resetProjScroll: true });
          });
        }
      }
      else if (t.id === "hist-db-sel") { s.histDb = t.value; E.renderAll(); }
      else if (t.id === "hb-target") { s.handbookTarget = t.value; E.renderAll({ keepHead: true }); }
      else if (t.id === "hb-project-live" || t.id === "hb-file-live") E.handbook.select(t.id === "hb-project-live" ? "project" : "filename", t.value);
      else if (t.id === "pb-note") E.pitfallBinding.select(t.dataset.token, t.value);
      else if (t.classList.contains("hb-chk")) {
        const b = s.handbookBlocks.find(function (i) { return i.id === t.getAttribute("data-id"); });
        if (b) { b.selected = t.checked; E.renderAll({ keepHead: true }); }
      }
      else if (t.classList.contains("attr-left-chk")) {
        const k = t.getAttribute("data-key");
        if (k) {
          const cur = new Set(s.attrSelectedKeys || []);
          if (t.checked) cur.add(k); else cur.delete(k);
          s.attrSelectedKeys = Array.from(cur);
          const card = t.closest(".attr-drag-card");
          if (card) card.classList.toggle("is-selected", t.checked);
          if (typeof E.refreshAttributionLeftPane === "function") {
            const leftTop = doc.getElementById("attr-left-list")?.scrollTop || 0;
            E.refreshAttributionLeftPane();
            const nl = doc.getElementById("attr-left-list");
            if (nl) nl.scrollTop = leftTop;
          }
        }
      }
    });
    var _histTimer = null;
    var _histMemTimer = null;
    function runHistorySearchNow() {
      clearTimeout(_histTimer);
      _histTimer = null;
      const s = E.state;
      s.histSearchProjectFilter = "";
      s.histGlobalSearchBlocks = null;
      s.histGlobalSearchProjects = null;
      if (s.apiMode === "live" && E.api) {
        if ((s.histQuery || "").trim()) {
          s.histSearching = true;
          E.renderAll();
        }
        E.api.loadHistory({ searchOnly: true }).then(function () {
          if (E.state.route === "history") E.renderAll({ resetListScroll: true, resetProjScroll: true });
        });
      } else {
        E.renderAll({ resetListScroll: true, resetProjScroll: true });
      }
    }
    function handleCommittedInput(t) {
      const s = E.state;
      if (!t) return;
      if (t.id === "recall-stage-q") {
        const st = s.recallStageDrawer;
        if (!st?.open) return;
        st.q = t.value;
        st.searchEdited = true;
        // Invalidate older requests immediately, not just when the debounce fires.
        st.request = (st.request || 0) + 1;
        st.loading = true;
        clearTimeout(recallStageSearchTimer);
        recallStageSearchTimer = setTimeout(() => {
          recallStageSearchTimer = null;
          if (E.state === s && s.recallStageDrawer === st && st.open && s.route === "recall-analytics") E.reloadRecallStageDrawer();
        }, 280);
        return;
      }
      if (t.id === "recall-f-q") {
        s.recallFilters.q = t.value;
        if (s.apiMode === "live") E.api.scheduleRecallSearch();
        else E.renderAll();
        return;
      }
      if (t.dataset && t.dataset.reviewNote) {
        const p = s.proposals.find(function (x) { return x.uid === t.dataset.reviewNote; });
        if (p) p.reasonDraft = t.value;
      }
      else if (t.id === "exp-f-q") { s.expFilters.q = t.value; if (s.apiMode === "live" && E.api) E.api.scheduleExperienceSearch(); else E.renderAll({ keepHead: true }); }
      else if (t.id === "int-f-q") { s.intFilters.q = t.value; E.renderAll({ keepHead: true }); }
      else if (t.id === "hist-side-proj-q") {
        s.histSideProjQuery = t.value;
        const projScroll = doc.getElementById("history-proj-scroll");
        if (projScroll && typeof doc.createElement === "function") {
          const tpl = doc.createElement("template");
          tpl.innerHTML = E.views.history();
          const fresh = tpl.content.getElementById("history-proj-scroll");
          if (fresh) projScroll.innerHTML = fresh.innerHTML;
        } else {
          E.renderAll();
        }
      }
      else if (t.id === "hist-q") {
        s.histQuery = t.value;
        if (s.apiMode === "live" && E.api) {
          clearTimeout(_histTimer);
          _histTimer = setTimeout(runHistorySearchNow, 280);
        } else {
          E.renderAll();
        }
      }
      else if (t.id === "dormant-slider") { s.dormantSlider = Number(t.value); E.renderAll({ keepHead: true }); }
      else if (t.id === "err-tester-input") { s.errorInput = t.value; E.renderAll({ keepHead: true }); }
      else if (t.id === "attr-left-q") {
        s.attrLeftQuery = t.value;
        if (typeof E.refreshAttributionLeftPane === "function") E.refreshAttributionLeftPane();
      }
      else if (t.id === "attr-right-q") {
        s.attrRightQuery = t.value;
        if (typeof E.refreshAttributionRightPane === "function") E.refreshAttributionRightPane();
      }
      else if (t.id === "attr-scan-q") {
        s.attrScanQuery = t.value;
      }
      else if (t.id === "hist-mem-q") {
        s.histMemQuery = t.value;
        if (s.apiMode === "live" && E.api && typeof E.api.loadProjectMemories === "function") {
          clearTimeout(_histMemTimer);
          _histMemTimer = setTimeout(function () {
            _histMemTimer = null;
            E.api.loadProjectMemories(false).then(function () {
              if (E.state.route === "history") E.renderAll();
            });
          }, 280);
        }
      }
      else if (t.id === "cmd-search-input") {
        const results = doc.getElementById("cmd-search-results");
        if (results) results.innerHTML = commandResults(t.value);
      }
    }
    doc.addEventListener("compositionstart", function (ev) {
      const t = ev && ev.target;
      if (t && typeof t === "object") composingTargets.add(t);
    });
    doc.addEventListener("compositionend", function (ev) {
      const t = ev && ev.target;
      if (!t || typeof t !== "object") return;
      composingTargets.delete(t);
      lastCompositionCommit.set(t, { value: t.value, ts: Date.now() });
      handleCommittedInput(t);
    });
    doc.addEventListener("input", function (ev) {
      const t = ev && ev.target;
      if (!t) return;
      if (ev.isComposing || (typeof t === "object" && composingTargets.has(t))) return;
      if (typeof t === "object") {
        const last = lastCompositionCommit.get(t);
        if (last) {
          lastCompositionCommit.delete(t);
          if (last.value === t.value && (Date.now() - last.ts) < 50) return;
        }
      }
      handleCommittedInput(t);
    });
    function syncStarDockPreview(starEl) {
      if (!starEl || E.state.route !== "overview") return;
      const expId = starEl.getAttribute("data-star-hover");
      if (!expId || E.state.overviewHoveredStarId === expId) return;
      E.state.overviewHoveredStarId = expId;
      const pool = (Array.isArray(E.state.overviewNotes) && E.state.overviewNotes.length) ? E.state.overviewNotes : E.state.experiences;
      const note = (pool || []).find(function (x) { return x.id === expId; });
      const dock = doc.getElementById("star-dock");
      if (dock && note && E.renderLiveStarDockInner) {
        dock.innerHTML = E.renderLiveStarDockInner(note, E.state.liveMetrics?.active_notes || 0);
      }
      doc.querySelectorAll(".observatory-svg .star-node").forEach(function (node) {
        const hit = node.getAttribute("data-star-hover") === expId;
        const halo = node.querySelector(".star-halo");
        const ring = node.querySelector(".star-ring");
        if (halo) halo.setAttribute("opacity", hit ? "0.28" : "0");
        if (ring) ring.setAttribute("opacity", hit ? "0.8" : "0");
      });
    }
    doc.addEventListener("toggle", function (ev) {
      if (ev.target && ev.target.id === "ra-tuning-panel") {
        E.state.recallTuningOpen = !!ev.target.open;
      }
    }, true);
    doc.addEventListener("mouseover", function (ev) {
      const star = ev.target && ev.target.closest ? ev.target.closest("[data-star-hover]") : null;
      if (star) syncStarDockPreview(star);
    });
    doc.addEventListener("focusin", function (ev) {
      const star = ev.target && ev.target.closest ? ev.target.closest("[data-star-hover]") : null;
      if (star) syncStarDockPreview(star);
    });
    if (typeof E.bindAttributionWorkbenchDnD === "function") E.bindAttributionWorkbenchDnD();
    if (typeof E.bindProjectManagerEvents === "function") E.bindProjectManagerEvents();
    if (typeof E.bindProjectSessionModalEvents === "function") E.bindProjectSessionModalEvents();
    doc.addEventListener("keydown", function (ev) {
      if (ev.defaultPrevented || ev.isComposing || (ev.target && typeof ev.target === "object" && composingTargets.has(ev.target))) return;
      if (ev.key === "Enter" && ev.target && ev.target.id === "hist-q") {
        ev.preventDefault();
        E.state.histQuery = ev.target.value;
        runHistorySearchNow();
        return;
      }
      if ((ev.key === "Enter" || ev.key === " ") && ev.target && ev.target.matches && ev.target.matches(".star-node[data-act='click-star']")) {
        ev.preventDefault();
        if (E.applyAction("click-star", ev.target.dataset || {})) E.renderAll();
        return;
      }
      const kind = topOverlay();
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        if ((!E.session || (E.session.isReady() && E.session.dataReady)) && (kind !== "modal" || doc.getElementById("cmd-search-input"))) {
          ev.preventDefault(); E.openCmdPalette();
        }
        return;
      }
      if (!kind) {
        const utilities = ev.key === "Escape" && doc.querySelector(".topbar-utilities[open]");
        if (utilities) { ev.preventDefault(); utilities.open = false; utilities.querySelector("summary")?.focus(); return; }
        if (ev.key === "Escape" && E.state.route === "recall-analytics" && E.state.recallStageDrawer?.open &&
            !["INPUT", "TEXTAREA", "SELECT"].includes(doc.activeElement?.tagName)) {
          ev.preventDefault();
          if (E.applyAction("close-recall-stage", {})) E.renderAll();
        }
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        if (kind === "modal") E.closeModal(); else E.closeDrawer();
        return;
      }
      if ((ev.key === "Enter" || ev.key === "ArrowDown") && doc.activeElement?.id === "cmd-search-input") {
        const result = doc.getElementById("cmd-search-results")?.querySelector('[data-act="cmd-jump"]');
        if (result) { ev.preventDefault(); if (ev.key === "Enter") result.click(); else result.focus(); }
        return;
      }
      if (ev.key !== "Tab") return;
      const found = dialogFocusables(kind);
      const index = found.items.indexOf(doc.activeElement);
      if (index < 0 || (ev.shiftKey ? index === 0 : index === found.items.length - 1)) {
        ev.preventDefault();
        ((ev.shiftKey ? found.items.at(-1) : found.items[0]) || found.dialog)?.focus();
      }
    });
  };

  if (typeof root.document !== "undefined") {
    root.document.addEventListener("DOMContentLoaded", function () {
      const h = (root.location && root.location.hash || "").replace("#", "");
      if (h && E.MODULES.some(function (m) { return m.id === h; })) E.applyAction("goto-tab", { route: h });
      E.bindEvents();
      if (root.ResizeObserver) {
        const doc = root.document;
        const bar = doc.querySelector(".topbar");
        if (bar) new root.ResizeObserver(function () { doc.documentElement.style.setProperty("--history-topbar-height", bar.getBoundingClientRect().height + "px"); }).observe(bar);
      }
      E.renderAll();
      if (E.api && E.api.bootstrap) E.api.bootstrap();
      root.setInterval(function () {
        if (E.state.sessionRemainingSec > 0) E.state.sessionRemainingSec -= 1;
        const el = root.document.getElementById("diag-sess-remain");
        if (el) el.textContent = formatRemain(E.state.sessionRemainingSec);
      }, 1000);
    });
    root.addEventListener("hashchange", function () {
      if (E.session && (!E.session.isReady() || !E.session.dataReady)) return;
      const h = root.location.hash.replace(/^#/, "") || "overview";
      if (h !== E.state.route && E.MODULES.some(function (m) { return m.id === h; })) {
        if (E.applyAction("goto-tab", { route: h, fromHash: true })) E.renderAll();
      }
      E.session?.save();
    });
  }
})(typeof window !== "undefined" ? window : globalThis);
