// Run only against the local synthetic site created by workflow_drafts_fixture.py.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const base=process.env.EVOLVMEM_TEST_URL;
if(!base||!/^http:\/\/(knowledge-console\.test|127\.0\.0\.1):\d+$/.test(base)||new URL(base).port==='9377'||process.env.EVOLVMEM_SYNTHETIC_FIXTURE!=='1')throw Error('Requires a local disposable console');
const output=process.env.EVOLVMEM_SCREENSHOTS;fs.mkdirSync(output,{recursive:true});
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROMIUM_EXECUTABLE,headless:true,args:['--no-sandbox','--no-proxy-server','--host-resolver-rules=MAP knowledge-console.test 127.0.0.1']});
 const contexts=[],errors=[],checks=[];
 async function login(token){
   const c=await browser.newContext({viewport:{width:1440,height:950}});
   contexts.push(c);
   await c.addCookies([{name:'evolvmem_session',value:token,url:base}]);
   const p=await c.newPage();p.on('pageerror',e=>errors.push(e.message));p.setDefaultTimeout(8500);return p;
 }
 const shot=(p,name)=>p.screenshot({path:path.join(output,name+'.png')});
 async function widths(p,name,focus){
   for(const width of [1440,1024,768,390]){
     await p.setViewportSize({width,height:width<=390?864:950});
     await p.locator(focus).first().scrollIntoViewIfNeeded();
     await p.evaluate(()=>document.fonts.ready);await p.waitForTimeout(160);
     const out=await p.evaluate(()=>Array.from(document.querySelectorAll('html,.principles-doc,.effect-summary,.effect-summary > div,.rework-comparison,.rework-comparison table,.wf-intro,.wf-grid,.wf-card,.wf-person')).filter(el=>el.scrollWidth>el.clientWidth+2).map(el=>[el.className,el.scrollWidth,el.clientWidth]));
     if (name==='rework') {
       const summary=p.locator('.effect-summary').first();
       const cols=await summary.locator(':scope > div').evaluateAll(items=>{
         const tops=items.map(el=>Math.round(el.getBoundingClientRect().top));
         return [items.length,tops.filter(y=>y===tops[0]).length];
       });
       await summary.screenshot({path:path.join(output,'effects-'+width+'.png')});
       assert.deepEqual(cols,[4,width>920?4:2], 'summary columns '+width);
       await p.locator(focus).first().scrollIntoViewIfNeeded();
     }
     await shot(p,name+'-'+width);
     assert.deepEqual(out,[],name+width+JSON.stringify(out));
   }
   await p.setViewportSize({width:1440,height:950});
 }
 const worktab=p=>p.locator('[data-act="evo-subtab"][data-sub="workflows"]');
 const evo=p=>p.locator('.nav-tab[data-route="evolution"]');
 const confirm=p=>p.locator('[data-act="wf-confirm"]');
 let a,b;
 try{
   a=await login('tok-owner-v2');
   await a.goto(base+'/#principles');
   await a.getByRole('heading',{name:'怎样接回同一个任务'}).waitFor();
   assert.ok(a.url().endsWith('#principles'));
   await widths(a,'principles','.principles-doc h1');
   await a.locator('.principles-doc svg[role="img"]').scrollIntoViewIfNeeded();await shot(a,'evidence');
   await a.reload();await a.getByRole('heading',{name:'操作流程怎样形成与共享'}).waitFor();
   await a.locator('.nav-tab[data-route="overview"]').click();
   if(await a.locator('[data-at=detail-mode]').count()){
     await a.locator('#sky').waitFor();
     await a.locator('.topbar-utilities summary').click();
     await a.locator('[data-at=detail-mode]').click();
   }
   await a.locator('.overview-actions [data-route="principles"]').click();
   await a.getByRole('heading',{name:'什么结果能改变推荐'}).waitFor();
   checks.push('task handoff and outcome diagrams, reload and overview entry at four widths');
   await evo(a).click();await a.getByText('真实效果面板',{exact:true}).first().waitFor();
   await a.locator('.rework-comparison').waitFor();
   await shot(a,'metrics');
   await widths(a,'rework','.rework-comparison');
   assert.match(await a.locator('.rework-comparison').innerText(), /重复纠正/);
   checks.push('current vs previous observation windows at four widths');
   await worktab(a).click();await a.locator('.wf-card').waitFor();
   assert.equal(await a.locator('.wf-card ol li').count(),2);
   assert.match(await a.locator('.wf-card').innerText(),/2 个独立会话/);
   await a.locator('.wf-sharing summary').click();
   await widths(a,'workflows','.wf-card');
   await a.locator('.wf-card details:not(.wf-sharing) summary').click();
   const skill=await a.locator('.wf-card pre').textContent();
   assert.ok(skill.startsWith('---'));assert.doesNotMatch(skill,/私有背景|test-owner|show1|show2/);
   const wait=a.waitForEvent('download');await a.locator('[data-act="wf-download"]').click();
   const file=await wait;assert.equal(file.suggestedFilename(),'SKILL.md');
   assert.equal(fs.readFileSync(await file.path(),'utf8'),skill);
   checks.push('ordered private draft, responsive layouts and verified Markdown download');
   b=await login('tok-peer-v2');
   await b.goto(base+'/#evolution');await worktab(b).waitFor();
   const peerDrafts=async()=>{
     const [status,data]=await b.evaluate(async()=>{const r=await fetch('/api/console-v2/workflows?owner_id=admin_owner',{cache:'no-store'});return [r.status,await r.json()];});
     assert.equal(status,200);assert.equal(data.is_owner,false);return data.drafts;
   };
   assert.deepEqual(await peerDrafts(),[]);
   async function toggle(expected){
     const summary=a.locator('.wf-sharing summary');
     if(!await a.locator('.wf-sharing').evaluate(d=>d.open))await summary.click();
     await a.locator('[data-act="wf-select"][data-viewer="peer_viewer"]').click();
     assert.match(await confirm(a).innerText(),expected?/确认共享/:/确认撤回/);
     assert.equal((await peerDrafts()).length,expected?0:1);
     const wait=a.waitForResponse(r=>r.url().includes('workflows/share')&&r.request().method()==='POST');
     await confirm(a).click();assert.equal((await wait).status(),200);
     await a.locator('.wf-sharing summary').filter({hasText:expected?'1 人可见':'0 人可见'}).waitFor();
   }
   await toggle(true);
   const shared=await peerDrafts();assert.equal(shared.length,1);assert.equal(shared[0].skill,skill);
   assert.deepEqual(Object.keys(shared[0]).sort(),['id','project','skill','steps']);
   checks.push('no implicit share, owner confirmation, separate viewer receives only reviewed content');
   if(await b.locator('[data-at=library]').count())await b.locator('[data-at=library]').click();
   await b.locator('#ctx-lib-sel').selectOption('admin_owner');
   await b.locator('.foreign-lib-bar').waitFor();await evo(b).click();await worktab(b).click();
   await b.locator('.wf-card').waitFor();assert.equal(await b.locator('.wf-sharing').count(),0);
   assert.match(await b.locator('.wf-card').innerText(),/只读共享/);await shot(b,'peer');
   await toggle(false);assert.deepEqual(await peerDrafts(),[]);
   await b.locator('[data-act="wf-reload"]').click();await b.getByText('暂无共享流程').waitFor();
   assert.equal(await b.locator('.wf-card').count(),0);await shot(b,'revoked');
   checks.push('read-only peer UI and revoke on reload');assert.deepEqual(errors,[]);
   fs.writeFileSync(path.join(output,'browser-results.json'),JSON.stringify({checks,errors},null,2));
   console.log(checks);
 }catch(e){
    for (const [p,label] of [[a,'owner'],[b,'peer']])if(p&&!p.isClosed()&&p.url().startsWith(base+'/')){
      await shot(p,label+'-failure');
      console.error(label,new URL(p.url()).pathname);
    }
    console.error(checks,errors);throw e;
 }finally{try{await Promise.allSettled(contexts.map(c=>c.close()));}finally{await browser.close();}}
})().catch(e=>{console.error(e);process.exitCode=1;});
