/* Production views use API facts; file previews retain explicitly labelled demo views. */
(function (root) {
  const E = root.EvolvMemV2, esc = E.esc;
  const preview = { overview: E.views.overview, evolution: E.views.evolution, skills: E.views.skills, control: E.views.control };
  function head(title, detail) { return '<div class="page-head"><div><h1>' + esc(title) + '</h1><p>' + esc(detail) + '</p></div></div>'; }
  function value(v, unit) { return v == null ? '待加载' : esc(v) + (unit || ''); }
  function kpi(title, v, detail, isLibraryName) { return '<div class="kpi-card"><div class="kpi-label">' + esc(title) + '</div><div class="kpi-value' + (isLibraryName ? ' overview-library-value' : '') + '">' + v + '</div><div class="kpi-sub">' + esc(detail) + '</div></div>'; }

  function personalHabits(data, own) {
    if (!data) return '<section class="panel" role="status"><p>个人习惯数据尚未读到。</p><button class="btn" data-act="reload-habits">重新读取</button></section>';
    function evidenceList(items) {
      return (items || []).map(e => '<li><q>' + esc(e.quote) + '</q><br><small>会话 ' +
        esc(e.session_id) + ' · ' + esc(e.source) + ' 第 ' + esc(e.event) + ' 条</small></li>').join('');
    }
    function candidate(item, pending) {
      const examples = evidenceList(item.evidence);
      const field = 'habit-reason-' + esc(item.uid);
      const disabled = E.state.habitDecisionUid ? ' disabled' : '';
      return '<article class="habit-item"><h3>' + esc(item.rule) + '</h3><p>项目 ' + esc(item.project) +
        ' · ' + esc(item.count) + ' 个不同会话</p><details><summary>查看用户纠正的原话</summary><ol>' + examples +
        '</ol></details>' + (pending ? '<label for="' + field + '">审核理由（选填）</label><input id="' + field + '" maxlength="1000">' +
        '<div class="history-actions"><button class="btn btn-primary" data-act="review-habit-accept" data-id="' + esc(item.uid) + '"' + disabled +
        '>确认并生效</button><button class="btn" data-act="review-habit-reject" data-id="' + esc(item.uid) + '"' + disabled + '>驳回候选</button></div>' :
        (item.note ? '<p>我的审核理由 · ' + esc(item.note) + '</p>' : '')) + '</article>';
    }
    let html = '';
    if (own) html += '<section class="panel"><div class="panel-head"><h2>待我确认</h2><button type="button" class="btn" data-act="create-explicit-habit">明确指定个人习惯</button></div>' +
      '<p>同一项目里，你在两个不同会话纠正了同一个做法，系统才会在这里提出候选。确认后生效。</p>' +
      (data.pending.length ? data.pending.map(h => candidate(h, true)).join('') : '<p class="muted">目前没有待确认的习惯。</p>') +
      '<p class="muted">仅在一个会话出现的做法有 ' + esc(data.single_rules) + ' 条。</p></section>';
    const origins = { explicit:'用户明确指定', confirmed_inference:'重复纠偏后由本人确认', historical:'历史习惯' };
    html += '<section class="panel"><h2>已生效的个人习惯</h2>' + (data.active.length ? data.active.map(h =>
      '<article class="habit-item"><h3>' + esc(h.rule) + '</h3><p>' + esc(origins[h.origin] || '历史习惯') + ' · ' +
      esc(h.project || '个人通用') + '</p><details><summary>查看经验原文</summary><p>问题 · ' + esc(h.problem) +
      '</p><p>做法 · ' + esc(h.solution) + '</p><p>可复用经验 · ' + esc(h.rule) + '</p></details>' +
      (own && h.evidence?.length ? '<details><summary>查看形成这条习惯的原话</summary><ol>' + evidenceList(h.evidence) + '</ol></details>' : '') + '</article>'
    ).join('') : '<p class="muted">目前没有已生效的个人习惯。</p>') + '</section>';
    if (own && data.rejected?.length) html += '<section class="panel"><details><summary>已驳回的候选（' +
      esc(data.rejected.length) + '）</summary>' + data.rejected.map(h => candidate(h, false)).join('') + '</details></section>';
    return html;
  }

  E.views.overview = function () {
    if (!E.isProduction()) return preview.overview();
    const s = E.state, m = s.liveMetrics || {};
    const total = m.pending_live == null || m.pending_backfill == null ? null : m.pending_live + m.pending_backfill;
    const flow = [
      ['原文采集与上传', '客户端上传会话原文', 'history'], ['原文归档与阅读', '选择文件夹、关键词和日期 → 分页阅读完整原文 → 核对来源', 'history'],
      ['候选提炼与门禁', '实时与历史回填分轨处理', 'pipelines'], ['人工审阅', '核对系统建议、命中原因和原文，决定是否采纳', 'review-inbox'],
      ['正式经验', '保留有效经验及来源', 'experiences'], ['按需检索', '供后续任务查询与使用', 'experiences']
    ];
    const library = (s.availableLibraries || []).find(function (item) { return item.id === s.libraryCtx; });
    return head('记忆与经验总览', '查看当前知识库的会话、经验与审阅进展。') +
      '<div class="kpi-grid overview-kpis">' + kpi('有效经验', value(m.active_notes, ' 条'), '当前有效经验总量') +
      kpi('待审阅候选', value(total, ' 条'), '新会话 ' + value(m.pending_live, ' 条') + ' · 历史回填 ' + value(m.pending_backfill, ' 条')) +
      kpi('当前知识库', esc(library && (library.display_name || library.id) || '待加载'), E.canWrite() ? '本人视角' : '授权只读视角', true) + '</div>' +
      '<div class="overview-actions" role="group" aria-label="常用入口">' +
      '<button type="button" class="btn btn-primary" data-act="goto-tab" data-route="history">浏览会话历史</button>' +
      '<button type="button" class="btn" data-act="goto-tab" data-route="experiences">查找经验</button>' +
      (E.canWrite() ? '<button type="button" class="btn" data-act="goto-tab" data-route="review-inbox">处理待审候选</button>' : '') + '</div>' +
      '<div class="overview-workspace"><section class="panel"><div class="panel-head"><div><h2>系统工作流程</h2><p>点击环节打开对应页面。</p></div></div>' +
      '<div class="overview-flow" aria-label="原文到经验的工作流程">' + flow.map(function (step, i) {
        return '<button type="button" class="stage-flow-row" data-act="goto-tab" data-route="' + step[2] + '"><span><b>' + (i + 1) + '. ' + step[0] + '</b><br><span class="muted">' + step[1] + '</span></span></button>';
      }).join('') + '</div></section>' +
      '<section class="panel"><div class="panel-head"><h2>最近经验变更</h2><button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">前往审阅箱</button></div>' +
      (s.changesStream.length ? '<div class="table-wrap"><table><thead><tr><th>时间</th><th>操作</th><th>来源</th></tr></thead><tbody>' + s.changesStream.map(function (x) {
        return '<tr><td>' + esc(x.ts) + '</td><td>' + esc(x.action) + '</td><td>' + esc(x.actor) + '</td></tr>';
      }).join('') + '</tbody></table></div>' : '<p class="muted">当前暂无变更记录。</p>') + '</section></div>' +
      '<details class="panel overview-help" aria-label="会话阅读与文件夹管理说明"><summary>会话阅读与文件夹管理</summary><p>可按文件夹、关键词与北京时间的最近记录日筛选。打开结果后读取完整会话，消息按真实角色展示，系统注入默认折叠。移入回收站会影响整个文件夹，确认页面显示完整影响数量。</p></details>' +
      (E.session ? '<details class="panel overview-help"><summary>登录与知识库访问</summary><p>通过飞书登录总控台，沿用内部账号绑定与权限，打开获授权的知识库。退出或权限失效后隐藏资料；同一用户重新登录后回到当前页面。</p></details>' : '');
  };

  const gateModes = { review: '人工审核', partial: '部分自动', auto: '自动处理' };
  const gateTracks = { live: '新会话', backfill: '历史回填' };
  function agreement(agreed, count) {
    return count ? agreed + '/' + count + '（' + (agreed / count * 100).toFixed(1).replace(/\.0$/, '') + '%）' : '暂无可比样本';
  }
  function categoryGates(data) {
    const start = '<section class="panel" aria-label="按类别自动晋升与回退"><h2>按类别自动晋升与回退</h2>';
    if (!data) return start + '<p>尚未取得校准记录。</p></section>';
    if (!data.enabled) return start + '<p>当前使用固定入库策略。</p></section>';
    const time = stamp => esc(E.formatHistoryTime(stamp));
    const reasons = { threshold_met: '人工样本与一致率达标', rolling_decline: '最近 20 条一致率跌破门槛', cumulative_decline: '累计样本或一致率低于门槛', owner_downgrade: '本人将自动入库转为人工审核' };
    const warning = data.events.find(e => e.to_mode === 'review');
    const levels = data.thresholds;
    const stamps = data.groups.map(g => g.evaluated_at).filter(Boolean).sort();
    return start + '<p>审阅箱每提交一次人工决定，就重新计算该组。后台每五分钟复核一次。</p>' +
      (data.sample_window_start ? '<p>本轮样本起于 ' + time(data.sample_window_start) + '（北京时间），每次恢复后按新增可比样本重新校准。</p>' : '') +
      (stamps.length ? '<p class="muted">最近评估于 ' + time(stamps[stamps.length - 1]) + '（北京时间）</p>' : '') +
      (warning ? '<div class="banner banner-warn" role="status">最近回退提醒 · ' + time(warning.created_at) + ' · ' +
        esc(gateTracks[warning.source_track]) + ' / ' + esc(warning.category) + ' 已退回人工审核。' +
        esc(reasons[warning.reason]) + '，当时最近 20 条一致 ' + agreement(warning.recent_agreed, Math.min(20, warning.evaluable)) + '。</div>' : '') +
      '<div class="table-wrap"><table><thead><tr><th>来源</th><th>经验类别</th><th>当前档位</th><th>人工已审</th><th>累计一致 / 可比</th><th>最近 20 条</th></tr></thead><tbody>' +
      data.groups.map(g => '<tr><td>' + esc(gateTracks[g.source_track]) + '</td><td>' + esc(g.category) + '</td><td><strong>' + esc(gateModes[g.mode]) +
        '</strong></td><td>' + (g.evaluated_at ? esc(g.reviewed) : '待首次评估') + '</td><td>' + agreement(g.agreed, g.evaluable) +
        '</td><td>' + agreement(g.recent_agreed, Math.min(20, g.evaluable)) + '</td></tr>').join('') + '</tbody></table></div>' +
      '<details><summary>档位与计算规则</summary><p>部分自动至少需要 ' + levels.partial[0] + ' 条可比人工样本，累计一致率达到 ' + levels.partial[1] +
        '%、最近 20 条达到 ' + levels.partial[2] + '%。自动处理至少需要 ' + levels.auto[0] + ' 条，对应门槛为 ' + levels.auto[1] +
        '% 和 ' + levels.auto[2] + '%。每次最多升一档，跌破当前门槛即退回人工审核。</p>' +
      '<p>部分自动可放行高置信的独立新经验或合并高度相似的重复证据。自动处理继续执行已有门禁。两个自动档均保留约十分之一的候选供人工抽查，置顶或高重要性的候选继续人工审阅。</p>' +
      '<p>只比较明确的系统建议与你的人工决定。仅打开候选、系统自行放行或缺少明确建议，都不增加可比样本。</p></details>' +
      (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="goto-tab" data-route="review-inbox">前往审阅箱</button>' : '') +
      '<h3>档位变更记录</h3>' + (data.events.length ? '<ul>' + data.events.map(e =>
        '<li>' + time(e.created_at) + ' · ' + esc(gateTracks[e.source_track]) + ' / ' + esc(e.category) + ' · ' +
        esc(gateModes[e.from_mode]) + ' → ' + esc(gateModes[e.to_mode]) + ' · ' + esc(reasons[e.reason]) + '</li>').join('') + '</ul>' :
        '<p class="muted">尚无档位变更记录。</p>') + '</section>';
  }

  function pitfallLog(data, own) {
    if (!own) return '<section class="panel"><h2>报错避坑记录</h2><p>工具调用记录仅本人可见。</p></section>';
    if (!Array.isArray(data)) return '<section class="panel" role="status"><h2>报错避坑记录</h2><p>尚未读取报错记录。</p><button class="btn" data-act="evo-subtab" data-sub="errsig">重新读取</button></section>';
    const help = '<section class="panel"><h2>报错避坑记录</h2><p>最近 30 次可识别的工具失败。相同报错和适用条件都匹配时，最多提醒一条。部分 Codex 版本不会上报 MCP 工具失败，这类调用可能缺少记录。</p>';
    if (!data.length) return help + '<p role="status">启用后还没有记录到可识别的工具失败。</p></section>';
    const kinds = { module: '缺少模块', code: '错误代码', mechanism: '错误原因', diagnostic: '诊断信息' };
    const states = { silent: '未发提醒', offered: '已匹配，等待交付回执', delivered: '已交付' };
    return help + E.pitfallBinding.render() + '<div class="table-wrap"><table><thead><tr><th>发生时间</th><th>项目与会话</th><th>报错类型与指纹</th><th>当时的提醒情况</th><th>经验关联</th></tr></thead><tbody>' +
      data.map(row => {
        const note = row.note_id ? '<br><button type="button" class="usage-note-link" data-act="open-delivery-note" data-id="' +
          esc(row.note_id) + '">' + esc(row.problem || '查看经验原文') + '</button>' : '';
        return '<tr><td>' + esc(E.pitfallBinding.time(row.time)) + '</td><td>' +
          esc(row.project || '项目未绑定') + '<br><small>' + esc(row.session) + '</small></td><td>' +
          esc(kinds[row.kind] || '其他') + (row.fingerprint ? '<br><code>' + esc(row.fingerprint) + '</code>' : '') +
          '</td><td>' + esc(states[row.state] || '交付待核实') + note + '</td><td>' + E.pitfallBinding.rowAction(row) + '</td></tr>';
      }).join('') + '</tbody></table></div></section>';
  }

  E.views.evolution = function () {
    if (!E.isProduction()) return preview.evolution();
    const s = E.state, tabs = [['metrics', '进化指标'], ['habits', '个人习惯'], ['handbook', '常驻手册'], ['errsig', '报错避坑']];
    let html = head('进化工坊', '查看经验的实际交付和采用情况。') +
      '<div class="subtabs">' + tabs.map(function (t) { return '<button type="button" class="subtab ' + (s.evoSubtab === t[0] ? 'active' : '') + '" data-act="evo-subtab" data-sub="' + t[0] + '">' + t[1] + '</button>'; }).join('') + '</div>';
    if (s.evoSubtab === 'habits') return html + personalHabits(s.liveEvolution?.personal_habits, E.canWrite() && s.libraryCtx === s.ownerId);
    if (s.evoSubtab === 'handbook') return html + E.handbook.render();
    if (s.evoSubtab === 'errsig') return html + pitfallLog(s.liveEvolution?.pitfall_events, E.canWrite() && s.libraryCtx === s.ownerId);
    return html + E.effectMetrics.render() + '<section class="panel"><h2>经验采用情况</h2><p>每次交付单独记录采用情况和效果。点击经验标题可查看原文。</p>' +
      '<button type="button" class="btn btn-sm" data-act="open-impressions-l3">查看曝光与采用记录</button></section>' + categoryGates(s.liveEvolution?.category_gates) +
      '<section class="panel"><h2>置信度与休眠</h2><p>后台每五分钟核对一次。同一条经验在同一用户的同一会话最多计一次可信效果。至少有三个会话可计分、稳定度低于 45% 时，系统暂停主动推荐。置顶经验保留主动推荐。</p>' +
      (E.canWrite() ? '<button type="button" class="btn btn-sm" data-act="view-dormant">查看休眠经验</button>' : '') + '</section>';
  };

  E.views.skills = function () {
    if (!E.isProduction()) return preview.skills();
    const s = E.state, h = head('Skill 目录', '展示后端同步的真实目录。自动结晶、试用发布和反事实评测待开发。');
    if (s.liveEvolution?.skills_catalog?.restricted === true) return h +
      '<section class="panel"><h2>Skill 目录仅向管理员开放</h2><p>当前账号没有目录查看权限。</p></section>';
    if (!s.liveEvolution?.skills_catalog) return h + E.unavailablePanel('Skill 目录暂未读到', '尚未取得目录结果，请稍后重新加载。');
    if (s.selectedSkillId) {
      const k = s.skills.find(function (item) { return item.id === s.selectedSkillId; });
      const back = '<button type="button" class="btn" data-act="close-skill-detail">返回 Skill 目录</button>';
      if (!k) return h + back + E.unavailablePanel('未找到该 Skill', '目录已更新，请返回重新选择。');
      return h + back + '<section class="panel"><div class="panel-head"><h2>' + esc(k.title) + '</h2><span class="badge">已同步目录</span></div><p class="prose-body">' + esc(k.summary) + '</p>' +
        '<div class="kv-grid"><div class="kv-cell"><span>来源</span><b>' + esc(k.catalogSource || '未提供') + '</b></div><div class="kv-cell"><span>文件数量</span><b>' + value(k.fileCount) + '</b></div></div>' +
        '<p class="secondary">这里只展示目录说明，未加载 SKILL.md 原文；安装、分发和运行效果未核验。</p></section>' +
        E.unavailablePanel('自动 Skill 生命周期与评测', '当前目录条目不等于自动生成并评测通过的 Skill。没有真实评测报告时不显示节省比例。') +
        E.plannedButton('反事实评测') + ' ' + E.plannedButton('试用与正式发布');
    }
    return h + '<div class="banner banner-info">已同步目录 ' + s.skills.length + ' 条。目录存在不代表已经安装或通过效果评测。</div>' +
      (s.skills.length ? '<div class="skill-grid">' + s.skills.map(function (k) {
        return '<button type="button" class="skill-card" data-act="open-skill-detail" data-id="' + esc(k.id) + '"><span class="badge">' + esc(k.category) + '</span><h3>' + esc(k.title) + '</h3><p>' + esc(k.summary) + '</p><span class="muted">查看目录说明 →</span></button>';
      }).join('') + '</div>' : '<section class="panel"><p class="muted">当前暂无 Skill 目录记录。</p></section>');
  };

  E.views.control = function () {
    if (!E.isProduction() || E.state.ctrlSubtab !== 'infra') return preview.control();
    return head('数据底座与生效配置', '下方展示接口返回的配置；配置开启不等于后台任务已成功执行。') +
      '<button type="button" class="btn" data-act="ctrl-subtab" data-sub="users">返回成员与授权</button>' +
      '<section class="panel"><h2>当前配置</h2><div class="table-wrap"><table><thead><tr><th>配置项</th><th>值</th></tr></thead><tbody>' +
      E.state.policyLocks.map(function (x) { return '<tr><td>' + esc(x.key) + '</td><td>' + esc(typeof x.val === 'object' ? JSON.stringify(x.val) : x.val) + '</td></tr>'; }).join('') +
      '</tbody></table></div></section>' + E.unavailablePanel('运行健康与灾备监测', '数据库句柄、备份完成时间及恢复演练最新结果尚未接入本页实时核验，不以固定数字表示健康。');
  };
})(typeof window !== 'undefined' ? window : globalThis);
