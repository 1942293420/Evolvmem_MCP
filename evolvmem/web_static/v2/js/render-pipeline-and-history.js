/* EvolvMem Web Console v2 — Views: Extraction Pipelines & 3-Column Linked History Reader */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  E.views = E.views || {};
  const esc = E.esc;

  function liveTable(rows, columns, empty) {
    if (!Array.isArray(rows)) return `<p class="muted">尚未接入或未核验。</p>`;
    if (!rows.length) return `<p class="muted">${esc(empty || "当前接口未返回记录。")}</p>`;
    return `<div class="table-wrap"><table><thead><tr>${columns.map(function (c) { return `<th>${esc(c[0])}</th>`; }).join("")}</tr></thead><tbody>${rows.map(function (row) {
      return `<tr>${columns.map(function (c) { return `<td>${esc(row[c[1]] == null ? "未核验" : row[c[1]])}</td>`; }).join("")}</tr>`;
    }).join("")}</tbody></table></div>`;
  }

  function renderLivePipeline() {
    const s = E.state;
    const p = s.livePipeline;
    if (!p) return E.renderExpSubtabs("pipelines") + `<div class="stage-scroll">` + E.unavailablePanel("提取流水线状态未核验", "尚未成功读取流水线接口，请重试。这里不展示演示预算或运行状态。") + `</div>`;
    const circuits = Array.isArray(p.circuits) ? p.circuits : [];
    const tracks = ["live", "backfill"].map(function (track) {
      const c = circuits.find(function (row) { return row.track === track; });
      return `<section class="panel"><div class="panel-head"><h2>${track === "live" ? "新会话增量提炼" : "旧聊天夜间回填"}</h2><span class="badge ${c && c.paused ? "badge-danger" : ""}">${c ? (c.paused ? "熔断暂停" : "熔断器未暂停") : "熔断状态未核验"}</span></div>
        <p>${c ? `原因：${esc(c.pause_reason || "接口未记录暂停原因")} · 更新时间：${esc(c.updated_at || "未返回")}` : "当前接口没有该轨道的熔断记录，不能据此认定调度运行正常。"}</p>
        ${track === "live" && c && c.paused ? E.canWrite() && s.currentUser?.is_admin === true ? `<button type="button" class="btn btn-ok btn-sm" data-act="toggle-r9">人工复位实时轨道</button>` : `<span class="muted">管理员可复位</span>` : ""}
        ${track === "backfill" ? E.plannedButton("调整回填范围与启动任务") : ""}
        <p class="muted">每日预算消耗、跳过率及完整运行健康尚未接入；下方仅展示接口实际返回的记录。</p></section>`;
    }).join("");
    return `${E.renderExpSubtabs("pipelines")}<div class="stage-scroll"><div class="grid-2">${tracks}</div>
      <section class="panel"><h2>最近会话片段运行记录</h2><p class="muted">接口最多返回最近 60 条，不能作为全量处理覆盖率。</p>${liveTable(p.segments, [["轨道", "track"], ["会话", "session_id"], ["状态", "status"], ["关键时刻", "moments_count"], ["错误码", "error_code"], ["更新时间", "updated_at"]])}</section>
      <section class="panel"><div class="panel-head"><h2>模型调用汇总</h2><button type="button" class="btn btn-sm" data-act="open-llm-ledger">查看调用汇总明细</button></div><p class="muted">按轨道、阶段和模型汇总；接口没有日期筛选，不能当作今日或单次调用账单。</p>${liveTable(p.llm_usage, [["轨道", "track"], ["阶段", "stage"], ["模型", "model"], ["调用数", "calls"], ["输入 Token", "input_tokens"], ["输出 Token", "output_tokens"], ["估算费用", "cost_estimate"]])}</section>
      <section class="panel"><h2>回填游标与任务状态</h2>${liveTable(p.backfill_cursors, [["范围类型", "scope_kind"], ["范围", "scope_value"], ["已处理", "processed_count"], ["已完成", "completed"], ["更新时间", "updated_at"]])}${liveTable(p.backfill_job_stats, [["任务状态", "status"], ["影子运行", "is_shadow"], ["数量", "count"]])}</section>
      <section class="panel"><div class="panel-head"><h2>旧经验清洗登记</h2><button type="button" class="btn btn-sm" data-act="open-stage4-l3">查看清洗登记来源</button></div><p class="muted">下列是历史批次登记，保留数不等于当前生效数；误删率、冷备剩余天数及恢复能力尚未核验。</p>${liveTable(p.legacy_cleanups, [["批次", "cleanup_id"], ["登记删除数", "deleted_total"], ["登记保留数", "migrated_keep_total"], ["批准时间", "approved_at"]])}</section></div>`;
  }

  E.views.pipelines = function () {
    if (E.isProduction()) return renderLivePipeline();
    const s = E.state;
    const w = E.canWrite();
    const funnelSteps = [
      { label: "1. 扫描历史与新增原始会话", val: "100 会话", pct: 100, color: "var(--brand)" },
      { label: "2. 零消耗关键时刻初筛", val: "跳过 77 个 (0 tok)", pct: 77, color: "var(--ok)" },
      { label: "3. 进入提炼的关键时刻片段", val: "38 个关键段落", pct: 38, color: "var(--brand)" },
      { label: "4. L0–L3 自动质检拦截与语义去重", val: "拦截 32 · 合并 1", pct: 18, color: "var(--warn)" },
      { label: "5. 进入 L4 审阅箱的高纯度候选", val: "5 条新经验 + 1 合并", pct: 12, color: "var(--evolve)" }
    ];

    return `
      ${E.renderExpSubtabs("pipelines")}
      <div class="stage-scroll">
      <div class="banner banner-warn">离线演示：以下预算、漏斗及清洗状态为示例，不代表现网数据。</div>

      ${s.r9Tripped ? `
        <div class="banner banner-danger">
          <span><b>R9 自动成本熔断已生效：</b>增量调度已安全暂停排队，原文会话未丢失。</span>
          <button type="button" class="btn btn-ok btn-sm" data-act="toggle-r9" ${w ? "" : "disabled"}>✓ 人工复位恢复调度</button>
        </div>` : ""}

      <div class="grid-2">
        <section class="panel">
          <div class="panel-head">
            <h2>轨道 A · 新会话增量提炼</h2>
            <span class="badge ${s.r9Tripped ? "badge-danger" : "badge-ok"}">${s.r9Tripped ? "已熔断暂停" : "调度运行中"}</span>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;font-size:13.5px;margin-bottom:6px">
              <span>今日预算消耗</span>
              <b>2.5% · 日上限 200 万 tok</b>
            </div>
            <div class="funnel-track"><div class="funnel-fill" style="width:14%;background:var(--brand)"></div></div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;font-size:13.5px">
            <span class="muted">无时刻跳过率：<b style="color:var(--ok)">70%–80%</b></span>
            ${s.r9Tripped || s.apiMode !== "live" ? `<button type="button" class="btn ${s.r9Tripped ? "btn-ok" : "btn-danger"} btn-sm" data-act="toggle-r9" ${w ? "" : "disabled"}>
              ${s.r9Tripped ? "恢复调度运行" : "模拟触发 R9 熔断"}
            </button>` : `<span class="badge badge-ok">R9 成本守卫正常</span>`}
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>轨道 B · 旧聊天夜间独立回填</h2>
            <span class="badge badge-evolve">01:00–07:00 CST</span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <select id="bf-scope-mode" style="flex:1" ${w ? "" : "disabled"}>
              <option value="month" ${s.backfillScopeMode === "month" ? "selected" : ""}>按月份推进</option>
              <option value="project" ${s.backfillScopeMode === "project" ? "selected" : ""}>按项目推进</option>
            </select>
            ${s.backfillScopeMode === "month"
              ? `<select id="bf-scope-val" style="flex:1" ${w ? "" : "disabled"}>
                   <option value="2026-11" ${s.backfillScopeVal === "2026-11" ? "selected" : ""}>2026-11（等待夜间窗口）</option>
                   <option value="2026-10" ${s.backfillScopeVal === "2026-10" ? "selected" : ""}>2026-10（已完成 100 会话试跑）</option>
                   <option value="2026-09" ${s.backfillScopeVal === "2026-09" ? "selected" : ""}>2026-09（排队待回填）</option>
                 </select>`
              : (function () {
                  const known = typeof E.collectKnownProjects === "function" ? E.collectKnownProjects() : [];
                  const defaults = [
                    { value: "evolvmem-pg-prod", label: "EvolvMem PG 切流工程" },
                    { value: "win-desktop-sync", label: "Windows 双端同步" },
                  ];
                  const projOpts = known.length ? known : defaults;
                  const curVal = s.backfillScopeVal || (projOpts[0] ? projOpts[0].value : "");
                  if (E.searchableSelect && typeof E.searchableSelect.render === "function") {
                    return E.searchableSelect.render({
                      id: "bf-scope-val",
                      value: curVal,
                      options: projOpts,
                      placeholder: "选择回填项目…",
                      searchPlaceholder: "搜索项目名、Key 或别名…",
                      ariaLabel: "选择按项目推进回填的目标项目（支持搜索）",
                      className: "ss-flex",
                      disabled: !w,
                      onChangeAction: "bf-scope-val",
                    });
                  }
                  return `<select id="bf-scope-val" style="flex:1" ${w ? "" : "disabled"}>${projOpts.map(function (o) {
                    return `<option value="${esc(o.value)}" ${curVal === o.value ? "selected" : ""}>${esc(o.label)}</option>`;
                  }).join("")}</select>`;
                })()}
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;font-size:13.5px;margin-bottom:6px">
              <span>夜间回填独立预算池</span>
              <b>2.6% · 夜上限 300 万 tok</b>
            </div>
            <div class="funnel-track"><div class="funnel-fill" style="width:15%;background:var(--evolve)"></div></div>
          </div>
        </section>
      </div>

      <div class="grid-2">
        <section class="panel">
          <div class="panel-head">
            <h2>五阶降噪过滤漏斗</h2>
            <span class="badge badge-ok">单条均耗 ~10k tok</span>
          </div>
          <div style="display:flex;flex-direction:column;gap:12px">
            ${funnelSteps.map(function (st) {
              return `<div class="funnel-row">
                <div style="display:flex;justify-content:space-between;font-size:13.5px">
                  <span>${esc(st.label)}</span><b>${esc(st.val)}</b>
                </div>
                <div class="funnel-track"><div class="funnel-fill" style="width:${st.pct}%;background:${st.color}"></div></div>
              </div>`;
            }).join("")}
          </div>
          <div class="l3-bar">
            <button type="button" class="btn btn-sm" data-act="open-llm-ledger">查看 LLM 计量账本 (L3)</button>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>旧版历史经验清洗与冷备</h2>
            <span class="badge badge-ok">已安全归档</span>
          </div>
          <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px">
            <div class="kv-cell"><span>总评估旧记录</span><b style="font-size:20px">9,843</b></div>
            <div class="kv-cell"><span>精华迁入新库</span><b style="font-size:20px;color:var(--ok)">707 条</b></div>
            <div class="kv-cell"><span>误删抽样复核</span><b style="font-size:20px;color:var(--brand)">4.0%</b></div>
          </div>
          <div class="callout-box">
            其余 9,134 条低价值冗余已压缩冷备留存（剩余保护期 29 天），历史原对话一字未删；误判的 2 条边界记录已通过人工救回并迁入正式经验库。
          </div>
          <div class="l3-bar">
            <button type="button" class="btn btn-sm" data-act="open-stage4-l3">查看抽样救回与冷备明细 (L3)</button>
          </div>
        </section>
      </div>
      </div>`;
  };

  function parseRecallTs(value) {
    if (typeof value !== "string" || !value.trim()) return null;
    const raw = value.trim();
    const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:?\d{2})$/i.exec(raw);
    if (!match) return null;
    const [, ys, ms, ds, hs, mins, ss, fraction, zone] = match;
    const compact = zone.replace(":", "").toUpperCase();
    const offset = compact === "Z" ? "Z" : compact.slice(0, 3) + ":" + compact.slice(3);
    const iso = ys + "-" + ms + "-" + ds + "T" + hs + ":" + mins + ":" + (ss || "00") + (fraction ? "." + fraction.slice(0, 3).padEnd(3, "0") : "") + offset;
    const t = Date.parse(iso);
    return Number.isFinite(t) ? t : null;
  }

  function placeHistoryRecalls(messages, recalls, block) {
    const beforeMessage = Array.from({ length: (messages ? messages.length : 0) + 1 }, function () { return []; });
    const unplacedEarlier = [], unplacedLater = [];
    const unplacedNoClock = [];
    const placedIds = new Set();
    if (!Array.isArray(recalls) || !recalls.length) {
      return { beforeMessage, unplacedEarlier, unplacedLater, unplacedNoClock, placedIds };
    }
    const msgs = Array.isArray(messages) ? messages : [];
    const msgTs = msgs.map(function (m) { return parseRecallTs(m && m.recorded_at); });
    const validTs = msgTs.filter(function (t) { return t != null; });
    const allSameFallback = !!(block && block.timeBasis === "archive_fallback" && msgs.length > 1 && validTs.length > 1 && Math.min.apply(null, validTs) === Math.max.apply(null, validTs));
    const hasUsableClock = validTs.length > 0 && !allSameFallback;

    recalls.forEach(function (r) {
      if (!r) return;
      if (hasUsableClock) {
        const rts = parseRecallTs(r.delivered_at);
        if (rts != null) {
          if (block?._startOffset > 0 && rts < validTs[0]) {
            unplacedEarlier.push(r);
            return;
          }
          let targetIdx = -1;
          for (let i = 0; i < msgs.length; i++) {
            if (msgTs[i] != null && msgTs[i] >= rts) { targetIdx = i; break; }
          }
          if (targetIdx >= 0) {
            beforeMessage[targetIdx].push(r);
            placedIds.add(r.id);
            return;
          }
          if (block && block._hasMore === true) {
            unplacedLater.push(r);
            return;
          }
          beforeMessage[msgs.length].push(r);
          placedIds.add(r.id);
          return;
        }
      }
      if (Array.isArray(r.evidence_lines) && r.evidence_lines.length && msgs.length) {
        const ord = Number(r.evidence_lines[0]);
        if (block?._startOffset > 0 && ord < msgs[0].ordinal) {
          unplacedEarlier.push(r);
          return;
        }
        const idx = msgs.findIndex(function (m) { return Number.isInteger(m.ordinal) && m.ordinal >= ord; });
        if (idx >= 0) {
          beforeMessage[idx].push(r);
          placedIds.add(r.id);
          return;
        }
      }
      unplacedNoClock.push(r);
    });
    return { beforeMessage, unplacedEarlier, unplacedLater, unplacedNoClock, placedIds };
  }
  E.placeHistoryRecalls = placeHistoryRecalls;

  function renderRecallSessionPill(rs) {
    if (!rs || !rs.delivered_count) return "";
    const tip = "本会话共召回 " + rs.delivered_count + " 次 · 已采纳 " + (rs.adopted_count || 0) +
      "（有效 " + (rs.success_count || 0) + " / 失败 " + (rs.failure_count || 0) + "）· 不适用 " +
      (rs.inapplicable_count || 0) + " · 未采用 " + (rs.not_used_count || 0) + " · 待核实 " + (rs.unknown_count || 0);
    let cls = "is-pending";
    let text = "✦ 召回 " + rs.delivered_count;
    if (rs.success_count > 0) { cls = "is-ok"; text += " · 有效 " + rs.success_count; }
    else if (rs.adopted_count > 0) { cls = "is-used"; text += " · 采纳 " + rs.adopted_count; }
    else if (rs.failure_count > 0) { cls = "is-fail"; text += " · 失败 " + rs.failure_count; }
    else if (rs.unknown_count > 0) { cls = "is-pending"; text += " · 待核实"; }
    else { cls = "is-muted"; text += " · 未采用"; }
    return '<span class="hist-recall-pill ' + cls + '" title="' + esc(tip) + '">' + esc(text) + "</span>";
  }

  function formatMatchMeta(r) {
    const parts = [];
    if (Number.isInteger(r.rank) && r.rank > 0) parts.push("#" + r.rank);
    const sc = Number(r.score);
    if (Number.isFinite(sc) && sc > 0) {
      parts.push(sc <= 1 ? ("匹配度 " + Math.round(sc * 100) + "%") : ("分值 " + sc.toFixed(2)));
    }
    const mtMap = { keyword: "关键词", vector: "语义", trgm: "模糊", rule: "规则", signature: "签名" };
    if (Array.isArray(r.match_types) && r.match_types.length) {
      parts.push(r.match_types.map(function (m) { return mtMap[m] || m; }).join("+"));
    }
    return parts.join(" · ");
  }

  function renderHistoryRecallActions(r, prefix) {
    const canRate = !!r.can_rate && E.canWrite();
    if (!canRate) return "";
    const inputId = prefix + "-" + esc(r.id);
    const existingRemark = r.reason === "owner_manual_feedback" ? (r.note || "") : "";
    return '<div class="hist-recall-actions" role="group" aria-label="校准这条召回记录">' +
      '<button type="button" class="btn btn-sm' + (r.adoption === "used" && r.outcome === "success" && r.reason === "owner_manual_feedback" ? " btn-ok" : "") + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="helpful" data-note-input="' + inputId + '">✓ 有帮助</button>' +
      '<button type="button" class="btn btn-sm' + (r.adoption === "used" && r.outcome === "failure" && r.reason === "owner_manual_feedback" ? " btn-danger" : "") + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="failed" data-note-input="' + inputId + '">✕ 失败</button>' +
      '<button type="button" class="btn btn-sm' + (r.adoption === "not_used" && r.reason === "owner_manual_feedback" ? " btn-primary" : "") + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="not_used" data-note-input="' + inputId + '">没用上</button>' +
      '<button type="button" class="btn btn-sm' + (r.adoption === "inapplicable" && r.reason === "owner_manual_feedback" ? " btn-primary" : "") + '" data-act="rate-delivery" data-id="' + esc(r.id) + '" data-verdict="inapplicable" data-note-input="' + inputId + '">不适用</button>' +
      (r.session_id ? '<button type="button" class="btn btn-sm" data-act="ai-review-delivery" data-id="' + esc(r.id) + '" data-force="' + (r.check_status === "manual_verified" ? "1" : "0") + '">' + (r.reason === "llm_semantic_review" ? "重跑 AI 复核" : "AI 复核") + "</button>" : "") +
      '<details class="hist-recall-remark-toggle"><summary>' + (existingRemark ? "修改备注" : "写备注") + "</summary>" +
      '<input type="text" id="' + inputId + '" class="hist-recall-note-input" maxlength="400" placeholder="可选：补一句原因（如“直接套用了毛利公式”），再点上方按钮保存" value="' + esc(existingRemark) + '" />' +
      "</details>" +
      "</div>";
  }

  function renderRecallPayloadBlock(r) {
    const sol = String(r.solution || "").trim();
    const reus = String(r.reusable_experience || "").trim();
    if (!sol && !reus) return "";
    const parts = [];
    if (sol) parts.push({ label: "解决办法", text: sol });
    if (reus && reus !== sol) parts.push({ label: "可复用经验", text: reus });
    const fullLen = parts.reduce(function (acc, p) { return acc + p.text.length; }, 0);
    if (fullLen <= 240) {
      return '<div class="hist-recall-payload">' +
        '<div class="hist-recall-payload-kicker">召回给助手的实际参考内容</div>' +
        parts.map(function (p) {
          return '<div class="hist-recall-payload-row"><b>' + esc(p.label) + "：</b><span>" + esc(p.text) + "</span></div>";
        }).join("") +
        "</div>";
    }
    let budget = 240;
    const previewHtml = parts.map(function (p) {
      if (budget <= 0) return "";
      const slice = p.text.length > budget ? (p.text.slice(0, budget) + "…") : p.text;
      budget -= slice.length;
      return '<div class="hist-recall-payload-row"><b>' + esc(p.label) + "：</b><span>" + esc(slice) + "</span></div>";
    }).filter(Boolean).join("");
    const fullHtml = parts.map(function (p) {
      return '<div class="hist-recall-payload-row"><b>' + esc(p.label) + "：</b><span>" + esc(p.text) + "</span></div>";
    }).join("");
    return '<div class="hist-recall-payload">' +
      '<div class="hist-recall-payload-kicker">召回给助手的实际参考内容</div>' +
      previewHtml +
      '<details class="hist-recall-more"><summary>展开完整召回内容（共 ' + esc(fullLen) + " 字）</summary>" + fullHtml + "</details>" +
      "</div>";
  }

  function renderHistoryRecallItem(r, isFocused) {
    const L = typeof E.deliveryLabels === "function" ? E.deliveryLabels(r) : {
      adopted: r.adoption === "used" ? "已采用" : r.adoption === "not_used" ? "未采用" : r.adoption === "inapplicable" ? "本场景不适用" : "采用情况未知",
      adoptCls: r.adoption === "used" ? "usage-used" : (r.adoption === "not_used" || r.adoption === "inapplicable") ? "usage-muted" : "",
      result: r.outcome === "success" ? "验证成功" : r.outcome === "failure" ? "验证失败" : "效果未知",
      outcomeCls: r.outcome === "failure" ? "usage-failed" : r.outcome === "success" ? "usage-used" : "",
      reason: r.reason || "暂缺可核对的判断依据",
      entry: r.channel || "其他入口",
      displayTime: E.formatHistoryTime ? E.formatHistoryTime(r.delivered_at) : (r.delivered_at || "时间未记录"),
      sourceBadge: "",
      noteLabel: "反馈说明：",
    };
    const stateCls = r.adoption === "used" && r.outcome === "failure" ? "is-failed"
      : r.adoption === "used" ? "is-adopted"
      : (r.adoption === "not_used" || r.adoption === "inapplicable") ? "is-muted" : "is-pending";
    const titleText = r.problem || (r.has_note ? "查看经验原文" : "经验原文暂不可用");
    const sameLib = !r.owner_id || r.owner_id === E.state.libraryCtx;
    const titleHtml = r.has_note && sameLib
      ? '<button type="button" class="hist-recall-title-link" data-act="open-delivery-note" data-id="' + esc(r.note_id) + '" data-from-history="1">' + esc(titleText) + "</button>"
      : '<strong class="hist-recall-title-text">' + esc(titleText) + "</strong>";
    const matchMeta = formatMatchMeta(r);
    const noteLabel = r.reason === "agent_explicit_report" ? "智能体回报说明：" : L.noteLabel;
    const verdictHtml = r.note
      ? '<div class="hist-recall-note"><strong>' + esc(noteLabel) + "</strong>" + esc(r.note) + (r.review_model ? ' <small class="muted mono">(' + esc(r.review_model) + ")</small>" : "") + "</div>"
      : '<div class="hist-recall-reason">核验依据：' + esc(L.reason) + "</div>";
    return '<div id="hist-recall-' + esc(r.id) + '" class="hist-recall-item ' + stateCls + (isFocused ? " hist-recall-card-focus" : "") + '" data-history-recall-row="' + esc(r.id) + '">' +
      '<div class="hist-recall-head">' +
        titleHtml +
        (r.category ? '<span class="hist-recall-cat">' + esc(r.category) + "</span>" : "") +
        (!sameLib ? '<span class="hist-recall-cat">来自共享库</span>' : "") +
        (matchMeta ? '<span class="hist-recall-match-meta mono">' + esc(matchMeta) + "</span>" : "") +
        '<div class="hist-recall-tags"><span class="usage-tag ' + L.adoptCls + '">' + esc(L.adopted) + '</span><span class="usage-tag ' + L.outcomeCls + '">' + esc(L.result) + "</span>" + L.sourceBadge + "</div>" +
      "</div>" +
      renderRecallPayloadBlock(r) +
      verdictHtml +
      renderHistoryRecallActions(r, "hist-delivery-note") +
      "</div>";
  }

  function renderHistoryInlineRecallGroup(group, focusId) {
    if (!Array.isArray(group) || !group.length) return "";
    const first = group[0];
    const L = typeof E.deliveryLabels === "function" ? E.deliveryLabels(first) : {
      entry: first.channel || "其他入口",
      displayTime: E.formatHistoryTime ? E.formatHistoryTime(first.delivered_at) : (first.delivered_at || "时间未记录"),
    };
    return '<aside class="hist-recall-turn" aria-label="此时调用 EvolvMem 召回">' +
      '<div class="hist-recall-turn-head">' +
        '<strong>⚡ 此时调用 EvolvMem 召回</strong>' +
        '<span class="hist-recall-time mono">' + esc(L.displayTime) + " · " + esc(L.entry) + "</span>" +
        '<span class="hist-recall-hit-count">命中 ' + esc(group.length) + " 条</span>" +
      "</div>" +
      '<div class="hist-recall-turn-items">' +
        group.map(function (r) {
          return renderHistoryRecallItem(r, focusId && Number(focusId) === Number(r.id));
        }).join("") +
      "</div>" +
      "</aside>";
  }

  function computeRecallBreakdown(recalls) {
    let adopted = 0, success = 0, failure = 0, dismissed = 0, unknown = 0;
    (recalls || []).forEach(function (r) {
      if (r.adoption === "used") {
        adopted += 1;
        if (r.outcome === "success") success += 1;
        else if (r.outcome === "failure") failure += 1;
      } else if (r.adoption === "not_used" || r.adoption === "inapplicable") {
        dismissed += 1;
      } else {
        unknown += 1;
      }
    });
    return { adopted, success, failure, dismissed, unknown };
  }

  function renderHistoryRecallToolbar(recalls, block) {
    if (!Array.isArray(recalls) || !recalls.length) return "";
    const s = E.state;
    const stats = computeRecallBreakdown(recalls);
    const curIdx = s.histFocusRecallId
      ? Math.max(0, recalls.findIndex(function (r) { return Number(r.id) === Number(s.histFocusRecallId); }))
      : 0;
    const parts = [];
    if (stats.success > 0) parts.push('<span class="is-ok">有效 ' + stats.success + "</span>");
    else if (stats.adopted > 0) parts.push('<span class="is-ok">采纳 ' + stats.adopted + "</span>");
    if (stats.failure > 0) parts.push('<span class="is-fail">失败 ' + stats.failure + "</span>");
    if (stats.dismissed > 0) parts.push("<span>不适用·未采用 " + stats.dismissed + "</span>");
    if (stats.unknown > 0) parts.push('<span class="is-pending">待核实 ' + stats.unknown + "</span>");
    return '<div class="hist-recall-toolbar" role="region" aria-label="本会话经验召回导航">' +
      '<div class="hist-recall-toolbar-left">' +
        '<strong class="hist-recall-toolbar-title">✦ 本会话召回 ' + esc(recalls.length) + " 次</strong>" +
        '<span class="hist-recall-toolbar-stats">' + parts.join(" · ") + "</span>" +
      "</div>" +
      '<div class="hist-recall-toolbar-actions">' +
        '<div class="hist-recall-stepper">' +
          '<button type="button" class="btn btn-ghost btn-sm" data-act="hist-recall-step" data-dir="-1" data-id="' + esc(block.id) + '" title="定位到上一处召回">◀ 上一处</button>' +
          '<span class="mono hist-recall-step-pos">' + (curIdx + 1) + "/" + recalls.length + "</span>" +
          '<button type="button" class="btn btn-ghost btn-sm" data-act="hist-recall-step" data-dir="1" data-id="' + esc(block.id) + '" title="定位到下一处召回">下一处 ▶</button>' +
        "</div>" +
        '<button type="button" class="btn btn-sm ' + (s.histRecallContextOnly ? "btn-primary" : "btn-ghost") + '" data-act="hist-toggle-recall-context" aria-pressed="' + (!!s.histRecallContextOnly) + '" title="只保留每处召回及其前后提问与回答，跳过无关闲聊">只看召回对照</button>' +
        '<button type="button" class="btn btn-sm" data-act="open-history-recall-drawer" data-id="' + esc(block.id) + '">召回目录 (' + esc(recalls.length) + ") ▸</button>" +
      "</div>" +
      "</div>";
  }
  E.renderHistoryRecallActions = renderHistoryRecallActions;
  E.formatMatchMeta = formatMatchMeta;

  E.views.history = function () {
    const s = E.state, w = E.canWrite(), prod = E.isProduction(), q = s.histQuery.trim();
    const grp = (s.histGrouping || "project") === "workspace" ? "workspace" : "project";
    const isProjGrp = grp === "project";
    const unit = isProjGrp ? "业务项目" : "文件夹";
    const projects = s.historyProjects || [];
    const activeProjs = projects.filter(function (p) { return !p.deleted; });
    const selected = activeProjs.find(function (p) { return p.key === s.selectedProjectKey; });
    const allBlocks = (s.historyBlocks || []).filter(function (b) {
      return !b.relatedOnly && s.histScope !== "trash" && (q || (s.histScope === "unassigned" ? b.project === null : b.project !== null));
    });
    const recalledCount = allBlocks.filter(function (b) { return b.recallSummary && b.recallSummary.delivered_count > 0; }).length;
    const onlyRecalled = !!s.histOnlyRecalled && recalledCount > 0;
    const blocks = onlyRecalled
      ? allBlocks.filter(function (b) { return b.recallSummary && b.recallSummary.delivered_count > 0; })
      : allBlocks;
    const block = blocks.find(function (b) { return b.id === s.selectedBlockId; }) ||
      (s.historyBlocks || []).find(function (b) { return b.relatedOnly && b.id === s.selectedBlockId; }) ||
      blocks[0];
    if (block) s.selectedBlockId = block.id;
    const title = function (entry) { return esc(E.historyBlockTitle(entry)); };
    const unassigned = Number.isInteger(s.liveHistory?.unassigned_count) ? s.liveHistory.unassigned_count : null;

    const help = `<details class="history-help"><summary>阅读说明</summary><div class="history-help-body"><p>打开会话时直接显示最新消息。向上翻到顶部可加载更早消息，点「回到最新」可返回最后一条。</p><p>支持在「按业务项目」与「按工作区文件夹」两种视角间切换：业务项目视图将同一平台分散在不同目录、别名和早期快照的会话聚合呈现，且不修改底层原始物理目录记录。</p><p>按工作区文件夹查看时，以 Codex 实际工作文件夹等原始路径区分同名目录。无可靠工作文件夹的会话可在未归属片段里查找。</p><p>有明确时区的时间统一显示北京时间（UTC+8）；来源时区未注明时保留原值。入库时间不代表原对话发生时间。</p>${prod ? "<p>当前读取所选用户历史库；设备库切换未接入。完整归档覆盖和检索分项评分需另行核验。</p>" : ""}</div></details>`;
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    const histTitle = prod ? (foreign ? ("历史会话 · " + esc(E.currentLibraryLabel())) : "历史会话") : "历史会话 · 离线演示";
    const readonlyNote = foreign
      ? `<div class="history-readonly">当前正在只读查看 ${esc(E.currentLibraryLabel())} (${esc(s.libraryCtx)}) 的独立历史库，下方全部项目与会话均来自该成员设备上传。</div>`
      : (!w ? '<div class="history-readonly">当前为授权只读视角，可检索与阅读原文。</div>' : "");
    const header = `<div class="history-heading"><h1>${histTitle}</h1><div class="subtabs" role="group" aria-label="历史页面"><button type="button" class="subtab ${s.histSubtab === "browse" ? "active" : ""}" aria-pressed="${s.histSubtab === "browse"}" data-act="hist-subtab" data-sub="browse">项目与会话检索</button><button type="button" class="subtab ${s.histSubtab === "attribution" ? "active" : ""}" aria-pressed="${s.histSubtab === "attribution"}" data-act="hist-subtab" data-sub="attribution">项目归属编排</button><button type="button" class="subtab ${s.histSubtab === "capture" ? "active" : ""}" aria-pressed="${s.histSubtab === "capture"}" data-act="hist-subtab" data-sub="capture">跨端续接与捕获状态</button></div>${help}</div>${readonlyNote}`;

    if (s.histSubtab === "attribution") {
      return header + (typeof E.renderAttributionWorkbench === "function" ? E.renderAttributionWorkbench() : '<div class="panel">正在初始化项目归属编排工作台…</div>');
    }

    if (s.histSubtab === "capture") {
      return header + `<div class="stage-scroll">` +
        E.unavailablePanel("跨端捕获状态尚未接入", "此页尚未读取客户端队列、上传回执、积压与连续性租约，不能据此判断同步健康。") +
        `<section class="panel"><div class="history-actions"><button type="button" class="btn btn-sm" data-act="open-capture-l3">查看捕获状态说明</button>${E.plannedButton("启动同步或回填")}</div></section></div>`;
    }

    const grpSwitch = `<div class="hist-group-switch" role="group" aria-label="历史分组视角">
      <button type="button" class="hist-group-btn ${isProjGrp ? "active" : ""}" aria-pressed="${isProjGrp}" data-act="hist-grouping" data-val="project">按业务项目</button>
      <button type="button" class="hist-group-btn ${!isProjGrp ? "active" : ""}" aria-pressed="${!isProjGrp}" data-act="hist-grouping" data-val="workspace" title="按 Codex 实际工作文件夹等来源分组。无可靠工作文件夹的记录请在未归属片段中查找。">按工作区文件夹</button>
    </div>`;

    const searchAllScope = s.histScope === "projects" && s.histSearchRange === "all";
    const searchPlaceholder = searchAllScope
      ? `搜索所有${unit}标题或对话正文（支持语义向量召回）…`
      : `搜索当前${unit}标题或对话正文（支持语义向量召回）…`;
    const filters = `<div class="history-filters"><div class="filter-bar">
      ${grpSwitch}
      ${s.histScope === "projects" && E.renderHistoryProjectPicker ? E.renderHistoryProjectPicker() : `<span class="history-scope-label">${s.histScope === "trash" ? "回收站" : "未归属片段"}</span>`}
      <input type="search" id="hist-q" autocomplete="off" value="${esc(s.histQuery)}" aria-label="搜索历史会话" placeholder="${esc(searchPlaceholder)}" ${s.histScope === "trash" ? "disabled" : ""}/>
      ${s.histScope === "projects" ? `<select id="hist-search-range" aria-label="搜索范围"><option value="all" ${s.histSearchRange === "all" ? "selected" : ""}>所有${unit}</option><option value="folder" ${s.histSearchRange !== "all" ? "selected" : ""}>当前${unit}</option></select>` : ""}
      ${E.renderHistoryDateFilter ? E.renderHistoryDateFilter() : ""}
      ${isProjGrp ? `<button type="button" class="cat-pill ${s.histIncludeChildren ? "active" : ""}" aria-pressed="${!!s.histIncludeChildren}" data-act="hist-toggle-children" title="展开并合并下属子业务任务包的会话"><span>含子项目</span></button>` : ""}
      ${w ? `<button type="button" class="btn btn-sm" data-act="open-attribution-workbench">项目归属编排</button>` : ""}
      <div class="cat-pills"><button type="button" class="cat-pill ${s.histScope === "projects" ? "active" : ""}" data-act="hist-scope" data-val="projects"><span>${unit}</span><strong>${activeProjs.length}</strong></button><button type="button" class="cat-pill ${s.histScope === "unassigned" ? "active" : ""}" data-act="hist-scope" data-val="unassigned"><span>未归属片段</span><strong>${unassigned === null ? "—" : unassigned}</strong></button>${w ? `<button type="button" class="cat-pill ${s.histScope === "trash" ? "active" : ""}" data-act="hist-scope" data-val="trash"><span>回收站</span><strong>${projects.filter(function (p) { return p.deleted; }).length}</strong></button>` : ""}</div>
    </div></div>`;

    if (s.histScope === "trash") {
      return header + filters + `<section class="panel history-trash"><h2>回收站中的文件夹与项目</h2><p class="muted">恢复后重新显示分组内的会话；此操作不删除本地文件夹或会话原文。</p>${projects.filter(function (p) { return p.deleted; }).map(function (p) {
        return `<div class="history-trash-row"><div><b>${esc(p.title)}</b><p class="muted">${esc(p.workspacePath || "")} · ${s.histDateFrom || s.histDateTo ? "匹配 " + esc(p.matchedBlocks ?? 0) + " / 全部 " : ""}${esc(p.blocks)} 个会话片段</p></div><button type="button" class="btn btn-ok btn-sm" data-act="toggle-proj-del" data-key="${esc(p.key)}">恢复${p.kind === "workspace" ? "文件夹" : "项目"}</button></div>`;
      }).join("") || "<p>回收站为空。</p>"}</section>`;
    }

    // Column 1: Linked Folder / Project Quick-Switch Sidebar (visible on desktop >=1140px)
    const isGlobalSearchMode = !!(q && s.histScope === "projects" && s.histSearchRange === "all");
    const sideQ = String(s.histSideProjQuery || "");
    const projByKey = new Map();
    activeProjs.forEach(function (p) { projByKey.set(p.key, p); });
    let matchedFacets = [];
    let globalHitTotal = allBlocks.length;
    if (isGlobalSearchMode) {
      const globalBlocks = Array.isArray(s.histGlobalSearchBlocks) ? s.histGlobalSearchBlocks : allBlocks;
      globalHitTotal = globalBlocks.length;
      const rawFacets = Array.isArray(s.histGlobalSearchProjects) && s.histGlobalSearchProjects.length
        ? s.histGlobalSearchProjects
        : (function () {
          const map = new Map();
          globalBlocks.forEach(function (b) {
            if (!b.project) return;
            let entry = map.get(b.project);
            if (!entry) {
              const found = projByKey.get(b.project);
              entry = {
                key: b.project,
                title: b.projectDisplayName || (found && found.title) || b.project,
                hit_count: 0, best_score: 0, vector_score: null, project_matched: false,
              };
              map.set(b.project, entry);
            }
            entry.hit_count += 1;
            entry.best_score = Math.max(entry.best_score, b.rrf || 0);
          });
          return Array.from(map.values()).sort(function (a, b) {
            return (b.hit_count - a.hit_count) || (b.best_score - a.best_score);
          });
        })();
      matchedFacets = rawFacets.map(function (f) {
        const base = projByKey.get(f.key);
        return {
          key: f.key,
          title: (base && base.title) || f.title || f.key,
          blocks: base ? base.blocks : f.hit_count,
          matchedBlocks: f.hit_count,
          hitCount: Number(f.hit_count || 0),
          projectMatched: !!f.project_matched,
          vectorScore: typeof f.vector_score === "number" ? f.vector_score : null,
          memoryCount: base ? (base.memoryCount || 0) : 0,
          originFolders: base ? (base.originFolders || []) : [],
          parentProject: base ? (base.parentProject || "") : "",
          workspacePath: base ? (base.workspacePath || "") : "",
          aliases: base ? (base.aliases || []) : [],
          boundWorkspaces: base ? (base.boundWorkspaces || []) : [],
          lastAt: base ? (base.lastAt || "") : "",
          deleted: false,
        };
      });
    }
    const visibleFacets = isGlobalSearchMode
      ? (sideQ.trim() && typeof E.filterHistoryProjects === "function"
        ? E.filterHistoryProjects(matchedFacets, sideQ)
        : matchedFacets.filter(function (p) {
          if (!sideQ.trim()) return true;
          return (String(p.title || "") + " " + String(p.workspacePath || "")).toLowerCase().indexOf(sideQ.trim().toLowerCase()) >= 0;
        }))
      : [];
    const sideProjs = !isGlobalSearchMode
      ? (typeof E.filterHistoryProjects === "function"
        ? E.filterHistoryProjects(projects, sideQ)
        : activeProjs.filter(function (p) {
          if (!sideQ.trim()) return true;
          return (String(p.title || "") + " " + String(p.workspacePath || "")).toLowerCase().indexOf(sideQ.trim().toLowerCase()) >= 0;
        }))
      : [];
    const activeFacetProj = isGlobalSearchMode && s.histSearchProjectFilter ? projByKey.get(s.histSearchProjectFilter) : null;
    const projCol = isGlobalSearchMode
      ? `<aside class="history-proj-panel is-search-filtered" aria-label="命中${unit}列表">
        <div class="history-proj-head">
          <input type="search" id="hist-side-proj-q" autocomplete="off" value="${esc(sideQ)}" placeholder="筛命中${unit} (${matchedFacets.length})…" aria-label="筛选命中${unit}列表" />
        </div>
        <div id="history-proj-scroll" class="history-proj-scroll">
          ${!sideQ.trim() ? `<button type="button" class="hist-proj-card hist-proj-all-hits ${!s.histSearchProjectFilter ? "active" : ""}" data-act="hist-clear-search-proj-filter">
            <div class="hist-proj-title">全部命中${unit}</div>
            <div class="hist-proj-meta"><span class="mono">${matchedFacets.length} 个${unit} · ${globalHitTotal} 条会话</span></div>
          </button>` : ""}
          ${visibleFacets.map(function (p) {
            const isFacetAct = s.histSearchProjectFilter === p.key;
            const isReadingOwner = !s.histSearchProjectFilter && block && block.project === p.key;
            const hitBadge = p.hitCount > 0
              ? `<span class="hist-proj-hit-pill">命中 ${esc(p.hitCount)} 条</span>`
              : `<span class="hist-proj-hit-pill is-semantic">⚡ 语义相关</span>`;
            const readingBadge = isReadingOwner ? `<span class="hist-proj-reading-pill">当前阅读</span>` : "";
            return `<button type="button" class="hist-proj-card ${isFacetAct ? "active" : (isReadingOwner ? "is-reading-owner" : "")}" data-act="hist-pick-proj" data-key="${esc(p.key)}" title="${esc(p.workspacePath || (p.originFolders || []).join(" · ") || p.title)}">
              <div class="hist-proj-title">${esc(p.title)}</div>
              <div class="hist-proj-hit-row">${hitBadge}${readingBadge}</div>
              <div class="hist-proj-meta"><span class="mono">共 ${esc(p.blocks ?? 0)} 会话</span>${p.lastAt ? `<span>·</span><span class="mono">${esc(p.lastAt.slice(5, 16))}</span>` : ""}</div>
            </button>`;
          }).join("") || `<div class="muted" style="padding:14px 8px;font-size:12.4px;text-align:center">${s.histSearching ? "正在跨项目检索…" : `没有命中「${esc(q)}」的${unit}`}</div>`}
          <div class="hist-proj-search-foot">
            <span class="muted">仅展示命中「${esc(q)}」的 ${matchedFacets.length} / ${activeProjs.length} 个${unit}</span>
            <button type="button" class="btn btn-ghost btn-sm" data-act="hist-clear-search">清空搜索，看全部</button>
          </div>
        </div>
      </aside>`
      : `<aside class="history-proj-panel" aria-label="${unit}切换栏">
        <div class="history-proj-head">
          <input type="search" id="hist-side-proj-q" autocomplete="off" value="${esc(sideQ)}" placeholder="筛${unit} (${activeProjs.length})…" aria-label="筛选${unit}列表" />
        </div>
        <div id="history-proj-scroll" class="history-proj-scroll">
          ${sideProjs.map(function (p) {
            const isAct = s.histScope === "projects" && s.selectedProjectKey === p.key;
            const cntTxt = s.histDateFrom || s.histDateTo
              ? "匹配 " + esc(p.matchedBlocks ?? 0) + " / " + esc(p.blocks ?? "未知")
              : esc(p.blocks ?? "未知") + " 会话";
            const memTxt = isProjGrp && p.memoryCount > 0 ? " · " + esc(p.memoryCount) + " 记忆" : "";
            const originBadge = isProjGrp && (p.originFolders || []).length > 1
              ? `<div class="hist-proj-origin">聚合自 ${p.originFolders.length} 处来源${p.parentProject ? " · 子项目" : ""}</div>`
              : (isProjGrp && p.parentProject ? `<div class="hist-proj-origin">子项目 · ${esc(p.parentProject)}</div>` : "");
            return `<button type="button" class="hist-proj-card ${isAct ? "active" : ""}" data-act="hist-pick-proj" data-key="${esc(p.key)}" title="${esc(p.workspacePath || (p.originFolders || []).join(" · ") || p.title)}">
              <div class="hist-proj-title">${esc(p.title)}</div>
              <div class="hist-proj-meta"><span class="mono">${cntTxt}${memTxt}</span>${p.lastAt ? `<span>·</span><span class="mono">${esc(p.lastAt.slice(5, 16))}</span>` : ""}</div>
              ${originBadge}
            </button>`;
          }).join("") || `<div class="muted" style="padding:14px 8px;font-size:12.4px;text-align:center">没有匹配的${unit}</div>`}
          ${!sideQ.trim() ? `<button type="button" class="hist-proj-card ${s.histScope === "unassigned" ? "active" : ""}" data-act="hist-pick-unassigned">
            <div class="hist-proj-title">未归属片段</div>
            <div class="hist-proj-meta"><span class="mono">${unassigned === null ? "—" : unassigned + " 个会话"}</span></div>
          </button>` : ""}
        </div>
      </aside>`;

    let provStrip = "";
    if (isProjGrp && selected && s.histScope === "projects" && (!q || s.histSearchRange !== "all")) {
      const chips = [];
      if ((selected.boundWorkspaces || []).length) chips.push("绑定目录：" + selected.boundWorkspaces.map(function (bw) { return bw.name; }).join("、"));
      if ((selected.aliases || []).length) chips.push("合并别名：" + selected.aliases.join("、"));
      if ((selected.childProjects || []).length) chips.push("子项目：" + selected.childProjects.join("、") + (s.histIncludeChildren ? "（已展开）" : "（未展开）"));
      if ((selected.originFolders || []).length > 1) chips.push("来源：" + selected.originFolders.join(" · "));
      if (selected.memoryCount > 0) chips.push("演进记忆：" + selected.memoryCount + " 条");
      if (chips.length) provStrip = `<div class="hist-provenance-bar">${chips.map(function (c) { return `<span class="hist-prov-chip">${esc(c)}</span>`; }).join("")}</div>`;
    }

    const headActions = (selected && w && s.histScope === "projects" && (!q || s.histSearchRange !== "all"))
      ? `<div class="hist-list-actions">${!isProjGrp ? `<button type="button" class="btn btn-ghost btn-sm" data-act="open-bind-workspace" data-key="${esc(selected.key)}">归属到项目</button>` : ""}<button type="button" class="btn btn-ghost btn-sm" data-act="toggle-proj-del" data-key="${esc(selected.key)}" aria-label="管理${unit} ${esc(selected.title)}">管理${unit}</button></div>`
      : "";

    const recalledToggle = recalledCount > 0
      ? `<button type="button" class="btn btn-sm ${onlyRecalled ? "btn-primary" : "btn-ghost"}" data-act="hist-toggle-recalled" aria-pressed="${onlyRecalled}" title="仅筛选本次对话中召回过经验的会话">✦ 有召回 (${recalledCount})</button>`
      : "";
    let searchStatusBar = "";
    if (q) {
      const meta = s.histSearchMeta;
      const scopeTxt = s.histScope === "unassigned"
        ? "未归属"
        : (activeFacetProj ? activeFacetProj.title : (s.histSearchRange === "all" ? "跨全项目" : `当前${unit}`));
      if (s.histSearching) {
        searchStatusBar = `<div class="hist-search-status" role="status"><span class="hist-search-meta-pill is-loading">正在检索（${esc(scopeTxt)}）…</span></div>`;
      } else {
        const modeLabel = meta && meta.vector_used ? "⚡ 语义+关键词" : "关键词";
        const msTxt = meta && typeof meta.elapsed_ms === "number" ? ` · ${Math.round(meta.elapsed_ms)}ms` : "";
        const clearFacetBtn = activeFacetProj
          ? `<button type="button" class="hist-search-facet-reset" data-act="hist-clear-search-proj-filter" title="返回全部命中${unit}">全部</button>`
          : "";
        searchStatusBar = `<div class="hist-search-status" role="status"><span class="hist-search-meta-pill ${meta && meta.vector_used ? "is-vector" : ""}" title="${esc(scopeTxt)} · ${modeLabel}${esc(msTxt)}">${esc(scopeTxt)} · ${modeLabel}${esc(msTxt)}</span>${clearFacetBtn}</div>`;
      }
    }
    // Column 2: Sessions List (.list-panel & #history-list-scroll.list-scroll preserved for all tests)
    const list = `<div class="list-panel"><div class="list-head"><strong>会话 (${blocks.length})</strong>${recalledToggle}${headActions}</div>${searchStatusBar}${provStrip}<div id="history-list-scroll" class="list-scroll">
      ${blocks.map(function (b) {
        const originTag = isProjGrp && b.originWorkspaceName
          ? `<span class="hist-origin-pill" title="${esc(b.originWorkspacePath || b.originWorkspaceName)}">来自: ${esc(b.originWorkspaceName)}</span>` : "";
        const childTag = isProjGrp && b.viaChildProject
          ? `<span class="hist-child-pill">子项目: ${esc(b.viaChildDisplayName || b.viaChildProject)}</span>` : "";
        const recallTag = renderRecallSessionPill(b.recallSummary);
        const projHitTag = q && s.histSearchRange === "all"
          ? `<span class="hist-search-proj-pill" title="所属${unit}">${esc(b.projectDisplayName || projects.find(function (p) { return p.key === b.project; })?.title || "未归属")}</span>`
          : "";
        let matchTag = "";
        if (q && Array.isArray(b.matchModes) && b.matchModes.length) {
          const hasVec = b.matchModes.indexOf("vector") >= 0;
          const hasLex = b.matchModes.indexOf("lexical") >= 0;
          const pct = typeof b.vectorScore === "number" ? " " + Math.round(b.vectorScore * 100) + "%" : "";
          if (hasVec && hasLex) matchTag = `<span class="hist-match-pill is-hybrid">语义+关键词${esc(pct)}</span>`;
          else if (hasVec) matchTag = `<span class="hist-match-pill is-vector">⚡ 语义召回${esc(pct)}</span>`;
          else if (hasLex) matchTag = `<span class="hist-match-pill is-lexical">关键词</span>`;
        }
        const rawSnip = q && b.searchSnippet && b.searchSnippet !== b.title ? b.searchSnippet : "";
        const snipHtml = rawSnip ? `<div class="hist-search-snippet">${esc(rawSnip)}</div>` : "";
        return `<button type="button" class="list-entry ${block?.id === b.id ? "active" : ""}" data-act="select-block" data-id="${esc(b.id)}"><div class="list-entry-title">${title(b)}</div><div class="list-entry-meta">${b.threadKind === "fork" ? "<span>用户分支</span>" : ""}<span>${b.turns == null ? "轮次未记录" : esc(b.turns) + " 轮对话"}</span><span>${b.timeBasis === "archive_fallback" ? "入库：" : ""}${esc(E.formatHistoryTime(b.lastAt))}</span></div>${projHitTag || matchTag || recallTag || originTag || childTag ? `<div class="hist-entry-tags">${projHitTag}${matchTag}${recallTag}${originTag}${childTag}</div>` : ""}${snipHtml}</button>`;
      }).join("") || '<p class="history-empty">' + (s.histSearching ? "正在跨项目检索会话…" : s.histDateLoading ? "正在按日期读取会话…" : `没有找到匹配的会话，可调整日期、搜索词或${unit}。`) + "</p>"}
    </div></div>`;

    // Column 3: Conversational Transcript Reader (100% preserving commit 5298599 images, titles & fork lineage)
    let reader = '<p class="history-empty">从左侧选择会话，阅读原文。</p>';
    if (block) {
      const messages = E.historyMessages(block), count = messages.length;
      const start = block._startOffset || 0;
      const recalls = Array.isArray(block.experienceRecalls) ? block.experienceRecalls : [];
      const placement = placeHistoryRecalls(messages, recalls, block);
      const recallToolbarHtml = renderHistoryRecallToolbar(recalls, block);
      const heading = title(block);
      const rawVersions = prod && w && s.ownerId === s.libraryCtx
        ? '<details class="history-branches" data-raw-block="'+esc(block.id)+'" data-raw-owner="'+esc(s.ownerId)+'"><summary>导出原始记录</summary><div aria-live="polite"></div></details>' : '';
      const renderPlacedGroup = function (arr) {
        return renderHistoryInlineRecallGroup(arr, s.histFocusRecallId);
      };
      const contextOnly = !!s.histRecallContextOnly && recalls.length > 0 && messages.length > 0;
      let visibleMsgIndices = null;
      if (contextOnly) {
        visibleMsgIndices = new Set();
        for (let slot = 0; slot <= messages.length; slot++) {
          if (!placement.beforeMessage[slot] || !placement.beforeMessage[slot].length) continue;
          for (let back = slot - 1, steps = 0; back >= 0 && steps < 2; back--, steps++) {
            visibleMsgIndices.add(back);
            if (messages[back] && messages[back].role === "user") break;
          }
          if (slot < messages.length) {
            visibleMsgIndices.add(slot);
            if (messages[slot] && messages[slot].role === "user" && slot + 1 < messages.length) {
              visibleMsgIndices.add(slot + 1);
            }
          }
        }
      }
      let feedHtml = "";
      let skipped = 0;
      const flushSkip = function () {
        if (skipped > 0) {
          feedHtml += `<div class="hist-recall-skip">··· 已略过 ${skipped} 条无召回消息 ···</div>`;
          skipped = 0;
        }
      };
      messages.forEach(function (m, i) {
        const beforeHtml = renderPlacedGroup(placement.beforeMessage[i]);
        if (beforeHtml) flushSkip();
        feedHtml += beforeHtml;
        if (visibleMsgIndices && !visibleMsgIndices.has(i)) {
          skipped += 1;
          return;
        }
        flushSkip();
        const role = m.role === "assistant" ? "助手" : m.role === "user" ? "用户" : m.role || "消息";
        const roleCls = m.role === "assistant" ? "assistant" : m.role === "user" ? "user" : "";
        const basis = m.time_basis || block.timeBasis;
        feedHtml += `<div class="chat-bubble ${roleCls}" data-message-index="${start + i}"><div class="chat-meta"><div class="chat-role">${esc(role)}</div><span class="chat-time">${basis === "archive_fallback" ? "入库时间：" : "记录时间："}${esc(E.formatHistoryTime(m.recorded_at))}</span></div><div class="history-message">${E.renderHistoryMessage(m, block)}</div></div>`;
      });
      const tailHtml = renderPlacedGroup(placement.beforeMessage[messages.length]);
      if (tailHtml) flushSkip();
      feedHtml += tailHtml;
      flushSkip();

      const earlier = placement.unplacedEarlier.length;
      const earlierBanner = earlier
        ? `<div class="hist-recall-later-banner"><span>更早的消息中还有 ${earlier} 次召回</span><button type="button" class="btn btn-sm" data-act="hist-load-all-recalls" data-id="${esc(block.id)}" ${block._turnsLoading ? "disabled" : ""}>加载更早召回</button></div>`
        : "";
      const laterBanner = placement.unplacedLater.length > 0
        ? `<div class="hist-recall-later-banner"><span>还有 <strong>${esc(placement.unplacedLater.length)}</strong> 次召回位于后续未加载消息中</span><button type="button" class="btn btn-sm" data-act="hist-load-all-recalls" data-id="${esc(block.id)}" ${block._turnsLoading ? "disabled" : ""}>${block._turnsLoading ? "正在加载…" : "加载后续召回"}</button></div>`
        : "";
      const noClockNote = placement.unplacedNoClock.length > 0
        ? `<details class="hist-recall-noclock"><summary>另有 ${esc(placement.unplacedNoClock.length)} 条召回因原消息缺少独立时间戳，请点击上方「召回目录 (${esc(recalls.length)})」查看与校准</summary><div style="margin-top:8px">${placement.unplacedNoClock.map(function (r) { return renderHistoryInlineRecallGroup([r], s.histFocusRecallId); }).join("")}</div></details>`
        : "";

      const progress = `已显示 ${count}${block.messageCount == null ? "" : " / " + esc(block.messageCount)} 条消息`;
      const loadLabel = block._turnsLoading ? "正在加载…" : block._turnsError ? "重试加载"
        : start ? "加载更早消息" : count ? "加载更多消息" : "加载消息";
      const pagination = `<div class="history-pagination" role="status"><span>${progress}</span>
        ${block._turnsError ? `<span class="history-load-error">${esc(block._turnsError)}</span>` : ""}
        ${start || block._hasMore || !block._turnsLoaded
          ? `<button type="button" class="btn btn-sm" data-act="history-load-more" data-id="${esc(block.id)}" ${block._turnsLoading ? "disabled" : ""}>${loadLabel}</button>`
          : ""}</div>`;
      const latest = count > 1 && !contextOnly && !block._hasMore
        ? '<button type="button" class="btn btn-ghost btn-sm" data-act="history-latest">回到最新</button>' : "";
      const blockProjObj = block.project ? projByKey.get(block.project) : null;
      const blockProjTitle = block.projectDisplayName || (blockProjObj && blockProjObj.title) || "";
      const readerProjChip = isGlobalSearchMode && block.project && blockProjTitle
        ? `<button type="button" class="hist-reader-proj-btn" data-act="hist-enter-project" data-key="${esc(block.project)}" title="清空搜索并进入该${unit}">所属${unit}：${esc(blockProjTitle)} →</button>`
        : "";
      reader = `<div class="history-reader-head"><h2 class="prose-lead" title="${heading}">${heading}</h2><div class="history-reader-meta">${readerProjChip}${block.threadKind === "fork" ? "<span>用户分支</span>" : ""}<span>${block.messageCount == null ? "消息数未记录" : esc(block.messageCount) + " 条消息"}</span><span>${block.timeBasis === "archive_fallback" ? "入库时间：" : "最近记录："}${esc(E.formatHistoryTime(block.lastAt))}</span>${E.renderHistoryRelations(block)}${latest}<button type="button" class="btn btn-ghost btn-sm" data-act="history-source-info" data-id="${esc(block.id)}">来源与记录信息</button></div></div>
      ${recallToolbarHtml}${rawVersions}<div id="history-reader-scroll" class="history-reader-scroll" data-block-id="${esc(block.id)}" data-start="${block._turnsLoaded ? start : ""}" data-revision="${esc(block._turnsRevision || "")}">
      ${start ? pagination + earlierBanner : ""}<div class="chat-feed">
      ${feedHtml || (block.threadKind === "fork" && block._turnsLoaded && !block._turnsError ? '<p class="history-empty">此分支还没有独立消息。</p>' : "")}
      </div>${laterBanner}${noClockNote}${start ? "" : pagination}</div>`;
    }
    const showProjModeBar = isProjGrp && selected && s.histScope === "projects";
    const memMode = showProjModeBar && !isGlobalSearchMode && s.histProjectMode === "memories";
    let projModeBar = "";
    if (isGlobalSearchMode && !s.histSearchProjectFilter) {
      const curHitProjTitle = block && block.project
        ? (block.projectDisplayName || (projByKey.get(block.project)?.title) || block.project)
        : "";
      projModeBar = `<div class="hist-proj-mode-bar is-global-search">
        <div class="hist-proj-mode-left">
          <span class="hist-global-search-summary">🔍 跨全部${unit}检索「<strong>${esc(q)}</strong>」</span>
          <span class="muted" style="font-size:12px">命中 ${matchedFacets.length} 个${unit} · ${blocks.length} 条会话</span>
        </div>
        <div class="hist-proj-mode-right">
          ${curHitProjTitle ? `<span class="muted" style="font-size:12px">当前阅读：<strong>${esc(curHitProjTitle)}</strong></span><button type="button" class="btn btn-sm" data-act="hist-enter-project" data-key="${esc(block.project)}">进入该项目 →</button>` : ""}
          <button type="button" class="btn btn-ghost btn-sm" data-act="hist-clear-search">清空搜索</button>
        </div>
      </div>`;
    } else if (showProjModeBar) {
      projModeBar = `<div class="hist-proj-mode-bar">
          <div class="hist-proj-mode-left">
            ${isGlobalSearchMode && s.histSearchProjectFilter ? `<button type="button" class="btn btn-sm" data-act="hist-clear-search-proj-filter">← 全部命中${unit} (${matchedFacets.length})</button>` : ""}
            <div class="attr-seg" role="group" aria-label="项目内容视角">
              <button type="button" class="attr-seg-btn ${!memMode ? "active" : ""}" data-act="hist-proj-mode" data-val="sessions">💬 会话原文 <span class="attr-seg-num">${blocks.length}</span></button>
              <button type="button" class="attr-seg-btn ${memMode ? "active" : ""}" data-act="hist-proj-mode" data-val="memories">🧭 演进记忆时间线 <span class="attr-seg-num">${esc(selected.memoryCount || 0)}</span></button>
            </div>
            <span class="muted" style="font-size:12px">${esc(selected.title)}</span>
          </div>
          <div class="hist-proj-mode-right">
            ${isGlobalSearchMode ? `<button type="button" class="btn btn-sm" data-act="hist-enter-project" data-key="${esc(selected.key)}">进入该项目 →</button><button type="button" class="btn btn-ghost btn-sm" data-act="hist-clear-search">清空搜索</button>` : (w ? `<button type="button" class="btn btn-ghost btn-sm" data-act="open-scattered-scan" data-key="${esc(selected.key)}">🔍 扫描散落会话</button>` : "")}
          </div>
        </div>`;
    }
    if (memMode && typeof E.renderProjectMemoryTimeline === "function") {
      return header + filters + projModeBar + `<div class="split-workspace history-split history-3col">${projCol}${E.renderProjectMemoryTimeline(selected)}</div>`;
    }
    return header + filters + projModeBar + `<div class="split-workspace history-split history-3col">${projCol}${list}<section id="history-reader-panel" class="detail-panel history-reader" aria-label="历史会话原文阅读器">${reader}</section></div>`;
  };
  async function loadVersions(panel, before) {
    if (panel.dataset.loading === '1') return;
    const content = panel.querySelector('div');
    panel.dataset.loading = '1';
    const page = new URLSearchParams({block_id:panel.dataset.rawBlock, owner_id:panel.dataset.rawOwner, versions:'1'});
    if (before) page.set('before', before);
    const status = root.document.createElement('p');
    status.textContent = '正在读取版本…';
    content.append(status);
    try {
      const response = await root.fetch('/api/console-v2/history/raw?' + page, {credentials:'same-origin',cache:'no-store'});
      if (!response.ok) throw new Error('version request failed');
      const data = await response.json();
      if (!data.ok || !Array.isArray(data.versions)) throw new Error('invalid version list');
      if (!panel.isConnected) return;
      status.remove();
      content.querySelector('button')?.remove();
      for (const version of data.versions) {
        const link = root.document.createElement('a');
        const params = new URLSearchParams({block_id:panel.dataset.rawBlock,owner_id:panel.dataset.rawOwner,archive_id:String(version.archive_id)});
        link.href = '/api/console-v2/history/raw?' + params;
        link.download = 'archive-' + version.archive_id + '.jsonl';
        const time = E.formatHistoryTime(version.created_at);
        link.textContent = (version.source_order ? '版本 ' + version.source_order : '归档 ' + version.archive_id) + ' · ' + time;
        const row = root.document.createElement('p');
        row.append(link);
        content.append(row);
      }
      if (!data.versions.length && !before) content.textContent = '没有可导出的归档版本。';
      if (data.before) {
        const more = root.document.createElement('button');
        more.type = 'button';
        more.className = 'btn btn-sm';
        more.textContent = '较早版本';
        more.addEventListener('click', () => loadVersions(panel, String(data.before)));
        content.append(more);
      }
      panel.dataset.loaded = '1';
    } catch (_) {
      status.textContent = '读取失败。收起并重新打开可重试。';
      if (!before) panel.dataset.loaded = '';
    } finally {
      panel.dataset.loading = '';
    }
  }
  root.document?.addEventListener('toggle', event => {
    const panel = event.target;
    if (panel.matches?.('details[data-raw-block]') && panel.open && !panel.dataset.loaded) {
      panel.querySelector('div').replaceChildren();
      loadVersions(panel);
    }
  }, true);
})(typeof window !== "undefined" ? window : globalThis);
