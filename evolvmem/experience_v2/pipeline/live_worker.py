"""Stage 3 Task 3.9: Periodic live-session extraction worker CLI & cutover floor guard."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import inspect
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from evolvmem.experience_v2.llm_meter import (
    BudgetConfig, BudgetDeferred, LlmEndpoint, LlmTransportError, default_http_transport, load_llm_endpoints_from_file,
)
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn
from evolvmem.experience_v2.pipeline.history_reader import HistoryReader, HistorySessionSummary, SqliteHistoryReader, open_history_reader
from evolvmem.experience_v2.pipeline.multi_owner import OwnerHistoryTarget, discover_enabled_owners
from evolvmem.experience_v2.pipeline.scheduler import DEFAULT_PIPELINE_VERSION, PipelineScheduler, evaluate_circuit_breaker
from evolvmem.experience_v2.pipeline.worker_transaction import DeadlockDetected, run_source_transaction
from evolvmem.experience_v2.pipeline import live_sources
from evolvmem.experience_v2 import personal_habits
from evolvmem.product_policy import ProductPolicy, load_policy

_SUMMARY_KEYS = ('completed', 'already_processed', 'skipped_zero_moments', 'active_wait', 'deferred', 'errors')


def parse_utc_timestamp(raw: str | None) -> datetime:
    """Parse an ISO-8601 or SQLite UTC timestamp into timezone-aware UTC."""
    text = str(raw or '').strip()
    if not text:
        raise ValueError('since_timestamp_required')
    norm = text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text
    dt = datetime.fromisoformat(norm)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _try_parse_utc(raw: str | None) -> datetime | None:
    try:
        return parse_utc_timestamp(raw)
    except ValueError:
        return None


def resolve_owner_id(conn, explicit_owner_id: str | None = None) -> str:
    """Resolve personal experience owner without hardcoded usernames."""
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


class _LazyEmbedder:
    """Delays GGUF model load until L1 deduplication actually needs a vector."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir
        self._engine: Any = None

    def initialize(self) -> None:
        return None

    def encode_document(self, text: str) -> list[float]:
        if self._engine is None:
            from evolvmem.config import Config
            from evolvmem.embedding import EmbeddingEngine
            cfg = Config.from_file(data_dir=self.data_dir, apply_environment=False, ensure_dirs=False)
            eng = EmbeddingEngine(cfg)
            try:
                eng.initialize()
            except RuntimeError:
                if not cfg.embedding_http_url:
                    raise
                cfg.embedding_http_url = ''
                eng = EmbeddingEngine(cfg)
                eng.initialize()
            self._engine = eng
        return list(self._engine.encode_document(text))

    def close(self) -> None:
        if self._engine is not None:
            self._engine.close()
            self._engine = None


DEFAULT_JUDGE_MODEL = 'deepseek-chat'


def configured_pipeline_models() -> tuple[str, str, str]:
    """Resolve (flash_model, strong_model, judge_model) ensuring judge != proposer."""
    from evolvmem.experience_v2.control.agent_identity import normalize_model_name

    flash = (os.environ.get('EVOLVMEM_EXP_FLASH_MODEL') or '').strip() or 'deepseek-chat'
    strong = (os.environ.get('EVOLVMEM_EXP_STRONG_MODEL') or '').strip() or 'deepseek-chat'
    judge = (os.environ.get('EVOLVMEM_EXP_JUDGE_MODEL') or '').strip() or 'deepseek-reasoner'
    if normalize_model_name(judge) == normalize_model_name(flash):
        judge = 'deepseek-reasoner' if normalize_model_name(flash) != 'deepseek-reasoner' else 'deepseek-chat'
    return flash, strong, judge


def select_endpoint(endpoints, model: str, fallbacks: tuple[str, ...]) -> LlmEndpoint | None:
    pool = [ep for ep in endpoints.values() if ep is not None]
    prefix = model.split('-', 1)[0].casefold()
    for slot in fallbacks:
        ep = endpoints.get(slot)
        if ep is not None and ep.model == model:
            return ep
    for ep in pool:
        if ep.model == model:
            return ep
    for slot in fallbacks:
        ep = endpoints.get(slot)
        if ep is not None and ep.provider.casefold() == prefix:
            return ep
    for ep in pool:
        if ep.provider.casefold() == prefix:
            return ep
    for slot in fallbacks:
        if slot in endpoints:
            return endpoints[slot]
    return pool[0] if pool else None


def _resolve_transports(
    flash_model: str, strong_model: str, judge_model: str,
    flash_transport: Any, strong_transport: Any, judge_transport: Any,
) -> tuple[Any, Any, Any]:
    if flash_transport and strong_transport and judge_transport:
        return flash_transport, strong_transport, judge_transport
    endpoints = load_llm_endpoints_from_file()
    if not endpoints and flash_transport is None:
        raise RuntimeError('llm_credentials_unavailable')
    f_ep = select_endpoint(endpoints, flash_model, ('flash', 'primary', 'fallback'))
    f_tr = flash_transport or (default_http_transport(f_ep) if f_ep else None)
    if f_tr is None:
        raise RuntimeError('llm_flash_transport_unavailable')
    s_ep = select_endpoint(endpoints, strong_model, ('strong', 'primary', 'fallback'))
    j_ep = select_endpoint(endpoints, judge_model, ('strong', 'primary', 'fallback'))
    s_tr = strong_transport or (default_http_transport(s_ep) if s_ep else f_tr)
    j_tr = judge_transport or (default_http_transport(j_ep) if j_ep else s_tr)
    return f_tr, s_tr, j_tr


def _empty_summary(status: str, since_iso: str, scanned: int, skipped_pre: int, processed: int) -> dict[str, Any]:
    return {
        'status': status, 'since': since_iso, 'scanned': scanned, 'skipped_pre_cutover': skipped_pre,
        'processed': processed, 'completed': 0, 'already_processed': 0, 'skipped_zero_moments': 0,
        'active_wait': 0, 'deferred': 0, 'errors': 0, 'proposals': 0, 'tokens_spent': 0, 'llm_calls': 0,
    }


_WATERMARK_OVERLAP = timedelta(minutes=15)


def _has_watermark_table(conn) -> bool:
    try:
        return bool(conn.execute("SELECT to_regclass('pipeline_live_scan_watermarks') IS NOT NULL").fetchone()[0])
    except Exception:
        return False


def _load_watermark(conn, owner: str) -> tuple[datetime, int] | None:
    if not _has_watermark_table(conn):
        return None
    row = conn.execute(
        'SELECT last_scanned_at, last_archive_id FROM pipeline_live_scan_watermarks WHERE owner_id = %s',
        (owner,),
    ).fetchone()
    if not row or row[0] is None:
        return None
    dt = row[0]
    dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return dt, int(row[1] or 0)


def _save_watermark(conn, owner: str, scanned_at: datetime, last_archive_id: int) -> None:
    if not _has_watermark_table(conn):
        return
    conn.execute(
        """INSERT INTO pipeline_live_scan_watermarks(owner_id, last_scanned_at, last_archive_id, updated_at)
           VALUES (%s, %s, %s, now())
           ON CONFLICT (owner_id) DO UPDATE
           SET last_scanned_at = GREATEST(pipeline_live_scan_watermarks.last_scanned_at, EXCLUDED.last_scanned_at),
               last_archive_id = GREATEST(pipeline_live_scan_watermarks.last_archive_id, EXCLUDED.last_archive_id),
               updated_at = now()""",
        (owner, scanned_at, max(0, int(last_archive_id))),
    )


def _effective_scan_since(conn, owner: str, since_dt: datetime, *, full_rescan: bool = False) -> tuple[datetime, str]:
    if full_rescan:
        return since_dt, 'full'
    wm = _load_watermark(conn, owner)
    if wm is None:
        return since_dt, 'full'
    wm_dt, _ = wm
    candidate = wm_dt - _WATERMARK_OVERLAP
    if candidate > since_dt:
        return candidate, 'incremental'
    return since_dt, 'full'


def _unresolved_source_refs(conn, owner: str, version: str, *, drain_deferred: bool) -> list[str]:
    refs: list[str] = []
    if drain_deferred:
        for (sid,) in conn.execute(
            """SELECT DISTINCT session_id FROM pipeline_segment_runs
               WHERE owner_id = %s AND track = 'live' AND NOT is_shadow AND pipeline_version = %s
                 AND status = 'deferred' LIMIT 50""",
            (owner, version),
        ).fetchall():
            refs.append(str(sid))
    for (ref,) in conn.execute(
        """SELECT DISTINCT c.source_ref FROM pipeline_live_source_checkpoints c
           WHERE c.owner_id = %s AND c.pipeline_version = %s
             AND c.status IN ('attempted', 'deferred_size')
             AND NOT (
                 c.status = 'attempted' AND c.source_order IS NOT NULL AND EXISTS (
                     SELECT 1 FROM pipeline_live_source_checkpoints c2
                     WHERE c2.owner_id = c.owner_id AND c2.pipeline_version = c.pipeline_version
                       AND c2.family = c.family AND c2.source_order > c.source_order
                       AND c2.status IN ('completed', 'skipped_zero_moments')
                 )
             )
           LIMIT 50""",
        (owner, version),
    ).fetchall():
        refs.append(str(ref))
    return list(dict.fromkeys(r for r in refs if r))


def _archive_num(ref: str) -> int:
    if str(ref).startswith('archive:'):
        try:
            return int(str(ref).split(':', 1)[1].split('#', 1)[0])
        except ValueError:
            return 0
    return 0


def _scan_since_cutover(
    history_reader: HistoryReader, *, since_dt: datetime, floor_dt: datetime | None = None,
    extra_refs: Sequence[str] = (), page_size: int = 100,
) -> tuple[list[tuple[HistorySessionSummary, datetime]], int, int]:
    summaries: list[HistorySessionSummary] = []
    seen_refs: set[str] = set()
    offset = 0
    step = max(50, int(page_size))
    list_live = getattr(history_reader, 'list_live_sessions', None)
    while True:
        page = (list_live(since=since_dt.isoformat(),limit=step,offset=offset) if list_live else
                history_reader.list_sessions(limit=step, offset=offset, dedupe_logical_sessions=True))
        if not page:
            break
        reached_floor = False
        for s in page:
            if s.source_ref not in seen_refs:
                seen_refs.add(s.source_ref)
                summaries.append(s)
            dt = _try_parse_utc(getattr(s, 'created_at', ''))
            if dt is not None and dt < since_dt:
                reached_floor = True
        if len(page) < step or reached_floor:
            break
        offset += len(page)
    cutover = floor_dt if floor_dt is not None else since_dt
    missing = [r for r in extra_refs if r not in seen_refs]
    if missing:
        by_refs = getattr(history_reader, 'list_sessions_by_refs', None)
        if callable(by_refs):
            for s in by_refs(missing):
                if s.source_ref not in seen_refs:
                    seen_refs.add(s.source_ref)
                    summaries.append(s)
        else:
            for r in missing:
                sess = history_reader.get_session(r)
                if sess is not None and sess.summary.source_ref not in seen_refs:
                    seen_refs.add(sess.summary.source_ref)
                    summaries.append(sess.summary)
    eligible = [(s, dt) for s in summaries if (dt := _try_parse_utc(getattr(s, 'created_at', ''))) and dt >= cutover]
    return eligible, len(summaries), len(summaries) - len(eligible)


def _session_readiness(sess, summ: HistorySessionSummary, created_dt: datetime) -> tuple[bool, datetime]:
    if str(summ.source_ref).startswith('archive:'):
        return True, created_dt
    if sess is None or not sess.records:
        return False, created_dt
    last_dt = created_dt
    for rec in sess.records:
        raw = rec.raw_event if isinstance(rec.raw_event, dict) else {}
        for key in ('recorded_at', 'timestamp', 'created_at', 'ts'):
            cand = _try_parse_utc(raw.get(key))
            if cand is not None and cand > last_dt:
                last_dt = cand
                break
    return False, last_dt


def _advance_source(conn, scheduler, reader, owner, version, source, predecessors, now):
    """The claim is durable before parsing. Candidate, segment and completion share one transaction."""
    family_lock = 'live-work:' + owner + ':' + version + ':' + source.family
    if not conn.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',(family_lock,)).fetchone()[0]:
        return {'status':'busy'}
    try:
        if source.native_upload:
            # Another authorized worker may have committed an earlier version since selection.
            predecessors = [*predecessors, *conn.execute("""SELECT native_bytes,native_sha256,last_event_index
                FROM pipeline_live_source_checkpoints WHERE owner_id=%s AND pipeline_version=%s AND family=%s
                AND native_sha256 IS NOT NULL AND last_event_index IS NOT NULL""",
                (owner,version,source.family)).fetchall()]
        if not live_sources.claim(conn,owner,version,source):
            return {'status':'already_processed'}
        summ = source.summary

        def process():
            session = reader.get_session(summ.source_ref)
            if session is None or not session.records:
                return {'status':'errors'}
            loaded = session.summary
            if (loaded.source_ref != summ.source_ref or loaded.session_id != summ.session_id or
                    loaded.library != 'personal' or (loaded.history_owner_id is not None and loaded.history_owner_id != owner)):
                return {'status':'errors'}
            if source.native_upload and (not session.raw_bytes or sha256(session.raw_bytes).hexdigest()!=source.version):
                return {'status':'errors'}
            previous = live_sources.previous_index(session.raw_bytes, predecessors) if source.native_upload else (
                -1 if source.immutable and summ.source_digest else None)
            is_closed, last = _session_readiness(session,summ,source.created)
            progress = {}
            use_session = getattr(reader,'use_loaded_session',None)
            with use_session(session) if use_session else nullcontext():
                result = scheduler.process_session_if_ready(conn,summ.source_ref,is_closed=is_closed,last_message_at=last,
                    now=now,session=session,previous_event_index=previous,progress=progress)
            live_sources.complete(conn,owner,version,source,result,session,progress)
            return result

        return run_source_transaction(conn, process)
    finally:
        conn.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))',(family_lock,))


def run_live_pipeline_tick(
    conn, *, history_reader: HistoryReader, since: str, owner_id: str | None = None,
    policy: ProductPolicy | None = None, limit: int = 30, now: datetime | None = None,
    flash_model: str = 'deepseek-v4-flash', strong_model: str = 'deepseek-chat', judge_model: str = DEFAULT_JUDGE_MODEL,
    flash_transport: Callable[..., dict[str, Any]] | None = None,
    strong_transport: Callable[..., dict[str, Any]] | None = None,
    judge_transport: Callable[..., dict[str, Any]] | None = None,
    embedder: Any = None, data_dir: Path | None = None, ticket_secret: bytes | str = b'stage3-pipeline-secret',
    budget: BudgetConfig | None = None, pipeline_version: str = DEFAULT_PIPELINE_VERSION, drain_deferred: bool = True,
    completed_habit_scan: dict[str, int] | None = None,
    deadline: float | None = None,
    full_rescan: bool = False,
) -> dict[str, Any]:
    """Run one bounded live-track extraction tick for sessions at or after cutover floor."""
    since_dt = parse_utc_timestamp(since)
    active_policy = policy if policy is not None else load_policy()
    if not active_policy.valid or not active_policy.experience_pipeline_enabled:
        return {'status': 'disabled', 'llm_calls': 0}

    owner = resolve_owner_id(conn, owner_id)
    max_per_tick = max(1, int(limit))
    scan_since_dt, scan_mode = _effective_scan_since(conn, owner, since_dt, full_rescan=full_rescan)
    extra_refs = _unresolved_source_refs(conn, owner, pipeline_version, drain_deferred=drain_deferred)
    eligible, scanned_cnt, skipped_pre = _scan_since_cutover(
        history_reader, since_dt=scan_since_dt, floor_dt=since_dt, extra_refs=extra_refs,
    )
    if not eligible:
        out_idle = _empty_summary('idle', since_dt.isoformat(), scanned_cnt, skipped_pre, 0)
        out_idle.update(scan_mode=scan_mode, effective_since=scan_since_dt.isoformat())
        return out_idle

    habit_scan = completed_habit_scan
    if habit_scan is None:
        habit_scan = personal_habits.scan_live(conn, owner, history_reader, [s for s, _ in eligible], max_per_tick)
    waiting, skipped, large = live_sources.worklist(conn,owner,pipeline_version,eligible,
        require_size=getattr(history_reader,'requires_known_archive_size',False),retry_deferred=drain_deferred)
    summary = _empty_summary('completed', since_dt.isoformat(), scanned_cnt, skipped_pre, 0)
    summary.update(habit_scan=habit_scan, already_processed=skipped, deferred_size=large,
                   scan_mode=scan_mode, effective_since=scan_since_dt.isoformat())
    if not waiting:
        # Oversized (`large`) sources are already persisted in
        # `pipeline_live_source_checkpoints` with status='deferred_size' and
        # re-selected via `_unresolved_source_refs`, so they must not stall
        # the live scan watermark for normal archives.
        _save_watermark(
            conn, owner,
            max(dt for _, dt in eligible),
            max((_archive_num(s.source_ref) for s, _ in eligible), default=0),
        )
        return summary
    f_tr, s_tr, j_tr = _resolve_transports(
        flash_model, strong_model, judge_model, flash_transport, strong_transport, judge_transport,
    )
    raw_mode = active_policy.experience_gate_mode
    gate_mode: str | dict[str, str] = raw_mode if isinstance(raw_mode, (str, dict)) else 'review'
    owned_embedder = _LazyEmbedder(data_dir=data_dir) if embedder is None else None
    scheduler = PipelineScheduler(
        history_reader=history_reader, policy=active_policy, owner_id=owner,
        flash_model=flash_model, strong_model=strong_model, judge_model=judge_model,
        flash_transport=f_tr, strong_transport=s_tr, judge_transport=j_tr,
        embedder=owned_embedder if owned_embedder is not None else embedder,
        pipeline_version=pipeline_version, track='live', ticket_secret=ticket_secret, budget=budget, gate_mode=gate_mode,
    )
    tick_now = now or datetime.now(timezone.utc)
    max_call_before = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM llm_calls WHERE track = 'live' AND is_shadow = false").fetchone()[0])

    def _record(res: dict[str, Any]) -> None:
        st = str(res.get('status') or '')
        if st:
            summary[st if st in _SUMMARY_KEYS else 'errors'] += 1
        summary['proposals'] += int(res.get('proposals') or 0)

    incomplete_dts: list[datetime] = []
    try:
        byte_count = 0
        work_done = 0
        expires = deadline if deadline is not None else time.monotonic()+8*60
        for idx, (source, predecessors) in enumerate(waiting):
            if summary['processed'] >= max_per_tick or time.monotonic() >= expires:
                incomplete_dts.extend(s.created for s, _ in waiting[idx:])
                break
            size = source.summary.source_bytes or 0
            large_source = size > live_sources.NORMAL_SOURCE_BYTES
            if large_source and (work_done or expires-time.monotonic() < live_sources.LARGE_START_SECONDS):
                incomplete_dts.append(source.created)
                continue
            if not large_source and byte_count + size > live_sources.MAX_TICK_BYTES:
                incomplete_dts.extend(s.created for s, _ in waiting[idx:])
                break
            byte_count += size
            try:
                res = _advance_source(conn,scheduler,history_reader,owner,pipeline_version,source,predecessors,tick_now)
            except (BudgetDeferred, DeadlockDetected):
                res = {'status': 'deferred'}
            except Exception as exc:
                logging.warning('Live source processing failed (%s)', type(exc).__name__)
                res = {'status': 'errors'}
            summary['processed'] += 1
            if res['status'] != 'already_processed':
                work_done += 1
            else:
                byte_count = max(0, byte_count - size)
            if res['status'] in ('deferred', 'active_wait', 'errors', 'busy'):
                incomplete_dts.append(source.created)
            if res['status']!='busy':
                _record(res)
            if large_source:
                incomplete_dts.extend(s.created for s, _ in waiting[idx + 1:])
                break
        usage = conn.execute(
            "SELECT COUNT(*)::int, COALESCE(SUM(input_tokens + output_tokens), 0)::int FROM llm_calls "
            "WHERE track = 'live' AND is_shadow = false AND id > %s", (max_call_before,),
        ).fetchone()
        summary['llm_calls'] = int(usage[0] or 0) if usage else 0
        summary['tokens_spent'] = int(usage[1] or 0) if usage else 0
        if summary['llm_calls'] > 0 or summary['proposals'] > 0:
            evaluate_circuit_breaker(conn, owner_id=owner, track='live')
        max_dt = max(dt for _, dt in eligible)
        max_aid = max((_archive_num(s.source_ref) for s, _ in eligible), default=0)
        if not incomplete_dts:
            _save_watermark(conn, owner, max_dt, max_aid)
        else:
            safe_dt = min(incomplete_dts) - timedelta(seconds=1)
            if safe_dt > scan_since_dt:
                _save_watermark(conn, owner, safe_dt, 0)
    finally:
        if owned_embedder is not None:
            owned_embedder.close()
    return summary


def _open_target_history_reader(
    target: OwnerHistoryTarget,
    *,
    default_data_dir: Path,
    cand_env: str,
    policy: ProductPolicy,
) -> HistoryReader:
    target_dir = target.data_dir or default_data_dir
    if cand_env:
        cand_path = Path(cand_env).expanduser()
    else:
        cand_path = target_dir / 'candidate.db'
    kwargs: dict[str, Any] = {
        'candidate_db': cand_path if cand_path.is_file() else None,
        'library': 'personal',
        'policy': policy,
    }
    try:
        params = inspect.signature(open_history_reader).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw or 'owner_id' in params:
        kwargs['owner_id'] = target.owner_id
    if accepts_var_kw or 'pg_dbname' in params:
        kwargs['pg_dbname'] = target.pg_dbname
    return open_history_reader(target_dir, **kwargs)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for scheduled Stage 3 live pipeline ticks."""
    parser = argparse.ArgumentParser(description='Stage 3 live pipeline periodic tick worker')
    parser.add_argument('--since', required=True, help='UTC cutover floor timestamp (ISO-8601 or YYYY-MM-DD HH:MM:SS)')
    parser.add_argument('--limit', type=int, default=30, help='Maximum active sessions to process per tick')
    parser.add_argument('--habits-only', action='store_true', help='Check repeated user corrections without running model extraction')
    parser.add_argument('--full-rescan', action='store_true', help='Ignore scan watermark and scan all sessions since --since')
    parser.add_argument('--owner-id', default=None, help='Optional single owner_id; defaults to all enabled owners')
    parser.add_argument('--data-dir', default='~/.claude/evolvmem', help='EvolvMem data directory')
    args = parser.parse_args(list(argv) if argv is not None else None)

    deadline = time.monotonic()+8*60
    since_dt = parse_utc_timestamp(args.since)
    policy = load_policy()
    if not policy.valid or not policy.experience_pipeline_enabled:
        print(json.dumps({'status': 'disabled', 'llm_calls': 0}, ensure_ascii=False))
        return 0

    data_dir = Path(args.data_dir).expanduser()
    cand_env = (os.environ.get('EVOLVMEM_HISTORY_CANDIDATE_DB') or '').strip()
    settings = load_pg_experience_settings()
    targets: list[OwnerHistoryTarget] = []
    habit_scans: dict[str, dict[str, Any]] = {}
    # Commit each checked chat before the existing extraction job. A later
    # transport failure or systemd timeout cannot discard habit observations.
    try:
        with open_experience_conn(settings, role='coordinator') as habit_db:
            habit_db.commit()
            habit_db.autocommit = True
            targets = discover_enabled_owners(
                habit_db,
                explicit_owner_id=args.owner_id,
                default_data_dir=data_dir,
                fallback_owner_resolver=resolve_owner_id,
            )
            for target in targets:
                try:
                    reader = _open_target_history_reader(target, default_data_dir=data_dir, cand_env=cand_env, policy=policy)
                    habit_since_dt, _ = _effective_scan_since(habit_db, target.owner_id, since_dt, full_rescan=args.full_rescan)
                    habit_scans[target.owner_id] = personal_habits.scan_recent(
                        habit_db, target.owner_id, reader, habit_since_dt.isoformat(), args.limit,
                    )
                except Exception:
                    logging.exception('Personal habit scan unavailable for owner %s', target.owner_id)
                    habit_scans[target.owner_id] = {'scanned': 0, 'errors': 1}
    except Exception:
        logging.exception('Personal habit scan unavailable')
        fallback_owner = resolve_owner_id(None, args.owner_id or os.environ.get('EVOLVMEM_CONSOLE_OWNER_ID')) if args.owner_id else (os.environ.get('EVOLVMEM_CONSOLE_OWNER_ID') or '')
        if fallback_owner:
            habit_scans[fallback_owner] = {'scanned': 0, 'errors': 1}

    if len(targets) <= 1:
        sole_scan = next(iter(habit_scans.values()), {'scanned': 0, 'errors': 1})
        print(json.dumps({'habit_scan': sole_scan, 'llm_calls': 0}), file=sys.stdout if args.habits_only else sys.stderr, flush=True)
        if args.habits_only:
            return 1 if sole_scan.get('errors') else 0
    else:
        print(
            json.dumps({'mode': 'multi_owner', 'owners_total': len(targets), 'habit_scans': habit_scans, 'llm_calls': 0}, ensure_ascii=False),
            file=sys.stdout if args.habits_only else sys.stderr,
            flush=True,
        )
        if args.habits_only:
            return 1 if any(s.get('errors') for s in habit_scans.values()) else 0

    with open_experience_conn(settings, role='coordinator') as conn:
        conn.commit()
        conn.autocommit = True
        if not targets:
            targets = discover_enabled_owners(
                conn,
                explicit_owner_id=args.owner_id,
                default_data_dir=data_dir,
                fallback_owner_resolver=resolve_owner_id,
            )
        flash_model, strong_model, judge_model = configured_pipeline_models()
        if len(targets) == 1:
            target = targets[0]
            reader = _open_target_history_reader(target, default_data_dir=data_dir, cand_env=cand_env, policy=policy)
            result = run_live_pipeline_tick(
                conn, history_reader=reader, since=since_dt.isoformat(), owner_id=target.owner_id, policy=policy,
                limit=args.limit, flash_model=flash_model, strong_model=strong_model, judge_model=judge_model,
                data_dir=target.data_dir or data_dir, ticket_secret=settings.ticket_secret,
                completed_habit_scan=habit_scans.get(target.owner_id),
                deadline=deadline, full_rescan=args.full_rescan,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0

        results: dict[str, dict[str, Any]] = {}
        for target in targets:
            if deadline - time.monotonic() < 20:
                break
            try:
                reader = _open_target_history_reader(target, default_data_dir=data_dir, cand_env=cand_env, policy=policy)
                results[target.owner_id] = run_live_pipeline_tick(
                    conn, history_reader=reader, since=since_dt.isoformat(), owner_id=target.owner_id, policy=policy,
                    limit=args.limit, flash_model=flash_model, strong_model=strong_model, judge_model=judge_model,
                    data_dir=target.data_dir or data_dir, ticket_secret=settings.ticket_secret,
                    completed_habit_scan=habit_scans.get(target.owner_id),
                    deadline=deadline, full_rescan=args.full_rescan,
                )
            except Exception as exc:
                logging.exception('Live pipeline failed for owner %s', target.owner_id)
                results[target.owner_id] = {'status': 'error', 'error': f'{type(exc).__name__}: {exc}'}

        aggregated = {
            'mode': 'multi_owner',
            'owners_total': len(targets),
            'owners_processed': len(results),
            'processed': sum(int(r.get('processed') or 0) for r in results.values()),
            'proposals': sum(int(r.get('proposals') or 0) for r in results.values()),
            'llm_calls': sum(int(r.get('llm_calls') or 0) for r in results.values()),
            'tokens_spent': sum(int(r.get('tokens_spent') or 0) for r in results.values()),
            'results': results,
        }
        print(json.dumps(aggregated, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
