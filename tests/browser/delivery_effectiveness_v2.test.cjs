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

  const jump = await E.api.openHistorySession('sess-961', 'ml');
  assert.equal(jump.found, true);
  assert.equal(E.state.route, 'history');
  assert.equal(E.state.selectedBlockId, 'blk-42');
});
