/* EvolvMem Web Console v2 — L3 Deep Inspection Drawers & Owner Rescue Modal */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = E.esc || function (v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  };

  let requestEpoch = 0;

  function byId(id) {
    return typeof root.document !== "undefined" ? root.document.getElementById(id) : null;
  }
  function currentResponse(){
    const ticket=E.session?E.session.capture():null;
    return ()=>!ticket || (E.session && E.session.isCurrent(ticket));
  }

  function kvCell(k, v, mono) {
    return `<div class="kv-cell"><div class="kv-k">${k}</div><div class="kv-v ${mono ? "mono" : ""}">${v}</div></div>`;
  }

  function renderHistoryRecallDrawerBody(block, filter) {
    const recalls = Array.isArray(block && block.experienceRecalls) ? block.experienceRecalls : [];
    const placement = typeof E.placeHistoryRecalls === "function"
      ? E.placeHistoryRecalls(E.historyMessages ? E.historyMessages(block) : (block.messages || []), recalls, block)
      : { placedIds: new Set(), unplacedLater: [] };
    const unloaded = new Set([...(placement.unplacedEarlier || []), ...placement.unplacedLater].map(r => r.id));
    const f = filter || E.state.histRecallDrawerFilter || "all";
    const tabs = [
      ["all", "全部 (" + recalls.length + ")"],
      ["used", "已采用 (" + recalls.filter(function (r) { return r.adoption === "used"; }).length + ")"],
      ["dismissed", "未采用·不适用 (" + recalls.filter(function (r) { return r.adoption === "not_used" || r.adoption === "inapplicable"; }).length + ")"],
      ["unknown", "待核实 (" + recalls.filter(function (r) { return !["used", "not_used", "inapplicable"].includes(r.adoption); }).length + ")"],
    ];
    const filtered = recalls.filter(function (r) {
      if (f === "used") return r.adoption === "used";
      if (f === "dismissed") return r.adoption === "not_used" || r.adoption === "inapplicable";
      if (f === "unknown") return !["used", "not_used", "inapplicable"].includes(r.adoption);
      return true;
    });
    const filterBar = '<div class="usage-filter-bar" role="group" aria-label="按采纳状态筛选">' +
      tabs.map(function (pair) {
        return '<button type="button" class="btn btn-sm' + (f === pair[0] ? " btn-primary" : "") + '" data-act="hist-recall-drawer-filter" data-val="' + esc(pair[0]) + '">' + esc(pair[1]) + "</button>";
      }).join("") +
      "</div>";
    const rows = filtered.map(function (r, idx) {
      const L = deliveryLabels(r);
      const isPlaced = placement.placedIds.has(r.id);
      const needsPage = unloaded.has(r.id);
      const sameLib = !r.owner_id || r.owner_id === E.state.libraryCtx;
      const titleText = r.problem || (r.has_note ? "查看经验原文" : "经验原文暂不可用");
      const titleHtml = r.has_note && sameLib
        ? '<button type="button" class="usage-note-link" data-act="open-delivery-note" data-id="' + esc(r.note_id) + '" data-from-history="1">' + esc(titleText) + "</button>"
        : "<strong>" + esc(titleText) + "</strong>";
      const matchMeta = typeof E.formatMatchMeta === "function" ? E.formatMatchMeta(r) : "";
      const refPreview = (r.solution || r.reusable_experience || "").trim();
      const jumpBtn = '<button type="button" class="btn btn-sm btn-primary" data-act="jump-history-recall" data-id="' + esc(r.id) + '">' +
        (isPlaced ? "跳到该轮对话 →" : needsPage ? "加载并跳到该轮 →" : "高亮记录") + "</button>";
      const extraActions = (!isPlaced && typeof E.renderHistoryRecallActions === "function")
        ? E.renderHistoryRecallActions(r, "hist-drawer-note") : "";
      return '<article class="hist-recall-drawer-row" data-history-recall-drawer-row="' + esc(r.id) + '">' +
        '<div class="hist-recall-drawer-meta"><span class="mono">#' + (idx + 1) + " · " + esc(L.displayTime) + " · " + esc(L.entry) + "</span>" +
        (matchMeta ? '<span class="hist-recall-match-meta mono">' + esc(matchMeta) + "</span>" : "") +
        "</div>" +
        titleHtml +
        '<div class="usage-status"><span class="usage-tag ' + L.adoptCls + '">' + esc(L.adopted) + '</span><span class="usage-tag ' + L.outcomeCls + '">' + esc(L.result) + "</span>" + L.sourceBadge + "</div>" +
        (refPreview ? '<p class="hist-recall-drawer-ref"><b>召回内容：</b>' + esc(refPreview.length > 140 ? refPreview.slice(0, 140) + "…" : refPreview) + "</p>" : "") +
        (r.note ? '<p class="usage-note"><strong>' + esc(r.reason === "agent_explicit_report" ? "智能体回报说明：" : L.noteLabel) + "</strong>" + esc(r.note) + "</p>" : "") +
        '<div class="hist-recall-drawer-actions">' + jumpBtn + "</div>" +
        extraActions +
        "</article>";
    }).join("");
    return '<div id="hist-recall-drawer" data-block-id="' + esc(block.id) + '">' + filterBar +
      (rows || '<p class="muted">当前筛选下没有召回记录。</p>') + "</div>";
  }

  function openHistoryRecallDrawer(blockId) {
    const s = E.state;
    const block = (s.historyBlocks || []).find(function (b) { return b.id === (blockId || s.selectedBlockId); });
    if (!block) return unavailable("召回目录", "请先选择一个历史会话。");
    const html = renderHistoryRecallDrawerBody(block, s.histRecallDrawerFilter || "all");
    return openD("本会话召回目录 (" + ((block.experienceRecalls && block.experienceRecalls.length) || 0) + ")", html, "历史会话 · 按轮次跳查与核对");
  }
  E.refreshHistoryRecallDrawer = function () {
    const el = byId("hist-recall-drawer");
    if (!el) return;
    const bid = el.getAttribute("data-block-id") || E.state.selectedBlockId;
    const block = (E.state.historyBlocks || []).find(function (b) { return b.id === bid; });
    if (!block) return;
    const body = byId("drawer-body");
    if (body) body.innerHTML = renderHistoryRecallDrawerBody(block, E.state.histRecallDrawerFilter || "all");
  };

  function openD(title, bodyHtml, sub) {
    requestEpoch += 1;
    if (!E.isProduction()) bodyHtml = '<div class="banner banner-warn">离线演示：内容为示例，不代表现网数据。</div>' + bodyHtml;
    if (E.openDrawer) return E.openDrawer(title, bodyHtml, sub);
  }

  function drawerToken() {
    return {request: requestEpoch, drawer: E.drawerEpoch || 0, state: E.state,
      library: E.state.libraryCtx, libraryEpoch: E.state.libraryEpoch || 0,
      sessionCurrent: currentResponse()};
  }

  function writeDrawer(token, html) {
    if (!token.sessionCurrent() || token.request !== requestEpoch || token.drawer !== (E.drawerEpoch || 0) ||
        token.state !== E.state || token.library !== E.state.libraryCtx ||
        token.libraryEpoch !== (E.state.libraryEpoch || 0)) return;
    const body = byId("drawer-body");
    if (body) body.innerHTML = html;
  }

  function modalToken() {
    return {request: requestEpoch, modal: E.modalEpoch || 0, state: E.state,
      library: E.state.libraryCtx, libraryEpoch: E.state.libraryEpoch || 0,
      sessionCurrent: currentResponse()};
  }

  function modalCurrent(token) {
    return token.sessionCurrent() && token.request === requestEpoch && token.modal === (E.modalEpoch || 0) &&
      token.state === E.state && token.library === E.state.libraryCtx &&
      token.libraryEpoch === (E.state.libraryEpoch || 0);
  }

  function writeModal(token, html) {
    if (!modalCurrent(token)) return;
    const body = byId("modal-body");
    if (body) body.innerHTML = html;
  }

  function unavailable(title, detail) {
    return openD(title, E.unavailablePanel("尚未接入 / 未核验", detail), "三级诊断 · 实际数据边界");
  }

  const usageReasons = {
    awaiting_analysis:'等待后台核对', awaiting_turn_end:'等待本轮结束', turn_interrupted:'本轮已中断，未取得完整结果',
    insufficient_evidence:'缺少能对应这条经验的执行记录或用户反馈', ambiguous_event_clock:'记录时间顺序不清，暂时无法判断',
    verification_failed:'对应的验证执行失败', targeted_test_passed:'对应的测试已通过', failed_then_passed:'同一项测试先失败、后通过',
    command_recovered:'同一校验命令先失败、后恢复', command_exit_zero_without_baseline:'命令执行成功，缺少此前失败的对照',
    exit_zero_without_test_result:'命令执行成功，缺少测试通过的证据', mixed_verification_results:'多项检查结果不一致',
    rule_signature_matched_succeeded:'命令或规则特征命中且执行成功',
    rule_signature_matched_failed:'命令或规则特征命中但执行失败',
    rule_signature_referenced:'工具调用引用了该经验的特征',
    agent_explicit_report:'智能体主动回报',
    owner_manual_feedback:'本人人工校准',
    llm_semantic_review:'AI 语义复核（基于会话片段，供参考）',
    reported:'已收到显式反馈',
    manual_verified:'已由本人人工校准',
    legacy_skipped:'历史交付记录已跳过自动核对',
    user_declined:'用户明确表示未采用', user_reported_success:'用户确认采用后问题已解决',
    user_reported_failure:'用户反馈采用后问题仍在', user_reported_use:'用户确认已采用，尚无效果反馈',
    user_corrected_method:'用户纠正了执行的方法', user_reported_inapplicable:'用户反馈该经验不适用',
    ambiguous_archive_device:'多个设备归档待核对', archive_unavailable:'等待会话归档', archive_read_unavailable:'归档暂时无法读取',
    archive_session_mismatch:'归档与会话不一致', archive_hash_mismatch:'归档完整性校验未通过',
    invalid_archive_record:'归档记录格式异常', unsupported_or_incomplete_archive:'归档格式待核对或内容尚不完整'
  };
  let lastDeliveryCtx = { before: '', noteId: '', adoption: 'all' };
  function label(map, key, fallback) {
    return Object.prototype.hasOwnProperty.call(map,key) ? map[key] : fallback;
  }
  function deliveryPageButton(text, opts) {
    const o = typeof opts === 'string' ? { before: opts, noteId: lastDeliveryCtx.noteId, adoption: lastDeliveryCtx.adoption } : (opts || {});
    return '<button type="button" class="btn btn-sm' + (o.active ? ' btn-primary' : '') + '" data-act="open-impressions-l3" data-before="' +
      esc(o.before || '') + '" data-note-id="' + esc(o.noteId || '') + '" data-adoption="' + esc(o.adoption || 'all') + '">' + text + '</button>';
  }
  function deliveryLabels(r) {
    const adopted = label({used:'已采用',not_used:'未采用',inapplicable:'本场景不适用'}, r.adoption, '采用情况未知');
    const adoptCls = r.adoption==='used' ? 'usage-used' : (r.adoption==='not_used' || r.adoption==='inapplicable') ? 'usage-muted' : '';
    const result = label({success:'验证成功',failure:'验证失败'}, r.outcome, '效果未知');
    const outcomeCls = r.outcome==='failure' ? 'usage-failed' : r.outcome==='success' ? 'usage-used' : '';
    const reason = label(usageReasons, r.reason, '暂缺可核对的判断依据');
    const entry = label({'prompt-submit':'提问线索 (L1)','context-trigger':'思考/上下文触发 (L1)','session-start':'会话启动时','instant-trigger':'报错即时提醒',mcp:'智能体主动查询',mcp_expand:'按需展开 (L2)'}, r.channel, '其他入口');
    const client = label({'unified-mcp':'统一记忆服务',antigravity:'Antigravity (反重力)',codex:'Codex 客户端',dsh:'DSH 客户端',claude:'Claude 客户端',unknown:'未记录'}, r.resolved_client || r.agent_client, r.resolved_client || r.agent_client || '未记录');
    const model = r.model && r.model!=='unknown' ? r.model : '未记录';
    const time = r.delivered_at ? new Date(r.delivered_at) : null;
    const displayTime = (E.formatHistoryTime && r.delivered_at)
      ? E.formatHistoryTime(r.delivered_at)
      : (time && !Number.isNaN(time.getTime()) ? time.toLocaleString('zh-CN',{hour12:false}) : '时间未记录');
    const sourceBadge = r.reason === 'owner_manual_feedback'
      ? '<span class="usage-tag usage-manual">人工校准</span>'
      : r.reason === 'llm_semantic_review'
        ? '<span class="usage-tag usage-ai">AI 语义复核</span>'
        : r.reason === 'agent_explicit_report'
          ? '<span class="usage-tag">智能体回报</span>'
          : '';
    const noteLabel = r.reason === 'llm_semantic_review' ? 'AI 复核结论：' : r.reason === 'owner_manual_feedback' ? '你的校准备注：' : '反馈说明：';
    const latestCheck = r.check_status && !['checked','awaiting_analysis','reported','manual_verified','legacy_skipped',r.reason].includes(r.check_status)
      ? label(usageReasons, r.check_status, '暂未完成核对') : '';
    return { adopted, adoptCls, result, outcomeCls, reason, entry, client, model, displayTime, sourceBadge, noteLabel, latestCheck };
  }
  E.deliveryLabels = deliveryLabels;

  function renderDelivery(r, ctx) {
    const c = ctx || lastDeliveryCtx;
    const L = deliveryLabels(r);
    const title=r.problem || (r.has_note ? '查看经验原文' : '经验原文暂不可用');
    const action=r.has_note
      ? '<button type="button" class="usage-note-link" data-act="open-delivery-note" data-id="'+esc(r.note_id)+'" data-before="'+esc(c.before || '')+'" data-note-id="'+esc(c.noteId || '')+'" data-adoption="'+esc(c.adoption || 'all')+'">'+esc(title)+'</button>'
      : '<strong>'+esc(title)+'</strong>';
    const archived=r.archive_id ? '<p>归档 '+esc(r.archive_id)+(r.evidence_lines?.length ? ' · 原文第 '+esc(r.evidence_lines.join('、'))+' 行' : '')+'</p>'
      : (r.evidence_lines?.length ? '<p>会话消息序号：第 '+esc(r.evidence_lines.join('、'))+' 条</p>' : '');
    const noteBox = r.note
      ? '<p class="usage-note"><strong>' + L.noteLabel + '</strong>' + esc(r.note) +
        (r.review_model ? ' <small class="muted mono">(' + esc(r.review_model) + ')</small>' : '') + '</p>'
      : '';
    const latestCheck=L.latestCheck
      ? '<p class="muted" style="font-size:12.5px">最近核对：'+esc(L.latestCheck)+'。此处保留上次结果。</p>' : '';
    const jumpBtn = r.session_id
      ? '<button type="button" class="btn btn-sm" data-act="open-delivery-session" data-session="'+esc(r.session_id)+'" data-project="'+esc(r.project || '')+'" data-impression-id="'+esc(r.id)+'">打开当时对话 →</button>'
      : '';
    const canRate = !!r.can_rate && E.canWrite();
    const rateBar = canRate
      ? '<div class="usage-actions" role="group" aria-label="校准这条召回记录">' +
          '<button type="button" class="btn btn-sm' + (r.adoption === 'used' && r.outcome === 'success' && r.reason === 'owner_manual_feedback' ? ' btn-ok' : '') + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="helpful">✓ 有帮助</button>' +
          '<button type="button" class="btn btn-sm' + (r.adoption === 'used' && r.outcome === 'failure' && r.reason === 'owner_manual_feedback' ? ' btn-danger' : '') + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="failed">✕ 用后失败</button>' +
          '<button type="button" class="btn btn-sm' + (r.adoption === 'not_used' && r.reason === 'owner_manual_feedback' ? ' btn-primary' : '') + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="not_used">没用上</button>' +
          '<button type="button" class="btn btn-sm' + (r.adoption === 'inapplicable' && r.reason === 'owner_manual_feedback' ? ' btn-primary' : '') + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="inapplicable">不适用</button>' +
          (r.session_id ? '<button type="button" class="btn btn-sm" data-act="ai-review-delivery" data-id="' + esc(r.id) + '" data-force="' + (r.check_status === 'manual_verified' ? '1' : '0') + '">' + (r.reason === 'llm_semantic_review' ? '重跑 AI 复核' : 'AI 复核对话') + '</button>' : '') +
          jumpBtn +
        '</div>' +
        '<input type="text" id="delivery-note-' + esc(r.id) + '" class="usage-note-input" maxlength="400" placeholder="可选：补充一句原因（如“算利润时直接用上了”），再点上方按钮保存" value="' + esc(r.reason === 'owner_manual_feedback' ? (r.note || '') : '') + '" />'
      : (jumpBtn ? '<div class="usage-actions">' + jumpBtn + '</div>' : '');
    return '<article class="usage-row" data-delivery-row="'+esc(r.id)+'"><div class="usage-meta">'+esc(L.displayTime)+' · '+esc(L.entry)+'</div>'+action+
      '<div class="usage-status"><span class="usage-tag '+L.adoptCls+'">'+L.adopted+'</span>'+
      '<span class="usage-tag '+L.outcomeCls+'">'+L.result+'</span>'+L.sourceBadge+'</div>'+
      '<p class="usage-reason">'+esc(L.reason)+'</p>'+noteBox+latestCheck+rateBar+
      '<details class="usage-context"><summary>交付详情</summary><p>客户端：'+esc(L.client)+' · 模型：'+esc(L.model)+'</p>'+
      '<p>本组累计交付 '+esc(r.hits)+' 次（同一经验、入口、客户端和模型）</p>'+
      '<p>经验编号：'+esc(r.note_id)+'<br>交付记录：'+esc(r.id)+'<br>会话编号：'+esc(r.session_id || '未记录')+'</p>'+archived+'</details></article>';
  }
  E.renderDeliveryRow = renderDelivery;
  E.updateDeliveryRow = function (item) {
    if (!item || typeof root.document === 'undefined') return;
    const node = root.document.querySelector('[data-delivery-row="' + String(item.id) + '"]');
    if (node) node.outerHTML = renderDelivery(item, lastDeliveryCtx);
  };
  async function openDeliveryRecords(opts) {
    const ctx = typeof opts === 'string'
      ? { before: opts, noteId: '', adoption: 'all' }
      : { before: (opts && opts.before) || '', noteId: (opts && opts.noteId) || '', adoption: (opts && opts.adoption) || 'all' };
    lastDeliveryCtx = ctx;
    const title = ctx.noteId ? '单条经验召回与采用记录' : '经验曝光与采用记录';
    openD(title, '<p role="status">正在读取交付记录…</p>', '进化工坊');
    const token=drawerToken();
    let page;
    try { page=await E.api.fetchDeliveryRecords({ beforeId: ctx.before, noteId: ctx.noteId, adoption: ctx.adoption }); } catch (_) { page=null; }
    if (!page || !Array.isArray(page.items)) {
      writeDrawer(token,'<p>采用记录读取失败。</p>'+deliveryPageButton('重新读取', ctx));
      return;
    }
    const filterTabs = [['all','全部'],['used','已采用'],['inapplicable','不适用'],['not_used','未采用'],['unknown','未知']];
    const filterBar = '<div class="usage-filter-bar" role="group" aria-label="按采用状态筛选">' +
      filterTabs.map(([k, lbl]) => deliveryPageButton(lbl, { before: '', noteId: ctx.noteId, adoption: k, active: ctx.adoption === k })).join('') +
      (ctx.noteId ? deliveryPageButton('查看全库全部记录', { before: '', noteId: '', adoption: 'all' }) : '') +
      '</div>' +
      (ctx.noteId ? '<div class="banner" style="margin-bottom:10px"><span>当前仅筛选经验 <code class="mono">' + esc(ctx.noteId) + '</code> 的召回交付记录。</span></div>' : '');
    const rows=page.items.map(r=>renderDelivery(r, ctx)).join('');
    const nav=(ctx.before ? deliveryPageButton('返回最新记录', { before: '', noteId: ctx.noteId, adoption: ctx.adoption }) : '')+
      (page.next_before_id ? deliveryPageButton('查看更早记录', { before: page.next_before_id, noteId: ctx.noteId, adoption: ctx.adoption }) : '');
    writeDrawer(token, filterBar + (rows || '<p class="muted">当前筛选条件下暂无交付记录。</p>') + '<div class="usage-nav">' + nav + '</div>');
  }
  E.openRuleLink = function (rule) {
    if (rule.error) return openD("经验原文", "<p>" + esc(rule.error) + "</p>", "Codex · 采纳的规则");
    return openDeliveryOriginal(rule.id, {linkedOwner:rule.owner});
  };

  async function openDeliveryOriginal(id, opts) {
    const ctx = typeof opts === 'string' ? { before: opts, noteId: lastDeliveryCtx.noteId, adoption: lastDeliveryCtx.adoption } : (opts || lastDeliveryCtx);
    const fromHistory = !!(ctx && ctx.fromHistory);
    const back = fromHistory || ctx.linkedOwner ? '' : deliveryPageButton('返回采用记录', ctx);
    const source = ctx.linkedOwner ? 'Codex · ' + E.currentLibraryLabel() : fromHistory ? '历史会话 · 经验原文' : '进化工坊';
    openD('经验原文', back + '<p role="status">正在读取经验库原文…</p>', source);
    const token=drawerToken();
    let response;
    try { response=await E.api.fetchExpTrace(id); } catch (_) { response=null; }
    const n=response && response.note;
    if (!n || n.id!==id || (ctx.linkedOwner && (token.library!==ctx.linkedOwner || response.owner_id!==ctx.linkedOwner))) {
      writeDrawer(token, back+'<p>暂时无法读取这条经验。请核对链接和当前账号的阅读权限。</p>');
      return;
    }
    const rs = n.recall_stats || {};
    const fields=[['问题',n.problem],['解决办法',n.solution],['可复用经验',n.reusable_experience]];
    writeDrawer(token,back+
      '<div class="usage-actions" style="margin:10px 0">' + deliveryPageButton('查看本条经验的全部召回记录', { before: '', noteId: id, adoption: 'all' }) + '</div>' +
      '<div class="usage-original">'+fields.map(([title,value])=>
      '<section><h3>'+title+'</h3><p>'+esc(value || '未填写')+'</p></section>').join('')+
      '<details class="usage-context"><summary>经验信息与召回统计</summary><p>经验编号：'+esc(id)+'<br>分类：'+esc(n.category || '未记录')+
      '<br>当前版本：'+esc(n.revision || '未记录')+
      '<br>累计交付：'+esc(rs.delivered_count || 0)+' 次 · 确认采用：'+esc(rs.adopted_count || 0)+' 次（成功 '+esc(rs.success_count || 0)+' / 失败 '+esc(rs.failure_count || 0)+'）'+
      '<br>已验证独立使用会话：'+esc(n.use_count || 0)+' 次'+(n.last_used_at ? ' · 最近使用：'+esc(E.formatHistoryTime ? E.formatHistoryTime(n.last_used_at) : n.last_used_at) : '')+
      '</p></details></div>');
  }

  function actualJson(value, missing) {
    return value == null ? `<p class="muted">${esc(missing || "尚未成功读取接口，未核验。")}</p>` : `<div class="codebox">${esc(JSON.stringify(value, null, 2))}</div>`;
  }

  function formatRemain(sec) {
    const n = Math.max(0, Number(sec) || 0);
    const h = Math.floor(n / 3600);
    const m = Math.floor((n % 3600) / 60);
    const s = n % 60;
    return h + "h " + m + "m " + s + "s";
  }

  function renderLlmCallsTable(calls) {
    if (!calls || !calls.length) {
      if (E.isProduction()) return '<div class="muted">接口未返回关联调用明细；不能据此认定没有调用或消耗为零。</div>';
      return `<div class="muted" style="font-size:13px">该记录未触发 LLM 调用或为 0-LLM 规则拦截（0 Token）。</div>`;
    }
    return `<div class="table-wrap"><table>
      <thead><tr><th>阶段</th><th>模型</th><th>In/Out Tok</th><th>成本</th><th>结果</th></tr></thead>
      <tbody>${calls.map(function (c) {
        const cost = c.cost_estimate != null ? "$" + Number(c.cost_estimate).toFixed(5) : "-";
        const toks = (c.input_tokens || 0) + "/" + (c.output_tokens || 0);
        return `<tr><td>${esc(c.stage || "-")} (${esc(c.track || "live")})</td><td class="mono">${esc(c.model || "-")}</td><td class="mono">${esc(toks)}</td><td class="mono">${esc(cost)}</td><td>${esc(c.outcome || "-")}${c.is_shadow ? " [Shadow]" : ""}</td></tr>`;
      }).join("")}</tbody></table></div>`;
  }

  E.openDiagDrawer = function () {
    const s = E.state;
    if (E.isProduction()) {
      const policy = (s.liveControl && s.liveControl.policy) || (s.livePipeline && s.livePipeline.policy);
      return openD("系统诊断与数据来源", `<div class="kv-grid">${kvCell("API 运行模式", esc(s.apiMode || "尚未连接"), true)}${kvCell("当前库视角", esc(s.libraryCtx || "尚未核验"), true)}</div>
        ${E.unavailablePanel("运行遥测未核验", "客户端未接入 LAN MCP 健康、SQLite 句柄、进程版本、数据库版本和会话到期时间的实时核验；这里不显示固定健康结论。")}
        <h3>已读取的策略配置</h3>${actualJson(policy)}
        ${E.plannedButton("生产场景演练与重置")}`, "三级诊断 · 不以演示替代运行状态");
    }
    openD("系统诊断、底层遥测与场景演练", `
      <div class="kv-grid">
        ${kvCell("API 运行模式", s.apiMode === "live" ? "Live HTTP (/api/console-v2/*)" : "离线可交互预览沙盒", true)}
        ${kvCell("当前主库视角", esc(s.libraryCtx) + (E.canWrite() ? " (本人可读写)" : " (他人只读)"), true)}
        ${kvCell("LAN MCP 服务", "&lt;lan-mcp-host&gt;:9378 [ONLINE]", true)}
        ${kvCell("向量与主库引擎", "PG 17.10 + pgvector 0.8.2 (HNSW 768d)", true)}
        ${kvCell("旧版提炼策略锁", "ai_processing_enabled=false [LOCKED]", true)}
        ${kvCell("SQLite 运行句柄", "0 (7/7 @ 0400 RETIRED)", true)}
        ${kvCell("集成代码版本", "live-v2 (PG 17.10)", true)}
        ${kvCell("8h 会话有效期", `<span id="diag-sess-remain">${formatRemain(s.sessionRemainingSec)}</span> (非滑动)`, true)}
      </div>
      <div class="callout-box">
        <div style="font-weight:700;margin-bottom:6px">能力实现成熟度与阶段筛选</div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px;font-size:13px">
          <span><span class="dot dot-ok"></span> 已上线 HTTP API</span>
          <span><span class="dot" style="background:var(--brand)"></span> Stage 1–5 引擎就绪</span>
          <span><span class="dot dot-plan"></span> Stage 6–7 规划预置契约</span>
        </div>
        <select id="stage-filter-sel" style="width:100%">
          <option value="all" ${s.stageFilter === "all" ? "selected" : ""}>显示全部阶段模块 (Stage 1–7 + BACK)</option>
          <option value="1-5" ${s.stageFilter === "1-5" ? "selected" : ""}>高亮已实现与引擎就绪 (Stage 1–5)</option>
          <option value="6-7" ${s.stageFilter === "6-7" ? "selected" : ""}>高亮规划预置进化交付 (Stage 6–7)</option>
        </select>
      </div>
      <div>
        <div style="font-weight:700;font-size:13.5px;margin-bottom:8px">异常态与鉴权场景演练</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-sm ${s.simMode === "normal" ? "btn-primary" : ""}" data-act="set-sim" data-mode="normal">正常运行 (PG 健康)</button>
          <button type="button" class="btn btn-sm ${s.simMode === "sso_login" ? "btn-primary" : ""}" data-act="set-sim" data-mode="sso_login">演练 飞书 SSO 登录页</button>
          <button type="button" class="btn btn-sm ${s.simMode === "pg_503" ? "btn-danger" : ""}" data-act="set-sim" data-mode="pg_503">演练 PG 503 Fail-Closed</button>
          <button type="button" class="btn btn-sm" data-act="reset-demo">↺ 重置演示数据</button>
        </div>
      </div>`, "三级诊断 · 全局运维与安全边界");
  };

  function renderExpTraceHtml(x, tr) {
    const t = tr || {};
    const a = E.isProduction() ? t.note?.confidence_a : x.betaA;
    const b = E.isProduction() ? t.note?.confidence_b : x.betaB;
    const beta = Number.isFinite(a) && Number.isFinite(b) && a >= 1 && b >= 1 ? '('+a+', '+b+')' : '暂无可信反馈数据';
    const rs = (t.note && t.note.recall_stats) || x.recallStats || null;
    const useCount = t.note && t.note.use_count != null ? t.note.use_count : (x.useCount != null ? x.useCount : null);
    const lastUsed = (t.note && t.note.last_used_at) || x.lastUsedAt || null;
    const evs = t.events || x.events || [];
    const rels = t.relations || x.relations || [];
    const imps = t.impressions || [];
    const trials = t.trials || [];
    const chainObj = t.gate_chain || x.gate_chain;
    const chain = Array.isArray(chainObj) ? chainObj : ((chainObj && chainObj.decisions) || []);
    const calls = t.llm_calls || (chainObj && chainObj.llm_calls) || [];
    const rescued = x.origin === "manual_rescue" || evs.some(function (e) {
      return e.event_type === "manual_rescue" || e.action === "manual_rescue" || String(e.proposal_uid || "").indexOf("rescue") >= 0;
    });
    const recallSummary = rs
      ? `${rs.delivered_count || 0} 次交付 · ${rs.adopted_count || 0} 次采用（成功 ${rs.success_count || 0} / 失败 ${rs.failure_count || 0} / 不适用 ${rs.inapplicable_count || 0}）`
      : "暂无召回统计";
    return `
      <div class="kv-grid">
        ${kvCell("经验 ID", esc(x.id), true)}${kvCell("版本号 / 状态", "rev." + x.revision + " · " + esc(x.status), true)}
        ${kvCell("经验分类/类型", esc(x.category + " / " + x.kind), false)}${kvCell("来源渠道 / 模型", esc(x.origin + " · " + x.model), true)}
        ${kvCell("证据支撑次数", x.evidenceCount == null ? "未返回" : x.evidenceCount + " 次", true)}${kvCell("Beta(α, β) 分布", beta, true)}
        ${kvCell("召回与采用概况", esc(recallSummary), false)}${kvCell("已验证使用会话 / 最近使用", (useCount == null ? "0" : useCount) + " 个会话" + (lastUsed ? " · " + esc(E.formatHistoryTime ? E.formatHistoryTime(lastUsed) : String(lastUsed).slice(0, 16)) : ""), true)}
      </div>
      ${E.isProduction() ? `<div class="usage-actions" style="margin:8px 0">${deliveryPageButton("查看本条召回与采用记录", { before: "", noteId: x.id, adoption: "all" })}</div>` : ""}
      ${chain.length ? E.reviewGates.renderStages(chain, {rescued}) : `<div class="muted" style="font-size:13px">${t._loading ? "正在读取 PG 完整 L0–L4 门控链与历史事件…" : "手动写入或他人只读视角不展示私有提议门控细节。"}</div>`}
      <div class="prose-section" style="margin-top:10px"><h3>生命周期事件轨迹 (${evs.length})</h3></div>
      ${evs.length ? evs.map(function (ev) {
        const actLabel = ({feedback_score:"可信反馈与稳定度更新",sleep:"手动休眠",wake:"手动唤醒"})[ev.action] || ev.action || ev.event_type || "-";
        const actorLabel = ev.actor_id || ev.actor || "";
        const detLabel = ev.detail || [ev.agent_client, ev.model, ev.proposal_uid].filter(Boolean).join(" · ");
        return `<div class="callout-box" style="margin-bottom:6px"><b>${esc(actLabel)}</b> <span class="muted mono">${esc((ev.created_at || "").slice(0, 19))} · ${esc(actorLabel)}</span>${detLabel ? `<div class="secondary">${esc(detLabel)}</div>` : ""}</div>`;
      }).join("") : `<div class="muted" style="font-size:13px">${E.isProduction() ? "接口未返回公开事件；检索总次数尚未核验。" : "暂无公开事件记录（检索次数：" + imps.length + "）。"}</div>`}
      ${trials.length ? `<div class="prose-section"><h3>Challenger 试用观察 (${trials.length})</h3>${trials.map(function (trItem) {
        return `<div class="kv-row"><span>${esc(trItem.relation)} (${esc(trItem.status)})</span><span class="mono">${esc(trItem.success_count == null ? "未返回" : trItem.success_count)}/${esc(trItem.required_successes == null ? "未返回" : trItem.required_successes)}</span></div>`;
      }).join("")}</div>` : ""}
      ${calls.length ? `<div class="prose-section"><h3>关联 LLM 消耗 (${calls.length})</h3>${renderLlmCallsTable(calls)}</div>` : ""}
      ${rels.length ? `<div class="prose-section"><h3>图谱关系 (${rels.length})</h3>${rels.map(function (r) {
        return `<div class="kv-row"><span>${esc(r.relation)} (${esc(r.from_uid)} → ${esc(r.to_uid)})</span><span class="muted">${esc(r.reason || "")}</span></div>`;
      }).join("")}</div>` : ""}
      <div><div class="muted" style="font-size:12.5px;margin-bottom:4px">适用范围 scope JSON：</div><div class="codebox">${esc(JSON.stringify(x.scope || {}, null, 2))}</div></div>`;
  }

  function renderIntTraceHtml(it, td) {
    const d = td || {};
    const chain = d.gate_chain || it.gate_chain || [];
    const calls = d.llm_calls || it.llm_calls || [];
    const meta = d.meta_json || it.meta_json || it.diagnostic || {};
    return `
      <div class="tag-row">
        <span class="badge ${it.rescued_note_id ? "badge-ok" : "badge-danger"}">拦截层：${esc(it.layer)}</span>
        <span class="badge">${esc(it.reason_code)}</span>
        <span class="badge">${esc(it.track || "live")}</span>
      </div>
      ${E.reviewGates.renderStages(chain, {interceptedAt: it.layer, rescued: !!it.rescued_note_id})}
      <div class="prose-section" style="margin-top:10px"><h3>LLM Token 与调用明细 (${calls.length})</h3>${renderLlmCallsTable(calls)}</div>
      <div class="prose-section" style="margin-top:10px"><h3>完整诊断元数据 (meta_json)</h3><div class="codebox">${esc(JSON.stringify(meta, null, 2))}</div></div>`;
  }

  function openEvidenceBox(ref, quote) {
    const renderBody = function (msgs, loading) {
      return `
        <div class="kv-grid">${kvCell("归档引用指针", esc(ref || "未提供"), true)}${kvCell("读取方式", E.isProduction() ? "历史原文接口；调用消耗未单独核验" : "0 次（直读 PG）", false)}</div>
        ${quote ? `<div class="callout-box"><b>锚点摘录：</b>${esc(quote)}</div>` : ""}
        ${msgs && msgs.length ? msgs.map(function (m) {
          const idx = m.turn_index != null ? m.turn_index : m.event_index;
          const role = m.role || m.speaker || "turn";
          const txt = m.content != null ? m.content : (m.text || "");
          return `<div class="callout-box" style="margin-bottom:6px;${m.is_anchor ? "border-left-color:var(--brand)" : ""}">
            <div class="muted mono" style="font-size:11.5px">#${esc(idx)} · ${esc(role)} ${m.is_anchor ? "★ 锚点" : ""}</div>
            <div style="white-space:pre-wrap">${esc(txt)}</div>
          </div>`;
        }).join("") : `<div class="muted" style="font-size:13px">${loading ? "正在读取历史会话窗口…" : (E.isProduction() ? "接口未返回更多上下文；摘录不能代替完整来源核验。" : (quote ? "演示快照已展示锚点原文。" : "暂无更多上下文消息。"))}</div>`}`;
    };
    openD("历史会话原文证据 · " + (ref || "archive"), renderBody([], E.state.apiMode === "live"), "三级溯源 · 0-LLM 原文检索");
    const token = drawerToken();
    if (E.state.apiMode === "live" && ref && E.api && E.api.fetchEvidenceContext) {
      E.api.fetchEvidenceContext(ref).then(function (data) {
        writeDrawer(token, data ? renderBody(data.turns || data.messages || [], false) : E.unavailablePanel("原文读取失败", "来源尚未核验，请重试。"));
      }).catch(function () { writeDrawer(token, E.unavailablePanel("原文读取失败", "来源尚未核验，请重试。")); });
    }
  }

  E.openRescueModal = function (it) {
    if (!it || !E.openModal) return;
    const cat = it.category || "系统环境经验";
    const body = `
      <div class="banner" style="margin-bottom:10px">被拦截层级：<b>${esc(it.layer)}</b>（${esc(it.reason_code)}）。修订后将签发一次性 AdmissionTicket 经 ExperienceWriter 入库。</div>
      <div style="display:flex;flex-direction:column;gap:8px">
        <label><div class="muted" style="font-size:12.5px">经验分类</div>
          <select id="rescue-cat" style="width:100%">
            <option value="系统环境经验" ${cat === "系统环境经验" ? "selected" : ""}>系统环境经验</option>
            <option value="业务经验" ${cat === "业务经验" ? "selected" : ""}>业务经验</option>
            <option value="前端经验" ${cat === "前端经验" ? "selected" : ""}>前端经验</option>
            <option value="数据经验" ${cat === "数据经验" ? "selected" : ""}>数据经验</option>
          </select>
        </label>
        <label><div class="muted" style="font-size:12.5px">Problem · 核心问题（≤120 字）</div><textarea id="rescue-prob" rows="2" style="width:100%">${esc(it.problem || it.title)}</textarea></label>
        <label><div class="muted" style="font-size:12.5px">Solution · 确定解法（≤240 字）</div><textarea id="rescue-sol" rows="3" style="width:100%">${esc(it.solution || "")}</textarea></label>
        <label><div class="muted" style="font-size:12.5px">Reusable Experience · 可复用原则（≤120 字）</div><textarea id="rescue-reus" rows="2" style="width:100%">${esc(it.reusable_experience || "")}</textarea></label>
        <label><div class="muted" style="font-size:12.5px">救回审计理由</div><input id="rescue-note" type="text" style="width:100%" value="${esc("Owner manual rescue from " + it.layer + " (" + it.reason_code + ")")}" /></label>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">
        <button type="button" class="btn" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-primary" data-act="rescue-submit" data-id="${esc(it.id)}">确认救回并签发 Ticket 入库</button>
      </div>`;
    E.openModal("人工救回未写入经验 (" + it.id + ")", body);
  };

  // The stage view remains mounted beneath the chain modal, including while
  // feedback reloads its pages. Never replace the surrounding workspace.
  function renderStageInPlace(st) {
    if (E.state.recallStageDrawer !== st || !st.open || E.state.route !== "recall-analytics") return;
    const view = byId("ra-stage-view");
    if (!view) return;
    const scroll = root.document?.querySelector?.(".stage-scroll");
    const scrollTop = scroll?.scrollTop || 0;
    const html = E.renderRecallStageDrawer(st);
    const actEl = root.document?.activeElement;
    if (typeof E.patchContainerPreservingActiveInput === "function" && actEl && view.contains && view.contains(actEl) && E.patchContainerPreservingActiveInput(view, html, actEl)) {
      if (scroll) scroll.scrollTop = scrollTop;
      return;
    }
    const input = byId("recall-stage-q");
    const focused = input && root.document.activeElement === input;
    const selection = focused ? [input.selectionStart, input.selectionEnd] : null;
    view.innerHTML = html;
    if (focused) {
      const next = byId("recall-stage-q");
      if (next) {
        next.focus({preventScroll: true});
        if (selection[0] != null && next.setSelectionRange) next.setSelectionRange(...selection);
      }
    }
    if (scroll) scroll.scrollTop = scrollTop;
  }

  E.reloadRecallStageDrawer = async function (opts = {}) {
    const s = E.state, st = s.recallStageDrawer;
    if (!st?.open || (opts.beforeId && st.loading)) return;
    const request = (st.request || 0) + 1, sessionCurrent = currentResponse();
    const library = s.libraryCtx, libraryEpoch = s.libraryEpoch || 0;
    st.request = request;
    const valid = () => E.state === s && s.recallStageDrawer === st && st.open &&
      st.request === request && library === s.libraryCtx &&
      libraryEpoch === (s.libraryEpoch || 0) && sessionCurrent() &&
      s.route === "recall-analytics";
    const previous = st.data?.traces?.items || [];
    const desiredCount = opts.preservePages ? previous.length : 0;
    st.loading = true;
    st.error = null;
    if (!opts.initial) renderStageInPlace(st);
    try {
      const filter = {stage: st.stage, source: st.source, client: st.client,
        channel: st.channel, q: st.searchEdited ? st.q : (st.q || undefined), valid};
      let page = await E.api.fetchRecallStage({...filter, beforeId: opts.beforeId});
      if (!valid()) return;
      if (!page?.traces) throw new Error("recall_stage_unavailable");
      const seen = new Set();
      const items = [];
      function add(rows) {
        for (const row of rows || []) {
          const id = String(row.id);
          if (!seen.has(id)) { seen.add(id); items.push(row); }
        }
      }
      if (opts.beforeId) add(previous);
      add(page.traces.items);
      const cursors = new Set();
      while (items.length < desiredCount && page.traces.next_before_id != null &&
          !cursors.has(String(page.traces.next_before_id))) {
        const cursor = page.traces.next_before_id;
        cursors.add(String(cursor));
        const next = await E.api.fetchRecallStage({...filter, beforeId: cursor});
        if (!valid()) return;
        if (!next?.traces) throw new Error("recall_stage_unavailable");
        add(next.traces.items);
        page = next;
      }
      st.data = {...page, traces: {...page.traces, items}};
    } catch (_e) {
      if (!valid()) return;
      st.error = "详细数据读取失败，请重试。";
    } finally {
      if (valid()) {
        st.loading = false;
        renderStageInPlace(st);
      }
    }
  };

  E.openL3Drawer = function (act, ds) {
    const s = E.state;
    const d = ds || {};
    if (act === "open-recall-stage") {
      const previous = s.recallStageDrawer;
      const overviewScrollTop = previous?.open ? previous.overviewScrollTop :
        (root.document?.querySelector?.(".stage-scroll")?.scrollTop || 0);
      E.cancelRecallStageSearch?.();
      s.recallStageDrawer = {open: true, stage: d.stage || "all", source: d.source || "",
        title: d.title || "阶段明细", client: "", channel: "", q: "", searchEdited: false,
        data: null, loading: true, error: null, overviewScrollTop};
      E.renderAll({stageScrollTop: 0});
      return E.reloadRecallStageDrawer({initial: true});
    }
    if (act === "open-recall-chain") {
      const fromStage = d.fromStage === "1" && !!s.recallStageDrawer?.open;
      const opts = {fromStage};
      ++requestEpoch;
      E.openModal("单次召回五步全链路", E.renderRecallChainDrawer(null, true, opts));
      const id = String(d.id), token = modalToken();
      s.selectedRecallChainId = id;
      s.recallChainLoading = true;
      return E.api.fetchRecallChain(id).then(function (chain) {
        if (s.selectedRecallChainId !== id || !modalCurrent(token)) return;
        s.recallChainLoading = false;
        s.recallChainDetail = chain;
        writeModal(token, E.renderRecallChainDrawer(chain, false, opts));
      });
    }
    if (act === "open-diag") return E.openDiagDrawer();
    if (act === "open-history-recall-drawer") return openHistoryRecallDrawer(d.id || s.selectedBlockId);
    if (E.isProduction()) {
      if (act === "open-handbook-l3") {
        const draft = s.ownerId && s.libraryCtx === s.ownerId ? s.handbookView?.draft : null;
        return openD("常驻手册草稿", draft ? '<pre class="codebox">' + esc(draft.managed) + '</pre>' :
          '<p>在常驻手册页面选择项目和文件，生成草稿后可查看来源、预算与差异。</p>');
      }
      if (["open-capture-l3", "open-dr-l3", "open-errsig-l3"].includes(act)) {
        return unavailable("功能来源说明", "当前入口尚未取得对应的运行记录。");
      }
      if (act === "open-topo-l3") {
        const n = (s.topoNodes || []).find(function (x) { return x.id === d.id; });
        if (!n) return unavailable("架构节点", "没有找到当前节点。");
        return openD("架构节点 · " + n.title, `<p>${esc(n.stage)} · 模块导航，运行状态尚未核验。</p><button type="button" class="btn btn-primary" data-act="goto-module" data-route="${esc(n.target)}" data-sub="${esc(n.sub || "")}">前往管理模块</button>`);
      }
      if (act === "open-stage4-l3") return openD("旧经验清洗登记来源", '<p>历史批次登记不等于当前生效数，冷备可恢复性及误删率未核验。</p>' + actualJson(s.livePipeline && s.livePipeline.legacy_cleanups));
      if (act === "open-policy-l3") return openD("已读取的策略配置", actualJson((s.liveControl && s.liveControl.policy) || (s.livePipeline && s.livePipeline.policy)) + '<p>退役文件权限与路径尚未接入核验。</p>');
      if (act === "open-impressions-l3") return openDeliveryRecords({ before: d.before || '', noteId: d.noteId || '', adoption: d.adoption || 'all' });
      if (act === "open-delivery-note") return openDeliveryOriginal(d.id, { before: d.before || '', noteId: d.noteId || '', adoption: d.adoption || 'all', fromHistory: d.fromHistory === '1' });
      if (act === "open-skill") {
        const k = (s.skills || []).find(function (x) { return x.id === d.id; });
        return k ? openD("Skill 目录信息 · " + k.name, `<p>${esc(k.summary || "目录未提供描述")}</p><p>SKILL.md 原文件尚未接入读取；目录摘要不作为源码。</p>`) : unavailable("Skill 目录信息", "没有找到当前目录项。");
      }
      if (act === "open-hist-meta") {
        const b = (s.historyBlocks || []).find(function (x) { return x.id === d.id; });
        return b ? openD("历史会话来源", `<div class="kv-grid">${kvCell("归档指针", esc(b.sourceRef || b.id), true)}</div><p>BM25、trgm、HNSW及归一化评分未由当前接口分别提供，尚未核验。</p>`) : unavailable("历史会话来源", "未找到当前会话。");
      }
      if (act === "open-llm-ledger") {
        const rows = s.livePipeline && s.livePipeline.llm_usage;
        return openD("模型调用汇总", '<p>按轨道、阶段、模型汇总；不代表逐笔明细或今日费用。</p>' + (Array.isArray(rows) ? renderLlmCallsTable(rows) : actualJson(null)));
      }
    }
    if (act === "open-int-l3" || act === "open-int-trace") {
      const it = (s.interceptions || []).find(function (x) { return x.id === (d.id || s.selectedIntId); });
      if (!it) return;
      openD("拦截门控步进链与元数据 · " + it.id, renderIntTraceHtml(it, null), it.layer + " · " + it.reason_code);
      const token = drawerToken();
      if (s.apiMode === "live" && (E.session || typeof root.fetch === "function")) {
        const oidQ = s.libraryCtx && s.libraryCtx !== s.ownerId ? ("?owner_id=" + encodeURIComponent(s.libraryCtx)) : "";
        const traceUrl = "/api/console-v2/interceptions/" + encodeURIComponent(it.id) + "/trace" + oidQ;
        (E.session ? E.session.request('GET', traceUrl).then(function(r){return {ok:r.status===200,json:function(){return Promise.resolve(r.data);}};}) : root.fetch(traceUrl, { credentials: "same-origin" }))
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (td) { writeDrawer(token, td && td.ok ? renderIntTraceHtml(it, td.item || td) : E.unavailablePanel("拦截溯源读取失败", "完整链路尚未核验，请重试。")); })
          .catch(function () { writeDrawer(token, E.unavailablePanel("拦截溯源读取失败", "完整链路尚未核验，请重试。")); });
      }
      return;
    }
    if (act === "open-int-evidence") {
      const it = (s.interceptions || []).find(function (x) { return x.id === d.id; });
      const ev = it && it.evidence && it.evidence[0];
      return openEvidenceBox(ev ? ev.ref : (d.ref || ""), ev ? ev.quote : "");
    }
    if (act === "open-exp-meta" || act === "open-exp-l3" || act === "open-exp-trace" || act === "open-exp-history" || act === "open-exp-relations") {
      const x = s.experiences.find(function (i) { return i.id === (d.id || s.selectedExpId); }) ||
        (act === "open-exp-trace" && E.getVisibleStar?.(d.id));
      if (!x) return;
      openD("经验全链路追溯与关联图谱 · " + x.id, x.revision == null && s.apiMode === "live"
        ? '<div role="status">正在读取经验详情…</div>'
        : renderExpTraceHtml(x, { _loading: s.apiMode === "live" }), "三级溯源 · 正式库条目");
      const token = drawerToken();
      if (s.apiMode === "live" && E.api && E.api.fetchExpTrace) {
        E.api.fetchExpTrace(x.id).then(function (tr) { writeDrawer(token, tr && (tr.normalizedNote || x.revision != null) ? renderExpTraceHtml(tr.normalizedNote || x, tr) : E.unavailablePanel("经验溯源读取失败", "完整链路尚未核验，请重试。")); }).catch(function () { writeDrawer(token, E.unavailablePanel("经验溯源读取失败", "完整链路尚未核验，请重试。")); });
      }
      return;
    }
    if (act === "open-evidence" || act === "open-prop-evidence" || act === "open-exp-evidence") {
      const p = d.uid ? (E.findInboxProposal ? E.findInboxProposal(d.uid) : s.proposals.find(function (x) { return x.uid === d.uid; })) : null;
      return openEvidenceBox(d.ref || (p && p.evidence && p.evidence.ref) || "", d.quote || (p && p.evidence && p.evidence.snippet) || "");
    }
    if (act === "open-prop-meta" || act === "open-prop-l3" || act === "open-prop-gate") {
      const targetUid = d.uid || d.id;
      const p = E.findInboxProposal ? E.findInboxProposal(targetUid) : s.proposals.find(function (x) { return x.uid === targetUid; });
      if (!p) return;
      const blind = s.shadowMode && p.status === "pending";
      return openD("这条经验的审阅依据", `
        ${E.reviewGates.recommendation(p, blind, false)}
        <p class="gate-human"><strong>人工处理</strong> ${esc(E.reviewGates.outcome(p))}</p>
        ${E.reviewGates.renderStages(p.gateChain, {blind, proposal: p})}
        <details class="gate-metadata"><summary>技术信息</summary><div class="kv-grid">
          ${kvCell("提议编号", esc(p.uid), true)}${kvCell("来源", esc(p.track), true)}
          ${kvCell("提议客户端 / 模型", esc(p.agent + " · " + p.model), true)}
        </div><div class="codebox">${esc(JSON.stringify(p.scope || {}, null, 2))}</div></details>`, "经验审阅");
    }
    if (act === "open-agent-l3") {
      const a = s.agents.find(function (x) { return x.agent === d.name; }) || s.agents[0];
      if (!a) return unavailable("客户端来源", "尚未读取真实客户端归属或信誉记录。");
      return openD("客户端节点溯源 · " + a.title, `<div class="kv-grid">${kvCell("Agent ID", esc(a.agent), true)}${kvCell("模型", esc(a.model), true)}${kvCell("信誉/配额", esc(a.tier) + " / " + a.quota, true)}${kvCell("项目", esc(a.activeProject), true)}</div><div class="callout-box">网关启用 _meta 伪造剥离；低通过率模型自动降级限额。</div>`);
    }
    if (act === "open-topo-l3") {
      const n = s.topoNodes.find(function (x) { return x.id === d.id; }) || s.topoNodes[0];
      return openD("系统架构节点 · " + n.title, `<div class="tag-row"><span class="badge">${esc(n.stage)}</span>${E.statusBadge(n.status)}</div><p class="prose-body">${esc(n.detail)}</p><div class="kv-grid">${kvCell("实测遥测", esc(n.metrics), true)}${kvCell("目标视图", "#" + esc(n.target), true)}</div><div><button type="button" class="btn btn-primary" data-act="goto-module" data-route="${esc(n.target)}" data-sub="${esc(n.sub || "")}">前往管理模块 →</button></div>`, "三级溯源 · 系统总设计框架");
    }
    if (act === "open-changes-l3") {
      return openD("experience_changes_since 增量游标流", `<div class="kv-grid">${kvCell("同步游标", "cursor #" + s.changesCursor, true)}${kvCell("机制", "PG LISTEN / NOTIFY", true)}</div><div class="table-wrap"><table><thead><tr><th>Seq</th><th>Actor</th><th>Model</th><th>Note ID</th><th>Action</th></tr></thead><tbody>${s.changesStream.map(function (c) { return `<tr><td class="mono">#${c.seq}</td><td class="mono">${esc(c.actor)}</td><td class="mono">${esc(c.model)}</td><td class="mono">${esc(c.noteId)}</td><td>${esc(c.action)}</td></tr>`; }).join("")}</tbody></table></div>`);
    }
    if (act === "open-llm-ledger") {
      return openD("metered_llm() 全仓强制计量账本", `<div class="table-wrap"><table><thead><tr><th>ID</th><th>轨道</th><th>阶段</th><th>模型</th><th>In/Out</th><th>费用</th><th>结论</th></tr></thead><tbody>${s.llmCalls.map(function (c) { return `<tr><td class="mono">#${c.id}</td><td class="mono">${esc(c.track)}</td><td class="mono">${esc(c.stage)}</td><td class="mono">${esc(c.model)}</td><td class="mono">${c.inTok}/${c.outTok}</td><td class="mono">$${c.cost.toFixed(5)}</td><td>${esc(c.outcome)}</td></tr>`; }).join("")}</tbody></table></div>`);
    }
    if (act === "open-stage4-l3") {
      return openD("Stage 4 只读清洗与冷备档案", `<div class="kv-grid">${kvCell("批次", "stage4-legacy-clean-20261114", true)}${kvCell("保留与误删率", "9,843 评估 -> 707 合并 · 误删率 4.0%", true)}${kvCell("冷备包", "9,134 条 .jsonl.gz (Linux 0600)", true)}</div>`);
    }
    if (act === "open-hist-meta") {
      const b = s.historyBlocks.find(function (i) { return i.id === d.id; });
      if (b) return openD("历史会话检索评分详情", `<div class="kv-grid">${kvCell("逻辑库", esc(s.histDb), true)}${kvCell("归档指针", esc(b.sourceRef), true)}${kvCell("RRF 总分", String(b.rrf), true)}${kvCell("BM25/trgm/HNSW", b.bm25 + "/" + b.trgm + "/" + b.vector, true)}</div>`);
    }
    if (act === "open-capture-l3") {
      return openD("跨端捕获与 sync_cursors 日志", `<div class="kv-grid">${kvCell("Codex / DSH", "LastTaskResult=0 · 2/2 ack & 74/74 confirmed", true)}${kvCell("回填锁", "FOR UPDATE OF u SKIP LOCKED · llm_calls=0", true)}</div>`);
    }
    if (act === "open-impressions-l3") {
      return openD("retrieval_impressions 曝光归因明细", `<div class="table-wrap"><table><thead><tr><th>ID</th><th>入口</th><th>绑定经验</th><th>0-token 信号</th><th>Beta 变化</th></tr></thead><tbody>${s.impressions.map(function (i) { return `<tr><td class="mono">${esc(i.id)}</td><td>${esc(i.surface)}</td><td class="mono">${esc(i.noteId)}</td><td>${esc(i.signal)}</td><td class="mono">${esc(i.deltaBeta)}</td></tr>`; }).join("")}</tbody></table></div>`);
    }
    if (act === "open-handbook-l3") {
      const sel = s.handbookBlocks.filter(function (b) { return b.selected; });
      return openD("常驻手册编译源码 · " + s.handbookTarget, `<div class="codebox">${esc("<!-- EVOLVMEM:MANAGED:START -->\n" + sel.map(function (b) { return b.body; }).join("\n") + "\n<!-- EVOLVMEM:MANAGED:END -->")}</div>`);
    }
    if (act === "open-errsig-l3") {
      const m = E.matchPostToolUse(s.errorInput);
      return openD("PostToolUse 报错签名详情", `<div class="kv-grid">${kvCell("归一化 Key", esc(m.sig), true)}${kvCell("匹配 ID", esc(m.note ? m.note.id : "无"), true)}</div><div class="codebox">${esc(s.errorInput)}</div>`);
    }
    if (act === "open-skill") {
      const k = s.skills.find(function (i) { return i.id === d.id; });
      if (k) return openD("SKILL.md 原文 · " + k.name, `<div class="codebox">${esc(k.mdPreview)}</div>`);
    }
    if (act === "open-rep-l3") {
      return openD("四级模型信誉与防冒充规则", `<div class="callout-box">_meta 剥离 · user &gt; primary (10-12) &gt; general (4) &gt; judge · 通过率 &lt;30% 触发降级。</div>`);
    }
    if (act === "open-dr-l3") {
      return openD("PG 9 逻辑库与 :55435 灾备回执", `<div class="table-wrap"><table><thead><tr><th>物理库名</th><th>表数</th><th>职责</th></tr></thead><tbody>${s.pgDatabases.map(function (x) { return `<tr><td class="mono">${esc(x.name)}</td><td class="mono">${x.tables}</td><td>${esc(x.role)}</td></tr>`; }).join("")}</tbody></table></div>`);
    }
    if (act === "open-policy-l3") {
      return openD("退役 SQLite 路径与 Policy 键值", `<div class="codebox">${esc((s.retiredSqlite || []).join("\n"))}</div><div class="table-wrap"><table><thead><tr><th>键</th><th>值</th><th>说明</th></tr></thead><tbody>${s.policyLocks.map(function (p) { return `<tr><td class="mono">${esc(p.key)}</td><td class="mono">${String(p.val)}</td><td>${esc(p.desc)}</td></tr>`; }).join("")}</tbody></table></div>`);
    }
    if (act === "open-attribution-drawer" || act === "open-attribution-workbench" || act === "open-bind-workspace") {
      const presetKey = act === "open-bind-workspace" ? (d.key || s.selectedProjectKey || "") : "";
      if (typeof E.openAttributionWorkbench === "function") {
        E.openAttributionWorkbench(presetKey ? { presetWorkspaceKey: presetKey } : {});
        return;
      }
    }
  };

  E.renderAttributionDrawerBody = function (presetWsKey) {
    const s = E.state;
    const rules = s.histAttributionRules;
    if (!rules) return '<p class="muted">正在读取归属规则、项目清单与工作目录…</p>';
    const allProjs = rules.all_projects || [];
    const allWs = rules.all_workspaces || [];
    const bindings = rules.workspace_bindings || [];
    const merges = rules.merges || [];
    const curTarget = (s.histGrouping !== "workspace" && s.selectedProjectKey) || (allProjs[0] && allProjs[0].project) || "automation_control";
    const chosenWs = presetWsKey !== undefined ? presetWsKey : (s.histDrawerPresetWs || "");
    const chosenWsMeta = allWs.find(function (w) { return w.workspace_key === chosenWs; });
    const projItems = function (list) {
      return (list || []).slice().sort(function (a, b) {
        if (!!a.managed !== !!b.managed) return a.managed ? -1 : 1;
        return (Number(b.block_count || 0) - Number(a.block_count || 0)) || String(a.project || "").localeCompare(String(b.project || ""));
      }).map(function (p) {
        const labelText = p.display_name && p.display_name !== p.project ? `${p.display_name} (${p.project})` : p.project;
        return {
          value: p.project,
          label: labelText,
          meta: `[${p.block_count}]`,
          keywords: [p.project, p.display_name, ...(p.aliases || [])].join(" "),
          group: p.managed ? "★ 正式项目" : "其他项目",
        };
      });
    };
    const wsItems = allWs.map(function (w) {
      const tag = w.is_generic ? "[公共目录-不建议整目录绑定]" : (w.bound_project ? `[已绑: ${w.bound_project}]` : "");
      return {
        value: w.workspace_key,
        label: `${w.name} (${w.block_count} 会话)` + (tag ? " " + tag : ""),
        sub: w.workspace_path || w.workspace_key,
        meta: `${w.block_count} 会话`,
        keywords: [w.name, w.workspace_path, w.workspace_key, w.bound_project].join(" "),
      };
    });
    const mergeSrcProjs = allProjs.filter(function (p) { return p.project !== curTarget; });
    const renderSearchPicker = function (id, val, items, placeholder, searchPlaceholder, emptyLabel) {
      const opts = items.length ? items : [{ value: "", label: emptyLabel || "暂无可选项" }];
      const effVal = val && opts.some(function (o) { return o.value === val; }) ? val : (opts[0] ? opts[0].value : "");
      if (E.searchableSelect && typeof E.searchableSelect.render === "function") {
        return E.searchableSelect.render({
          id: id,
          value: effVal,
          options: opts,
          placeholder: placeholder,
          searchPlaceholder: searchPlaceholder,
          ariaLabel: placeholder + "（支持搜索）",
          className: "ss-full",
          disabled: !items.length,
        });
      }
      return `<select id="${esc(id)}">${opts.map(function (o) { return `<option value="${esc(o.value)}" ${o.value === effVal ? "selected" : ""}>${esc(o.label)}</option>`; }).join("")}</select>`;
    };
    const allProjItems = projItems(allProjs);
    const srcProjItems = projItems(mergeSrcProjs);

    return `
      <div class="attr-drawer">
        ${chosenWsMeta && chosenWsMeta.is_generic ? `<div class="banner banner-warn">提示：<strong>${esc(chosenWsMeta.name)}</strong>（${esc(chosenWsMeta.workspace_path)}）属于公共杂项目录，不建议整目录绑定到单个业务项目，否则会把无关会话混在一起。</div>` : ""}
        <section class="attr-section">
          <h3>1. 绑定专属工作目录到业务项目</h3>
          <p class="muted">当同一项目换了新目录名或新路径时，把目录绑定到同一个权威项目，不修改原始 cwd 记录。</p>
          <div class="attr-form-grid">
            <label><span>工作区目录</span>${renderSearchPicker("attr-ws-key", chosenWs, wsItems, "选择工作区目录", "搜索目录名、路径或已绑项目…", "暂无可用目录")}</label>
            <label><span>归属业务项目</span>${renderSearchPicker("attr-ws-target", curTarget, allProjItems, "选择归属业务项目", "搜索项目名、Key 或别名…", "暂无可用项目")}</label>
          </div>
          <div class="attr-form-actions"><button type="button" class="btn btn-primary btn-sm" data-act="attr-bind-workspace">绑定该目录</button></div>
        </section>

        <section class="attr-section">
          <h3>2. 合并同义项目 / 挂载子项目</h3>
          <p class="muted">「同义别名合并」会把历史项目名归一并同步写入别名表；「挂载为子项目」保持独立卡片，勾选「含子项目」时可一并展开。</p>
          <div class="attr-form-grid">
            <label><span>源项目</span>${renderSearchPicker("attr-merge-src", mergeSrcProjs[0]?.project || "", srcProjItems, "选择源项目", "搜索待合并项目名、Key 或别名…", "暂无可合并项目")}</label>
            <label><span>归集方式</span><select id="attr-merge-rel"><option value="alias">同义别名合并（合入主项目）</option><option value="child">挂载为子项目（支持展开）</option></select></label>
            <label><span>目标主项目</span>${renderSearchPicker("attr-merge-tgt", curTarget, allProjItems, "选择目标主项目", "搜索目标主项目名、Key 或别名…", "暂无可用项目")}</label>
          </div>
          <div class="attr-form-actions"><button type="button" class="btn btn-primary btn-sm" data-act="attr-merge-project">执行合并/挂载</button></div>
        </section>

        <section class="attr-section">
          <h3>3. 规范显示名称 / 新建业务项目</h3>
          <div class="attr-form-grid">
            <label><span>选择项目</span>${renderSearchPicker("attr-rename-proj", curTarget, allProjItems, "选择要改名的项目", "搜索项目名、Key 或别名…", "暂无可用项目")}</label>
            <label><span>新显示名</span><input type="text" id="attr-rename-val" placeholder="如：集成平台（automation_control）" /></label>
          </div>
          <div class="attr-form-actions"><button type="button" class="btn btn-sm" data-act="attr-rename-project">保存显示名</button></div>
          <div class="attr-form-grid" style="margin-top:8px">
            <label><span>新建项目 Key（英文/下划线）</span><input type="text" id="attr-new-key" placeholder="如：erp_sync" /></label>
            <label><span>显示名称</span><input type="text" id="attr-new-name" placeholder="可选中文名" /></label>
          </div>
          <div class="attr-form-actions"><button type="button" class="btn btn-sm" data-act="attr-create-project">创建项目</button></div>
        </section>

        <section class="attr-section">
          <h3>4. 已生效规则（可随时撤销）</h3>
          <h4 style="margin:6px 0">工作区目录绑定 (${bindings.length})</h4>
          <div class="table-wrap"><table><thead><tr><th>目录</th><th>路径</th><th>归属项目</th><th>操作</th></tr></thead><tbody>
            ${bindings.map(function (b) { return `<tr><td>${esc(b.name)}</td><td class="mono" style="font-size:11.5px;overflow-wrap:anywhere">${esc(b.workspace_path || b.workspace_key)}</td><td class="mono">${esc(b.project_display_name || b.project)}</td><td><button type="button" class="btn btn-ghost btn-sm" data-act="attr-unbind-workspace" data-key="${esc(b.workspace_key)}">解绑</button></td></tr>`; }).join("") || '<tr><td colspan="4" class="muted">暂无目录绑定</td></tr>'}
          </tbody></table></div>
          <h4 style="margin:10px 0 6px">项目合并与子项目关系 (${merges.length})</h4>
          <div class="table-wrap"><table><thead><tr><th>源项目</th><th>关系</th><th>目标主项目</th><th>操作</th></tr></thead><tbody>
            ${merges.map(function (m) { return `<tr><td class="mono">${esc(m.source_project)}</td><td>${m.relation === "child" ? "子项目" : "别名合并"}</td><td class="mono">${esc(m.target_display_name || m.target_project)}</td><td><button type="button" class="btn btn-ghost btn-sm" data-act="attr-unmerge-project" data-key="${esc(m.source_project)}">撤销</button></td></tr>`; }).join("") || '<tr><td colspan="4" class="muted">暂无合并规则</td></tr>'}
          </tbody></table></div>
        </section>
      </div>`;
  };
})(typeof window !== "undefined" ? window : globalThis);
