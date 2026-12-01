from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from evolvmem.experience_v2.pipeline import live_worker
from evolvmem.experience_v2.pipeline.history_reader import InMemoryHistoryReader
from evolvmem.experience_v2.pipeline.pg_history_reader import _parse_lines_to_records
from evolvmem.experience_v2.pg_experience_store import PgExperienceSettings, open_experience_conn
from evolvmem.product_policy import ProductPolicy
from tests.stage3.test_task39_live_worker import _DummyEmbedder, _live_fake_transports, _make_live_session


def run(conn, reader, **overrides):
    _, flash, strong, judge = _live_fake_transports()
    return live_worker.run_live_pipeline_tick(conn,history_reader=reader,owner_id='self',since='2026-11-14T10:00:00Z',
        now=datetime(2026,11,14,12,0,tzinfo=timezone.utc),policy=ProductPolicy(experience_pipeline_enabled=True),
        flash_transport=flash,strong_transport=strong,judge_transport=judge,embedder=_DummyEmbedder(),
        completed_habit_scan={'scanned':0,'errors':0},**overrides)


def test_terminal_archive_not_opened_and_a_failed_claim_cannot_starve_other_chats(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    a = _make_live_session('archive:1',created_at='2026-11-14T10:01:00Z')
    b = _make_live_session('archive:2',created_at='2026-11-14T10:02:00Z')
    class Reader(InMemoryHistoryReader):
        reads = []
        def get_session(self, ref):
            self.reads.append(ref)
            if ref=='archive:1':
                raise OSError('bad archive')
            return super().get_session(ref)
    reader = Reader([a,b])
    assert run(conn,reader,limit=1)['errors']==1
    assert run(conn,reader,limit=1)['completed']==1
    reader.reads.clear()
    result = run(conn,reader,limit=1)
    assert result['already_processed']==1 and reader.reads==['archive:1']


def test_cli_transaction_survives_interrupt_during_the_next_archive(pg_s4_migrated):
    conn, schema, dsn = pg_s4_migrated
    conn.commit()
    a = _make_live_session('archive:1',created_at='2026-11-14T10:01:00Z')
    b = _make_live_session('archive:2',created_at='2026-11-14T10:02:00Z')
    class Interrupt(InMemoryHistoryReader):
        def get_session(self, ref):
            if ref=='archive:2':
                raise KeyboardInterrupt()
            return super().get_session(ref)
    with pytest.raises(KeyboardInterrupt), open_experience_conn(PgExperienceSettings(dsn=dsn,schema=schema)) as db:
        db.commit()
        db.autocommit=True
        run(db,Interrupt([a,b]),limit=2)
    assert conn.execute("SELECT session_id FROM pipeline_segment_runs WHERE owner_id='self' AND status='completed'").fetchall()==[('archive:1',)]
    assert conn.execute("SELECT source_ref,status FROM pipeline_live_source_checkpoints ORDER BY source_ref").fetchall()==[
        ('archive:1','completed'),('archive:2','attempted')]
    assert run(conn,InMemoryHistoryReader([a,b]),limit=1)['completed']==1


def test_real_native_prefix_is_required_to_reuse_old_model_work():
    from evolvmem.experience_v2.pipeline.live_sources import previous_index
    old = b'line 1\nline 2\n'
    checkpoint = [(len(old),sha256(old).hexdigest(),5)]
    assert previous_index(old+b'line 3\n',checkpoint)==5
    assert previous_index(b'line X\nline 2\nline 3\n',checkpoint)==-1
    assert previous_index(b'line 1\n',checkpoint)==-1


def test_new_success_can_resolve_a_failure_from_the_verified_older_snapshot():
    from evolvmem.experience_v2.pipeline.events import parse_session_events
    from evolvmem.experience_v2.pipeline.scheduler import _slice_delta_parsed, detect_key_moments
    old=_make_live_session('archive:1',created_at='2026-11-14T10:00:00Z')
    parsed=parse_session_events(old)
    failed=next(o.event_index for o in parsed.tool_outcomes if o.is_error)
    delta,_=_slice_delta_parsed(parsed,failed,verified_append=True)
    recovered=[m for m in detect_key_moments(delta) if m.kind=='fail_to_success']
    assert len(recovered)==1 and recovered[0].event_range[0]==failed and recovered[0].event_range[1]>failed


def test_metadata_size_routes_one_large_source_and_never_opens_unknown_or_over_cap(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    sessions = []
    for i, size in enumerate([300, None, 121, 1, 1],1):
        session = _make_live_session(f'archive:{i}',created_at=f'2026-11-14T10:0{i}:00Z')
        sessions.append(replace(session,summary=replace(session.summary,source_bytes=None if size is None else size*1024*1024)))
    class Reader(InMemoryHistoryReader):
        requires_known_archive_size=True
        def get_session(self, ref):
            assert ref not in ('archive:1','archive:2')
            return super().get_session(ref)
    reader=Reader(sessions)
    first=run(conn,reader,limit=30)
    assert (first['deferred_size'],first['processed'],first['completed'])==(2,1,1)
    assert conn.execute("SELECT source_ref FROM pipeline_live_source_checkpoints WHERE status='completed'").fetchall()==[('archive:3',)]
    assert run(conn,reader,limit=30)['completed']==2
    assert conn.execute("SELECT count(*) FROM pipeline_live_source_checkpoints WHERE status='deferred_size'").fetchone()[0]==2


def test_versioned_native_append_only_runs_new_moments_and_legacy_terminal_skips_the_original(pg_s4_migrated):
    conn=pg_s4_migrated[0]
    head=sha256(b'device and native identity').hexdigest()
    def snapshot(rows, seq):
        raw=''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows).encode()
        digest=sha256(raw).hexdigest()
        external=head+':'+digest
        blank=_make_live_session('archive:'+str(seq),created_at=f'2026-11-14T10:0{seq}:00Z')
        summ=replace(blank.summary,session_id=external,external_session_id=external,logical_session_id='native',
                     source_digest=digest,source_bytes=len(raw),source_order=seq,history_owner_id='self')
        return replace(blank,summary=summ,raw_bytes=raw,records=tuple(_parse_lines_to_records(raw.decode())))
    header={'type':'session_meta','payload':{'id':'native'}}
    def user(text):
        return {'type':'event_msg','payload':{'type':'user_message','message':text}}
    base=[header,user('Always use a worker for internal-sync loops.')]
    first=snapshot(base,1)
    added=snapshot(base+[user('Please remember to save the new ledger receipt.')],2)
    class Reader(InMemoryHistoryReader):
        def get_session(self, ref):
            assert ref!='archive:1'
            return super().get_session(ref)
    conn.execute("""INSERT INTO pipeline_segment_runs(owner_id,track,session_id,segment_hash,pipeline_version,status,last_event_index)
        VALUES('self','live',%s,'oldhash',%s,'completed',1)""",(first.summary.session_id,live_worker.DEFAULT_PIPELINE_VERSION))
    reader=Reader([first,added])
    assert run(conn,reader)['completed']==1
    assert conn.execute("SELECT count(*) FROM llm_calls WHERE owner_id='self' AND stage='extract'").fetchone()[0]==1
    assert run(conn,reader)['already_processed']==1
    assert conn.execute("SELECT last_event_index FROM pipeline_live_source_checkpoints WHERE status='completed'").fetchone()[0]==2
    other=replace(added,summary=replace(added.summary,history_owner_id='other'))
    assert run(conn,InMemoryHistoryReader([other]))['processed']==0
