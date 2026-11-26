"""Reconcile confirmed deliveries with the recipient's own verified archive heads."""
from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
import time

import psycopg
from psycopg.types.json import Jsonb

from evolvmem.history_pg.config import HistoryPgBusyError
from evolvmem.history_pg.archive_native import ArchiveSource as StoredArchive, open_native_archive
from evolvmem.history_pg.native_projection import OUTCOME, iter_records

from evolvmem.lan_sharing import LanError
from evolvmem.transcript_formats import CODEX_FORMAT, DSH_FORMAT
from .outcome_rules import Exposure, attribute
from .pg_experience_store import open_experience_conn

LOG = logging.getLogger(__name__)
RULES_VERSION = 2


class ArchiveSource:
    def __init__(self, capture):
        self.capture = capture

    def head(self, recipient, session):
        dbname = self.capture.config.resolve_user_history_db(recipient)
        with self.capture.pool.connection(dbname, role_kind='reader') as db:
            heads = db.execute("""
                SELECT a.id,h.device_id,u.source_format,h.sha256,a.payload_path,a.payload_sha256,
                       s.manifest_sha256,s.content_sha256,s.logical_bytes
                FROM em_runtime.lan_session_heads h
                JOIN em_runtime.lan_session_uploads u USING (device_id,session_id,sha256)
                JOIN em_runtime.session_archives a ON a.id=u.archive_id
                LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id
                WHERE h.session_id=%s AND a.state='available'
                AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id)
                AND u.received_bytes=u.total_bytes AND COALESCE(u.attribution_reason,'')!='subagent_session'
                LIMIT 2
                """, (session,)).fetchall()
        if len(heads) > 1:
            raise ArchiveIssue('ambiguous_archive_device')
        if not heads:
            return None
        aid, device, fmt, digest, path, payload_sha, manifest, content, size = heads[0]
        return aid, device, fmt, digest, (dbname, session, StoredArchive(aid, path, payload_sha, manifest or '', content or '', size))

    def open(self, locator, digest):
        dbname, session, source = locator
        return open_native_archive(source, namespace=dbname, cas_root=self.capture.config.cas_root,
                                   session_id=session, expected_native_sha=digest)


class ArchiveIssue(ValueError):
    pass


def _rows(stream, fmt, session):
    if fmt not in (CODEX_FORMAT, DSH_FORMAT):
        raise ArchiveIssue('unsupported_or_incomplete_archive')
    identified = False
    for _, _, _, row in iter_records(stream, OUTCOME, require_complete=True, keep_blank=True):
        if row is not None and not identified:
            if fmt == CODEX_FORMAT and row.get('type') == 'session_meta':
                identified = (row.get('payload') or {}).get('id') == session
            elif fmt == DSH_FORMAT and row.get('type') == 'session':
                identified = row.get('id') == session and row.get('isSeeded') is False
            if not identified:
                raise ArchiveIssue('archive_session_mismatch')
        yield row
    if not identified:
        raise ArchiveIssue('archive_session_mismatch')


def _update_unavailable(db, tokens, reason):
    unknown = dict(adoption='unknown',outcome='unknown',reason=reason,evidence=[],llm_calls=0)
    # Keep verified evidence and its precise source revision if a later read fails.
    db.execute("""UPDATE retrieval_impressions SET outcome_check_status=%s,
            usage_result=CASE WHEN usage_result ? 'source' THEN usage_result ELSE %s END,
            outcome_due=clock_timestamp()+interval '2 minutes'
            WHERE delivery_id=ANY(%s::uuid[])""", (reason, Jsonb(unknown), tokens))


def process_one(db, source):
    candidate = db.execute("""SELECT recipient_id,session_id FROM retrieval_impressions
        WHERE delivery_state='delivered' AND outcome_due<=now()
        ORDER BY outcome_due,id LIMIT 1""").fetchone()
    if not candidate:
        return False
    recipient, session = candidate
    locked = db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                        ('usage:'+recipient+'\x1f'+session,)).fetchone()[0]
    if not locked:
        return False
    records = db.execute("""SELECT delivery_id::text,item_uid,delivered_at,outcome_command_keys,usage_result
        FROM retrieval_impressions WHERE recipient_id=%s AND session_id=%s
        AND delivery_state='delivered' ORDER BY id""", (recipient,session)).fetchall()
    exposures = [Exposure(t,n,at,tuple(keys)) for t,n,at,keys,_ in records]
    tokens = [e.token for e in exposures]
    try:
        try:
            head = source.head(recipient,session)
        except (psycopg.Error,HistoryPgBusyError) as exc:
            raise ArchiveIssue('archive_read_unavailable') from exc
        if not head:
            raise ArchiveIssue('archive_unavailable')
        archive, device, fmt, digest, path = head
        ref = dict(archive_id=archive, device_id=device, sha256=digest, format=fmt)
        if any(not prior or prior.get('source') != ref or prior.get('rules_version') != RULES_VERSION
               for *_, prior in records):
            if hasattr(source, 'open'):
                with source.open(path, digest) as stream:
                    outcomes = attribute(_rows(stream,fmt,session),fmt,exposures)
            else:
                import io
                raw = source.read(path)
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ArchiveIssue('archive_hash_mismatch')
                outcomes = attribute(_rows(io.BytesIO(raw),fmt,session),fmt,exposures)
            with db.cursor() as cursor:
                cursor.executemany("""UPDATE retrieval_impressions SET usage_result=%s
                              WHERE delivery_id=%s AND delivery_state='delivered'""",
                              [(Jsonb({**outcome,'source':ref,'rules_version':RULES_VERSION}), token) for token,outcome in outcomes.items()])
    except ArchiveIssue as exc:
        _update_unavailable(db,tokens,str(exc))
        return True
    except (LanError,OSError,ValueError):
        _update_unavailable(db,tokens,'archive_read_unavailable')
        return True
    # Late receipts, appended corrections and newer heads remain eligible. An
    # unchanged head costs only a metadata read. Older sessions back off.
    db.execute("""UPDATE retrieval_impressions SET outcome_check_status='checked',
        outcome_due=clock_timestamp()+CASE
            WHEN delivered_at < now()-interval '1 day' THEN interval '1 day'
            WHEN delivered_at < now()-interval '1 hour' THEN interval '10 minutes'
            ELSE interval '30 seconds' END WHERE delivery_id=ANY(%s::uuid[])""",(tokens,))
    return True


def start_worker(settings, capture):
    stop = threading.Event()
    source = ArchiveSource(capture)

    def run():
        first_sweep = True
        next_confidence = 0.0
        next_calibration = 0.0
        from .gate import category_policy
        while not stop.is_set():
            try:
                for _ in range(32):
                    with open_experience_conn(settings()) as db:
                        if not process_one(db,source):
                            break
                    if stop.is_set():
                        break
            except Exception as exc:
                # Never log transcript contents, connection strings or raw tool output.
                LOG.warning('Experience attribution retry (%s)',type(exc).__name__)
            if not stop.is_set() and time.monotonic() >= next_confidence:
                try:
                    from .confidence import refresh_library
                    checked, changed = refresh_library(settings(), stop)
                    if not stop.is_set() and (first_sweep or changed):
                        print(f'Experience confidence sweep completed: checked={checked} changed={changed}',
                              file=sys.stderr, flush=True)
                        first_sweep = False
                    next_confidence = time.monotonic() + 300
                except Exception as exc:
                    LOG.warning('Experience confidence retry (%s)',type(exc).__name__)
                    next_confidence = time.monotonic() + 30
            if not stop.is_set() and time.monotonic() >= next_calibration:
                try:
                    checked, changed = category_policy.refresh_library(settings(), stop)
                    if next_calibration == 0 or changed:
                        print(f'Category gate sweep completed: groups={checked} changes={changed}', file=sys.stderr, flush=True)
                    next_calibration = time.monotonic() + 300
                except Exception as exc:
                    LOG.warning('Category gate calibration retry (%s)', type(exc).__name__)
                    next_calibration = time.monotonic() + 30
            stop.wait(15)
    threading.Thread(target=run,daemon=True,name='experience-usage-results').start()
    return stop
