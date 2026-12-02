const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assets = process.env.CONSOLE_V2_ROOT || (fs.existsSync(path.resolve(__dirname, '../../evolvmem/web_static/v2')) ? path.resolve(__dirname, '../../evolvmem/web_static/v2') : path.resolve(__dirname, '../candidate'));
function client(fetch, protocol = 'http:') {
  const context = vm.createContext({ console, setTimeout, clearTimeout,
    location: { protocol, hash: '', pathname: '/v2/' }, fetch });
  const html = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
  for (const [, rawFile] of html.matchAll(/<script src="([^"]+)"/g)) {
    const file = rawFile.split('?')[0];
    if (file.endsWith('sso-session.js')) continue; // Session transport has its own suite and the full-browser fixture.
    vm.runInContext(fs.readFileSync(path.join(assets, file), 'utf8'), context, { filename: file });
  }
  return context.EvolvMemV2;
}
const response = (status, data) => ({ status, json: async () => data });
const me = { ok: true, current_user: { id: 'owner' }, libraries: [], policy: { experience_gate_mode: 'review' } };

test('HTTP boot does not expose prototype records or grant writes before authentication', () => {
  const E = client();
  assert.equal(E.state.apiMode, 'loading');
  assert.equal(E.state.experiences.length, 0);
  assert.equal(E.state.skills.length, 0);
  assert.equal(E.state.proposals.length, 0);
  assert.equal(E.canWrite(), false);
  assert.match(E.renderMain(), /正在连接/);
});

test('offline preview is visibly identified as a demonstration', () => {
  const E = client(undefined, 'file:');
  assert.match(E.renderMain(), /离线演示/);
});

for (const [name, fetch] of [
  ['HTTP 503', async () => response(503, { ok: false, error: 'pg_control_unavailable' })],
  ['network error', async () => { throw Error('offline'); }],
  ['invalid JSON', async () => ({ status: 200, json: async () => { throw Error('bad JSON'); } })],
]) test(`bootstrap ${name} displays an error and never falls back to demonstration data`, async () => {
  const E = client(fetch);
  await E.api.bootstrap();
  assert.notEqual(E.state.apiMode, 'sandbox');
  assert.equal(E.state.experiences.length, 0);
  assert.equal(E.canWrite(), false);
  assert.match(E.renderMain(), /加载失败/);
  assert.match(E.renderMain(), /retry-api/);
});

test('expired login stays at the real login entry', async () => {
  const E = client(async () => response(401, { ok: false, error: 'login_required' }));
  await E.api.bootstrap();
  assert.match(E.renderMain(), /\/auth\/(?:feishu\/)?login/);
  assert.doesNotMatch(E.renderMain(), /授权登录 \(个人主库管理员\)/);
});

test('unimplemented actions cannot mutate live state or claim success even when invoked directly', () => {
  const E = client();
  E.state.apiMode = 'live'; E.state.ownerId = E.state.libraryCtx = 'owner';
  E.state.categoriesEvo = [{ category: '业务经验', mode: 'review' }];
  E.state.skills = [{ id: 'skill', lifecycle: 'draft' }];
  E.state.experiences = [{ id: 'note', status: 'active' }];
  for (const action of ['promote-cat', 'demote-cat', 'toggle-dormant', 'publish-handbook',
    'habit-confirm', 'habit-dismiss', 'eval-skill', 'skill-stage', 'simulate-sync', 'reset-demo', 'restore-exp']) {
    const before = JSON.stringify(E.state);
    E.applyAction(action, { id: 'skill', cat: '业务经验', next: 'active' });
    assert.equal(JSON.stringify(E.state), before, action);
    assert.doesNotMatch(E.lastToast?.msg || '', /已发布|评测完成|已推进|已恢复/);
  }
});

test('empty live evolution pages do not offer a previewless write or claim demonstration results', () => {
  const E = client(); E.state.apiMode = 'live';
  E.state.ownerId = E.state.libraryCtx = 'owner';
  for (const [sub, empty] of [['metrics',/尚未取得/],['habits',/尚未读到/],
    ['handbook',/尚未读到项目目录/],['errsig',/尚未|没有|暂无|未取得|未读取/]]) {
    E.state.evoSubtab = sub;
    const html = E.views.evolution();
    assert.match(html, empty);
    assert.doesNotMatch(html, /data-act="hb-confirm"/);
    assert.doesNotMatch(html, /6\.2%|68\.5%|87\.5%|持续下降|已推进/);
    for (const button of html.matchAll(/<button\b[^>]*data-act="(?:promote-cat|publish-handbook|toggle-dormant|habit-confirm)"[^>]*>/g)) {
      assert.match(button[0], /disabled/);
    }
  }
});

test('successful empty skill catalog clears previous records; catalog metadata is not a generated active Skill', async () => {
  let rows = [{ id: 'real', name: 'actual-skill', description: 'Real catalog description', file_count: 8, source: 'codex' }];
  const E = client(async () => response(200, { ok: true, skills_catalog: { rows } }));
  E.state.apiMode = 'live';
  await E.api.loadEvolutionAndSkills();
  assert.equal(E.state.skills[0].lifecycle, 'catalog');
  assert.equal(E.state.skills[0].tokenCost, null);
  assert.equal(E.state.skills[0].linuxSynced, null);
  assert.equal(E.state.skills[0].mdPreview, null);
  const html = E.views.skills();
  assert.match(html, /actual-skill|Real catalog description/);
  assert.doesNotMatch(html, /3 个达标|正式生效 1|已写入本地 Skills/);
  rows = [];
  await E.api.loadEvolutionAndSkills();
  assert.equal(E.state.skills.length, 0);
  assert.match(E.views.skills(), /暂无/);
});

test('zero overview values remain zero and do not use prototype totals or live health claims', async () => {
  const E = client(async (_url) => response(200, _url.endsWith('/me') ? me : {
    ok: true, metrics: { active_notes: 0, pending_live: 0, pending_backfill: 0 }, recent_events: [],
  }));
  await E.api.bootstrap();
  const html = E.views.overview();
  assert.match(html, /0 条/);
  assert.doesNotMatch(html, /739|全量在线|在线健康|系统环境经验已进入半自动/);
});

test('a failed page read cannot display previous library records and a fresh retry restores real data', async () => {
  let fail = true;
  const E = client(async url => {
    if (url.endsWith('/me')) return response(200, me);
    if (url.includes('/overview')) return response(200, { ok: true, metrics: { active_notes: 1, pending_live: 0, pending_backfill: 0 } });
    return fail ? response(503, { ok: false, error: 'unavailable' }) : response(200, { ok: true, items: [{ id: 'actual', problem: '真实经验', solution: '真实解决办法' }] });
  });
  E.state.apiMode = 'live'; E.state.route = 'experiences';
  E.state.experiences = [{ id: 'old-library', problem: 'previous library secret' }];
  await E.api.loadTab('experiences');
  assert.match(E.renderMain(), /加载失败/);
  assert.doesNotMatch(E.renderMain(), /previous library secret/);
  fail = false;
  await E.api.bootstrap();
  assert.equal(E.state.experiences[0].id, 'actual');
  assert.doesNotMatch(E.renderMain(), /加载失败/);
});

test('switching to a readonly library clears private inbox and pipeline state before requesting data', async () => {
  const E = client(async () => response(200, { ok: true, metrics: { active_notes: 0, pending_live: 0, pending_backfill: 0 } }));
  E.state.apiMode = 'live'; E.state.ownerId = E.state.libraryCtx = 'A'; E.state.route = 'review-inbox';
  E.state.proposals = [{ uid: 'private', track: 'live' }]; E.state.livePipeline = { private: true };
  const loading = E.api.switchLibrary('B');
  assert.equal(E.state.proposals.length, 0);
  assert.equal(E.state.livePipeline, null);
  await loading;
  assert.equal(E.canWrite(), false);
});

test('a history chain delayed at trash cannot write or issue more old-library requests after switching', async () => {
  let release, started;
  const waiting = new Promise(resolve => { started = resolve; });
  const calls = [];
  const E = client(async url => {
    calls.push(url);
    if (url.includes('view=projects')) return response(200, { ok: true, projects: [{ project: 'A-private', block_count: 1 }] });
    if (url.includes('view=trash')) { started(); return new Promise(resolve => { release = resolve; }); }
    return response(200, { ok: true, blocks: [{ block_id: 'A-block' }], messages: [] });
  });
  E.state.apiMode = 'live'; E.state.ownerId = E.state.libraryCtx = 'A';
  const task = E.api.loadHistory(); await waiting;
  E.state.libraryCtx = 'B'; E.state.libraryEpoch += 1; E.clearLiveData();
  release(response(200, { ok: true, items: [] })); await task;
  assert.equal(E.state.historyProjects.length, 0);
  assert.equal(E.state.historyBlocks.length, 0);
  assert.equal(calls.some(url => url.includes('project_id=A-private')), false);
});

test('same-library return after A to B to A also discards the earlier request', async () => {
  let release;
  const E = client(() => new Promise(resolve => { release = resolve; }));
  E.state.apiMode = 'live'; E.state.ownerId = E.state.libraryCtx = 'A';
  const task = E.api.loadExperiences();
  E.state.libraryEpoch += 2;
  release(response(200, { ok: true, items: [{ id: 'stale-A' }] })); await task;
  assert.equal(E.state.experiences.length, 0);
});

test('readonly history actions do not call a write API when invoked directly', () => {
  const E = client(); E.state.apiMode = 'live'; E.state.ownerId = 'A'; E.state.libraryCtx = 'B';
  E.state.historyProjects = [{ key: 'project' }];
  let writes = 0; E.api.manageHistoryProject = () => { writes++; };
  E.applyAction('toggle-proj-del', { key: 'project' });
  assert.equal(writes, 0);
});

test('inbox uses actionable server totals, allows stable paging, and refreshes both badges after a decision', async () => {
  let accepted = false;
  const calls = [];
  const E = client(async (url, opts) => {
    calls.push(url);
    const query = url.split('?')[1] || '';
    if (opts.method === 'POST') {
      accepted = true;
      return response(200, {ok:true});
    }
    if (url.includes('/sources')) {
      const next = query.includes('after=head-source');
      return response(200,{ok:true,next_cursor:next ? null : 'head-source',
        items:[{uid:next?'other-source':'head-source',source_track:next?'backfill':'live',category:'业务经验',
          session_id:'session-'+(next?'B':'A'),evidence:[{ref:next?'archive:22#3':'archive:11#2',quote:'核对原始证据'}]}]});
    }
    if (url.includes('/guidance')) return response(200, {ok:true,items:[]});
    const reviewed = query.includes('view=reviewed'), next = query.includes('after=head');
    const uid = reviewed ? 'head' : next ? 'tail' : accepted ? 'replacement' : 'head';
    return response(200, {ok:true,shadow_mode:true,counts:{live:accepted ? 72 : 73,backfill:3},
      next_cursor: next || reviewed ? null : uid, items:[{uid, state:reviewed ? 'accepted' : 'review',
        source_track:'live',category:'业务经验',problem:uid,group_size:2,
        review: reviewed ? {user_verdict:'accept'} : null}]});
  });
  E.state.apiMode='live'; E.state.ownerId=E.state.libraryCtx='owner'; E.state.route='review-inbox';
  E.state.liveMetrics={pending_live:900,pending_backfill:20,active_notes:12};
  await E.api.loadInbox();
  assert.match(E.views['review-inbox'](), /新会话队列 \(73\)/);
  assert.match(E.views['review-inbox'](), /旧聊天回填 \(3\)/);
  assert.match(E.views['review-inbox'](), /同一规则 · 2 条提案/);
  assert.match(E.views['review-inbox'](), /data-sub="interceptions">门控拦截/);
  assert.match(E.renderTopNav(), />76<\/span>/);
  E.applyAction('review-sources-toggle', {uid:'head'});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(E.views['review-inbox'](), /data-ref="archive:11#2"/);
  E.applyAction('review-sources-more', {uid:'head'});
  await new Promise(resolve => setImmediate(resolve));
  assert.match(E.views['review-inbox'](), /other-source/);
  assert.match(E.views['review-inbox'](), /data-ref="archive:22#3"/);
  E.applyAction('inbox-next', {});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(E.state.proposals[0].uid, 'tail');
  E.applyAction('inbox-prev', {});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(E.state.proposals[0].uid, 'head');
  await E.api.decideProposal('head','accept',null,null);
  assert.equal(E.state.proposals[0].uid,'replacement');
  assert.match(E.renderTopNav(), />75<\/span>/);
  assert.match(E.views['review-inbox'](), /新会话队列 \(72\)/);
  E.applyAction('inbox-view', {view:'reviewed'});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(E.state.proposals[0].status,'approved');
  assert.doesNotMatch(E.views['review-inbox'](), /data-act="approve-prop"/);
  assert.ok(calls.some(url=>url.includes('after=head')));
  assert.ok(calls.every(url=>!url.includes('include_decided')));
});

test('conflicting explicit edits keep the draft and explain how to resolve the existing note', async () => {
  const E = client(async () => response(409,{ok:false,error:'equivalent_note_edit_conflict'}));
  E.state.apiMode='live'; E.state.ownerId=E.state.libraryCtx='owner';
  E.state.proposals=[{uid:'edit-me',track:'live',status:'pending',_edited:true}];
  let message;
  E.toast = msg => {message=msg;};
  const ok = await E.api.decideProposal('edit-me','edit_accept',null,{category:'系统环境经验',importance:9});
  assert.equal(ok,false);
  assert.equal(E.state.proposals[0]._edited,true);
  assert.match(message,/已有相同经验，分类或重要性与本次编辑不同/);
  assert.doesNotMatch(message,/equivalent_note_edit_conflict/);
});


test('one in-flight decision per proposal, and an old library response cannot change the new view', async () => {
  let release, posts=0, refreshes=0, renders=0, notices=0;
  const E=client(async () => { posts++; return new Promise(resolve=>{release=resolve;}); });
  Object.assign(E.state, {apiMode:'live', route:'review-inbox', ownerId:'owner', libraryCtx:'owner', selectedProposalUid:'p'});
  E.state.proposals=[{uid:'p',status:'pending',_edited:true,problem:'edited',reasonDraft:'keep'}];
  E.renderAll=()=>{renders++;}; E.toast=()=>{notices++;};
  E.api.loadInbox=async()=>{refreshes++;};
  const first=E.api.decideProposal('p','edit_accept',null,{problem:'edited'},'keep');
  const again=E.api.decideProposal('p','accept');
  assert.equal(posts,1);
  assert.equal(E.api.reviewSubmitting('p'),true);
  E.state.libraryCtx='peer'; E.state.libraryEpoch++;
  const before=renders;
  release(response(200,{ok:true}));
  await Promise.all([first,again]);
  assert.equal(E.api.reviewSubmitting('p'),false);
  assert.deepEqual([refreshes,notices,renders-before],[0,0,0]);
});


for(const [error,code,expected] of [
  ['review_edit_changed',409,'核对期间，提案或参照经验已更新'],
  ['review_edit_verification_unavailable',503,'本次未采纳，修订内容已保留，请稍后重试'],
  ['network_unavailable',503,'未收到审核结果'],
  ['invalid_json',504,'未收到审核结果']
])test('decision feedback preserves edits for '+error+' '+code, async()=>{
  const E=client(async()=>response(code,{ok:false,error}));
  Object.assign(E.state,{apiMode:'live',route:'review-inbox',selectedProposalUid:'p',ownerId:'owner',libraryCtx:'owner'});
  const p={uid:'p',_edited:true,solution:'edited',reasonDraft:'reason'};
  E.state.proposals=[p];
  let notice;E.toast=text=>{notice=text;};
  assert.equal(await E.api.decideProposal('p','edit_accept',null,{solution:'edited'},'reason'),false);
  assert.ok(notice.includes(expected));assert.equal(p.solution,'edited');
  assert.equal(p.reasonDraft,'reason');assert.equal(E.api.reviewSubmitting('p'),false);
});
