from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from tests.experience_v2.test_hybrid_search import db, seed
from tests.experience_v2.test_web_hybrid_search import Console
from evolvmem.experience_v2 import confidence
from evolvmem.web_v2 import api_experiences as api
from evolvmem.web_v2.common import V2ApiError


def delivery(db, chat, outcome, *, days=0, trusted=True, note='note'):
    reason = {'success':'targeted_test_passed','failure':'verification_failed'}.get(outcome,'insufficient_evidence')
    result = {'adoption':'used','outcome':outcome,'reason':reason,'rules_version':2,
              'evidence':[{'kind':'result','line':8}]}
    if trusted:
        result['source'] = {'archive_id':1,'sha256':'a'*64}
    return db.execute("""INSERT INTO retrieval_impressions
        (owner_id,item_uid,recipient_id,channel,session_id,delivery_id,delivery_state,delivered_at,usage_result)
        VALUES ('alice',%s,'alice','mcp',%s,%s,'delivered',%s,%s) RETURNING id""",
        (note,chat,uuid4(),datetime.now(timezone.utc)-timedelta(days=days),Jsonb(result))).fetchone()[0]


def state(db,note='note'):
    return db.execute('SELECT status,confidence_a,confidence_b,stability,revision FROM experience_notes WHERE id=%s',(note,)).fetchone()


def test_trusted_feedback_replay_correction_and_neutral(db):
    seed(db,'note')
    delivery(db,'c1','unknown')
    delivery(db,'c2','failure',trusted=False)
    confidence.refresh_note(db,b'secret','alice','note')
    assert state(db)==('active',1,1,None,1)
    r=delivery(db,'c3','success')
    duplicate=delivery(db,'c3','success')
    confidence.refresh_note(db,b'secret','alice','note')
    assert state(db)[:4]==('active',2,1,pytest.approx(2/3,abs=.001))
    snap=state(db)
    confidence.refresh_note(db,b'secret','alice','note')
    assert state(db)==snap
    from evolvmem.experience_v2.changes_sync import changes_since
    assert not changes_since(db,owner_id='alice')['changes']
    db.execute("""UPDATE retrieval_impressions SET usage_result=usage_result || %s WHERE id=ANY(%s)""",
               (Jsonb({'outcome':'unknown','reason':'insufficient_evidence'}),[r,duplicate]))
    confidence.refresh_note(db,b'secret','alice','note')
    assert state(db)[:4]==('active',1,1,None)


def test_sleep_recall_search_and_wake(db,monkeypatch):
    from contextlib import contextmanager
    @contextmanager
    def conn(**kw):
        yield SimpleNamespace(ticket_secret=b'secret'),db
    monkeypatch.setattr(api,'open_exp_pg',conn)
    seed(db,'note',problem='发货核验')
    for k in range(3):
        delivery(db,str(k),'failure')
    confidence.refresh_note(db,b'secret','alice','note')
    status,a,b,score,rev=state(db)
    assert (status,a,b)==('dormant',1,4)
    assert not api.list_experiences(Console(),'alice',{})['items']
    dormant=api.list_experiences(Console(),'alice',{'status':'dormant'})['items'][0]
    assert dormant['id']=='note' and dormant['confidence_b']==4
    from evolvmem.experience_v2.changes_sync import changes_since, recall_pg_experiences
    feed=changes_since(db,owner_id='alice')
    assert feed['changes'] and all(c['note'] is None and c['tombstone'] for c in feed['changes'])
    assert not recall_pg_experiences(db,owner_id='alice',query='发货核验',mode='hook')['results']
    assert api.list_experiences(Console(),'alice',{'status':'dormant','q':'发货核验'})['items'][0]['id']=='note'
    payload={'action':'wake','note_id':'note','expected_revision':rev,'request_id':'wake-1'}
    with pytest.raises(V2ApiError):
        api.write_experience(Console(),'reader',{**payload,'owner_id':'alice'})
    assert api.write_experience(Console(),'alice',payload)['ok']
    assert api.write_experience(Console(),'alice',payload)['replayed']
    confidence.refresh_note(db,b'secret','alice','note')
    assert state(db)[:4]==('active',1,1,None)
    with pytest.raises(V2ApiError):
        api.write_experience(Console(),'alice',{**payload,'request_id':'stale','action':'sleep'})
    assert api.list_experiences(Console(),'alice',{})['items'][0]['problem']=='发货核验'
    recalled=recall_pg_experiences(db,owner_id='alice',query='发货核验',mode='hook',max_chars=16000)
    assert [r['id'] for r in recalled['results']]==['note']



def test_time_decay_and_pinned(db):
    for note,pinned in [('note',False),('pinned',True)]:
        seed(db,note,pinned=pinned)
        for k in range(3):
            delivery(db,str(k),'success',days=180,note=note)
        confidence.refresh_note(db,b'secret','alice',note)
        assert state(db,note)[:4]==('active' if pinned else 'dormant',4,1,pytest.approx(.2,abs=.001))


def test_scheduled_sweep_only_applies_changed_votes(db,monkeypatch):
    from contextlib import contextmanager
    from threading import Event
    @contextmanager
    def opened(*args,**kwargs):
        yield db
    monkeypatch.setattr(confidence,'open_experience_conn',opened)
    settings=SimpleNamespace(ticket_secret=b'secret')
    seed(db,'note')
    delivery(db,'one','success')
    assert confidence.refresh_library(settings,Event())==(1,1)
    assert confidence.refresh_library(settings,Event())==(1,0)
    assert state(db)[:3]==('active',2,1)
