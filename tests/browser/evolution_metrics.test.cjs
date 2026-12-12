const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path'), fs = require('node:fs'), vm = require('node:vm');
const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');

function page(fetch) {
  const context = vm.createContext({ location:{protocol:'http:',hash:'#evolution'}, fetch, setTimeout, clearTimeout, console });
  for (const [, rawFile] of fs.readFileSync(path.join(assets,'index.html'),'utf8').matchAll(/<script src="([^"]+)"/g)) {
    const file = rawFile.split('?')[0];
    if (!file.endsWith('sso-session.js')) vm.runInContext(fs.readFileSync(path.join(assets,file),'utf8'),context);
  }
  const E = context.EvolvMemV2;
  Object.assign(E.state,{ownerId:'self',libraryCtx:'self',apiMode:'live',route:'evolution',csrfToken:'csrf'});
  return E;
}

const sample = {ok:true,is_owner:true,owner_id:'self',effects:{
  window:{start:'2026-11-01T00:00:00Z',end:'2026-12-01T00:00:00Z',days:30},
  meter_start:'2026-11-03T00:00:00Z',untracked_injections:2,models:[],
  metrics:[{key:'injection_use',label:'注入使用率',unit:'%',numerator_label:'确实采用',denominator_label:'采用情况已核实',
    source:'retrieval_impressions',basis:'按交付时间',live:{value:0,numerator:0,denominator:2,observed:3},
    backfill:{value:null,numerator:0,denominator:0,observed:1,status:'insufficient'}}],
  gate_control:{force_review:false,revision:0,changed_at:null}
}};
const response = (status,data) => ({status,json:async()=>data});

test('owner sees measured zero, unknown, calculation and source through the normal page',async()=>{
  const E=page(async()=>response(200,sample));
  await E.api.loadEvolutionAndSkills();
  const html=E.views.evolution();
  assert.match(html,/真实效果面板/);
  assert.match(html,/0%/);
  assert.match(html,/样本不足|未记录/);
  assert.match(html,/retrieval_impressions/);
  assert.match(html,/data-act="force-gate-review"/);
});

test('read-only view and failed PG read cannot operate the owner switch',async()=>{
  const E=page(async()=>response(503,{ok:false,error:'pg_experience_unavailable'}));
  E.state.liveEvolution=sample;
  await E.api.loadEvolutionAndSkills();
  assert.match(E.renderMain(),/PostgreSQL.*pg_experience_unavailable/);
  assert.doesNotMatch(E.renderMain(),/data-act="force-gate-review"|68\.5%/);
  E.state.apiError=null; E.state.liveEvolution=sample; E.state.libraryCtx='another';
  assert.doesNotMatch(E.views.evolution(),/data-act="force-gate-review"|retrieval_impressions/);
});

test('one click sends the owner revision and CSRF, and refreshed state prevents a duplicate',async()=>{
  let snapshot=JSON.parse(JSON.stringify(sample));
  const writes=[];
  const E=page(async(url,opts)=>{
    if(opts.method==='POST'){
      writes.push({url,body:JSON.parse(opts.body),csrf:opts.headers['X-CSRF-Token']});
      snapshot.effects.gate_control={force_review:writes.at(-1).body.action==='force_review',
        revision:writes.length,changed_at:'2026-12-01T00:00:00Z'};
      return response(200,{ok:true,owner_id:'self',gate_control:snapshot.effects.gate_control});
    }
    return response(200,snapshot);
  });
  await E.api.loadEvolutionAndSkills();
  E.applyAction('force-gate-review',{}); E.applyAction('force-gate-review',{});
  await new Promise(r=>setTimeout(r,15));
  assert.equal(writes.length,1);
  assert.equal(writes[0].csrf,'csrf');
  assert.equal(writes[0].body.expected_revision,0);
  assert.match(E.views.evolution(),/已强制人工审核/);
  E.applyAction('resume-gate-evaluation',{});
  assert.equal(writes.length,1);
  E.applyAction('confirm-gate-resume',{owner:'another',version:'1'});
  E.applyAction('confirm-gate-resume',{owner:'self',version:'0'});
  assert.equal(writes.length,1);
  E.applyAction('confirm-gate-resume',{owner:'self',version:'1'});
  await new Promise(r=>setTimeout(r,15));
  assert.equal(writes.length,2);
  assert.equal(writes[1].body.action,'resume');
  assert.equal(writes[1].body.confirm_resume,true);
  assert.match(E.views.evolution(),/按现有门禁规则处理/);
  assert.match(E.lastToast.msg,/已恢复评估/);
});


test('the effect panel separates proof coverage, adoption, and execution from business results', () => {
  const E = page();
  const data = JSON.parse(JSON.stringify(sample));
  const low = {delivered:793,assessable:11,coverage_pct:100*11/793,unknown:782,
    adopted:11,not_used:0,succeeded:9,failed:2,agent_reports:17,inapplicable:18,signature_only:10,user_confirmed:1};
  data.effects.delivery_evidence = {total:low,tracks:{live:low},clients:{'<client>':low}};
  data.effects.metrics[0].live = {value:100,numerator:11,denominator:11,observed:793};
  data.effects.observation_health = {pitfall:{recent_sessions:0,last_seen:null},correction:{recent_sessions:0,last_seen:null}};
  E.state.liveEvolution = data;
  const html = E.effectMetrics.render();
  assert.match(html,/证据覆盖/);
  assert.match(html,/1\.39%/);
  assert.match(html,/782/);
  assert.match(html,/仅匹配操作特征<\/dt><dd>10/);
  assert.match(html,/用户确认有效<\/dt><dd>1/);
  assert.match(html,/近 7 天/);
  assert.match(html,/&lt;client&gt;/);
  assert.doesNotMatch(html,/<client>/);
  assert.match(html,/业务验收/);
  assert.doesNotMatch(html,/<b>100%<\/b>/);
});

test('habit review keeps quote, adjacent archive and subsequent confirmation distinct', () => {
  const E=page();
  E.state.evoSubtab='habits';
  E.state.liveEvolution={...sample,personal_habits:{active:[],pending:[
    {uid:"id",count:2,project:"demo",rule:"核对",evidence:[
      {quote:"核对原表",event:9,session_id:"one",source:"archive:1",context:{source:"archive:2",before:8,after:12,confirmation:14}}
    ]}
  ]}};
  const html=E.views.evolution();
  assert.match(html,/核对原表/);
  assert.match(html,/archive:2/);
  assert.match(html,/纠正前.*8.*后续回复.*12.*用户反馈.*14/);
  assert.doesNotMatch(html,/业务已通过/);
});


function workflowSample() {
  return {ok:true, is_owner:true, owner_id:'self', audience:[{id:'peer',display_name:'小周',revision:7}],
    drafts:[{id:'d'.repeat(64), project:'库存核对', sessions:2, steps:['核对明细','回读并对比 <金额>'],
      sources:[{note_id:'a',revision:3},{note_id:'b',revision:2}], shares:{}, skill:'---\nname: safe\n---\n</pre><img src=x>'}]};
}

test('workflow review escapes untrusted text and sends only a specific confirmed, CSRF protected share',async()=>{
  const data=workflowSample(), posts=[], urls=[];
  const E=page(async(url,opts)=>{
    urls.push(url);
    if(opts.method==='POST'){
      posts.push([JSON.parse(opts.body),opts.headers['X-CSRF-Token']]);
      data.drafts[0].shares.peer={active:true,revision:1};
      return response(200,{ok:true});
    }
    return response(200,JSON.parse(JSON.stringify(data)));
  });
  E.state.evoSubtab='workflows';
  await E.api.loadEvolutionAndSkills();
  assert.match(urls[0],/\/workflows/);
  const html=E.views.evolution();
  assert.match(html,/操作流程草稿/);
  assert.match(html,/核对明细/);
  assert.doesNotMatch(html,/<img src=x>|<金额>/);
  const target={id:data.drafts[0].id,viewer:'peer'};
  E.applyAction('wf-confirm',target);
  assert.equal(posts.length,0);
  E.applyAction('wf-select',target);
  assert.match(E.views.evolution(),/确认共享给小周/);
  E.applyAction('wf-confirm',target);
  E.applyAction('wf-confirm',target);
  await new Promise(r=>setTimeout(r,15));
  assert.equal(posts.length,1);
  assert.deepEqual(posts[0],[{owner_id:'self',draft_id:target.id,viewer_id:'peer',revision:0,
    grant_revision:7,active:true,confirmed:true},'csrf']);
  assert.match(E.views.evolution(),/撤回共享/);
  E.state.libraryCtx='other';
  assert.doesNotMatch(E.views.evolution(),/核对明细|小周/);
});

test('workflow reader cannot share and switching libraries discards late responses',async()=>{
  const data=workflowSample(); data.owner_id='team';data.is_owner=false;
  let release;
  const E=page(async()=>new Promise(resolve=>{ release=()=>resolve(response(200,data)); }));
  Object.assign(E.state,{libraryCtx:'team',evoSubtab:'workflows'});
  let request=E.api.loadEvolutionAndSkills();release();await request;
  assert.match(E.views.evolution(),/核对明细/);
  assert.doesNotMatch(E.views.evolution(),/wf-select|小周|独立会话/);
  request=E.api.loadEvolutionAndSkills(); E.state.libraryCtx='self';release();await request;
  assert.doesNotMatch(E.views.evolution(),/核对明细/);
});

test('return visits compare two live periods without treating gaps as progress',()=>{
  const E = page();
  const data = JSON.parse(JSON.stringify(sample));
  data.effects.rework_windows = {days_per_period:15, split_at:'2026-12-01T00:00:00Z',
    repeat_correction:{previous:{numerator:1,denominator:4,value:25},recent:{numerator:0,denominator:0,value:null}},
    repeat_pitfall:{previous:{numerator:2,denominator:5,value:40},recent:{numerator:1,denominator:5,value:20}}};
  E.state.liveEvolution = data;
  const html=E.effectMetrics.render();
  for (const word of ['返工观察','前 15 天','近 15 天','重复纠正','重复报错','1 / 4','2 / 5','1 / 5','样本不足','仅统计新会话']) {
    assert.ok(html.includes(word),word);
  }
  assert.doesNotMatch(html,/返工已减少|减少了|无返工|已节省/);
  E.state.liveEvolution = {...data, effects:null};
  assert.doesNotMatch(E.effectMetrics.render(),/返工观察/);
});

test('overview opens the shared task and workflow diagrams without loading a private record',()=>{
  const E=page(()=>{throw Error('diagrams must be static');});
  assert.ok(E.MODULES.some(m=>m.id==='principles'));
  assert.match(E.views.overview(),/data-route="principles"/);
  E.state.route='principles';
  const html=E.renderMain();
  for (const heading of ['怎样接回同一个任务','什么结果能改变推荐','操作流程怎样形成与共享','一句话怎样找到整套要求','纠正怎样变成个人习惯']) {
    assert.ok(html.includes(heading),heading);
  }
  assert.match(html,/未共享|不共享/);
  assert.doesNotMatch(html,/Agent 显式回报与本人人工校准计入可信票/);
});

test('the workshop keeps unmeasured samples, verified use and total coverage distinct', () => {
  const E = page();
  const data = JSON.parse(JSON.stringify(sample));
  const effects = data.effects;
  data.category_gates = {enabled:false};
  E.state.liveEvolution = data;
  effects.delivery_evidence = {total:{delivered:1872,assessable:15,coverage_pct:100*15/1872,unknown:1857,
    adopted:15,signature_only:15,succeeded:13,failed:2,user_confirmed:0}};
  effects.metrics[0].live = {value:100,numerator:11,denominator:11,observed:829};
  const html = E.views.evolution();
  assert.match(html,/固定入库策略/);
  assert.match(html,/15 \/ 1,872/);
  assert.match(html,/11 \/ 11/);
  assert.match(html,/0.8%/);
  assert.match(html,/1,857/);
  assert.match(html,/采用率仅统计可核实的投递/);
  assert.match(html,/aria-label="新会话与历史回填对比"/);
  assert.equal((html.match(/class="metric-bar"/g)||[]).length,1);
  assert.doesNotMatch(html,/0 \/ 0|NaN|Infinity/);
  effects.delivery_evidence.total = {delivered:0,assessable:0,coverage_pct:null,unknown:0};
  assert.match(E.effectMetrics.render(),/暂无投递/);
  assert.doesNotMatch(E.effectMetrics.render(),/effect-ring|NaN|0 \/ 0/);
  effects.delivery_evidence.total = {delivered:100000,assessable:1,coverage_pct:0.001};
  assert.match(E.effectMetrics.render(),/&lt;0.01%/);
  E.state.libraryCtx='peer';
  E.state.liveEvolution = {...data,owner_id:'peer',is_owner:false};
  assert.doesNotMatch(E.effectMetrics.render(),/effect-summary|metric-bar|force-gate-review/);
  E.state.liveEvolution.can_inspect_owner_ops = true;
  assert.match(E.effectMetrics.render(),/只读/);
  assert.doesNotMatch(E.effectMetrics.render(),/force-gate-review/);
});
