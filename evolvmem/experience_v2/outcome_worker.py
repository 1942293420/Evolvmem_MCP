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
from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, DSH_FORMAT
from .outcome_rules import Exposure, attribute, extract_experience_signatures
from .pg_experience_store import open_experience_conn

LOG = logging.getLogger(__name__)
RULES_VERSION = 3
# The old Antigravity parser attached a generic result to the last call
# even if several commands shared a step. Only this derived cache is stale.
SIGNATURE_PARSER = 2
_SIGNATURE_OUTCOMES = ('rule_signature_matched_succeeded', 'rule_signature_matched_failed')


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
    if fmt not in (CODEX_FORMAT, DSH_FORMAT, ANTIGRAVITY_FORMAT):
        raise ArchiveIssue('unsupported_or_incomplete_archive')
    identified = False
    for _, _, _, row in iter_records(stream, OUTCOME, require_complete=True, keep_blank=True):
        if row is not None and not identified:
            if fmt == CODEX_FORMAT and row.get('type') == 'session_meta':
                identified = (row.get('payload') or {}).get('id') == session
            elif fmt == DSH_FORMAT and row.get('type') == 'session':
                identified = row.get('id') == session and row.get('isSeeded') is False
            elif fmt == ANTIGRAVITY_FORMAT and row.get('type') == 'antigravity_session':
                identified = row.get('id') == session and not row.get('parent_conversation_id') and int(row.get('nesting_depth') or 0) == 0
            if not identified:
                raise ArchiveIssue('archive_session_mismatch')
        yield row
    if not identified:
        raise ArchiveIssue('archive_session_mismatch')


_PROTECTED_CHECK_STATUSES = ('legacy_skipped', 'reported', 'manual_verified')
_PROTECTED_REASONS = ('agent_explicit_report', 'owner_manual_feedback')


def _default_llm_reviewer(db, *, owner_id, session_id, experience, rows, fmt, delivered_at, source_ref):
    from .outcome_llm_review import (
        extract_native_turn_excerpt,
        outcome_llm_review_enabled,
        review_delivery_with_llm,
    )
    if not outcome_llm_review_enabled():
        return None
    excerpt = extract_native_turn_excerpt(rows, fmt, delivered_at)
    if not excerpt:
        return None
    return review_delivery_with_llm(
        db,
        owner_id=owner_id,
        session_id=session_id,
        experience=experience,
        excerpt=excerpt,
        source_ref=source_ref,
        rules_version=RULES_VERSION,
    )


def _update_unavailable(db, tokens, reason):
    unknown = dict(adoption='unknown',outcome='unknown',reason=reason,evidence=[],llm_calls=0)
    # Keep verified evidence and its precise source revision if a later read fails.
    db.execute("""UPDATE retrieval_impressions SET outcome_check_status=%s,
            usage_result=CASE WHEN usage_result ? 'source' THEN usage_result ELSE %s::jsonb ||
                CASE WHEN usage_result ? 'agent_report' THEN jsonb_build_object('agent_report',usage_result->'agent_report')
                     ELSE '{}'::jsonb END END,
            outcome_due=clock_timestamp()+interval '2 minutes'
            WHERE delivery_id=ANY(%s::uuid[])
              AND outcome_check_status NOT IN ('legacy_skipped','reported','manual_verified')
              AND coalesce(usage_result->>'reason','') NOT IN ('agent_explicit_report','owner_manual_feedback')""",
               (reason, Jsonb(unknown), tokens))


def process_one(db, source, *, llm_reviewer=None):
    candidate = db.execute("""SELECT recipient_id,session_id FROM retrieval_impressions
        WHERE delivery_state='delivered' AND outcome_due<=now()
          AND outcome_check_status NOT IN ('legacy_skipped','reported','manual_verified')
        ORDER BY outcome_due,id LIMIT 1""").fetchone()
    if not candidate:
        return False
    return _process_session(db, source, *candidate, llm_reviewer=llm_reviewer)


def refresh_cached_signatures(db, source, recipient, session, delivery_ids):
    """Revalidate named automatic receipts only, never a model call or a new delivery."""
    if not delivery_ids or not recipient or not session:
        return False
    return _process_session(db, source, recipient, session, refresh_ids=set(delivery_ids))


def refresh_prompt_receipts(db, source, owner, session, delivery_ids):
    """Revisit named, unresolved private Codex receipts against the exact same archive."""
    if not delivery_ids or not owner or not session:
        return False
    return _process_session(db, source, owner, session, refresh_ids=set(delivery_ids), prompts_only=True)


def _process_session(db, source, recipient, session, *, llm_reviewer=None, refresh_ids=None, prompts_only=False):
    locked = db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                        ('usage:'+recipient+'\x1f'+session,)).fetchone()[0]
    if not locked:
        return False
    records = db.execute("""SELECT i.delivery_id::text,i.item_uid,i.delivered_at,i.outcome_command_keys,i.usage_result,
               coalesce(n.problem,''),coalesce(n.solution,''),coalesce(n.reusable_experience,''),
               i.owner_id,coalesce(n.category,''),coalesce(i.channel,''),
               i.delivery_evidence='hook_output_written',i.outcome_check_status
        FROM retrieval_impressions i
        LEFT JOIN experience_notes n ON n.id=i.item_uid AND n.owner_id=i.owner_id
        WHERE i.recipient_id=%s AND i.session_id=%s AND i.delivery_state='delivered' ORDER BY i.id""", (recipient,session)).fetchall()
    exposures = [
        Exposure(t, n, at, tuple(keys),
                 tuple(extract_experience_signatures(prob, sol, reusable)) if (prob or sol or reusable) else (),
                 channel=channel if confirmed else '')
        for t,n,at,keys,_,prob,sol,reusable,_own,_cat,channel,confirmed,_status in records
    ]
    rec_by_token = {
        r[0]: {
            'note_id': r[1], 'delivered_at': r[2], 'prior': r[4] if isinstance(r[4], dict) else None,
            'problem': r[5], 'solution': r[6], 'reusable_experience': r[7],
            'owner_id': r[8], 'category': r[9], 'channel': r[10],
            'confirmed': r[11], 'status': r[12],
        }
        for r in records
    }
    tokens = [e.token for e in exposures]
    if refresh_ids is not None and not refresh_ids.intersection(tokens):
        return False
    try:
        try:
            head = source.head(recipient,session)
        except (psycopg.Error,HistoryPgBusyError) as exc:
            raise ArchiveIssue('archive_read_unavailable') from exc
        if not head:
            raise ArchiveIssue('archive_unavailable')
        archive, device, fmt, digest, path = head
        ref = dict(archive_id=archive, device_id=device, sha256=digest, format=fmt)
        stale = {
            token for token, meta in rec_by_token.items()
            if fmt == ANTIGRAVITY_FORMAT and (prior := meta['prior'])
            and prior.get('source') == ref and prior.get('reason') in _SIGNATURE_OUTCOMES
            and prior.get('signature_parser', 1) == 1
        }
        if prompts_only:
            stale = {
                token for token, meta in rec_by_token.items()
                if fmt == CODEX_FORMAT and meta['owner_id'] == recipient
                and meta['confirmed'] and meta['channel'] == 'prompt-submit' and meta['status'] == 'checked'
                and (prior := meta['prior']) and prior.get('source') == ref
                and prior.get('reason') == 'awaiting_turn_end'
                and prior.get('adoption') == prior.get('outcome') == 'unknown'
                and not prior.get('llm_calls')
            }
        if refresh_ids is not None:
            stale.intersection_update(refresh_ids)
            if not stale:
                return False
        needs_eval = refresh_ids is None and any(
            (not prior or prior.get('source') != ref or prior.get('rules_version') != RULES_VERSION
             or (llm_reviewer is not None
                 and ch != 'context-trigger' and not prior.get('local_recheck')
                 and prior.get('adoption') == 'unknown'
                 and prior.get('reason') == 'insufficient_evidence'
                 and int(prior.get('llm_calls') or 0) == 0))
            and (not prior or prior.get('reason') not in _PROTECTED_REASONS)
            for _, _, _, _, prior, _, _, _, _, _, ch, _, _ in records
        )
        if needs_eval or stale:
            # Keep all exposures in the attribution competition but replace
            # only stale automatic outcomes when the head has not changed.
            if not needs_eval:
                llm_reviewer = None
            rows_cache = None
            if hasattr(source, 'open'):
                with source.open(path, digest) as stream:
                    if llm_reviewer is not None:
                        rows_cache = list(_rows(stream, fmt, session))
                        outcomes = attribute(rows_cache, fmt, exposures)
                    else:
                        outcomes = attribute(_rows(stream, fmt, session), fmt, exposures)
            else:
                import io
                raw = source.read(path)
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ArchiveIssue('archive_hash_mismatch')
                if llm_reviewer is not None:
                    rows_cache = list(_rows(io.BytesIO(raw), fmt, session))
                    outcomes = attribute(rows_cache, fmt, exposures)
                else:
                    outcomes = attribute(_rows(io.BytesIO(raw), fmt, session), fmt, exposures)
            protected_tokens = {
                t for t, _, _, _, prior, *_ in records
                if isinstance(prior, dict) and prior.get('reason') in _PROTECTED_REASONS
            }
            llm_budget_left = 2
            updates = []
            for token, outcome in outcomes.items():
                if token in protected_tokens or (not needs_eval and token not in stale):
                    continue
                meta = rec_by_token.get(token) or {}
                prior = meta.get('prior')
                payload = {**outcome, 'source': ref, 'rules_version': RULES_VERSION}
                if prompts_only and 'prompt_receipt' not in outcome:
                    continue
                # Matching an early receipt does not authorize a new model review.
                if token in stale or 'prompt_receipt' in outcome:
                    payload['local_recheck'] = True
                if fmt == ANTIGRAVITY_FORMAT and (token in stale or outcome.get('reason') in _SIGNATURE_OUTCOMES):
                    payload['signature_parser'] = SIGNATURE_PARSER
                if (
                    llm_reviewer is not None and not payload.get('local_recheck')
                    and rows_cache is not None
                    and meta.get('channel') != 'context-trigger'
                    and outcome.get('adoption') == 'unknown'
                    and outcome.get('outcome') == 'unknown'
                    and outcome.get('reason') == 'insufficient_evidence'
                ):
                    if (
                        isinstance(prior, dict)
                        and prior.get('source') == ref
                        and prior.get('reason') == 'llm_semantic_review'
                        and int(prior.get('llm_calls') or 0) >= 1
                    ):
                        payload = prior
                    elif llm_budget_left > 0 and (meta.get('problem') or meta.get('solution') or meta.get('reusable_experience')):
                        reviewed = llm_reviewer(
                            db,
                            owner_id=meta.get('owner_id') or recipient,
                            session_id=session,
                            experience={
                                'id': meta.get('note_id') or '',
                                'category': meta.get('category') or '',
                                'problem': meta.get('problem') or '',
                                'solution': meta.get('solution') or '',
                                'reusable_experience': meta.get('reusable_experience') or '',
                            },
                            rows=rows_cache,
                            fmt=fmt,
                            delivered_at=meta.get('delivered_at'),
                            source_ref=ref,
                        )
                        llm_budget_left -= 1
                        if isinstance(reviewed, dict):
                            payload = reviewed
                updates.append((Jsonb(payload), token, Jsonb(prior) if prior is not None else None))
            if updates:
                with db.cursor() as cursor:
                    cursor.executemany("""UPDATE retrieval_impressions SET usage_result=%s::jsonb ||
                                    CASE WHEN usage_result ? 'agent_report'
                                         THEN jsonb_build_object('agent_report',usage_result->'agent_report')
                                         ELSE '{}'::jsonb END
                                  WHERE delivery_id=%s AND delivery_state='delivered'
                                    AND usage_result IS NOT DISTINCT FROM %s::jsonb
                                    AND outcome_check_status NOT IN ('legacy_skipped','reported','manual_verified')
                                    AND coalesce(usage_result->>'reason','') NOT IN ('agent_explicit_report','owner_manual_feedback')""", updates)
                    if refresh_ids is not None:
                        return cursor.rowcount > 0
            if refresh_ids is not None:
                return False
    except ArchiveIssue as exc:
        if refresh_ids is not None:
            raise
        _update_unavailable(db,tokens,str(exc))
        return True
    except (LanError,OSError,ValueError):
        if refresh_ids is not None:
            raise
        _update_unavailable(db,tokens,'archive_read_unavailable')
        return True
    # Late receipts, appended corrections and newer heads remain eligible. An
    # unchanged head costs only a metadata read. Older sessions back off.
    db.execute("""UPDATE retrieval_impressions SET outcome_check_status='checked',
        outcome_due=clock_timestamp()+CASE
            WHEN delivered_at < now()-interval '1 day' THEN interval '1 day'
            WHEN delivered_at < now()-interval '1 hour' THEN interval '10 minutes'
            ELSE interval '30 seconds' END WHERE delivery_id=ANY(%s::uuid[])
            AND outcome_check_status NOT IN ('legacy_skipped','reported','manual_verified')""",(tokens,))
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
                        if not process_one(db, source, llm_reviewer=_default_llm_reviewer):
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
                    from .pitfall_trigger import auto_bind_unbound_owners
                    with open_experience_conn(settings()) as db:
                        auto_bind_unbound_owners(db)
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
