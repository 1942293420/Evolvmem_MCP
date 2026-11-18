"""Idempotent materialization of uploaded CAS archives into em_history browse tables."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from evolvmem.archive_storage import ArchiveStorage, MAGIC as ARCHIVE_MAGIC
from evolvmem.config import Config
from evolvmem.codex_transcript import parse_transcript_events
from evolvmem.history_pg.codex_history import CodexThreadHistory
from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool
from evolvmem.history_pg.history_images import MAX_IMAGES, codex_image_descriptors
from evolvmem.history_pg.session_titles import history_session_title
from evolvmem.transcript_formats import CODEX_FORMAT, adapter_name, parse_transcript, source_format, workspace_details

_SKIP_PREFIXES = ('# AGENTS.md instructions', '<environment_context>', '<permissions instructions>', '<collaboration_mode>')
_GENERIC_DIRS = frozenset({'', 'chatgpt', 'documents', 'desktop', 'asus', 'users', 'temp', 'tmp', 'system32'})
_NEW_CHAT_RE = re.compile(r'/Codex/\d{4}-\d{2}-\d{2}/new-chat(?:/|$)', re.I)


def _parse_iso_dt(value: str) -> datetime | None:
    text = (value or '').strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _is_preamble(role: str, content: str) -> bool:
    return role == 'user' and any(content.lstrip().startswith(p) for p in _SKIP_PREFIXES)


def _codex_timed_messages(rows: Iterable[tuple[int, dict]]) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    prev: tuple[str, str, str] | None = None
    for source_line, row in rows:
        pl = row.get('payload')
        if not isinstance(pl, dict) or pl.get('channel') in ('analysis', 'summary'):
            continue
        role, content, rtype, kind = '', '', row.get('type'), pl.get('type')
        images = []
        if rtype == 'response_item' and kind == 'message' and pl.get('role') in ('user', 'assistant'):
            role = str(pl['role'])
            parts = pl.get('content', [])
            if role == 'user':
                images = codex_image_descriptors(parts, source_line=source_line)
            if isinstance(parts, str):
                content = parts
            elif isinstance(parts, list):
                content = '\n'.join(
                    p['text'] for p in parts
                    if isinstance(p, dict) and isinstance(p.get('text'), str) and p.get('type') in ('input_text', 'output_text', 'text')
                )
        elif rtype == 'event_msg' and kind in ('user_message', 'agent_message'):
            role = 'user' if kind == 'user_message' else 'assistant'
            content = str(pl.get('message') or '')
            if role == 'user' and isinstance(pl.get('images'), list):
                parts = [{'type': 'text', 'text': content}]
                parts.extend({'type': 'input_image', 'image_url': value} for value in pl['images'][:MAX_IMAGES])
                images = codex_image_descriptors(parts, source_line=source_line)
        if not role or (not content.strip() and not images) or _is_preamble(role, content):
            continue
        marker = (role, content)
        at = str(row.get('timestamp') or pl.get('timestamp') or '')
        if prev is not None and prev[:2] == marker and prev[2] != rtype:
            if images and (rtype == 'response_item' or not msgs[-1].get('attachments')):
                msgs[-1]['attachments'] = images
                msgs[-1]['recorded_at'] = at
            prev = None
            continue
        prev = (*marker, str(rtype or ''))
        message = {'role': role, 'content': content, 'recorded_at': at}
        if images:
            message['attachments'] = images
        msgs.append(message)
    return msgs


def _extract_timed_messages(
    raw: bytes, session_id: str, fmt: str, cutoff_ts: str = '',
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cutoff_dt = _parse_iso_dt(cutoff_ts)
    if source_format(fmt) == CODEX_FORMAT:
        _, events = parse_transcript_events(raw, session_id, max_line_bytes=len(raw))
        history = CodexThreadHistory(session_id)
        msgs = _codex_timed_messages((n, row) for n, row in events if history.observe(row))
        det = history.metadata()
        det.update(cwd=det['workspace_path'], started_at=history.started_at, skipped_subagent=det['thread_kind'] == 'subagent')
        if det['skipped_subagent'] or det['reason'] == 'session_mismatch':
            return [], det
    else:
        rows, dialogue = parse_transcript(raw, session_id, fmt)
        det = workspace_details(rows, fmt)
        if det.get('subagent') or det.get('native_subagent') or det.get('attribution_reason') == 'subagent_session':
            return [], {**det, 'skipped_subagent': True}
        msgs = [
            {'role': str(m['role']), 'content': str(m['content']), 'recorded_at': str(m.get('recorded_at') or m.get('timestamp') or '')}
            for m in dialogue
            if m.get('role') in ('user', 'assistant') and str(m.get('content') or '').strip()
            and not _is_preamble(str(m.get('role')), str(m.get('content')))
        ]
    if cutoff_dt is None:
        return msgs, det
    return [m for m in msgs if (dt := _parse_iso_dt(m['recorded_at'])) is None or dt > cutoff_dt], det


def _resolve_history_project(
    conn, *, device_id: str, upload_proj: str, declared_proj: str, cwd: str,
) -> str:
    candidate = upload_proj.strip() or declared_proj.strip()
    if not candidate and cwd.strip():
        ws_fp = hashlib.sha256(f'{device_id}::{cwd}'.encode('utf-8')).hexdigest()[:32]
        row = conn.execute(
            "SELECT project FROM em_runtime.context_project_workspace_bindings WHERE workspace_fingerprint = %s AND state = 'active' "
            'ORDER BY is_default DESC, updated_at DESC LIMIT 1',
            (ws_fp,),
        ).fetchone()
        if row and str(row[0] or '').strip():
            candidate = str(row[0]).strip()
    if not candidate:
        norm = cwd.replace('\\', '/').rstrip('/')
        tail = 'codex' if _NEW_CHAT_RE.search(norm + '/') else (Path(norm).name.strip() if norm else '')
        candidate = 'codex' if tail.lower() in _GENERIC_DIRS else tail
    row = conn.execute('SELECT project FROM em_runtime.context_project_aliases WHERE lower(alias) = lower(%s) LIMIT 1', (candidate,)).fetchone()
    if row and str(row[0] or '').strip():
        candidate = str(row[0]).strip()
    else:
        row = conn.execute('SELECT project FROM em_history.projects WHERE lower(project) = lower(%s) LIMIT 1', (candidate,)).fetchone()
        if row and str(row[0] or '').strip():
            candidate = str(row[0]).strip()
    cleaned = candidate.replace('..', '-').replace('/', '-').replace('\\', '-').replace('\x00', '').strip()
    return cleaned[:128].strip() or 'codex'


def _refresh_project_stats(conn, proj: str, now_iso: str) -> None:
    agg = conn.execute(
        'SELECT COUNT(*)::int, COALESCE(SUM(b.message_count), 0)::int, COALESCE(SUM(b.turn_count), 0)::int, '
        "COALESCE(MIN(NULLIF(b.observed_first_at, '')), ''), COALESCE(MAX(NULLIF(b.observed_last_at, '')), '') "
        'FROM em_history.block_projects bp JOIN em_history.blocks b ON b.block_id = bp.block_id WHERE bp.project = %s',
        (proj,),
    ).fetchone()
    bcnt, mcnt, tcnt, first_at, last_at = (
        int(agg[0] or 0), int(agg[1] or 0), int(agg[2] or 0), str(agg[3] or ''), str(agg[4] or ''),
    ) if agg else (0, 0, 0, '', '')
    conn.execute(
        "INSERT INTO em_history.projects (project, display_name, status, revision, created_at, updated_at, block_count, message_count, turn_count, first_at, last_at) "
        "VALUES (%s, %s, 'active', 1, %s, %s, %s, %s, %s, %s, %s) "
        'ON CONFLICT (project) DO UPDATE SET '
        "status = CASE WHEN em_history.projects.status = 'archived' THEN 'active' ELSE em_history.projects.status END, "
        'revision = em_history.projects.revision + 1, updated_at = EXCLUDED.updated_at, '
        'block_count = EXCLUDED.block_count, message_count = EXCLUDED.message_count, turn_count = EXCLUDED.turn_count, '
        "first_at = CASE WHEN em_history.projects.first_at = '' OR (EXCLUDED.first_at != '' AND EXCLUDED.first_at < em_history.projects.first_at) THEN EXCLUDED.first_at ELSE em_history.projects.first_at END, "
        "last_at = CASE WHEN EXCLUDED.last_at > em_history.projects.last_at THEN EXCLUDED.last_at ELSE em_history.projects.last_at END",
        (proj, proj, now_iso, now_iso, bcnt, mcnt, tcnt, first_at, last_at),
    )


def _resolve_data_dir(data_dir: Path | None) -> Path:
    base = data_dir or Path(os.environ.get('EVOLVMEM_DATA_DIR') or '~/.claude/evolvmem')
    return base.expanduser().resolve()


def _read_transcript_bytes(payload_path: str, expected_sha256: str, data_dir: Path | None = None) -> tuple[bytes | None, str]:
    """Resolve plain CAS or encrypted ArchiveStorage .bin payload and verify sha256."""
    p = Path(payload_path)
    dd = _resolve_data_dir(data_dir)
    if not p.is_file() and not p.is_absolute():
        cand = (dd / p).resolve()
        if cand.is_relative_to(dd) and cand.is_file():
            p = cand
    if not p.is_file():
        return None, 'missing_cas_payload'
    raw_disk = p.read_bytes()
    if raw_disk.startswith(ARCHIVE_MAGIC):
        key_dir = dd if (dd / 'archive.key').is_file() else next((a for a in p.parents if (a / 'archive.key').is_file()), None)
        if key_dir is None:
            return None, 'missing_archive_key'
        key = (key_dir / 'archive.key').read_bytes()
        if len(key) != 32:
            return None, 'invalid_archive_key'
        try:
            unpacked = ArchiveStorage(Config(data_dir=key_dir, apply_environment=False), key).unpack(raw_disk)
        except Exception:
            return None, 'corrupt_archive'
        stripped = unpacked.lstrip()
        if stripped.startswith('{') and '\n' not in unpacked.strip():
            try:
                env = json.loads(unpacked)
            except ValueError:
                env = None
            if isinstance(env, dict) and isinstance(env.get('transcript'), str) and env['transcript'].strip():
                raw = env['transcript'].encode('utf-8')
            else:
                raw = unpacked.encode('utf-8')
        else:
            raw = unpacked.encode('utf-8')
    else:
        raw = raw_disk
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        return None, 'cas_sha256_mismatch'
    return raw, ''


def sync_session_archive_conn(
    conn, *, device_id: str, session_id: str, sha256: str, archive_id: int, payload_path: str,
    source_format_str: str, project: str = '', declared_project: str = '', attribution_reason: str = '',
    archive_created_at: str = '', data_dir: Path | None = None,
) -> dict[str, Any]:
    """Upsert one CAS session archive into em_history browse tables idempotently."""
    if attribution_reason == 'subagent_session':
        return {'synced': False, 'reason': 'subagent_session'}
    raw, err_reason = _read_transcript_bytes(payload_path, sha256, data_dir=data_dir)
    if raw is None:
        return {'synced': False, 'reason': err_reason}

    cut_row = conn.execute(
        "SELECT COALESCE(MAX(observed_last_at), '') FROM em_history.blocks WHERE native_session_id = %s "
        "AND native_device_id = %s AND adapter = %s AND block_id NOT LIKE 'live-%%'",
        (session_id, device_id, adapter_name(source_format_str or CODEX_FORMAT)),
    ).fetchone()
    msgs, det = _extract_timed_messages(raw, session_id, source_format_str or CODEX_FORMAT, str(cut_row[0] or '') if cut_row else '')
    if det.get('skipped_subagent'):
        return {'synced': False, 'reason': 'subagent_session'}
    if det.get('reason') == 'session_mismatch':
        return {'synced': False, 'reason': 'session_mismatch'}
    if det.get('unverified_inline_tail'):
        return {'synced': False, 'reason': 'fork_boundary_unverified'}
    # A newer upload may finish while this snapshot is being parsed. Pin the
    # current head until its title, messages and image provenance are written.
    head = conn.execute(
        'SELECT sha256 FROM em_runtime.lan_session_heads WHERE device_id=%s AND session_id=%s FOR SHARE',
        (device_id, session_id),
    ).fetchone()
    if head and head[0] != sha256:
        return {'synced': False, 'reason': 'superseded_head'}
    # A migrated block can already contain the entire archive. Only a genuinely
    # empty user fork needs an empty live block.
    empty_fork = not msgs and det.get('thread_kind') == 'fork' and not (cut_row and cut_row[0])
    if not msgs and not empty_fork:
        conn.execute(
            'INSERT INTO em_history.candidate_meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value',
            (f'live_sync_covered:{session_id}', sha256),
        )
        return {'synced': False, 'reason': 'no_visible_messages'}

    proj = _resolve_history_project(conn, device_id=device_id, upload_proj=project, declared_proj=declared_project, cwd=str(det.get('cwd') or ''))
    block_id = f'live-{session_id}'
    user_msgs = [m for m in msgs if m['role'] == 'user']
    title = (history_session_title(msgs) if source_format(source_format_str or CODEX_FORMAT) == CODEX_FORMAT
             else ' '.join((user_msgs[0]['content'] if user_msgs else msgs[0]['content']).split())[:120] or f'Session {session_id[:8]}')
    if empty_fork:
        title = '新分支（尚无新消息）'
    ts_list = [m['recorded_at'] for m in msgs if m['recorded_at']]
    now_iso = datetime.now(timezone.utc).isoformat()
    fallback_ts = (det.get('started_at') if empty_fork else '') or archive_created_at or now_iso
    first_at, last_at = (min(ts_list), max(ts_list)) if ts_list else (fallback_ts, fallback_ts)
    msg_cnt, turn_cnt, adap = len(msgs), 0 if empty_fork else max(1, len(user_msgs)), adapter_name(source_format_str or CODEX_FORMAT)

    attachments = [image for msg in msgs for image in msg.get('attachments', ())]
    recovered = sum(image.get('status') == 'recovered' for image in attachments)
    missing = sum(image.get('status') == 'missing' for image in attachments)
    conn.execute(
        'INSERT INTO em_history.blocks (block_id, adapter, kind, family_key, native_session_id, native_device_id, native_id_evidence, '
        'title, message_count, turn_count, attachment_recovered, attachment_missing, observed_first_at, observed_last_at, ended_at, coverage_state, source_archive_ids, projects, block_sha256, device_id) '
        "VALUES (%s, %s, 'live_session', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'complete', %s, %s, %s, %s) "
        'ON CONFLICT (block_id) DO UPDATE SET adapter = EXCLUDED.adapter, title = EXCLUDED.title, message_count = EXCLUDED.message_count, '
        'attachment_recovered = EXCLUDED.attachment_recovered, attachment_missing = EXCLUDED.attachment_missing, '
        'turn_count = EXCLUDED.turn_count, observed_first_at = EXCLUDED.observed_first_at, observed_last_at = EXCLUDED.observed_last_at, '
        'ended_at = EXCLUDED.ended_at, source_archive_ids = EXCLUDED.source_archive_ids, projects = EXCLUDED.projects, '
        'block_sha256 = EXCLUDED.block_sha256, device_id = EXCLUDED.device_id',
        (block_id, adap, session_id, session_id, device_id, title[:80], title, msg_cnt, turn_cnt, recovered, missing, first_at, last_at, last_at,
         json.dumps([int(archive_id)]), json.dumps([proj], ensure_ascii=False), sha256, device_id),
    )
    old_projs = [str(r[0]) for r in conn.execute('SELECT project FROM em_history.block_projects WHERE block_id = %s AND project != %s', (block_id, proj)).fetchall()]
    if old_projs:
        conn.execute('DELETE FROM em_history.block_projects WHERE block_id = %s AND project != %s', (block_id, proj))
    conn.execute("INSERT INTO em_history.block_projects (block_id, project, evidence) VALUES (%s, %s, 'live_sync') ON CONFLICT (block_id, project) DO NOTHING", (block_id, proj))
    conn.execute('DELETE FROM em_history.messages WHERE block_id = %s AND ordinal > %s', (block_id, msg_cnt))
    msg_params = [
        (block_id, i, m['role'], m['content'], m['recorded_at'] or fallback_ts, int(archive_id), i - 1,
         json.dumps(m.get('attachments') or [], ensure_ascii=False))
        for i, m in enumerate(msgs, 1)
    ]
    with conn.cursor() as cur:
        cur.executemany(
            'INSERT INTO em_history.messages (block_id, ordinal, role, content, recorded_at, archive_id, message_index, attachments) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) '
            'ON CONFLICT (block_id, ordinal) DO UPDATE SET role = EXCLUDED.role, content = EXCLUDED.content, recorded_at = EXCLUDED.recorded_at, '
            'archive_id = EXCLUDED.archive_id, message_index = EXCLUDED.message_index, attachments = EXCLUDED.attachments '
            'WHERE (em_history.messages.role, em_history.messages.content, em_history.messages.recorded_at, em_history.messages.attachments) '
            'IS DISTINCT FROM (EXCLUDED.role, EXCLUDED.content, EXCLUDED.recorded_at, EXCLUDED.attachments)',
            msg_params,
        )
    conn.execute(
        'INSERT INTO em_history.sources (archive_id, family_id, block_id, adapter, kind, external_session_id, native_session_id, '
        'native_device_id, selection_status, state, status, logical_bytes, manifest_bytes, manifest_sha256_verified, content_sha256_verified, native_hash_verified, messages) '
        "VALUES (%s, %s, %s, %s, 'live_session', %s, %s, %s, 'selected', 'available', 'ok', %s, %s, 1, 1, 1, %s) "
        'ON CONFLICT (archive_id) DO UPDATE SET block_id = EXCLUDED.block_id, messages = EXCLUDED.messages, logical_bytes = EXCLUDED.logical_bytes',
        (int(archive_id), session_id, block_id, adap, session_id, session_id, device_id, len(raw), len(raw), msg_cnt),
    )
    for target_proj in [*old_projs, proj]:
        _refresh_project_stats(conn, target_proj, now_iso)
    return {'synced': True, 'block_id': block_id, 'project': proj, 'messages': msg_cnt}


def sync_single_head(pool: PgHistoryPool, dbname: str, *, device_id: str, session_id: str, sha256: str) -> dict[str, Any]:
    """Sync one promoted upload into em_history inside its own writer transaction."""
    with pool.connection(dbname, role_kind='writer', statement_timeout_ms=20000) as conn:
        row = conn.execute(
            'SELECT u.archive_id, a.payload_path, u.source_format, u.project, u.declared_project, u.attribution_reason, a.created_at '
            'FROM em_runtime.lan_session_uploads u JOIN em_runtime.session_archives a ON a.id = u.archive_id '
            "WHERE u.device_id = %s AND u.session_id = %s AND u.sha256 = %s AND a.state = 'available'",
            (device_id, session_id, sha256),
        ).fetchone()
        if not row:
            return {'synced': False, 'reason': 'upload_or_archive_not_found'}
        with conn.transaction():
            return sync_session_archive_conn(
                conn, device_id=device_id, session_id=session_id, sha256=sha256,
                archive_id=int(row[0]), payload_path=str(row[1]), source_format_str=str(row[2] or CODEX_FORMAT),
                project=str(row[3] or ''), declared_project=str(row[4] or ''),
                attribution_reason=str(row[5] or ''), archive_created_at=str(row[6] or ''),
            )


def sync_pending_live_history(
    cfg: PgHistoryConfig, user_id: str = 'jiangli', *, limit: int = 300, pool: PgHistoryPool | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Backfill/reconcile pending uploaded session heads since 2026-11-07 into em_history."""
    pg_pool = pool or PgHistoryPool(cfg)
    dbname = cfg.resolve_user_history_db(user_id)
    synced, skipped, errors = 0, 0, []
    with pg_pool.connection(dbname, role_kind='writer', statement_timeout_ms=30000) as conn:
        rows = conn.execute(
            'SELECT h.device_id, h.session_id, h.sha256, u.archive_id, a.payload_path, '
            '       u.source_format, u.project, u.declared_project, u.attribution_reason, a.created_at '
            'FROM em_runtime.lan_session_heads h '
            'JOIN em_runtime.lan_session_uploads u ON u.device_id = h.device_id AND u.session_id = h.session_id AND u.sha256 = h.sha256 '
            'JOIN em_runtime.session_archives a ON a.id = u.archive_id '
            "LEFT JOIN em_history.blocks b ON b.block_id = ('live-' || h.session_id) "
            "LEFT JOIN em_history.candidate_meta cm ON cm.key = ('live_sync_covered:' || h.session_id) "
            "WHERE a.state = 'available' AND COALESCE(u.attribution_reason, '') != 'subagent_session' "
            "  AND (u.received_at >= EXTRACT(EPOCH FROM TIMESTAMPTZ '2026-11-07T00:00:00Z') "
            '       OR NOT EXISTS (SELECT 1 FROM em_history.blocks b0 WHERE b0.native_session_id = h.session_id)) '
            "  AND COALESCE(b.block_sha256, '') != h.sha256 AND COALESCE(cm.value, '') != h.sha256 "
            'ORDER BY u.received_at DESC LIMIT %s',
            (int(limit),),
        ).fetchall()
        for r in rows:
            try:
                with conn.transaction():
                    res = sync_session_archive_conn(
                        conn, device_id=str(r[0]), session_id=str(r[1]), sha256=str(r[2]),
                        archive_id=int(r[3]), payload_path=str(r[4]), source_format_str=str(r[5] or CODEX_FORMAT),
                        project=str(r[6] or ''), declared_project=str(r[7] or ''),
                        attribution_reason=str(r[8] or ''), archive_created_at=str(r[9] or ''), data_dir=data_dir,
                    )
                synced += 1 if res.get('synced') else 0
                skipped += 0 if res.get('synced') else 1
            except Exception as exc:
                errors.append(f'{r[1]}:{type(exc).__name__}')
    return {'synced': synced, 'skipped': skipped, 'errors': errors[:20]}
