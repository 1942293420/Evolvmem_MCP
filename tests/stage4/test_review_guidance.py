"""Confirmed human reasons carry to the next applicable admission only."""
from evolvmem.experience_v2.gate import review_guidance
from evolvmem.experience_v2.gate.review_inbox import ReviewInboxService
from tests.stage2.test_task28_review_inbox_and_shadow import _seed_proposal


def test_human_reason_is_scoped_cited_and_reused_at_the_write_boundary(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    svc = ReviewInboxService(ticket_secret=b'review-reason-integration')
    problem = 'Ozon 订单运费核对需要明确适用的平台'
    old = _seed_proposal(conn, problem=problem)
    svc.decide(conn, owner_id='owner-alpha', reviewer_id='owner-alpha', proposal_uid=old,
               user_verdict='reject', user_reason='wrong_scope', note='请写清适用平台')
    new = _seed_proposal(conn, problem=problem+'和店铺')
    data = review_guidance.for_proposal(conn, 'owner-alpha', new, freeze=True)
    assert len(data) == 1 and data[0]['proposal_uid'] == old
    assert data[0]['note'] == '请写清适用平台' and data[0]['reason'] == 'wrong_scope'
    assert data[0]['needs_check'] and data[0]['problem'] == problem
    alien = _seed_proposal(conn, problem=problem, owner_id='owner-b')
    other_track = _seed_proposal(conn, problem=problem, source_track='backfill')
    unrelated = _seed_proposal(conn, problem='怎样部署 Chromium 字体')
    for owner, uid in [('owner-b',alien),('owner-alpha',other_track),('owner-alpha',unrelated)]:
        assert review_guidance.for_proposal(conn, owner, uid) == []
    assert review_guidance.for_proposal(conn,'owner-alpha',new) == data


def test_approval_without_reason_is_unknown_and_edits_are_labelled(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    svc = ReviewInboxService(ticket_secret=b'review-reason-integration')
    def prop():
        return _seed_proposal(conn, problem='按仓库拆分 Ozon 平台每日运单')
    def accept(uid, **kw):
        return svc.decide(conn,owner_id='owner-alpha', reviewer_id='owner-alpha',proposal_uid=uid,**kw)
    accept(prop(),user_verdict='accept')
    assert review_guidance.for_proposal(conn,'owner-alpha',prop()) == []
    accept(prop(),user_verdict='edit_accept',edited_payload={'solution':'仅对 Ozon 本土店按运单复核'})
    ref = review_guidance.for_proposal(conn,'owner-alpha',prop())[0]
    assert not ref['note'] and ref['changed']['solution']['after'] == '仅对 Ozon 本土店按运单复核'
    accept(prop(),user_verdict='accept',note='已有逐单核对依据')
    refs = review_guidance.for_proposal(conn,'owner-alpha',prop())
    assert any(x['note']=='已有逐单核对依据' and x['verdict']=='accept' for x in refs)


def test_scope_reason_holds_real_auto_admission_until_human_check(pg_s4_migrated, monkeypatch):
    from evolvmem.experience_v2.gate import category_policy
    from evolvmem.experience_v2.gate.reconcile import run_l3_reconcile_gate
    from evolvmem.experience_v2.writer import ExperienceWriter, TicketIssuer
    from tests.stage4.test_category_gate_policy import seed, evaluate
    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED','1')
    monkeypatch.setattr(category_policy, 'sample_for_review', lambda uid:False)
    group = dict(owner='owner-alpha',category='系统环境经验')
    seed(conn,20,**group)
    evaluate(conn,**group)
    seed(conn,30,**group)
    assert evaluate(conn,**group)['mode']=='auto'
    prob = '按平台核实 Ozon 跨境运单费用'
    prev = _seed_proposal(conn,problem=prob)
    ReviewInboxService(ticket_secret=b'test-guide').decide(conn,owner_id='owner-alpha',reviewer_id='owner-alpha',
        proposal_uid=prev,user_verdict='reject',user_reason='wrong_scope',note='写清适用平台')
    curr = _seed_proposal(conn,problem=prob)
    res = run_l3_reconcile_gate(conn,curr,judge_model='isolated-test',judge_transport=None,
                               writer=ExperienceWriter(b'test-guide'),ticket_issuer=TicketIssuer(b'test-guide',gate_id='L3'))
    assert res['new_note_id'] is None
    state, refs = conn.execute('SELECT state,review_guidance FROM experience_proposals WHERE uid=%s',(curr,)).fetchone()
    assert state=='review' and refs[0]['review_id']
    assert conn.execute('SELECT count(*) FROM experience_notes').fetchone()[0]==0
