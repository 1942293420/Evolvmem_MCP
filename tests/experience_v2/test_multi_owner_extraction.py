"""Tests for multi-owner automatic experience extraction, backfill, and review digest."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sys
import types
from types import SimpleNamespace

if sys.platform == 'win32' and 'fcntl' not in sys.modules:
    _fake_fcntl = types.ModuleType('fcntl')
    _fake_fcntl.LOCK_SH = 1
    _fake_fcntl.LOCK_EX = 2
    _fake_fcntl.LOCK_NB = 4
    _fake_fcntl.LOCK_UN = 8
    _fake_fcntl.flock = lambda *a, **kw: None
    sys.modules['fcntl'] = _fake_fcntl

from evolvmem.experience_v2.pipeline.history_reader import open_history_reader
from evolvmem.experience_v2.pipeline.multi_owner import OwnerHistoryTarget, discover_enabled_owners
from evolvmem.experience_v2.pipeline.pg_history_reader import PgHistoryReader
from evolvmem.history_pg.config import PgHistoryConfig


class _FakeControlStore:
    def __init__(self, expected_owner: str, users: list[dict]) -> None:
        self._expected_owner = expected_owner
        self._users = users

    def try_resolve_owner_id(self, expected_owner_id: str | None = None) -> str | None:
        return expected_owner_id or self._expected_owner

    def list_users(self, expected_owner_id: str) -> list[dict]:
        assert expected_owner_id == self._expected_owner
        return list(self._users)


class _DummyPgConn:
    def __init__(self) -> None:
        self.autocommit = False
        self.commits = 0
        self.rollbacks = 0

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def _write_enabled_policy(tmp_path: Path, monkeypatch) -> Path:
    pol = tmp_path / 'policy.json'
    pol.write_text(
        json.dumps({
            'console_enabled': True,
            'legacy_web_enabled': False,
            'ai_processing_enabled': True,
            'experience_v2_enabled': True,
            'experience_pipeline_enabled': True,
            'experience_backfill_enabled': True,
            'history_pg_enabled': True,
        }),
        encoding='utf-8',
    )
    monkeypatch.setenv('EVOLVMEM_PRODUCT_POLICY_FILE', str(pol))
    return pol


def test_discover_enabled_owners_filters_sorts_and_falls_back(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv('EVOLVMEM_CONSOLE_OWNER_ID', 'jiangli')
    cfg = PgHistoryConfig(
        user_history_dbs={
            'jiangli': 'evolvmem_history_migration',
            'bob': 'evolvmem_history_bob_static',
            'public': 'evolvmem_shared_public',
        },
    )
    store = _FakeControlStore('jiangli', [
        {'id': 'bob', 'enabled': True, 'history_environ': json.dumps({'EVOLVMEM_HISTORY_PG_DB': 'evolvmem_history_bob_ctrl'}), 'open_id': 'ou_bob'},
        {'id': 'alice', 'enabled': True, 'history_environ': {'EVOLVMEM_HISTORY_PG_DB': 'evolvmem_history_alice'}, 'open_id': 'ou_alice'},
        {'id': 'disabled_user', 'enabled': False, 'history_environ': {'EVOLVMEM_HISTORY_PG_DB': 'evolvmem_history_disabled'}, 'open_id': 'ou_dis'},
        {'id': 'public', 'enabled': True, 'history_environ': {'EVOLVMEM_HISTORY_PG_DB': 'evolvmem_shared_public'}},
        {'id': 'no_db', 'enabled': True, 'history_environ': '{}', 'data_dir': ''},
        {'id': 'jiangli', 'enabled': True, 'history_environ': {}, 'open_id': 'ou_jiangli'},
    ])

    targets = discover_enabled_owners(None, pg_config=cfg, control_store=store, default_data_dir=tmp_path)
    assert [t.owner_id for t in targets] == ['jiangli', 'alice', 'bob']
    assert targets[0].pg_dbname == 'evolvmem_history_migration'
    assert targets[1].pg_dbname == 'evolvmem_history_alice'
    assert targets[1].open_id == 'ou_alice'
    assert targets[2].pg_dbname == 'evolvmem_history_bob_ctrl'

    explicit = discover_enabled_owners(None, explicit_owner_id='alice', pg_config=cfg, control_store=store, default_data_dir=tmp_path)
    assert explicit == [OwnerHistoryTarget(owner_id='alice', pg_dbname='evolvmem_history_alice', data_dir=tmp_path, open_id='ou_alice')]

    # Without control store -> falls back to PgHistoryConfig.user_history_dbs (excluding public)
    monkeypatch.delenv('EVOLVMEM_CONSOLE_PG_CONFIG', raising=False)
    fallback_targets = discover_enabled_owners(None, pg_config=cfg, control_store=None, default_data_dir=tmp_path)
    assert [(t.owner_id, t.pg_dbname) for t in fallback_targets] == [
        ('jiangli', 'evolvmem_history_migration'),
        ('bob', 'evolvmem_history_bob_static'),
    ]


def test_pg_history_reader_dynamic_owner_and_open_history_reader(tmp_path: Path) -> None:
    cfg = PgHistoryConfig(
        user_history_dbs={'jiangli': 'evolvmem_history_migration'},
    )
    dynamic_reader = PgHistoryReader(cfg, dbname='evolvmem_history_colleague', user_id='colleague', data_dir=tmp_path)
    assert dynamic_reader._history_owner == 'colleague'

    # Impersonation guard: static DB owned by jiangli must not claim colleague
    impersonated_reader = PgHistoryReader(cfg, dbname='evolvmem_history_migration', user_id='colleague', data_dir=tmp_path)
    assert impersonated_reader._history_owner == ''

    opened = open_history_reader(
        tmp_path,
        library='personal',
        pg_config=cfg,
        owner_id='alice',
        pg_dbname='evolvmem_history_alice',
    )
    assert isinstance(opened, PgHistoryReader)
    assert opened._dbname == 'evolvmem_history_alice'
    assert opened._history_owner == 'alice'


def test_live_worker_main_multi_owner_isolation(tmp_path: Path, monkeypatch, capsys) -> None:
    import evolvmem.experience_v2.pipeline.live_worker as lw

    _write_enabled_policy(tmp_path, monkeypatch)
    monkeypatch.setattr(lw, 'load_pg_experience_settings', lambda: SimpleNamespace(ticket_secret=b'sec'))

    @contextmanager
    def _fake_conn(*args, **kwargs):
        yield _DummyPgConn()

    monkeypatch.setattr(lw, 'open_experience_conn', _fake_conn)
    monkeypatch.setattr(
        lw,
        'discover_enabled_owners',
        lambda *a, **kw: [
            OwnerHistoryTarget(owner_id='jiangli', pg_dbname='db_jiangli', data_dir=tmp_path),
            OwnerHistoryTarget(owner_id='colleague', pg_dbname='db_colleague', data_dir=tmp_path),
        ],
    )
    monkeypatch.setattr(lw, '_effective_scan_since', lambda conn, owner, since_dt, full_rescan=False: (since_dt, 'full'))
    monkeypatch.setattr(lw.personal_habits, 'scan_recent', lambda conn, owner, reader, since_iso, limit: {'scanned': 1, 'errors': 0})

    opened_args: list[tuple[str | None, str | None]] = []

    def _fake_open_reader(data_dir, *, candidate_db=None, library='personal', policy=None, owner_id=None, pg_dbname=None):
        opened_args.append((owner_id, pg_dbname))
        return SimpleNamespace(owner_id=owner_id, pg_dbname=pg_dbname)

    monkeypatch.setattr(lw, 'open_history_reader', _fake_open_reader)

    def _fake_tick(conn, *, history_reader, since, owner_id=None, **kwargs):
        assert history_reader.owner_id == owner_id
        if owner_id == 'jiangli':
            raise RuntimeError('db_jiangli_temporary_error')
        return {'status': 'completed', 'processed': 2, 'proposals': 1, 'llm_calls': 3, 'tokens_spent': 500}

    monkeypatch.setattr(lw, 'run_live_pipeline_tick', _fake_tick)

    rc = lw.main(['--since', '2026-11-14T10:00:00Z', '--data-dir', str(tmp_path)])
    assert rc == 0
    out_lines = [line for line in capsys.readouterr().out.strip().splitlines() if line.strip()]
    payload = json.loads(out_lines[-1])
    assert payload['mode'] == 'multi_owner'
    assert payload['owners_total'] == 2
    assert payload['owners_processed'] == 2
    assert payload['processed'] == 2
    assert payload['proposals'] == 1
    assert payload['results']['jiangli']['status'] == 'error'
    assert payload['results']['colleague']['status'] == 'completed'
    assert ('jiangli', 'db_jiangli') in opened_args
    assert ('colleague', 'db_colleague') in opened_args


def test_backfill_worker_main_multi_owner_and_flags(tmp_path: Path, monkeypatch, capsys) -> None:
    import evolvmem.experience_v2.backfill.worker as bw

    _write_enabled_policy(tmp_path, monkeypatch)
    monkeypatch.setattr(bw, 'load_pg_experience_settings', lambda: SimpleNamespace(ticket_secret=b'sec'))

    @contextmanager
    def _fake_conn(*args, **kwargs):
        yield _DummyPgConn()

    monkeypatch.setattr(bw, 'open_experience_conn', _fake_conn)
    monkeypatch.setattr(bw.BackfillQueue, 'check_run_gate', staticmethod(lambda **kw: {'allowed': True, 'status': 'ok'}))

    def _fake_discover(conn, *, explicit_owner_id=None, **kwargs):
        all_targets = [
            OwnerHistoryTarget(owner_id='jiangli', pg_dbname='db_jiangli', data_dir=tmp_path),
            OwnerHistoryTarget(owner_id='colleague', pg_dbname='db_colleague', data_dir=tmp_path),
        ]
        if explicit_owner_id:
            return [t for t in all_targets if t.owner_id == explicit_owner_id]
        return all_targets

    monkeypatch.setattr(bw, 'discover_enabled_owners', _fake_discover)

    seen_calls: list[tuple[str, str | None, bool]] = []

    def _fake_open_reader(data_dir, *, candidate_db=None, policy=None, owner_id=None, pg_dbname=None):
        return SimpleNamespace(owner_id=owner_id, pg_dbname=pg_dbname)

    monkeypatch.setattr(bw, 'open_history_reader', _fake_open_reader)

    def _fake_backfill_tick(conn, *, history_reader, before, owner_id=None, enforce_night_window=True, **kwargs):
        seen_calls.append((owner_id, history_reader.pg_dbname, enforce_night_window))
        return {'status': 'completed', 'processed': 1, 'proposals': 1, 'llm_calls': 2, 'tokens_spent': 200}

    monkeypatch.setattr(bw, 'run_backfill_worker_tick', _fake_backfill_tick)

    # 1. Multi-owner run
    rc = bw.main(['--before', '2026-12-01T00:00:00Z', '--no-night-window', '--data-dir', str(tmp_path)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload['mode'] == 'multi_owner'
    assert payload['owners_total'] == 2
    assert payload['processed'] == 2
    assert seen_calls == [
        ('jiangli', 'db_jiangli', False),
        ('colleague', 'db_colleague', False),
    ]

    # 2. Explicit --owner-id run returns single-owner compatible payload
    seen_calls.clear()
    rc2 = bw.main(['--before', '2026-12-01T00:00:00Z', '--owner-id', 'colleague', '--no-night-window', '--data-dir', str(tmp_path)])
    assert rc2 == 0
    payload2 = json.loads(capsys.readouterr().out.strip())
    assert 'mode' not in payload2
    assert payload2['status'] == 'completed'
    assert seen_calls == [('colleague', 'db_colleague', False)]


def test_review_digest_main_multi_owner_dispatch(monkeypatch, capsys) -> None:
    import evolvmem.experience_v2.review_digest as rd

    monkeypatch.setenv('EVOLVMEM_CONSOLE_OWNER_ID', 'jiangli')
    monkeypatch.setattr(rd, 'load_pg_experience_settings', lambda: SimpleNamespace(ticket_secret=b'sec'))

    @contextmanager
    def _fake_conn(*args, **kwargs):
        yield _DummyPgConn()

    monkeypatch.setattr(rd, 'open_experience_conn', _fake_conn)
    monkeypatch.setattr(
        rd,
        'discover_enabled_owners',
        lambda *a, **kw: [
            OwnerHistoryTarget(owner_id='jiangli', open_id=None),
            OwnerHistoryTarget(owner_id='alice', open_id='ou_alice'),
            OwnerHistoryTarget(owner_id='bob_no_oid', open_id=None),
            OwnerHistoryTarget(owner_id='carol_empty', open_id='ou_carol'),
        ],
    )

    def _fake_collect(conn, owner_id: str) -> dict:
        if owner_id == 'carol_empty':
            return {'total': 0, 'new_24h': 0, 'by_category': {}, 'items': []}
        return {
            'total': 1,
            'new_24h': 1,
            'by_category': {'业务经验': 1},
            'items': [{'uid': f'u-{owner_id}', 'category': '业务经验', 'problem': f'{owner_id}待审', 'confidence': 0.85, 'hold_reason': 'low_confidence'}],
        }

    monkeypatch.setattr(rd, 'collect', _fake_collect)
    monkeypatch.setattr(rd, '_resolve_dm_target', lambda: ('ou_jiangli_default', 'app_id', 'app_secret'))

    sent_dms: list[tuple[str, str]] = []
    monkeypatch.setattr(rd, '_send_feishu_dm', lambda open_id, text, **kw: sent_dms.append((open_id, text)))

    rc = rd.main([])
    assert rc == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out['mode'] == 'multi_owner'
    assert out['owners_total'] == 4
    assert out['sent_count'] == 2
    assert [oid for oid, _ in sent_dms] == ['ou_jiangli_default', 'ou_alice']
    by_owner = {r['owner_id']: r for r in out['results']}
    assert by_owner['jiangli']['sent'] is True
    assert by_owner['alice']['sent'] is True
    assert by_owner['bob_no_oid'] == {'owner_id': 'bob_no_oid', 'sent': False, 'reason': 'missing_open_id', 'total': 1}
    assert by_owner['carol_empty'] == {'owner_id': 'carol_empty', 'sent': False, 'reason': 'empty', 'total': 0}


def test_deploy_runtime_bundle_injects_console_pg_config_for_workers(tmp_path: Path, monkeypatch) -> None:
    import scripts.deploy_runtime_bundle as drb

    fake_home = tmp_path / 'home'
    ctrl_cfg = fake_home / '.config' / 'evolvmem-pg' / 'control.json'
    ctrl_cfg.parent.mkdir(parents=True, exist_ok=True)
    ctrl_cfg.write_text('{"host":"127.0.0.1"}', encoding='utf-8')
    monkeypatch.setattr(drb.Path, 'home', staticmethod(lambda: fake_home))

    bundle_dir = tmp_path / 'bundle'
    bundle_dir.mkdir(parents=True, exist_ok=True)
    (bundle_dir / 'runtime-SHA256SUMS').write_text('', encoding='utf-8')

    sd_dir = tmp_path / 'systemd-user'
    res = drb.activate_bundle(
        bundle_dir,
        systemd_user_dir=sd_dir,
        services=('evolvmem-experience-pipeline', 'evolvmem-experience-backfill'),
        update_crontab=False,
        reload_systemd=False,
        restart_services=False,
    )
    assert res['updated_services'] == ['evolvmem-experience-pipeline', 'evolvmem-experience-backfill']
    for svc in ('evolvmem-experience-pipeline', 'evolvmem-experience-backfill'):
        conf_text = (sd_dir / f'{svc}.service.d' / '99-evolvmem-runtime.conf').read_text(encoding='utf-8')
        assert f'Environment=EVOLVMEM_CONSOLE_PG_CONFIG={ctrl_cfg}' in conf_text

