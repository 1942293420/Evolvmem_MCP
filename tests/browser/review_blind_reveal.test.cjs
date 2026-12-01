const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = process.env.CONSOLE_V2_ROOT || path.resolve(__dirname, '../../evolvmem/web_static/v2');

function createHarness(fetchImpl) {
  let drawer = null;
  let lastRenderOpts = null;
  const docStub = null;
  const context = vm.createContext({
    console,
    setTimeout,
    clearTimeout,
    location: { protocol: 'http:', hash: '#review-inbox', pathname: '/v2/' },
    fetch: fetchImpl
  });
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
  for (const [, file] of html.matchAll(/<script src="([^"]+)"/g)) {
    if (file.endsWith('sso-session.js')) continue;
    vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), context, { filename: file });
  }
  const E = context.EvolvMemV2;
  E.openDrawer = (title, body, sub) => { drawer = { title, body, sub }; };
  E.closeDrawer = () => { drawer = null; };
  E.renderAll = (opts) => { lastRenderOpts = opts || {}; return E.renderMain(); };
  return { E, context, drawer: () => drawer, lastRenderOpts: () => lastRenderOpts };
}

const jsonResp = (status, data) => ({ status, json: async () => data });

async function settle() {
  await new Promise(resolve => setTimeout(resolve, 15));
}

function makePendingItem(uid, suffix) {
  return {
    uid,
    op: 'add',
    group_size: 1,
    source_track: 'live',
    category: '业务经验',
    kind: 'pitfall',
    model: 'gpt-5.4',
    agent_client: 'codex',
    problem: '核心问题-' + suffix,
    solution: '验证解法-' + suffix,
    reusable_experience: '复用准则-' + suffix,
    misbelief: '误区-' + suffix,
    scope: { os: 'Windows', domain: 'orders' },
    evidence_preview: [{ ref: 'archive:' + suffix, quote: '原始证据引用-' + suffix }],
    state: 'review',
    gate_verdict: null,
    gate_confidence: null,
    gate_reason: null,
    gate_chain: null,
    review: null
  };
}

const sampleChain = [
  { decision_id: 'd-l0', layer: 'L0', verdict: 'pass', reason_code: '', confidence: 1.0, judge_model: 'rule-l0', detail: '格式与证据完整', meta: {} },
  { decision_id: 'd-l2b', layer: 'L2b', verdict: 'pass', reason_code: 'blind_novel', confidence: 0.88, judge_model: 'deepseek-chat', detail: '模型无记忆无法推导内部状态机边界，必须沉淀。', meta: { blind_prompt: '题面：订单状态边界？', model_prediction: '模型裸猜：可能是通用超时。' } },
  { decision_id: 'd-l3', layer: 'L3', verdict: 'pass', reason_code: 'scope_split', confidence: 0.88, judge_model: 'deepseek-chat', detail: '与现有经验范围不重叠，可作为独立新条目。', meta: { relation: 'scope_split' } },
  { decision_id: 'd-l4', layer: 'L4', verdict: 'pass', reason_code: null, confidence: 1.0, judge_model: 'human_review', detail: 'user_verdict=accept', meta: {} }
];

test('single live approve reveals AI analysis in place, supports drawers, and advances via next button', async () => {
  const queue = [makePendingItem('prop-1', '101'), makePendingItem('prop-2', '202')];
  const calls = [];
  const { E, drawer, lastRenderOpts } = createHarness(async (url, opts) => {
    calls.push({ method: (opts && opts.method) || 'GET', url });
    if (url.includes('/review-inbox/decide')) {
      const body = JSON.parse(opts.body);
      assert.equal(body.proposal_uid, 'prop-1');
      assert.equal(body.user_verdict, 'accept');
      const idx = queue.findIndex(x => x.uid === 'prop-1');
      if (idx >= 0) queue.splice(idx, 1);
      return jsonResp(200, {
        ok: true,
        review_id: 'rev-1',
        proposal_uid: 'prop-1',
        state: 'accepted',
        gate_agreement: true,
        gate_verdict: 'pass',
        gate_confidence: 0.88,
        gate_reason: 'blind_novel',
        gate_chain: sampleChain,
        review: { review_id: 'rev-1', user_verdict: 'accept', gate_verdict: 'pass', note: '值得记住' },
        counts: { live: 1, backfill: 0 },
        track_agreement: { live: { reviewed_total: 1, evaluable_total: 1, agreed_total: 1, agreement_rate: 1.0 }, backfill: { reviewed_total: 0, evaluable_total: 0, agreed_total: 0, agreement_rate: 0.0 } }
      });
    }
    if (url.includes('/review-inbox/guidance')) {
      return jsonResp(200, { ok: true, items: [] });
    }
    if (url.includes('/review-inbox')) {
      return jsonResp(200, {
        ok: true,
        shadow_mode: true,
        counts: { live: queue.length, backfill: 0 },
        track_agreement: { live: { reviewed_total: 1, evaluable_total: 1, agreed_total: 1, agreement_rate: 1.0 }, backfill: { reviewed_total: 0, evaluable_total: 0, agreed_total: 0, agreement_rate: 0.0 } },
        items: queue.slice()
      });
    }
    return jsonResp(200, { ok: true });
  });

  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'owner-1';
  E.state.route = 'review-inbox';
  E.state.inboxTrack = 'live';
  E.state.inboxView = 'actionable';
  await E.api.loadInbox();
  assert.equal(E.state.shadowMode, true);
  E.state.selectedProposalUid = 'prop-1';

  const beforeHtml = E.views['review-inbox']();
  assert.match(beforeHtml, /盲审中/);

  const ret = E.applyAction('approve-prop', { uid: 'prop-1' });
  assert.equal(ret, false);
  await settle();

  assert.ok(E.state.revealedProposal);
  assert.equal(E.state.revealedProposal.uid, 'prop-1');
  assert.equal(E.state.proposals.some(x => x.uid === 'prop-1'), false);
  assert.equal(lastRenderOpts().preserveReviewEditor, false);

  const revealHtml = E.views['review-inbox']();
  assert.doesNotMatch(revealHtml, /盲审中/);
  assert.match(revealHtml, /盲审已揭晓 · 人工与 AI 对照/);
  assert.match(revealHtml, /与 AI 判断一致/);
  assert.match(revealHtml, /建议采纳/);
  assert.match(revealHtml, /L2 盲测对照诊断/);
  assert.match(revealHtml, /模型裸猜：可能是通用超时/);
  assert.match(revealHtml, /L3 · 核对与已有经验的关系/);
  assert.match(revealHtml, /与现有经验范围不重叠/);
  assert.match(revealHtml, /继续审下一条 →（剩余 1 条）/);
  assert.match(revealHtml, /刚提交 · 已采纳/);

  // Open metadata drawer for the revealed card after it left s.proposals
  E.openL3Drawer('open-prop-meta', { uid: 'prop-1' });
  assert.ok(drawer());
  assert.doesNotMatch(drawer().body, /盲审中/);
  assert.match(drawer().body, /deepseek-chat/);
  assert.match(drawer().body, /模型独立作答：模型裸猜：可能是通用超时/);

  // Open evidence drawer using revealed card fallback
  E.openL3Drawer('open-evidence', { uid: 'prop-1' });
  assert.ok(drawer());
  assert.match(drawer().body, /原始证据引用-101/);

  // Advance to next pending proposal
  E.applyAction('next-pending-proposal', {});
  assert.equal(E.state.revealedProposal, null);
  assert.equal(E.state.selectedProposalUid, 'prop-2');
  const nextHtml = E.views['review-inbox']();
  assert.match(nextHtml, /盲审中/);
  assert.doesNotMatch(nextHtml, /盲审已揭晓/);
});

test('single divergent reject shows disagreement and empties queue gracefully', async () => {
  const queue = [makePendingItem('prop-last', '999')];
  const { E } = createHarness(async (url, opts) => {
    if (url.includes('/review-inbox/decide')) {
      queue.length = 0;
      return jsonResp(200, {
        ok: true,
        review_id: 'rev-last',
        proposal_uid: 'prop-last',
        state: 'rejected',
        gate_agreement: false,
        gate_verdict: 'pass',
        gate_confidence: 0.79,
        gate_reason: 'blind_novel',
        gate_chain: [sampleChain[0], sampleChain[1]],
        review: { review_id: 'rev-last', user_verdict: 'reject', user_reason: 'wrong_scope', gate_verdict: 'pass', note: '范围太窄' },
        counts: { live: 0, backfill: 0 },
        track_agreement: { live: { reviewed_total: 1, evaluable_total: 1, agreed_total: 0, agreement_rate: 0.0 }, backfill: { reviewed_total: 0, evaluable_total: 0, agreed_total: 0, agreement_rate: 0.0 } }
      });
    }
    if (url.includes('/review-inbox/guidance')) return jsonResp(200, { ok: true, items: [] });
    return jsonResp(200, { ok: true, shadow_mode: true, counts: { live: 0, backfill: 0 }, items: queue.slice() });
  });

  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'owner-1';
  E.state.route = 'review-inbox';
  E.state.inboxTrack = 'live';
  E.state.inboxView = 'actionable';
  await E.api.loadInbox();
  E.state.selectedProposalUid = 'prop-last';

  E.applyAction('reject-prop', { uid: 'prop-last', reason: 'wrong_scope' });
  await settle();

  const html = E.views['review-inbox']();
  assert.match(html, /与 AI 判断分歧/);
  assert.match(html, /刚提交 · 已驳回/);
  assert.match(html, /人工已驳回/);
  assert.match(html, /本队列其余待审已清空/);
  assert.match(html, /完成复盘，返回队列/);

  E.applyAction('next-pending-proposal', {});
  assert.equal(E.state.revealedProposal, null);
  assert.match(E.views['review-inbox'](), /当前队列暂无条目/);
});

test('batch actions do not pin reveal, and navigation or library switch clears revealedProposal', async () => {
  const queue = [makePendingItem('prop-a', '1'), makePendingItem('prop-b', '2'), makePendingItem('prop-c', '3')];
  const { E } = createHarness(async (url, opts) => {
    if (url.includes('/review-inbox/decide')) {
      const uid = JSON.parse(opts.body).proposal_uid;
      const idx = queue.findIndex(x => x.uid === uid);
      if (idx >= 0) queue.splice(idx, 1);
      return jsonResp(200, {
        ok: true, review_id: 'rev-' + uid, proposal_uid: uid, state: 'accepted',
        gate_agreement: true, gate_verdict: 'pass', gate_confidence: 0.9, gate_chain: sampleChain,
        counts: { live: queue.length, backfill: 0 }
      });
    }
    if (url.includes('/review-inbox/guidance')) return jsonResp(200, { ok: true, items: [] });
    if (url.includes('/review-inbox')) return jsonResp(200, { ok: true, shadow_mode: true, counts: { live: queue.length, backfill: 0 }, items: queue.slice() });
    return jsonResp(200, { ok: true, metrics: { active_notes: 0, pending_live: 0, pending_backfill: 0 } });
  });

  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'owner-1';
  E.state.route = 'review-inbox';
  E.state.inboxTrack = 'live';
  E.state.inboxView = 'actionable';
  await E.api.loadInbox();

  // Batch approve must NOT reveal in place
  E.state.selectedProposalUid = 'prop-a';
  E.state.selectedProposalUids = ['prop-a', 'prop-b'];
  E.applyAction('batch-approve', {});
  await settle();
  assert.equal(E.state.revealedProposal, null);

  // Single approve reveals prop-c, then clearLiveData and select-proposal clear it
  E.state.selectedProposalUid = 'prop-c';
  E.applyAction('approve-prop', { uid: 'prop-c' });
  await settle();
  assert.equal(E.state.revealedProposal?.uid, 'prop-c');

  E.applyAction('switch-track', { track: 'backfill' });
  assert.equal(E.state.revealedProposal, null);

  E.state.revealedProposal = makePendingItem('prop-stale', 'x');
  E.clearLiveData();
  assert.equal(E.state.revealedProposal, null);
});

test('edit_accept preserves edited fields in revealedProposal and reveals AI analysis', async () => {
  const queue = [makePendingItem('prop-edit', '505')];
  const { E } = createHarness(async (url, opts) => {
    if (url.includes('/review-inbox/decide')) {
      const body = JSON.parse(opts.body);
      assert.equal(body.user_verdict, 'edit_accept');
      assert.equal(body.edited_payload.problem, '修订后的问题');
      queue.length = 0;
      return jsonResp(200, {
        ok: true,
        review_id: 'rev-edit',
        proposal_uid: 'prop-edit',
        state: 'accepted',
        gate_agreement: true,
        gate_verdict: 'pass',
        gate_confidence: 0.86,
        gate_reason: 'blind_novel',
        gate_chain: sampleChain,
        review: { review_id: 'rev-edit', user_verdict: 'edit_accept', gate_verdict: 'pass', note: '' },
        counts: { live: 0, backfill: 0 }
      });
    }
    if (url.includes('/review-inbox/guidance')) return jsonResp(200, { ok: true, items: [] });
    return jsonResp(200, { ok: true, shadow_mode: true, counts: { live: 0, backfill: 0 }, items: queue.slice() });
  });

  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'owner-1';
  E.state.route = 'review-inbox';
  E.state.inboxTrack = 'live';
  E.state.inboxView = 'actionable';
  await E.api.loadInbox();
  E.state.selectedProposalUid = 'prop-edit';
  const target = E.state.proposals[0];
  target.problem = '修订后的问题';
  target.solution = '修订后的解法';
  target.reusable = '修订后的准则';
  target._edited = true;

  E.applyAction('approve-prop', { uid: 'prop-edit' });
  await settle();

  const html = E.views['review-inbox']();
  assert.match(html, /人工修改后采纳/);
  assert.match(html, /修订后的问题/);
  assert.match(html, /盲审已揭晓 · 人工与 AI 对照/);
  assert.match(html, /L2 盲测对照诊断/);
});
