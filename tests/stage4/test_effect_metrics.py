"""6.8 integration tests. The stage 4 fixture owns its temporary PostgreSQL schema."""
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from queue import Queue
import time
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from evolvmem.experience_v2 import effect_metrics
from evolvmem.experience_v2.gate import category_policy as gates
from evolvmem.experience_v2.gate.dedupe import run_l1_dedupe
from evolvmem.experience_v2.gate.reconcile import record_challenger_outcome, run_l3_reconcile_gate
from evolvmem.experience_v2.llm_meter import metered_llm
from evolvmem.experience_v2.pg_experience_store import PgExperienceSettings, open_experience_conn
from evolvmem.experience_v2.pipeline.history_reader import InMemoryHistoryReader
from evolvmem.product_policy import ProductPolicy
from evolvmem.experience_v2.writer import ExperienceWriter, TicketIssuer
from tests.stage2.test_task27_l1_dedupe_merge import SECRET, _DeterministicEmbedder, _seed_active_note
from tests.stage2.test_task28_review_inbox_and_shadow import _seed_proposal
from tests.stage3.test_task37_l3_reconcile import _propose_candidate
from tests.stage3.test_task39_live_worker import _DummyEmbedder, _live_fake_transports, _make_live_session
from tests.stage4.test_category_gate_policy import seed


def metrics(data):
    return {metric['key']: metric for metric in data['metrics']}


def sample(data, key, track):
    row = metrics(data)[key][track]
    return row['numerator'], row['denominator'], row['value']


def test_observed_repeats_are_cohorted_by_first_session_and_track(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    now = datetime.now(timezone.utc)
    cases = [
        ('alice','live','project','one','old',35), ('alice','live','project','one','again',2),
        ('alice','live','another','one','new-project',2), ('alice','backfill','project','one','separate',1),
        ('bob','live','another','one','different-owner',40),
    ]
    for owner, track, project, key, sid, days in cases:
        at = now - timedelta(days=days)
        conn.execute("""INSERT INTO habit_observations(owner_id,project,group_uid,session_id,source_ref,source_track,
            event_index,rule_text,user_quote,recorded_at) VALUES (%s,%s,%s,%s,'archive',%s,1,'核对原表','不对，先核对原表',%s)""",
            (owner,project,key,sid,track,at))
        conn.execute("""INSERT INTO experience_pitfall_events(owner_id,project,session_id,event_key,signature,source_track,observed_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""", (owner,project,sid,sha256(sid.encode()).hexdigest(),
                                                'p1-code-'+sha256(key.encode()).hexdigest(),track,at))
    conn.execute("""INSERT INTO experience_pitfall_events(owner_id,project,session_id,event_key,signature,source_track,observed_at)
        VALUES ('alice','project','old',%s,%s,'live',clock_timestamp())""",
        (sha256(b'retry').hexdigest(), 'p1-code-'+sha256(b'one').hexdigest()))
    data = effect_metrics.dashboard(conn, 'alice')
    for key in ('repeat_correction','repeat_pitfall'):
        assert sample(data,key,'live') == (1,2,50)
        assert sample(data,key,'backfill') == (0,1,0)
    assert sample(data,'model_pass','live') == (0,0,None)
    assert sample(data,'tokens_per_entry','live') == (None,0,None)


def test_rework_windows_count_live_sessions_once_and_preserve_observation_gaps(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    now = datetime.now(timezone.utc)
    for i,(owner,track,session,project,days) in enumerate((
        ('alice','live','first','p',33),
        ('alice','live','second','p',21), ('alice','live','second','p',3),
        ('alice','live','third','p',1), ('alice','live','fourth','q',1),
        ('alice','backfill','replay','p',2), ('bob','live','other','p',2),
    )):
        conn.execute("""INSERT INTO experience_pitfall_events(owner_id,project,session_id,
            event_key,signature,source_track,observed_at) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (owner, project, session, sha256(str(i).encode()).hexdigest(),
             'p1-code-'+sha256(b'shared').hexdigest(), track, now-timedelta(days=days)))
    view = effect_metrics.dashboard(conn,'alice')
    windows = view['rework_windows']
    assert windows['days_per_period'] == 15
    assert view['window']['start'] < windows['split_at'] < view['window']['end']
    assert windows['repeat_pitfall']['previous'] == effect_metrics.measurement(1,1)
    assert windows['repeat_pitfall']['recent'] == effect_metrics.measurement(1,2)
    assert windows['repeat_correction']['previous']['status'] == 'insufficient'
    assert windows['repeat_correction']['recent']['value'] is None
    assert sample(view, 'repeat_pitfall', 'live') == (2,3,pytest.approx(200/3))
    assert sample(view, 'repeat_pitfall', 'backfill') == (0,1,0)


def test_verified_hook_use_and_model_results_exclude_unknowns_and_other_owners(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    live = _seed_proposal(conn, owner_id='alice', state='accepted')
    _seed_proposal(conn, owner_id='alice', state='rejected')
    _seed_proposal(conn, owner_id='alice', state='pending')
    _seed_proposal(conn, owner_id='alice', state='merged')
    _seed_proposal(conn, owner_id='bob', state='accepted')
    backfill = _seed_proposal(conn, owner_id='alice', state='rejected', source_track='backfill')
    for note, uid in [('note-live',live),('note-backfill',backfill),('manual',None)]:
        conn.execute("""INSERT INTO experience_notes(id,owner_id,category,problem,solution,reusable_experience,proposal_uid)
            VALUES (%s,'alice','业务经验','问题','做法','经验',%s)""",(note,uid))
    rows = [
        ('note-live','used','alice','delivered','prompt-submit',True),
        ('note-live','not_used','alice','delivered','instant-trigger',True),
        ('note-live','used','alice','delivered','session-start',False),
        ('note-live','unknown','alice','delivered','prompt-submit',True),
        ('note-live','used','alice','offered','prompt-submit',True),
        ('note-live','used','alice','delivered','mcp',True),
        ('note-live','used','bob','delivered','prompt-submit',True),
        ('note-backfill','not_used','alice','delivered','prompt-submit',True),
        ('manual','used','alice','delivered','prompt-submit',True),
    ]
    for note, adoption, recipient, state, channel, proof in rows:
        usage = {'adoption':adoption,'reason':'user_declined' if adoption=='not_used' else 'user_reported_use',
                 'source':{'archive_id':'arch','sha256':'a'*64},
                 'evidence':[{'kind':'user','line':10}] if proof else []}
        conn.execute("""INSERT INTO retrieval_impressions(owner_id,item_uid,session_id,channel,delivery_id,recipient_id,
            delivery_state,delivered_at,delivery_evidence,usage_result)
            VALUES ('alice',%s,'session',%s,%s,%s,%s,clock_timestamp(),'hook_output_written',%s)""",
            (note,channel,uuid4(),recipient,state,Jsonb(usage)))
    conn.execute("""INSERT INTO retrieval_impressions(owner_id,item_uid,session_id,channel,delivery_id,recipient_id,
        delivery_state,delivered_at) VALUES ('alice','note-live','unverified','prompt-submit',%s,'alice','delivered',clock_timestamp())""",
        (uuid4(),))
    data = effect_metrics.dashboard(conn,'alice')
    assert sample(data,'injection_use','live') == (1,2,50)
    assert metrics(data)['injection_use']['live']['observed'] == 4
    assert sample(data,'injection_use','backfill') == (0,1,0)
    assert data['untracked_injections'] == 1
    assert sample(data,'model_pass','live') == (1,2,50)
    assert sample(data,'model_pass','backfill') == (0,1,0)
    assert [row['observed'] for row in data['models'] if row['track']=='live'] == [4]


def test_meter_attributes_tokens_and_exact_admissions_without_crossing_tracks(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    live = _seed_proposal(conn, owner_id='alice', state='accepted')
    old = _seed_proposal(conn, owner_id='alice', state='accepted', source_track='backfill')
    for uid, note in [(live,'fresh'),(old,'bf')]:
        conn.execute("""INSERT INTO experience_events(event_id,owner_id,actor_id,request_id,action,note_id,after_json,proposal_uid,created_at)
            VALUES (%s,'alice','gate','request','create',%s,'{"status":"active"}',%s,clock_timestamp())""",(uuid4().hex,note,uid))
    for owner, track, tokens, shadow in [('alice','live',5,False),('other','live',99,False),
                                         ('alice','backfill',0,False),('alice','live',87,True)]:
        metered_llm(track=track, stage='extract', model='test', owner_id=owner, messages=[], session_id='shared',
                    max_output_tokens=1, conn=conn, is_shadow=shadow,
                    transport=lambda *_: {'text':'ok','input_tokens':tokens,'output_tokens':0})
    data = effect_metrics.dashboard(conn,'alice')
    assert sample(data,'tokens_per_entry','live') == (5,1,5)
    assert sample(data,'tokens_per_entry','backfill') == (0,1,0)
    conn.execute("""INSERT INTO llm_calls(track,stage,model,proposal_uid,input_tokens,outcome,created_at)
                    VALUES ('live','extract','test',%s,3,'ok',clock_timestamp())""", (live,))
    row = metrics(effect_metrics.dashboard(conn,'alice'))['tokens_per_entry']['live']
    assert row['unattributed_calls_possible'] and row['value'] is None


def test_missing_migration_receipt_or_partial_provider_usage_stays_unrecorded(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    for reply in ({'text':'ok','input_tokens':5,'output_tokens':0}, {'text':'ok','input_tokens':7}):
        metered_llm(track='live',stage='extract',model='test',owner_id='alice',session_id='meter-gap',messages=[],
                    max_output_tokens=1,conn=conn,transport=lambda *_,reply=reply: reply)
    row = metrics(effect_metrics.dashboard(conn,'alice'))['tokens_per_entry']['live']
    assert (row['numerator'], row['missing_usage_calls'], row['status']) == (5,1,'unrecorded')
    conn.execute('DELETE FROM experience_schema_migrations WHERE version=%s',(effect_metrics.METER_MIGRATION,))
    dashboard = effect_metrics.dashboard(conn,'alice')
    assert dashboard['meter_start'] is None
    assert sample(dashboard,'tokens_per_entry','live') == (None,None,None)
    assert sample(dashboard,'repeat_pitfall','live') == (0,0,None)


def test_live_worker_business_savepoint_cannot_erase_success_or_failed_provider_receipts(pg_s4_migrated):
    from evolvmem.experience_v2.pipeline.live_worker import run_live_pipeline_tick

    conn, schema, dsn = pg_s4_migrated
    conn.commit()
    sid = 'archive:8150'
    reader = InMemoryHistoryReader([_make_live_session(sid,created_at='2026-11-14T10:05:00Z')])
    calls, flash, _, _ = _live_fake_transports()
    def fail_second(*args):
        if calls['flash']==0:
            return flash(*args)
        raise RuntimeError('test provider returned no usage')

    with open_experience_conn(PgExperienceSettings(dsn=dsn,schema=schema)) as db:
        result = run_live_pipeline_tick(db, history_reader=reader, since='2026-11-14T10:00:00Z',
            policy=ProductPolicy(experience_pipeline_enabled=True,experience_gate_mode='review'),
            owner_id='alice', now=datetime(2026,11,14,10,10,tzinfo=timezone.utc),
            flash_transport=fail_second,strong_transport=fail_second,judge_transport=fail_second,embedder=_DummyEmbedder())
    assert result['errors'] == 1 and result['llm_calls'] >= 2
    assert conn.execute("SELECT count(*) FROM experience_proposals WHERE owner_id='alice'").fetchone()[0] == 0
    receipts = conn.execute("SELECT outcome,usage_reported,input_tokens+output_tokens FROM llm_calls WHERE owner_id='alice' ORDER BY id").fetchall()
    assert receipts[0] == ('ok',True,230) and receipts[-1][0]=='error:RuntimeError'
    row = metrics(effect_metrics.dashboard(conn,'alice'))['tokens_per_entry']['live']
    assert row['status']=='unrecorded' and row['missing_usage_calls']==1
    assert row['numerator'] == sum(tokens for outcome,reported,tokens in receipts if outcome=='ok' and reported)


def test_real_backfill_job_preserves_native_timestamps_without_pushes_or_cross_track_replays(pg_s4_migrated):
    from evolvmem.experience_v2.backfill.runner import BackfillRunner
    from evolvmem.pitfall_hook import error_signature, event_key
    from tests.experience_v2.test_pitfall_backfill_observations import codex_rows, native_session

    conn = pg_s4_migrated[0]
    native_time = datetime.now(timezone.utc)-timedelta(days=2)
    def make(sid, ref):
        return native_session('codex',codex_rows(sid,native_time.isoformat()),sid=sid,ref=ref)
    a, b, old = make('native-a','archive:91'),make('native-b','archive:92'),make('old','archive:90')
    # These are source metadata from a genuinely completed earlier job, with no recorded scan.
    def boom(*_args):
        pytest.fail('observing historical tool failures must not call an LLM or send a reminder')
    reader = InMemoryHistoryReader([a,b,old])
    policy = ProductPolicy(experience_backfill_enabled=True)
    runner = BackfillRunner(history_reader=reader,policy=policy,owner_id='alice',flash_model='test',
                            strong_model='test',judge_model='test',flash_transport=boom)
    options = dict(scope_kind='project',scope_value='工具库')
    runner.queue.enqueue_sessions(conn,**options,sessions=[a.summary,b.summary,old.summary])
    conn.execute("UPDATE backfill_jobs SET status='completed' WHERE source_ref=%s",(old.summary.source_ref,))
    conn.execute("""INSERT INTO experience_pitfall_events(owner_id,project,session_id,event_key,signature)
        VALUES('alice','工具库',%s,%s,%s)""",('native-b',event_key('codex','failure'),error_signature('ENOSPC')))
    unavailable = BackfillRunner(history_reader=reader,policy=ProductPolicy(experience_backfill_enabled=False),
                                 owner_id='alice',flash_model='test',strong_model='test',judge_model='test',flash_transport=boom)
    assert unavailable.run_queued_batch(conn,**options,enforce_night_window=False)['processed']==0
    assert conn.execute('SELECT count(*) FROM experience_pitfall_backfill_scans').fetchone()[0]==0
    runner.queue.enqueue_sessions(conn,**options,sessions=[a.summary],is_shadow=True)
    runner.run_queued_batch(conn,**options,shadow_mode=True,enforce_night_window=False)
    assert conn.execute('SELECT count(*) FROM experience_pitfall_backfill_scans').fetchone()[0]==0
    result = runner.run_queued_batch(conn,**options,enforce_night_window=False)
    assert result['processed']==result['completed']==2
    assert runner.run_queued_batch(conn,**options,enforce_night_window=False)['processed']==0
    rows = conn.execute('SELECT session_id,source_track,observed_at FROM experience_pitfall_events ORDER BY session_id').fetchall()
    assert len(rows)==2 and rows[0]==('native-a','backfill',native_time) and rows[1][:2]==('native-b','live')
    assert conn.execute('SELECT count(*) FROM retrieval_impressions').fetchone()[0]==0
    assert conn.execute('SELECT count(*) FROM llm_calls').fetchone()[0]==0
    dashboard = effect_metrics.dashboard(conn,'alice')
    assert sample(dashboard,'repeat_pitfall','backfill')==(0,1,0)
    assert dashboard['pitfall_backfill_coverage']==dict(checked=0,partial=2,unavailable=0,unscanned=1,missing_time=2)
    assert effect_metrics.dashboard(conn,'other')['pitfall_backfill_coverage']['unscanned']==0


@pytest.mark.parametrize('calibration_enabled',[True,False])
def test_owner_hold_guards_fixed_and_calibrated_gates_and_resumes_from_new_samples(pg_s4_migrated, monkeypatch, calibration_enabled):
    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED', '1' if calibration_enabled else '0')
    monkeypatch.setattr(gates,'sample_for_review',lambda _:False)
    owner, category = 'owner-37','系统环境经验'
    seed(conn,20,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'partial'
    seed(conn,30,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'auto'
    hold = gates.set_owner_control(conn,owner,force_review=True,expected_revision=0)
    assert hold['revision'] == 1 and hold['force_review']
    assert gates.set_owner_control(conn,owner,force_review=True,expected_revision=0) == hold
    seed(conn,2,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'review'
    assert gates.owner_control(conn,'other')['revision'] == 0
    assert gates.admission_mode(conn,owner,'backfill','业务经验','new') == 'review'
    old = _seed_active_note(conn,owner_id=owner,category=category,problem='DNS',embedding_3d=[0.98,0.2,0])
    # Match the full rule (including type), not just its high-cosine DNS topic.
    conn.execute("UPDATE experience_notes SET kind='env_fact' WHERE id=%s", (old,))
    uid = _propose_candidate(conn,req_id='held-dup',problem='DNS',solution='固定 resolv.conf 与 daemon DNS 地址',reusable='容器域名解析异常优先检查 daemon DNS 配置')
    result = run_l1_dedupe(conn,uid,embedder=_DeterministicEmbedder(),ticket_issuer=TicketIssuer(SECRET,gate_id='L1'),
                           writer=ExperienceWriter(SECRET),gate_mode='auto')
    assert result['held_for_review']
    assert conn.execute('SELECT occurrence_count FROM experience_notes WHERE id=%s',(old,)).fetchone()[0] == 1
    new = _propose_candidate(conn,req_id='held-add',problem='其他问题',solution='有依据的做法',reusable='已核实')
    last = run_l3_reconcile_gate(conn,new,judge_model='test',judge_transport=lambda *_:{'text':'{"relation":"none","confidence":1}'},
                                  writer=ExperienceWriter(SECRET),ticket_issuer=TicketIssuer(SECRET,gate_id='L3'),gate_mode='auto')
    assert not last.get('new_note_id')
    with pytest.raises(gates.ControlConflict):
        gates.set_owner_control(conn,owner,force_review=False,expected_revision=0)
    release = gates.set_owner_control(conn,owner,force_review=False,expected_revision=1)
    assert not release['force_review'] and release['revision'] == 2
    conn.commit()
    restarted = gates.evaluate_group(conn,owner,'live',category)
    assert restarted['mode'] == 'review' and restarted['evaluable'] == 0
    seed(conn,19,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'review'
    seed(conn,1,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'partial'
    if not calibration_enabled:
        uid = _propose_candidate(conn,req_id='fixed-review-duplicate',problem='DNS',solution='固定 resolv.conf 与 daemon DNS 地址',reusable='容器域名解析异常优先检查 daemon DNS 配置')
        duplicate = run_l1_dedupe(conn,uid,embedder=_DeterministicEmbedder(),ticket_issuer=TicketIssuer(SECRET,gate_id='L1'),
                                  writer=ExperienceWriter(SECRET),gate_mode={category:'review'})
        assert duplicate.get('held_for_review')
        assert conn.execute('SELECT occurrence_count FROM experience_notes WHERE id=%s',(old,)).fetchone()[0] == 1
    assert conn.execute('SELECT count(*) FROM experience_owner_gate_changes WHERE owner_id=%s',(owner,)).fetchone()[0] == 2


def test_existing_challenger_keeps_successes_in_review_until_its_own_group_is_auto(pg_s4_migrated, monkeypatch):
    conn = pg_s4_migrated[0]
    owner, category = 'alice', '系统环境经验'
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED','1')
    monkeypatch.setattr(gates,'sample_for_review',lambda _:False)
    uid = _seed_proposal(conn,owner_id=owner,state='accepted')
    for nid, status in [('challenger','challenger'),('incumbent','active')]:
        conn.execute("""INSERT INTO experience_notes(id,owner_id,category,problem,solution,reusable_experience,status)
                        VALUES (%s,%s,%s,'问题','做法','经验',%s)""",(nid,owner,category,status))
    conn.execute("""INSERT INTO challenger_trials(owner_id,challenger_note_id,incumbent_note_id,relation,proposal_uid,required_successes)
                    VALUES (%s,'challenger','incumbent','outdated',%s,1)""",(owner,uid))
    def outcome():
        return record_challenger_outcome(conn,owner_id=owner,challenger_note_id='challenger',succeeded=True,
                                         writer=ExperienceWriter(SECRET),ticket_issuer=TicketIssuer(SECRET,gate_id='L3'))
    gates.set_owner_control(conn,owner,force_review=True,expected_revision=0)
    assert outcome()['success_count'] == 1
    gates.set_owner_control(conn,owner,force_review=False,expected_revision=1)
    conn.commit()
    assert outcome()['held_for_review']
    seed(conn,20,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'partial'
    assert outcome()['held_for_review']
    assert conn.execute("SELECT status FROM experience_notes WHERE id='incumbent'").fetchone()[0]=='active'
    assert conn.execute('SELECT success_count FROM challenger_trials').fetchone()[0]==3
    seed(conn,30,owner=owner,category=category)
    assert gates.evaluate_group(conn,owner,'live',category)['mode'] == 'auto'
    assert outcome()['trial_status'] == 'promoted'
    assert conn.execute("SELECT status FROM experience_notes WHERE id='challenger'").fetchone()[0]=='active'
    assert conn.execute("SELECT count(*) FROM review_decisions WHERE proposal_uid=%s",(uid,)).fetchone()[0]==0


def test_first_owner_switch_serializes_with_an_inflight_fixed_admission(pg_s4_migrated, monkeypatch):
    conn, schema, dsn = pg_s4_migrated
    monkeypatch.delenv('EVOLVMEM_CATEGORY_GATES_ENABLED', raising=False)
    conn.commit()
    owner = 'concurrent-owner'
    assert gates.admission_mode(conn,owner,'live','业务经验','in-flight') is None
    pids = Queue()
    def downgrade():
        with psycopg.connect(dsn,options=f'-c search_path={schema},public') as second:
            pids.put(second.info.backend_pid)
            return gates.set_owner_control(second,owner,force_review=True,expected_revision=0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(downgrade)
        try:
            pid = pids.get(timeout=5)
            deadline = time.monotonic()+5
            while time.monotonic()<deadline:
                if conn.info.backend_pid in conn.execute('SELECT pg_blocking_pids(%s)',(pid,)).fetchone()[0]:
                    break
                time.sleep(0.02)
            else:
                pytest.fail('owner switch did not wait for the open admission transaction')
        finally:
            conn.commit()
        assert work.result(timeout=5)['force_review'] is True
    assert gates.admission_mode(conn,owner,'live','业务经验','next') == 'review'



def test_coverage_keeps_unknowns_clients_and_manual_sources_visible(pg_s4_migrated):
    db = pg_s4_migrated[0]
    live = _seed_proposal(db, owner_id='alice', state='accepted')
    for note, uid in [('a', live), ('b', None)]:
        db.execute("""INSERT INTO experience_notes(id,owner_id,category,problem,solution,reusable_experience,proposal_uid)
            VALUES (%s,'alice','业务经验','问题','做法','经验',%s)""", (note,uid))
    evidence = dict(source=dict(archive_id=4, sha256='a'*64),
                    evidence=[dict(kind='call',line=10), dict(kind='result',line=11)])
    for nid, client, result in [
        ('a','codex',dict(**evidence, adoption='used', outcome='success', reason='rule_signature_matched_succeeded')),
        ('a','codex',dict(reason='agent_explicit_report',adoption='used',outcome='success')),
        ('a','codex',dict(adoption='unknown')),
        ('b','other',dict(**evidence, adoption='used', outcome='failure',reason='rule_signature_matched_failed',
                          agent_report=dict(adoption='used',outcome='success',reason='agent_explicit_report'))),
        ('b','other',dict(adoption='inapplicable')),
    ]:
        db.execute("""INSERT INTO retrieval_impressions(owner_id,item_uid,session_id,agent_client,channel,delivery_id,
            recipient_id,delivery_state,delivered_at,delivery_evidence,usage_result)
            VALUES ('alice',%s,'session',%s,'prompt-submit',%s,'alice','delivered',now(),'hook_output_written',%s)""",
            (nid,client,uuid4(),Jsonb(result)))
    data = effect_metrics.dashboard(db, 'alice')
    assert sample(data, 'injection_use', 'live') == (1,1,100)
    stats = data['delivery_evidence']
    assert stats['total']['delivered'] == 5 and stats['total']['assessable'] == 2
    assert stats['total']['coverage_pct'] == 40 and stats['total']['unknown'] == 3
    assert stats['total']['succeeded'] == stats['total']['failed'] == 1
    assert stats['total']['agent_reports'] == 2
    assert stats['total']['inapplicable'] == 1
    assert stats['total']['signature_only'] == 2
    assert stats['total']['owner_verdicts'] == stats['total']['user_confirmed'] == 0
    assert stats['total']['report_disagreements'] == 1
    assert stats['tracks']['untracked']['delivered'] == 2
    assert stats['tracks']['backfill']['coverage_pct'] is None
    assert stats['clients']['codex']['coverage_pct'] == pytest.approx(100/3)
    assert stats['clients']['other']['failed'] == 1
    assert data['observation_health']['pitfall']['recent_sessions'] == 0
    assert data['observation_health']['correction']['last_seen'] is None
    assert effect_metrics.dashboard(db,'bob')['delivery_evidence']['total']['delivered'] == 0
