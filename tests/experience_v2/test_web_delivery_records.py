from uuid import uuid4
from psycopg.types.json import Jsonb
import pytest

from evolvmem.web_v2 import api_experiences as api
from evolvmem.web_v2.common import V2ApiError
from tests.experience_v2.test_web_hybrid_search import Console, web, db
from tests.experience_v2.test_hybrid_search import seed


def delivered(conn, nid, recipient, usage=None, state='delivered'):
    return conn.execute(
        """INSERT INTO retrieval_impressions
           (owner_id,item_uid,recipient_id,channel,agent_client,model,session_id,delivery_id,
            delivery_state,delivered_at,usage_result,outcome_check_status)
           VALUES ('alice',%s,%s,'prompt-submit','unified-mcp','unknown','chat',%s,%s,now(),%s,%s)
           RETURNING id""",
        (nid, recipient, str(uuid4()), state, Jsonb(usage) if usage else None,
         'checked' if usage else 'awaiting_analysis')).fetchone()[0]


def test_each_delivery_retains_own_status_title_and_original(web):
    seed(web,'note',problem='如何核对运单？',solution='先核对订单，再核对运单。')
    old=delivered(web,'note','alice',{'adoption':'used','outcome':'success','reason':'command_recovered'})
    latest=delivered(web,'note','alice',{'adoption':'unknown','outcome':'unknown','reason':'awaiting_turn_end'})
    delivered(web,'note','alice',state='offered')
    delivered(web,'note','someone-else')
    page=api.list_delivery_records(Console(),'alice',{'limit':'1'})
    a=page['items'][0]
    assert (a['id'],a['problem'],a['adoption'],a['reason'],a['hits'])==(latest,'如何核对运单？','unknown','awaiting_turn_end',2)
    page=api.list_delivery_records(Console(),'alice',{'limit':'1','before_id':str(page['next_before_id'])})
    assert page['next_before_id'] is None and [(r['id'],r['adoption'],r['outcome'],r['hits']) for r in page['items']]==[(old,'used','success',2)]
    original=api.get_experience_trace(Console(),'alice',a['note_id'],{})['note']
    assert original['problem']==a['problem'] and original['solution']=='先核对订单，再核对运单。'


def test_library_access_receipt_ownership_and_missing_original(web):
    seed(web,'hidden',problem='仅所有者可见',status='retired')
    delivered(web,'hidden','reader')
    delivered(web,'missing','reader')
    delivered(web,'secret','alice')
    data=api.list_delivery_records(Console(),'reader',{'owner_id':'alice'})
    assert {r['note_id'] for r in data['items']}=={'hidden','missing'}
    assert all(not r['has_note'] and not r['problem'] for r in data['items'])
    with pytest.raises(V2ApiError):
        api.list_delivery_records(Console(),'intruder',{'owner_id':'alice'})
