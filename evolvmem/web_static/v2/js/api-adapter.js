/* EvolvMem Web Console v2 — Dual-Mode Live HTTP (/api/console-v2/*) & Offline Sandbox Adapter */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});

  function canProbeServer() {
    if (typeof root.fetch !== "function" || !root.location) return false;
    return root.location.protocol === "http:" || root.location.protocol === "https:";
  }

  function qs(obj) {
    const pairs = [];
    Object.keys(obj || {}).forEach(function (k) {
      const v = obj[k];
      if (v !== undefined && v !== null && v !== "") {
        pairs.push(encodeURIComponent(k) + "=" + encodeURIComponent(String(v)));
      }
    });
    return pairs.length ? "?" + pairs.join("&") : "";
  }

  function viewKey() { return E.state.libraryCtx + ":" + (E.state.libraryEpoch || 0); }
  let experienceEpoch = 0, experienceTimer = null, historyEpoch = 0, evolutionEpoch = 0;
  let lastHistoryProjectsKey = "";
  let inboxEpoch = 0;
  let recallEpoch = 0, recallTimer = null;
  const reviewSubmissions = new Map();
  function historySignature(){const s=E.state;return JSON.stringify([viewKey(),s.histGrouping,s.histIncludeChildren,s.histScope,s.histQuery,s.selectedProjectKey,s.histSearchRange,s.histSearchProjectFilter || "",s.histDateFrom,s.histDateTo]);}
  function historyDateQuery(){return {date_from:E.state.histDateFrom || "",date_to:E.state.histDateTo || ""};}
  function experienceSignature() { return JSON.stringify([viewKey(), E.state.expFilters, E.state.expOffset || 0]); }
  function clearLiveData() {
    ++recallEpoch;
    clearTimeout(recallTimer);
    E.cancelRecallStageSearch?.();
    if (E.state.selectedRecallChainId != null) E.closeModal?.();
    E.state.liveRecallAnalytics = E.state.recallChainDetail = E.state.selectedRecallChainId = E.state.recallStageDrawer = null;
    E.state.recallLoading = E.state.recallChainLoading = false;
    inboxEpoch++;
    E.state.inboxCursors = []; E.state.inboxNext = null; E.state.inboxView = "actionable"; E.state.revealedProposal = null;
    E.state.expTotal = null; E.state.expCategoryCounts = null; E.state.expDiagnostics = null; E.state.expLoading = false; E.state.expOffset = 0;
    E.state.expProjects = []; E.state.expUnscopedCount = 0; E.state.expProjectCatalog = [];
    E.state.overviewHoveredStarId = null; E.state.overviewNotes = []; E.state.overviewReputation = []; E.state.overviewCircuits = [];
    E.state.histAttributionRules = null; E.state.attrSelectedKeys = []; E.state.attrPendingDrop = null;
    E.state.attrScanData = null; E.state.histMemoriesData = null; E.state.teamAccess = null;
    E.state.histSearchMeta = null; E.state.histSearching = false; E.state.histSearchProjectFilter = "";
    E.state.histGlobalSearchBlocks = null; E.state.histGlobalSearchProjects = null; lastHistoryProjectsKey = "";
    if (typeof E.clearLiveData === "function") { E.clearLiveData(); return; }
    Object.keys(E.state).forEach(function (key) { if (Array.isArray(E.state[key]) && key !== "availableLibraries") E.state[key] = []; });
    ["liveMetrics", "liveEvolution", "livePipeline", "liveHistory", "liveControl"].forEach(function (key) { E.state[key] = null; });
  }
  async function req(method, path, body, valid, options) {
    const scope = requestContext();
    const opts = { method: method, credentials: "same-origin", headers: {} };
    if (method === "POST") {
      opts.headers["Content-Type"] = "application/json";
      if (E.state.csrfToken) opts.headers["X-CSRF-Token"] = E.state.csrfToken;
      opts.body = JSON.stringify(body || {});
    }
    let result;
    try {
      if (E.session) result = await E.session.request(method, "/api/console-v2" + path, body, valid, options);
      else {
        const resp = await root.fetch("/api/console-v2" + path, opts);
        let data;
        try { data = await resp.json(); } catch (_e) { data = { ok: false, error: "invalid_json" }; }
        result = { status: resp.status, data: data };
      }
    } catch (_err) { result = { status: 0, data: { ok: false, error: "network_unavailable" } }; }
    if (!currentRequest(scope) || (valid && !valid())) return { status: 409, data: { ok: false, error: "stale_view" } };
    if (!result || !result.data || typeof result.data !== "object") result = { status: result ? result.status : 0, data: { ok: false, error: "invalid_json" } };
    if (result.status === 409 && ["stale_response", "stale_view", "session_not_ready"].includes(result.data.error)) return result;
    if (method === "GET" && /^\/history(?:\?|$)/.test(path) && result.data.pg_connected === false) result = {status:503,data:{...result.data,ok:false,error:result.data.detail || "history_database_unavailable"}};
    if (method === "GET" && (result.status !== 200 || !result.data.ok) &&
        (!(options && options.preserveOnError) || [401,403].includes(result.status))) {
      clearLiveData();
      if (result.status === 401) { E.state.simMode = "sso_login"; E.state.csrfToken = ""; }
      else E.state.apiError = "读取 " + path.split("?")[0] + " 失败（" + (result.data.error || result.status) + "）。请重新加载。";
      E.renderAll();
    }
    return result;
  }
  function requestContext(){return {state:E.state,view:viewKey(),session:E.session || null,ticket:E.session?E.session.capture():null};}
  function currentRequest(scope){return !!scope && scope.state===E.state && scope.view===viewKey() && (!scope.ticket || (scope.session===E.session && E.session.isCurrent(scope.ticket)));}
  function pitfallRequest(method, params, valid) {
    if (typeof valid !== 'function' || !valid()) return Promise.resolve({status:409,data:{ok:false,error:'stale_view'}});
    if (method === 'GET') return req(method, '/pitfall-binding' + qs(params), undefined, valid, {preserveOnError:true});
    return req(method, '/pitfall-binding', params, valid);
  }

  function historyRelations(block) {
    const meta={};
    if (typeof block.display_title==='string' && block.display_title.trim()) meta.displayTitle=block.display_title;
    if (block.thread_kind) meta.threadKind=block.thread_kind;
    if ('parent_block_id' in block) meta.parentBlockId=block.parent_block_id;
    if (typeof block.native_session_id==='string') meta.nativeSessionId=block.native_session_id;
    if (typeof block.parent_session_id==='string') meta.parentSessionId=block.parent_session_id;
    if (Array.isArray(block.child_blocks)) {
      const seen=new Set();
      meta.children=block.child_blocks.filter(child=>{
        if (!child || typeof child.block_id!=='string' || !child.block_id || seen.has(child.block_id)) return false;
        seen.add(child.block_id); return true;
      }).map(child=>({id:child.block_id,title:child.display_title || child.title || ''}));
    }
    return meta;
  }
  function historyMetadata(block) {
    const count = value => Number.isInteger(value) && value >= 0 ? value : null;
    return {
      firstAt: block.observed_first_at ?? null,
      lastAt: block.observed_last_at ?? null,
      turns: count(block.turn_count),
      messageCount: count(block.message_count),
      timeBasis: block.time_basis || null,
      recallSummary: block.recall_summary && typeof block.recall_summary === "object" ? block.recall_summary : null,
      ...historyRelations(block),
    };
  }

  function recomputeRecallSummary(recalls) {
    if (!Array.isArray(recalls) || !recalls.length) return null;
    const notes = new Set();
    const out = {
      delivered_count: recalls.length,
      unique_notes: 0,
      adopted_count: 0,
      success_count: 0,
      failure_count: 0,
      not_used_count: 0,
      inapplicable_count: 0,
      unknown_count: 0,
    };
    recalls.forEach(function (r) {
      if (r && r.note_id) notes.add(r.note_id);
      const ad = r && r.adoption;
      const oc = r && r.outcome;
      if (ad === "used") {
        out.adopted_count += 1;
        if (oc === "success") out.success_count += 1;
        else if (oc === "failure") out.failure_count += 1;
      } else if (ad === "not_used") {
        out.not_used_count += 1;
      } else if (ad === "inapplicable") {
        out.inapplicable_count += 1;
      } else {
        out.unknown_count += 1;
      }
    });
    out.unique_notes = notes.size;
    return out;
  }

  function syncHistoryRecallItem(updatedItem) {
    if (!updatedItem || !updatedItem.id) return false;
    let touched = false;
    (E.state.historyBlocks || []).forEach(function (blk) {
      if (!Array.isArray(blk.experienceRecalls)) return;
      const idx = blk.experienceRecalls.findIndex(function (r) { return Number(r.id) === Number(updatedItem.id); });
      if (idx < 0) return;
      blk.experienceRecalls[idx] = Object.assign({}, blk.experienceRecalls[idx], updatedItem);
      blk.recallSummary = recomputeRecallSummary(blk.experienceRecalls);
      touched = true;
    });
    if (touched && typeof root.document !== "undefined" && root.document.getElementById("hist-recall-drawer") && typeof E.refreshHistoryRecallDrawer === "function") {
      E.refreshHistoryRecallDrawer();
    }
    return touched;
  }

  // The server binds translations to an exact SKILL.md. For entries without one,
  // show a short UI label, never a previous version's translated instructions.
  const skillLabels = new Map([
    ["Microsoft Playwright CLI", ["Playwright 浏览器自动化", "Automate browser interactions", "自动操作浏览器、测试网页并运行 Playwright 用例。"]],
    ["Vercel React Best Practices", ["Vercel React 性能指南", "React and Next.js performance", "用于编写和审查 React、Next.js 代码，改善加载与渲染性能。"]],
    ["bluewhale-data-capture", ["蓝鲸竞品数据采集", "Capture and validate competitor", "采集并校验竞品列表和详情页数据。"]],
    ["browser-lifecycle", ["浏览器生命周期管理", "Enforce strict lifecycle", "隔离自动化浏览器，结束任务后关闭并检查残留进程。"]],
    ["eli5", ["通俗讲解", "Explain any topic", "根据读者的基础讲解概念、代码和报错。"]],
    ["create-statusline", ["创建终端状态栏", "Build and enable a custom", "为 Codex 命令行配置底部状态栏。"]],
    ["match-settings-to-the-task", ["按任务调整设置", "Adjust your own Codex", "根据任务对速度、深度和并行工作的需求调整 Codex 设置。"]],
    ["openai-docs", ["OpenAI 开发文档", "API first-timers", "查询 OpenAI API 入门资料和 Codex 使用说明。"]],
    ["dashboard-design", ["数据看板设计", "Clean, honest dashboard", "设计网页与 SwiftUI 的指标卡、图表和数据看板。"]],
    ["impeccable", ["界面设计与优化", "Use when the user wants to design", "设计、评估并改进网页布局、交互和动效。"]],
    ["logo-design", ["品牌标志设计", "Professional logo", "从品牌需求、图形构思到标志文件交付。"]],
    ["reverse-engineer-anything", ["软件逆向分析", "Reverse engineer native", "分析程序、软件包与浏览器应用的结构和运行行为。"]],
    ["unslop-ui", ["界面精简", "Strip AI-generated UI", "精简文案、冗余装饰和图表中的干扰元素。"]],
    ["oil-ui", ["界面与交互设计", "UI/UX design skill", "辅助设计网页和应用的界面与交互。"]],
    ["oil-motion-effect", ["界面动效设计"]],
    ["evolvmem-memory", ["EvolvMem 记忆与续接"]],
    ["mercado-ad-msku-allocation", ["美客多广告费分摊"]],
    ["overseas-storage-fees", ["海外仓储费核算"]],
    ["platform-inventory-orchestrator", ["多平台库存同步"]],
    ["procurement-logistics-cost-nas", ["采购与物流成本核对"]],
    ["ozon-api-daily-dispatch-profit", ["Ozon 日发货与利润核算（API）"]],
    ["ziniao-temu-store-operations", ["紫鸟 · Temu 店铺运营", "Query and operate Temu stores", "通过官方接口查询和处理 Temu 订单、物流、库存与商品。"]],
    ["ziniao-page", ["紫鸟 · 网页操作", "Use when a request concerns a webpage", "在已打开的紫鸟窗口中查看和操作网页。"]],
  ]);
  const storeTools = new Map([
    ["access-policy","访问规则"], ["account","账号管理"], ["ai-agent-onboarding","智能体接入"],
    ["amazon-ads-system","亚马逊广告"], ["amazon-selling-partner","亚马逊卖家服务"],
    ["cross-border-platform-data-research","跨境平台数据调研"], ["cross-border-workflow","跨境业务流程"],
    ["department","部门管理"], ["device","设备管理"], ["openapi-explorer","接口查询"],
    ["role","角色管理"], ["shared","公共配置"], ["skill-maker","技能制作"], ["staff","员工管理"],
    ["store","店铺管理"], ["workflow-batch-account","批量账号管理"], ["workflow-store-patrol","店铺巡检"],
  ]);
  const platforms = new Map([["amazon","亚马逊"], ["mercado","美客多"], ["mercado-libre","美客多"],
      ["tiktok-shop","TikTok Shop"], ["tk","TikTok"], ["wb","WB"], ["ozon","Ozon"], ["temu","Temu"],
      ["shopee","Shopee"], ["lazada","Lazada"], ["shein","SHEIN"]]);
  function skillLabel(name, description) {
    const [title, prefix, hint] = skillLabels.get(name) || [];
    if (title) return [title, prefix && description.startsWith(prefix) ? hint : ""];
    const task = /^([a-z]+)(-api)?-daily-dispatch-sync$/.exec(name);
    if (task && platforms.has(task[1]))
      return [platforms.get(task[1]) + " 日发货同步" + (task[2] ? "（API）" : "")];
    const warehouse = /^([a-z0-9]+)-inventory-sync$/.exec(name);
    if (warehouse) {
      const label = /([一-鿿]{2,6})库存更新/.exec(description)?.[1]?.replace(/^.*要求/, "");
      return [(label || warehouse[1].toUpperCase()) + " 库存同步"];
    }
    const store = /^ziniao-(.+)-operations$/.exec(name);
    if (store) {
      const channel = store[1].replace(/-store$/, "");
      if (platforms.has(channel)) return ["紫鸟 · " + platforms.get(channel) + " 店铺运营"];
    }
    if (name.startsWith("ziniao-") && storeTools.has(name.slice(7)))
      return ["紫鸟 · " + storeTools.get(name.slice(7))];
    return [];
  }

  function normalizeExp(n) {
    return {
      id: n.id, category: n.category, kind: n.kind || "pitfall",
      origin: n.origin || "manual", model: n.source_model || n.model || "unknown",
      status: n.status || "active", revision: n.revision || 1,
      problem: n.problem, solution: n.solution,
      reusable: n.reusable_experience || n.reusable || "",
      misbelief: n.misbelief || "", scope: n.scope || {},
      evidence: n.evidence || [], evidenceCount: n.evidence_count || (n.evidence ? n.evidence.length : 0),
      occurrenceCount: n.occurrence_count || 1, importance: n.importance || 5,
      pinned: !!n.pinned, betaA: n.confidence_a == null ? null : n.confidence_a, betaB: n.confidence_b == null ? null : n.confidence_b,
      stability: n.stability == null ? null : n.stability,
      useCount: n.use_count == null ? 0 : Number(n.use_count),
      lastUsedAt: n.last_used_at || null,
      recallStats: n.recall_stats && typeof n.recall_stats === "object" ? n.recall_stats : null,
      updatedAt: (n.updated_at || "").slice(0, 16)
    };
  }

  function normalizeProp(p) {
    const ev = (p.evidence_preview && p.evidence_preview[0]) || {};
    return {
      uid: p.uid, groupSize: Number(p.group_size) || 1, track: p.source_track || "live", model: p.model || "unknown",
      agent: p.agent_client || "pipeline", category: p.category, kind: p.kind || "pitfall",
      problem: p.problem, solution: p.solution, reusable: p.reusable_experience || "",
      misbelief: p.misbelief || "", scope: p.scope || {},
      evidence: { ref: ev.ref || "", event: 0, snippet: ev.quote || "" },
      op: p.op, gateVerdict: p.gate_verdict, gateReason: p.gate_reason || "",
      confidence: p.gate_confidence ?? null,
      gateChain: p.gate_chain || null, review: p.review || null,
      l0Warnings: [], status: p.review ? (p.review.user_verdict === "reject" ? "rejected" : "approved")
        : (p.state === "review" ? "pending" : p.state === "accepted" ? "approved" : "closed"),
      rejectReason: p.review ? p.review.user_reason : null
    };
  }

  // A link identifies a library and a rule, never a permission or a search term.
  E.resolveRuleLink = function (location) {
    if (!location?.search || location.hash !== "#experiences") return null;
    const values = new URLSearchParams(location.search).getAll("rule");
    if (!values.length) return null;
    const match = values.length === 1 && /^([a-z][a-z0-9_-]{1,31})\/(exp-[a-z0-9]{26}|manual-[a-f0-9]{32})$/.exec(values[0]);
    if (!match) return {error:"这条规则的链接不完整或格式有误。"};
    const [, owner, id] = match;
    const s = E.state;
    if (owner !== s.ownerId && !s.availableLibraries.some(lib => lib.id === owner && lib.can_read_experience === true)) {
      return {error:"当前账号没有这条规则的阅读权限。"};
    }
    return {owner, id};
  };

  E.api = {
    // Small, library-scoped panels use the same request tickets and auth handling as the main routes.
    async readWorkspacePanel(part, args, valid) {
      const s = E.state;
      const owner = s.libraryCtx;
      if (s.apiMode !== "live" || !s.ownerId || !owner || s.apiError || s.pageLoading ||
          (E.session && (!E.session.isReady() || !E.session.dataReady))) return null;
      const lib = E.currentLibrary();
      const params = owner === s.ownerId ? {} : {owner_id: owner};
      const isHistory = part === "projects";
      if (owner !== s.ownerId && !lib?.[isHistory ? "can_read_history" : "can_read_experience"]) return null;
      let path;
      if (isHistory) {
        path = "/history";
        Object.assign(params, {view: "projects", grouping: "project", include_children: false});
      } else if (part === "trend") {
        path = "/recall-analytics";
        Object.assign(params, {scope: "library", days: args.days, limit: 1});
      } else if (part === "stars") {
        path = "/overview/stars";
        Object.assign(params, {q: args.q, note_id: args.note_id});
      } else throw new Error("unknown workspace panel");
      const result = await req("GET", path + qs(params), undefined, valid, {preserveOnError: true});
      if (result.status !== 200 || !result.data.ok ||
          (result.data.owner_id && result.data.owner_id !== owner) ||
          (part === "stars" && owner !== s.ownerId && result.data.owner_id !== owner)) return null;
      return result.data;
    },
    async bootstrap(options) {
      if (!canProbeServer()) return false;
      let current = () => true;
      try {
        if (E.session && !(options && options.statusKnown) && !await E.session.check({resume:false})) return true;
        const session = E.session, startup=session?session.capture(false):null;
        const s = E.state, wantedLibrary = s.libraryCtx;
        s.libraryEpoch = (s.libraryEpoch || 0) + 1;
        const epoch = s.libraryEpoch;
        current = () => s===E.state && s.libraryEpoch===epoch && (!startup || (session===E.session && session.isCurrent(startup)));
        clearLiveData(); s.apiError = null; s.apiMode = "loading"; s.simMode = "normal";
        if (session) { session.dataReady=false; session.syncHeader(); }
        E.renderAll();
        const res = await req("GET", "/me");
        if(!current())return true;
        if (res.status === 401) {
          E.state.apiMode = "live";
          E.state.simMode = "sso_login";
          E.renderAll();
          return true;
        }
        if (res.status !== 200 || !res.data.ok) {
          if(res.status===409 && ["stale_response", "stale_view"].includes(res.data.error))return true;
          if(E.session && E.session.isReady())E.session.block('unavailable');
          else { s.apiMode="error"; E.renderAll(); }
          return !!E.session;
        }
        s.apiMode = "live";
        s.csrfToken = res.data.csrf_token || "";
        s.currentUser = res.data.current_user || null;
        s.ownerId = (res.data.current_user && res.data.current_user.id) || "";
        s.livePolicy = res.data.policy || {};
        s.policyLocks = Object.keys(s.livePolicy).map(function (key) { return { key: key, val: s.livePolicy[key], desc: key, locked: false }; });
        s.availableLibraries = res.data.libraries || [];
        const rule = E.resolveRuleLink(root.location);
        if (rule) {
          s.route = "experiences";
          s.expSubtab = "list";
          s.libraryCtx = rule.owner || s.ownerId;
          if (session && s.libraryCtx !== wantedLibrary) session.discardDraft();
        } else if (!s.availableLibraries.some(function(lib){return lib.id===wantedLibrary;})) {
          s.libraryCtx = s.ownerId;
          if(E.session)E.session.discardDraft();
        } else s.libraryCtx = wantedLibrary;
        s.recallScope = s.libraryCtx === s.ownerId ? "my_agent" : "library";
        s.recallBoardTab = "helpful";
        if (root.location.hash === "#recall-analytics") s.route = "recall-analytics";
        this.syncLibrarySelect();
        await this.loadOverview();
        if(!current())return true;
        if (!s.apiError && s.simMode !== "sso_login" && s.route !== "overview") await this.loadTab(s.route);
        if(!current())return true;
        if (s.apiError || s.simMode === "sso_login") {
          if (E.session && E.session.isReady()) E.session.block('unavailable');
          return !!E.session;
        }
        if(E.session && !E.session.isReady())return true;
        if(E.session){E.session.dataReady=true;E.session.syncHeader();}
        E.renderAll();
        if (rule && s.route === "experiences") E.openRuleLink(rule);
        else if(E.session)E.session.restoreDraft();
        return true;
      } catch (_err) {
        if (!current()) return true;
        if(E.session){E.session.block('unavailable');return true;}
        E.state.apiMode = "error";
        E.state.apiError = "页面数据加载失败，请重新加载。";
        E.renderAll();
        return false;
      }
    },

    async switchLibrary(library, targetRoute) {
      if (E.session && !E.session.switchLibrary(library)) return false;
      const s = E.state;
      s.libraryCtx = library;
      s.libraryEpoch = (s.libraryEpoch || 0) + 1;
      const targetLib = (s.availableLibraries || []).find(function (lib) { return lib.id === library; }) || null;
      if (targetRoute) {
        s.route = targetRoute;
      } else if (library !== s.ownerId && targetLib) {
        const expOnly = ["experiences", "recall-analytics", "evolution", "skills", "delivery"];
        const histOnly = ["history", "projects", "attribution"];
        const ownerOps = ["review-inbox", "pipelines"];
        const canOps = !!(s.currentUser && s.currentUser.is_admin === true && targetLib.can_read_experience);
        let routeOk = true;
        if (ownerOps.indexOf(s.route) >= 0 && !canOps) routeOk = false;
        else if (expOnly.indexOf(s.route) >= 0 && !targetLib.can_read_experience) routeOk = false;
        else if (histOnly.indexOf(s.route) >= 0 && !targetLib.can_read_history) routeOk = false;
        if (!routeOk) {
          s.route = targetLib.can_read_history ? "history" : (targetLib.can_read_experience ? "experiences" : "overview");
        }
      }
      const scope = requestContext();
      clearLiveData(); s.apiError = null; s.pageLoading = true; E.renderAll();
      E.closeDrawer();
      await this.loadOverview();
      if (!currentRequest(scope)) return false;
      if (!s.apiError && s.simMode !== "sso_login" && s.route !== "overview") await this.loadTab(s.route);
      if (!currentRequest(scope)) return false;
      s.pageLoading = false;
      if (s.apiError || s.simMode === "sso_login") {
        if (E.session && E.session.isReady()) E.session.block('unavailable');
        else E.renderAll();
        return false;
      }
      this.syncLibrarySelect();
      if (E.session) { E.session.dataReady=true; E.session.syncHeader(); }
      E.renderAll();
      if (E.session) E.session.restoreDraft();
      return true;
    },

    syncLibrarySelect() {
      if (typeof root.document === "undefined" || !E.state.availableLibraries) return;
      const sel = root.document.getElementById("ctx-lib-sel");
      if (!sel) return;
      sel.innerHTML = E.state.availableLibraries.map(function (lib) {
        const isSelf = lib.id === E.state.ownerId;
        let suffix = " (他人授权 · 只读)";
        if (isSelf) suffix = " (个人主库 · 可读写)";
        else if (lib.can_read_experience && lib.can_read_history) suffix = " (只读 · 经验+历史)";
        else if (lib.can_read_history) suffix = " (只读 · 仅历史)";
        else if (lib.can_read_experience) suffix = " (只读 · 仅经验)";
        const label = (lib.display_name || lib.id) + suffix;
        return '<option value="' + E.esc(lib.id) + '"' + (E.state.libraryCtx === lib.id ? " selected" : "") + ">" + E.esc(label) + "</option>";
      }).join("");
    },

    async loadOverview(options) {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return;
      const s = E.state;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const res = await req("GET", "/overview" + qs({ owner_id: oid }), undefined, undefined, options);
      if(!currentRequest(requestScope))return null;
      if (res.status === 200 && res.data.ok) {
        if (Array.isArray(res.data.libraries)) {
          s.availableLibraries = res.data.libraries;
          this.syncLibrarySelect();
        }
        const metrics = Object.assign({}, res.data.metrics || {});
        metrics.experience_restricted = !!res.data.experience_restricted;
        metrics.can_inspect_owner_ops = !!res.data.can_inspect_owner_ops;
        if (res.data.category_counts && typeof res.data.category_counts === "object") {
          metrics._categoryCounts = res.data.category_counts;
        }
        s.liveMetrics = metrics;
        if (typeof metrics.pending_registration_count === "number") {
          s.pendingRegCount = metrics.pending_registration_count;
        }
        s.overviewNotes = Array.isArray(res.data.overview_notes) ? res.data.overview_notes.map(normalizeExp) : [];
        s.overviewReputation = Array.isArray(res.data.model_reputation) ? res.data.model_reputation : [];
        s.overviewCircuits = Array.isArray(res.data.circuits) ? res.data.circuits : [];
        s.changesStream = [];
        if (res.data.interception_funnel) s.interceptionFunnel = res.data.interception_funnel;
        if (res.data.policy && typeof res.data.policy.shadow_mode === "boolean") s.shadowMode = res.data.policy.shadow_mode;
        if (Array.isArray(res.data.circuits)) {
          s.r9Tripped = res.data.circuits.some(function (c) { return !!c.paused; });
        }
        if (Array.isArray(res.data.recent_events)) {
          s.changesStream = res.data.recent_events.map(function (e) {
            return {
              seq: e.seq, actor: e.agent_client || s.ownerId, model: e.model || "unknown",
              noteId: e.note_id, action: e.action, ts: (e.created_at || "").slice(0, 16)
            };
          });
          s.changesCursor = s.changesStream.length ? s.changesStream[0].seq : 0;
        }
        return true;
      }
      return false;
    },

    scheduleExperienceSearch() {
      ++experienceEpoch;
      clearTimeout(experienceTimer);
      const scope = requestContext();
      E.state.expOffset = 0; E.state.expLoading = true; E.renderAll();
      experienceTimer = setTimeout(() => {
        if (currentRequest(scope) && E.state.apiMode === "live") this.loadExperiences().then(() => E.renderAll());
      }, 280);
    },

    async loadExperiences(options) {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return;
      clearTimeout(experienceTimer);
      const epoch=++experienceEpoch, signature=experienceSignature();
      const valid=()=>currentRequest(requestScope) && epoch===experienceEpoch && signature===experienceSignature();
      const s=E.state, f=s.expFilters;
      s.expLoading=true;
      const oid=s.libraryCtx===s.ownerId ? "" : s.libraryCtx;
      const st=(typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite()) ? f.status : "active";
      const projParam = f.project && f.project !== "all" ? f.project : "";
      const res=await req("GET", "/experiences"+qs({owner_id:oid,category:f.category,project:projParam,
        origin:f.origin,status:st,sort:f.sort && f.sort !== "default" ? f.sort : "",q:f.q,limit:60,offset:s.expOffset || 0}), undefined, valid, options);
      if (!valid()) return null;
      s.expLoading=false;
      if (res.status===200 && res.data.ok) {
        s.experiences=(res.data.items || []).map(normalizeExp);
        s.expTotal=res.data.total; s.expCategoryCounts=res.data.category_counts;
        s.expProjects=Array.isArray(res.data.projects) ? res.data.projects : [];
        s.expUnscopedCount=Number(res.data.unscoped_count || 0);
        s.expProjectCatalog=Array.isArray(res.data.project_catalog) ? res.data.project_catalog : [];
        s.expDiagnostics=res.data.diagnostics || null; s.apiError=null;
        if (res.data.interception_funnel) s.interceptionFunnel=res.data.interception_funnel;
        return true;
      }
      return false;
    },

    async loadInterceptions() {
      const requestScope=requestContext();
      const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite();
      if (E.state.apiMode !== "live" || !canOps) return;
      const s=E.state, f = s.intFilters;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const res = await req("GET", "/interceptions" + qs({ owner_id: oid, layer: f.layer, track: f.track, category: f.category, q: f.q }));
      if(!currentRequest(requestScope))return null;
      if (res.status === 200 && res.data.ok) {
        s.interceptions = res.data.items || [];
        if (res.data.funnel) s.interceptionFunnel = res.data.funnel;
      }
    },

    async loadInbox(options) {
      const keepReveal = !!(options && options.keepReveal);
      const requestScope=requestContext();
      const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite();
      if (E.state.apiMode !== "live" || !canOps) return;
      const s=E.state;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const track = s.inboxTrack;
      const view = s.inboxView || "actionable";
      const cursors = s.inboxCursors || [];
      const after = cursors[cursors.length - 1] || "";
      const epoch = ++inboxEpoch;
      const valid = () => currentRequest(requestScope) && epoch === inboxEpoch && track === s.inboxTrack;
      const res = await req("GET", "/review-inbox" + qs({ owner_id: oid, source_track: track, view, after }), undefined, valid);
      if (!valid()) return;
      if (res.status === 200 && res.data.ok) {
        if (!keepReveal) s.revealedProposal = null;
        const items = res.data.items || [];
        if (!items.length && after) {
          s.inboxCursors = [];
          return this.loadInbox(options);
        }
        const old = new Map(s.proposals.map(p => [p.uid, p]));
        s.proposals = items.map(normalizeProp);
        for (const p of s.proposals) {
          const draft = old.get(p.uid);
          if (draft && p.status === "pending") {
            p.reasonDraft = draft.reasonDraft || p.reasonDraft;
            if (draft._edited) Object.assign(p, {problem:draft.problem, solution:draft.solution, reusable:draft.reusable, _edited:true});
          }
        }
        s.inboxNext = res.data.next_cursor || null;
        const counts = res.data.counts;
        if (counts) {
          s.liveMetrics = Object.assign({}, s.liveMetrics, {pending_live: counts.live, pending_backfill: counts.backfill});
        }
        s.selectedProposalUids = (s.selectedProposalUids || []).filter(uid => s.proposals.some(p => p.uid === uid && p.status === "pending"));
        if (res.data.track_agreement) s.trackAgreement = res.data.track_agreement;
        s.shadowMode = !!res.data.shadow_mode;
        const chosen = (keepReveal && s.revealedProposal)
          ? s.proposals.find(p => p.track===track)
          : (s.proposals.find(p => p.track===track && p.uid===s.selectedProposalUid) || s.proposals.find(p => p.track===track));
        if (chosen) await this.loadReviewGuidance(chosen.uid);
      }
    },

    async loadReviewSources(p, after = "") {
      const hasProp = () => E.state.proposals.includes(p) || E.state.revealedProposal === p;
      const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite();
      if (!canOps || !hasProp() || p.sourcesLoading) return;
      const ctx = requestContext();
      const valid = () => currentRequest(ctx) && hasProp();
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      p.sourcesLoading = true;
      p.sourcesError = "";
      const res = await req("GET", "/review-inbox/sources" + qs({owner_id: oid, proposal_uid:p.uid, after}),
        undefined, valid, {preserveOnError:true});
      if (!valid()) return;
      p.sourcesLoading = false;
      if (res.status === 200 && res.data.ok) {
        p.sources = (after ? p.sources || [] : []).concat(res.data.items || []);
        p.sourcesNext = res.data.next_cursor || null;
      } else {
        p.sourcesError = res.status === 404 ? "队列已变化，请重新打开审阅箱。" : "读取来源失败，请重试。";
      }
      E.renderAll({onlyDetail:true});
    },

    async loadReviewGuidance(uid) {
      if (typeof uid !== "string" || !uid) return;
      const ctx=requestContext(), p=E.state.proposals.find(x=>x.uid===uid);
      const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite();
      if (!p || p.guidance || !canOps) return;
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res=await req("GET","/review-inbox/guidance"+qs({owner_id: oid, proposal_uid:uid}));
      if (!currentRequest(ctx) || !E.state.proposals.includes(p)) return;
      if (res.status===200 && res.data.ok) {
        p.guidance=res.data.items || [];
        const node=root.document?.getElementById("review-guidance-"+uid);
        if (node) node.innerHTML=E.reviewGates.guidance(p);
      }
    },

    async loadTab(route) {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return;
      E.state.apiError = null;
      if (route === "overview") await this.loadOverview();
      else if (route === "recall-analytics") await this.loadRecallAnalytics();
      else if (route === "review-inbox") await this.loadInbox();
      else if (route === "pipelines" || (route === "experiences" && E.state.expSubtab === "pipelines")) {
        await this.loadPipeline();
        if(!currentRequest(requestScope))return null;
      } else if (route === "experiences") {
        if (E.state.expSubtab === "interceptions") await this.loadInterceptions();
        else await this.loadExperiences();
      } else if (route === "projects") {
        await this.loadAttributionRules();
      } else if (route === "history") {
        if (E.state.histSubtab === "attribution") await Promise.all([this.loadHistory(), this.loadAttributionRules()]);
        else await this.loadHistory();
      }
      else if (route === "evolution" || route === "skills" || route === "delivery") await this.loadEvolutionAndSkills();
      else if (route === "control") await this.loadControl();
      if(!currentRequest(requestScope))return null;
      E.renderAll();
    },

    async loadPipeline() {
      const requestScope=requestContext();
      const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : E.canWrite();
      if (E.state.apiMode !== "live" || !canOps) return;
      const s = E.state;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const res = await req("GET", "/pipeline" + qs({ owner_id: oid }));
      if(!currentRequest(requestScope))return null;
      if (res.status === 200 && res.data.ok) {
        s.livePipeline = res.data;
        s.llmCalls = [];
        if (Array.isArray(res.data.circuits)) {
          s.r9Tripped = res.data.circuits.some(function (c) { return !!c.paused; });
        }
        if (Array.isArray(res.data.llm_usage)) {
          s.llmCalls = res.data.llm_usage.map(function (c, i) {
            return {
              id: i + 1, track: c.track, stage: c.stage, model: c.model,
              inTok: c.input_tokens || 0, outTok: c.output_tokens || 0,
              cost: Number(c.cost_estimate || 0), outcome: (c.calls || 0) + " calls", ref: "-"
            };
          });
        }
      }
    },

    async loadBlockTurns(blockId, more, refreshLatest=false) {
      const requestScope=requestContext(), s=E.state;
      if(s.apiMode!=="live" || !blockId)return;
      const blk=s.historyBlocks.find(b=>b.id===blockId);
      if(!blk || blk._turnsLoading)return;
      if(!more && blk._turnsLoaded && !refreshLatest)return;
      let extend=!!(more && blk._turnsLoaded);
      const start=blk._startOffset || 0;
      if(extend && !start && !blk._hasMore)return;
      const limit=40;
      const valid=()=>currentRequest(requestScope) && s.historyBlocks.includes(blk);
      blk._turnsLoading=true;blk._turnsError=null;
      try {
        const pageRequest=page=>req("GET", "/history"+qs({view:"turns",block_id:blockId,owner_id:s.libraryCtx===s.ownerId?"":s.libraryCtx,...page}),undefined,valid,{preserveOnError:true});
        // The server counts and reads the tail in one snapshot. An older page must
        // end exactly at start, including a partial page at the beginning.
        const latest={tail:1,offset:0,limit};
        const offset=start?Math.max(0,start-limit):blk._nextOffset;
        let res=await pageRequest(extend
          ? {offset,limit:start?start-offset:limit,expected_revision:blk._turnsRevision}
          : latest);
        if(valid() && extend && res.status===409 && res.data?.error==="history_revision_changed") {
          extend=false;
          res=await pageRequest(latest);
        }
        if(!valid())return;
        if(res.status!==200 || !res.data.ok || res.data.pg_connected===false || !Array.isArray(res.data.messages)) {
          if(refreshLatest && blk._turnsLoaded && s.selectedBlockId===blockId) {
            E.toast("暂时无法检查新消息，保留已读取的对话。","warn");return;
          }
          blk._turnsError="消息读取失败，已显示内容保留，请重试。";return;
        }
        // Keep earlier pages when reopening an unchanged conversation.
        if(refreshLatest && blk._turnsLoaded && blk._turnsRevision &&
           blk._turnsRevision===res.data.indexed_revision && blk.messageCount===res.data.total_messages)return;
        const page=res.data.messages;
        const pageStart=res.data.offset ?? (extend?offset:0);
        if(!Number.isSafeInteger(pageStart) || pageStart<0 ||
           (extend && (pageStart!==offset || (start && pageStart+page.length!==start)))) {
          blk._turnsError="消息位置已变化，请重试。";return;
        }
        blk._turnsRevision=res.data.indexed_revision;
        Object.assign(blk, historyRelations(res.data));
        if (Number.isInteger(res.data.total_messages)) blk.messageCount=res.data.total_messages;
        if(!extend) blk.messages=page;
        else if(start) blk.messages=page.concat(blk.messages);
        else blk.messages=blk.messages.concat(page); // Forward-only legacy responses.
        blk.timeBasis=res.data.time_basis || blk.timeBasis || null;
        blk.transcript=blk.messages.map(m=>(m.role==="assistant"?"助手":m.role==="user"?"用户":m.role || "消息")+"："+String(m.content || ""));
        blk.transcriptTimes=blk.messages.map(m=>m.recorded_at ?? null);
        blk.transcriptTimeBases=blk.messages.map(m=>m.time_basis || blk.timeBasis);
        if (Array.isArray(res.data.experience_recalls)) {
          blk.experienceRecalls = res.data.experience_recalls;
          if (res.data.experience_recalls.length) {
            blk.recallSummary = recomputeRecallSummary(res.data.experience_recalls);
          }
        } else if (!extend) {
          blk.experienceRecalls = [];
        }
        blk._startOffset=extend && !start?0:pageStart;
        if(!extend || !start) {
          blk._nextOffset=res.data.next_offset ?? pageStart+page.length;
          blk._hasMore=res.data.has_more ?? page.length===limit;
        }
        blk._turnsLoaded=true;
      } finally {blk._turnsLoading=false;}
    },

    async loadHistory(opts) {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return;
      const s = E.state;
      const grp = s.histGrouping === "workspace" ? "workspace" : "project";
      const incCh = grp === "project" && s.histIncludeChildren ? "1" : "";
      const epoch=++historyEpoch;let signature=historySignature();
      const valid=()=>currentRequest(requestScope) && epoch===historyEpoch && signature===historySignature();
      const view = viewKey();
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const projListKey = JSON.stringify([view, grp, incCh, s.histDateFrom || "", s.histDateTo || ""]);
      const skipProjectsReload = !!(opts && opts.searchOnly && Array.isArray(s.historyProjects) && s.historyProjects.length > 0 && lastHistoryProjectsKey === projListKey);
      let projs = s.historyProjects || [];
      if (!skipProjectsReload) {
        const res = await req("GET", "/history" + qs({ ...historyDateQuery(), view: "projects", grouping: grp, include_children: incCh, owner_id: oid }), undefined, valid);
        if (!valid() || view !== viewKey() || res.status !== 200 || !res.data.ok) return;
        s.liveHistory = res.data;
        const seen = {};
        projs = (res.data.projects || []).map(function (p) {
          const key = p.project;
          seen[grp + ":" + key] = true;
          return {
            key: key, title: p.display_name || key, sessions: p.block_count || 0,
            blocks: p.total_block_count ?? p.block_count ?? 0, matchedBlocks:p.block_count || 0, deleted: p.status === "deleted", kind: grp, workspacePath: p.workspace_path || "",
            memoryCount: p.memory_count || 0,
            boundWorkspaces: Array.isArray(p.bound_workspaces) ? p.bound_workspaces : [],
            aliases: Array.isArray(p.aliases) ? p.aliases : [],
            childProjects: Array.isArray(p.child_projects) ? p.child_projects : [],
            parentProject: p.parent_project || "",
            originFolders: Array.isArray(p.origin_folders) ? p.origin_folders : [],
            lastAt: (p.last_at || "").slice(0, 16)
          };
        });
        if (E.canWrite()) {
          const tRes = await req("GET", "/history" + qs({ ...historyDateQuery(), view: "trash", owner_id: oid }), undefined, valid);
          if (!valid() || view !== viewKey() || tRes.status !== 200 || !tRes.data.ok) return;
          if (tRes.status === 200 && tRes.data.ok) {
            (tRes.data.items || []).forEach(function (it) {
              if (it.kind === "project" || it.kind === "workspace") {
                const k = it.project || it.key;
                const hit = projs.find(function (p) { return p.key === k && p.kind === it.kind; });
                if (hit) hit.deleted = true;
                else if (k && !seen[it.kind + ":" + k]) {
                  seen[it.kind + ":" + k] = true;
                  projs.push({ key: k, title: it.title || k, sessions: it.block_count || 0, blocks: it.total_block_count ?? it.block_count ?? 0, matchedBlocks:it.block_count || 0, deleted: true, kind: it.kind, workspacePath: it.workspace_path || "", memoryCount: 0, boundWorkspaces: [], aliases: [], childProjects: [], originFolders: [], lastAt: (it.deleted_at || "").slice(0, 16) });
                }
              }
            });
          }
        }
        s.historyProjects = projs;
        lastHistoryProjectsKey = projListKey;
      }
      const active=projs.filter(p=>!p.deleted);
      if(!active.some(p=>p.key===s.selectedProjectKey))s.selectedProjectKey=active[0]?.key || null;
      signature=historySignature();
      const q = (s.histQuery || "").trim();
      const mapOrigin = function (item) {
        return {
          originWorkspaceKey: item.origin_workspace_key || "",
          originWorkspaceName: item.origin_workspace_name || "",
          originWorkspacePath: item.origin_workspace_path || item.workspace_path || "",
          attributionSource: item.attribution_source || "",
          viaChildProject: item.via_child_project || "",
          viaChildDisplayName: item.via_child_display_name || "",
        };
      };
      if (s.histScope === "unassigned" && !q) {
        s.histCurrentProjectMeta = null;
        s.histSearchMeta = null;
        s.histSearching = false;
        s.histSearchProjectFilter = "";
        s.histGlobalSearchBlocks = null;
        s.histGlobalSearchProjects = null;
        const uRes = await req("GET", "/history" + qs({ ...historyDateQuery(), view: "unassigned", grouping: grp, include_children: incCh, owner_id: oid }), undefined, valid);
        if (!valid() || view !== viewKey() || uRes.status !== 200 || !uRes.data.ok) return;
        if (uRes.status === 200 && uRes.data.ok) {
          s.historyBlocks = (uRes.data.blocks || []).map(function (b) {
            return {
              id: b.block_id, project: null, workspacePath: b.workspace_path || "", workspaceReason: b.reason || "", title: b.title || b.block_id,
              sourceRef: "pg:" + b.block_id, ...historyMetadata(b), ...mapOrigin(b),
              bm25: 0, trgm: 0, vector: 0, rrf: 1, hasAttachment: false, attachmentBytes: 0, transcript: []
            };
          });
        }
      } else if (q && s.histScope !== "trash") {
        const isFacetedAll = s.histScope === "projects" && s.histSearchRange === "all" && !!s.histSearchProjectFilter;
        const effectiveProject = s.histScope !== "projects"
          ? ""
          : (s.histSearchRange !== "all" ? s.selectedProjectKey : (s.histSearchProjectFilter || ""));
        if (s.histScope === "projects" && s.histSearchRange !== "all" && !effectiveProject) {
          s.historyBlocks = []; s.selectedBlockId = null; s.histSearchMeta = null; s.histSearching = false; return;
        }
        s.histSearching = true;
        const sRes = await req("GET", "/history" + qs({ ...historyDateQuery(), view: "search", grouping: grp, include_children: incCh, scope: s.histScope === "unassigned" ? "unassigned" : "", project: effectiveProject, q: q, owner_id: oid }), undefined, valid);
        if (epoch === historyEpoch) s.histSearching = false;
        if (!valid() || view !== viewKey() || sRes.status !== 200 || !sRes.data.ok) return;
        if (sRes.status === 200 && sRes.data.ok) {
          s.histSearchMeta = sRes.data.search_meta || null;
          const mappedBlocks = (sRes.data.items || []).map(function (it) {
            return {
              id: it.block_id, project: (it.projects && it.projects[0]) || null,
              projectDisplayName: it.project_display_name || "",
              workspacePath: it.workspace_path || "", workspaceReason: it.reason || "",
              title: it.title || it.block_id, sourceRef: "pg:" + it.block_id, ...historyMetadata(it), ...mapOrigin(it),
              matchModes: Array.isArray(it.match_modes) ? it.match_modes : [],
              vectorScore: typeof it.vector_score === "number" ? it.vector_score : null,
              searchSnippet: it.snippet || "",
              bm25: 0, trgm: 0, vector: typeof it.vector_score === "number" ? it.vector_score : 0, rrf: Math.min(1, Number(it.score || 0.5)),
              hasAttachment: false, attachmentBytes: 0, transcript: it.snippet ? ["摘要：" + it.snippet] : []
            };
          });
          s.historyBlocks = mappedBlocks;
          if (s.histScope === "projects" && s.histSearchRange === "all" && !isFacetedAll) {
            s.histGlobalSearchBlocks = mappedBlocks.slice();
            const serverProjs = sRes.data.search_meta && Array.isArray(sRes.data.search_meta.matched_projects)
              ? sRes.data.search_meta.matched_projects : null;
            if (serverProjs) {
              s.histGlobalSearchProjects = serverProjs;
            } else {
              const map = new Map();
              mappedBlocks.forEach(function (b) {
                if (!b.project) return;
                let entry = map.get(b.project);
                if (!entry) {
                  const found = projs.find(function (p) { return p.key === b.project; });
                  entry = {
                    key: b.project,
                    title: b.projectDisplayName || (found && found.title) || b.project,
                    hit_count: 0, best_score: 0, vector_score: null, project_matched: false,
                  };
                  map.set(b.project, entry);
                }
                entry.hit_count += 1;
                entry.best_score = Math.max(entry.best_score, b.rrf || 0);
                if (typeof b.vectorScore === "number" && (entry.vector_score == null || b.vectorScore > entry.vector_score)) {
                  entry.vector_score = b.vectorScore;
                }
              });
              s.histGlobalSearchProjects = Array.from(map.values()).sort(function (a, b) {
                return (b.hit_count - a.hit_count) || (b.best_score - a.best_score);
              });
            }
          }
        }
      } else if (s.histScope !== "trash") {
        s.histSearchMeta = null;
        s.histSearching = false;
        s.histSearchProjectFilter = "";
        s.histGlobalSearchBlocks = null;
        s.histGlobalSearchProjects = null;
        const activeProjs = projs.filter(function (p) { return !p.deleted; });
        const curKey = activeProjs.some(function (p) { return p.key === s.selectedProjectKey; })
          ? s.selectedProjectKey : (activeProjs[0] && activeProjs[0].key);
        s.selectedProjectKey = curKey || null;
        if (curKey) {
          const pRes = await req("GET", "/history" + qs({ ...historyDateQuery(), view: "project", grouping: grp, include_children: incCh, project_id: curKey, owner_id: oid }), undefined, valid);
          if (!valid() || view !== viewKey() || pRes.status !== 200 || !pRes.data.ok) return;
          if (pRes.status === 200 && pRes.data.ok) {
            s.histCurrentProjectMeta = pRes.data.project || null;
            s.historyBlocks = (pRes.data.blocks || []).map(function (b) {
              return {
                id: b.block_id, project: curKey, workspacePath: b.workspace_path || (activeProjs.find(p => p.key === curKey) || {}).workspacePath || "", title: b.title || b.block_id,
                sourceRef: "pg:" + b.block_id, ...historyMetadata(b), ...mapOrigin(b),
                bm25: 0, trgm: 0, vector: 0, rrf: 1, hasAttachment: false, attachmentBytes: 0, transcript: []
              };
            });
          }
        } else { s.historyBlocks = []; s.histCurrentProjectMeta = null; }
      }
      if (grp === "project" && s.histProjectMode === "memories" && s.selectedProjectKey) {
        this.loadProjectMemories(false).then(function () { if (valid()) E.renderAll(); });
      }
      if (s.historyBlocks.length && (!s.selectedBlockId || !s.historyBlocks.some(function (b) { return b.id === s.selectedBlockId; }))) {
        s.selectedBlockId = s.historyBlocks[0].id;
      }
      if (s.selectedBlockId && s.histScope !== "trash") {
        await this.loadBlockTurns(s.selectedBlockId);
        if(!valid())return null;
      }
    },

    async loadProjectMemories(append) {
      const requestScope = requestContext();
      if (E.state.apiMode !== "live") return null;
      const s = E.state;
      const proj = s.selectedProjectKey;
      if (!proj) { s.histMemoriesData = null; return null; }
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const prevItems = append && s.histMemoriesData && s.histMemoriesData.project === proj ? (s.histMemoriesData.items || []) : [];
      const offset = append ? prevItems.length : 0;
      s.histMemoriesLoading = true;
      const res = await req("GET", "/history" + qs({
        ...historyDateQuery(),
        view: "memories",
        grouping: "project",
        project_id: proj,
        include_children: s.histIncludeChildren ? 1 : 0,
        include_history: s.histMemIncludeHistory ? 1 : 0,
        content_type: s.histMemType || "",
        q: (s.histMemQuery || "").trim(),
        order: s.histMemOrder === "asc" ? "asc" : "desc",
        offset: offset,
        limit: 80,
        owner_id: oid,
      }));
      if (!currentRequest(requestScope)) return null;
      s.histMemoriesLoading = false;
      if (res.status !== 200 || !res.data || !res.data.ok) return null;
      if (append && prevItems.length) {
        res.data.items = prevItems.concat(res.data.items || []);
      }
      s.histMemoriesData = res.data;
      return res.data;
    },

    async loadScatteredSuggestions(projectKey, queryText, scope) {
      const requestScope = requestContext();
      if (E.state.apiMode !== "live") return null;
      const s = E.state;
      const proj = String(projectKey || s.attrActiveTarget || s.selectedProjectKey || "").trim();
      if (!proj) { s.attrScanData = null; return null; }
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      s.attrScanLoading = true;
      const res = await req("GET", "/history" + qs({
        view: "scattered",
        grouping: "project",
        project_id: proj,
        q: String(queryText != null ? queryText : (s.attrScanQuery || "")).trim(),
        scope: String(scope || "all"),
        limit: 80,
        owner_id: oid,
      }));
      if (!currentRequest(requestScope)) return null;
      s.attrScanLoading = false;
      if (res.status !== 200 || !res.data || !res.data.ok) return null;
      s.attrScanData = res.data;
      return res.data;
    },

    async fetchProjectBlocks(projectKey) {
      if (E.state.apiMode !== "live") return { ok: false, error: "not_live" };
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("GET", "/history" + qs({
        view: "project",
        project_id: String(projectKey || ""),
        grouping: "project",
        include_children: "0",
        owner_id: oid,
      }));
      return (res.status === 200 && res.data) ? res.data : { ok: false, error: (res.data && res.data.error) || ("http_" + res.status) };
    },

    async fetchProjectMemories(projectKey, opts) {
      if (E.state.apiMode !== "live") return { ok: false, error: "not_live" };
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const o = opts && typeof opts === "object" ? opts : {};
      const res = await req("GET", "/history" + qs({
        view: "memories",
        grouping: "project",
        project_id: String(projectKey || ""),
        include_children: "0",
        include_history: o.includeHistory ? "1" : "0",
        content_type: o.contentType || "",
        q: o.q || "",
        order: o.order || "desc",
        offset: String(Math.max(0, Number(o.offset) || 0)),
        limit: String(Math.min(200, Math.max(1, Number(o.limit) || 200))),
        owner_id: oid,
      }));
      return (res.status === 200 && res.data) ? res.data : { ok: false, error: (res.data && res.data.error) || ("http_" + res.status) };
    },

    async fetchBlockTurns(blockId, offset, limit) {
      if (E.state.apiMode !== "live") return { ok: false, error: "not_live" };
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("GET", "/history" + qs({
        view: "turns",
        block_id: String(blockId || ""),
        offset: String(Math.max(0, Number(offset) || 0)),
        limit: String(Math.min(200, Math.max(1, Number(limit) || 100))),
        owner_id: oid,
      }));
      return (res.status === 200 && res.data) ? res.data : { ok: false, error: (res.data && res.data.error) || ("http_" + res.status) };
    },

    async postHistoryManage(action, payload) {
      if (E.state.apiMode !== "live") return { ok: false, error: "not_live" };
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("POST", "/history/manage", { ...(payload || {}), action: action, owner_id: oid });
      return (res.status === 200 && res.data) ? res.data : { ok: false, error: (res.data && res.data.error) || ("http_" + res.status) };
    },

    async loadAttributionRules() {
      const requestScope = requestContext();
      if (E.state.apiMode !== "live") return null;
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("GET", "/history" + qs({ view: "attribution_rules", grouping: "project", owner_id: oid }));
      if (!currentRequest(requestScope) || res.status !== 200 || !res.data.ok) return null;
      E.state.histAttributionRules = res.data;
      return res.data;
    },

    async mutateHistoryAttribution(action, payload, okMsg) {
      const requestScope = requestContext();
      if (E.state.apiMode !== "live") return null;
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("POST", "/history/manage", { ...(payload || {}), action: action, owner_id: oid });
      if (!currentRequest(requestScope)) return null;
      if (res.status !== 200 || !res.data.ok) {
        E.toast("项目归属操作失败：" + ((res.data && res.data.error) || res.status), "danger");
        return null;
      }
      const doc = root.document;
      const leftTop = doc?.getElementById("attr-left-list")?.scrollTop || 0;
      const rightTop = doc?.getElementById("attr-right-list")?.scrollTop || 0;
      const pmTop = doc?.getElementById("pm-stage-scroll")?.scrollTop || 0;
      await Promise.all([this.loadHistory(), this.loadAttributionRules()]);
      if (!currentRequest(requestScope)) return null;
      const syncNote = typeof E.formatDbSyncSummary === "function" ? E.formatDbSyncSummary(res.data.db_sync) : "";
      E.toast((okMsg || "项目归属已更新") + syncNote);
      E.renderAll();
      if (doc) {
        const nl = doc.getElementById("attr-left-list");
        const nr = doc.getElementById("attr-right-list");
        const np = doc.getElementById("pm-stage-scroll");
        if (nl) nl.scrollTop = leftTop;
        if (nr) nr.scrollTop = rightTop;
        if (np) np.scrollTop = pmTop;
      }
      return res.data;
    },

    async manageHistoryProject(action, key, title) {
      const requestScope=requestContext();
      const project = E.state.historyProjects.find(function (p) { return p.key === key; });
      const kind = project && project.kind === "workspace" ? "workspace" : "project";
      const res = await req("POST", "/history/manage", { action: action, kind: kind, project: key, key: key, title: title });
      if(!currentRequest(requestScope))return null;
      if (res.status !== 200 || !res.data.ok) {
        E.toast("历史" + (kind === "workspace" ? "文件夹" : "项目") + "操作失败：" + (res.data.error || res.status), "danger");
        return false;
      }
      await this.loadHistory();
      if(!currentRequest(requestScope))return null;
      E.toast((kind === "workspace" ? "文件夹" : "项目") + (action === "delete" ? "已移入回收站" : "已恢复正常展示"));
      E.renderAll();
      return true;
    },

    async loadEvolutionAndSkills() {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return;
      const epoch = ++evolutionEpoch;
      const valid = () => currentRequest(requestScope) && epoch === evolutionEpoch;
      const s = E.state;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : !oid;
      if (s.route === "evolution" && s.evoSubtab === "workflows") {
        s.liveEvolution = null;
        const stillOpen = () => valid() && s.evoSubtab === "workflows" && s.route === "evolution";
        const response = await req("GET", "/workflows" + qs({owner_id:oid}), undefined, stillOpen);
        if (!stillOpen() || response.status !== 200 || !response.data.ok) return false;
        if (response.data.owner_id !== s.libraryCtx) return false;
        s.liveEvolution = {workflows:response.data};
        return true;
      }
      const effects = s.ownerId && canOps && s.route === "evolution" && s.evoSubtab === "metrics";
      const pitfalls = s.ownerId && canOps && s.route === "evolution" && s.evoSubtab === "errsig";
      const res = await req("GET", "/evolution-and-skills" + qs({ owner_id: oid, include_effects: effects ? 1 : undefined, include_pitfalls: pitfalls ? 1 : undefined }), undefined, valid);
      if(!valid())return null;
      if (res.status === 200 && res.data.ok) {
        s.liveEvolution = res.data;
        const cat = res.data.skills_catalog || {};
        s.skills = [];
        if (Array.isArray(cat.rows)) {
          s.skills = cat.rows.map(function (r) {
            const presentation = r.presentation || {};
            const [label, hint] = skillLabel(String(r.name || ""), String(r.description || ""));
            const pTitle = presentation.title_zh || label || presentation.title || r.name;
            const category = r.categories && r.categories[0];
            const cName = (typeof category === "string" ? category : category?.label || category?.id) || r.origin || "官方技能";
            return {
              id: r.id || r.name, name: r.name, title: pTitle, category: cName,
              lifecycle: "catalog", tokenCost: null,
              summary: presentation.summary_zh || hint || presentation.description || r.description || "",
              explanation: presentation.content_zh || "", originalSummary: r.description || "",
              attachedPitfalls: [], linuxSynced: null,
              winMode: "安装与分发状态尚未核验", catalogSource: r.source || r.origin || "", fileCount: r.file_count,
              evalReport: null,
              mdPreview: null
            };
          });
        }
        return true;
      }
      s.liveEvolution = null;
      if (effects && res.status === 503 && String(res.data.error || '').startsWith('pg_')) {
        s.apiError = '暂时无法读取 PostgreSQL 中的个人效果指标（' + res.data.error + '）。请重新加载。';
        E.renderAll();
      }
      return false;
    },

    async setGateControl(action, revision) {
      const scope = requestContext(), s = E.state;
      if (s.apiMode !== 'live' || !E.canWrite() || !s.ownerId || s.ownerId !== s.libraryCtx || s.gateControlPending) return;
      const data = s.liveEvolution?.effects?.gate_control;
      if (!data || revision !== data.revision || (action === 'force_review') === data.force_review) return;
      const pending = {};
      s.gateControlPending = pending;
      E.renderAll();
      try {
        const payload = {action, expected_revision:revision, owner_id:s.ownerId};
        if (action === 'resume') payload.confirm_resume = true;
        const result = await req("POST", "/evolution/gate-control", payload);
        if (!currentRequest(scope)) return;
        const desired = action === 'force_review';
        const receipt = result.data.gate_control;
        const acknowledged = result.status === 200 && result.data.ok && result.data.owner_id === s.ownerId &&
          receipt?.force_review === desired;
        const fresh = await this.loadEvolutionAndSkills();
        if (!currentRequest(scope)) return;
        const readback = fresh && s.liveEvolution?.effects?.gate_control;
        const verified = acknowledged && readback?.force_review === desired && readback.revision === receipt.revision;
        let message = '更改未获确认，请核对当前状态。';
        if (verified) message = desired ? '已强制人工审核。' : '已恢复评估，各组从人工档开始。';
        else if (acknowledged) message = readback ? '更改已记录，当前设置又有变更。' : '更改已记录，当前状态读取失败。';
        else if (result.status === 409) message = '设置已有变更，请核对当前状态。';
        E.toast(message, verified ? 'info' : 'warn');
      } finally {
        if (s.gateControlPending === pending) s.gateControlPending = null;
        if (currentRequest(scope)) E.renderAll();
      }
    },

    shareWorkflow(params, valid) {
      return req("POST", "/workflows/share", params, valid);
    },
    handbookPreview(params, valid) {
      return req("GET", "/handbook/preview" + qs(params), undefined, valid, {preserveOnError:true});
    },
    handbookPublish(params, valid) {
      return req("POST", "/handbook/publish", params, valid);
    },
    pitfallBinding(params, valid) {
      return pitfallRequest('GET', params, valid);
    },
    savePitfallBinding(params, valid) {
      return pitfallRequest('POST', params, valid);
    },
    async loadControl() {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return;
      const s = E.state;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const res = await req("GET", "/control" + qs({ owner_id: oid }));
      if(!currentRequest(requestScope))return null;
      if (res.status === 200 && res.data.ok) {
        s.liveControl = res.data;
        s.teamAccess = res.data.team_access || null;
        if (res.data.registration_requests && typeof res.data.registration_requests === "object") {
          s.registrationRequests = res.data.registration_requests;
          s.pendingRegCount = Number(res.data.registration_requests.pending_count || 0);
        } else {
          s.registrationRequests = { pending_count: 0, items: [] };
          s.pendingRegCount = 0;
        }
        if (res.data.current_user && res.data.current_user.is_admin && !res.data.scoped_to_owner) {
          this.loadClientFleet({ preserveOnError: true }).then(function () {
            if (currentRequest(requestScope) && E.state.route === "control") E.renderAll();
          });
        }
        if (Array.isArray(res.data.libraries)) {
          s.availableLibraries = res.data.libraries;
          if (s.libraryCtx && !s.availableLibraries.some(function (lib) { return lib.id === s.libraryCtx; })) {
            s.libraryCtx = s.ownerId;
          }
          this.syncLibrarySelect();
        }
        s.controlUsers = []; s.grants = []; s.agents = [];
        if (Array.isArray(res.data.users)) {
          s.controlUsers = res.data.users.map(function (u) {
            return {
              id: u.id, displayName: u.display_name || u.id, openId: u.open_id || "",
              isAdmin: !!u.is_admin, enabled: !!u.enabled, revision: u.revision || 0, activeSessions: null
            };
          });
        }
        if (Array.isArray(res.data.grants)) {
          s.grants = res.data.grants.map(function (g) {
            return {
              viewer: g.viewer_id, owner: g.owner_id, historyRead: !!g.history_read,
              experienceRead: !!g.experience_read, revision: g.revision || 0
            };
          });
        }
        if (Array.isArray(res.data.model_reputation)) {
          s.agents = res.data.model_reputation.map(function (r) {
            return {
              agent: r.agent_client + ":" + r.model, title: r.agent_client + " (" + r.model + ")",
              os: "PG Verified", client: r.agent_client, model: r.model, tier: r.tier,
              quota: r.effective_quota, status: r.effective_quota > 0 ? "online" : "limited",
              activeProject: "PG 主库", lastSyncAt: "实时",
              syncNote: "提议 " + r.proposed + " · 采纳 " + r.accepted + (r.alert ? " [" + r.alert + "]" : "")
            };
          });
        }
      }
    },

    async loadClientFleet(options) {
      const requestScope = requestContext();
      if (E.state.apiMode !== "live") return null;
      const res = await req("GET", "/client-fleet", undefined, undefined, Object.assign({ preserveOnError: true }, options || {}));
      if (!currentRequest(requestScope)) return null;
      if (res.status === 200 && res.data && res.data.ok) {
        E.state.clientFleet = res.data;
      }
      return res.data || null;
    },

    async postClientFleet(subpath, body, okMsg) {
      const requestScope = requestContext();
      const res = await req("POST", "/client-fleet" + subpath, body);
      if (!currentRequest(requestScope)) return null;
      if ((res.status !== 200 && res.status !== 201) || !res.data || !res.data.ok) {
        E.toast("操作失败：" + ((res.data && (res.data.detail || res.data.error)) || res.status), "danger");
        return null;
      }
      await this.loadClientFleet();
      if (!currentRequest(requestScope)) return res.data;
      if (okMsg) E.toast(okMsg);
      E.renderAll();
      return res.data;
    },

    async postControlAction(body) {
      const requestScope=requestContext();
      const res = await req("POST", "/control/action", body);
      if(!currentRequest(requestScope))return null;
      if (res.status !== 200 || !res.data.ok) {
        E.toast("权限变更失败：" + (res.data.detail || res.data.error || res.status), "danger");
        return false;
      }
      await this.loadControl();
      if(!currentRequest(requestScope))return null;
      E.toast("控制面权限已保存至 PG");
      E.renderAll();
      return true;
    },

    async postControlTeamAction(body, okMsg) {
      const requestScope = requestContext();
      const res = await req("POST", "/control/action", body);
      if (!currentRequest(requestScope)) return null;
      if ((res.status !== 200 && res.status !== 201) || !res.data || !res.data.ok) {
        E.toast("操作失败：" + ((res.data && (res.data.detail || res.data.error)) || res.status), "danger");
        return null;
      }
      const data = res.data;
      await this.loadControl();
      if (!currentRequest(requestScope)) return data;
      if (okMsg) E.toast(okMsg);
      E.renderAll();
      return data;
    },

    async refreshExperienceViews() {
      const scope=requestContext();
      const list=await this.loadExperiences({preserveOnError:true});
      if (!currentRequest(scope)) return null;
      const overview=await this.loadOverview({preserveOnError:true});
      if (!currentRequest(scope)) return null;
      return list===true && overview===true;
    },

    async writeExperience(body, options) {
      const requestScope=requestContext();
      const res = await req("POST", "/experiences/write", body);
      if(!currentRequest(requestScope))return null;
      if ((res.status !== 200 && res.status !== 201) || !res.data.ok) {
        if (options && options.returnError) return {ok:false,status:res.status,error:res.data.error || String(res.status)};
        E.toast("经验写入失败：" + (res.data.error || res.status), "danger");
        return null;
      }
      if (options && options.deferRefresh) return res.data;
      await this.loadExperiences();
      if(!currentRequest(requestScope))return null;
      await this.loadOverview();
      if(!currentRequest(requestScope))return null;
      E.renderAll();
      return res.data;
    },

    async rescueInterception(itemId, editedPayload, note) {
      const requestScope=requestContext();
      const res = await req("POST", "/interceptions/rescue", { item_id: itemId, edited_payload: editedPayload, note: note });
      if(!currentRequest(requestScope))return null;
      if (res.status !== 200 || !res.data.ok) {
        E.toast("救回失败：" + (res.data.error || res.status), "danger");
        return false;
      }
      await this.loadInterceptions();
      if(!currentRequest(requestScope))return null;
      await this.loadExperiences();
      if(!currentRequest(requestScope))return null;
      E.toast("已签发 Ticket 人工救回并写入经验库！");
      E.renderAll();
      return true;
    },

    async loadRecallAnalytics(opts = {}) {
      const s = E.state;
      if (s.apiMode !== "live") return;
      clearTimeout(recallTimer);
      const epoch = ++recallEpoch, ctx = requestContext();
      const valid = () => epoch === recallEpoch && currentRequest(ctx) && s.route === "recall-analytics";
      const {noteId, ...filters} = s.recallFilters;
      const previous = opts.beforeId ? s.liveRecallAnalytics?.traces : null;
      s.recallLoading = true;
      const [res, tuningRes] = await Promise.all([
        req("GET", "/recall-analytics" + qs({...filters, days: filters.days || "30", note_id: noteId,
          owner_id: s.libraryCtx, scope: s.recallScope, before_id: opts.beforeId}), undefined, valid),
        opts.beforeId ? Promise.resolve(null) : req("GET", "/recall-tuning", undefined, valid, { preserveOnError: true }),
      ]);
      if (!valid()) return;
      s.recallLoading = false;
      if (res.status === 200 && res.data.ok) {
        if (previous) res.data.traces.items = previous.items.concat(res.data.traces.items);
        s.liveRecallAnalytics = res.data;
        s.recallScope = res.data.scope;
      }
      if (tuningRes && tuningRes.status === 200 && tuningRes.data && tuningRes.data.ok) {
        s.recallTuning = tuningRes.data;
      }
      E.renderAll();
    },

    async saveRecallTuning(payload, okMsg) {
      const s = E.state;
      if (s.apiMode !== "live") {
        if (payload && payload.reset) {
          s.recallTuning = null;
        } else if (payload && payload.tuning) {
          s.recallTuning = Object.assign({}, s.recallTuning || { scope_type: "global", scope_id: "*", policy_version: 1, can_edit: true }, { tuning: payload.tuning });
        }
        if (okMsg) E.toast(okMsg);
        E.renderAll();
        return s.recallTuning;
      }
      const ctx = requestContext();
      s.recallTuningSaving = true;
      E.renderAll();
      const res = await req("POST", "/recall-tuning", payload || {});
      if (!currentRequest(ctx)) return null;
      s.recallTuningSaving = false;
      if (res.status !== 200 || !res.data || !res.data.ok) {
        E.toast("保存失败：" + ((res.data && (res.data.detail || res.data.error)) || res.status), "danger");
        E.renderAll();
        return null;
      }
      s.recallTuning = res.data;
      if (okMsg) E.toast(okMsg);
      E.renderAll();
      return res.data;
    },

    scheduleRecallSearch() {
      ++recallEpoch;
      clearTimeout(recallTimer);
      E.state.recallLoading = true;
      const ctx = requestContext();
      recallTimer = setTimeout(() => {
        if (currentRequest(ctx) && E.state.route === "recall-analytics") this.loadRecallAnalytics();
      }, 280);
    },

    async fetchRecallStage(opts = {}) {
      const s = E.state, baseFilters = s.recallFilters;
      const {noteId, ...filters} = baseFilters;
      const params = {...filters, days: baseFilters.days || "30",
        client: opts.client || baseFilters.client, channel: opts.channel || baseFilters.channel,
        q: opts.q !== undefined ? opts.q : baseFilters.q, note_id: noteId,
        owner_id: s.libraryCtx, scope: s.recallScope, verdict: opts.stage || "all",
        source: opts.source || "", limit: 50, before_id: opts.beforeId || ""};
      if (s.apiMode === "sandbox") {
        return E.demoRecallAnalytics({...params, noteId, beforeId: opts.beforeId});
      }
      if (s.apiMode !== "live") return null;
      const ctx = requestContext();
      const valid = () => currentRequest(ctx) && (!opts.valid || opts.valid());
      const res = await req("GET", "/recall-analytics" + qs(params), undefined, valid, {preserveOnError: true});
      return valid() && res.status === 200 && res.data.ok ? res.data : null;
    },

    async fetchRecallChain(id) {
      const s = E.state;
      if (s.apiMode === "sandbox") {
        const row = E.demoRecallAnalytics({...E.defaultRecallFilters()}).traces.items.find(item => item.id === Number(id));
        if (!row) return null;
        return { impression: row, experience: row, receipt: {...row, latency_ms: 1000}, outcome: row,
          dialogue: {permitted: true, available: true, evidence_lines: [2], messages: [
            {line: 1, role: "user", text: "三页记录都读到了吗？"},
            {line: 2, role: "assistant", text: "已逐页核对游标和总条数，三页齐全。"}]} };
      }
      if (s.apiMode !== "live") return null;
      const modalEpoch = E.modalEpoch;
      const valid = () => modalEpoch === E.modalEpoch;
      const res = await req("GET", "/recall-analytics/chain" + qs({
        owner_id: s.libraryCtx, scope: s.recallScope, impression_id: id
      }), undefined, valid, {preserveOnError: true});
      return res.status === 200 && res.data.ok ? res.data.chain : null;
    },

    async refreshRecallAfterFeedback(id) {
      if (E.state.route !== "recall-analytics") return;
      const ctx = requestContext();
      await this.loadRecallAnalytics();
      if (!currentRequest(ctx) || E.state.route !== "recall-analytics") return;
      const st = E.state.recallStageDrawer;
      if (st?.open && typeof E.reloadRecallStageDrawer === "function") {
        await E.reloadRecallStageDrawer({preservePages: true});
      }
      if (currentRequest(ctx) && String(E.state.selectedRecallChainId) === String(id)) {
        await E.openL3Drawer("open-recall-chain", {id, fromStage: E.state.recallStageDrawer?.open ? "1" : ""});
      }
    },

    async fetchDeliveryRecords(opts) {
      const scope=requestContext();
      if (E.state.apiMode !== "live") return null;
      const cfg = (opts && typeof opts === "object") ? opts : { beforeId: opts || "" };
      const res=await req("GET", "/experience-deliveries"+qs({
        owner_id:E.state.libraryCtx,
        before_id:cfg.beforeId || "",
        note_id:cfg.noteId || "",
        adoption:cfg.adoption && cfg.adoption !== "all" ? cfg.adoption : "",
        outcome:cfg.outcome && cfg.outcome !== "all" ? cfg.outcome : "",
      }));
      return currentRequest(scope) && res.status===200 && res.data.ok ? res.data : null;
    },

    async submitDeliveryFeedback(impressionId, verdict, note) {
      const scope = requestContext();
      if (E.state.apiMode !== "live") return { ok: false, error: "not_live" };
      const res = await req("POST", "/experience-deliveries/feedback", {
        owner_id: E.state.libraryCtx,
        impression_id: Number(impressionId),
        verdict: String(verdict || ""),
        note: String(note || "").trim(),
      });
      if (!currentRequest(scope)) return null;
      if (res.status !== 200 || !res.data || !res.data.ok) {
        return { ok: false, status: res.status, error: (res.data && (res.data.detail || res.data.error)) || String(res.status) };
      }
      const item = res.data.item;
      const nc = res.data.note_confidence;
      if (item && item.note_id) {
        const exp = (E.state.experiences || []).find(function (x) { return x.id === item.note_id; });
        if (exp) {
          if (nc) {
            exp.betaA = nc.confidence_a;
            exp.betaB = nc.confidence_b;
            exp.stability = nc.stability;
            exp.useCount = nc.use_count;
            exp.lastUsedAt = nc.last_used_at;
            if (nc.status) exp.status = nc.status;
          }
          if (res.data.recall_stats) exp.recallStats = res.data.recall_stats;
        }
      }
      await this.refreshRecallAfterFeedback(impressionId);
      if (!currentRequest(scope)) return null;
      if (item && syncHistoryRecallItem(item) && E.state.route === "history") {
        E.renderAll();
      }
      if (E.state.route === "evolution") {
        this.loadEvolutionAndSkills().then(function () { if (currentRequest(scope)) E.renderAll({ keepHead: true }); });
      } else if (E.state.route === "experiences") {
        E.renderAll({ onlyDetail: true });
      }
      return res.data;
    },

    async aiReviewDelivery(impressionId, force) {
      const scope = requestContext();
      if (E.state.apiMode !== "live") return { ok: false, error: "not_live" };
      const res = await req("POST", "/experience-deliveries/ai-review", {
        owner_id: E.state.libraryCtx,
        impression_id: Number(impressionId),
        force: !!force,
      });
      if (!currentRequest(scope)) return null;
      if (res.status !== 200 || !res.data || !res.data.ok) {
        return { ok: false, status: res.status, error: (res.data && (res.data.detail || res.data.error)) || String(res.status) };
      }
      await this.refreshRecallAfterFeedback(impressionId);
      if (!currentRequest(scope)) return null;
      if (res.data.item && syncHistoryRecallItem(res.data.item) && E.state.route === "history") {
        E.renderAll();
      }
      if (E.state.route === "evolution") {
        this.loadEvolutionAndSkills().then(function () { if (currentRequest(scope)) E.renderAll({ keepHead: true }); });
      }
      return res.data;
    },

    async ensureHistoryRecallLoaded(blockId, recallId) {
      const scope = requestContext(), s = E.state;
      if (s.apiMode !== "live" || !blockId || !recallId) return false;
      const blk = (s.historyBlocks || []).find(function (b) { return b.id === blockId; });
      if (!blk) return false;
      if (!blk._turnsLoaded) {
        await this.loadBlockTurns(blockId, false);
        if (!currentRequest(scope)) return false;
      }
      const isPlaced = function () {
        if (typeof E.placeHistoryRecalls !== "function") return true;
        const p = E.placeHistoryRecalls(E.historyMessages(blk), blk.experienceRecalls || [], blk);
        return p.placedIds.has(Number(recallId));
      };
      for (let i = 0; i < 12 && (blk._startOffset>0 || blk._hasMore) && !blk._turnsError && !isPlaced(); i++) {
        await this.loadBlockTurns(blockId, true);
        if (!currentRequest(scope)) return false;
      }
      return isPlaced();
    },

    async loadRemainingHistoryRecalls(blockId) {
      const scope = requestContext(), s = E.state;
      if (s.apiMode !== "live" || !blockId) return false;
      const blk = (s.historyBlocks || []).find(function (b) { return b.id === blockId; });
      if (!blk) return false;
      const hasUnloaded = function () {
        if (typeof E.placeHistoryRecalls !== "function") return false;
        const p = E.placeHistoryRecalls(E.historyMessages(blk), blk.experienceRecalls || [], blk);
        return p.unplacedEarlier.length > 0 || p.unplacedLater.length > 0;
      };
      for (let i = 0; i < 12 && (blk._startOffset>0 || blk._hasMore) && !blk._turnsError && hasUnloaded(); i++) {
        await this.loadBlockTurns(blockId, true);
        if (!currentRequest(scope)) return false;
      }
      return !hasUnloaded();
    },

    async openHistorySession(sessionId, projectHint, focusImpressionId, historyOwner) {
      if (E.state.apiMode !== "live" || !sessionId) return { ok: false, found: false };
      if (historyOwner && historyOwner !== E.state.libraryCtx) {
        const allowed = E.state.availableLibraries?.some(lib => lib.id === historyOwner &&
          (lib.id === E.state.ownerId || lib.can_read_history));
        if (!allowed || !await this.switchLibrary(historyOwner, "history")) return {ok: false, found: false};
      }
      const scope = requestContext();
      const s = E.state;
      const oid = s.libraryCtx === s.ownerId ? "" : s.libraryCtx;
      const res = await req("GET", "/history" + qs({ view: "resolve_session", session_id: sessionId, owner_id: oid }));
      if (!currentRequest(scope)) return null;
      if (res.status !== 200 || !res.data || !res.data.ok || !res.data.found || !res.data.block) {
        return { ok: true, found: false };
      }
      const blk = res.data.block;
      E.cancelRecallStageSearch?.();
      s.recallStageDrawer = null;
      s.route = "history";
      s.histSubtab = "browse";
      s.histOnlyRecalled = false;
      s.histRecallContextOnly = false;
      s.histFocusRecallId = focusImpressionId ? Number(focusImpressionId) : null;
      s.histQuery = "";
      s.histDateFrom = "";
      s.histDateTo = "";
      s.histGrouping = "project";
      if (blk.project) {
        s.histScope = "projects";
        s.selectedProjectKey = blk.project;
      } else if (projectHint) {
        s.histScope = "projects";
        s.selectedProjectKey = projectHint;
      } else {
        s.histScope = "unassigned";
      }
      s.selectedBlockId = blk.block_id;
      if (typeof root.location !== "undefined") root.location.hash = "#history";
      E.renderAll();
      await this.loadHistory();
      if (!currentRequest(scope)) return null;
      if (!s.historyBlocks.some(function (b) { return b.id === blk.block_id; })) {
        s.historyBlocks = [{
          id: blk.block_id,
          project: blk.project || null,
          workspacePath: "",
          title: blk.title || blk.block_id,
          sourceRef: "pg:" + blk.block_id,
          ...historyMetadata(blk),
          bm25: 0, trgm: 0, vector: 0, rrf: 1, hasAttachment: false, attachmentBytes: 0, transcript: [],
        }].concat(s.historyBlocks || []);
      }
      s.selectedBlockId = blk.block_id;
      await this.loadBlockTurns(blk.block_id);
      if (!currentRequest(scope)) return null;
      let focusRecall = false;
      if (s.histFocusRecallId) {
        focusRecall = await this.ensureHistoryRecallLoaded(blk.block_id, s.histFocusRecallId);
        if (!currentRequest(scope)) return null;
      }
      E.renderAll({ focusRecall, openLatest: !focusRecall });
      if (s.histFocusRecallId && typeof root.document !== "undefined") {
        const card = root.document.getElementById("hist-recall-" + s.histFocusRecallId);
        if (card && typeof card.scrollIntoView === "function") {
          card.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      }
      return { ok: true, found: true, block: blk };
    },

    async fetchExpTrace(noteId) {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return null;
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("GET", "/experiences/" + encodeURIComponent(noteId) + "/trace" + qs({ owner_id: oid }), undefined, undefined, {preserveOnError:true});
      if(!currentRequest(requestScope))return null;
      if (res.status !== 200 || !res.data.ok) return null;
      if (res.data.note && res.data.note.id === noteId) res.data.normalizedNote = normalizeExp(res.data.note);
      return res.data;
    },

    async fetchEvidenceContext(ref) {
      const requestScope=requestContext();
      if (E.state.apiMode !== "live") return null;
      const oid = E.state.libraryCtx === E.state.ownerId ? "" : E.state.libraryCtx;
      const res = await req("GET", "/evidence-context" + qs({ ref: ref, owner_id: oid }));
      if(!currentRequest(requestScope))return null;
      return res.status === 200 && res.data.ok ? res.data : null;
    },

    reviewSubmitting(uid) {
      const active = reviewSubmissions.get(uid);
      return !!active && currentRequest(active);
    },

    async decideProposal(uid, verdict, reason, edits, note = "", options = null) {
      if (this.reviewSubmitting(uid)) return false;
      const scope = requestContext();
      const found = E.findInboxProposal ? E.findInboxProposal(uid) : E.state.proposals.find(x => x.uid === uid);
      const prev = found ? Object.assign({}, found) : null;
      const wantReveal = !!(options && options.revealInPlace);
      const onCard = () => currentRequest(scope) && E.state.route === "review-inbox" && E.state.selectedProposalUid === uid;
      reviewSubmissions.set(uid, scope);
      let updated = false;
      let stayedOnCard = false;
      try {
        if (onCard()) E.renderAll({onlyDetail:true});
        const res = await req("POST", "/review-inbox/decide", { proposal_uid: uid, user_verdict: verdict, user_reason: reason, edited_payload: edits, note: note });
        if (!currentRequest(scope)) return null;
        if (res.status !== 200 || !res.data.ok) {
          const messages = {
            equivalent_note_edit_conflict: "已有相同经验，分类或重要性与本次编辑不同。请在经验库修改正式条目后再采纳，或调整本次编辑。",
            review_edit_verification_unavailable: "暂时无法核对修订稿与相似经验。本次未采纳，修订内容已保留，请稍后重试。",
            review_edit_changed: "核对期间，提案或参照经验已更新。本次未采纳，修订内容已保留，请重新核对后再提交。",
            review_decision_busy: "这条规则正在处理，请稍后重试。"
          };
          const noReceipt = res.data.error === "network_unavailable" || [502,504].includes(res.status);
          const message = messages[res.data.error] || (noReceipt
            ? "未收到审核结果。请先查看已处理记录，确认是否还需要重试。"
            : "提交失败：" + (res.data.error || res.status));
          if (E.state.route !== "review-inbox" || onCard()) E.toast(message, "danger");
          return false;
        }
        if (res.data.counts) {
          E.state.liveMetrics = Object.assign({}, E.state.liveMetrics, {
            pending_live: res.data.counts.live,
            pending_backfill: res.data.counts.backfill
          });
        }
        if (res.data.track_agreement) E.state.trackAgreement = res.data.track_agreement;
        stayedOnCard = wantReveal && !!prev && onCard() && E.state.inboxView !== "reviewed";
        if (stayedOnCard) {
          const rev = res.data.review || { user_verdict: verdict, user_reason: reason || null, note: note || "" };
          E.state.revealedProposal = Object.assign({}, prev, {
            status: verdict === "reject" ? "rejected" : "approved",
            rejectReason: verdict === "reject" ? (reason || rev.user_reason || null) : null,
            review: rev,
            gateVerdict: res.data.gate_verdict !== undefined ? res.data.gate_verdict : prev.gateVerdict,
            gateReason: res.data.gate_reason || "",
            confidence: res.data.gate_confidence != null ? res.data.gate_confidence : null,
            gateChain: Array.isArray(res.data.gate_chain) ? res.data.gate_chain : (prev.gateChain || []),
            gateAgreement: res.data.gate_agreement === true || res.data.gate_agreement === false ? res.data.gate_agreement : null,
            decisionState: res.data.state || (verdict === "reject" ? "rejected" : "accepted"),
            _revealedAfterSubmit: true
          });
          E.state.selectedProposalUid = uid;
          E.state.editingUid = null;
          E.state.rejectBoxOpen = false;
          await this.loadInbox({ keepReveal: true });
        } else {
          if (wantReveal && !onCard() && E.state.route === "review-inbox") E.toast("上一条审阅已提交", "info");
          await this.loadInbox();
        }
        if (!currentRequest(scope)) return null;
        updated = true;
        return true;
      } finally {
        if (reviewSubmissions.get(uid) === scope) reviewSubmissions.delete(uid);
        if (currentRequest(scope) && updated) E.renderAll({preserveReviewEditor: !stayedOnCard});
        else if (onCard()) E.renderAll({onlyDetail:true});
      }
    },

    async rollbackDryRun(model) {
      const requestScope=requestContext();
      return await req("POST", "/experiences/rollback", { mode: "dry_run", agent_client: "codex", model: model });
    },

    async rollbackExecute(plan) {
      const requestScope=requestContext();
      return await req("POST", "/experiences/rollback", { mode: "execute", plan: plan });
    },

    async resetCircuit(track) {
      const requestScope=requestContext();
      const res = await req("POST", "/control/action", { action: "reset_circuit", track: track || "live" });
      if(!currentRequest(requestScope))return null;
      if (res.status !== 200 || !res.data.ok) {
        E.toast("解除熔断失败：" + ((res.data && res.data.error) || res.status), "danger");
        return false;
      }
      await this.loadOverview();
      if(!currentRequest(requestScope))return null;
      await this.loadPipeline();
      if(!currentRequest(requestScope))return null;
      E.toast("已解除熔断并恢复实时提炼调度", "info");
      E.renderAll();
      return true;
    }
  };
})(typeof window !== "undefined" ? window : globalThis);
