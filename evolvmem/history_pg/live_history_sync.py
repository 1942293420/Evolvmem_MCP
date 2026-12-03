"""Idempotent materialization of uploaded CAS archives into em_history browse tables."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
import hashlib
import json
import io
from pathlib import Path
import re
from typing import Any

from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, data_directory, open_native_archive
from evolvmem.history_pg.native_projection import METADATA, iter_records
from evolvmem.history_pg.codex_history import CodexThreadHistory
from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool
from evolvmem.history_pg.history_images import MAX_IMAGES, codex_image_descriptors
from evolvmem.history_pg.session_titles import (
    history_session_title,
    load_client_session_title,
    normalize_client_session_title,
    save_client_session_title,
)
from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, adapter_name, source_format, workspace_details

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


def _codex_timed_messages(
    rows: Iterable, archive_sha: str = '', archive_id: int | None = None,
) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    prev: tuple[str, str, str] | None = None
    for source_line, offset, size, row in rows:
        position = dict(source_line=source_line, source_offset=offset, source_bytes=size, source_sha=archive_sha)
        pl = row.get('payload')
        if not isinstance(pl, dict) or pl.get('channel') in ('analysis', 'summary'):
            continue
        role, content, rtype, kind = '', '', row.get('type'), pl.get('type')
        images = []
        if rtype == 'response_item' and kind == 'message' and pl.get('role') in ('user', 'assistant'):
            role = str(pl['role'])
            parts = pl.get('content', [])
            if role == 'user':
                images = codex_image_descriptors(parts, **position)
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
                images = codex_image_descriptors(parts, **position)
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
        if archive_id is not None:
            message['archive_id'] = int(archive_id)
        if images:
            message['attachments'] = images
        msgs.append(message)
    return msgs


def _extract_timed_messages(
    raw: bytes, session_id: str, fmt: str, cutoff_ts: str = '',
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with io.BytesIO(raw) as stream:
        return _extract_stream(stream, session_id, fmt, cutoff_ts)


def _extract_stream(
    stream, session_id, fmt, cutoff_ts='', archive_sha='',
    *, archive_id=None, max_ordinal_exclusive=None,
):
    cutoff_dt = _parse_iso_dt(cutoff_ts)
    if source_format(fmt) == CODEX_FORMAT:
        history = CodexThreadHistory(session_id)

        def _filtered_events():
            for item in iter_records(stream, require_complete=True):
                row = item[3]
                if max_ordinal_exclusive is not None and type(row.get('ordinal')) is int and row['ordinal'] >= max_ordinal_exclusive:
                    continue
                if history.observe(row):
                    yield item

        msgs = _codex_timed_messages(_filtered_events(), archive_sha, archive_id=archive_id)
        det = history.metadata()
        if det['native_session_id'] != session_id:
            det['reason'] = 'session_mismatch'
        det.update(cwd=det['workspace_path'], started_at=history.started_at, skipped_subagent=det['thread_kind'] == 'subagent')
        if det['skipped_subagent'] or det['reason'] == 'session_mismatch':
            return [], det
    elif source_format(fmt) == ANTIGRAVITY_FORMAT:
        from evolvmem.history_pg.native_projection import antigravity_messages
        header, dialogue = antigravity_messages(stream, session_id)
        det = workspace_details([header], fmt)
        if det.get('subagent') or det.get('native_subagent') or det.get('attribution_reason') == 'subagent_session':
            return [], {**det, 'skipped_subagent': True}
        msgs = [
            {'role': str(m['role']), 'content': str(m['content']), 'recorded_at': str(m.get('recorded_at') or '')}
            for m in dialogue
            if m.get('role') in ('user', 'assistant') and str(m.get('content') or '').strip()
            and not _is_preamble(str(m.get('role')), str(m.get('content')))
        ]
    else:
        from evolvmem.history_pg.native_projection import dsh_messages
        header, dialogue = dsh_messages(stream, session_id)
        det = workspace_details([header], fmt)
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
    from evolvmem.history_pg.project_attribution import (
        is_generic_workspace,
        load_attribution_state,
        resolve_alias,
    )
    from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key

    attr_state = load_attribution_state(conn)
    candidate = upload_proj.strip() or declared_proj.strip()
    if not candidate and cwd.strip():
        norm_ws = normalize_workspace_path(cwd)
        if norm_ws and not is_generic_workspace(norm_ws, attr_state):
            wk = workspace_key(norm_ws)
            ws_bind = (attr_state.get('workspace_bindings') or {}).get(wk)
            if ws_bind and str(ws_bind.get('project') or '').strip():
                candidate = resolve_alias(str(ws_bind['project']).strip(), attr_state)
        if not candidate:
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
        candidate = 'codex' if (tail.lower() in _GENERIC_DIRS or is_generic_workspace(cwd, attr_state)) else tail
    resolved = resolve_alias(candidate, attr_state)
    if resolved:
        candidate = resolved
    else:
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




def _resolve_paginated_prefix_pages(
    conn, *, device_id: str, session_id: str, head_archive_id: int,
    head_base_ord: int | None, head_base_byte_off: int | None,
    fmt: str, cutoff_ts: str, cas_root: Any, data_dir: Path | None, namespace: str,
) -> list[tuple[int, str, int, list[dict[str, Any]]]]:
    """Collect verified earlier pages of a paginated Codex thread in chronological order."""
    pages_rev: list[tuple[int, str, int, list[dict[str, Any]]]] = []
    cur_archive_id = int(head_archive_id)
    cur_base_ord = head_base_ord
    cur_base_byte_off = head_base_byte_off
    seen_aids: set[int] = {cur_archive_id}

    block_row = conn.execute(
        'SELECT b.source_archive_ids FROM em_history.blocks b WHERE b.block_id = %s',
        (f'live-{session_id}',),
    ).fetchone()
    known_ids: list[int] = []
    if block_row and block_row[0]:
        try:
            raw_ids = json.loads(str(block_row[0]))
            if isinstance(raw_ids, list):
                known_ids.extend(int(i) for i in raw_ids if str(i).isdigit())
        except (ValueError, TypeError):
            pass
    known_ids.extend(
        int(r[0]) for r in conn.execute(
            'SELECT archive_id FROM em_history.sources WHERE block_id = %s ORDER BY archive_id DESC',
            (f'live-{session_id}',),
        ).fetchall()
    )
    known_ids = sorted({i for i in known_ids if i > 0}, reverse=True)

    for _ in range(16):
        if cur_base_ord is None or cur_base_ord <= 0:
            break
        candidates: list[tuple[int, str, str, str, str, int | None, str]] = []
        seen_cand: set[int] = set()
        if known_ids:
            prior_known = [i for i in known_ids if i < cur_archive_id and i not in seen_aids]
            if prior_known:
                rows_k = conn.execute(
                    'SELECT a.id, a.payload_path, a.payload_sha256, s.manifest_sha256, s.content_sha256, s.logical_bytes, '
                    "COALESCE((SELECT u.sha256 FROM em_runtime.lan_session_uploads u WHERE u.archive_id = a.id ORDER BY u.received_at DESC LIMIT 1), s.content_sha256, a.payload_sha256, '') "
                    'FROM em_runtime.session_archives a '
                    'LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id = a.id '
                    "WHERE a.id = ANY(%s) AND a.state = 'available' AND a.id < %s "
                    'ORDER BY a.id DESC',
                    (prior_known, cur_archive_id),
                ).fetchall()
                for r in rows_k:
                    aid = int(r[0])
                    if aid not in seen_cand:
                        seen_cand.add(aid)
                        candidates.append((aid, str(r[1]), str(r[2]), str(r[3] or ''), str(r[4] or ''), r[5], str(r[6] or '')))
        rows_u = conn.execute(
            'SELECT a.id, a.payload_path, a.payload_sha256, s.manifest_sha256, s.content_sha256, s.logical_bytes, u.sha256 '
            'FROM em_runtime.lan_session_uploads u '
            'JOIN em_runtime.session_archives a ON a.id = u.archive_id '
            'LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id = a.id '
            "WHERE u.device_id = %s AND u.session_id = %s AND a.state = 'available' AND a.id < %s "
            'ORDER BY u.received_at DESC, a.id DESC',
            (device_id, session_id, cur_archive_id),
        ).fetchall()
        for r in rows_u:
            aid = int(r[0])
            if aid not in seen_aids and aid not in seen_cand:
                seen_cand.add(aid)
                candidates.append((aid, str(r[1]), str(r[2]), str(r[3] or ''), str(r[4] or ''), r[5], str(r[6] or '')))

        matched_ord_fallback = None
        selected = None
        for cand in candidates:
            cand_aid, cpath, c_psha, c_msha, c_csha, c_lbytes, c_usha = cand
            cand_sha = c_usha or c_csha or c_psha
            src = ArchiveSource(cand_aid, cpath, c_psha, c_msha, c_csha, c_lbytes)
            try:
                with open_native_archive(
                    src, namespace=namespace, cas_root=cas_root, data_dir=data_dir,
                    session_id=session_id, expected_native_sha=cand_sha,
                ) as native:
                    header = next(iter_records(native, METADATA, only_one=True), None)
                    if header is None:
                        continue
                    cand_history = CodexThreadHistory(session_id)
                    cand_history.observe(header[3])
                    if (cand_history.session_id != session_id
                            or cand_history.thread_kind == 'subagent'
                            or cand_history._mismatch):
                        continue
                    cand_start_ord = cand_history.continuation_base_ordinal if cand_history.continuation_base_ordinal is not None else 0
                    if cand_start_ord >= cur_base_ord:
                        continue
                    native.seek(0, 2)
                    cand_bytes = int(c_lbytes if c_lbytes is not None else native.tell())
                    native.seek(0)
                    if cur_base_byte_off is not None and cand_bytes < cur_base_byte_off:
                        if matched_ord_fallback is None:
                            matched_ord_fallback = (cand, cand_sha, cand_history)
                        continue
                    cand_msgs, _ = _extract_stream(
                        native, session_id, fmt, cutoff_ts, cand_sha,
                        archive_id=cand_aid, max_ordinal_exclusive=cur_base_ord,
                    )
                    selected = (cand_aid, cand_sha, cand_bytes, cand_msgs, cand_history)
                    break
            except (ArchiveReadError, OSError, ValueError):
                continue

        if selected is None and matched_ord_fallback is not None:
            cand, cand_sha, cand_history = matched_ord_fallback
            cand_aid, cpath, c_psha, c_msha, c_csha, c_lbytes, _ = cand
            src = ArchiveSource(cand_aid, cpath, c_psha, c_msha, c_csha, c_lbytes)
            try:
                with open_native_archive(
                    src, namespace=namespace, cas_root=cas_root, data_dir=data_dir,
                    session_id=session_id, expected_native_sha=cand_sha,
                ) as native:
                    native.seek(0, 2)
                    cand_bytes = int(c_lbytes if c_lbytes is not None else native.tell())
                    native.seek(0)
                    cand_msgs, _ = _extract_stream(
                        native, session_id, fmt, cutoff_ts, cand_sha,
                        archive_id=cand_aid, max_ordinal_exclusive=cur_base_ord,
                    )
                    selected = (cand_aid, cand_sha, cand_bytes, cand_msgs, cand_history)
            except (ArchiveReadError, OSError, ValueError):
                selected = None

        if selected is None:
            break
        sel_aid, sel_sha, sel_bytes, sel_msgs, sel_hist = selected
        pages_rev.append((sel_aid, sel_sha, sel_bytes, sel_msgs))
        seen_aids.add(sel_aid)
        cur_archive_id = sel_aid
        cur_base_ord = sel_hist.continuation_base_ordinal
        cur_base_byte_off = sel_hist.continuation_base_byte_offset

    pages_rev.reverse()
    return pages_rev


def sync_session_archive_conn(
    conn, *, device_id: str, session_id: str, sha256: str, archive_id: int, payload_path: str,
    source_format_str: str, project: str = '', declared_project: str = '', attribution_reason: str = '',
    archive_created_at: str = '', data_dir: Path | None = None, cas_root=None, namespace='',
    source: ArchiveSource | None = None, session_title: str = '',
) -> dict[str, Any]:
    """Upsert one CAS session archive into em_history browse tables idempotently."""
    if attribution_reason == 'subagent_session':
        return {'synced': False, 'reason': 'subagent_session'}
    source = source or ArchiveSource(archive_id, payload_path, sha256)
    # Direct administrative calls pin the native upload digest. Service entry points
    # below also constrain the file to their configured library and CAS roots.
    if cas_root is None:
        cas_root = data_dir or (Path(payload_path).parent if Path(payload_path).is_absolute() else data_directory())
    namespace = namespace or conn.info.dbname
    cut_row = conn.execute(
        "SELECT COALESCE(MAX(observed_last_at), '') FROM em_history.blocks WHERE native_session_id = %s "
        "AND native_device_id = %s AND adapter = %s AND block_id NOT LIKE 'live-%%'",
        (session_id, device_id, adapter_name(source_format_str or CODEX_FORMAT)),
    ).fetchone()
    cutoff_ts = str(cut_row[0] or '') if cut_row else ''
    fmt = source_format_str or CODEX_FORMAT
    try:
        with open_native_archive(source, namespace=namespace, cas_root=cas_root, data_dir=data_dir,
                                 session_id=session_id, expected_native_sha=sha256) as native:
            logical_bytes = native.seek(0, 2)
            native.seek(0)
            msgs, det = _extract_stream(native, session_id, fmt, cutoff_ts, sha256, archive_id=int(archive_id))
    except ArchiveReadError as exc:
        return {'synced': False, 'reason': exc.reason}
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
    page_records: list[tuple[int, str, int, list[dict[str, Any]]]] = [(int(archive_id), sha256, int(logical_bytes), msgs)]
    if source_format(fmt) == CODEX_FORMAT and det.get('continuation_base_ordinal') is not None:
        prefix_pages = _resolve_paginated_prefix_pages(
            conn, device_id=device_id, session_id=session_id, head_archive_id=int(archive_id),
            head_base_ord=det.get('continuation_base_ordinal'),
            head_base_byte_off=det.get('continuation_base_byte_offset'),
            fmt=fmt, cutoff_ts=cutoff_ts, cas_root=cas_root, data_dir=data_dir, namespace=namespace,
        )
        if prefix_pages:
            page_records = [*prefix_pages, (int(archive_id), sha256, int(logical_bytes), msgs)]
            msgs = [m for _, _, _, pmsgs in page_records for m in pmsgs]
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
    explicit_title = normalize_client_session_title(session_title)
    if explicit_title:
        save_client_session_title(conn, session_id=session_id, title=explicit_title, device_id=device_id)
    else:
        explicit_title = load_client_session_title(conn, session_id)
    if explicit_title:
        title = explicit_title
    elif empty_fork:
        title = '新分支（尚无新消息）'
    elif source_format(source_format_str or CODEX_FORMAT) == CODEX_FORMAT:
        title = history_session_title(msgs)
    else:
        title = ' '.join((user_msgs[0]['content'] if user_msgs else msgs[0]['content']).split())[:120] or f'Session {session_id[:8]}'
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
         json.dumps([p[0] for p in page_records]), json.dumps([proj], ensure_ascii=False), sha256, device_id),
    )
    old_projs = [str(r[0]) for r in conn.execute('SELECT project FROM em_history.block_projects WHERE block_id = %s AND project != %s', (block_id, proj)).fetchall()]
    if old_projs:
        conn.execute('DELETE FROM em_history.block_projects WHERE block_id = %s AND project != %s', (block_id, proj))
    conn.execute("INSERT INTO em_history.block_projects (block_id, project, evidence) VALUES (%s, %s, 'live_sync') ON CONFLICT (block_id, project) DO NOTHING", (block_id, proj))
    excl_ords: set[int] = set()
    excl_row = conn.execute("SELECT value FROM em_history.candidate_meta WHERE key = %s", (f'project_attribution:v1:split_excluded:{block_id}',)).fetchone()
    if excl_row:
        try:
            excl_ords = {int(x) for x in (json.loads(excl_row[0] or '{}').get('ordinals') or [])}
        except (ValueError, TypeError):
            excl_ords = set()
    conn.execute('DELETE FROM em_history.messages WHERE block_id = %s AND ordinal > %s', (block_id, msg_cnt))
    msg_params = [
        (block_id, i, m['role'], m['content'], m['recorded_at'] or fallback_ts, int(m.get('archive_id') or archive_id), i - 1,
         json.dumps(m.get('attachments') or [], ensure_ascii=False))
        for i, m in enumerate(msgs, 1)
        if i not in excl_ords
    ]
    with conn.cursor() as cur:
        cur.executemany(
            'INSERT INTO em_history.messages (block_id, ordinal, role, content, recorded_at, archive_id, message_index, attachments) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) '
            'ON CONFLICT (block_id, ordinal) DO UPDATE SET role = EXCLUDED.role, content = EXCLUDED.content, recorded_at = EXCLUDED.recorded_at, '
            'archive_id = EXCLUDED.archive_id, message_index = EXCLUDED.message_index, attachments = EXCLUDED.attachments '
            'WHERE (em_history.messages.role, em_history.messages.content, em_history.messages.recorded_at, em_history.messages.archive_id, em_history.messages.attachments) '
            'IS DISTINCT FROM (EXCLUDED.role, EXCLUDED.content, EXCLUDED.recorded_at, EXCLUDED.archive_id, EXCLUDED.attachments)',
            msg_params,
        )
    for p_aid, _, p_bytes, p_msgs in page_records:
        conn.execute(
            'INSERT INTO em_history.sources (archive_id, family_id, block_id, adapter, kind, external_session_id, native_session_id, '
            'native_device_id, selection_status, state, status, logical_bytes, manifest_bytes, manifest_sha256_verified, content_sha256_verified, native_hash_verified, messages) '
            "VALUES (%s, %s, %s, %s, 'live_session', %s, %s, %s, 'selected', 'available', 'ok', %s, %s, 1, 1, 1, %s) "
            'ON CONFLICT (archive_id) DO UPDATE SET block_id = EXCLUDED.block_id, messages = EXCLUDED.messages, logical_bytes = EXCLUDED.logical_bytes',
            (int(p_aid), session_id, block_id, adap, session_id, session_id, device_id, int(p_bytes), int(p_bytes), len(p_msgs)),
        )
    for target_proj in [*old_projs, proj]:
        _refresh_project_stats(conn, target_proj, now_iso)
    return {'synced': True, 'block_id': block_id, 'project': proj, 'messages': msg_cnt}


def sync_single_head(
    pool: PgHistoryPool, dbname: str, *, device_id: str, session_id: str, sha256: str, session_title: str = '',
) -> dict[str, Any]:
    """Sync one promoted upload into em_history inside its own writer transaction."""
    with pool.connection(dbname, role_kind='writer', statement_timeout_ms=20000) as conn:
        row = conn.execute(
            'SELECT u.archive_id, a.payload_path, u.source_format, u.project, u.declared_project, u.attribution_reason, a.created_at, '
            'a.payload_sha256, s.manifest_sha256, s.content_sha256, s.logical_bytes '
            'FROM em_runtime.lan_session_uploads u JOIN em_runtime.session_archives a ON a.id = u.archive_id '
            'LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id '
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
                attribution_reason=str(row[5] or ''), archive_created_at=str(row[6] or ''), cas_root=pool.config.cas_root, namespace=dbname,
                source=ArchiveSource(row[0], row[1], row[7], row[8] or '', row[9] or '', row[10]),
                session_title=session_title,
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
            '       u.source_format, u.project, u.declared_project, u.attribution_reason, a.created_at, '
            '       a.payload_sha256, s.manifest_sha256, s.content_sha256, s.logical_bytes '
            'FROM em_runtime.lan_session_heads h '
            'JOIN em_runtime.lan_session_uploads u ON u.device_id = h.device_id AND u.session_id = h.session_id AND u.sha256 = h.sha256 '
            'JOIN em_runtime.session_archives a ON a.id = u.archive_id '
            'LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id '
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
                        cas_root=cfg.cas_root, namespace=dbname,
                        source=ArchiveSource(r[3], r[4], r[10], r[11] or '', r[12] or '', r[13]),
                    )
                synced += 1 if res.get('synced') else 0
                skipped += 0 if res.get('synced') else 1
            except Exception as exc:
                errors.append(f'{r[1]}:{type(exc).__name__}')
    return {'synced': synced, 'skipped': skipped, 'errors': errors[:20]}
