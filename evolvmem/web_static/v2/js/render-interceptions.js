/* EvolvMem Web Console v2 — M3 Non-Write Interception Ledger (10-Layer Funnel + L1/L2/L3 + Rescue) */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  const esc = E.esc;

  E.renderL2BlindComparison = function (opts) {
    const o = opts || {};
    const chain = o.chain || [];
    const l2aStep = E.reviewGates.lastStep(chain, function (d) { return d.layer === "L2a"; });
    const l2bStep = E.reviewGates.lastStep(chain, function (d) { return d.layer === "L2b"; });
    const hitStep = o.finalLayer === "L2a" ? l2aStep : l2bStep;
    const mHit = (hitStep && hitStep.meta) || {};
    const mA = (l2aStep && l2aStep.meta) || {};
    const mB = (l2bStep && l2bStep.meta) || {};

    const blindPrompt = mHit.blind_prompt || mA.blind_prompt || mB.blind_prompt ||
      ("触发范围: " + JSON.stringify(o.scope || {}) + "\n问题现象: " + (o.problem || ""));
    const l2aPred = String(mA.model_prediction || mB.flash_prediction || "").trim();
    const l2bPred = String(mB.model_prediction || "").trim();
    const l2aModel = (l2aStep && l2aStep.judge_model) || (E.isProduction() ? "未返回裁判模型" : "deepseek-v4-flash");
    const l2bModel = (l2bStep && l2bStep.judge_model) || (E.isProduction() ? "未返回裁判模型" : "deepseek-chat");
    const activeModel = (hitStep && hitStep.judge_model) || (E.isProduction() ? "未返回裁判模型" : o.proposerModel || "-");
    const score = hitStep && hitStep.confidence != null ? " · 本轮评分 " + Math.round(Number(hitStep.confidence) * 100) + "%" : "";
    const rationale = (hitStep && hitStep.detail) || o.fallbackDetail || "";

    let leftBody = "";
    if (l2aPred && l2bPred) {
      leftBody = `
        <div class="prose-section">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:4px">
            <span class="badge">${esc("L2a 快模初筛 (" + l2aModel + ")")}</span>
          </div>
          <div style="white-space:pre-wrap;color:var(--ink)">${esc(l2aPred)}</div>
        </div>
        <div style="border-top:1px dashed var(--line);padding-top:8px;margin-top:4px">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:4px">
            <span class="badge badge-warn">${esc("L2b 强模复核 (" + l2bModel + ")")}</span>
          </div>
          <div style="white-space:pre-wrap;color:var(--ink)">${esc(l2bPred)}</div>
        </div>`;
    } else if (l2aPred || l2bPred) {
      const onlyPred = l2bPred || l2aPred;
      const onlyModel = l2bPred ? l2bModel : (l2aPred ? l2aModel : activeModel);
      leftBody = `
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px">
          <span class="badge badge-warn">${esc(onlyModel)}</span>
          <span class="muted" style="font-size:12px">${esc(o.finalLayer || "L2")}</span>
        </div>
        <div style="white-space:pre-wrap;color:var(--ink)">${esc(onlyPred)}</div>`;
    } else {
      leftBody = `<div class="muted" style="font-size:13px">该历史条目未记录模型原始盲猜文本</div>`;
    }

    const layerTag = o.finalLayer || (l2bStep ? "L2b" : "L2a");
    const verdictStrip = o.isRejected
      ? `<div class="callout-box" style="border-color:var(--danger-border);border-left-color:var(--danger);background:var(--danger-soft)">
          <div style="font-weight:700;color:var(--danger);margin-bottom:4px">④ ${esc(layerTag)} 本轮建议不入库${esc(score)}</div>
          <div>${esc(rationale || E.reviewGates.reasonName(o.reasonCode) || "未记录具体原因。")}</div>
        </div>`
      : `<div class="callout-box" style="border-color:var(--ok-border);border-left-color:var(--ok);background:var(--ok-soft)">
          <div style="font-weight:700;margin-bottom:4px">④ ${esc(layerTag)} 本轮结果 · ${esc(hitStep && hitStep.verdict === "pass" ? "通过" : "转交后续判断")}${esc(score)}</div>
          <div>${esc(rationale || "未记录具体原因。")}</div>
        </div>`;

    return `
      <div class="prose-section"><h3>L2 盲测对照诊断（${esc(layerTag)} · ${esc(o.reasonCode || "-")}）</h3></div>
      <div class="compare-card" style="background:var(--surface-solid)">
        <h4>① 盲测输入题面</h4>
        <div style="white-space:pre-wrap;color:var(--ink-secondary)">${esc(blindPrompt)}</div>
      </div>
      <div class="grid-2">
        <div class="compare-card" style="border-color:var(--warn-border)">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
            <h4>② 模型无经验盲猜输出</h4>
            <span class="badge badge-warn">无记忆裸测</span>
          </div>
          ${leftBody}
        </div>
        <div class="compare-card" style="border-color:var(--brand-border)">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
            <h4>③ 会话提炼候选经验</h4>
            <span class="badge badge-brand">${esc(o.proposerModel || "-")}</span>
          </div>
          <div><strong>候选解法：</strong><div style="white-space:pre-wrap;color:var(--ink);margin-top:2px">${esc(o.solution || "-")}</div></div>
          ${o.misbelief ? `<div style="padding-top:6px;border-top:1px dashed var(--line)"><strong style="color:var(--warn)">纠正误区：</strong><span class="secondary">${esc(o.misbelief)}</span></div>` : ""}
        </div>
      </div>
      ${verdictStrip}`;
  };

  function renderL2LayerDiagnostic(it) {
    const chain = it.gate_chain || [];
    const diag = it.diagnostic || {};
    const hitStep = chain.find(function (d) { return d.layer === it.layer && (d.verdict === "reject" || d.verdict === "merge"); }) || chain[chain.length - 1] || {};
    const meta = hitStep.meta || {};

    if (it.layer === "L2a" || it.layer === "L2b") {
      return E.renderL2BlindComparison({
        chain: chain,
        finalLayer: it.layer,
        isRejected: true,
        reasonCode: it.reason_code,
        problem: it.problem || it.title,
        solution: it.solution,
        reusable: it.reusable_experience,
        misbelief: it.misbelief,
        scope: it.scope,
        proposerModel: it.model,
        fallbackDetail: it.detail
      });
    }

    if (it.layer === "L1") {
      const cos = typeof meta.cosine_similarity === "number" && Number.isFinite(meta.cosine_similarity) ? meta.cosine_similarity : (E.isProduction() ? null : 0.90);
      const threshold = typeof meta.threshold === "number" && Number.isFinite(meta.threshold) ? meta.threshold : (E.isProduction() ? null : 0.88);
      const pct = cos == null ? null : Math.min(100, Math.max(0, Math.round(cos * 100)));
      const tgt = diag.target_note || {};
      return `
        <div class="prose-section">
          <h3>L1 语义向量去重对比（余弦相似度 ${cos == null ? "未返回" : cos.toFixed(3)} / 阈值 ${threshold == null ? "未返回" : threshold}）</h3>
          ${pct == null ? '<p class="muted">接口未返回余弦相似度，不绘制进度条。</p>' : `<div class="sim-meter"><i style="width:${pct}%"></i></div>`}
        </div>
        <div class="grid-2">
          <div class="compare-card">
            <h4>新候选经验</h4>
            <b>${esc(it.problem)}</b>
            <div class="secondary">${esc(it.solution)}</div>
          </div>
          <div class="compare-card" style="border-color:var(--ok-border)">
            <h4>命中既有经验 (${esc(meta.nearest_note_id || tgt.id || "未返回记录标识")})</h4>
            <b>${esc(tgt.problem || (E.isProduction() ? "未返回既有经验正文" : "主库相似经验"))}</b>
            <div class="secondary">${esc(tgt.solution || (E.isProduction() ? "未返回既有解法；证据是否累加需查事件记录。" : "证据次数已自动累加，无需重复建卡。"))}</div>
          </div>
        </div>`;
    }

    if (it.layer === "L0") {
      const fl = meta.field_lengths || { problem: it.problem.length, solution: it.solution.length, reusable_experience: (it.reusable_experience || "").length };
      const lim = meta.limits || { problem: 120, solution: 240, reusable_experience: 120 };
      const evCnt = meta.evidence_count != null ? meta.evidence_count : (it.evidence ? it.evidence.length : 0);
      return `
        <div class="prose-section"><h3>L0 规则与字段边界检查 (${esc(it.reason_code)})</h3></div>
        <div class="check-grid">
          <div class="check-item"><span>problem 字数</span><b>${fl.problem} / ${lim.problem} 字</b></div>
          <div class="check-item"><span>solution 字数</span><b>${fl.solution} / ${lim.solution} 字</b></div>
          <div class="check-item"><span>reusable 字数</span><b>${fl.reusable_experience} / ${lim.reusable_experience} 字</b></div>
          <div class="check-item"><span>原始证据指针</span><b style="color:${evCnt ? "var(--ok)" : "var(--danger)"}">${evCnt} 条 (${evCnt ? "有效" : "缺失"})</b></div>
        </div>`;
    }

    if (it.layer === "L3") {
      const tr = diag.trial || {};
      const tgt = diag.target_note || {};
      const count = function (value, fallback) { return typeof value === "number" && Number.isFinite(value) ? value : (E.isProduction() ? null : fallback); };
      const req = count(tr.required_successes, 2);
      const cur = count(tr.success_count, 0);
      const failures = count(tr.failure_count, 0);
      const pct = cur == null || req == null || req <= 0 ? null : Math.min(100, Math.max(0, Math.round((cur / req) * 100)));
      return `
        <div class="prose-section">
          <h3>L3 关系调和与试用观察进度（${esc(tr.relation || it.reason_code)}）</h3>
          ${pct == null ? '<p class="muted">试用进度无法计算：计数未返回或要求次数非正数。</p>' : `<div class="sim-meter"><i style="width:${pct}%;background:var(--brand)"></i></div>`}
          <div class="muted" style="font-size:13px">试用成功 ${cur == null ? "未返回" : cur} / ${req == null ? "未返回" : req} 次 · 失败 ${failures == null ? "未返回" : failures} 次</div>
        </div>
        ${tgt.problem ? `<div class="callout-box"><b>被对照旧经验：</b>${esc(tgt.problem)}</div>` : ""}`;
    }

    if (it.layer === "Extract" || it.layer === "Quota" || it.layer === "Moments") {
      return `
        <div class="callout-box" style="border-color:var(--warn-border);border-left-color:var(--warn);background:var(--warn-soft)">
          <div style="font-weight:700;margin-bottom:4px">${esc(it.layer)} 前置拦截 · ${esc(it.reason_code)}</div>
          <div class="secondary">${esc(diag.moment_summary || it.detail)}</div>
        </div>`;
    }

    const rev = diag.review || {};
    return `
      <div class="callout-box" style="border-color:var(--danger-border);border-left-color:var(--danger);background:var(--danger-soft)">
        <div style="font-weight:700;margin-bottom:4px">${esc(it.layer)} 处理结论 · ${esc(it.reason_code)}</div>
        <div>${esc(rev.note || it.detail)}</div>
      </div>`;
  }

  E.renderInterceptionsView = function () {
    const s = E.state;
    const w = E.canWrite();
    const canOps = typeof E.canInspectOwnerOps === "function" ? E.canInspectOwnerOps() : w;
    if (!canOps) {
      return `
        ${E.renderExpSubtabs("interceptions")}
        <div class="banner banner-danger">仅知识库本人或获授权管理员可查看「未写入 / 门控拦截」明细。</div>`;
    }

    const f = s.intFilters;
    const funnel = s.interceptionFunnel || { layers: {}, total_intercepted: 0, rescued_total: 0 };
    const layerCounts = funnel.layers || {};
    const allItems = s.interceptions || [];

    const visible = allItems.filter(function (it) {
      if (f.layer !== "all" && it.layer !== f.layer) return false;
      if (f.track !== "all" && it.track !== f.track) return false;
      if (f.category !== "all" && it.category !== f.category) return false;
      if (f.q) {
        const blob = [it.id, it.proposal_uid, it.title, it.reason_code, it.detail, it.problem,
          it.solution, it.reusable_experience, it.model, JSON.stringify(it.scope || {})].join(" ").toLowerCase();
        if (blob.indexOf(f.q.toLowerCase()) < 0) return false;
      }
      return true;
    });

    const sel = visible.find(function (x) { return x.id === s.selectedIntId; }) || visible[0] || null;
    if (sel) s.selectedIntId = sel.id;

    const totalNonStage4 = Object.keys(layerCounts).filter(function (k) { return k !== "Stage4"; }).reduce(function (a, k) { return a + (layerCounts[k] || 0); }, 0);
    const maxNonStage4 = Math.max(1, totalNonStage4 || allItems.length);
    const catBadge = E.catBadge || function (cat) { return `<span class="badge">${esc(cat)}</span>`; };

    return `
      ${E.renderExpSubtabs("interceptions")}

      <section class="panel funnel-panel" style="padding:12px 15px;gap:10px">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
          <strong style="font-size:13.5px">拦截漏斗</strong>
          <div style="display:flex;gap:8px;align-items:center">
            <span class="badge">拦截 ${totalNonStage4 || allItems.length} 条</span>
            <span class="badge badge-ok">已救回 ${funnel.rescued_total || 0} 条</span>
          </div>
        </div>
        <div class="funnel-pills">
          ${E.LAYER_META.map(function (lm) {
            const cnt = lm.key === "all" ? (totalNonStage4 || allItems.length) : (layerCounts[lm.key] != null ? layerCounts[lm.key] : 0);
            const pct = lm.key === "all" ? 100 : lm.key === "Stage4" ? (cnt ? 100 : 0) : Math.min(100, Math.round((cnt / maxNonStage4) * 100));
            return `<button type="button" class="funnel-pill ${f.layer === lm.key ? "active" : ""}" data-act="int-layer" data-val="${esc(lm.key)}" title="${esc(lm.desc)}">
              <span class="funnel-pill-top"><span>${esc(lm.label)}</span><strong>${cnt}</strong></span>
              <span class="funnel-pill-bar"><i style="width:${pct}%"></i></span>
            </button>`;
          }).join("")}
        </div>
        <div class="filter-bar">
          <select id="int-f-track" aria-label="轨道筛选" style="min-height:34px;height:34px;padding:4px 10px;font-size:13px">
            <option value="all" ${f.track === "all" ? "selected" : ""}>全部轨道</option>
            <option value="live" ${f.track === "live" ? "selected" : ""}>新会话实时</option>
            <option value="backfill" ${f.track === "backfill" ? "selected" : ""}>旧聊天回填</option>
          </select>
          <select id="int-f-cat" aria-label="分类筛选" style="min-height:34px;height:34px;padding:4px 10px;font-size:13px">
            <option value="all" ${f.category === "all" ? "selected" : ""}>全部分类</option>
            <option value="系统环境经验" ${f.category === "系统环境经验" ? "selected" : ""}>系统环境经验</option>
            <option value="业务经验" ${f.category === "业务经验" ? "selected" : ""}>业务经验</option>
            <option value="前端经验" ${f.category === "前端经验" ? "selected" : ""}>前端经验</option>
            <option value="数据经验" ${f.category === "数据经验" ? "selected" : ""}>数据经验</option>
          </select>
          <input type="search" id="int-f-q" autocomplete="off" value="${esc(f.q)}" placeholder="搜索被拦截问题或原因…" style="flex:1;min-width:200px;min-height:34px;height:34px;padding:4px 10px;font-size:13px" />
          <span class="badge">${visible.length} 条</span>
        </div>
      </section>

      <div class="split-workspace">
        <div class="list-panel">
          <div class="list-head"><strong>拦截明细 (${visible.length})</strong></div>
          <div id="split-list-scroll" class="list-scroll">
            ${visible.length === 0 ? `<div style="padding:28px" class="muted">当前过滤条件下暂无拦截记录。</div>` : visible.map(function (it) {
              const cls = it.rescued_note_id ? "badge-ok" : (it.layer === "L1" || it.layer === "L3" ? "badge-brand" : "badge-danger");
              return `<button type="button" class="list-entry ${sel && sel.id === it.id ? "active" : ""}" data-act="select-int" data-id="${esc(it.id)}">
                <div class="list-entry-meta">
                  <span style="display:flex;gap:5px;align-items:center">
                    <span class="badge ${cls}">${esc(it.layer)}</span>
                    ${it.category ? catBadge(it.category) : ""}
                  </span>
                  <span>${esc(it.track === "backfill" ? "回填" : "实时")} · ${esc(it.created_at || "")}</span>
                </div>
                <div class="list-entry-title">${esc(it.title)}</div>
              </button>`;
            }).join("")}
          </div>
        </div>

        <section id="split-detail-panel" class="detail-panel" aria-label="拦截原因与救回工作台">
          ${!sel ? `<p class="muted">请从左侧队列选择一条未写入记录查看拦截原因。</p>` : `
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;padding-bottom:12px;border-bottom:1px solid var(--line)">
              <div class="tag-row">
                <span class="badge ${sel.rescued_note_id ? "badge-ok" : "badge-danger"}">${esc(sel.layer)} 拦截</span>
                <span class="badge mono">${esc(sel.reason_code)}</span>
                ${sel.category ? catBadge(sel.category) : ""}
                ${sel.rescued_note_id ? `<span class="badge badge-ok">已人工救回</span>` : ""}
              </div>
              ${w && sel.rescuable && !sel.rescued_note_id ? `<button type="button" class="btn btn-primary btn-sm" data-act="rescue-open" data-id="${esc(sel.id)}">人工救回入库</button>` : ""}
            </div>

            <div class="prose-section">
              <h3>核心问题</h3>
              <h2 class="prose-lead">${esc(sel.problem || sel.title)}</h2>
              ${sel.layer === "L2a" || sel.layer === "L2b" ? "" : `<p class="secondary" style="margin:6px 0 0">${esc(sel.detail)}</p>`}
            </div>

            ${renderL2LayerDiagnostic(sel)}

            ${sel.reusable_experience ? `
              <div class="callout-box">
                <div style="font-size:12px;font-weight:700;color:var(--brand);margin-bottom:4px">候选可复用原则</div>
                <div>${esc(sel.reusable_experience)}</div>
              </div>` : ""}

            <div class="l3-bar">
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                ${sel.evidence && sel.evidence.length ? `<button type="button" class="btn btn-sm" data-act="open-int-evidence" data-id="${esc(sel.id)}">查看原始对话片段</button>` : ""}
                <button type="button" class="btn btn-sm" data-act="open-int-l3" data-id="${esc(sel.id)}">门禁步进链与明细 (L3)</button>
              </div>
            </div>
          `}
        </section>
      </div>`;
  };
})(typeof window !== "undefined" ? window : globalThis);
