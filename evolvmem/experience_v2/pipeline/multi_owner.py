"""Discover all enabled owners and their isolated personal history targets."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Callable

from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.history_pg.config import (
    DEFAULT_PG_HISTORY_CONFIG,
    ENV_PG_HISTORY_CONFIG,
    PgHistoryConfig,
    load_pg_history_config,
)


@dataclass(frozen=True)
class OwnerHistoryTarget:
    """Resolved personal history and notification target for a single owner."""

    owner_id: str
    pg_dbname: str | None = None
    data_dir: Path | None = None
    open_id: str | None = None


def _parse_history_env(raw: Any) -> dict[str, str]:
    """Safely parse history_environ from JSON string or dict into string pairs."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except ValueError:
            return {}
        raw = parsed
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in raw.items()
        if k is not None and v is not None and str(v).strip()
    }


def load_control_store(config_path: str | Path | None = None) -> PgConsoleStore | None:
    """Load PgConsoleStore when config_path or EVOLVMEM_CONSOLE_PG_CONFIG points to a valid file."""
    raw = config_path if config_path is not None else os.environ.get('EVOLVMEM_CONSOLE_PG_CONFIG')
    text = str(raw or '').strip()
    if not text:
        return None
    path = Path(text).expanduser()
    if not path.is_file():
        return None
    try:
        return PgConsoleStore(PgControlConfig.from_file(path))
    except Exception:
        return None


def _load_pg_history_config_safe() -> PgHistoryConfig | None:
    env_path = (os.environ.get(ENV_PG_HISTORY_CONFIG) or '').strip()
    path = Path(env_path).expanduser() if env_path else DEFAULT_PG_HISTORY_CONFIG.expanduser()
    if not path.is_file():
        return None
    try:
        return load_pg_history_config(path)
    except Exception:
        return None


def _fallback_resolve_owner(conn, explicit_owner_id: str | None = None) -> str:
    for candidate in (explicit_owner_id, os.environ.get('EVOLVMEM_EXPERIENCE_OWNER_ID')):
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    for sql in (
        'SELECT owner_id FROM experience_notes WHERE deleted_at IS NULL GROUP BY owner_id ORDER BY COUNT(*) DESC LIMIT 1',
        'SELECT owner_id FROM experience_notes GROUP BY owner_id ORDER BY COUNT(*) DESC LIMIT 1',
    ):
        row = conn.execute(sql).fetchone()
        if row and row[0]:
            return str(row[0])
    raise RuntimeError('experience_owner_id_unresolved')


def _target_from_user_row(
    row: dict[str, Any],
    *,
    pg_config: PgHistoryConfig | None,
) -> OwnerHistoryTarget:
    uid = str(row.get('id') or row.get('user_id') or '').strip()
    env = _parse_history_env(row.get('history_environ'))
    db = (env.get('EVOLVMEM_HISTORY_PG_DB') or '').strip()
    if not db and pg_config is not None:
        db = str(pg_config.user_history_dbs.get(uid) or '').strip()
    dd_raw = str(row.get('data_dir') or '').strip()
    dd = Path(dd_raw).expanduser() if dd_raw else None
    oid = str(row.get('open_id') or '').strip() or None
    return OwnerHistoryTarget(
        owner_id=uid,
        pg_dbname=db or None,
        data_dir=dd,
        open_id=oid,
    )


def discover_enabled_owners(
    conn,
    *,
    explicit_owner_id: str | None = None,
    pg_config: PgHistoryConfig | None = None,
    control_store: PgConsoleStore | None = None,
    default_data_dir: Path | None = None,
    fallback_owner_resolver: Callable[[Any, str | None], str] | None = None,
) -> list[OwnerHistoryTarget]:
    """Discover enabled personal history targets in priority order (primary owner first)."""
    primary_owner = (os.environ.get('EVOLVMEM_CONSOLE_OWNER_ID') or '').strip()
    store = control_store if control_store is not None else load_control_store()
    cfg = pg_config if pg_config is not None else _load_pg_history_config_safe()

    users: list[dict[str, Any]] = []
    if store is not None:
        try:
            expected = store.try_resolve_owner_id(primary_owner or None)
            if expected:
                users = list(store.list_users(expected) or [])
        except Exception:
            users = []

    explicit = (explicit_owner_id or '').strip()
    if explicit:
        for row in users:
            uid = str(row.get('id') or row.get('user_id') or '').strip()
            if uid == explicit:
                target = _target_from_user_row(row, pg_config=cfg)
                if target.data_dir is None and default_data_dir is not None:
                    return [OwnerHistoryTarget(
                        owner_id=target.owner_id,
                        pg_dbname=target.pg_dbname,
                        data_dir=default_data_dir,
                        open_id=target.open_id,
                    )]
                return [target]
        db = str(cfg.user_history_dbs.get(explicit) or '').strip() if cfg is not None else ''
        return [OwnerHistoryTarget(
            owner_id=explicit,
            pg_dbname=db or None,
            data_dir=default_data_dir,
            open_id=None,
        )]

    if users:
        targets: list[OwnerHistoryTarget] = []
        for row in users:
            if not bool(row.get('enabled')):
                continue
            uid = str(row.get('id') or row.get('user_id') or '').strip()
            if not uid or uid == 'public':
                continue
            target = _target_from_user_row(row, pg_config=cfg)
            has_sqlite = target.data_dir is not None and (target.data_dir / 'memory.db').is_file()
            if not target.pg_dbname and not has_sqlite:
                continue
            targets.append(OwnerHistoryTarget(
                owner_id=target.owner_id,
                pg_dbname=target.pg_dbname,
                data_dir=target.data_dir if target.data_dir is not None else default_data_dir,
                open_id=target.open_id,
            ))
        if targets:
            targets.sort(key=lambda t: (0 if primary_owner and t.owner_id == primary_owner else 1, t.owner_id))
            return targets

    if cfg is not None and cfg.user_history_dbs:
        targets = []
        for raw_uid, raw_db in cfg.user_history_dbs.items():
            uid = str(raw_uid or '').strip()
            db = str(raw_db or '').strip()
            if not uid or uid == 'public' or not db:
                continue
            targets.append(OwnerHistoryTarget(
                owner_id=uid,
                pg_dbname=db,
                data_dir=default_data_dir,
                open_id=None,
            ))
        if targets:
            targets.sort(key=lambda t: (0 if primary_owner and t.owner_id == primary_owner else 1, t.owner_id))
            return targets

    resolver = fallback_owner_resolver or _fallback_resolve_owner
    owner = resolver(conn, primary_owner or None)
    return [OwnerHistoryTarget(
        owner_id=owner,
        pg_dbname=None,
        data_dir=default_data_dir,
        open_id=None,
    )]
