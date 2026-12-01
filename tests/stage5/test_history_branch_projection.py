import hashlib
import json
import uuid

from psycopg import sql
import pytest

from evolvmem.history_pg.config import PgHistoryConfig
from evolvmem.history_pg.candidate_reader import PgHistoryCandidateReader
from evolvmem.history_pg.live_history_sync import sync_session_archive_conn
from evolvmem.history_pg.schema import apply_history_schemas, ensure_databases_exist
from evolvmem.history_pg.workspace_index import index_history_workspaces
from evolvmem.history_pg.workspace_paths import workspace_key
from evolvmem.history_pg.workspace_views import WorkspaceHistoryReader
from tests.stage5.conftest import STAGE5_PG_CONTAINER, STAGE5_PG_PORT, STAGE5_PW_FILE
from tests.test_history_branch_identity import header, record, request, transcript


@pytest.fixture(scope='module')
def branch_db(tmp_path_factory):
    dbname = 'test_branch_' + uuid.uuid4().hex[:12]
    cfg = PgHistoryConfig(port=STAGE5_PG_PORT, admin_password=STAGE5_PW_FILE.read_text().strip(),
                          container_name=STAGE5_PG_CONTAINER, cas_root=tmp_path_factory.mktemp('cas'),
                          history_migration_db=dbname, shared_public_db=dbname, user_history_dbs={'tester': dbname})
    ensure_databases_exist(cfg)
    try:
        apply_history_schemas(cfg)
        yield cfg
    finally:
        with cfg.connect('postgres', autocommit=True) as conn:
            conn.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(dbname)))


def archive(cfg, conn, sid, raw):
    path = cfg.cas_root / f'{sid}.jsonl'
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    aid = conn.execute("INSERT INTO em_runtime.session_archives(project,adapter,external_session_id,payload_path,payload_sha256,device_id,created_at) "
                       "VALUES ('Business alias','codex',%s,%s,%s,'device','2026-11-18') RETURNING id", (sid, str(path), sha)).fetchone()[0]
    return dict(device_id='device', session_id=sid, sha256=sha, archive_id=aid, payload_path=str(path),
                source_format_str='codex-jsonl', project='Business alias', archive_created_at='2026-11-18', data_dir=cfg.cas_root)


def test_existing_branches_reindex_with_no_project_or_message_rewrites(branch_db):
    cfg = branch_db
    sources = {'p': header('p'), 'c': header('c', forked_from_id='p', forked_from_ordinal_exclusive=750),
               's': header('s', forked_from_id='p', forked_from_ordinal_exclusive=750), 'other': header('other'),
               'ghost': header('ghost', forked_from_id='p', source={'subagent': {'other': 'guardian'}}, parent_thread_id='p')}
    with cfg.connect(cfg.history_migration_db) as conn:
        for sid, first in sources.items():
            raw = transcript(first, record('event_msg', type='thread_settings_applied', thread_id=sid), request('needle ' + sid))
            job = archive(cfg, conn, sid, raw)
            aid = job['archive_id']
            conn.execute("INSERT INTO em_history.blocks(block_id,adapter,native_session_id,native_device_id,title,message_count,turn_count,source_archive_ids,block_sha256) "
                         "VALUES (%s,'codex',%s,'device',%s,1,1,%s,%s)", (sid, sid, 'Title ' + sid, json.dumps([aid]), job['sha256']))
            conn.execute("INSERT INTO em_history.messages(block_id,ordinal,content,role) VALUES (%s,1,%s,'user')", (sid,'needle ' + sid))
            conn.execute("INSERT INTO em_history.block_projects(block_id,project,evidence) VALUES (%s,'Business alias','confirmed')", (sid,))
    index_history_workspaces(cfg, cfg.history_migration_db, block_ids=list(sources), data_dir=cfg.cas_root, apply=True)
    reader = WorkspaceHistoryReader(cfg, user_id='tester')
    overview = reader.project_overview(workspace_key('/work/current'))
    blocks = {b['block_id']: b for b in overview['blocks']}
    assert set(blocks) == {'p','c','s','other'}
    assert blocks['c'].get('parent_block_id') == blocks['s'].get('parent_block_id') == 'p'
    assert blocks['c']['fork_parent_ordinal_exclusive'] == 750
    assert {ref['block_id'] for ref in blocks['p']['child_blocks']} == {'c','s'}
    assert blocks['other']['child_blocks'] == [] and not blocks['other']['parent_block_id']
    assert 'ghost' not in {b['block_id'] for b in reader.unassigned()['blocks']}
    assert reader.block_page('ghost')['ok'] is False and reader.block_turn_page('ghost')['ok'] is False
    legacy = PgHistoryCandidateReader(cfg, user_id='tester')
    assert legacy.block_page('ghost')['ok'] is False
    assert 'ghost' not in {h['block_id'] for h in legacy.hybrid_search('needle', limit=10)}
    hits = reader.hybrid_search('needle', limit=10)
    assert {h['block_id'] for h in hits} == set(blocks)
    assert next(h for h in hits if h['block_id']=='c')['thread_kind'] == 'fork'
    assert reader.block_turn_page('c')['parent_block_id'] == 'p'
    with cfg.connect(cfg.history_migration_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM em_history.block_projects WHERE evidence='confirmed'").fetchone()[0] == 5
        assert conn.execute('SELECT COUNT(*) FROM em_history.messages').fetchone()[0] == 5
        conn.execute("INSERT INTO em_history.management_trash(kind,project,key) VALUES ('block','','p')")
    assert not reader.block_page('c')['block']['parent_block_id']
    assert reader.block_turn_page('p')['ok'] is False
    # A copy on another device must not become this fork's parent.
    with cfg.connect(cfg.history_migration_db) as conn:
        conn.execute("INSERT INTO em_history.blocks(block_id,adapter,native_session_id,native_device_id,title) "
                     "VALUES ('other-device-parent','codex','p','different-device','Device copy')")
    assert not reader.block_page('c')['block']['parent_block_id']


def test_uploaded_empty_fork_gets_its_own_zero_message_block(branch_db):
    cfg = branch_db
    sid = 'empty-fork'
    raw = transcript(header(sid, timestamp='2026-11-16T01:02:03Z', forked_from_id='p', forked_from_ordinal_exclusive=113),
                     record('event_msg', type='thread_settings_applied', thread_id=sid))
    with cfg.connect(cfg.history_migration_db) as conn:
        job = archive(cfg, conn, sid, raw)
        for _ in range(2):
            result = sync_session_archive_conn(conn, **job)
            assert result.get('synced') and result['messages'] == 0
        row = conn.execute("SELECT message_count,turn_count,observed_first_at FROM em_history.blocks WHERE native_session_id=%s", (sid,)).fetchone()
        assert row == (0,0,'2026-11-16T01:02:03Z')
        assert conn.execute("SELECT COUNT(*) FROM em_history.messages WHERE block_id=%s", ('live-' + sid,)).fetchone()[0] == 0


def test_transient_recheck_preserves_verified_folder_of_same_archive(branch_db):
    cfg = branch_db
    raw = transcript(header('recover-check'), request('temporary source'))
    with cfg.connect(cfg.history_migration_db) as conn:
        job = archive(cfg, conn, 'recover-check', raw)
        bid = sync_session_archive_conn(conn, **job)['block_id']
    args = dict(block_ids=[bid], data_dir=cfg.cas_root, apply=True)
    assert index_history_workspaces(cfg, cfg.history_migration_db, **args)['verified'] == 1
    (cfg.cas_root / 'recover-check.jsonl').rename(cfg.cas_root / 'temporary-copy.jsonl')
    report = index_history_workspaces(cfg, cfg.history_migration_db, **args)
    assert report.get('retained_verified') == 1
    reader = WorkspaceHistoryReader(cfg, user_id='tester')
    assert reader.block_page(bid)['block']['workspace_path'] == '/work/current'
    (cfg.cas_root / 'temporary-copy.jsonl').rename(cfg.cas_root / 'recover-check.jsonl')


def test_inline_parent_without_verified_child_boundary_is_not_reported_as_an_empty_branch(branch_db):
    cfg = branch_db
    raw = transcript(header('legacy-fork', forked_from_id='ancestor'), header('ancestor'),
                     request('unproven message ownership'))
    with cfg.connect(cfg.history_migration_db) as conn:
        job = archive(cfg, conn, 'legacy-fork', raw)
        result = sync_session_archive_conn(conn, **job)
        assert result == {'synced': False, 'reason': 'fork_boundary_unverified'}
        assert conn.execute("SELECT COUNT(*) FROM em_history.blocks WHERE native_session_id='legacy-fork'").fetchone()[0] == 0
