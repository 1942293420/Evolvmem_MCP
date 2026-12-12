/* Owner effect measurements and admission controls in the live console. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  const tracks = {live:'新会话', backfill:'历史回填'};
  const format = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2});
  const count = value => value == null ? '未记录' : format.format(value);
  const time = value => esc(E.formatHistoryTime(value));

  const percentage = n => n == null ? '暂无投递' : n > 0 && n < 0.01 ? '&lt;0.01%' :
    n < 100 && n > 99.99 ? '&gt;99.99%' : count(n) + '%';
  const bounded = n => Math.min(100, Math.max(0, n));

  function cell(sample, metric) {
    const measured = Number.isFinite(sample.value);
    const rate = measured && metric.unit === '%';
    const result = !measured ? (sample.status === 'unrecorded' ? '未记录' : '样本不足')
      : rate ? percentage(sample.value) :
        (sample.value > 0 && sample.value < 0.01 ? '&lt;0.01' : count(sample.value)) + ' ' + esc(metric.unit);
    const details = [];
    const fraction = count(sample.numerator) + ' / ' + count(sample.denominator);
    if (sample.denominator > 0 && sample.numerator != null) {
      details.push(metric.key === 'tokens_per_entry'
        ? count(sample.numerator) + ' token / ' + count(sample.denominator) + ' 条' : fraction);
    }
    if (metric.key.startsWith('repeat_') && sample.denominator && !sample.numerator)
      details.push('尚未观察到重复');
    if (sample.observed != null && sample.denominator != null) {
      const other = count(sample.observed - sample.denominator);
      if (metric.key === 'injection_use') details.push('采用未知 ' + other + ' 次');
      if (metric.key === 'model_pass') details.push('其他状态 ' + other + ' 条');
    }
    if (metric.key === 'tokens_per_entry') {
      if (sample.observed != null) details.push('已登记 ' + count(sample.observed) + ' 次调用');
      if (sample.unattributed_calls_possible) details.push('有调用归属待核');
      if (sample.missing_usage_calls) details.push(count(sample.missing_usage_calls) + ' 次缺少用量回执');
    }
    const bar = rate ? '<span class="metric-bar" aria-hidden="true"><i style="width:' +
      bounded(sample.value) + '%"></i></span>' : '';
    return '<td><div class="metric-value' + (measured ? '' : ' metric-gap') + '"><strong>' + result +
      '</strong>' + bar + '</div>' + (details.length ? '<small>' + esc(details.join(' · ')) + '</small>' : '') + '</td>';
  }

  function reworkPanel(data) {
    const w = data.rework_windows;
    if (!w?.repeat_correction || !w?.repeat_pitfall) return '';
    const sample = value => {
      if (!value?.denominator || value.value == null) return '<span class="metric-gap">样本不足</span>';
      return '<strong>' + percentage(value.value) + '</strong><small>' +
        count(value.numerator) + ' / ' + count(value.denominator) + '</small>';
    };
    const row = (label, item) => '<tr><th scope="row">' + label + '</th><td>' +
      sample(item.previous) + '</td><td>' + sample(item.recent) + '</td></tr>';
    const period = count(w.days_per_period);
    return '<section class="rework-comparison" aria-label="返工观察">' +
      '<div class="effect-title"><h3>返工观察</h3><span>仅统计新会话</span></div>' +
      '<table aria-label="重复纠正和报错对比"><thead><tr><th scope="col">信号</th>' +
      '<th scope="col">前 ' + period + ' 天</th><th scope="col">近 ' + period + ' 天</th></tr></thead>' +
      '<tbody>' + row('重复纠正',w.repeat_correction) + row('重复报错',w.repeat_pitfall) + '</tbody></table>' +
      '<details><summary>重复次数与分期规则</summary><p>两期分界为北京时间 ' + time(w.split_at) +
      '。同一项目、同一规则或报错在一个会话内只计一次。分子是此前会话已有记录的次数，分母是本期观察总数。' +
      '没有记录时无法判断，比例变化也可能来自任务变化。</p></details></section>';
  }

  function observations(data) {
    const health = data.observation_health || {};
    const rows = [['pitfall','报错'],['correction','用户纠正']].map(([k, name]) => {
      const v = health[k];
      if (!v) return '';
      return '<div><dt>' + name + '</dt><dd><strong>' + count(v.recent_sessions) +
        '</strong> 个会话</dd><dd class="signal-time">' +
        (v.last_seen ? '最近 ' + time(v.last_seen) : '暂无实时记录') +
        (v.archive_last_seen ? '<span>最近归档 ' + time(v.archive_last_seen) + '</span>' : '') + '</dd></div>';
    }).join('');
    if (!rows) return '';
    return '<section class="effect-signals" aria-label="近 7 天实时观测"><h3>近 7 天实时观测</h3>' +
      '<dl>' + rows + '</dl><p>零次观测也可能来自采集缺口，无法据此判断问题已减少。</p></section>';
  }

  function evidencePanel(data) {
    const s = data.delivery_evidence?.total;
    if (!s) return '';
    const ring = Number.isFinite(s.coverage_pct)
      ? '<svg class="effect-ring" viewBox="0 0 64 64" aria-hidden="true" fill="none" stroke-width="6">' +
        '<circle cx="32" cy="32" r="28" stroke="var(--line)"/><circle cx="32" cy="32" r="28" pathLength="100" ' +
        'transform="rotate(-90 32 32)" stroke="currentColor" stroke-dasharray="' + bounded(s.coverage_pct) + ' 100"/></svg>'
      : '';
    const stat = (name, value, hint, graphic='') => '<div><dt>' + name + '</dt><dd>' + value +
      '</dd><dd class="stat-detail">' + hint + '</dd>' + graphic + '</div>';
    return '<dl class="effect-summary">' +
      stat('证据覆盖率',percentage(s.coverage_pct),s.delivered ? count(s.assessable) + ' / ' + count(s.delivered) +
        ' 次投递可核实' : '按全部投递统计',ring) +
      stat('采用情况未知',count(s.unknown),'含缺少原文证据的反馈') +
      stat('仅匹配操作特征',count(s.signature_only),'共 ' + count(s.adopted) + ' 次采用，含操作匹配') +
      stat('用户确认有效',count(s.user_confirmed),'执行成功 ' + count(s.succeeded) + ' 次，失败 ' + count(s.failed) + ' 次') +
      '</dl><p class="effect-note">按投递次数统计。操作匹配和退出码只能说明执行情况，任务是否解决仍需业务验收。助手自报单列。</p>';
  }

  function evidenceDetails(data) {
    const evidence = data.delivery_evidence;
    if (!evidence?.total) return '';
    const s = evidence.total;
    const row = ([name, v]) => '<tr><th scope="row">' + esc(name) + '</th><td>' + count(v.delivered) +
      '</td><td>' + count(v.assessable) + ' · ' + percentage(v.coverage_pct) + '</td><td>' + count(v.unknown) +
      '</td><td>' + count(v.adopted) + ' / ' + count(v.not_used) + '</td><td>' + count(v.succeeded) + ' / ' +
      count(v.failed) + ' / ' + count(v.outcome_unknown) + '</td><td>' + count(v.agent_reports) +
      ' / ' + count(v.inapplicable) + '</td></tr>';
    const byTrack = Object.entries(evidence.tracks || {}).map(([key, value]) =>
      [tracks[key] || '手动及未归轨',value]);
    return '<details class="effect-breakdown"><summary>按来源与客户端查看证据</summary><p>仅匹配动作与退出码 ' +
      count(s.signature_only) + ' 次 · 用户原话确认有效 ' + count(s.user_confirmed) +
      ' 次 · 本人手动评价 ' + count(s.owner_verdicts) + ' 次 · 自报与核实结果冲突 ' +
      count(s.report_disagreements) + ' 次</p><div class="table-wrap"><table>' +
      '<thead><tr><th>来源</th><th>投递</th><th>可核实 · 覆盖率</th><th>未知</th><th>采用 / 未采用</th>' +
      '<th>执行成功 / 失败 / 未知</th><th>自报 / 不适用</th></tr></thead><tbody>' + byTrack.map(row).join('') +
      '<tr><th colspan="7" scope="rowgroup">同一批投递按客户端拆分</th></tr>' +
      Object.entries(evidence.clients || {}).sort((a,b) => b[1].delivered-a[1].delivered).map(row).join('') +
      '</tbody></table></div></details>';
  }

  function control(data) {
    if (!data) return '';
    const pending = E.state.gateControlPending ? ' disabled' : '';
    const button = data.force_review
      ? '<button type="button" class="btn" data-act="resume-gate-evaluation"' + pending + '>恢复按规则评估</button>'
      : '<button type="button" class="btn" data-act="force-gate-review"' + pending + '>全部转人工审核</button>';
    return '<section class="panel effect-control" aria-label="自动入库总开关"><div class="panel-head"><h2>自动入库总开关</h2>' +
      button + '</div><p><strong>' + (data.force_review ? '已强制人工审核' : '按现有门禁规则处理') +
      '</strong> · 适用于本人库的新会话、历史回填和全部经验类别。</p>' +
      (data.force_review ? '<p>人工审阅继续开放。后台巡检继续累计样本，所有类别保持人工档。</p>' : '') +
      (data.changed_at ? '<p class="muted">最近更改于 ' + time(data.changed_at) + '（北京时间）</p>' : '') + '</section>';
  }

  function render() {
    const s = E.state;
    const le = s.liveEvolution;
    const isOwn = !!s.ownerId && s.libraryCtx === s.ownerId && le?.is_owner !== false;
    const canInspect = isOwn || (!!le && le.owner_id === s.libraryCtx && le.can_inspect_owner_ops === true);
    if (!canInspect) {
      return '<section class="panel"><h2>真实效果面板</h2><p>仅库本人或获授权管理员可以查看效果与自动入库状态。</p></section>';
    }
    const data = le?.effects;
    if (!data) return '<section class="panel" role="status"><h2>真实效果面板</h2><p>尚未取得 PostgreSQL 指标。</p>' +
      '<button type="button" class="btn btn-sm" data-act="reload-habits">重新读取</button></section>';
    const rows = data.metrics.map(m => '<tr><th scope="row">' + esc(m.label) + '</th>' + cell(m.live,m) + cell(m.backfill,m) + '</tr>').join('');
    const definitions = data.metrics.map(m => '<li><b>' + esc(m.label) + '</b> · ' + esc(m.numerator_label) + ' ÷ ' +
      esc(m.denominator_label) + '。' + esc(m.basis) + ' 来源 <code>' + esc(m.source) + '</code></li>').join('');
    const models = data.models.length ? '<div class="table-wrap"><table><thead><tr><th>来源</th><th>客户端 / 模型</th><th>通过率</th></tr></thead><tbody>' +
      data.models.map(m => '<tr><td>' + esc(tracks[m.track]) + '</td><td>' + esc(m.client) + ' / ' + esc(m.model) +
        '</td>' + cell(m,{unit:'%',key:'model_pass'}) + '</tr>').join('') + '</tbody></table></div>' : '<p>样本不足，窗口内没有署名模型的候选。</p>';
    const coverage = data.pitfall_backfill_coverage;
    const history = coverage ? '<p class="muted">归档报错采集范围（含补采） · 已检查 ' + count(coverage.checked) +
      '，部分检查 ' + count(coverage.partial) + '，原生证据不足或格式未接入 ' + count(coverage.unavailable) +
      '，此前已完成回填但未检查 ' + count(coverage.unscanned) + '。有 ' + count(coverage.missing_time) +
      ' 个来源内报错缺少带时区时间。仅统计已核实的 Codex、Claude 和 Antigravity 原生失败。归档补采单列，不计入实时提醒。</p>' : '';
    const context = observations(data) + reworkPanel(data);
    const compare = '<section class="effect-comparison" aria-label="新会话与历史回填对比">' +
      '<div class="effect-title"><h3>来源对比</h3><span>采用率仅统计可核实的投递</span></div>' +
      '<table><thead><tr><th scope="col">指标</th><th scope="col">新会话</th><th scope="col">历史回填</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></section>';
    return '<section class="panel effect-dashboard" aria-label="真实效果面板">' +
      '<div class="panel-head"><h2>真实效果面板</h2><span class="effect-window">最近 ' +
      esc(data.window.days) + ' 天 · 北京时间 <time>' + time(data.window.start) + '</time> 至 <time>' + time(data.window.end) + '</time>，含起点</span></div>' +
      evidencePanel(data) + '<div class="effect-layout">' + compare +
      (context ? '<div class="effect-context">' + context + '</div>' : '') + '</div>' +
      '<div class="effect-details">' + evidenceDetails(data) +
      '<details><summary>按客户端与模型查看通过率</summary>' + models + '</details>' +
      '<details><summary>查看各指标的分子、分母与来源</summary><ul>' + definitions + '</ul></details>' +
      '<details><summary>投递归属、成本与归档采集范围</summary><p>已有交付回执、经验来源未归轨的注入共 ' +
      count(data.untracked_injections) + ' 次。' +
      (data.meter_start ? '成本统计起于 ' + time(data.meter_start) + '（北京时间）。' : '成本归属计量起点未记录。') +
      '货币费用未记录。</p>' + history + '</details></div></section>' +
      (isOwn && E.canWrite()
        ? control(data.gate_control)
        : (data.gate_control ? '<section class="panel"><div class="panel-head"><h2>自动入库总开关</h2><span class="badge">' + (data.gate_control.force_review ? '已强制人工审核（只读）' : '按门禁规则处理（只读）') + '</span></div><p class="muted" style="margin:0">仅库本人可切换自动入库总开关。</p></section>' : ''));
  }

  E.effectMetrics = {render};
})(typeof window !== 'undefined' ? window : globalThis);
