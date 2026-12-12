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
