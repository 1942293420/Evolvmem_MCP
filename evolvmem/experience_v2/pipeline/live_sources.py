"""Choose authorized live archives without reading their transcripts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import re

_UPLOAD = re.compile(r'([0-9a-f]{64}):([0-9a-f]{64})\Z')
_TERMINAL = ('completed', 'skipped_zero_moments')
NORMAL_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_TICK_BYTES = 64 * 1024 * 1024
LARGE_START_SECONDS = 6 * 60


def exceeds_size(summary, *, require_size=False):
    size = summary.source_bytes
    return ((size is not None and not 0 <= size <= MAX_SOURCE_BYTES) or
            (size is None and require_size and summary.source_ref.startswith(('archive:', 'session_archive:'))))


@dataclass(frozen=True)
class Source:
    summary: object
    created: datetime
    family: str
    version: str
    immutable: bool
    native_upload: bool


def identify(summary, stamp):
    external = summary.external_session_id or summary.session_id
    upload = _UPLOAD.fullmatch(external)
    native = bool(upload and upload[2] == summary.source_digest and summary.logical_session_id)
    archive = summary.source_ref.startswith(('archive:', 'session_archive:'))
    family = [summary.adapter, summary.project, upload[1] if native else external]
    # Local incremental batches have independent external IDs. Only the capture
    # protocol's authenticated device/session head denotes a series of whole snapshots.
    key = sha256(json.dumps(family, ensure_ascii=False).encode()).hexdigest()
    version = summary.source_digest or summary.source_ref
    return Source(summary, stamp, key, version, archive, native)


def worklist(conn, owner, version, eligible, *, require_size=False, retry_deferred=True):
    sources = [identify(s, stamp) for s, stamp in eligible if s.library == 'personal'
               and (s.history_owner_id is None or s.history_owner_id == owner)]
    if not sources:
        return [], 0, 0
    families = list({s.family for s in sources})
    checkpoints = conn.execute("""SELECT family,source_version,status,attempted_at,native_sha256,native_bytes,last_event_index,source_order
        FROM pipeline_live_source_checkpoints WHERE owner_id=%s AND pipeline_version=%s AND family=ANY(%s)""",
        (owner,version,families)).fetchall()
    observed = {(family, value): status for family,value,status,*_ in checkpoints}
    attempted, predecessors, max_terminal_order = {}, {}, {}
    for family, _, status, at, digest, size, index, sorder in checkpoints:
        attempted[family] = max(attempted.get(family,at),at)
        if status in _TERMINAL:
            if sorder is not None:
                prev_ord = max_terminal_order.get(family)
                if prev_ord is None or int(sorder) > prev_ord:
                    max_terminal_order[family] = int(sorder)
            if digest and size is not None and index is not None:
                predecessors.setdefault(family, []).append((size,digest,index))

    # Legacy segment rows have no content digest. Reuse only IDs that identify
    # this immutable archive version, never an unversioned mutable session ID.
    legacy_sources = [s for s in sources if s.immutable and
                      (s.native_upload or (s.summary.session_id == s.summary.source_ref and not s.summary.source_digest)) and
                      (s.family,s.version) not in observed]
    old = {}
    if legacy_sources:
        old = dict(conn.execute("""SELECT session_id,max(last_event_index) FROM pipeline_segment_runs
            WHERE owner_id=%s AND track='live' AND NOT is_shadow AND pipeline_version=%s AND session_id=ANY(%s)
            GROUP BY session_id HAVING bool_and(status IN ('completed','skipped_zero_moments'))""",
            (owner,version,[s.summary.session_id for s in legacy_sources])).fetchall())
    for s in legacy_sources:
        if s.summary.session_id in old:
            observed[s.family,s.version] = 'completed'
            if s.native_upload and s.summary.source_bytes is not None:
                predecessors.setdefault(s.family, []).append((s.summary.source_bytes,s.version,old[s.summary.session_id]))

    latest = {}
    for s in sources:
        previous = latest.get(s.family)
        order = (s.summary.source_order if s.summary.source_order is not None else -1, s.created, s.summary.source_ref)
        if previous is None or order > previous[0]:
            latest[s.family] = order, s
    deferred = set()
    if not retry_deferred:
        deferred = {r[0] for r in conn.execute("""SELECT DISTINCT session_id FROM pipeline_segment_runs WHERE owner_id=%s
            AND track='live' AND NOT is_shadow AND pipeline_version=%s AND status='deferred'""",(owner,version)).fetchall()}
    skipped = 0
    oversized = 0
    waiting = []
    for _,s in latest.values():
        if s.summary.session_id in deferred:
            continue
        if s.immutable and observed.get((s.family,s.version)) in _TERMINAL:
            skipped += 1
            continue
        if (s.native_upload and s.summary.source_order is not None and
                max_terminal_order.get(s.family, -1) > int(s.summary.source_order)):
            if observed.get((s.family, s.version)) == 'attempted':
                conn.execute("""UPDATE pipeline_live_source_checkpoints SET status='completed'
                    WHERE owner_id=%s AND pipeline_version=%s AND family=%s AND source_version=%s
                      AND status='attempted'""",
                    (owner, version, s.family, s.version))
            skipped += 1
            continue
        size = s.summary.source_bytes
        if exceeds_size(s.summary, require_size=require_size):
            oversized += 1
            if observed.get((s.family,s.version)) != 'deferred_size':
                conn.execute("""INSERT INTO pipeline_live_source_checkpoints
                    (owner_id,pipeline_version,family,source_version,source_ref,source_bytes,status)
                    VALUES (%s,%s,%s,%s,%s,%s,'deferred_size') ON CONFLICT(owner_id,pipeline_version,family,source_version)
                    DO UPDATE SET status='deferred_size',source_bytes=excluded.source_bytes
                    WHERE pipeline_live_source_checkpoints.status IN ('attempted','deferred_size')""",
                    (owner,version,s.family,s.version,s.summary.source_ref,size))
            continue
        # Persisting attempted_at before opening the archive lets another family
        # run first after a crash, a provider error or an unusually large file.
        waiting.append((max(attempted.get(s.family,s.created),s.created),s))
    waiting.sort(key=lambda item: (item[0],item[1].created,item[1].family))
    return [(s, predecessors.get(s.family,[])) for _,s in waiting], skipped, oversized


def claim(conn, owner, pipeline, source):
    if source.native_upload and source.summary.source_order is not None:
        newer = conn.execute("""SELECT 1 FROM pipeline_live_source_checkpoints WHERE owner_id=%s AND pipeline_version=%s
            AND family=%s AND source_order>%s AND status IN ('completed','skipped_zero_moments') LIMIT 1""",
            (owner,pipeline,source.family,source.summary.source_order)).fetchone()
        if newer:
            conn.execute("""UPDATE pipeline_live_source_checkpoints SET status='completed'
                WHERE owner_id=%s AND pipeline_version=%s AND family=%s AND source_version=%s
                  AND status='attempted'""",
                (owner, pipeline, source.family, source.version))
            return False
    row = conn.execute("""INSERT INTO pipeline_live_source_checkpoints
        (owner_id,pipeline_version,family,source_version,source_ref,source_bytes,source_order,status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'attempted')
        ON CONFLICT(owner_id,pipeline_version,family,source_version) DO UPDATE SET attempted_at=clock_timestamp(),
        source_order=excluded.source_order,status='attempted'
        WHERE pipeline_live_source_checkpoints.status IN ('attempted','deferred_size') OR NOT %s RETURNING 1""",
        (owner,pipeline,source.family,source.version,source.summary.source_ref,source.summary.source_bytes,
         source.summary.source_order,source.immutable)).fetchone()
    return row is not None


def previous_index(raw, predecessors):
    if not raw or not predecessors:
        return -1
    digest = sha256()
    position = 0
    verified = -1
    view = memoryview(raw)
    for size, expected, index in sorted(predecessors):
        if size > len(raw):
            break
        digest.update(view[position:size])
        position = size
        if digest.hexdigest() == expected:
            verified = max(verified,index)
    return verified


def complete(conn, owner, pipeline, src, result, session, progress):
    if not src.immutable or result.get('status') not in (*_TERMINAL, 'already_processed'):
        return
    raw = session.raw_bytes
    native_digest = sha256(raw).hexdigest() if src.native_upload and raw else None
    conn.execute("""UPDATE pipeline_live_source_checkpoints SET status=%s,native_sha256=%s,native_bytes=%s,
        last_event_index=%s WHERE owner_id=%s AND pipeline_version=%s AND family=%s AND source_version=%s""",
        ('skipped_zero_moments' if result['status']=='skipped_zero_moments' else 'completed',
         native_digest, len(raw) if native_digest else None, progress.get('last_event_index'),
         owner,pipeline,src.family,src.version))
