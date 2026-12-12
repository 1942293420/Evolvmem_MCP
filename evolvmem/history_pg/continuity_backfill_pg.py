"""Deterministic (0 LLM) PG continuity backfill from 0600 CAS archives."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any
import uuid

from psycopg.rows import dict_row

from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, open_native_archive
from evolvmem.history_pg.native_projection import DIALOGUE, OUTCOME, antigravity_messages, dsh_messages, iter_records
from evolvmem.history_pg.codex_history import CodexThreadHistory
from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool, load_pg_history_config
from evolvmem.history_pg.live_history_sync import _is_preamble, sync_pending_live_history
from html import unescape
import re
from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, source_format, workspace_details

_TERMINAL_ARCHIVE_ERRORS = frozenset({"subagent_session", "session_mismatch", "invalid_archive_identity"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _project_from_details(declared: str, cwd: str) -> str:
    if declared and declared.strip():
        return declared.strip()[:128]
    if cwd and cwd.strip():
        tail = Path(cwd.replace("\\", "/")).name.strip()
        if tail:
            return tail[:128]
    return "general"


def _request_excerpt(content: str) -> str:
    text = content.strip()
    if _is_preamble("user", text) or text.startswith(("<skill>", "<external_codex_apps_", "<subagent_notification>")):
        return ""
    if text.startswith("# Files mentioned by the user:"):
        _, marker, request = text.partition("## My request:")
        text = request if marker else ""
    text = re.sub(r"<image\b[^>]*>.*?</image>", "", text, flags=re.S)
    return " ".join(unescape(text).split())[:160]


def _source_summary(native, session_id, fmt):
    from evolvmem.codex_transcript import dialogue_messages
    history = CodexThreadHistory(session_id)
    if source_format(fmt) == CODEX_FORMAT:
        selection = {**DIALOGUE, 'payload': {**DIALOGUE['payload'], 'output': OUTCOME['payload']['output']}}
        def codex_messages():
            previous = None
            for _, _, _, row in iter_records(native, selection, require_complete=True):
                if not history.observe(row):
                    continue
                for msg in dialogue_messages([row]):
                    marker = (msg['role'], msg['content'])
                    if previous and previous[:2] == marker and previous[2] != row.get('type'):
                        previous = None
                        continue
                    previous = (*marker, row.get('type'))
                    yield msg
        messages = codex_messages()
    elif source_format(fmt) == ANTIGRAVITY_FORMAT:
        header, messages = antigravity_messages(native, session_id)
        det = workspace_details([header], fmt)
        if det.get('subagent'):
            raise ArchiveReadError('subagent_session')
    else:
        header, messages = dsh_messages(native, session_id)
        det = workspace_details([header], fmt)
        if det.get('subagent'):
            raise ArchiveReadError('subagent_session')
    first = last = ''
    count = 0
    for msg in messages:
        count += 1
        if msg.get('role') == 'user' and (excerpt := _request_excerpt(str(msg.get('content') or ''))):
            first, last = first or excerpt, excerpt
    if fmt == CODEX_FORMAT:
        det = history.metadata()
        if det['native_session_id'] != session_id or det['reason'] in ('subagent_session', 'session_mismatch') or det['unverified_inline_tail']:
            raise ArchiveReadError(det['reason'] if det['reason'] in ('subagent_session','session_mismatch') else 'session_mismatch')
        cwd = det['workspace_path']
    else:
        cwd = det.get('cwd') or ''
    return cwd, first or 'Session captured', last or first or 'Session captured', count


def run_continuity_backfill(
    cfg: PgHistoryConfig,
    user_id: str = "jiangli",
    *,
    limit: int = 50,
    pool: PgHistoryPool | None = None,
) -> dict[str, Any]:
    """Process pending PG uploads using 0600 CAS files with zero LLM calls."""
    pg_pool = pool or PgHistoryPool(cfg)
    dbname = cfg.resolve_user_history_db(user_id)
    processed = 0
    skipped = 0
    errors: list[str] = []

    with pg_pool.connection(dbname, role_kind="writer") as conn:
        conn.row_factory = dict_row
        pending = conn.execute(
            "SELECT u.device_id, u.session_id, u.sha256, u.project, u.declared_project, u.source_format, "
            "u.source_order, u.received_at, u.archive_id, a.payload_path, a.payload_sha256, s.manifest_sha256, s.content_sha256, s.logical_bytes "
            "FROM em_runtime.lan_session_uploads u "
            "JOIN em_runtime.session_archives a ON a.id = u.archive_id "
            "LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id "
            "WHERE u.backfill_status = 'pending' AND u.archive_id IS NOT NULL AND a.state='available' "
            "AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id) "
            "ORDER BY u.received_at ASC FOR UPDATE OF u SKIP LOCKED LIMIT %s",
            (int(limit),),
        ).fetchall()

        for row in pending:
            dev_id = row["device_id"]
            sess_id = row["session_id"]
            sha = row["sha256"]
            source = ArchiveSource(row['archive_id'], row['payload_path'], row['payload_sha256'],
                                   row['manifest_sha256'] or '', row['content_sha256'] or '', row['logical_bytes'])
            fmt = row["source_format"] or CODEX_FORMAT
            try:
                with open_native_archive(source, namespace=dbname, cas_root=cfg.cas_root,
                                         session_id=sess_id, expected_native_sha=sha) as native:
                    cwd, first_q, last_q, turn_count = _source_summary(native, sess_id, fmt)
            except (ArchiveReadError, OSError, ValueError) as exc:
                reason = exc.reason if isinstance(exc, ArchiveReadError) else 'archive_verification_failed'
                if isinstance(exc, ArchiveReadError) and reason in _TERMINAL_ARCHIVE_ERRORS:
                    with conn.transaction():
                        conn.execute(
                            "UPDATE em_runtime.lan_session_uploads SET backfill_status='skipped', backfill_result=%s "
                            "WHERE device_id=%s AND session_id=%s AND sha256=%s AND backfill_status='pending'",
                            (json.dumps({"code": "skipped", "reason": reason}, ensure_ascii=False), dev_id, sess_id, sha),
                        )
                skipped += 1
                errors.append(reason)
                continue
            proj = row["project"] or _project_from_details(row["declared_project"] or "", cwd)

            now_utc = _utc_now()
            ws_fp = hashlib.sha256(f"{dev_id}::{cwd or proj}".encode("utf-8")).hexdigest()[:32]
            ident_key = f"backfill:{dev_id}:{sess_id}:{sha[:16]}"
            l0 = f"[{proj}] {first_q}"[:200]
            l1 = f"Session {sess_id} ({turn_count} turns)\nInitial: {first_q}\nLatest: {last_q}"[:800]
            l2 = json.dumps(
                {"session_id": sess_id, "device_id": dev_id, "turns": turn_count, "source_format": fmt, "archive_id": int(row["archive_id"])},
                ensure_ascii=False,
            )

            with conn.transaction():
                conn.execute(
                    "INSERT INTO em_runtime.context_project_registry (project, status, revision, created_at, updated_at, display_name) "
                    "VALUES (%s,'active',1,%s,%s,%s) ON CONFLICT (project) DO NOTHING",
                    (proj, now_utc, now_utc, proj),
                )
                existing_ci = conn.execute("SELECT id FROM em_runtime.context_items WHERE identity_key=%s", (ident_key,)).fetchone()
                if existing_ci is None:
                    cid = int(
                        conn.execute(
                            "INSERT INTO em_runtime.context_items "
                            "(identity_key, content_type, project, scope, status, tier, tags, importance, confidence, "
                            "source_state, source_count, created_at, updated_at, experience_payload, projects, personal_general) "
                            "VALUES (%s,'session_backfill',%s,'project','active','normal','[]',6.0,0.85,'observed',1,%s,%s,'','[]',0) RETURNING id",
                            (ident_key, proj, now_utc, now_utc),
                        ).fetchone()["id"]
                    )
                else:
                    cid = int(existing_ci["id"])

                for layer_name, text in (("l0", l0), ("l1", l1), ("l2", l2)):
                    h = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    conn.execute(
                        "INSERT INTO em_runtime.context_layers (item_id, layer, content, content_hash, generator, created_at, updated_at) "
                        "VALUES (%s,%s,%s,%s,'pg_backfill_rule_v1',%s,%s) "
                        "ON CONFLICT (item_id, layer) DO UPDATE SET content=EXCLUDED.content, content_hash=EXCLUDED.content_hash, updated_at=EXCLUDED.updated_at",
                        (cid, layer_name, text, h, now_utc, now_utc),
                    )

                # A capture is an observation of one chat, never a formal checkpoint.
                # The job still journals each upload for incremental archive proofs.
                ws_id = "ws-" + uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(
                    ["chat-snapshot-v2", proj, ws_fp, sess_id], ensure_ascii=False,
                )).hex[:16]
                ws = conn.execute(
                    """INSERT INTO em_runtime.continuity_workstreams AS w
                       (id,project,workspace_fingerprint,current_context_id,checkpoint_revision,
                        state_version,status,repo_kind,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,1,1,'open','non_git',%s,%s)
                       ON CONFLICT (id) DO UPDATE SET
                         current_context_id=excluded.current_context_id,
                         checkpoint_revision=w.checkpoint_revision+1, state_version=w.state_version+1,
                         updated_at=excluded.updated_at
                       WHERE w.status='open' AND w.current_context_id<>excluded.current_context_id
                         AND w.project=excluded.project AND w.workspace_fingerprint=excluded.workspace_fingerprint
                         AND EXISTS (SELECT 1 FROM em_runtime.context_items prev
                                     WHERE prev.id=w.current_context_id AND prev.content_type='session_backfill')
                         AND NOT EXISTS (
                             SELECT 1 FROM em_runtime.lan_session_uploads old
                             JOIN em_runtime.context_items prev ON prev.id=w.current_context_id
                             WHERE old.device_id=%s AND old.session_id=%s
                               AND prev.identity_key='backfill:'||old.device_id||':'||old.session_id||':'||left(old.sha256,16)
                               AND COALESCE(old.source_order>%s,old.received_at>%s))
                         AND NOT EXISTS (SELECT 1 FROM em_runtime.context_items checkpoint
                                         WHERE checkpoint.identity_key='continuity:'||w.id)
                       RETURNING checkpoint_revision""",
                    (ws_id, proj, ws_fp, cid, now_utc, now_utc, dev_id, sess_id,
                     row["source_order"], row["received_at"]),
                ).fetchone()
                if not ws:  # replay, or a user promoted this particular snapshot to a formal task
                    ws = conn.execute(
                        "SELECT checkpoint_revision FROM em_runtime.continuity_workstreams WHERE id=%s",
                        (ws_id,),
                    ).fetchone()
                after_rev = int(ws["checkpoint_revision"])

                conn.execute(
                    "INSERT INTO em_runtime.lan_session_backfills (device_id, session_id, applied_revision, workstream_id) "
                    "VALUES (%s,%s,%s,%s) ON CONFLICT (device_id, session_id) DO UPDATE SET applied_revision=EXCLUDED.applied_revision, workstream_id=EXCLUDED.workstream_id",
                    (dev_id, sess_id, after_rev, ws_id),
                )
                bf_res = json.dumps({"workstream_id": ws_id, "context_id": cid, "turns": turn_count, "llm_calls": 0}, ensure_ascii=False)
                conn.execute(
                    "UPDATE em_runtime.lan_session_uploads SET backfill_status='completed', backfill_result=%s, project=COALESCE(NULLIF(project,''), %s) "
                    "WHERE device_id=%s AND session_id=%s AND sha256=%s",
                    (bf_res, proj, dev_id, sess_id, sha),
                )
                conn.execute(
                    "INSERT INTO em_runtime.lan_memory_revision (id, revision) VALUES (1, 1) "
                    "ON CONFLICT (id) DO UPDATE SET revision = em_runtime.lan_memory_revision.revision + 1"
                )
                conn.execute(
                    "INSERT INTO em_runtime.cutover_write_journal (library_key, request_id, actor_id, op_type, target_table, target_key, payload) "
                    "VALUES (%s,%s,%s,'continuity_backfill','em_runtime.lan_session_backfills',%s,%s::jsonb) ON CONFLICT DO NOTHING",
                    (
                        user_id,
                        f"backfill-{sha[:16]}",
                        user_id,
                        f"{dev_id}:{sess_id}",
                        json.dumps(
                            {
                                "device_id": dev_id, "session_id": sess_id, "sha256": sha,
                                "workstream_id": ws_id, "context_id": cid, "applied_revision": after_rev, "project": proj,
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
                processed += 1

    try:
        hist_sync = sync_pending_live_history(cfg, user_id, limit=max(100, int(limit)), pool=pg_pool)
    except Exception as exc:
        hist_sync = {"synced": 0, "skipped": 0, "errors": [type(exc).__name__]}

    maintenance: dict[str, Any] = {"expired_incomplete": 0, "pruned_write_requests": 0}
    try:
        import time as _time
        cutoff_incomplete = _time.time() - 86400.0
        with pg_pool.connection(dbname, role_kind="writer") as mconn:
            with mconn.transaction():
                cur_exp = mconn.execute(
                    "UPDATE em_runtime.lan_session_uploads "
                    "SET backfill_status='expired_incomplete', "
                    "    backfill_result=COALESCE(NULLIF(backfill_result,''), '{\"code\":\"expired_incomplete\"}') "
                    "WHERE backfill_status='pending' AND received_bytes < total_bytes AND received_at < %s",
                    (cutoff_incomplete,),
                )
                maintenance["expired_incomplete"] = max(0, int(cur_exp.rowcount or 0))
                cur_prn = mconn.execute(
                    "DELETE FROM em_runtime.lan_write_requests WHERE ctid IN ("
                    "  SELECT ctid FROM em_runtime.lan_write_requests "
                    "  WHERE tool = 'session_archive_upload' "
                    "    AND created_at::timestamptz < now() - interval '14 days' "
                    "  LIMIT 2000"
                    ")"
                )
                maintenance["pruned_write_requests"] = max(0, int(cur_prn.rowcount or 0))
    except Exception as exc:
        maintenance["error"] = type(exc).__name__

    hist_embed: dict[str, Any] = {}
    try:
        from evolvmem.history_pg.history_embed_sync import sync_history_embeddings

        hist_embed = sync_history_embeddings(
            cfg, user_id, projects_limit=16, blocks_limit=24, messages_limit=48, pool=pg_pool, max_seconds=12.0,
        )
    except Exception as exc:
        hist_embed = {"ok": False, "error": type(exc).__name__}

    return {
        "ok": True,
        "processed": processed,
        "skipped": skipped,
        "errors": errors,
        "history_synced": hist_sync,
        "history_embeddings": hist_embed,
        "maintenance": maintenance,
        "llm_usage": {"calls": 0, "tokens": 0},
    }


def main(argv: list[str] | None = None) -> int:
    from evolvmem.product_policy import load_policy

    ap = argparse.ArgumentParser()
    ap.add_argument("--pg-config", default="")
    ap.add_argument("--user", "--user-id", dest="user", default="jiangli")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--log-file", default="")
    args = ap.parse_args(argv)
    if not load_policy().history_pg_enabled:
        return 0
    cfg = load_pg_history_config(args.pg_config or None)
    out = run_continuity_backfill(cfg, args.user, limit=args.limit)
    line = json.dumps(out, ensure_ascii=False)
    if args.log_file:
        lp = Path(args.log_file).expanduser()
        lp.parent.mkdir(parents=True, exist_ok=True)
        with lp.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
