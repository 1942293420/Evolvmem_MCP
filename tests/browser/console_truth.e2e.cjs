// Isolated HTTP frontend fixture. This script never points mutations at production.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs = require('node:fs'), path = require('node:path'), http = require('node:http'), assert = require('node:assert/strict');
const assets = process.env.CONSOLE_V2_ROOT || path.resolve(__dirname, '../../evolvmem/web_static/v2');
const output = process.env.EVOLVMEM_SCREENSHOTS || '/tmp/console-truth-browser';
const me = { ok: true, current_user: { id: 'owner', is_admin: true }, libraries: [{ id: 'owner', display_name: '本人库', can_manage_history: true, can_manage_experience: true }, { id: 'peer', display_name: '授权库', can_read_history: true, can_read_experience: true }], policy: { experience_gate_mode: 'review' } };
let mode = 'normal', posts = 0, lastReview = null;
const inboxRows = ['first', 'second', 'third'].map((uid, i) => ({uid, source_track:'live', state:'review', group_size:uid==='second' ? 2 : 1, problem:'待审问题 ' + (i+1)}));
const pitfallNote = {id:'pitfall-original-1',revision:3,manual:true,problem:'运费接口重复返回同一页',
  solution:'核对原始游标和第二页的第一条订单。',reusable_experience:'游标未变化时先停止翻页。',
  requirements:[{key:'os',value:'linux'},{key:'tool',value:'bash'}]};
const pitfallEvents = ['delivered','offered','silent'].map((state,i)=>({time:'2026-11-19T04:00:07Z',
  project:i===2?'':'数据核对',session:'check-'+i,event_key:'abc'[i].repeat(64),fingerprint:'abc'[i].repeat(12),
  kind:'code',state,note_id:null,problem:null}));
let savedBinding={note_id:null,note_revision:null,revision:0}, delayedBinding=null;
function pitfallResponse() {
  const row=pitfallEvents[1];
  return {ok:true,binding:{project:row.project,session_id:row.session,event_key:row.event_key,fingerprint:row.fingerprint,
    ...savedBinding,choices:[pitfallNote]}};
}
const hbTargets = {projects:[{project:'验收项目',directory:'/tmp/fixture-project'}],filenames:['AGENTS.md','CLAUDE.md'],
  unconfigured_projects:1,unscoped_notes:1};
let handbookReceipt = null;
const hbDraft = {owner_id:'owner',project:'验收项目',filename:'AGENTS.md',preview_id:'a'.repeat(64),
  sources:[{basis:'explicit',id:'note-explicit',rule:'检查代码前先读变更说明',revision:1}],
  omitted:{budget:0,invalid_rule:0},token_upper_bound:108,token_limit:1500,
  diff:'--- a/AGENTS.md\n+++ b/AGENTS.md\n@@ -1 +1,2 @@\n 手工规则\n+- 个人习惯 · 检查代码前先读变更说明\n'};
const habits = {single_rules:1, active:[], rejected:[], pending:['one','two'].map((uid, i) => ({
  uid, rule:['先核对原表再计算利润','按项目保存测试结果'][i], project:'验收项目', count:2,
  evidence:['会话甲','会话乙'].map((sid,j) => ({session_id:sid,source:'archive:'+(30+j),event:7,quote:i?'不对，按项目保存测试结果':'不对，先核对原表再计算利润'}))
}))};
const lifecycleNote = {id:'confidence-note',problem:'核对发货规则',solution:'检查验证记录',reusable_experience:'先核对反馈',category:'业务经验',
  confidence_a:1,confidence_b:4,stability:.2,revision:5,status:'dormant',origin:'manual'};
const reviewed = {
  uid: 'reviewed', op: 'create', source_track: 'live', category: '业务经验', kind: 'procedure',
  problem: '用户要求按仓别同步库存', solution: '先核对仓别映射，再同步对应库存。',
  reusable_experience: '跨仓同步前要核对仓别映射。', gate_verdict: 'reject', gate_confidence: 1, gate_reason: 'task_log',
  review: { user_verdict: 'accept' }, gate_chain: [
    { layer: 'L0', verdict: 'reject', reason_code: 'task_log', confidence: 1, judge_model: 'rule-l0',
      meta: { task_log_trigger: { field: 'problem', prefix: '用户要求', basis: 'original_text' }, current_task_log_check: 'continue' } },
    { layer: 'L4', verdict: 'pass', confidence: 1, judge_model: 'human_review' }
  ]
};
function api(url) {
  if (url.pathname.endsWith('/pitfall-binding')) {
    assert.deepEqual(Object.fromEntries(url.searchParams),{owner_id:'owner',session_id:'check-1',event_key:pitfallEvents[1].event_key});
    return pitfallResponse();
  }
  if (url.pathname.endsWith('/handbook/preview')) return {ok:true,preview:{...hbDraft,changed:!handbookReceipt,
    last_publication:handbookReceipt}};
  if (url.pathname === '/api/auth/me' || url.pathname === '/auth/ops/status') return { central_sso: true, authenticated: true, user_scope: 'fixture-owner', native_status: 'ready', name: '合成验收账号', csrf_token: 'fixture-csrf' };
  if (url.pathname.endsWith('/me')) return mode === 'restricted' ? { ...me, current_user: { id: 'owner', is_admin: false } } : me;
  if (url.pathname.endsWith('/overview')) return { ok: true, metrics: { active_notes: 0, pending_live: 0, pending_backfill: 0 }, recent_events: [] };
  if (url.pathname.endsWith('/experiences')) return { ok: true, items: url.searchParams.get('status')===lifecycleNote.status ? [lifecycleNote] : [], interception_funnel: { layers: {}, total_intercepted: 0, rescued_total: 0 } };
  if (url.pathname.endsWith('/experience-deliveries')) {
    const common = {note_id:'test-delivery-note', problem:'如何核对运单？', has_note:true, session_id:'chat-fixture',
      channel:'prompt-submit', agent_client:'unified-mcp', model:'unknown', hits:3, delivered_at:'2026-11-18T14:11:12+08:00', check_status:'checked'};
    const earlier = !!url.searchParams.get('before_id');
    return {ok:true, items:earlier ? [{...common, id:700, adoption:'not_used', outcome:'unknown', reason:'user_declined'}] : [
      {...common, id:739, adoption:'unknown', outcome:'unknown', reason:'awaiting_turn_end'},
      {...common, id:735, adoption:'used', outcome:'success', reason:'command_recovered'}], next_before_id:earlier ? null : 735};
  }
  if (url.pathname.endsWith('/experiences/test-delivery-note/trace')) return {ok:true, note:{
    id:'test-delivery-note', problem:'如何核对运单？', solution:'先核对订单。再核对运单。', reusable_experience:'逐笔比对原始单号。', category:'业务经验', revision:2}};
  if (url.pathname.endsWith('/review-inbox/sources')) return {ok:true,next_cursor:null,items:[
    {uid:'second',source_track:'live',session_id:'fixture-new',category:'业务经验',evidence:[{ref:'archive:121#3',quote:'来源甲'}]},
    {uid:'from-backfill',source_track:'backfill',session_id:'fixture-old',category:'系统环境经验',evidence:[{ref:'archive:122#4',quote:'来源乙'}]}]};
  if (url.pathname.endsWith('/review-inbox/guidance')) return {ok:true, items:url.searchParams.get('proposal_uid')==='second' ? [
    {review_id:'real-review-fixture',proposal_uid:'prior',verdict:'reject',reason:'wrong_scope',note:'请写清适用平台',problem:'此前运单校验',solution:'按平台核对运费',reusable_experience:'逐单查运费',changed:{},check:'核对适用平台、环境或范围是否写清',reviewed_at:'2026-11-18T04:00:00Z'}] : []};
  if (url.pathname.endsWith('/review-inbox')) {
    const history = url.searchParams.get('view') === 'reviewed';
    const rows = url.searchParams.get('source_track') === 'backfill' ? [] : history ? [reviewed] : inboxRows;
    const index = rows.findIndex(row => row.uid === url.searchParams.get('after')) + 1;
    const items = rows.slice(index, index + 2);
    return {ok:true, items, counts:{live:inboxRows.length,backfill:0}, next_cursor:rows.length > index+2 ? items[1].uid : null,
      track_agreement:{live:{evaluable_total:0},backfill:{evaluable_total:0}}, shadow_mode:true};
  }
  if (url.pathname.endsWith('/evolution-and-skills')) return { ok: true, personal_habits: habits, handbook_targets:hbTargets,
    owner_id:url.searchParams.get('owner_id') || 'owner',is_owner:!url.searchParams.has('owner_id'),
    pitfall_events: url.searchParams.get('include_pitfalls')==='1' ? pitfallEvents : null, category_gates: {
    enabled: true, thresholds: {partial:[20,80,75], auto:[50,90,85]},
    groups: ['live','backfill'].flatMap(source_track => ['前端经验','业务经验','系统环境经验','数据经验'].map(category => ({
      source_track, category, mode: 'review', reviewed: source_track==='live' && category==='业务经验'?54:0,
      evaluable: source_track==='live' && category==='业务经验'?54:0, agreed: source_track==='live' && category==='业务经验'?50:0,
      recent_agreed: source_track==='live' && category==='业务经验'?16:0, evaluated_at:'2026-11-17T04:00:00Z'}))),
    events:[{source_track:'live',category:'业务经验',from_mode:'auto',to_mode:'review',reason:'rolling_decline',evaluable:54,agreed:50,recent_agreed:16,created_at:'2026-11-17T04:00:00Z'}]
  }, skills_catalog: mode === 'restricted' ? { restricted: true, skills: [] } : { rows: [{ id: 'real-skill', name: 'actual-catalog-entry', description: '真实目录说明', file_count: 3, source: 'fixture' }] } };
  if (url.pathname.endsWith('/pipeline')) return { ok: true, circuits: [], segments: [], llm_usage: [], backfill_cursors: [], backfill_job_stats: [], legacy_cleanups: [] };
  if (url.pathname.endsWith('/control')) return { ok: true, users: [], grants: [], model_reputation: [] };
  if (url.pathname.endsWith('/history')) return { ok: true, projects: [], items: [], blocks: [] };
  return { ok: false, error: 'not_found' };
}
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (url.pathname.startsWith('/api/') || url.pathname === '/auth/ops/status') {
    if (req.method==='GET' && url.pathname.endsWith('/pitfall-binding') && delayedBinding) {
      const pause=delayedBinding; delayedBinding=null; pause.started(); await pause.release;
    }
    if (req.method === 'POST') {
      posts++;
      if (url.pathname.endsWith('/pitfall-binding')) {
        let raw=''; for await (const chunk of req) raw+=chunk;
        const target=savedBinding.note_id ? null : pitfallNote.id, version=target ? pitfallNote.revision : null;
        assert.deepEqual(JSON.parse(raw),{owner_id:'owner',session_id:'check-1',event_key:pitfallEvents[1].event_key,
          expected_revision:savedBinding.revision,note_id:target,note_revision:version,confirmed:true});
        assert.equal(req.headers['x-csrf-token'],'fixture-csrf');
        savedBinding={revision:savedBinding.revision+1,note_id:target,note_revision:version};
        res.setHeader('Content-Type','application/json');return res.end(JSON.stringify(pitfallResponse()));
      }
      if (url.pathname.endsWith('/handbook/publish')) {
        let raw=''; for await (const chunk of req) raw+=chunk;
        assert.deepEqual(JSON.parse(raw), {owner_id:'owner',project:hbDraft.project,filename:hbDraft.filename,confirmed:true,preview_id:hbDraft.preview_id});
        assert.equal(req.headers['x-csrf-token'],'fixture-csrf');
        handbookReceipt={revision:1,published_at:'2026-11-19T10:00:00Z',file_matches:true,source_count:1,after_sha256:'b'.repeat(64)};
        res.setHeader('Content-Type','application/json'); return res.end(JSON.stringify({ok:true,publication:handbookReceipt}));
      }
      if (url.pathname.endsWith('/review-inbox/decide')) {
        let raw=''; for await (const chunk of req) raw+=chunk;
        lastReview=JSON.parse(raw);
        const inboxIndex = inboxRows.findIndex(row => row.uid === lastReview.proposal_uid);
        if (inboxIndex >= 0) inboxRows.splice(inboxIndex, 1);
        const index = habits.pending.findIndex(h => h.uid === lastReview.proposal_uid);
        if (index >= 0) {
          const [candidate] = habits.pending.splice(index, 1);
          if (lastReview.user_verdict === 'accept') habits.active.push({...candidate,id:'note-one',problem:'核对顺序',solution:candidate.rule,origin:'confirmed_inference'});
          else habits.rejected.push({...candidate,note:lastReview.note});
        }
        res.setHeader('Content-Type','application/json'); return res.end(JSON.stringify({ok:true}));
      }
      if (url.pathname.endsWith('/experiences/write')) {
        let raw=''; for await (const chunk of req) raw+=chunk;
        const data=JSON.parse(raw);
        if (data.kind==='habit' && data.action==='create') {
          assert.deepEqual(data.scope,{project:'验收项目'});
          const note={id:'note-explicit',revision:1,rule:data.reusable_experience,project:data.scope.project,origin:'explicit',problem:data.problem,solution:data.solution};
          habits.active.push(note);
          res.setHeader('Content-Type','application/json'); return res.end(JSON.stringify({ok:true,note}));
        }
        assert.equal(data.note_id,lifecycleNote.id);
        assert.equal(data.expected_revision,lifecycleNote.revision);
        assert.equal(data.action,lifecycleNote.status==='dormant' ? 'wake' : 'sleep');
        assert.ok(data.request_id);
        lifecycleNote.status=data.action==='wake'?'active':'dormant';
        lifecycleNote.revision++;
        return res.end(JSON.stringify({ok:true,note:lifecycleNote}));
      }
    }
    res.setHeader('Content-Type', 'application/json');
    if (mode === 'failed') { res.statusCode = 503; return res.end(JSON.stringify({ ok: false, error: 'fixture_unavailable' })); }
    return res.end(JSON.stringify(api(url)));
  }
  const rel = url.pathname === '/' ? 'index.html' : url.pathname.replace(/^\/v2\/?/, '') || 'index.html';
  const file = path.resolve(assets, rel);
  if (!file.startsWith(path.resolve(assets) + path.sep) || !fs.existsSync(file)) { res.statusCode = 404; return res.end(); }
  res.setHeader('Content-Type', file.endsWith('.js') ? 'text/javascript' : file.endsWith('.css') ? 'text/css' : 'text/html');
  res.end(fs.readFileSync(file));
});
(async () => {
  fs.mkdirSync(output, { recursive: true });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE, headless: true, args: ['--no-sandbox', '--no-proxy-server'] });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const errors = [], checks = [];
  page.on('pageerror', err => errors.push(err.message));
  try {
    await page.goto(base + '/v2/');
    await page.waitForFunction(() => EvolvMemV2.state.apiMode === 'live' && !!EvolvMemV2.state.liveMetrics);
    assert.match(await page.locator('#workspace-main').innerText(), /0 条/);
    await page.screenshot({ path: path.join(output, '01-overview.png'), fullPage: true });
    checks.push('real zero overview; static process explanation instead of fabricated telemetry');
    for (const route of ['review-inbox', 'experiences', 'history', 'evolution', 'skills', 'control']) {
      await page.locator(`[data-act="goto-tab"][data-route="${route}"]`).first().click();
      await page.waitForFunction(r => EvolvMemV2.state.route === r, route);
      await page.waitForTimeout(60);
      const text = await page.locator('#workspace-main').innerText();
      assert.doesNotMatch(text, /68\.5%|87\.5%|6\.2%|74\/74|2\/2|全量在线|在线健康/);
    }
    await page.locator('[data-act="goto-tab"][data-route="evolution"]').first().click();
    const gates = page.getByRole('region', {name:'按类别自动晋升与回退'});
    await gates.getByText('最近回退提醒', {exact:false}).waitFor();
    assert.equal(await gates.locator('tbody tr').count(), 8);
    assert.match(await gates.locator('tbody tr').nth(1).innerText(), /50\/54/);
    assert.match(await gates.getByRole('status').innerText(), /16\/20/);
    await gates.getByText('档位与计算规则', {exact:true}).click();
    await gates.getByText('部分自动至少需要 20 条', {exact:false}).waitFor();
    await gates.screenshot({path:path.join(output, '09-category-gates.png'),animations:'disabled'});
    checks.push('eight real calibration groups, thresholds, dated rollback and review entry');
    await page.getByRole('button',{name:'查看休眠经验'}).click({timeout:3500});
    await page.getByText('可信成功 0 次，失败 3 次',{exact:false}).waitFor();
    await page.getByRole('button',{name:'唤醒经验'}).click();
    await page.waitForFunction(()=>!EvolvMemV2.state.expLoading && !EvolvMemV2.state.experiences.length);
    await page.locator('#exp-f-status').selectOption('active');
    await page.getByRole('button',{name:'暂停主动推荐'}).click();
    await page.waitForFunction(()=>!EvolvMemV2.state.expLoading && !EvolvMemV2.state.experiences.length);
    checks.push('Chinese confidence details, dormant search, reversible owner wake and sleep use revisioned writes');
    await page.locator('#top-nav [data-route="evolution"]').click();
    await page.getByRole('button', {name:'查看曝光与采用记录'}).click();
    const usage = page.locator('.drawer[role="dialog"]');
    await usage.getByText('等待本轮结束', {exact:true}).waitFor();
    await usage.getByText('已采用', {exact:true}).waitFor();
    await usage.getByText('验证成功', {exact:true}).waitFor();
    await usage.screenshot({path:path.join(output,'08-usage-records.png'),animations:'disabled'});
    await usage.getByRole('button', {name:'如何核对运单？'}).first().click();
    for (const source of ['如何核对运单？','先核对订单。再核对运单。','逐笔比对原始单号。']) await usage.getByText(source,{exact:true}).waitFor();
    await usage.screenshot({path:path.join(output,'09-usage-original.png'),animations:'disabled'});
    await usage.getByRole('button',{name:'返回采用记录'}).click();
    await usage.getByRole('button',{name:'查看更早记录'}).click();
    await usage.getByText('未采用',{exact:true}).waitFor();
    await usage.getByRole('button',{name:'如何核对运单？'}).click();
    await usage.getByRole('button',{name:'返回采用记录'}).click();
    await usage.getByText('未采用',{exact:true}).waitFor();
    await page.setViewportSize({width:390,height:844});
    assert.equal(await usage.evaluate(el => el.scrollWidth <= el.clientWidth+1), true);
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:1440,height:1000});
    checks.push('per-delivery Chinese adoption and evidence, linked full original, mobile layout and pagination round trip');
    await page.locator('[data-act="evo-subtab"][data-sub="habits"]').click();
    const candidate = page.locator('article').filter({has:page.getByRole('heading',{name:'先核对原表再计算利润'})});
    await candidate.locator('summary').click();
    await candidate.getByText('会话 会话甲 · archive:30 第 7 条').waitFor();
    await candidate.getByText('会话 会话乙 · archive:31 第 7 条').waitFor();
    await candidate.getByRole('button',{name:'确认并生效'}).click();
    await page.getByText('重复纠偏后由本人确认 · 验收项目').waitFor();
    const reject = page.locator('article').filter({has:page.getByRole('heading',{name:'按项目保存测试结果'})});
    await reject.getByLabel('审核理由（选填）').fill('仅适用本次');
    await reject.getByRole('button',{name:'驳回候选'}).click();
    await page.getByText('已驳回的候选（1）').click();
    await page.getByText('我的审核理由 · 仅适用本次').waitFor();
    await page.getByRole('button',{name:'明确指定个人习惯'}).click();
    await page.locator('#habit-project').fill('验收项目');
    await page.locator('#new-exp-prob').fill('检查代码前');
    await page.locator('#new-exp-sol').fill('先读变更说明');
    await page.locator('#new-exp-reus').fill('检查代码前先读变更说明');
    await page.locator('#new-exp-submit').click();
    await page.waitForFunction(() => document.querySelector('#new-exp-submit')?.textContent==='已保存');
    await page.locator('[data-act="close-modal"]').last().click();
    await page.getByText('用户明确指定 · 验收项目').waitFor();
    await page.screenshot({path:path.join(output,'11-personal-habits.png'),fullPage:true});
    checks.push('two distinct quotes, real confirmation and dismissal requests, explicit habit form and scoped read-back');
    await page.locator('[data-act="evo-subtab"][data-sub="handbook"]').click();
    const writesBeforePreview = posts;
    assert.equal(await page.getByRole('button',{name:'确认发布至 AGENTS.md'}).count(),0);
    await page.getByRole('button',{name:'生成草稿与差异'}).click();
    const diff = page.getByRole('region',{name:'文件差异'});
    await diff.getByText('108 / 1500',{exact:false}).waitFor();
    assert.match(await diff.locator('pre').innerText(),/\+- 个人习惯/);
    assert.equal(posts,writesBeforePreview);
    await page.screenshot({path:path.join(output,'02-handbook-preview.png'),fullPage:true});
    await diff.getByRole('button',{name:'确认发布至 AGENTS.md'}).click();
    await page.getByRole('region',{name:'最近发布'}).getByText('当前文件与发布回执一致。').waitFor();
    assert.equal(posts,writesBeforePreview+1);
    await page.getByRole('button',{name:'报错避坑',exact:true}).click();
    const failures=page.locator('section').filter({has:page.getByRole('heading',{name:'报错避坑记录'})});
    for(const status of ['已交付','已匹配，等待交付回执','未发提醒']) await failures.getByText(status,{exact:true}).waitFor();
    await failures.screenshot({path:path.join(output,'13-pitfall-events.png')});
    checks.push('observed tool failures display separate receipt states without exposing private note text');
    const row=failures.getByRole('row').filter({hasText:'check-1'});
    const enter=row.getByRole('button',{name:'关联已有避坑经验'});
    assert.equal(await failures.getByRole('row').filter({hasText:'check-2'}).getByRole('button').count(),0);
    await enter.click();
    const panel=page.getByRole('region',{name:'关联已有避坑经验'});
    await panel.getByLabel('选择已有避坑或手工经验').selectOption(pitfallNote.id);
    for(const text of ['数据核对','check-1',pitfallEvents[1].fingerprint,'12:00:07',pitfallNote.problem,
      pitfallNote.solution,pitfallNote.reusable_experience]) assert.ok((await panel.innerText()).includes(text),text);
    const conditions=panel.getByRole('region',{name:'适用条件'});
    assert.match(await conditions.innerText(),/操作系统[\s\S]*linux[\s\S]*工具[\s\S]*bash/);
    const beforeBinding=posts;
    await panel.getByRole('button',{name:'核对关联'}).click();
    assert.match(await conditions.innerText(),/操作系统[\s\S]*linux[\s\S]*工具[\s\S]*bash/);
    assert.equal(posts,beforeBinding);
    await page.setViewportSize({width:390,height:850});
    assert.equal(await panel.evaluate(p=>p.scrollWidth<=p.clientWidth+1),true);
    await page.waitForFunction(()=>!document.querySelector('#toast-box .toast'));
    await panel.screenshot({path:path.join(output,'14-pitfall-binding-mobile.png')});
    await panel.getByRole('button',{name:'确认关联',exact:true}).click();
    await panel.getByText('已关联所选经验。',{exact:true}).waitFor();
    await row.getByText('已匹配，等待交付回执',{exact:true}).waitFor();
    assert.equal(posts,beforeBinding+1);
    await panel.getByRole('button',{name:'解除关联',exact:true}).click();
    assert.equal(posts,beforeBinding+1);
    await panel.getByRole('button',{name:'确认解除关联',exact:true}).click();
    await panel.getByText('已解除关联。',{exact:true}).waitFor();
    assert.equal(posts,beforeBinding+2);
    await page.setViewportSize({width:1440,height:1000});
    await panel.getByRole('button',{name:'关闭',exact:true}).click();
    let resumeRead;
    const release=new Promise(resolve=>{resumeRead=resolve;});
    const started=new Promise(resolve=>{delayedBinding={started:resolve,release};});
    await enter.click(); await started;
    try {
      await page.locator('#ctx-lib-sel').selectOption('peer');
      await page.waitForFunction(()=>EvolvMemV2.state.libraryCtx==='peer' && EvolvMemV2.session.dataReady);
      const late=page.waitForResponse(r=>r.url().includes('/pitfall-binding?'));
      resumeRead();await late;
      assert.equal(await panel.count(),0);
      assert.equal(await page.getByText(pitfallNote.solution,{exact:true}).count(),0);
      await page.locator('#ctx-lib-sel').selectOption('owner');
      await enter.waitFor();
      assert.equal(await panel.count(),0);
      assert.equal(posts,beforeBinding+2);
    } finally { resumeRead(); }
    checks.push('owner inspects the observed event and original text, confirms link and removal, and rejects late reads across library switches');
    await page.locator('[data-act="goto-tab"][data-route="skills"]').first().click();
    await page.locator('[data-act="open-skill-detail"]').first().click();
    assert.equal(await page.getByRole('button', { name: '反事实评测 · 待开发', exact: true }).isDisabled(), true);
    assert.doesNotMatch(await page.locator('#workspace-main').innerText(), /已写入本地|Token 节省.*31|3 个达标/);
    await page.screenshot({ path: path.join(output, '03-skill-details.png'), fullPage: true });
    checks.push('project handbook displays its diff and sources before one explicit write, verified receipt; planned Skill actions disabled');
    await page.locator('[data-act="goto-tab"][data-route="review-inbox"]').first().click();
    const proposal = page.locator('button[data-act="select-proposal"][data-uid="second"]');
    await proposal.waitFor({ timeout: 5000 });
    await page.getByRole('button',{name:'下一页'}).click();
    await page.locator('[data-act="select-proposal"][data-uid="third"]').waitFor();
    await page.getByRole('button',{name:'上一页'}).click();
    await proposal.waitFor();
    await proposal.focus();
    await page.keyboard.press('Enter');
    await page.waitForFunction(() => EvolvMemV2.state.selectedProposalUid === 'second');
    assert.equal(await proposal.evaluate(el => el === document.activeElement), true);
    await page.getByRole('button',{name:'查看同组来源',exact:false}).click();
    const sourceGroup = page.getByRole('region',{name:'同组提案来源'});
    await sourceGroup.getByRole('button',{name:'archive:122#4'}).waitFor();
    assert.match(await sourceGroup.innerText(), /from-backfill/);
    assert.match(await sourceGroup.innerText(), /fixture-new/);
    await page.getByRole('button',{name:'收起来源',exact:false}).click();
    const guidance = page.getByRole('region',{name:'相似候选的审核依据'});
    await guidance.getByText('上次驳回', {exact:false}).waitFor();
    await guidance.locator('summary').click();
    await guidance.getByText('做法 · 按平台核对运费').waitFor();
    const noteField=page.getByLabel('审核理由（选填）');
    await page.getByRole('button',{name:'已有原始证据',exact:true}).click();
    assert.equal(await noteField.inputValue(),'已有原始证据');
    await noteField.fill('已注明平台并复核运费');
    await page.getByRole('button',{name:'驳回提议',exact:false}).click();
    assert.equal(await noteField.inputValue(),'已注明平台并复核运费');
    await page.screenshot({path:path.join(output,'10-review-guidance.png'),animations:'disabled'});
    checks.push('historical human reason, source text, preserved rationale draft');
    await page.locator('.prop-check[data-uid="first"]').check();
    assert.equal(await page.evaluate(() => EvolvMemV2.state.selectedProposalUid), 'second');
    await page.getByRole('button', {name: '查看各环节'}).click();
    const dialog = page.locator('.drawer[role="dialog"]');
    await dialog.getByText('基础规则检查', {exact:false}).first().waitFor();
    assert.equal(await dialog.locator('.gate-step .badge').allTextContents().then(labels => labels.every(x => x === '盲审中')), true);
    assert.doesNotMatch(await dialog.innerText(), /rule-l0|建议不入库|1\.0/);
    await page.keyboard.press('Escape');

    await page.getByRole('button',{name:'编辑措辞',exact:false}).click();
    await page.locator('#edit-sol-second').fill('保留并核对审核修订');
    await page.getByRole('button',{name:'保存修订'}).click();
    const approve=page.locator('[data-act="approve-prop"][data-uid="second"]');
    let finishPost, startedPost, decisionRequests=0;
    const waitingPost=new Promise(resolve=>{startedPost=resolve;});
    const releasePost=new Promise(resolve=>{finishPost=resolve;});
    let startedRetry, releaseRetry;
    const retryStarted=new Promise(resolve=>{startedRetry=resolve;});
    const finishRetry=new Promise(resolve=>{releaseRetry=resolve;});
    await page.route('**/api/console-v2/review-inbox/decide', async route=>{
      decisionRequests++;
      if(decisionRequests===1){
        startedPost(); await releasePost;
        return route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({ok:false,error:'review_edit_verification_unavailable'})});
      }
      if(decisionRequests===2){startedRetry();await finishRetry;}
      return route.continue();
    });
    const btnBox=await approve.boundingBox();
    await page.mouse.dblclick(btnBox.x+btnBox.width/2,btnBox.y+btnBox.height/2);
    await waitingPost;
    try {
      await page.getByRole('status').filter({hasText:'正在提交'}).waitFor({timeout:3000});
      assert.equal(await approve.isDisabled(),true);
      assert.equal(decisionRequests,1);
    } finally { finishPost(); }
    await page.getByText('暂时无法核对修订稿与相似经验。本次未采纳，修订内容已保留，请稍后重试。').waitFor();
    assert.equal(await approve.isEnabled(),true);
    assert.equal(await noteField.inputValue(),'已注明平台并复核运费');
    await page.getByText('保留并核对审核修订',{exact:true}).waitFor();
    await approve.click(); await retryStarted;
    try {
      await page.locator('#proposal-open-first').click();
      await page.getByRole('button',{name:'编辑措辞',exact:false}).click();
      await page.locator('#edit-sol-first').fill('正在编辑另一张卡');
      const refreshed=page.waitForResponse(r=>r.url().includes('/review-inbox?'));
      releaseRetry(); await refreshed;
      await page.getByRole('button',{name:'新会话队列 (2)',exact:true}).waitFor();
      assert.equal(await page.locator('#edit-sol-first').inputValue(),'正在编辑另一张卡');
      await page.getByRole('button',{name:'取消',exact:true}).click();
    } finally { releaseRetry(); }
    checks.push('double-click sends one edited decision, retry preserves edits and a delayed response preserves the next open editor');
    assert.equal(decisionRequests,2); assert.equal(lastReview.user_verdict,'edit_accept');
    assert.equal(lastReview.edited_payload.solution,'保留并核对审核修订'); assert.equal(lastReview.note,'已注明平台并复核运费');
    await page.unroute('**/api/console-v2/review-inbox/decide');
    await page.getByRole('button',{name:'新会话队列 (2)',exact:true}).waitFor();
    assert.equal(await proposal.count(),0);
    await page.getByRole('button',{name:'已处理记录',exact:true}).click();
    await page.locator('[data-act="select-proposal"][data-uid="reviewed"]').click();
    await page.getByText('人工已采纳 · 已入库', {exact:true}).waitFor();
    const summary = page.getByRole('region', {name: '系统建议'});
    assert.match(await summary.innerText(), /旧规则曾建议不入库[\s\S]*L0[\s\S]*「问题与触发场景」以「用户要求」开头[\s\S]*这条可继续核验/);
    assert.match(await summary.innerText(), /固定规则[\s\S]*1\.0/);
    await page.locator('#drawer-backdrop').waitFor({state:'hidden'});
    await page.screenshot({path:path.join(output,'06-review-reason.png'),animations:'disabled'});
    await page.getByRole('button', {name:'查看各环节'}).click();
    assert.equal(await dialog.locator('.gate-step').count(),10);
    assert.equal(await dialog.locator('[data-gate="L0"] .badge').innerText(),'旧规则曾建议不入库');
    assert.equal(await dialog.locator('[data-gate="L4"] .badge').innerText(),'人工通过');
    assert.equal(await dialog.locator('[data-gate="L2b"] .badge').innerText(),'未记录');
    assert.equal(await dialog.locator('[data-gate="Writer"] .badge').innerText(),'未记录');
    await page.screenshot({path:path.join(output,'07-review-stages.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    assert.equal(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
    await dialog.getByText('技术信息', {exact:true}).click();
    await dialog.getByText('提议编号', {exact:true}).waitFor();
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:1440,height:1000});
    checks.push('rule score, original field, manual outcome, missing L2b and blind results are shown correctly');
    await page.locator('#ctx-lib-sel').selectOption('peer');
    await page.getByText('审阅队列只在本人库开放。', { exact: false }).waitFor({ timeout: 5000 });
    assert.equal(await page.locator('.prop-check').count(), 0);
    await page.locator('#ctx-lib-sel').selectOption('owner');
    await page.locator('button[data-act="select-proposal"]').first().waitFor();
    checks.push('review entries work by keyboard, preserve focus, and remain separate from batch selection; peer queue properly restricted');
    await page.setViewportSize({ width: 390, height: 900 });
    await page.locator('[data-act="goto-tab"][data-route="overview"]').first().click();
    await page.waitForTimeout(100);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2), true);
    await page.screenshot({ path: path.join(output, '04-mobile.png'), fullPage: true });
    for (const width of [390, 768, 1280, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      for (const route of ['overview', 'review-inbox', 'experiences', 'history', 'evolution', 'skills', 'control']) {
        await page.locator(`#top-nav [data-route="${route}"]`).click();
        await page.waitForFunction(wanted => EvolvMemV2.state.route === wanted && !EvolvMemV2.state.pageLoading, route);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2), true, `${route} overflow at ${width}px`);
      }
    }
    checks.push('seven main routes without horizontal overflow at 390, 768, 1280 and 1920px');
    mode = 'restricted'; await page.reload();
    await page.locator('[data-act="goto-tab"][data-route="skills"]').first().click();
    await page.getByRole('heading', { name: 'Skill 目录仅向管理员开放' }).waitFor({ timeout: 5000 });
    assert.doesNotMatch(await page.locator('#workspace-main').innerText(), /已同步目录 0 条|暂无 Skill/);
    checks.push('restricted Skill catalog is not presented as an empty result');
    mode = 'failed'; await page.reload();
    await page.getByRole('heading', { name: /页面数据加载失败|暂时无法核对访问权限/ }).waitFor();
    assert.equal(await page.evaluate(() => EvolvMemV2.state.experiences.length), 0);
    assert.equal(await page.evaluate(() => EvolvMemV2.canWrite()), false);
    await page.screenshot({ path: path.join(output, '05-api-failure.png'), fullPage: true });
    mode = 'normal'; await page.getByRole('button', { name: /重新加载|重新核对/ }).click();
    await page.getByRole('heading', { name: 'Skill 目录', exact: true }).waitFor();
    checks.push('HTTP failure shows error, never demo; retry recovers current page');
    assert.equal(posts, 9); assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({ checks, posts, errors }, null, 2));
    console.log(JSON.stringify({ checks, posts, errors }));
  } finally { await browser.close(); server.close(); }
})().catch(err => { console.error(err); server.close(); process.exitCode = 1; });
