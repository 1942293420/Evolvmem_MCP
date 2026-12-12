const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');
function createClient(fetchImpl, documentOverride) {
  const context = vm.createContext({fetch:fetchImpl, console, setTimeout, clearTimeout, location: {protocol:'http:', hash:'#recall-analytics', pathname:'/v2/'}});
  const index = fs.readFileSync(path.join(assets,'index.html'),'utf8');
  for (const [, src] of index.matchAll(/<script src="([^"]+)"/g)) {
    const file = src.split('?')[0];
    if (!file.endsWith('sso-session.js')) vm.runInContext(fs.readFileSync(path.join(assets,file),'utf8'),context,{filename:file});
  }
  if (documentOverride) context.document = documentOverride;
  const E = context.EvolvMemV2;
  E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'alice';
  E.state.route = 'recall-analytics';
  return E;
}
function createRecallWorkspace(fetchImpl) {
  const listeners = {};
  const classList = () => {
    const values = new Set();
    return {
      contains: v => values.has(v), add: v => values.add(v), remove: v => values.delete(v),
      toggle(v, force = !values.has(v)) { if (force) values.add(v); else values.delete(v); return force; }
    };
  };
  const modalBody = {innerHTML:''}, modalTitle = {textContent:''};
  const modalBackdrop = {classList:classList(),querySelector:()=>null};
  const drawerBackdrop = {classList:classList(),querySelector:()=>null};
  const drawerBody = {innerHTML:''}, drawerTitle = {textContent:''};
  let markup = '', stageView = null, stageScroll = null, search = null, scrollCount = 0;
  function replaceSearch(html) {
    if (search) {
      search.isConnected = false;
      if (doc.activeElement === search) doc.activeElement = null;
    }
    search = html.includes('id="recall-stage-q"') ? {
      id:'recall-stage-q',tagName:'INPUT',isConnected:true,selectionStart:0,selectionEnd:0,
      getClientRects:()=>[{}],focus(){doc.activeElement = this;},
      setSelectionRange(start,end){this.selectionStart=start;this.selectionEnd=end;}
    } : null;
  }
  function makeStage(html) {
    return {
      id:'ra-stage-view',
      get innerHTML(){return html;},
      set innerHTML(value){html=value;replaceSearch(value);if(stageScroll)stageScroll.scrollTop=0;},
      setAttribute(){},removeAttribute(){},
      querySelector(selector){return selector === '#recall-stage-q' ? search : null;}
    };
  }
  const main = {
    id:'workspace-main',dataset:{},classList:classList(),
    contains: el => el != null && el === search,
    get innerHTML(){return markup;},
    set innerHTML(html){
      markup=html;
      stageScroll=html.includes('class="stage-scroll"') ? {scrollTop:0} : null;
      stageView=html.includes('id="ra-stage-view"') ? makeStage(html) : null;
      replaceSearch(html);
    },
    querySelector: selector => selector === '.stage-scroll' ? stageScroll : selector === '#ra-stage-view' ? stageView : null,
    querySelectorAll:()=>[]
  };
  const doc = {
    activeElement:null,documentElement:{classList:classList(),setAttribute(){}},
    getElementById(id) {
      return ({
        'workspace-main':main,'ra-stage-view':stageView,'recall-stage-q':search,
        'drawer-backdrop':drawerBackdrop,'drawer-body':drawerBody,'drawer-title':drawerTitle,
        'modal-backdrop':modalBackdrop,'modal-body':modalBody,'modal-title':modalTitle,
        'recall-traces': markup.includes('id="recall-traces"') ? {scrollIntoView(){scrollCount++;}} : null
      })[id] || null;
    },
    querySelector: selector => main.querySelector(selector),
    querySelectorAll:()=>[],
    addEventListener(event,fn){(listeners[event] ||= []).push(fn);}
  };
  const E = createClient(fetchImpl,doc);
  const openDrawer = E.openDrawer;
  let drawerCalls = 0, modalCalls = 0;
  // Keep actual overlay behavior enabled, and guard against any drawer invocation.
  E.openDrawer = (...args) => {drawerCalls++;return openDrawer(...args);};
  const openModal = E.openModal;
  E.openModal = (...args) => {modalCalls++;return openModal(...args);};
  E.bindAttributionWorkbenchDnD = () => {};
  E.bindProjectManagerEvents = () => {};
  E.bindProjectSessionModalEvents = () => {};
  E.bindEvents();
  const emit = (event,payload) => {for (const fn of listeners[event] || []) fn(payload);};
  const click = (act,dataset={}) => {
    const button = {id:'',tagName:'BUTTON',dataset,closest:()=>button,getAttribute:()=>act};
    emit('click',{target:button});
  };
  return {
    E,doc,emit,click,main,modalBody,modalTitle,modalBackdrop,drawerBackdrop,
    get stageHtml(){return stageView?.innerHTML || '';},
    get scroll(){return stageScroll;},get search(){return search;},
    get drawerCalls(){return drawerCalls;},get modalCalls(){return modalCalls;},
    get scrollCount(){return scrollCount;}
  };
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
test('five-step modal renders escaped local dialogue and highlights the evidence line, with calibration at step five', () => {
  const E = createClient();
  const chain = {
    impression:row,experience:row,receipt:{...row,delivery_id:'rcpt-37',delivery_evidence:{status:'injected'},latency_ms:1000},
    dialogue:{permitted:true,available:true,evidence_lines:[8],messages:[
      {line:7,role:'user',text:'订单有几件？'},{line:8,role:'assistant',text:'<已核对> 25 件'}
    ]},outcome:row
  };
  const html = E.renderRecallChainDrawer(chain,false);
  assert.match(html,/class="ra-chain-modal"/);
  assert.match(html,/class="ra-chain-grid"/);
  const left = html.indexOf('ra-chain-col-left'), right = html.indexOf('ra-chain-col-right');
  assert.ok(left >= 0 && right > left);
  for (const title of ['触发与匹配','注入的完整经验正文','送达回执与耗时','实效判定与原地人工校准']) {
    const at = html.indexOf(title);
    assert.ok(at > left && at < right,title+' must be in left column');
  }
  assert.ok(html.indexOf('当轮对话现场摘录') > right);
  assert.ok(html.indexOf('去历史会话看完整上下文 →') > right);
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
  const requests = [];
  let reason = 'agent_explicit_report';
  const ui = createRecallWorkspace(async (url, init) => {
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
    if (endpoint === 'recall-tuning') return success({can_edit:false});
    if (endpoint !== 'recall-analytics') throw new Error('unexpected request '+endpoint);
    const page = data();
    if (u.searchParams.get('before_id')) page.traces = {items:[{...row,id:24}],total_matching:2,next_before_id:null};
    return success(page);
  });
  const {E,modalBody,modalBackdrop} = ui;
  E.state.recallFilters = {days:'7',client:'antigravity',channel:'session-start',project:'门店',category:'业务经验',verdict:'helpful',noteId:'n-2',q:'订单 & 件数'};
  await E.api.loadRecallAnalytics();
  assert.deepEqual(requests[0].params,{
    days:'7',client:'antigravity',channel:'session-start',project:'门店',category:'业务经验',verdict:'helpful',q:'订单 & 件数',
    note_id:'n-2',owner_id:'alice',scope:'my_agent'
  });
  await E.api.loadRecallAnalytics({beforeId:37});
  assert.deepEqual(requests.map(r=>r.endpoint),['recall-analytics','recall-tuning','recall-analytics']);
  assert.equal(requests[2].params.before_id,'37');
  assert.deepEqual(Array.from(E.state.liveRecallAnalytics.traces.items,r=>r.id),[37,24]);
  assert.equal(E.state.liveRecallAnalytics.traces.total_matching,2);
  assert.equal(E.state.liveRecallAnalytics.funnel.delivered_total,8);
  await E.openL3Drawer('open-recall-chain',{id:37});
  assert.match(modalBody.innerHTML,/智能体主动回报/);
  assert.match(modalBody.innerHTML,/class="ra-chain-modal"/);
  assert.match(modalBody.innerHTML,/class="ra-chain-grid"/);
  assert.equal(ui.modalCalls,1);
  assert.equal(ui.drawerCalls,0);
  assert.ok(modalBackdrop.classList.contains('open'));
  assert.ok(!ui.drawerBackdrop.classList.contains('open'));
  const calibrated = await E.api.submitDeliveryFeedback(37,'helpful','已核实');
  assert.equal(calibrated.ok,true);
  assert.match(modalBody.innerHTML,/本人人工校准/);
  const updated = await E.api.aiReviewDelivery(37,true);
  assert.equal(updated.ok,true);
  assert.match(modalBody.innerHTML,/AI 语义复核/);
  assert.deepEqual(requests.slice(4).map(r=>r.endpoint),[
    'experience-deliveries/feedback','recall-analytics','recall-tuning','recall-analytics/chain',
    'experience-deliveries/ai-review','recall-analytics','recall-tuning','recall-analytics/chain'
  ]);
  assert.deepEqual(requests[4].body,{owner_id:'alice',impression_id:37,verdict:'helpful',note:'已核实'});
  assert.deepEqual(requests[8].body,{owner_id:'alice',impression_id:37,force:true});
  assert.equal(requests[11].params.impression_id,'37');
  assert.equal(ui.drawerCalls,0);
  assert.equal(ui.modalCalls,3);
  E.closeModal();
  assert.equal(E.state.selectedRecallChainId,null);
  assert.equal(E.state.recallChainDetail,null);
  assert.equal(E.state.recallChainLoading,false);
  assert.ok(!modalBackdrop.classList.contains('open'));
  delete E.state.recallFilters.days;
  await E.api.loadRecallAnalytics();
  assert.equal(requests.filter(r=>r.endpoint==='recall-analytics').at(-1).params.days,'30','absent day filter must retain the default query period');
});
const attrs = tag => Object.fromEntries(Array.from(tag.matchAll(/([\w-]+)="([^"]*)"/g), m => [m[1], m[2]]));
function stageButtons(html, className) {
  return Array.from(html.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g), m => ({...attrs(m[1]), content:m[2]}))
    .filter(b => (b.class || '').split(/\s+/).includes(className));
}
test('all five stage cards, nine source and footnote chips, and six KPI cards open the correct buckets in-page', async () => {
  const requests = [];
  const ui = createRecallWorkspace(async url => {
    requests.push(new URL(url,'http://fixture').searchParams);
    return fixtureResponse(data());
  });
  const {E} = ui;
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
  E.renderAll();
  for (const b of [...stages,...chips,...kpis]) {
    ui.click(b['data-act'],{stage:b['data-stage'],source:b['data-source'] || '',title:b['data-title']});
    assert.equal(E.state.recallStageDrawer.stage,b['data-stage']);
    assert.equal(E.state.recallStageDrawer.source,b['data-source'] || '');
    await until(()=>!E.state.recallStageDrawer.loading);
    assert.match(ui.stageHtml,/<table class="ra-drill-table"/);
    assert.equal(requests.at(-1).get('verdict'),b['data-stage']);
    assert.equal(requests.at(-1).get('source'),b['data-source'] || null);
    assert.equal(ui.drawerCalls,0);
    assert.ok(!ui.drawerBackdrop.classList.contains('open'));
    assert.equal(ui.modalCalls,0);
    ui.click('close-recall-stage');
    assert.equal(E.views['recall-analytics'](),html);
  }
  assert.equal(requests.length,20);
});

function fixtureResponse(payload) { return {status:200,json:async () => ({ok:true,...payload})}; }
function nextTick() { return new Promise(resolve => setImmediate(resolve)); }
async function until(condition, message) {
  for (let i=0; i<50; i++) {
    if (condition()) return;
    await nextTick();
  }
  assert.fail(message || 'asynchronous view update did not finish');
}
test('stage view inherits cohort filters, quick-switches with overview counts, and opens a modal without losing the stage', async () => {
  const requests = [];
  const detail = {...row, category:'业务经验', solution:'<核验> '+ '逐单比较订单行。'.repeat(50),
    note:'<完整> 件数吻合', verification_source:'agent_explicit_report', review_model:'review-model'};
  let finishStage, holdStage = true;
  const ui = createRecallWorkspace(async (url, init) => {
    const u = new URL(url,'http://fixture'), endpoint = u.pathname.replace('/api/console-v2/','');
    requests.push({endpoint,params:Object.fromEntries(u.searchParams)});
    if (endpoint === 'recall-analytics/chain') return fixtureResponse({chain:{impression:detail,experience:detail,receipt:detail,dialogue:{permitted:true},outcome:detail}});
    const page = {...data(),funnel:{recalled_total:99,delivered_total:77},
      verification_sources:{agent_explicit_report:73},traces:{items:[detail],total_matching:73,next_before_id:37}};
    if (holdStage) return new Promise(resolve => { finishStage = () => resolve(fixtureResponse(page)); });
    return fixtureResponse(page);
  });
  const {E,modalBody,modalBackdrop} = ui;
  E.state.liveRecallAnalytics = {...data(), verification_sources:{
    owner_manual_feedback:1, agent_explicit_report:2, archive_rule:1, llm_semantic_review:2, pending_unknown:2
  }};
  E.state.recallFilters = {days:'30',client:'all',channel:'all',project:'门店',category:'业务经验',verdict:'all',noteId:'n-2',q:''};
  const original = E.views['recall-analytics']();
  E.renderAll();
  ui.scroll.scrollTop = 235;
  const pending = E.openL3Drawer('open-recall-stage',{stage:'delivered',source:'agent_explicit_report',title:'智能体回报'});
  assert.match(ui.stageHtml,/正在读取该阶段详细数据/);
  assert.match(E.views['recall-analytics'](),/class="ra-page ra-stage-view" id="ra-stage-view"/);
  assert.equal(E.state.recallStageDrawer.overviewScrollTop,235);
  assert.equal(ui.drawerCalls,0);
  assert.ok(!ui.drawerBackdrop.classList.contains('open'));
  await until(() => typeof finishStage === 'function','stage request was not made');
  finishStage();
  await pending;
  holdStage = false;
  assert.deepEqual(requests[0].params,{days:'30',client:'all',channel:'all',project:'门店',category:'业务经验',
    verdict:'delivered',note_id:'n-2',owner_id:'alice',scope:'my_agent',source:'agent_explicit_report',limit:'50'});
  const html = ui.stageHtml;
  assert.match(E.views['recall-analytics'](),/<table class="ra-drill-table"/);
  for (const part of ['ra-stage-topbar','ra-stage-tabs','ra-drill-toolbar','ra-drill-table','智能体回报','共 73 条',
    '← 返回召回实效总览','30天','我的 AI 召回实效','Antigravity (反重力)',
    '按会话归档识别','chat-model','会话启动','门店','sid-1','核对订单件数','业务经验','匹配度 75%',
    '&lt;核验&gt;','从明细合计件数','&lt;完整&gt; 件数吻合','智能体主动回报','recall-stage-note-37',
    '2026-12-02','16:12','北京时间','review-model','反馈 / 智能体回报说明',
    'data-act="rate-delivery"','data-act="ai-review-delivery"','data-act="recall-stage-more"','data-act="recall-apply-stage-filter"'])
    assert.ok(html.includes(part),part);
  const labels = ['时间与来源','项目与会话','召回经验与内容预览','五步状态','核验依据与说明','操作与校准'];
  assert.deepEqual(Array.from(html.matchAll(/<td[^>]*data-label="([^"]+)"/g),m=>m[1]),labels);
  for (const label of labels) assert.ok(html.includes(label));
  assert.match(html,/<details><summary>展开完整关联经验正文<\/summary>/);
  assert.match(html,/class="ra-status"/);
  assert.match(html,/data-act="open-recall-chain" data-id="37" data-from-stage="1"/);
  assert.match(html,/id="recall-stage-q"/);
  assert.doesNotMatch(html,/<核验>|<完整>/);
  // The stage view keeps the rich, unfiltered overview funnel inside the topbar,
  // not in a separate panel and not recalculated from the drill-down response.
  const topbar = html.match(/<header class="ra-stage-topbar"[^>]*>([\s\S]*?)<\/header>/);
  assert.ok(topbar, 'stage topbar');
  assert.match(topbar[1],/^<div class="ra-stage-topbar-row">/);
  assert.match(topbar[1],/<\/div><nav class="ra-stage-tabs" aria-label="切换召回阶段">[\s\S]*<\/nav>$/);
  assert.match(html,/<\/nav><\/header><section class="ra-drill-toolbar"/);
  const tabs = topbar[1].match(/<nav class="ra-stage-tabs"[^>]*>([\s\S]*?)<\/nav>/)[1];
  const compact = tabs.match(/<ol class="ra-stages ra-stages-compact">([\s\S]*?)<\/ol>/);
  assert.ok(compact, 'embedded compact funnel');
  const stages = stageButtons(compact[1],'ra-stage-btn');
  assert.equal(stages.length,5);
  for (const [i, [key, name, count, width, detailText]] of [
    ['recalled','检索命中',10,100,'有回执机制的检索记录'],
    ['delivered','确认送达AI',8,80,'较上一步 80%'],
    ['evaluated','已完成归因核验',6,60,'较上一步 75%'],
    ['adopted','AI实际采纳',4,40,'较上一步 66.7%'],
    ['helpful','实测真正帮到',3,30,'较上一步 75%']
  ].entries()) {
    const card = stages[i];
    assert.equal(card['data-stage'], key);
    assert.equal(card.type, 'button');
    assert.equal(card['data-act'], 'open-recall-stage');
    assert.equal(card['data-title'],name);
    assert.equal(card['aria-pressed'],'false','source bucket is not a stage card');
    assert.ok(card.content.includes(`<span class="ra-stage-label">${i+1}. ${name}</span>`));
    assert.ok(card.content.includes(`<strong>${count}</strong>`), 'overview count for '+key);
    assert.ok(card.content.includes(`<span class="ra-track"><i style="width:${width}%"></i></span>`));
    assert.ok(card.content.includes(`<small>${detailText}</small>`));
    assert.ok(card.content.includes('<span class="ra-detail-cue">切换查看 →</span>'));
  }
  assert.match(tabs,/<\/ol><div class="ra-stage-foot-row">/);
  const chips = stageButtons(tabs,'ra-chip-btn');
  assert.equal(chips.length,9);
  const footnotes = chips.filter(b => !b['data-source']);
  for (const [i,[key,label,count]] of [
    ['offered_only','仅命中',2], ['unknown','待核实',2], ['unused','未用·不适用',2], ['legacy_unverified','历史未回执',7]
  ].entries()) {
    const chip = footnotes[i];
    assert.equal(chip['data-stage'],key);
    assert.equal(chip.type,'button');
    assert.equal(chip['data-act'],'open-recall-stage');
    assert.equal(chip['aria-pressed'],'false');
    assert.ok(chip.content.includes(label));
    assert.match(chip.content.replace(/<[^>]+>/g,' '),new RegExp('(?:^|\\s)'+count+'(?=\\s|$|（)'),'overview count for '+key);
  }
  assert.equal(footnotes.length,4);
  assert.match(footnotes[3].content,/（单列）/);
  const sources = tabs.match(/<details\b([^>]*)><summary>核验来源<\/summary><div class="ra-foot">([\s\S]*?)<\/div><\/details>/);
  assert.ok(sources, 'verification source details');
  assert.equal(attrs(sources[1]).class,'ra-stage-sources');
  assert.match(sources[1],/\bopen(?:\s|=|$)/);
  const sourceChips = stageButtons(sources[2],'ra-chip-btn');
  assert.equal(sourceChips.length,5);
  for (const [i,[key,count]] of [
    ['owner_manual_feedback',1], ['agent_explicit_report',2], ['archive_rule',1], ['llm_semantic_review',2], ['pending_unknown',2]
  ].entries()) {
    const chip = sourceChips[i];
    assert.equal(chip['data-stage'],'delivered');
    assert.equal(chip['data-source'],key);
    assert.equal(chip.type,'button');
    assert.equal(chip['data-act'],'open-recall-stage');
    assert.match(chip.content.replace(/<[^>]+>/g,' '),new RegExp('(?:^|\\s)'+count+'(?:\\s|$)'),'overview count for '+key);
    assert.equal(chip['aria-pressed'],key === 'agent_explicit_report' ? 'true' : 'false');
  }
  ui.scroll.scrollTop = 40;
  const helpfulButton = stages.find(b => b['data-stage'] === 'helpful');
  ui.click(helpfulButton['data-act'],{stage:helpfulButton['data-stage'],title:helpfulButton['data-title']});
  await until(() => E.state.recallStageDrawer?.stage === 'helpful' && !E.state.recallStageDrawer.loading);
  assert.equal(E.state.recallStageDrawer.overviewScrollTop,235,'switching stages retains overview offset');
  const activeStages = stageButtons(ui.stageHtml,'ra-stage-btn').filter(b => b['aria-pressed'] === 'true');
  assert.deepEqual(activeStages.map(b => b['data-stage']),['helpful']);
  assert.match(activeStages[0].content,/<span class="ra-detail-cue">当前查看<\/span>/);
  assert.ok(stageButtons(ui.stageHtml,'ra-chip-btn').filter(b => b['data-act'] === 'open-recall-stage').every(b => b['aria-pressed'] === 'false'));
  const closedSources = ui.stageHtml.match(/<details\b([^>]*)><summary>核验来源<\/summary>/);
  assert.ok(closedSources);
  assert.doesNotMatch(closedSources[1],/\bopen(?:\s|=|$)/);
  const stage = E.state.recallStageDrawer;
  const beforeModal = E.views['recall-analytics']();
  const epoch = E.modalEpoch || 0;
  ui.scroll.scrollTop = 86;
  await E.openL3Drawer('open-recall-chain',{id:'37',fromStage:'1'});
  assert.match(ui.modalTitle.textContent,/单次召回五步全链路/);
  assert.match(modalBody.innerHTML,/来自「实测真正帮到」详细数据 · 关闭弹窗即返回原列表/);
  assert.match(modalBody.innerHTML,/class="ra-chain-modal"/);
  assert.match(modalBody.innerHTML,/class="ra-chain-grid"/);
  assert.ok(modalBackdrop.classList.contains('open'));
  assert.ok(!ui.drawerBackdrop.classList.contains('open'));
  assert.equal(ui.drawerCalls,0);
  assert.equal(E.modalEpoch,epoch+1);
  assert.equal(E.state.recallStageDrawer,stage);
  assert.equal(ui.scroll.scrollTop,86);
  assert.equal(E.views['recall-analytics'](),beforeModal);
  E.closeModal();
  assert.equal(E.modalEpoch,epoch+2);
  assert.equal(E.state.selectedRecallChainId,null);
  assert.equal(E.state.recallChainDetail,null);
  assert.equal(E.state.recallChainLoading,false);
  assert.equal(E.state.recallStageDrawer,stage);
  assert.equal(E.views['recall-analytics'](),beforeModal);
  assert.equal(ui.scroll.scrollTop,86);
  assert.ok(!modalBackdrop.classList.contains('open'));
  assert.equal(requests.length,3,'closing the modal uses the cached stage');
  assert.equal(E.applyAction('close-recall-stage',{}),true);
  E.renderAll();
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.views['recall-analytics'](),original,'closing stage restores the original overview exactly');
  assert.equal(stageButtons(E.views['recall-analytics'](),'ra-stage-btn').length,5);
  assert.equal(ui.scroll.scrollTop,235);
  await E.openL3Drawer('open-recall-chain',{id:'37'});
  assert.match(modalBody.innerHTML,/class="ra-chain-modal"/);
  assert.doesNotMatch(modalBody.innerHTML,/关闭弹窗即返回原列表/);
  assert.equal(ui.drawerCalls,0);
});

test('stage subfilters, search debounce, pagination and feedback refresh stay in the full-width stage; apply syncs to main table', async () => {
  const requests = [];
  let reason = 'agent_explicit_report', note = '件数吻合';
  const ui = createRecallWorkspace(async (url, init) => {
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
  });
  const {E,modalBody} = ui;
  E.state.liveRecallAnalytics = data();
  E.renderAll();
  ui.click('open-recall-stage',{stage:'helpful',title:'实测真正帮到'});
  await until(() => E.state.recallStageDrawer?.data && !E.state.recallStageDrawer.loading);
  E.applyAction('recall-stage-subfilter',{key:'client',value:'codex'});
  await until(() => E.state.recallStageDrawer?.client === 'codex' && !E.state.recallStageDrawer.loading &&
    requests.some(r => r.params.client === 'codex'),'client drill-down not loaded');
  const pill = stageButtons(ui.stageHtml,'ra-chip-btn').find(b=>b['data-key']==='client' && b['data-value']==='codex') ||
    Array.from(ui.stageHtml.matchAll(/<button\b([^>]*)>/g),m=>attrs(m[1])).find(b=>b['data-key']==='client' && b['data-value']==='codex');
  assert.equal(pill?.['aria-pressed'],'true');
  E.applyAction('recall-stage-subfilter',{key:'channel',value:'mcp'});
  await until(() => requests.some(r => r.params.client === 'codex' && r.params.channel === 'mcp') && !E.state.recallStageDrawer.loading);
  const countBeforeSearch = requests.length;
  const search = ui.search;
  search.focus();
  search.value = '核对'; search.setSelectionRange(1,2);
  ui.emit('input',{target:search});
  search.value = '核对订单'; search.setSelectionRange(2,4);
  ui.emit('input',{target:search});
  ui.scroll.scrollTop = 149;
  assert.equal(requests.length,countBeforeSearch,'typing should be debounced');
  await new Promise(resolve => setTimeout(resolve,400));
  await until(() => requests.length > countBeforeSearch && !E.state.recallStageDrawer.loading);
  assert.equal(requests.length,countBeforeSearch+1);
  assert.equal(requests.at(-1).params.q,'核对订单');
  assert.equal(E.state.recallFilters.q,'','stage view does not change the main query');
  assert.notEqual(ui.search,search,'in-place patch re-created the search input');
  assert.equal(ui.doc.activeElement,ui.search,'in-place patch restores search focus');
  assert.equal(ui.search.selectionStart,2);
  assert.equal(ui.search.selectionEnd,4);
  assert.equal(ui.scroll.scrollTop,149,'in-place patch preserves stage scroll position');
  E.applyAction('recall-stage-more',{before:'37'});
  await until(() => E.state.recallStageDrawer.data.traces.items.length === 2);
  assert.equal(requests.at(-1).params.before_id,'37');
  assert.deepEqual(Array.from(E.state.recallStageDrawer.data.traces.items,r=>r.id),[37,24]);
  assert.match(ui.stageHtml,/更早的核对记录/);
  assert.doesNotMatch(ui.stageHtml,/data-act="recall-stage-more"/);
  assert.equal(E.state.liveRecallAnalytics.traces.items.length,1);
  assert.deepEqual(await E.api.submitDeliveryFeedback(37,'helpful','人工确认的件数').then(r=>r.ok),true);
  assert.match(ui.stageHtml,/人工确认的件数/);
  assert.match(ui.stageHtml,/本人人工校准/);
  assert.deepEqual(Array.from(E.state.recallStageDrawer.data.traces.items,r=>r.id),[37,24]);
  await E.openL3Drawer('open-recall-chain',{id:'37',fromStage:'1'});
  assert.equal((await E.api.aiReviewDelivery(37,true)).ok,true);
  assert.match(modalBody.innerHTML,/AI 复核确认采用/);
  assert.match(modalBody.innerHTML,/关闭弹窗即返回原列表/);
  assert.match(ui.stageHtml,/AI 复核确认采用/,'stage updates even while chain modal is open');
  E.closeModal();
  assert.match(ui.stageHtml,/AI 复核确认采用/);
  assert.match(ui.stageHtml,/AI 语义复核/);
  assert.deepEqual(Array.from(E.state.recallStageDrawer.data.traces.items,r=>r.id),[37,24]);
  E.applyAction('recall-stage-subfilter',{key:'reset',value:''});
  await until(() => !E.state.recallStageDrawer.loading && E.state.recallStageDrawer.client === '' &&
    E.state.recallStageDrawer.channel === '' && E.state.recallStageDrawer.q === '');
  assert.equal(requests.at(-1).params.client,'all');
  assert.equal(requests.at(-1).params.channel,'all');
  E.applyAction('recall-apply-stage-filter',{});
  await until(() => ui.scrollCount > 0,'main table not scrolled into view');
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.state.recallFilters.verdict,'helpful');
  assert.ok(requests.some(r => r.endpoint === 'recall-analytics' && r.params.verdict === 'helpful' && !r.params.limit));
  assert.match(E.views['recall-analytics'](),/id="recall-traces"/);
  assert.equal(ui.drawerCalls,0);
});
test('sandbox stage and source queries return filtered demo entries without live network calls and stage controls respect read-only mode', async () => {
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
test('a late stage response cannot resurrect a closed stage view or overwrite a newer stage', async () => {
  const pending = new Map();
  const ui = createRecallWorkspace(url => {
    const stage = new URL(url,'http://fixture').searchParams.get('verdict');
    return new Promise(resolve => pending.set(stage,resolve));
  });
  const {E} = ui;
  E.state.liveRecallAnalytics = data();
  const old = E.openL3Drawer('open-recall-stage',{stage:'recalled',title:'检索命中'});
  const current = E.openL3Drawer('open-recall-stage',{stage:'helpful',title:'实测真正帮到'});
  await until(() => pending.has('recalled') && pending.has('helpful'));
  pending.get('helpful')(fixtureResponse({...data(),traces:{items:[row],total_matching:1,next_before_id:null}}));
  await current;
  assert.match(ui.stageHtml,/实测真正帮到/);
  pending.get('recalled')(fixtureResponse({...data(),traces:{items:[],total_matching:0,next_before_id:null}}));
  await old;
  assert.equal(E.state.recallStageDrawer.stage,'helpful');
  assert.match(ui.stageHtml,/共 1 条/);
  const closing = E.openL3Drawer('open-recall-stage',{stage:'evaluated',title:'已完成归因核验'});
  await until(() => pending.has('evaluated'));
  ui.click('close-recall-stage');
  const closedHtml = E.views['recall-analytics']();
  pending.get('evaluated')(fixtureResponse(data()));
  await closing;
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.views['recall-analytics'](),closedHtml);
  assert.equal(ui.drawerCalls,0);
});

test('Escape closes the stage only outside form inputs; leaving the route, resetting overlays, and switching libraries discard stage state', async () => {
  let requests = 0;
  const ui = createRecallWorkspace(async () => {requests++; return fixtureResponse(data());});
  const {E,doc} = ui;
  E.state.liveRecallAnalytics = data();
  E.renderAll();
  const open = () => E.openL3Drawer('open-recall-stage',{stage:'helpful',title:'实测真正帮到'});
  const escape = () => {
    let prevented = false;
    ui.emit('keydown',{key:'Escape',target:doc.activeElement,preventDefault(){prevented=true;}});
    return prevented;
  };
  ui.scroll.scrollTop = 75;
  await open();
  const stage = E.state.recallStageDrawer;
  for (const tagName of ['INPUT','TEXTAREA','SELECT']) {
    doc.activeElement = {tagName};
    assert.equal(escape(),false);
    assert.equal(E.state.recallStageDrawer,stage);
  }
  // Closing must cancel a scheduled search before making another stage request.
  ui.emit('input',{target:{id:'recall-stage-q',value:'scheduled search'}});
  doc.activeElement = null;
  assert.equal(escape(),true);
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(ui.scroll.scrollTop,75);
  const count = requests;
  await new Promise(resolve=>setTimeout(resolve,400));
  assert.equal(requests,count);
  await open();
  ui.emit('input',{target:{id:'recall-stage-q',value:'route change'}});
  E.api.loadTab = async () => {};
  ui.click('goto-tab',{route:'experiences'});
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.state.route,'experiences');
  const routeCount = requests;
  await new Promise(resolve=>setTimeout(resolve,400));
  assert.equal(requests,routeCount);
  ui.click('goto-tab',{route:'recall-analytics'});
  await open();
  ui.emit('input',{target:{id:'recall-stage-q',value:'reset overlays'}});
  const oldEpoch = E.modalEpoch || 0;
  E.resetOverlays();
  assert.equal(E.modalEpoch,oldEpoch+1);
  assert.equal(E.state.recallStageDrawer,null);
  const resetCount = requests;
  await new Promise(resolve=>setTimeout(resolve,400));
  assert.equal(requests,resetCount);
  await open();
  ui.emit('input',{target:{id:'recall-stage-q',value:'library switch'}});
  E.api.loadOverview = async () => {};
  await E.api.switchLibrary('bob');
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.state.libraryCtx,'bob');
  const libraryCount = requests;
  await new Promise(resolve=>setTimeout(resolve,400));
  assert.equal(requests,libraryCount);
  assert.equal(ui.drawerCalls,0);
});

test('late chain modal responses cannot overwrite a newer modal or resurrect a closed modal', async () => {
  const pending = new Map();
  const ui = createRecallWorkspace(async url => {
    const u = new URL(url,'http://fixture');
    if (u.pathname.endsWith('recall-analytics/chain')) {
      const id = u.searchParams.get('impression_id');
      return new Promise(resolve => pending.set(id,resolve));
    }
    return fixtureResponse(data());
  });
  const {E,modalBody,modalBackdrop} = ui;
  E.state.liveRecallAnalytics = data();
  E.renderAll();
  await E.openL3Drawer('open-recall-stage',{stage:'helpful',title:'实测真正帮到'});
  const stage = E.state.recallStageDrawer;
  const resolve = id => {
    const detail = {...row,id:Number(id),problem:'fixture-chain-'+id};
    pending.get(id)(fixtureResponse({chain:{impression:detail,experience:detail,receipt:detail,dialogue:{permitted:false},outcome:detail}}));
  };
  const first = E.openL3Drawer('open-recall-chain',{id:'37',fromStage:'1'});
  const second = E.openL3Drawer('open-recall-chain',{id:'24',fromStage:'1'});
  await until(() => pending.has('37') && pending.has('24'));
  resolve('24');
  await second;
  assert.match(modalBody.innerHTML,/fixture-chain-24/);
  const recent = modalBody.innerHTML;
  resolve('37');
  await first;
  assert.equal(modalBody.innerHTML,recent);
  assert.equal(E.state.selectedRecallChainId,'24');
  const late = E.openL3Drawer('open-recall-chain',{id:'36',fromStage:'1'});
  await until(() => pending.has('36'));
  E.closeModal();
  E.openModal('ordinary modal','<p>ordinary modal contents</p>');
  const other = modalBody.innerHTML;
  resolve('36');
  await late;
  assert.equal(modalBody.innerHTML,other);
  assert.equal(E.state.selectedRecallChainId,null);
  assert.equal(E.state.recallStageDrawer,stage);
  assert.ok(modalBackdrop.classList.contains('open'));
  E.closeModal();
  assert.ok(!modalBackdrop.classList.contains('open'));
  assert.match(E.views['recall-analytics'](),/id="ra-stage-view"/);
  assert.equal(ui.drawerCalls,0);
});

test('history jump from chain closes both overlays before resolving session; only a successful jump leaves the stage', async () => {
  let found = false;
  const closed = [];
  const ui = createRecallWorkspace(async url => {
    const u = new URL(url,'http://fixture');
    if (u.pathname.endsWith('/history')) {
      assert.equal(u.searchParams.get('view'),'resolve_session');
      assert.equal(u.searchParams.get('session_id'),row.session_id);
      assert.deepEqual(closed.slice(-2),['modal','drawer']);
      assert.ok(!ui.modalBackdrop.classList.contains('open'));
      assert.ok(!ui.drawerBackdrop.classList.contains('open'));
      return fixtureResponse(found ? {found:true,block:{block_id:'resolved-session',project:row.project}} : {found:false});
    }
    if (u.pathname.endsWith('/recall-analytics/chain'))
      return fixtureResponse({chain:{impression:row,experience:row,receipt:row,dialogue:{permitted:true},outcome:row}});
    return fixtureResponse(data());
  });
  const {E} = ui;
  const closeModal = E.closeModal, closeDrawer = E.closeDrawer;
  E.closeModal = () => {closed.push('modal');closeModal();};
  E.closeDrawer = () => {closed.push('drawer');closeDrawer();};
  let warnings = 0, fetchedHistory = false;
  E.toast = (_text,kind) => {if(kind === 'warn')warnings++;};
  E.api.loadHistory = async () => {fetchedHistory = true;};
  E.api.loadBlockTurns = async () => {};
  E.api.ensureHistoryRecallLoaded = async () => true;
  E.state.liveRecallAnalytics = data();
  E.renderAll();
  await E.openL3Drawer('open-recall-stage',{stage:'helpful',title:'实测真正帮到'});
  const stage = E.state.recallStageDrawer;
  const openChain = () => E.openL3Drawer('open-recall-chain',{id:'37',fromStage:'1'});
  const jump = () => ui.click('open-delivery-session',{session:row.session_id,project:row.project,impressionId:'37'});
  await openChain();
  assert.match(ui.modalBody.innerHTML,/data-act="open-delivery-session"/);
  jump();
  await until(()=>warnings===1,'missing-session warning not shown');
  assert.equal(E.state.route,'recall-analytics');
  assert.equal(E.state.recallStageDrawer,stage);
  assert.match(ui.stageHtml,/<table class="ra-drill-table"/);
  found = true;
  await openChain();
  jump();
  await until(()=>fetchedHistory && E.state.selectedBlockId==='resolved-session');
  assert.equal(E.state.route,'history');
  assert.equal(E.state.recallStageDrawer,null);
  assert.equal(E.state.histFocusRecallId,37);
  assert.equal(ui.drawerCalls,0);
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

test('stage drill-down opens the full-width in-page table without a side drawer', async () => {
  const E = createClient(async () => fixtureResponse(data()));
  E.state.liveRecallAnalytics = data();
  E.renderAll = () => {};
  let drawerCalls = 0;
  E.openDrawer = () => { drawerCalls++; };
  await E.openL3Drawer('open-recall-stage',{stage:'helpful',title:'Helpful'});
  assert.equal(drawerCalls,0,'stage drill-down must not open a side drawer');
  const html = E.views['recall-analytics']();
  assert.match(html,/id="ra-stage-view"/);
  assert.match(html,/class="ra-drill-table"/);
  assert.match(html,/class="ra-stage-tabs"/);
});
