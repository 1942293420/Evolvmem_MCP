const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');
function createClient(fetchImpl, drawerBody, documentOverride) {
  const context = vm.createContext({fetch:fetchImpl, console, setTimeout, clearTimeout, location: {protocol:'http:', hash:'#recall-analytics', pathname:'/v2/'}});
  const index = fs.readFileSync(path.join(assets,'index.html'),'utf8');
  for (const [, src] of index.matchAll(/<script src="([^"]+)"/g)) {
    const file = src.split('?')[0];
    if (!file.endsWith('sso-session.js')) vm.runInContext(fs.readFileSync(path.join(assets,file),'utf8'),context,{filename:file});
  }
  if (documentOverride) context.document = documentOverride;
  else if (drawerBody) context.document = {getElementById: id => id === 'drawer-body' ? drawerBody : null};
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
  ]) assert.match(html,new RegExp('>'+label+'<\\/(?:h3|span)><strong>'+percentage+'</strong><span>'+ratio));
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
  assert.match(html,/真帮到率<\/(?:h3|span)><strong>—<\/strong><span>0 \/ 0/);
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
const attrs = tag => Object.fromEntries(Array.from(tag.matchAll(/([\w-]+)="([^"]*)"/g), m => [m[1], m[2]]));
function stageButtons(html, className) {
  return Array.from(html.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g), m => ({...attrs(m[1]), content:m[2]}))
    .filter(b => (b.class || '').split(/\s+/).includes(className));
}
test('all five stage cards, nine source and footnote chips, and six KPI cards open the correct buckets', () => {
  const E = createClient();
  E.state.liveRecallAnalytics = {...data(), verification_sources:{
    owner_manual_feedback:1, agent_explicit_report:2, archive_rule:1, llm_semantic_review:2, pending_unknown:2
  }};
  const html = E.views['recall-analytics']();
  const stages = stageButtons(html,'ra-stage-btn');
  assert.deepEqual(stages.map(b => b['data-stage']), ['recalled','delivered','evaluated','adopted','helpful']);
  for (const b of stages) {
    assert.equal(b.type,'button');
    assert.equal(b['data-act'],'open-recall-stage');
    assert.ok(b['aria-label'], 'accessible stage name');
    assert.match(b.content,/查看明细 →/);
    assert.ok(b['data-title']);
  }
  const chips = stageButtons(html,'ra-chip-btn');
  assert.equal(chips.length,9);
  assert.deepEqual(chips.filter(b => !b['data-source']).map(b => b['data-stage']), ['offered_only','unknown','unused','legacy_unverified']);
  assert.deepEqual(chips.filter(b => b['data-source']).map(b => b['data-source']),
    ['owner_manual_feedback','agent_explicit_report','archive_rule','llm_semantic_review','pending_unknown']);
  assert.ok(chips.filter(b => b['data-source']).every(b => b['data-stage'] === 'delivered'));
  for (const b of chips) {
    assert.equal(b.type,'button');
    assert.equal(b['data-act'],'open-recall-stage');
    assert.ok(b['data-title']);
  }
  const kpis = stageButtons(html,'ra-kpi-btn');
  assert.deepEqual(kpis.map(b => b['data-stage']), ['helpful','adopted','delivered','evaluated','unused','recalled']);
  for (const b of kpis) {
    assert.equal(b.type,'button');
    assert.equal(b['data-act'],'open-recall-stage');
    assert.ok(b['data-title']);
  }
  const verdictOptions = html.match(/<select id="recall-f-verdict"[^>]*>([\s\S]*?)<\/select>/)[1];
  for (const verdict of ['recalled','delivered','evaluated','unused','legacy_unverified'])
    assert.ok(verdictOptions.includes('value="'+verdict+'"'), verdict);
});

function fixtureResponse(payload) { return {status:200,json:async () => ({ok:true,...payload})}; }
function nextTick() { return new Promise(resolve => setImmediate(resolve)); }
async function until(condition, message) {
  for (let i=0; i<50; i++) {
    if (condition()) return;
    await nextTick();
  }
  assert.fail(message || 'asynchronous drawer update did not finish');
}
test('stage drawer inherits page filters, keeps funnel intact, and preserves the stage on five-step chain back navigation', async () => {
  const requests = [], drawerBody = {innerHTML:''};
  const detail = {...row, category:'业务经验', solution:'<核验> '+ '逐单比较订单行。'.repeat(50), note:'<完整> 件数吻合'};
  let finishStage;
  const E = createClient(async (url, init) => {
    const u = new URL(url,'http://fixture'), endpoint = u.pathname.replace('/api/console-v2/','');
    requests.push({endpoint,params:Object.fromEntries(u.searchParams)});
    if (endpoint === 'recall-analytics/chain') return fixtureResponse({chain:{impression:detail,experience:detail,receipt:detail,dialogue:{permitted:true},outcome:detail}});
    const page = {...data(),traces:{items:[detail],total_matching:73,next_before_id:37}};
    return new Promise(resolve => { finishStage = () => resolve(fixtureResponse(page)); });
  },drawerBody);
  E.renderAll = () => {};
  E.openDrawer = (_title,html) => {drawerBody.innerHTML = html;};
  E.state.liveRecallAnalytics = data();
  E.state.recallFilters = {days:'30',client:'all',channel:'all',project:'门店',category:'业务经验',verdict:'all',noteId:'n-2',q:''};
  const original = E.views['recall-analytics']();
  const pending = E.openL3Drawer('open-recall-stage',{stage:'delivered',source:'agent_explicit_report',title:'智能体回报'});
  assert.match(drawerBody.innerHTML,/正在读取该阶段详细数据/);
  assert.equal(E.views['recall-analytics'](),original);
  await until(() => typeof finishStage === 'function','stage request was not made');
  finishStage();
  await pending;
  assert.deepEqual(requests[0].params,{days:'30',client:'all',channel:'all',project:'门店',category:'业务经验',
    verdict:'delivered',note_id:'n-2',owner_id:'alice',scope:'my_agent',source:'agent_explicit_report',limit:'50'});
  const html = drawerBody.innerHTML;
  for (const part of ['ra-stage-drawer','智能体回报','共 73 条','30天','我的 AI 召回实效','Antigravity (反重力)',
    '按会话归档识别','chat-model','会话启动','门店','sid-1','核对订单件数','业务经验','匹配度 75%',
    '&lt;核验&gt;','从明细合计件数','&lt;完整&gt; 件数吻合','智能体主动回报','recall-stage-note-37',
    '2026-12-02','16:12','data-act="rate-delivery"','data-act="ai-review-delivery"','data-act="recall-stage-more"','data-act="recall-apply-stage-filter"'])
    assert.ok(html.includes(part),part);
  assert.match(html,/<details\b/);
  assert.match(html,/class="ra-status"/);
  assert.match(html,/data-act="open-recall-chain" data-id="37" data-from-stage="1"/);
  assert.match(html,/id="recall-stage-q"/);
  assert.doesNotMatch(html,/<核验>|<完整>/);
  const stage = E.state.recallStageDrawer;
  await E.openL3Drawer('open-recall-chain',{id:'37',fromStage:'1'});
  assert.match(drawerBody.innerHTML,/← 返回「智能体回报」详细数据/);
  assert.match(drawerBody.innerHTML,/class="ra-chain"/);
  assert.equal(E.state.recallStageDrawer,stage);
  E.applyAction('recall-stage-back',{});
  assert.equal(E.state.selectedRecallChainId,null);
  assert.match(drawerBody.innerHTML,/class="ra-stage-drawer"/);
  assert.match(drawerBody.innerHTML,/共 73 条/);
  assert.equal(requests.length,2,'returning to the cached stage needs no additional request');
  assert.equal(E.views['recall-analytics'](),original);
  E.closeDrawer();
  assert.equal(E.state.recallStageDrawer,null);
  await E.openL3Drawer('open-recall-chain',{id:'37'});
  assert.doesNotMatch(drawerBody.innerHTML,/data-act="recall-stage-back"/);
});

test('stage subfilters, search debounce, pagination and feedback refresh stay in the drawer; apply syncs to main table', async () => {
  const requests = [], drawerBody = {innerHTML:''}, listeners = {};
  let reason = 'agent_explicit_report', note = '件数吻合', scrollCount = 0;
  // Capture event handlers without a real browser/DOM so this tests the registered listener too.
  const ctxDocument = {
    getElementById: id => id === 'drawer-body' ? drawerBody : id === 'recall-traces' ? {scrollIntoView(){scrollCount++;}} : null,
    querySelector: () => null,
    addEventListener: (event, fn) => {(listeners[event] ||= []).push(fn);}
  };
  const E = createClient(async (url, init) => {
    const u = new URL(url,'http://fixture'), endpoint = u.pathname.replace('/api/console-v2/','');
    const params = Object.fromEntries(u.searchParams);
    requests.push({endpoint,params,body:init.body ? JSON.parse(init.body) : null});
    const updated = {...row,reason,note,verification_source:reason};
    if (endpoint === 'experience-deliveries/feedback' || endpoint === 'experience-deliveries/ai-review') {
      reason = endpoint.endsWith('/feedback') ? 'owner_manual_feedback' : 'llm_semantic_review';
      note = endpoint.endsWith('/feedback') ? '人工确认的件数' : 'AI 复核确认采用';
      return fixtureResponse({item:{...updated,reason,note,verification_source:reason}});
    }
    if (endpoint === 'recall-analytics/chain') return fixtureResponse({chain:{impression:updated,experience:updated,receipt:updated,dialogue:{permitted:false},outcome:updated}});
    assert.equal(endpoint,'recall-analytics');
    const page = data();
    page.by_client.push({key:'codex',...funnel});
    page.by_channel.push({key:'mcp',...funnel});
    page.traces = params.before_id ?
      {items:[{...updated,id:24,problem:'更早的核对记录'}],total_matching:2,next_before_id:null} :
      {items:[updated],total_matching:2,next_before_id:37};
    return fixtureResponse(page);
  },drawerBody,ctxDocument);
  E.renderAll = () => {};
  E.openDrawer = (_title, html) => {drawerBody.innerHTML = html;};
  E.state.liveRecallAnalytics = data();
  E.bindAttributionWorkbenchDnD = () => {};
  E.bindProjectManagerEvents = () => {};
  E.bindProjectSessionModalEvents = () => {};
  E.bindEvents();
  const stageButton = {id:'',tagName:'BUTTON',dataset:{stage:'helpful',title:'实测真正帮到'},
    closest: () => stageButton,getAttribute: () => 'open-recall-stage'};
  for (const fn of listeners.click) fn({target:stageButton});
  await until(() => E.state.recallStageDrawer?.data && !E.state.recallStageDrawer.loading);
  E.applyAction('recall-stage-subfilter',{key:'client',value:'codex'});
  await until(() => E.state.recallStageDrawer?.client === 'codex' && !E.state.recallStageDrawer.loading &&
    requests.some(r => r.params.client === 'codex'),'client drill-down not loaded');
  const pill = stageButtons(drawerBody.innerHTML,'ra-chip-btn').find(b=>b['data-key']==='client' && b['data-value']==='codex') ||
    Array.from(drawerBody.innerHTML.matchAll(/<button\b([^>]*)>/g),m=>attrs(m[1])).find(b=>b['data-key']==='client' && b['data-value']==='codex');
  assert.equal(pill?.['aria-pressed'],'true');
  E.applyAction('recall-stage-subfilter',{key:'channel',value:'mcp'});
  await until(() => requests.some(r => r.params.client === 'codex' && r.params.channel === 'mcp') && !E.state.recallStageDrawer.loading);
  const countBeforeSearch = requests.length;
  for (const fn of listeners.input) fn({target:{id:'recall-stage-q',value:'核对'}});
  for (const fn of listeners.input) fn({target:{id:'recall-stage-q',value:'核对订单'}});
  assert.equal(requests.length,countBeforeSearch,'typing should be debounced');
  await new Promise(resolve => setTimeout(resolve,400));
  await until(() => requests.length > countBeforeSearch && !E.state.recallStageDrawer.loading);
  assert.equal(requests.length,countBeforeSearch+1);
  assert.equal(requests.at(-1).params.q,'核对订单');
  assert.equal(E.state.recallFilters.q,'','drawer does not change the main query');
  E.applyAction('recall-stage-more',{before:'37'});
  await until(() => E.state.recallStageDrawer.data.traces.items.length === 2);
  assert.equal(requests.at(-1).params.before_id,'37');
  assert.deepEqual(Array.from(E.state.recallStageDrawer.data.traces.items,r=>r.id),[37,24]);
  assert.match(drawerBody.innerHTML,/更早的核对记录/);
  assert.doesNotMatch(drawerBody.innerHTML,/data-act="recall-stage-more"/);
  assert.equal(E.state.liveRecallAnalytics.traces.items.length,1);
  assert.deepEqual(await E.api.submitDeliveryFeedback(37,'helpful','人工确认的件数').then(r=>r.ok),true);
  assert.match(drawerBody.innerHTML,/人工确认的件数/);
  assert.match(drawerBody.innerHTML,/本人人工校准/);
  assert.deepEqual(Array.from(E.state.recallStageDrawer.data.traces.items,r=>r.id),[37,24]);
  await E.openL3Drawer('open-recall-chain',{id:'37',fromStage:'1'});
  assert.equal((await E.api.aiReviewDelivery(37,true)).ok,true);
  assert.match(drawerBody.innerHTML,/AI 复核确认采用/);
  assert.match(drawerBody.innerHTML,/data-act="recall-stage-back"/);
  E.applyAction('recall-stage-back',{});
  assert.match(drawerBody.innerHTML,/AI 复核确认采用/);
  assert.match(drawerBody.innerHTML,/AI 语义复核/);
  assert.deepEqual(Array.from(E.state.recallStageDrawer.data.traces.items,r=>r.id),[37,24]);
  E.applyAction('recall-stage-subfilter',{key:'reset',value:''});
  await until(() => !E.state.recallStageDrawer.loading && E.state.recallStageDrawer.client === '' &&
    E.state.recallStageDrawer.channel === '' && E.state.recallStageDrawer.q === '');
  assert.equal(requests.at(-1).params.client,'all');
  assert.equal(requests.at(-1).params.channel,'all');
  E.applyAction('recall-apply-stage-filter',{});
  await until(() => scrollCount > 0,'main table not scrolled into view');
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.state.recallFilters.verdict,'helpful');
  assert.ok(requests.some(r => r.endpoint === 'recall-analytics' && r.params.verdict === 'helpful' && !r.params.limit));
});
test('sandbox stage and source queries return filtered demo entries without live network calls and drawer controls respect read-only mode', async () => {
  const E = createClient(() => {throw new Error('sandbox must not fetch network data');});
  E.state.apiMode='sandbox';
  const fixture = E.demoRecallAnalytics().traces.items[0];
  assert.ok(fixture);
  const included = await E.api.fetchRecallStage({stage:'delivered',source:'owner_manual_feedback'});
  assert.equal(included.traces.total_matching,1);
  assert.equal(included.traces.items[0].verification_source,'owner_manual_feedback');
  for (const opts of [{stage:'offered_only'},{stage:'legacy_unverified'},{stage:'delivered',source:'pending_unknown'},
    {stage:'delivered',client:'codex'},{stage:'helpful',channel:'mcp'},{stage:'helpful',q:'不匹配的关键词'}])
    assert.equal((await E.api.fetchRecallStage(opts)).traces.total_matching,0,JSON.stringify(opts));
  for (const stage of ['recalled','evaluated','adopted','helpful'])
    assert.equal((await E.api.fetchRecallStage({stage})).traces.total_matching,1,stage);
  E.state.recallFilters.q='不匹配的主页面搜索';
  assert.equal((await E.api.fetchRecallStage({stage:'helpful'})).traces.total_matching,0);
  assert.equal((await E.api.fetchRecallStage({stage:'helpful',q:''})).traces.total_matching,1,
    'explicitly clearing the drill-down search overrides the inherited query');
  E.state.recallFilters.q='';
  E.state.apiMode='live';
  E.state.libraryCtx='bob';
  const html = E.renderRecallStageDrawer({open:true,stage:'helpful',title:'实测真正帮到',client:'',channel:'',q:'',
    data:data(),loading:false});
  assert.doesNotMatch(html,/data-act="rate-delivery"|data-act="ai-review-delivery"/);
  assert.match(html,/data-act="open-recall-chain"/);
});
test('a late stage response cannot resurrect a closed drawer or overwrite a newer stage', async () => {
  const drawerBody = {innerHTML:''}, pending = new Map();
  const E = createClient(url => {
    const stage = new URL(url,'http://fixture').searchParams.get('verdict');
    return new Promise(resolve => pending.set(stage,resolve));
  },drawerBody);
  E.renderAll = () => {};
  E.openDrawer = (_title,html) => {drawerBody.innerHTML = html;};
  E.state.liveRecallAnalytics = data();
  const old = E.openL3Drawer('open-recall-stage',{stage:'recalled',title:'检索命中'});
  const current = E.openL3Drawer('open-recall-stage',{stage:'helpful',title:'实测真正帮到'});
  await until(() => pending.has('recalled') && pending.has('helpful'));
  pending.get('helpful')(fixtureResponse({...data(),traces:{items:[row],total_matching:1,next_before_id:null}}));
  await current;
  assert.match(drawerBody.innerHTML,/实测真正帮到/);
  pending.get('recalled')(fixtureResponse({...data(),traces:{items:[],total_matching:0,next_before_id:null}}));
  await old;
  assert.equal(E.state.recallStageDrawer.stage,'helpful');
  assert.match(drawerBody.innerHTML,/共 1 条/);
  const closing = E.openL3Drawer('open-recall-stage',{stage:'evaluated',title:'已完成归因核验'});
  await until(() => pending.has('evaluated'));
  E.closeDrawer();
  const closedHtml = drawerBody.innerHTML;
  pending.get('evaluated')(fixtureResponse(data()));
  await closing;
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(drawerBody.innerHTML,closedHtml);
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
