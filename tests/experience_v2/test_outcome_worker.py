import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from tests.experience_v2.test_hybrid_search import db
from tests.experience_v2.test_outcome_rules import AT, NOTE, CMD, command, row
from evolvmem.experience_v2.delivery import list_deliveries
from evolvmem.experience_v2 import outcome_worker as worker
from evolvmem.experience_v2.outcome_rules import command_keys


def insert(conn, recipient='alice', state='delivered'):
    token=str(uuid4())
    conn.execute("""INSERT INTO retrieval_impressions
        (owner_id,recipient_id,item_uid,session_id,channel,delivery_id,delivery_state,delivered_at,outcome_command_keys)
        VALUES ('owner',%s,%s,'chat','mcp',%s,%s,%s,%s)""",
        (recipient,NOTE,token,state,AT,command_keys(CMD)))
    return token


def test_receipt_to_outcome_retry_scope_and_corrected_revision(db):
    token=insert(db)
    insert(db, state='offered')
    insert(db,recipient='bob',state='offered')
    archive=[dict(type='session_meta',payload={'id':'chat'}),row(0,'task_started'),*command(4,0),row(7,'task_complete')]
    lookups=[]
    class Source:
        def head(self,user,session):
            lookups.append((user,session))
            return (13,'device','codex-jsonl',hashlib.sha256(self.raw()).hexdigest(),'example')
        def raw(self):
            return b''.join((json.dumps(r)+'\n').encode() for r in archive)
        def read(self,path):
            return self.raw()
    src=Source()
    def listed():
        return list_deliveries(db,'alice',{'session_id':'chat'})['deliveries'][0]['usage_result']
    assert listed()['reason']=='awaiting_analysis'
    assert worker.process_one(db,src)
    assert listed()['outcome']=='success' and listed()['source']['archive_id']==13
    assert listed()['source']['sha256']==src.head('alice','chat')[3]
    assert listed()['evidence'][0]['line']==3
    assert not worker.process_one(db,src)
    assert all(x==('alice','chat') for x in lookups)
    assert list_deliveries(db,'bob',{'session_id':'chat'})['deliveries']==[]
    archive.append(row(8,'user_message',message='不对，这条经验没有解决问题'))
    db.execute("UPDATE retrieval_impressions SET outcome_due=now() WHERE delivery_id=%s",(token,))
    assert worker.process_one(db,src)
    assert listed()['outcome']=='failure'
    counts=db.execute("""SELECT usage_result->>'outcome',count(*) FROM retrieval_impressions
        WHERE usage_result IS NOT NULL GROUP BY 1""").fetchall()
    assert counts==[('failure',1)]


def test_unavailable_archive_retries_without_fabricating_outcome(db):
    token=insert(db)
    source=SimpleNamespace(head=lambda *_: None)
    assert worker.process_one(db,source)
    assert db.execute("SELECT usage_result->>'reason',outcome_due>now() FROM retrieval_impressions WHERE delivery_id=%s",(token,)).fetchone()==('archive_unavailable', True)


def test_mismatched_source_identity_and_digest_keep_evidence_unknown(db):
    insert(db)
    raw=b'{"type":"session_meta","payload":{"id":"someone-else"}}\n'
    for digest, reason in [('0'*64,'archive_hash_mismatch'),(hashlib.sha256(raw).hexdigest(),'archive_session_mismatch')]:
        src=SimpleNamespace(head=lambda *_:(11,'device','codex-jsonl',digest,'ref'),read=lambda _:raw)
        db.execute("UPDATE retrieval_impressions SET outcome_due=now()")
        assert worker.process_one(db,src)
        assert db.execute("SELECT usage_result->>'reason' FROM retrieval_impressions").fetchone()[0]==reason


def cached_signature(db):
    """The former parser attached one generic result to the last of two calls."""
    token = insert(db)
    rows = [
        dict(type='antigravity_session', id='chat'),
        dict(type='USER_INPUT', source='USER_EXPLICIT', created_at='2026-11-18T08:00:01Z', content='检查'),
        dict(type='PLANNER_RESPONSE', step_index=9, created_at='2026-11-18T08:00:04Z',
             tool_calls=[dict(name='run_command', args={'CommandLine': 'other'}),
                         dict(name='run_command', args={'CommandLine': CMD})]),
        dict(type='GENERIC', step_index=10, source='MODEL', status='DONE', created_at='2026-11-18T08:00:05Z',
             content='Command exited with code 0.'),
        dict(type='PLANNER_RESPONSE', step_index=11, created_at='2026-11-18T08:00:06Z', status='DONE'),
    ]
    raw = b''.join((json.dumps(row)+'\n').encode() for row in rows)
    digest = hashlib.sha256(raw).hexdigest()
    prior = dict(
        source=dict(archive_id=13, device_id='device', sha256=digest, format=worker.ANTIGRAVITY_FORMAT),
        rules_version=3, adoption='used', outcome='success', reason='rule_signature_matched_succeeded',
        evidence=[dict(line=3, kind='call'), dict(line=4, kind='result', exit_code=0), dict(line=5, kind='closed')],
        agent_report={'adoption': 'used'},
    )
    db.execute("UPDATE retrieval_impressions SET usage_result=%s::jsonb WHERE delivery_id=%s",
               (json.dumps(prior), token))
    src = SimpleNamespace(head=lambda *_: (13,'device',worker.ANTIGRAVITY_FORMAT,digest,'example'),
                          read=lambda _: raw)
    return src, token, prior


def test_old_signature_requires_revalidation_even_when_the_archive_hash_is_unchanged(db):
    source, token, _ = cached_signature(db)
    def never_send(*args, **kw):
        raise AssertionError('parser migration must be local')
    assert worker.process_one(db, source, llm_reviewer=never_send)
    usage = db.execute("SELECT usage_result FROM retrieval_impressions WHERE delivery_id=%s", (token,)).fetchone()[0]
    assert usage['outcome'] == 'unknown' and usage['agent_report'] == {'adoption': 'used'}
    assert not any(r['kind']=='result' for r in usage['evidence'])
    db.execute("UPDATE retrieval_impressions SET outcome_due=now()")
    source.read = never_send
    assert worker.process_one(db, source)


def test_targeted_refresh_does_not_change_other_receipts_or_schedules(db):
    src, token, prior = cached_signature(db)
    sibling = insert(db)
    manual = insert(db)
    pending = insert(db, state='offered')
    db.execute("UPDATE retrieval_impressions SET usage_result=%s::jsonb, outcome_due=now()+interval '1 day'",
               (json.dumps(prior),))
    db.execute("UPDATE retrieval_impressions SET outcome_check_status='manual_verified' WHERE delivery_id=%s",
               (manual,))
    def snapshot():
        return {r[0]:r[1:] for r in db.execute(
            "SELECT delivery_id::text,outcome_check_status,outcome_due,usage_result FROM retrieval_impressions"
        ).fetchall()}
    before = snapshot()
    assert worker.refresh_cached_signatures(db,src,'alice','chat',{token,manual,pending})
    after = snapshot()
    assert after[token][2]['outcome'] == 'unknown'
    assert after[token][:2] == before[token][:2]
    assert all(after[k] == before[k] for k in (sibling,manual,pending))
    assert not worker.refresh_cached_signatures(db,src,'alice','chat',{token})
    assert not worker.refresh_cached_signatures(db,src,'bob','chat',{sibling})
    assert snapshot() == after


def codex_prompt_archive(db, *, evidence=True, has_execution=False, owner='alice'):
    from tests.experience_v2.test_outcome_rules import prompt_receipt
    token = insert(db)
    db.execute("""UPDATE retrieval_impressions SET owner_id=%s,channel='prompt-submit',
               outcome_due=now(),delivery_evidence=%s WHERE delivery_id=%s""",
               (owner, 'hook_output_written' if evidence else None, token))
    rows = [dict(type='session_meta', payload={'id':'chat'}), row(4, 'task_started'),
            row(5, 'user_message', message='帮我再查一遍'), prompt_receipt(token=token)]
    if has_execution:
        rows.extend(command(7, 0))
    rows.append(row(10, 'task_complete'))
    raw = b''.join((json.dumps(r)+'\n').encode() for r in rows)
    digest = hashlib.sha256(raw).hexdigest()
    ref = dict(archive_id=81, device_id='device', sha256=digest, format=worker.CODEX_FORMAT)
    source = SimpleNamespace(head=lambda *_: (81, 'device', worker.CODEX_FORMAT, digest, 'sample'),
                             read=lambda _: raw)
    return token, source, ref


def prompt_snapshot(db):
    return {r[0]:r[1:] for r in db.execute(
        'SELECT delivery_id::text,outcome_check_status,outcome_due,usage_result FROM retrieval_impressions'
    ).fetchall()}


def test_worker_early_receipt_no_proof_preserves_unknown_without_model_retry(db):
    token, source, _ = codex_prompt_archive(db)
    def unexpected(*a, **kw):
        raise AssertionError('receipt-only reassociation must not re-send or re-read this conversation')
    assert worker.process_one(db, source, llm_reviewer=unexpected)
    result = prompt_snapshot(db)[token][2]
    assert result['reason'] == 'insufficient_evidence'
    assert result['prompt_receipt'] == {'line':4,'start_line':2,'close_line':5}
    assert result['llm_calls'] == 0 and result['outcome'] == 'unknown'
    db.execute('UPDATE retrieval_impressions SET outcome_due=now()')
    source.read = unexpected
    assert worker.process_one(db, source, llm_reviewer=unexpected)


def test_worker_early_receipt_needs_confirmed_hook(db):
    token, source, _ = codex_prompt_archive(db, evidence=False, has_execution=True)
    assert worker.process_one(db, source)
    result = prompt_snapshot(db)[token][2]
    assert result['reason'] == 'awaiting_turn_end' and result['outcome'] == 'unknown'


def test_worker_early_receipt_verifies_actual_command(db):
    token, source, _ = codex_prompt_archive(db, has_execution=True)
    assert worker.process_one(db, source)
    result = prompt_snapshot(db)[token][2]
    assert result['reason'] == 'targeted_test_passed' and result['outcome'] == 'success'
    assert result['prompt_receipt']['close_line'] == 7


def awaiting_cache(db, token, ref):
    prior = dict(source=ref, rules_version=worker.RULES_VERSION, reason='awaiting_turn_end',
                 outcome='unknown', adoption='unknown', evidence=[], llm_calls=0,
                 agent_report={'adoption':'not_used'})
    db.execute("""UPDATE retrieval_impressions SET usage_result=%s::jsonb,
                  outcome_check_status='checked', outcome_due=now()+interval '1 day'
                  WHERE delivery_id=%s""", (json.dumps(prior), token))


def test_prompt_receipt_refresh_preserves_other_receipts_and_schedule(db):
    token, source, ref = codex_prompt_archive(db)
    awaiting_cache(db, token, ref)
    sibling = insert(db)
    awaiting_cache(db, sibling, ref)
    before = prompt_snapshot(db)
    assert not worker.refresh_prompt_receipts(db,source,'bob','chat',{token})
    assert not worker.refresh_cached_signatures(db,source,'alice','chat',{token})
    assert not worker.refresh_prompt_receipts(db,source,'alice','chat',set())
    assert worker.refresh_prompt_receipts(db,source,'alice','chat',{token})
    after = prompt_snapshot(db)
    assert before[sibling] == after[sibling] and before[token][:2] == after[token][:2]
    result = after[token][2]
    assert result['reason'] == 'insufficient_evidence' and result['outcome'] == 'unknown'
    assert result['local_recheck'] and result['llm_calls'] == 0 and result['prompt_receipt']['line'] == 4
    assert result['agent_report'] == before[token][2]['agent_report']
    assert not worker.refresh_prompt_receipts(db,source,'alice','chat',{token})
    assert after == prompt_snapshot(db)


def test_prompt_receipt_refresh_cannot_replace_manual_changed_or_unproved_rows(db):
    token, source, ref = codex_prompt_archive(db, has_execution=True)
    awaiting_cache(db, token, ref)
    for column, value in [('outcome_check_status','manual_verified'), ('outcome_check_status','reported'),
                          ('owner_id','someone_else'), ('delivery_evidence',None), ('channel','mcp')]:
        with db.transaction(force_rollback=True):
            db.execute(f'UPDATE retrieval_impressions SET {column}=%s', (value,))
            before = prompt_snapshot(db)
            assert not worker.refresh_prompt_receipts(db,source,'alice','chat',{token})
            assert before == prompt_snapshot(db)
    with db.transaction(force_rollback=True):
        awaiting_cache(db, token, {**ref, 'archive_id':999})
        before = prompt_snapshot(db)
        assert not worker.refresh_prompt_receipts(db,source,'alice','chat',{token})
        assert before == prompt_snapshot(db)
    with db.transaction(force_rollback=True):
        db.execute("UPDATE retrieval_impressions SET item_uid='another-note'")
        before = prompt_snapshot(db)
        assert not worker.refresh_prompt_receipts(db,source,'alice','chat',{token})
        assert before == prompt_snapshot(db)
