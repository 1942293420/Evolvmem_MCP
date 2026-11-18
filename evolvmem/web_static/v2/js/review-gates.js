/* Shared explanation of a proposal's automatic recommendation and review trail. */
(function (root) {
  const E = root.EvolvMemV2;
  const esc = E.esc;
  const stages = {
    Moments: ["筛选会话片段", "从原始对话里挑出可能包含可复用做法的片段。"],
    Extract: ["提炼候选经验", "把片段整理成问题、解决办法和可复用规则，并附上原文证据。"],
    Quota: ["检查提议资格和额度", "按来源模型的信誉和本次会话的额度，决定能否提交候选。"],
    L0: ["基础规则检查", "检查格式、敏感信息和原文证据。若解法和规则都只是派活或完成回执，会建议跳过；有具体做法的继续核验。"],
    L1: ["查找重复经验", "在同类经验里查找相似内容。确认重复时，将证据合并到已有经验。"],
    L2a: ["快速模型盲测", "只给模型看问题和适用范围，再把它的回答与候选解法对照。"],
    L2b: ["更强模型复核", "需要进一步判断时，换更强的模型独立作答，复核候选经验带来的新信息。"],
    L3: ["核对与已有经验的关系", "检查候选是重复、补充、冲突还是新经验，决定合并或进入后续处理。"],
    L4: ["人工审阅", "由审阅人核对原文，决定采纳、修改后采纳或驳回。"],
    Writer: ["执行写入", "按获准的操作新增、更新或退役经验。"]
  };
  const fields = {problem: "问题与触发场景", solution: "解决办法", reusable_experience: "可复用经验准则"};
  function reasonName(code) {
    const known = (E.REJECT_REASONS || []).find(entry => entry[0] === code);
    return known ? known[1] : String(code || "");
  }
  function lastStep(chain, predicate) {
    return (Array.isArray(chain) ? chain : []).reduce((last, step) => step && predicate(step) ? step : last, null);
  }
  function automaticStep(p) {
    if (!p.gateVerdict) return null;
    const reviewedAt = Date.parse(p.review && p.review.created_at);
    return lastStep(p.gateChain, step =>
      step.layer !== "L4" && step.layer !== "Writer" && step.verdict === p.gateVerdict &&
      (p.gateReason === undefined || (step.reason_code || "") === (p.gateReason || "")) &&
      (p.confidence == null || (step.confidence != null && Number(step.confidence) === Number(p.confidence))) &&
      !(Date.parse(step.created_at) > reviewedAt));
  }
  function oldTaskLog(step) {
    return step && step.layer === "L0" && step.judge_model === "rule-l0" && step.verdict === "reject" &&
      step.reason_code === "task_log" && step.meta?.task_log_basis !== "outcomes";
  }
  function triggerText(step) {
    if (!oldTaskLog(step)) return "";
    const meta = step.meta || {}, trigger = meta.task_log_trigger;
    const cause = trigger && Object.hasOwn(fields, trigger.field) && trigger.prefix
      ? "当时「" + fields[trigger.field] + "」以「" + trigger.prefix + "」开头，旧规则据此把整条当成了任务记录。"
      : "当时的规则按开头措辞识别任务记录。";
    if (meta.current_task_log_check === "continue") return cause + " 按现在的任务日志规则，这条可继续核验。";
    if (meta.current_task_log_check === "task_log") return cause + " 按现在的规则，解法和可复用规则也都只交代了本次任务。";
    return cause;
  }
  function scoreText(step, value) {
    if (value == null || value === "" || !Number.isFinite(Number(value)) || value < 0 || value > 1) return "";
    if (step && step.layer === "L0" && step.judge_model === "rule-l0" && Number(value) === 1) {
      return "L0 固定规则把通过和拒绝都记为 1.0（旧版显示 100%）。它只记录规则结果，经验内容是否正确需要另行核对。";
    }
    const score = Math.round(value * 100) + "%";
    if (step && step.layer === "L1") return "去重评分 " + score + "，依据候选与已有经验的相似程度计算。";
    if (step && (step.layer === "L2a" || step.layer === "L2b")) return "本轮盲测评分 " + score + "，衡量模型独立作答与候选解法的匹配判断。";
    return "此项判断的记录分值为 " + Number(value) + "。";
  }
  function outcome(p) {
    if (p.status === "rejected") return "人工已驳回" + (p.rejectReason ? " · " + reasonName(p.rejectReason) : "");
    if (p.status !== "approved") return "待人工审阅";
    const verb = p.review && p.review.user_verdict;
    const action = p.op === "retire" ? "经验已退役" : p.op === "update" ? "经验已更新" : "已入库";
    return (verb === "edit_accept" ? "人工修改后采纳" : verb === "rescue" ? "人工救回" : "人工已采纳") + " · " + action;
  }
  function recommendation(p, blind, link) {
    const button = link ? '<button type="button" class="btn btn-sm" data-act="open-prop-meta" data-uid="' + esc(p.uid) + '">查看各环节</button>' : "";
    const step = blind ? null : automaticStep(p);
    let title = "尚无系统建议", detail = "", score = "", tone = "";
    if (blind) {
      title = "盲审中";
      detail = "提交人工决定后，可查看系统建议和命中依据。";
    } else if (p.gateVerdict) {
      title = ({pass: "建议采纳", reject: "建议不入库", merge: "建议合并到已有经验"})[p.gateVerdict] || String(p.gateVerdict);
      if (oldTaskLog(step)) title = "旧规则曾建议不入库";
      tone = p.gateVerdict === "reject" ? " caution" : "";
      const reason = reasonName(p.gateReason || (step && step.reason_code));
      detail = triggerText(step) || (step && step.detail) || (reason ? "记录的原因是「" + reason + "」。" : "这条建议未记录具体原因。");
      score = scoreText(step, p.confidence);
    }
    const stage = step && stages[step.layer] ? step.layer + " · " + stages[step.layer][0] : "";
    return '<section class="gate-recommendation' + tone + '" aria-label="系统建议"><div class="gate-summary-head"><div><span class="gate-kicker">系统建议</span><strong>' +
      esc(title) + '</strong>' + (stage ? '<span class="gate-source">' + esc(stage) + '</span>' : '') + '</div>' + button + '</div>' +
      (detail ? '<p>' + esc(detail) + '</p>' : '') + (score ? '<p class="gate-footnote">' + esc(score) + '</p>' : '') + '</section>';
  }
  function stepState(step, layer) {
    const v = step.verdict;
    if (["pass", "accept", "write", "rescued"].includes(v)) return ["pass", layer === "L4" ? "人工通过" : layer === "Writer" ? "已写入" : "通过"];
    if (v === "reject") return ["fail", layer === "L4" ? "人工驳回" : oldTaskLog(step) ? "旧规则曾建议不入库" : "建议不入库"];
    if (v === "merge") return ["warn", "合并已有经验"];
    const labels = {downgrade:"降级处理", trial:"进入试用", shadow:"影子评估", warn:"提醒", escalate:"转交复核", escalate_l2b:"转交复核"};
    return Object.hasOwn(labels, v) ? ["warn", labels[v]] : ["skip", v || "结果未记录"];
  }
  function renderStages(chain, options = {}) {
    const steps = Array.isArray(chain) ? chain : [];
    const rows = Object.entries(stages).map(([code, [title, purpose]]) => {
      const step = !options.blind && lastStep(steps, item => item.layer === code);
      let state = ["skip", options.blind ? "盲审中" : "未记录"], detail = "", tech = "";
      if (step) {
        state = stepState(step, code);
        detail = triggerText(step) || step.detail || "";
        if (code === "L4" && options.proposal && options.proposal.review) detail = outcome(options.proposal);
        tech = [step.reason_code, step.judge_model, step.latency_ms != null ? step.latency_ms + " ms" : ""].filter(Boolean).join(" · ");
      } else if (!options.blind) {
        if (code === "L4" && options.proposal && options.proposal.review) {
          const verdict = options.proposal.review.user_verdict;
          if (["accept", "edit_accept", "rescue", "reject"].includes(verdict)) {
            state = verdict === "reject" ? ["fail", "人工驳回"] : ["pass", "人工通过"];
            detail = "依据人工审阅记录。";
          }
        } else if (code === "Writer" && options.rescued) state = ["pass", "已救回入库"];
        else if (code === "Writer" && options.proposal && options.proposal.status === "approved") detail = "实际处理结果见上方人工审阅记录，此环节缺少单独的写入日志。";
        else if (code === options.interceptedAt) { state = ["warn", "有拦截记录"]; detail = "来源为拦截台账。"; }
      }
      const prediction = step && (code === "L2a" || code === "L2b") && step.meta && step.meta.model_prediction;
      const badge = {pass:" badge-ok", fail:" badge-danger", warn:" badge-warn"}[state[0]] || "";
      return '<li class="gate-step ' + state[0] + '" data-gate="' + code + '"><div class="gate-row-head"><strong>' + esc(title) +
        ' <small>' + code + '</small></strong><span class="badge' + badge + '">' + esc(state[1]) + '</span></div><p class="gate-purpose">' + esc(purpose) + '</p>' +
        (detail ? '<p class="gate-result">' + esc(detail) + '</p>' : '') + (prediction ? '<p class="gate-result">模型独立作答：' + esc(prediction) + '</p>' : '') +
        (tech ? '<small class="gate-technical mono">' + esc(tech) + '</small>' : '') + '</li>';
    });
    return '<section class="gate-stages"><h3>各环节的用途与结果</h3><p class="gate-legend">' +
      (options.blind ? '盲审期间可查看环节用途，提交人工决定后揭晓本条结果。' : '“未记录”表示这条提议没有该环节的单独记录。') +
      '</p><ol class="gate-stepper">' + rows.join("") + '</ol></section>';
  }
  function guidance(p) {
    if (!p.guidance) return '<p class="muted">正在读取相关审核记录…</p>';
    if (!p.guidance.length) return '<p class="muted">本条没有可引用的相似审核理由。</p>';
    return '<section class="panel" aria-label="相似候选的审核依据"><h3>参考你以前的审核</h3>' + p.guidance.map(r => {
      const why = [r.reason && reasonName(r.reason), r.note].filter(Boolean).join(' · ') || '当时没有填写';
      const decision = {accept:'通过',edit_accept:'修改后通过',reject:'驳回',rescue:'救回'}[r.verdict] || '已处理';
      const edits = Object.entries(r.changed || {}).map(([k,v]) => '<p>' + esc(fields[k] || k) + '从「' + esc(v.before) + '」改为「' + esc(v.after) + '」。</p>').join('');
      return '<article><p><strong>' + esc(r.check) + '</strong></p><p>上次' + esc(decision) + ' · ' + esc(why) + '</p>' +
        '<details><summary>查看上次审核的原文 · ' + esc(r.problem) + '</summary><p>问题 · ' + esc(r.problem) +
        '</p><p>做法 · ' + esc(r.solution) + '</p><p>经验 · ' + esc(r.reusable_experience) + '</p>' + edits +
        '<small>' + esc(E.formatHistoryTime(r.reviewed_at)) + ' · ' + esc(r.review_id) + '</small></details></article>';
    }).join('') + '</section>';
  }
  E.reviewGates = {recommendation, renderStages, outcome, lastStep, reasonName, guidance};
})(typeof window !== "undefined" ? window : globalThis);
