// Synthetic HTTP only. Mutations below affect the in-memory fixture, never production.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert=require('node:assert/strict'),http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const assets=process.env.CONSOLE_V2_ROOT || path.resolve(__dirname,'../../evolvmem/web_static/v2');
const out=process.env.EVOLVMEM_SCREENSHOTS || '/tmp/history-date-browser';
const requests=[],posts=[],errors=[],checks=[];let deleted=false,failPage=false;
const blocks=Array.from({length:45},(_,i)=>({block_id:'block-'+i,title:'&#x20;长会话阅读测试 '+i,projects:['folder'],message_count:116,turn_count:29,observed_first_at:'2026-11-17T01:00:00Z',observed_last_at:'2026-11-17T02:00:00Z',workspace_path:'C:\\Synthetic\\Reader'}));
const messages=Array.from({length:116},(_,i)=>({ordinal:i,role:i<2?'user':i<4?'assistant':i%2?'assistant':'user',recorded_at:'2026-11-17T02:00:00Z',content:i===1?'<skill>\n'+'Injected instruction\n'.repeat(100)+'</skill>':i===2?'## 正文标题\n\n第一段\n第二行\n\n```js\nconst value = 1;\n```':('第 '+i+' 条消息\n保留段落换行。\n'+'正常对话内容 '.repeat(12))}));
const server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,'http://fixture');
  if(url.pathname.startsWith('/api/') || url.pathname==='/auth/ops/status') {
    let data={ok:true};
    if(req.method==='POST'){let text='';for await(const chunk of req)text+=chunk;const body=JSON.parse(text || '{}');posts.push(body);if(body.action==='delete')deleted=true;else if(body.action==='restore')deleted=false;}
    else if(url.pathname==='/api/auth/me' || url.pathname==='/auth/ops/status')data={central_sso:true,authenticated:true,user_scope:'reader-fixture',native_status:'ready',name:'隔离验收用户',csrf_token:'fixture'};
    else if(url.pathname.endsWith('/me'))data={ok:true,current_user:{id:'owner'},libraries:[{id:'owner',display_name:'本人测试库',can_manage_history:true,can_manage_experience:true},{id:'peer',display_name:'授权只读库',can_manage_history:false,can_manage_experience:false}]};
    else if(url.pathname.endsWith('/history')) {
      requests.push(url.search);const view=url.searchParams.get('view'),from=url.searchParams.get('date_from'),to=url.searchParams.get('date_to');const hits=blocks.filter(b=>{const day=new Date(new Date(b.observed_last_at).getTime()+8*3600000).toISOString().slice(0,10);return (!from||day>=from)&&(!to||day<=to);});
      if(view==='projects')data={ok:true,projects:deleted?[]:[{project:'folder',display_name:'测试文件夹',workspace_path:'C:\\Synthetic\\Reader',block_count:hits.length,total_block_count:45}],unassigned_count:161};
      if(view==='trash')data.items=deleted?[{kind:'workspace',key:'folder',title:'测试文件夹',block_count:45}]:[];
      if(view==='project' || view==='unassigned')data.blocks=hits;
      if(view==='search')data.items=hits.slice(0,2);
      if(view==='turns'){const offset=Number(url.searchParams.get('offset') || 0),limit=Number(url.searchParams.get('limit') || 40),end=Math.min(116,offset+limit);if(failPage && offset>0){res.statusCode=503;data={ok:false,error:'temporary'};}else data={ok:true,messages:messages.slice(offset,end),has_more:end<116,next_offset:end};}
    }
    res.setHeader('Content-Type','application/json');return res.end(JSON.stringify(data));
  }
  const file=path.resolve(assets,url.pathname==='/v2/'?'index.html':url.pathname.replace(/^\/v2\//,''));
  if(!file.startsWith(path.resolve(assets)+path.sep)||!fs.existsSync(file)){res.statusCode=404;return res.end();}
  res.setHeader('Content-Type',file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(file));
});
(async()=>{
 fs.mkdirSync(out,{recursive:true});await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_EXECUTABLE_PATH?{executablePath:process.env.PLAYWRIGHT_EXECUTABLE_PATH}:{}),args:['--no-sandbox','--no-proxy-server']});
 const page=await browser.newPage({viewport:{width:1280,height:800}});page.setDefaultTimeout(12000);page.on('pageerror',e=>errors.push(e.message));
 const check=(name,pass,detail)=>{checks.push({name,pass,detail});assert(pass,name+': '+JSON.stringify(detail));};
 try {
  await page.goto(`http://127.0.0.1:${server.address().port}/v2/#history`);await page.waitForSelector('.chat-bubble');
  await page.locator('.history-dates summary').click();check('native calendar inputs',await page.locator('.history-dates input[type=date]').count()===2);
  await page.locator('#hist-date-from').fill('2026-11-18');await page.locator('#hist-date-to').fill('2026-11-17');await page.locator('[data-history-date-apply]').click();await page.waitForSelector('#hist-date-error:not(:empty)');check('invalid range stays unapplied',await page.evaluate(()=>!EvolvMemV2.state.histDateFrom));
  await page.locator('#hist-date-from').fill('2026-11-17');await page.locator('[data-history-date-apply]').click();await page.waitForFunction(()=>EvolvMemV2.state.histDateFrom==='2026-11-17'&&!EvolvMemV2.state.histDateLoading);check('apply returns keyboard focus',await page.locator('.history-dates summary').evaluate(el=>el===document.activeElement));check('date request reaches directory and contents',requests.filter(q=>new URLSearchParams(q).get('date_from')==='2026-11-17').some(q=>new URLSearchParams(q).get('view')==='project'));check('folder displays matches and complete size',(await page.locator('#hist-proj-toggle').innerText()).includes('匹配 45 / 全部 45'));
  await page.locator('[data-act="history-load-more"]').click();await page.waitForFunction(()=>document.querySelectorAll('.chat-bubble').length===80);check('date selection leaves full transcript pagination',await page.locator('[data-message-index="79"]').count()===1);
  await page.locator('.history-dates summary').click();await page.locator('#hist-date-from').fill('2000-01-01');await page.locator('#hist-date-to').fill('2000-01-01');await page.locator('[data-history-date-apply]').click();await page.waitForFunction(()=>!EvolvMemV2.state.histDateLoading);check('empty range removes stale messages',await page.locator('.chat-bubble').count()===0 && (await page.locator('.history-empty').first().innerText()).includes('没有找到'));
  await page.locator('.history-dates summary').click();await page.locator('[data-history-date-clear]').click();await page.waitForSelector('.chat-bubble');check('clear restores full date scope',await page.evaluate(()=>EvolvMemV2.state.histDateFrom===''&&EvolvMemV2.state.histDateTo===''));
  await page.locator('.history-dates summary').click();await page.locator('[data-history-date-preset="7"]').click();await page.waitForFunction(()=>!EvolvMemV2.state.histDateLoading);check('preset applies real dates',await page.evaluate(()=>/^\d{4}-\d{2}-\d{2}$/.test(EvolvMemV2.state.histDateFrom)));
  await page.setViewportSize({width:320,height:800});await page.locator('.history-dates summary').click();const rect=await page.locator('.history-dates-panel').boundingBox();check('mobile date calendar fits viewport',rect.x>=0&&rect.x+rect.width<=321,rect);await page.locator('#hist-date-from').focus();await page.keyboard.press('Escape');check('escape closes and returns focus',await page.locator('.history-dates').getAttribute('open')===null&&await page.locator('.history-dates summary').evaluate(el=>el===document.activeElement));await page.screenshot({path:path.join(out,'calendar-320.png'),fullPage:true});check('no JS errors',errors.length===0,errors);check('no mutation',posts.length===0);
 } catch(e){await page.screenshot({path:path.join(out,'failure.png'),fullPage:true});throw e;}
 finally {fs.writeFileSync(path.join(out,'results.json'),JSON.stringify({checks,errors,posts},null,2));console.log(JSON.stringify({checks,errors,posts}));await browser.close();server.close();}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
