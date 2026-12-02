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
