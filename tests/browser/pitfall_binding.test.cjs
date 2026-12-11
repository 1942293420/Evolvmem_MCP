const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const assets = path.resolve(__dirname, '../../evolvmem/web_static/v2');
const owner = 'self', project = '数据核对';
const events = ['a','b'].map((digit, index) => ({
  time:'2026-11-19T04:00:07Z', project, session:'chat-' + index,
  event_key:digit.repeat(64), fingerprint:digit.repeat(12), kind:'code', state:'silent'
}));
const note = {id:'note-1',revision:3,manual:true,problem:'中文 <原始> 问题',
  solution:'先阅读原会话\n核对错误',reusable_experience:'核准后再关联'};
const snapshot = (event, changes={}) => ({project:event.project,session_id:event.session,
  event_key:event.event_key,fingerprint:event.fingerprint,revision:0,note_id:null,note_revision:null,
  choices:[note],...changes});
const result = (status, data) => ({status, json:async()=>data});
const ok = binding => result(200,{ok:true,binding});
const tick = () => new Promise(resolve=>setImmediate(resolve));
function fixture(request, protocol='http:') {
  const calls=[];
  const ctx=vm.createContext({location:{protocol,hash:'#evolution'},setTimeout,clearTimeout,console,
    fetch:(url,options)=>{const call={url:new URL(url,'http://fixture'),method:options.method,
      body: options.body && JSON.parse(options.body),csrf:options.headers['X-CSRF-Token']};
      calls.push(call);return request(call);}});
  for (const [,file] of fs.readFileSync(path.join(assets,'index.html'),'utf8').matchAll(/<script src="([^"?]+)(?:\?[^"]+)?"/g)) {
    if (!file.endsWith('sso-session.js')) vm.runInContext(fs.readFileSync(path.join(assets,file),'utf8'),ctx);
  }
  const E=ctx.EvolvMemV2;
  Object.assign(E.state,{ownerId:owner,libraryCtx:owner,currentUser:{id:owner},
    availableLibraries:[{id:owner,can_manage_experience:true}],apiMode:'live',simMode:'normal',
    libraryEpoch:1,route:'evolution',evoSubtab:'errsig',csrfToken:'fixture-csrf',
    liveEvolution:{ok:true,owner_id:owner,is_owner:true,pitfall_events:structuredClone(events)}});
  return {E,calls};
}
function button(E, act, index=0) {
  const buttons=E.views.evolution().match(/<button\b[^>]*>/g) || [];
  const tag=buttons.filter(btn=>btn.includes('data-act="'+act+'"'))[index];
  assert.ok(tag,'Expected a rendered button for '+act);
  return Object.fromEntries([...tag.matchAll(/data-([a-z]+)="([^"]*)"/g)].map(([,key,value])=>[key,value]));
}
const press = (E,act,index=0) => E.applyAction(act,button(E,act,index));
const select = (E,id) => {
  const token = E.views.evolution().match(/<select[^>]*\bdata-token="([^"]+)"/)?.[1];
  assert.ok(token,'Expected a rendered note selector');
  E.pitfallBinding.select(token,id);
};

test('both the note preview and confirmation show all required conditions, keeping older notes uncluttered',async()=>{
  const constrained={...note,id:'scoped',requirements:[{key:'os',value:'linux'},{key:'tool',value:'bash'},
    {key:'client',value:'codex'},{key:'运行区域',value:'A < B'}]};
  const {E,calls}=fixture(()=>ok(snapshot(events[0],{choices:[note,{...note,id:'empty',requirements:[]},constrained]})));
  press(E,'pb-open');await tick();
  for (const id of [note.id,'empty']) {
    select(E,id);assert.doesNotMatch(E.views.evolution(),/aria-label="适用条件"/);
  }
  select(E,'scoped');
  const check=()=>{
    const html=E.views.evolution();
    for(const item of ['适用条件','操作系统','linux','工具','bash','客户端','codex','运行区域','A &lt; B']) {
      assert.ok(html.includes(item),item);
    }
    assert.ok(!html.includes('A < B'));
  };
  check();press(E,'pb-link');check();assert.equal(calls.length,1);
});

test('owner reviews the exact event and escaped note before the sole confirmed request',async()=>{
  const {E,calls}=fixture(c=>c.method==='GET' ? ok(snapshot(events[0])) :
    ok(snapshot(events[0],{revision:1,note_id:note.id,note_revision:note.revision})));
  press(E,'pb-open'); await tick();
  assert.equal(calls[0].url.pathname,'/api/console-v2/pitfall-binding');
  assert.deepEqual(Object.fromEntries(calls[0].url.searchParams),{owner_id:owner,session_id:'chat-0',event_key:events[0].event_key});
  select(E,note.id); press(E,'pb-link');
  const html = E.views.evolution();
  for (const info of ['数据核对','12:00:07','chat-0',events[0].fingerprint,'先按时间回原会话','今后',
    '手工经验','中文 &lt;原始&gt; 问题',note.solution,note.reusable_experience]) assert.ok(html.includes(info), info);
  assert.ok(!html.includes('<原始>'));
  assert.equal(calls.length,1);
  const confirmation = button(E,'pb-confirm');
  E.applyAction('pb-confirm',confirmation); E.applyAction('pb-confirm',confirmation); await tick();
  assert.equal(calls.length,2);
  assert.equal(calls[1].csrf,'fixture-csrf');
  assert.deepEqual(calls[1].body,{owner_id:owner,session_id:'chat-0',event_key:events[0].event_key,
    expected_revision:0,note_id:note.id,note_revision:3,confirmed:true});
  assert.match(E.views.evolution(),/已关联/);
  assert.equal(E.state.liveEvolution.pitfall_events[0].state,'silent');
  assert.doesNotMatch(E.views.evolution(),/data-act="pb-confirm"/);
});

test('an unavailable linked note can be explicitly removed even with no remaining choices',async()=>{
  const prior={revision:8,note_id:'retired-note',note_revision:2,choices:[]};
  const {E,calls}=fixture(c=>ok(snapshot(events[0],c.method==='GET' ? prior : {revision:9,choices:[]})));
  press(E,'pb-open'); await tick();
  assert.match(E.views.evolution(),/retired-note/);
  press(E,'pb-unlink');
  assert.match(E.views.evolution(),/确认解除关联/);
  assert.equal(calls.length,1);
  press(E,'pb-confirm'); await tick();
  assert.equal(calls.length,2);
  assert.deepEqual(calls[1].body,{owner_id:owner,session_id:'chat-0',event_key:events[0].event_key,
    expected_revision:8,note_id:null,note_revision:null,confirmed:true});
  assert.match(E.views.evolution(),/已解除关联/);
});

test('a revision conflict re-reads the exact event and requires a fresh choice and confirmation',async()=>{
  let reads=0;
  const {E,calls}=fixture(c=>c.method==='POST' ? result(409,{ok:false,error:'pitfall_note_changed'}) :
    ok(snapshot(events[0],++reads===1 ? {} : {revision:7,choices:[{...note,revision:4,solution:'修订后的真实做法'}]})));
  press(E,'pb-open'); await tick(); select(E,note.id); press(E,'pb-link');
  const stale=button(E,'pb-confirm'); E.applyAction('pb-confirm',stale); await tick();
  assert.deepEqual(calls.map(c=>c.method),['GET','POST','GET']);
  assert.match(E.views.evolution(),/重新核对/);
  assert.doesNotMatch(E.views.evolution(),/data-act="pb-confirm"/);
  select(E,note.id); assert.match(E.views.evolution(),/修订后的真实做法/);
  press(E,'pb-link'); E.applyAction('pb-confirm',stale); await tick();
  assert.equal(calls.length,3);
});

test('guest, public library, demo, missing locator and unbound projects expose no binding action',()=>{
  const {E,calls}=fixture(()=>assert.fail('unexpected API call'));
  const stale=button(E,'pb-open');
  const check=()=>{assert.doesNotMatch(E.views.evolution(),/data-act="pb-open"/);
    E.applyAction('pb-open',stale);assert.equal(calls.length,0);};
  E.state.libraryCtx='shared_public';check();E.state.libraryCtx='another';check();E.state.libraryCtx=owner;
  E.state.availableLibraries[0].can_manage_experience=false;check();E.state.availableLibraries[0].can_manage_experience=true;
  E.state.liveEvolution.is_owner=false;check();E.state.liveEvolution.is_owner=true;
  E.state.currentUser=null;check();E.state.currentUser={id:owner};
  for(const invalid of ['','  ','unknown','__unbound__','(unknown)','unbound']) {
    E.state.liveEvolution.pitfall_events=[{...events[0],project:invalid}];check();
  }
  E.state.liveEvolution.pitfall_events=[{...events[0],event_key:''}];check();
  const demo=fixture(()=>assert.fail('demo API call'),'file:');
  demo.E.applyAction('pb-open',stale);assert.equal(demo.calls.length,0);
});

test('late responses, changed rows, cancelled confirmation and returning to a library discard old actions',async()=>{
  let release; const {E,calls}=fixture(c=>c.url.searchParams.get('session_id')==='chat-0' ?
    new Promise(done=>{release=done;}) : ok(snapshot(events[1],{choices:[{...note,problem:'第二条报错的经验'}]})));
  const oldRow=button(E,'pb-open');
  E.applyAction('pb-open',oldRow);press(E,'pb-open',1);await tick();
  release(ok(snapshot(events[0],{choices:[{...note,problem:'迟到的原文'}]})));await tick();
  assert.doesNotMatch(E.views.evolution(),/迟到的原文/);
  select(E,note.id);press(E,'pb-link');const oldButton=button(E,'pb-confirm');press(E,'pb-cancel');
  E.applyAction('pb-confirm',oldButton);
  press(E,'pb-link');const changed=button(E,'pb-confirm');
  E.state.liveEvolution.pitfall_events=[{...events[1],fingerprint:'c'.repeat(12)}];
  E.applyAction('pb-confirm',changed);
  assert.doesNotMatch(E.views.evolution(),/第二条报错的经验/);
  const priorData=E.state.liveEvolution;
  E.clearLiveData();E.state.libraryCtx='peer';E.state.libraryEpoch++;E.state.libraryCtx=owner;E.state.libraryEpoch++;
  E.state.liveEvolution={...priorData,pitfall_events:events};
  E.applyAction('pb-open',oldRow);E.applyAction('pb-confirm',changed);
  assert.equal(calls.length,2);
});

test('responses for a different project or signature and failed reads never provide a submit button',async()=>{
  for (const reply of [ok(snapshot(events[0],{project:'别的项目'})),ok(snapshot(events[0],{fingerprint:events[1].fingerprint})),
      result(503,{ok:false,error:'pg_unavailable'})]) {
    const {E,calls}=fixture(()=>reply);
    press(E,'pb-open');await tick();
    assert.doesNotMatch(E.views.evolution(),/数据变更原文|中文 &lt;原始&gt;|data-act="pb-confirm"|data-act="pb-link"/);
    assert.equal(calls.length,1);
  }
});

test('a delayed mutation receipt cannot display or submit a second action in a later review',async()=>{
  let finish;
  const {E,calls}=fixture(c=>c.method==='POST' ? new Promise(resolve=>{finish=resolve;}) :
    ok(snapshot(events.find(event=>event.session===c.url.searchParams.get('session_id')))));
  press(E,'pb-open');await tick();select(E,note.id);press(E,'pb-link');press(E,'pb-confirm');
  press(E,'pb-open',1);await tick();
  finish(ok(snapshot(events[0],{revision:1,note_id:note.id,note_revision:3})));await tick();
  assert.doesNotMatch(E.views.evolution(),/已关联所选经验|数据变更原文/);
  assert.match(E.views.evolution(),/当前尚未关联经验/);
  assert.deepEqual(calls.map(c=>c.method),['GET','POST','GET']);
  const blocked=await E.api.savePitfallBinding({},()=>false);
  assert.equal(blocked.status,409);assert.equal(calls.length,3);
});
