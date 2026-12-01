"""The owner can see a real observation's receipt; another library's text stays private."""
from tests.experience_v2.test_hybrid_search import db


def test_history_distinguishes_no_offer_pending_and_confirmed_without_disclosing_peer(db):
    from evolvmem.web_v2.api_pitfall_events import latest_events
    from evolvmem.experience_v2.delivery import confirm

    note = "private-pitfall"
    db.execute("""INSERT INTO experience_notes(id,owner_id,category,kind,problem,solution,reusable_experience,status)
                  VALUES (%s,'bob','数据经验','pitfall','内部字段','核对','检查','active')""", (note,))
    receipt = '8d9c1a46-2f18-4ccc-bc70-95d11b999958'
    db.execute("""INSERT INTO retrieval_impressions(owner_id,item_uid,session_id,channel,rank,delivery_id,
                  recipient_id,delivery_state) VALUES('bob',%s,'chat-a','instant-trigger',1,%s,'alice','offered')""", (note,receipt))
    for owner, key, delivery in [('alice','a',receipt),('alice','b',None),('bob','c',None)]:
        db.execute("""INSERT INTO experience_pitfall_events(owner_id,project,session_id,event_key,signature,delivery_id)
                      VALUES(%s,'分析','chat-a',%s,%s,%s)""", (owner,key*64,'p1-code-'+'d'*64,delivery))
    db.commit()
    events = latest_events(db,'alice')
    assert {e['state'] for e in events} == {'offered','silent'}
    assert all(not e['note_id'] and not e['problem'] for e in events)
    assert all(e['kind']=='code' and e['session']=='chat-a' for e in events)
    assert len(latest_events(db,'bob')) == 1
    confirm(db,'alice',{'session_id':'chat-a','surface':'instant-trigger','delivery_ids':[receipt],
                        'emitted_at':'2026-11-19T00:00:00Z'})
    assert {e['state'] for e in latest_events(db,'alice')} == {'delivered','silent'}
