const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');
function createClient(fetchImpl, drawerBody) {
  const context = vm.createContext({fetch:fetchImpl, console, setTimeout, clearTimeout, location: {protocol:'http:', hash:'#recall-analytics', pathname:'/v2/'}});
  const index = fs.readFileSync(path.join(assets,'index.html'),'utf8');
  for (const [, src] of index.matchAll(/<script src="([^"]+)"/g)) {
    const file = src.split('?')[0];
    if (!file.endsWith('sso-session.js')) vm.runInContext(fs.readFileSync(path.join(assets,file),'utf8'),context,{filename:file});
  }
  if (drawerBody) context.document = {getElementById: id => id === 'drawer-body' ? drawerBody : null};
  const E = context.EvolvMemV2;
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.route = 'recall-analytics';
  return E;
}
const row = {
  id:37, note_id:'n-2', problem:'核对订单件数', solution:'逐单核对订单行', reusable_experience:'从明细合计件数',
  created_at:'2026-12-02T08:12:00Z', delivered_at:'2026-12-02T08:12:01Z', delivery_state:'delivered',
  session_id:'sid-1', project:'门店', rank:1, score:.75, match_types:['keyword'], channel:'session-start',
  agent_client:'unified-mcp', resolved_client:'antigravity', client_inferred:true, model:'chat-model',
  adoption:'used', outcome:'success', check_status:'reported', reason:'agent_explicit_report', note:'件数吻合', can_rate:true,
};
const funnel = {
  recalled_total:10, delivered_total:8, evaluated_total:6, adopted_total:4, helpful_total:3,
  not_used_total:1, inapplicable_total:1, unknown_total:2, legacy_unverified_total:7, offered_only_total:2,
  distinct_sessions:3, distinct_notes:2
};
function data() {
  return {
    is_owner:true, scope:'my_agent', funnel,
    daily_trend:[{date:'2026-12-02',delivered:8,adopted:4,helpful:3}],
    filter_options:{clients:['antigravity'],projects:['门店'],channels:['session-start'],categories:['业务经验']},
    by_client:[{key:'antigravity',...funnel}], by_channel:[{key:'session-start',...funnel}],
    by_project:[{key:'门店',...funnel}],by_category:[{key:'业务经验',...funnel}],
    traces:{items:[row],total_matching:2,next_before_id:37},
    leaderboards:{top_helpful:[{...row,...funnel}],high_noise:[{note_id:'n-3',problem:'反复曝光的旧规则',...funnel}]}
  };
}
test('recall analytics is a standalone live module with a five-stage funnel and exact KPI fractions', () => {
  const E = createClient();
  const idx = E.NAV_TABS.findIndex(t => t.id === 'experiences');
  assert.equal(E.NAV_TABS[idx+1].id,'recall-analytics');
  assert.ok(E.MODULES.some(m => m.tab === 'recall-analytics' && m.status === 'live'));
  E.state.liveRecallAnalytics = data();
  const html = E.views['recall-analytics']();
  for (const [i,title] of ['检索命中','确认送达AI','已完成归因核验','AI实际采纳','实测真正帮到'].entries()) {
    assert.ok(html.includes((i+1)+'. '+title));
  }
  for (const [label,percentage,ratio] of [
    ['真帮到率','37.5%','3 / 8'],['AI 实际采纳率','50%','4 / 8'],['送达确认率','80%','8 / 10'],
    ['归因核验覆盖率','75%','6 / 8'],['无效曝光/噪音率','25%','2 / 8']
  ]) assert.ok(html.includes('<h3>'+label+'</h3><strong>'+percentage+'</strong><span>'+ratio));
  for (const text of ['历史未回执 7','待核实 2','未用·不适用 2','覆盖广度','3<small> 会话','2 条不同经验',
    'Antigravity (反重力)','每日召回趋势','会话启动','按经验类别','按项目']) assert.ok(html.includes(text),text);
  assert.match(html, /<svg[^>]+class="ra-chart"/);
  assert.equal((html.match(/<polyline/g)||[]).length,3);
  assert.match(html,/data-act="recall-filter" data-key="client" data-value="antigravity"/);
  assert.match(html,/data-act="open-recall-chain" data-id="37"/);
  assert.match(html,/data-act="recall-more" data-before="37"/);
  assert.match(html,/匹配度 75%/);
  assert.match(html,/data-act="rate-delivery"/);
  E.applyAction('recall-board',{tab:'noise'});
  const noise = E.views['recall-analytics']();
  assert.match(noise,/反复曝光的旧规则/);
  assert.match(noise,/data-key="noteId" data-value="n-3">筛选明细/);
});
test('empty live cohorts never use sandbox data and distinguish zero from unmeasured rates', () => {
  const E = createClient();
  E.demoRecallAnalytics = () => { throw new Error('sandbox data accessed in live mode'); };
  E.state.liveRecallAnalytics = {funnel:{}, traces:{items:[],total_matching:0}};
  const html = E.views['recall-analytics']();
  assert.match(html,/真帮到率<\/h3><strong>—<\/strong><span>0 \/ 0/);
  assert.match(html,/当前条件下没有召回记录/);
  assert.doesNotMatch(html,/68\.5%|87\.5%|沙盒演示|NaN|Infinity/);
  E.state.liveRecallAnalytics = null;
  assert.match(E.views['recall-analytics'](),/暂未取得召回统计/);
});
test('five-step drawer renders escaped local dialogue and highlights the evidence line, with calibration at step five', () => {
  const E = createClient();
  const chain = {
    impression:row,experience:row,receipt:{...row,delivery_id:'rcpt-37',delivery_evidence:{status:'injected'},latency_ms:1000},
    dialogue:{permitted:true,available:true,evidence_lines:[8],messages:[
      {line:7,role:'user',text:'订单有几件？'},{line:8,role:'assistant',text:'<已核对> 25 件'}
    ]},outcome:row
  };
  const html = E.renderRecallChainDrawer(chain,false);
  for (const part of ['触发与匹配','注入的完整经验正文','送达回执与耗时','当轮对话现场摘录','实效判定与原地人工校准',
    '1000 ms','rcpt-37','逐单核对订单行','从明细合计件数','订单有几件？','&lt;已核对&gt; 25 件','智能体主动回报',
    '件数吻合','去历史会话看完整上下文 →','data-act="ai-review-delivery"','data-act="rate-delivery"']) assert.ok(html.includes(part),part);
  assert.match(html,/class="ra-message ra-evidence"><strong>AI 回复<\/strong><small>第 8 行/);
  assert.match(html,/data-note-input="recall-chain-note-37"/);
  E.state.libraryCtx = 'bob';
  E.state.liveRecallAnalytics = {...data(),is_owner:false,scope:'library'};
  const foreign = E.views['recall-analytics']();
  assert.match(foreign,/data-scope="my_agent"[^>]+disabled/);
  assert.doesNotMatch(foreign,/data-act="rate-delivery"|data-act="ai-review-delivery"/);
  chain.dialogue.permitted = false;
  const denied = E.renderRecallChainDrawer(chain,false);
  assert.match(denied,/没有读取这段历史对话的权限/);
  assert.doesNotMatch(denied,/订单有几件|已核对&gt;|open-delivery-session|rate-delivery|ai-review-delivery/);
});
test('API serializes the cohort filters, appends only trace pages, and rereads the open chain after each verdict change', async () => {
  const requests = [], drawerBody = {innerHTML:''};
  let reason = 'agent_explicit_report';
  const E = createClient(async (url, init) => {
    const u = new URL(url, 'http://fixture');
    const endpoint = u.pathname.replace('/api/console-v2/', '');
    const body = init.body ? JSON.parse(init.body) : null;
    requests.push({endpoint, params:Object.fromEntries(u.searchParams), method:init.method, body});
    const success = payload => ({status:200, json:async () => ({ok:true,...payload})});
    if (endpoint === 'experience-deliveries/feedback' || endpoint === 'experience-deliveries/ai-review') {
      reason = endpoint.endsWith('/feedback') ? 'owner_manual_feedback' : 'llm_semantic_review';
      return success({item:{...row,reason}});
    }
    if (endpoint === 'recall-analytics/chain') {
      return success({chain:{impression:row,experience:row,receipt:row,dialogue:{permitted:false},outcome:{...row,reason}}});
    }
    if (endpoint !== 'recall-analytics') throw new Error('unexpected request '+endpoint);
    const page = data();
    if (u.searchParams.get('before_id')) page.traces = {items:[{...row,id:24}],total_matching:2,next_before_id:null};
    return success(page);
  },drawerBody);
  E.renderAll = () => {};
  E.openDrawer = (_title,html) => { drawerBody.innerHTML = html; };
  E.state.recallFilters = {days:'7',client:'antigravity',channel:'session-start',project:'门店',category:'业务经验',verdict:'helpful',noteId:'n-2',q:'订单 & 件数'};
  await E.api.loadRecallAnalytics();
  assert.deepEqual(requests[0].params,{
    days:'7',client:'antigravity',channel:'session-start',project:'门店',category:'业务经验',verdict:'helpful',q:'订单 & 件数',
    note_id:'n-2',owner_id:'alice',scope:'my_agent'
  });
  await E.api.loadRecallAnalytics({beforeId:37});
  assert.equal(requests[1].params.before_id,'37');
  assert.deepEqual(Array.from(E.state.liveRecallAnalytics.traces.items,r=>r.id),[37,24]);
  assert.equal(E.state.liveRecallAnalytics.traces.total_matching,2);
  assert.equal(E.state.liveRecallAnalytics.funnel.delivered_total,8);
  await E.openL3Drawer('open-recall-chain',{id:37});
  assert.match(drawerBody.innerHTML,/智能体主动回报/);
  const calibrated = await E.api.submitDeliveryFeedback(37,'helpful','已核实');
  assert.equal(calibrated.ok,true);
  assert.match(drawerBody.innerHTML,/本人人工校准/);
  const updated = await E.api.aiReviewDelivery(37,true);
  assert.equal(updated.ok,true);
  assert.match(drawerBody.innerHTML,/AI 语义复核/);
  assert.deepEqual(requests.slice(3).map(r=>r.endpoint),[
    'experience-deliveries/feedback','recall-analytics','recall-analytics/chain',
    'experience-deliveries/ai-review','recall-analytics','recall-analytics/chain'
  ]);
  assert.deepEqual(requests[3].body,{owner_id:'alice',impression_id:37,verdict:'helpful',note:'已核实'});
  assert.deepEqual(requests[6].body,{owner_id:'alice',impression_id:37,force:true});
  assert.equal(requests[8].params.impression_id,'37');
});

test('sso-session cleanState preserves recallFilters defaults and recallScope under HTTP mode', () => {
  const ctx = vm.createContext({
    console,
    setTimeout,
    clearTimeout,
    setInterval: () => 0,
    clearInterval: () => {},
    addEventListener: () => {},
    location: { protocol: 'http:', origin: 'http://127.0.0.1:9377', pathname: '/v2/', search: '', hash: '#recall-analytics' },
    sessionStorage: { getItem: () => null, setItem: () => {} },
    fetch: async () => json(200, { ok: true }),
  });
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
  for (const [, raw] of html.matchAll(/<script src="([^"]+)"/g)) {
    const file = raw.split('?')[0];
    vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), ctx, { filename: file });
  }
  const E = ctx.EvolvMemV2;
  assert.equal(E.state.recallScope, 'my_agent');
  assert.equal(E.state.recallFilters.days, '30');
  assert.equal(E.state.recallFilters.client, 'all');
  assert.equal(E.state.recallBoardTab, 'helpful');
});
