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
