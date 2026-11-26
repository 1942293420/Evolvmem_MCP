/* Owner effect measurements and admission controls in the live console. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  const tracks = {live:'新会话', backfill:'历史回填'};
  const format = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2});
  const count = value => value == null ? '未记录' : format.format(value);
  const time = value => esc(E.formatHistoryTime(value));

  function cell(sample, metric) {
    let formatted = count(sample.value);
    if (sample.value > 0 && sample.value < 0.01) formatted = '<0.01';
    if (metric.unit === '%' && sample.value < 100 && sample.value > 99.99) formatted = '>99.99';
    const result = sample.value == null ? (sample.status === 'unrecorded' ? '未记录' : '样本不足')
      : esc(formatted) + (metric.unit === '%' ? '%' : ' ' + esc(metric.unit));
    let details = count(sample.numerator) + ' / ' + count(sample.denominator);
    if (metric.key === 'injection_use') details += ' · 采用未知 ' + count(sample.observed - sample.denominator) + ' 次';
    if (metric.key === 'model_pass') details += ' · 其他状态 ' + count(sample.observed - sample.denominator) + ' 条';
    if (metric.key === 'tokens_per_entry') details += ' · 已登记 ' + count(sample.observed) + ' 次调用' +
      (sample.unattributed_calls_possible ? '，有调用归属待核' : '') +
      (sample.missing_usage_calls ? '，' + count(sample.missing_usage_calls) + ' 次缺少用量回执' : '');
    return '<td><b>' + result + '</b><br><small>' + esc(details) + '</small></td>';
  }

  function control(data) {
    if (!data) return '';
    const pending = E.state.gateControlPending ? ' disabled' : '';
    const button = data.force_review
      ? '<button type="button" class="btn" data-act="resume-gate-evaluation"' + pending + '>恢复按规则评估</button>'
      : '<button type="button" class="btn" data-act="force-gate-review"' + pending + '>全部转人工审核</button>';
    return '<section class="panel" aria-label="自动入库总开关"><div class="panel-head"><h2>自动入库总开关</h2>' +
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
    const history = coverage ? '<p class="muted">历史踩坑采集范围（累计回填来源） · 已检查 ' + count(coverage.checked) +
      '，部分检查 ' + count(coverage.partial) + '，原生证据不足或格式未接入 ' + count(coverage.unavailable) +
      '，此前已完成回填但未检查 ' + count(coverage.unscanned) + '。有 ' + count(coverage.missing_time) +
      ' 个来源内报错缺少带时区时间。当前限于实际执行回填的会话，只识别 Codex 原生命令退出码和 Claude 原生工具失败标记可核实的强签名。</p>' : '';
    return '<section class="panel" aria-label="真实效果面板"><div class="panel-head"><h2>真实效果面板</h2></div><p>最近 ' +
      esc(data.window.days) + ' 天 · 北京时间 ' + time(data.window.start) + ' 至 ' + time(data.window.end) + '，含起点。</p>' +
      '<div class="table-wrap"><table><thead><tr><th>指标</th><th>新会话</th><th>历史回填</th></tr></thead><tbody>' + rows + '</tbody></table></div>' +
      '<p class="muted">已有交付回执、经验来源未归轨的注入共 ' + esc(count(data.untracked_injections)) + ' 次。' +
      (data.meter_start ? '成本统计起于 ' + time(data.meter_start) + '（北京时间）。' : '成本归属计量起点未记录。') +
      '货币费用未记录。</p>' + history + '<details><summary>查看各指标的分子、分母与来源</summary><ul>' +
      definitions + '</ul></details><details><summary>按客户端与模型查看通过率</summary>' + models + '</details></section>' +
      (isOwn && E.canWrite()
        ? control(data.gate_control)
        : (data.gate_control ? '<section class="panel"><div class="panel-head"><h2>自动入库总开关</h2><span class="badge">' + (data.gate_control.force_review ? '已强制人工审核（只读）' : '按门禁规则处理（只读）') + '</span></div><p class="muted" style="margin:0">仅库本人可切换自动入库总开关。</p></section>' : ''));
  }

  E.effectMetrics = {render};
})(typeof window !== 'undefined' ? window : globalThis);
