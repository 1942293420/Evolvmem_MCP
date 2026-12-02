const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');

function createClient(fetchImpl) {
  const context = vm.createContext({
    console,
    setTimeout,
    clearTimeout,
    location: { protocol: 'http:', hash: '', pathname: '/v2/' },
    fetch: fetchImpl,
  });
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
  for (const [, rawFile] of html.matchAll(/<script src="([^"]+)"/g)) {
    const file = rawFile.split('?')[0];
    if (file.endsWith('sso-session.js')) continue;
    vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), context, { filename: file });
  }
  return context.EvolvMemV2;
}

const jsonResp = (status, data) => ({ status, json: async () => data });

test('delivery row renders agent inapplicable report, note, and does not misreport check_status=reported', () => {
  const E = createClient();
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  const html = E.renderDeliveryRow({
    id: 961,
    delivery_id: '00000000-0000-4000-8000-000000000961',
    note_id: 'manual-e6b5d773f2f74b63b9fb352a5e820e75',
    has_note: true,
    problem: '美客多利润计算',
    channel: 'mcp',
    agent_client: 'unified-mcp',
    model: 'unknown',
    delivered_at: '2026-12-02T06:31:30+00:00',
    session_id: '01a12de1-0c8c-7f12-aa87-79b3c8389c29',
    project: 'ml',
    hits: 16,
    check_status: 'reported',
    adoption: 'inapplicable',
    outcome: 'unknown',
    reason: 'agent_explicit_report',
    note: '本次任务核算的是 Ozon 平台费用，不适用美客多公式',
    review_model: '',
    llm_calls: 0,
    can_rate: true,
    evidence_lines: [],
  });
  assert.match(html, /本场景不适用/);
  assert.doesNotMatch(html, /采用情况未知/);
  assert.match(html, /智能体主动回报/);
  assert.doesNotMatch(html, /暂缺可核对的判断依据/);
  assert.doesNotMatch(html, /暂未完成核对/);
  assert.match(html, /本次任务核算的是 Ozon 平台费用，不适用美客多公式/);
  assert.match(html, /data-act="open-delivery-session"/);
  assert.match(html, /data-act="rate-delivery"/);
  assert.match(html, /data-act="ai-review-delivery"/);
});

test('delivery row renders tier-2 signature reasons, owner manual calibration, and AI semantic review cleanly', () => {
  const E = createClient();
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';

  const tier2 = E.renderDeliveryRow({
    id: 101, note_id: 'n1', has_note: true, problem: 'Docker 排障',
    channel: 'prompt-submit', agent_client: 'codex', model: 'gpt-5',
    delivered_at: '2026-12-02T06:00:00Z', session_id: 's1', project: 'p1', hits: 3,
    check_status: 'checked', adoption: 'used', outcome: 'success',
    reason: 'rule_signature_matched_succeeded', note: '', can_rate: true, evidence_lines: [12],
  });
  assert.match(tier2, /命令或规则特征命中且执行成功/);
  assert.match(tier2, /已采用/);
  assert.match(tier2, /验证成功/);

  const manual = E.renderDeliveryRow({
    id: 102, note_id: 'n2', has_note: true, problem: '利润率公式',
    channel: 'mcp', agent_client: 'unified-mcp', model: 'unknown',
    delivered_at: '2026-12-02T06:10:00Z', session_id: 's2', project: 'p2', hits: 5,
    check_status: 'manual_verified', adoption: 'used', outcome: 'success',
    reason: 'owner_manual_feedback', note: '按这个公式算对了佣金', can_rate: true, evidence_lines: [],
  });
  assert.match(manual, /本人人工校准/);
  assert.match(manual, /人工校准/);
  assert.match(manual, /按这个公式算对了佣金/);
  assert.doesNotMatch(manual, /暂未完成核对/);

  const aiRev = E.renderDeliveryRow({
    id: 103, note_id: 'n3', has_note: true, problem: '报关口径',
    channel: 'mcp', agent_client: 'unified-mcp', model: 'unknown',
    delivered_at: '2026-12-02T06:20:00Z', session_id: 's3', project: 'p3', hits: 4,
    check_status: 'checked', adoption: 'used', outcome: 'success',
    reason: 'llm_semantic_review', note: '助手在回复中直接采用了该报关口径并完成核对。',
    review_model: 'deepseek-v4-flash', llm_calls: 1, can_rate: true, evidence_lines: [7, 9],
  });
  assert.match(aiRev, /AI 语义复核/);
  assert.match(aiRev, /助手在回复中直接采用了该报关口径并完成核对/);
  assert.match(aiRev, /deepseek-v4-flash/);
});

test('experience library and evolution effectiveness leaderboard render recall counts and filters', () => {
  const E = createClient();
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.experiences = [{
    id: 'manual-ml-1',
    category: '业务经验',
    kind: 'procedure',
    origin: 'manual',
    model: 'manual',
    status: 'active',
    revision: 1,
    problem: '美客多利润计算',
    solution: '按净营收扣除平台佣金和尾程运费',
    reusable: '核算美客多毛利时先扣佣金和尾程',
    misbelief: '',
    scope: { project: 'ml' },
    evidence: [],
    evidenceCount: 1,
    occurrenceCount: 1,
    importance: 6,
    pinned: false,
    betaA: 3,
    betaB: 1,
    stability: 0.75,
    useCount: 2,
    lastUsedAt: '2026-12-02T06:00:00Z',
    recallStats: {
      total_impressions: 18,
      delivered_count: 16,
      adopted_count: 5,
      success_count: 4,
      failure_count: 0,
      not_used_count: 2,
      inapplicable_count: 6,
      unknown_count: 3,
      last_delivered_at: '2026-12-02T06:31:30Z',
    },
    updatedAt: '2026-12-02T06:00',
  }];
  E.state.selectedExpId = 'manual-ml-1';
  const expHtml = E.views.experiences();
  assert.match(expHtml, /id="exp-f-sort"/);
  assert.match(expHtml, /交付 16/);
  assert.match(expHtml, /采用 5/);
  assert.match(expHtml, /有效 4/);
  assert.match(expHtml, /召回与实际效果/);
  assert.match(expHtml, /不适用 6/);
  assert.match(expHtml, /data-act="open-impressions-l3" data-note-id="manual-ml-1"/);

  E.state.evoSubtab = 'metrics';
  E.state.liveEvolution = {
    is_owner: true,
    owner_id: 'alice',
    can_inspect_owner_ops: true,
    experience_effectiveness: [
      {
        note_id: 'manual-ml-1',
        category: '业务经验',
        problem: '美客多利润计算',
        use_count: 2,
        delivered_count: 16,
        adopted_count: 5,
        success_count: 4,
        failure_count: 0,
        inapplicable_count: 6,
        not_used_count: 2,
        unknown_count: 3,
      },
      {
        note_id: 'noisy-1',
        category: '系统环境经验',
        problem: '高频召回但未用上的经验',
        use_count: 0,
        delivered_count: 9,
        adopted_count: 0,
        success_count: 0,
        failure_count: 0,
        inapplicable_count: 3,
        not_used_count: 1,
        unknown_count: 5,
      },
    ],
  };
  const evoHtml = E.views.evolution();
  assert.match(evoHtml, /经验召回与实际效果排行/);
  assert.match(evoHtml, /已验证有效/);
  assert.match(evoHtml, /高召回待核实/);
  assert.match(evoHtml, /data-act="open-impressions-l3" data-note-id="noisy-1"/);
});

test('api adapter sends sort, delivery filters, manual feedback, AI review, and session resolution', async () => {
  const calls = [];
  const E = createClient(async (url, init) => {
    calls.push({ url, method: (init && init.method) || 'GET', body: init && init.body ? JSON.parse(init.body) : null });
    if (url.includes('/experience-deliveries/feedback')) {
      return jsonResp(200, {
        ok: true,
        confidence_updated: true,
        item: { id: 961, note_id: 'manual-ml-1', adoption: 'used', outcome: 'success', reason: 'owner_manual_feedback', note: '用上了' },
        note_confidence: { confidence_a: 2, confidence_b: 1, stability: 0.66, use_count: 1, last_used_at: '2026-12-02T06:40:00Z', status: 'active' },
        recall_stats: { delivered_count: 16, adopted_count: 1, success_count: 1, failure_count: 0, not_used_count: 0, inapplicable_count: 0, unknown_count: 15 },
      });
    }
    if (url.includes('/experience-deliveries/ai-review')) {
      return jsonResp(200, {
        ok: true,
        item: { id: 961, note_id: 'manual-ml-1', adoption: 'used', outcome: 'success', reason: 'llm_semantic_review', note: 'AI 确认已采用' },
      });
    }
    if (url.includes('/experience-deliveries')) {
      return jsonResp(200, { ok: true, items: [], next_before_id: null });
    }
    if (url.includes('view=resolve_session')) {
      return jsonResp(200, { ok: true, found: true, block: { block_id: 'blk-42', project: 'ml', title: '利润核算对话' } });
    }
    if (url.includes('view=projects')) return jsonResp(200, { ok: true, projects: [{ project: 'ml', display_name: '美客多', block_count: 1 }] });
    if (url.includes('view=trash')) return jsonResp(200, { ok: true, items: [] });
    if (url.includes('view=project')) return jsonResp(200, { ok: true, blocks: [{ block_id: 'blk-42', title: '利润核算对话' }] });
    if (url.includes('view=turns')) return jsonResp(200, { ok: true, messages: [{ ordinal: 1, role: 'user', content: '算利润' }], total_messages: 1 });
    return jsonResp(200, { ok: true, items: [] });
  });
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.csrfToken = 'tok';
  E.state.experiences = [{ id: 'manual-ml-1', status: 'active', betaA: 1, betaB: 1, useCount: 0 }];

  await E.api.fetchDeliveryRecords({ noteId: 'manual-ml-1', adoption: 'inapplicable' });
  assert.match(calls[0].url, /note_id=manual-ml-1/);
  assert.match(calls[0].url, /adoption=inapplicable/);

  const fb = await E.api.submitDeliveryFeedback(961, 'helpful', '用上了');
  assert.equal(fb.ok, true);
  assert.equal(E.state.experiences[0].useCount, 1);
  assert.equal(E.state.experiences[0].betaA, 2);

  const ai = await E.api.aiReviewDelivery(961, false);
  assert.equal(ai.ok, true);
  assert.equal(ai.item.reason, 'llm_semantic_review');

  const jump = await E.api.openHistorySession('sess-961', 'ml', 961);
  assert.equal(jump.found, true);
  assert.equal(E.state.route, 'history');
  assert.equal(E.state.selectedBlockId, 'blk-42');
  assert.equal(E.state.histFocusRecallId, 961);
});

test('History renders session recall badges, chronological inline recall cards, summary strip, and filter toggle', () => {
  const E = createClient();
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.route = 'history';
  E.state.histScope = 'projects';
  E.state.histSubtab = 'browse';
  E.state.selectedProjectKey = 'ml';
  E.state.selectedBlockId = 'blk-1';
  E.state.historyProjects = [{ key: 'ml', title: '美客多业务', kind: 'project', blocks: 2 }];
  E.state.historyBlocks = [
    {
      id: 'blk-1',
      project: 'ml',
      title: '美客多利润核算',
      turns: 2,
      messageCount: 3,
      lastAt: '2026-12-02T06:35:00Z',
      recallSummary: { delivered_count: 2, unique_notes: 2, adopted_count: 1, success_count: 1, failure_count: 0, not_used_count: 0, inapplicable_count: 0, unknown_count: 1 },
      messages: [
        { ordinal: 0, role: 'user', content: '帮我算一下美客多巴西站利润', recorded_at: '2026-12-02T06:31:10Z' },
        { ordinal: 1, role: 'assistant', content: '按公式先扣佣金和配送费', recorded_at: '2026-12-02T06:31:50Z' },
        { ordinal: 2, role: 'user', content: '顺便看下汇损怎么算', recorded_at: '2026-12-02T06:33:00Z' },
      ],
      experienceRecalls: [
        {
          id: 961, note_id: 'manual-ml-1', has_note: true, problem: '美客多利润计算', category: '业务经验',
          reusable_experience: '先扣平台佣金与尾程运费，再按实时汇率折算净利率。',
          channel: 'mcp', agent_client: 'unified-mcp', model: 'gpt-5.4',
          delivered_at: '2026-12-02T06:31:30Z', session_id: 'sess-1', hits: 16,
          adoption: 'used', outcome: 'success', reason: 'owner_manual_feedback',
          note: '按此公式直接算出巴西站净利润', check_status: 'manual_verified', can_rate: true,
        },
        {
          id: 962, note_id: 'manual-ml-2', has_note: true, problem: '巴西站汇损口径', category: '数据经验',
          reusable_experience: '汇损按收款银行结汇牌价扣减。',
          channel: 'prompt-submit', agent_client: 'codex', model: 'gpt-5.4',
          delivered_at: '2026-12-02T06:34:00Z', session_id: 'sess-1', hits: 3,
          adoption: 'unknown', outcome: 'unknown', reason: 'awaiting_analysis',
          note: '', check_status: 'awaiting_analysis', can_rate: true,
        },
      ],
      _turnsLoaded: true,
      _hasMore: false,
    },
    {
      id: 'blk-2',
      project: 'ml',
      title: '无召回普通对话',
      turns: 1,
      messageCount: 1,
      lastAt: '2026-12-01T06:00:00Z',
      recallSummary: null,
      messages: [{ ordinal: 0, role: 'user', content: '普通闲聊', recorded_at: '2026-12-01T06:00:00Z' }],
      experienceRecalls: [],
      _turnsLoaded: true,
      _hasMore: false,
    },
  ];

  const html = E.views.history();
  // Column 2 badge & filter toggle
  assert.match(html, /✦ 召回 2 · 有效 1/);
  assert.match(html, /data-act="hist-toggle-recalled"/);
  assert.match(html, /✦ 有召回 \(1\)/);

  // Column 3 summary strip
  assert.match(html, /本会话召回与采纳的经验/);
  assert.match(html, /共召回 <strong>2<\/strong> 次/);
  assert.match(html, /data-act="scroll-history-recall" data-id="961"/);

  // Chronological interleaving inside .chat-feed:
  // msg 0 (06:31:10) -> recall 961 (06:31:30) -> msg 1 (06:31:50) -> msg 2 (06:33:00) -> recall 962 (06:34:00)
  const feedIdx = html.indexOf('<div class="chat-feed">');
  const feed = html.slice(feedIdx);
  const posMsg0 = feed.indexOf('帮我算一下美客多巴西站利润');
  const posRec961 = feed.indexOf('id="hist-recall-961"');
  const posMsg1 = feed.indexOf('按公式先扣佣金和配送费');
  const posMsg2 = feed.indexOf('顺便看下汇损怎么算');
  const posRec962 = feed.indexOf('id="hist-recall-962"');
  assert.ok(posMsg0 > 0 && posMsg0 < posRec961 && posRec961 < posMsg1, 'recall 961 must sit between user prompt and assistant reply');
  assert.ok(posMsg2 < posRec962, 'recall 962 after last loaded message sits at end when _hasMore=false');
  assert.match(feed, /先扣平台佣金与尾程运费/);
  assert.match(feed, /按此公式直接算出巴西站净利润/);
  assert.match(feed, /data-act="rate-delivery" data-id="961" data-verdict="helpful" data-note-input="hist-delivery-note-961"/);

  // Toggle "仅看有召回" filters out blk-2
  E.applyAction('hist-toggle-recalled', {});
  const filteredHtml = E.views.history();
  assert.match(filteredHtml, /会话 \(1\)/);
  assert.doesNotMatch(filteredHtml, /无召回普通对话/);

  // Later-page edge case: when _hasMore=true, recall newer than last loaded message stays in summary strip with load-more prompt
  E.state.histOnlyRecalled = false;
  E.state.historyBlocks[0]._hasMore = true;
  const pagedHtml = E.views.history();
  const pagedFeed = pagedHtml.slice(pagedHtml.indexOf('<div class="chat-feed">'));
  assert.ok(pagedFeed.includes('id="hist-recall-961"'));
  assert.ok(!pagedFeed.includes('id="hist-recall-962"'), 'recall after page 1 must not be misplaced at end of page 1');
  assert.match(pagedHtml, /位于后续消息 · 加载更多/);

  // Read-only / foreign viewer hides calibration buttons while keeping recall visibility
  E.state.libraryCtx = 'bob';
  E.state.historyBlocks[0].experienceRecalls[0].can_rate = false;
  const roHtml = E.views.history();
  assert.match(roHtml, /美客多利润计算/);
  assert.doesNotMatch(roHtml, /data-act="rate-delivery"/);
});

test('in-place calibration & AI review from History updates block experienceRecalls and recallSummary', async () => {
  const E = createClient(async (url) => {
    if (url.includes('view=turns')) {
      return jsonResp(200, {
        ok: true,
        total_messages: 2,
        has_more: false,
        next_offset: 2,
        messages: [
          { ordinal: 0, role: 'user', content: '帮我查税率', recorded_at: '2026-12-02T08:00:00Z' },
          { ordinal: 1, role: 'assistant', content: '按规则处理', recorded_at: '2026-12-02T08:01:00Z' },
        ],
        experience_recalls: [{
          id: 701, note_id: 'exp-tax', has_note: true, problem: '税务校验',
          reusable_experience: '先查类目税率表', channel: 'mcp',
          delivered_at: '2026-12-02T08:00:20Z', session_id: 'sess-tax', hits: 2,
          adoption: 'unknown', outcome: 'unknown', reason: 'awaiting_analysis', note: '', can_rate: true,
        }],
      });
    }
    if (url.includes('/experience-deliveries/feedback')) {
      return jsonResp(200, {
        ok: true,
        confidence_updated: true,
        item: { id: 701, note_id: 'exp-tax', adoption: 'used', outcome: 'success', reason: 'owner_manual_feedback', note: '确实用上了', check_status: 'manual_verified', can_rate: true },
      });
    }
    return jsonResp(200, { ok: true });
  });
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.route = 'history';
  E.state.historyBlocks = [{ id: 'blk-tax', project: 'ml', title: '税务对话', transcript: [] }];
  E.state.selectedBlockId = 'blk-tax';

  await E.api.loadBlockTurns('blk-tax');
  assert.equal(E.state.historyBlocks[0].experienceRecalls.length, 1);
  assert.equal(E.state.historyBlocks[0].recallSummary.unknown_count, 1);

  await E.api.submitDeliveryFeedback(701, 'helpful', '确实用上了');
  const rec = E.state.historyBlocks[0].experienceRecalls[0];
  assert.equal(rec.adoption, 'used');
  assert.equal(rec.outcome, 'success');
  assert.equal(rec.note, '确实用上了');
  assert.equal(rec.reusable_experience, '先查类目税率表', 'snippet preserved across in-place calibration');
  assert.equal(E.state.historyBlocks[0].recallSummary.success_count, 1);
  assert.equal(E.state.historyBlocks[0].recallSummary.unknown_count, 0);
});
