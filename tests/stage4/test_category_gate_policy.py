"""Category policies are driven only by attributable human reviews."""
from evolvmem.experience_v2.gate import category_policy as policy
from evolvmem.experience_v2.gate.review_inbox import ReviewInboxService
from tests.stage4.test_task_b4_calibration import _seed_review


def seed(conn, n, *, verdict='pass', user='accept', owner='owner-cal', track='live', category='业务经验'):
    for i in range(n):
        _seed_review(conn, owner_id=owner, source_track=track, category=category,
                     gate_verdict=verdict, user_verdict=user, problem=f'case {i}')
    conn.commit()


def evaluate(conn, track='live', category='业务经验', owner='owner-cal'):
    return policy.evaluate_group(conn, owner, track, category)


def test_real_samples_promote_by_one_step_and_rollback_is_durable(pg_s4_migrated, monkeypatch):
    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED', '1')
    seed(conn, 55, verdict=None)
    seed(conn, 10, verdict='review')
    seed(conn, 19)
    assert evaluate(conn)['mode'] == 'review'
    seed(conn, 1)
    assert evaluate(conn)['mode'] == 'partial'
    assert evaluate(conn, 'backfill')['mode'] == 'review'
    assert evaluate(conn, category='前端经验')['mode'] == 'review'
    assert evaluate(conn, owner='other')['mode'] == 'review'
    seed(conn, 30)
    assert evaluate(conn)['mode'] == 'auto'
    seed(conn, 3, user='reject')
    assert evaluate(conn)['mode'] == 'auto'  # Exactly 17/20
    seed(conn, 1, user='reject')
    row = evaluate(conn)
    assert (row['mode'], row['recent_agreed'], row['evaluable']) == ('review', 16, 54)
    assert evaluate(conn)['mode'] == 'review'  # A timer retry cannot re-promote on identical evidence.
    data = policy.dashboard(conn, 'owner-cal')
    assert len(data['groups']) == 8
    assert {(g['source_track'], g['mode'], g['evaluable']) for g in data['groups']
            if g['category'] == '数据经验'} == {('live', 'review', 0), ('backfill', 'review', 0)}
    assert [e['to_mode'] for e in reversed(data['events'])] == ['partial', 'auto', 'review']
    assert data['events'][0]['reason'] == 'rolling_decline'
    assert policy.dashboard(conn, 'other')['events'] == []
    assert policy.sample_for_review('prop-immutable') == policy.sample_for_review('prop-immutable')


def test_web_decision_updates_mode_before_return_and_skips_automatic_results(pg_s4_migrated, monkeypatch):
    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED', '1')
    seed(conn, 19, category='系统环境经验')
    from tests.stage2.test_task28_review_inbox_and_shadow import _seed_proposal
    uid = _seed_proposal(conn, owner_id='owner-cal', source_track='live', state='review',
                         gate_verdict='reject', gate_reason='task_log', gate_confidence=0.9)
    svc = ReviewInboxService(ticket_secret=b'test-review-owner-secret')
    svc.decide(conn, owner_id='owner-cal', reviewer_id='owner-cal', proposal_uid=uid,
               user_verdict='reject', user_reason='task_log')
    row = next(g for g in policy.dashboard(conn, 'owner-cal')['groups'] if g['source_track'] == 'live' and g['category'] == '系统环境经验')
    assert (row['mode'], row['evaluable'], row['agreed']) == ('partial', 20, 20)
    assert policy.dashboard(conn, 'owner-cal')['events'][0]['reason'] == 'threshold_met'


def test_backlog_never_jumps_two_levels_without_new_evidence(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    seed(conn, 51, track='backfill')
    assert evaluate(conn,'backfill')['mode'] == 'partial'
    assert evaluate(conn,'backfill')['mode'] == 'partial'
    seed(conn, 1, track='backfill')
    assert evaluate(conn,'backfill')['mode'] == 'auto'
    assert evaluate(conn)['mode'] == 'review'


def test_legacy_ungrouped_reviewed_duplicate_merges_once_and_partial_preserves_an_audit_sample(pg_s4_migrated, monkeypatch):
    from evolvmem.experience_v2.gate.dedupe import run_l1_dedupe
    from evolvmem.experience_v2.writer import TicketIssuer, ExperienceWriter
    from tests.stage2.test_task27_l1_dedupe_merge import _DeterministicEmbedder, SECRET
    from tests.stage2.test_review_rule_groups import add
    from evolvmem.experience_v2.writer import Op

    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED', '1')
    # A proposal from before grouped reviews has no member row. Match all
    # fields and use distinct sources, not the same evidence three times.
    solution = '实验结束后检查 DNS 再关闭工位照明'
    ticket = TicketIssuer(SECRET, gate_id='seed-user').issue(
        proposal_uid='manual-category', decision_id='seed-category', lane='user_fast')
    existing = ExperienceWriter(SECRET).apply(conn, ticket, Op(
        action='create', owner_id='owner-37', actor_id='owner-37', request_id='seed-category',
        category='系统环境经验', kind='preference', scope={'platform':'DemoLab'}, problem='如何收尾',
        solution=solution, reusable_experience='只操作本轮启用的实验工位', origin='manual',
        evidence=[{'library':'personal','source':'archive:10'}], embedding=[0.98,0.2]+[0.0]*766,
    ))['experience']['id']

    def dedupe(suffix):
        uid = add(conn, 'category-dup-'+suffix, owner='owner-37', category='系统环境经验',
                  source='archive:'+suffix, session=suffix, solution=solution, register=False, state='pending')
        run_l1_dedupe(conn, uid, embedder=_DeterministicEmbedder(), ticket_issuer=TicketIssuer(SECRET,gate_id='l1'),
                      writer=ExperienceWriter(SECRET))
        return uid, conn.execute('SELECT state FROM experience_proposals WHERE uid=%s',(uid,)).fetchone()[0]

    uid, state = dedupe('manual')
    assert state == 'review'
    assert conn.execute('SELECT occurrence_count FROM experience_notes WHERE id=%s',(existing,)).fetchone()[0] == 1
    reviewed = ReviewInboxService(ticket_secret=SECRET).decide(conn, owner_id='owner-37', reviewer_id='owner-37',
                                                             proposal_uid=uid, user_verdict='accept')
    assert (reviewed['state'], reviewed['note']['id']) == ('merged', existing)
    seed(conn,19,owner='owner-37',category='系统环境经验')
    assert evaluate(conn,category='系统环境经验',owner='owner-37')['mode'] == 'partial'
    monkeypatch.setattr(policy,'sample_for_review',lambda uid:False)
    assert dedupe('auto')[1] == 'merged'
    monkeypatch.setattr(policy,'sample_for_review',lambda uid:True)
    assert dedupe('sample')[1] == 'review'
    assert conn.execute('SELECT occurrence_count FROM experience_notes WHERE id=%s',(existing,)).fetchone()[0] == 3
    assert evaluate(conn,category='系统环境经验',owner='owner-37')['evaluable'] == 20


def test_grouped_reviews_do_not_merge_different_answers_despite_matching_topic(pg_s4_migrated, monkeypatch):
    from evolvmem.experience_v2.gate.dedupe import run_l1_dedupe
    from evolvmem.experience_v2.writer import TicketIssuer, ExperienceWriter
    from tests.stage2.test_task27_l1_dedupe_merge import _seed_active_note, _DeterministicEmbedder, SECRET
    from tests.stage3.test_task37_l3_reconcile import _propose_candidate

    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED', '1')
    existing = _seed_active_note(conn, owner_id='owner-37', category='系统环境经验', problem='DNS',
                                 embedding_3d=[0.98,0.2,0])
    uid = _propose_candidate(conn, req_id='new-rule', problem='DNS', solution='测试方案', reusable='操作规则')
    run_l1_dedupe(conn, uid, embedder=_DeterministicEmbedder(), ticket_issuer=TicketIssuer(SECRET,gate_id='l1'),
                  writer=ExperienceWriter(SECRET))
    reviewed = ReviewInboxService(ticket_secret=SECRET).decide(conn, owner_id='owner-37', reviewer_id='owner-37',
                                                             proposal_uid=uid, user_verdict='accept')
    assert reviewed['state'] == 'accepted' and reviewed['note']['id'] != existing
    assert conn.execute('SELECT occurrence_count FROM experience_notes WHERE id=%s',(existing,)).fetchone()[0] == 1


def test_live_and_backfill_admissions_obey_active_mode_and_later_rollback(pg_s4_migrated, monkeypatch):
    from evolvmem.experience_v2.gate.reconcile import run_l3_reconcile_gate
    from evolvmem.experience_v2.writer import ExperienceWriter, TicketIssuer
    from tests.stage3.test_task37_l3_reconcile import _propose_candidate
    import json

    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED','1')
    monkeypatch.setattr(policy,'sample_for_review',lambda uid:False)
    def gate(name, confidence, track='live', bad=False):
        uid = _propose_candidate(conn, req_id='policy-test-'+name, problem=name, solution='做法', reusable='经验')
        conn.execute('UPDATE experience_proposals SET source_track=%s WHERE uid=%s',(track,uid))
        def judge(*args, **kwargs):
            msg = 'unknown' if bad else json.dumps({'relation':'none','confidence':confidence})
            return {'text':msg,'input_tokens':1,'output_tokens':1}
        res = run_l3_reconcile_gate(conn,uid,judge_model='isolated-judge',judge_transport=judge,
                                    writer=ExperienceWriter(b'gate-test'),ticket_issuer=TicketIssuer(b'gate-test',gate_id='L3'))
        return res.get('new_note_id')
    seed(conn,20,owner='owner-37',category='系统环境经验')
    assert evaluate(conn,category='系统环境经验',owner='owner-37')['mode'] == 'partial'
    assert gate('first',1)
    assert gate('low',0.6) is None
    assert gate('other-track',1,track='backfill') is None
    seed(conn,30,owner='owner-37',category='系统环境经验')
    assert evaluate(conn,category='系统环境经验',owner='owner-37')['mode'] == 'auto'
    assert gate('routine',0.85)
    assert gate('invalid',1,bad=True) is None
    seed(conn,4,owner='owner-37',category='系统环境经验',user='reject')
    assert evaluate(conn,category='系统环境经验',owner='owner-37')['mode'] == 'review'
    assert gate('after-rollback',1) is None
    assert conn.execute('SELECT count(*) FROM experience_notes').fetchone()[0] == 2


def test_deciding_the_fourth_recent_disagreement_rolls_back_in_same_transaction(pg_s4_migrated, monkeypatch):
    from tests.stage2.test_task28_review_inbox_and_shadow import _seed_proposal
    from evolvmem.experience_v2.gate.review_inbox import ReviewInboxError
    import pytest
    conn = pg_s4_migrated[0]
    monkeypatch.setenv('EVOLVMEM_CATEGORY_GATES_ENABLED', '1')
    group = dict(owner='owner-cal', category='系统环境经验')
    seed(conn, 20, **group)
    assert evaluate(conn, **group)['mode'] == 'partial'
    seed(conn, 30, **group)
    assert evaluate(conn, **group)['mode'] == 'auto'
    seed(conn, 3, user='reject', **group)
    uid = _seed_proposal(conn, owner_id=group['owner'], source_track='live', state='review',
                         gate_verdict='pass', gate_reason='weak_evidence')
    svc = ReviewInboxService(ticket_secret=b'test-web-rollback')
    args = dict(owner_id=group['owner'], reviewer_id=group['owner'], proposal_uid=uid,
                user_verdict='reject', user_reason='wrong_scope')
    svc.decide(conn, **args)
    event = policy.dashboard(conn,group['owner'])['events'][0]
    assert (event['from_mode'],event['to_mode'],event['recent_agreed']) == ('auto','review',16)
    with pytest.raises(ReviewInboxError, match='proposal_already_reviewed'):
        svc.decide(conn, **args)
    assert len(policy.dashboard(conn,group['owner'])['events']) == 3
