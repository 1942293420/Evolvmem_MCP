"""Serve a single raster through the same library and history visibility checks as its message."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re

import psycopg

from evolvmem.history_pg.candidate_reader import _VISIBLE_BLOCK_SQL
from evolvmem.history_pg.config import load_pg_history_config
from evolvmem.history_pg.history_image_sources import ArchiveSource, archive_image, confined_file
from evolvmem.history_pg.history_images import (
    ImageUnavailable, MAX_IMAGE_BYTES, MAX_IMAGES, SHA256, image_revision, message_attachments, sniff_raster,
)
from evolvmem.web_v2.common import V2ApiError, parse_bool_flag, resolve_actor_and_library


def _message(conn, block, ordinal, owner, revision):
    row = conn.execute(
        'SELECT m.ordinal,m.role,m.content,m.recorded_at,m.attachments,m.archive_id,b.block_sha256,'
        'b.source_archive_ids,b.native_session_id,b.native_device_id,b.device_id,b.kind,b.adapter '
        'FROM em_history.messages m JOIN em_history.blocks b ON b.block_id=m.block_id '
        f"WHERE b.block_id=%s AND m.ordinal=%s AND m.role='user' AND {_VISIBLE_BLOCK_SQL}",
        (block, ordinal),
    ).fetchone()
    if not row:
        raise ImageUnavailable()
    message = dict(ordinal=row[0], role=row[1], content=row[2], recorded_at=row[3], archive_id=row[5],
                   attachments=json.loads(row[4] or '[]'))
    archives = json.loads(row[7] or '[]')
    if not isinstance(archives, list) or not hmac.compare_digest(
            revision, image_revision(message, owner, block, row[6] or '', archives)):
        raise ImageUnavailable('history_image_revision_changed', 409)
    return message, archives, row


def _sources(conn, block, archives, row):
    """Prefer the message's exact snapshot. A previous head needs its own block or upload binding."""
    sid, device = row[8], row[9] or row[10]
    if row[12] != 'codex' or not sid:
        return []
    ids = [n for n in reversed(archives) if type(n) is int and n > 0]
    candidates = list(dict.fromkeys([row[5], *ids]))[:4]
    result = []
    for aid in candidates:
        if type(aid) is not int or aid <= 0:
            continue
        bound = conn.execute(
            'SELECT a.id,a.payload_path,a.payload_sha256,s.manifest_sha256,s.content_sha256,s.logical_bytes '
            'FROM em_runtime.session_archives a LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id '
            "WHERE a.id=%s AND a.adapter='codex' AND a.state='available' "
            "AND (a.device_id='' OR %s='' OR a.device_id=%s) "
            'AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id) '
            'AND (%s OR EXISTS (SELECT 1 FROM em_history.sources hs WHERE hs.archive_id=a.id AND hs.block_id=%s '
            "AND (hs.native_session_id='' OR hs.native_session_id=%s) "
            "AND (hs.native_device_id='' OR %s='' OR hs.native_device_id=%s)) "
            'OR EXISTS (SELECT 1 FROM em_runtime.lan_session_uploads u WHERE u.archive_id=a.id '
            "AND u.device_id=%s AND u.device_id<>'' AND u.session_id=%s AND u.attribution_reason<>'subagent_session'))",
            (aid, device, device, aid in ids, block, sid, device, device, device, sid),
        ).fetchone()
        if bound:
            result.append(ArchiveSource(bound[0], bound[1], bound[2], bound[3] or '', bound[4] or '', bound[5]))
    return result


def _legacy_bytes(conn, digest, root):
    row = conn.execute('SELECT path,bytes,mime_type FROM em_history.attachments WHERE sha256=%s', (digest,)).fetchone()
    if not row:
        raise ImageUnavailable()
    path = confined_file(root, row[0])
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ImageUnavailable('history_image_too_large', 413)
    with path.open('rb') as f:
        raw = f.read(MAX_IMAGE_BYTES + 1)
    mime = sniff_raster(raw)
    if (len(raw) > MAX_IMAGE_BYTES or not mime or (row[2] and row[2] != mime) or
            (row[1] and len(raw) != row[1]) or hashlib.sha256(raw).hexdigest() != digest):
        raise ImageUnavailable()
    return mime, raw


def _read_image(cfg, dbname, owner, block, ordinal, index, revision, data_dir):
    with cfg.connect(dbname, role_kind='reader') as conn:
        message, archives, row = _message(conn, block, ordinal, owner, revision)
        descriptors = message_attachments(message, archives)
        if index >= len(descriptors) or descriptors[index]['status'] not in ('recovered', 'archived'):
            raise ImageUnavailable()
        descriptor = descriptors[index]
        if descriptor.get('kind') == 'attachment':
            # Even legacy attachment CAS entries must be referenced by this very row.
            root = os.environ.get('EVOLVMEM_HISTORY_ATTACHMENTS_DIR') or Path(cfg.cas_root) / 'attachments'
            try:
                return _legacy_bytes(conn, descriptor['sha256'], root), None
            except ImageUnavailable as exc:
                if exc.status != 404:
                    raise
        sources = _sources(conn, block, archives, row)
    for source in sources:
        try:
            image = archive_image(source=source, namespace=dbname, session_id=row[8], content=message['content'],
                                  recorded_at=message['recorded_at'], index=index, descriptor=descriptor,
                                  data_dir=data_dir, cas_root=cfg.cas_root)
            return image, source
        except ImageUnavailable as exc:
            if exc.status != 404:
                raise
    raise ImageUnavailable()


def handle_history_image(console, session, params, *, pg_config=None, data_dir=None):
    inspect = parse_bool_flag(params.get('inspect'))
    def authorize():
        return resolve_actor_and_library(console, session, params.get('owner_id'), need_history=True, inspect=inspect)[1]

    owner = authorize()
    block, revision = params.get('block_id'), params.get('revision')
    if (set(params) - {'owner_id','block_id','ordinal','index','revision','inspect'} or
            not isinstance(block, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,256}', block) or
            not isinstance(revision, str) or not SHA256.fullmatch(revision)):
        raise V2ApiError('invalid_history_image', 400)
    fields = [str(params.get(key, '')) for key in ('ordinal', 'index')]
    if not all(re.fullmatch(r'[0-9]{1,10}', value) for value in fields):
        raise V2ApiError('invalid_history_image', 400)
    ordinal, index = map(int, fields)
    if ordinal > 2**31 - 1 or index >= MAX_IMAGES:
        raise V2ApiError('invalid_history_image', 400)
    try:
        cfg = pg_config or load_pg_history_config()
        dbname = cfg.resolve_user_history_db(owner)
        root = data_dir or os.environ.get('EVOLVMEM_DATA_DIR') or '~/.claude/evolvmem'
        image, source = _read_image(cfg, dbname, owner, block, ordinal, index, revision, root)
        # Decryption or a cold archive scan may be slow. Revalidate grants, trash,
        # the message/version, and its still-live source before returning any bytes.
        if authorize() != owner:
            raise ImageUnavailable()
        with cfg.connect(dbname, role_kind='reader') as conn:
            _message_row, archives, row = _message(conn, block, ordinal, owner, revision)
            if source is not None and source not in _sources(conn, block, archives, row):
                raise ImageUnavailable()
        return image
    except V2ApiError:
        raise
    except ImageUnavailable as exc:
        raise V2ApiError(exc.code, exc.status) from None
    except (OSError, ValueError, TypeError, psycopg.Error):
        raise V2ApiError('history_image_source_unavailable', 503) from None
