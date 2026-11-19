"""Exercise the live and backfill transaction boundaries against actual PostgreSQL locks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from types import SimpleNamespace

import psycopg
import pytest

from evolvmem.experience_v2.backfill.runner import BackfillRunner
from evolvmem.experience_v2.pipeline import live_worker


def test_reverse_rule_lock_restarts_the_whole_live_or_backfill_source(pg_exp_schema, monkeypatch):
    setup, schema, dsn = pg_exp_schema
    setup.execute("CREATE TABLE effects(source text, phase text, PRIMARY KEY(source, phase))")
    setup.commit()
    barrier = Barrier(2)
    attempts = {}
    now = datetime.now(timezone.utc)

    class Scheduler:
        def process_session_if_ready(self, conn, source, **kwargs):
            attempts[source] = attempts.get(source, 0) + 1
            first, second = ('A', 'B') if source == 'archive:live' else ('B', 'A')
            conn.execute("INSERT INTO effects VALUES(%s, 'started')", (source,))
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (first,))
            if attempts[source] == 1:
                barrier.wait(timeout=8)
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (second,))
            conn.execute("INSERT INTO effects VALUES(%s, 'proposal')", (source,))
            return {'status': 'completed', 'proposals': 1}

    scheduler = Scheduler()
    queue = SimpleNamespace(
        check_run_gate=lambda **kw: {'allowed': True},
        claim_next_jobs=lambda conn, **kw: [{'job_id': 'job', 'source_ref': 'archive:backfill'}],
        mark_job_result=lambda conn, **kw: conn.execute("INSERT INTO effects VALUES('archive:backfill', %s)", (kw['status'],)),
    )
    runner = object.__new__(BackfillRunner)
    runner.policy, runner.queue, runner.scheduler = None, queue, scheduler
    summary = SimpleNamespace(source_ref='archive:live', session_id='live', library='personal', history_owner_id='owner', source_digest='digest')
    source = SimpleNamespace(summary=summary, family='family', native_upload=False, immutable=True, created=now)
    session = SimpleNamespace(summary=summary, records=[object()])
    reader = SimpleNamespace(get_session=lambda ref: session)
    monkeypatch.setattr(live_worker.live_sources, 'claim', lambda *args: True)
    monkeypatch.setattr(live_worker.live_sources, 'complete', lambda conn, *args:
                        conn.execute("INSERT INTO effects VALUES('archive:live', 'completed')"))

    def run(track):
        with psycopg.connect(dsn, autocommit=track == 'live', options=f'-c search_path={schema},public -c lock_timeout=6s') as worker:
            if track == 'backfill':
                return runner.run_queued_batch(worker, scope_kind='project', scope_value='p')['results'][0]['result']['status']
            return live_worker._advance_source(worker, scheduler, reader, 'owner', 'v', source, [], now)['status']

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(run, ['live','backfill'])) == ['completed', 'completed']
    assert sorted(attempts.values()) == [1, 2]
    assert set(setup.execute('SELECT source,phase FROM effects')) == {
        (source, phase) for source in attempts for phase in ('started', 'proposal', 'completed')}


def test_source_retry_is_bounded_and_keeps_other_errors(pg_exp_schema):
    from evolvmem.experience_v2.pipeline.worker_transaction import run_source_transaction
    conn, _, _ = pg_exp_schema
    conn.execute('CREATE TABLE attempts(value int)')
    for error, expected in [(psycopg.errors.DeadlockDetected, 3), (ValueError, 1)]:
        calls = []
        def fail():
            calls.append(1)
            conn.execute('INSERT INTO attempts VALUES (1)')
            raise error('fixture')
        with pytest.raises(error):
            run_source_transaction(conn, fail)
        assert len(calls) == expected
        assert conn.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] == 0


def test_concurrent_auto_l3_writes_one_note_and_preserves_the_other_proposal(pg_exp_schema, monkeypatch):
    from tests.stage2.test_review_rule_groups import add
    from evolvmem.experience_v2.gate import reconcile
    from evolvmem.experience_v2.schema import apply_experience_migrations
    from evolvmem.experience_v2.writer import ExperienceWriter, TicketIssuer

    setup, schema, dsn = pg_exp_schema
    apply_experience_migrations(setup)
    first, second = add(setup, 'l3-first'), add(setup, 'l3-second', track='backfill')
    setup.commit()
    barrier = Barrier(2)
    def judge(*args, **kwargs):
        # Both adjudications observed the same snapshot before either started writing.
        barrier.wait(timeout=8)
        return dict(relation=None, target_note_id=None, confidence=1., reason='new', calls_used=0,
                    candidates_checked=0, tokens_used=0)
    monkeypatch.setattr(reconcile, 'assess_l3_shadow', judge)
    monkeypatch.setattr(reconcile.category_policy, 'admission_mode', lambda *args, **kw: 'auto')
    def run(uid):
        with psycopg.connect(dsn, options=f'-c search_path={schema},public -c lock_timeout=5s') as worker:
            return reconcile.run_l3_reconcile_gate(worker, uid, judge_model='judge',
                judge_transport=None, writer=ExperienceWriter('test'), ticket_issuer=TicketIssuer('test', gate_id='L3'),
                gate_mode='auto')
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, [first, second]))
    assert setup.execute('SELECT COUNT(*) FROM experience_notes').fetchone()[0] == 1
    assert sorted(row[0] for row in setup.execute('SELECT state FROM experience_proposals')) == ['accepted', 'review']
    assert setup.execute("SELECT COUNT(*) FROM proposal_decisions WHERE layer='L3'").fetchone()[0] == 2


@pytest.mark.parametrize("registered", [False, True])
def test_reverse_batch_review_serializes_in_both_generations(pg_exp_schema, registered):
    from tests.stage2.test_review_rule_groups import add, SECRET
    from evolvmem.experience_v2.gate.review_inbox import ReviewInboxError, ReviewInboxService
    from evolvmem.experience_v2.schema import apply_experience_migrations

    setup, schema, dsn = pg_exp_schema
    apply_experience_migrations(setup)
    a = add(setup, 'batch-A', register=registered, solution='A')
    b = add(setup, 'batch-B', register=registered, solution='B')
    setup.commit()
    barrier = Barrier(2)
    def decide(ids):
        with psycopg.connect(dsn, options=f'-c search_path={schema},public -c lock_timeout=5s') as worker:
            barrier.wait(timeout=8)
            try:
                result = ReviewInboxService(ticket_secret=SECRET).batch_decide(
                    worker,owner_id='test-u',reviewer_id='test-u',proposal_uids=ids,user_verdict='accept')
                assert [item['proposal_uid'] for item in result['results']] == ids
                return 'completed'
            except ReviewInboxError as err:
                worker.rollback()
                return err.code
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(decide, [[a,b], [b,a]]))
    assert sorted(results) == ['completed', 'proposal_already_reviewed']
    assert setup.execute('SELECT COUNT(*) FROM experience_notes').fetchone()[0] == 2
    assert setup.execute('SELECT COUNT(*) FROM review_decisions').fetchone()[0] == 2


@pytest.mark.parametrize(('changed_scope', 'expected'), [(False, True), (True, False)])
def test_l3_duplicate_target_proof_binds_reviewed_content_and_scope(pg_exp_schema, monkeypatch, changed_scope, expected):
    import json
    from tests.stage2.test_review_rule_groups import add, decide
    from evolvmem.experience_v2.gate import reconcile
    from evolvmem.experience_v2.schema import apply_experience_migrations
    from evolvmem.experience_v2.writer import ExperienceWriter, TicketIssuer

    setup, _, _ = pg_exp_schema
    apply_experience_migrations(setup)
    first = add(setup, 'target')
    decide(setup, first)
    target, reusable = setup.execute('SELECT id,reusable_experience FROM experience_notes').fetchone()
    second = add(setup, 'next', solution='实验结束时立即逐一熄灭工位灯', session='different')
    if changed_scope:
        setup.execute("UPDATE experience_proposals SET scope='{}' WHERE uid=%s", (second,))
    def transport(model, messages, limit):
        prompt = messages[1]['content']
        assert f'R:{reusable}' in prompt.split('候选旧经验:')[1]
        assert 'kind=preference' in prompt and '误区:' in prompt
        return {'text': json.dumps(dict(relation='duplicate', target_note_id=target, confidence=.98, reason='same'))}
    monkeypatch.setattr(reconcile.category_policy, 'admission_mode', lambda *args, **kw: 'review')
    reconcile.run_l3_reconcile_gate(setup, second, judge_model='judge', judge_transport=transport,
        writer=ExperienceWriter('test'), ticket_issuer=TicketIssuer('test', gate_id='L3'), gate_mode='review')
    meta = setup.execute("SELECT meta_json FROM proposal_decisions WHERE proposal_uid=%s AND layer='L3'", (second,)).fetchone()[0]
    assert bool(meta.get('review_target_key')) is expected
