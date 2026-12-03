"""Web Console v2 Overview (M1), Pipeline/Backfill (M4), History (M5), Evolution (M6-M8), and Control (M9)."""
from __future__ import annotations

import re
from urllib.parse import quote
from typing import Any

from evolvmem.experience_v2.control.reputation_policy import ReputationPolicyConfig
from evolvmem.experience_v2 import effect_metrics
from evolvmem.experience_v2 import personal_habits
from evolvmem.experience_v2 import handbook
from evolvmem.experience_v2.gate import category_policy
from evolvmem.experience_v2.gate.review_inbox import review_counts_by_track
from evolvmem.experience_v2.interception_store import query_interception_funnel
from evolvmem.history_pg.history_web_pg import dispatch_pg_history_api
from evolvmem.history_pg.history_images import public_attachments
from evolvmem.web_v2.api_experiences import (
    fetch_session_deliveries_for_history,
    fetch_session_recall_summaries_for_history,
)
from evolvmem.web_v2.api_pitfall_events import latest_events
from evolvmem.web_v2.api_registration_requests import (
    approve_registration_request,
    list_admin_registration_requests,
    reject_registration_request,
)
from evolvmem.web_v2.api_team_access import (
    cleanup_colleague_resources,
    ensure_user_history_db,
    get_team_access_snapshot,
    issue_mcp_token,
    provision_colleague,
    resolve_team_paths,
    revoke_mcp_token,
)
from evolvmem.web_v2.common import (
    V2ApiError,
    iso,
    jval,
    open_exp_pg,
    parse_bool_flag,
    can_inspect_owner_ops,
    resolve_actor_and_library,
    resolve_shadow_mode,
)

_HISTORY_BLOCK_ID_RE = re.compile(r'^[A-Za-z0-9._-]+$')


def _valid_project_key(proj: str) -> bool:
    return bool(proj) and len(proj) <= 256 and '/' not in proj and '..' not in proj and '\x00' not in proj


def _safe_policy_dict(policy: Any) -> dict[str, Any]:
    if hasattr(policy, 'as_dict'):
        return dict(policy.as_dict())
    return {
        'console_enabled': bool(getattr(policy, 'console_enabled', True)),
        'experience_v2_enabled': bool(getattr(policy, 'experience_v2_enabled', False)),
        'experience_backfill_enabled': bool(getattr(policy, 'experience_backfill_enabled', False)),
        'ai_processing_enabled': bool(getattr(policy, 'ai_processing_enabled', False)),
        'shadow_mode': resolve_shadow_mode(policy),
    }


def _model_reputation_rollup(conn, owner_id: str) -> list[dict[str, Any]]:
    cfg = ReputationPolicyConfig()
    rows = conn.execute(
        """
        SELECT COALESCE(p.agent_client, 'unknown'),
               COALESCE(p.model, 'unknown'),
               COUNT(*)::int,
               COUNT(*) FILTER (WHERE p.state = 'accepted')::int,
               COUNT(*) FILTER (WHERE p.state = 'rejected')::int,
               COUNT(*) FILTER (WHERE p.state = 'merged')::int,
               COUNT(*) FILTER (WHERE p.state = 'quarantined')::int,
               COUNT(*) FILTER (WHERE r.user_verdict IN ('accept', 'rescue', 'edit_accept'))::int,
               COUNT(*) FILTER (WHERE r.user_verdict = 'reject')::int
        FROM experience_proposals p
        LEFT JOIN review_decisions r ON r.proposal_uid = p.uid AND r.owner_id = p.owner_id
        WHERE p.owner_id = %s
        GROUP BY 1, 2
        ORDER BY 3 DESC, 1 ASC, 2 ASC
        LIMIT 30
        """,
        (owner_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for client, model, total, acc, rej, mrg, quar, u_acc, u_rej in rows:
        tier, base_quota = cfg.model_tiers.get((str(client).lower(), str(model).lower()), (cfg.default_tier, cfg.default_quota_per_session))
        evaluated = int(acc) + int(rej)
        rate = round(int(acc) / evaluated, 4) if evaluated else None
        alert = None
        eff_quota = base_quota
        if evaluated >= cfg.min_evaluated_samples and rate is not None:
            if rate < cfg.low_acceptance_threshold:
                alert = 'low_acceptance_rate'
                eff_quota = 0
            elif rate > cfg.high_acceptance_threshold:
                eff_quota = base_quota + cfg.boost_bonus_quota
        out.append({
            'agent_client': client,
            'model': model,
            'tier': tier,
            'base_quota': base_quota,
            'effective_quota': eff_quota,
            'proposed': int(total),
            'accepted': int(acc),
            'rejected': int(rej),
            'merged': int(mrg),
            'quarantined': int(quar),
            'human_approved': int(u_acc),
            'human_rejected': int(u_rej),
            'acceptance_rate': rate,
            'alert': alert,
        })
    return out


def get_overview(console: Any, policy: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    inspect = str(params.get('inspect') or '') == '1'
    actor, owner_id, is_owner, _lib, me = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=False, inspect=inspect,
    )
    can_read_exp = is_owner or bool(_lib.get('can_read_experience'))
    can_ops = can_inspect_owner_ops(actor, is_owner, _lib, inspect=inspect)
    active_cnt = 0
    probation_cnt = 0
    retired_cnt = 0
    active_habits_cnt = 0
    category_counts: dict[str, int] = {
        '系统环境经验': 0,
        '业务经验': 0,
        '前端经验': 0,
        '数据经验': 0,
    }
    overview_notes: list[dict[str, Any]] = []
    pending_live = 0
    pending_backfill = 0
    promoted_groups = 0
    circuits: list[dict[str, Any]] = []
    recent_events: list[dict[str, Any]] = []
    reputation: list[dict[str, Any]] = []
    funnel = None

    if can_read_exp:
        with open_exp_pg(role='coordinator' if can_ops else 'reader') as (_settings, conn):
            notes_row = conn.execute(
                """
                SELECT COUNT(*) FILTER (WHERE status = 'active' AND deleted_at IS NULL)::int,
                       COUNT(*) FILTER (WHERE status = 'challenger' AND deleted_at IS NULL)::int,
                       COUNT(*) FILTER (WHERE status = 'retired')::int,
                       COUNT(*) FILTER (WHERE status = 'active' AND deleted_at IS NULL AND kind = 'habit')::int
                FROM experience_notes
                WHERE owner_id = %s
                """,
                (owner_id,),
            ).fetchone()
            active_cnt = int(notes_row[0]) if notes_row else 0
            probation_cnt = int(notes_row[1]) if (notes_row and can_ops) else 0
            retired_cnt = int(notes_row[2]) if (notes_row and can_ops) else 0
            active_habits_cnt = int(notes_row[3]) if notes_row else 0

            for cat, cnt in conn.execute(
                """
                SELECT category, COUNT(*)::int
                FROM experience_notes
                WHERE owner_id = %s AND status = 'active' AND deleted_at IS NULL
                GROUP BY category
                """,
                (owner_id,),
            ).fetchall():
                category_counts[str(cat)] = int(cnt)

            overview_notes = [
                {
                    'id': r[0], 'category': r[1], 'kind': r[2] or 'pitfall',
                    'problem': r[3], 'reusable_experience': r[4] or '',
                    'stability': r[5], 'pinned': bool(r[6]), 'status': r[7],
                    'updated_at': iso(r[8]),
                }
                for r in conn.execute(
                    """
                    SELECT id, category, kind, problem, reusable_experience,
                           stability, pinned, status, updated_at
                    FROM experience_notes
                    WHERE owner_id = %s AND status = 'active' AND deleted_at IS NULL
                    ORDER BY pinned DESC, importance DESC, updated_at DESC
                    LIMIT 12
                    """,
                    (owner_id,),
                ).fetchall()
            ]

            if can_ops:
                counts = review_counts_by_track(conn, owner_id)
                pending_live = counts['live']
                pending_backfill = counts['backfill']
                pg_row = conn.execute(
                    """
                    SELECT COUNT(*)::int
                    FROM category_gate_policy
                    WHERE owner_id = %s AND mode IN ('partial', 'auto')
                    """,
                    (owner_id,),
                ).fetchone()
                promoted_groups = int(pg_row[0]) if pg_row else 0
                circuits = [
                    {'track': c[0], 'paused': bool(c[1]), 'pause_reason': c[2] or '', 'updated_at': iso(c[3])}
                    for c in conn.execute(
                        """
                        SELECT track, paused, pause_reason, updated_at
                        FROM pipeline_circuit_state
                        WHERE owner_id = %s
                        ORDER BY track ASC
                        """,
                        (owner_id,),
                    ).fetchall()
                ]
                recent_events = [
                    {
                        'seq': int(e[0]), 'action': e[1], 'note_id': e[2],
                        'agent_client': e[3] or '', 'model': e[4] or '', 'created_at': iso(e[5]),
                    }
                    for e in conn.execute(
                        """
                        SELECT seq, action, note_id, agent_client, model, created_at
                        FROM experience_events
                        WHERE owner_id = %s
                        ORDER BY seq DESC LIMIT 12
                        """,
                        (owner_id,),
                    ).fetchall()
                ]
                reputation = _model_reputation_rollup(conn, owner_id)
                funnel = query_interception_funnel(conn, owner_id=owner_id)

    pending_reg_count = 0
    if actor.get('is_admin') and is_owner:
        pg_store = getattr(console, '_pg_store', None)
        if pg_store is not None and hasattr(pg_store, 'list_registration_requests'):
            try:
                pending_reg_count = len(pg_store.list_registration_requests(console._expected_owner_id, status='pending'))
            except Exception:
                pending_reg_count = 0

    return {
        'ok': True,
        'current_user': actor,
        'owner_id': owner_id,
        'is_owner': is_owner,
        'can_inspect_owner_ops': can_ops,
        'experience_restricted': not can_read_exp,
        'library_meta': {
            'id': owner_id,
            'display_name': _lib.get('display_name') or owner_id,
            'can_read_history': bool(is_owner or _lib.get('can_read_history')),
            'can_read_experience': bool(can_read_exp),
        },
        'libraries': me.get('libraries') or [],
        'policy': _safe_policy_dict(policy),
        'metrics': {
            'active_notes': active_cnt,
            'probation_notes': probation_cnt,
            'retired_notes': retired_cnt,
            'active_habits': active_habits_cnt,
            'promoted_groups': promoted_groups if can_ops else None,
            'pending_live': pending_live if can_ops else None,
            'pending_backfill': pending_backfill if can_ops else None,
            'pending_registration_count': pending_reg_count if (actor.get('is_admin') and is_owner) else 0,
            'intercepted_total': (funnel or {}).get('total_intercepted', 0),
            'rescued_total': (funnel or {}).get('rescued_total', 0),
        },
        'category_counts': category_counts,
        'overview_notes': overview_notes,
        'model_reputation': reputation,
        'interception_funnel': funnel,
        'circuits': circuits,
        'recent_events': recent_events,
    }


def get_pipeline(console: Any, policy: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    inspect = str(params.get('inspect') or '') == '1'
    actor, owner_id, is_owner, _lib, _me = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=True, inspect=inspect,
    )
    can_ops = can_inspect_owner_ops(actor, is_owner, _lib, inspect=inspect)
    if not can_ops:
        raise V2ApiError('owner_only_pipeline', 403)

    with open_exp_pg(role='coordinator') as (_settings, conn):
        circuits = [
            {'track': r[0], 'paused': bool(r[1]), 'pause_reason': r[2] or '', 'updated_at': iso(r[3])}
            for r in conn.execute(
                'SELECT track, paused, pause_reason, updated_at FROM pipeline_circuit_state WHERE owner_id = %s ORDER BY track',
                (owner_id,),
            ).fetchall()
        ]
        segments = [
            {
                'track': r[0], 'session_id': r[1], 'segment_hash': r[2],
                'pipeline_version': r[3], 'status': r[4], 'moments_count': int(r[5]),
                'error_code': r[6] or '', 'last_event_index': int(r[7]), 'updated_at': iso(r[8]),
            }
            for r in conn.execute(
                """
                SELECT track, session_id, segment_hash, pipeline_version, status,
                       moments_count, error_code, last_event_index, updated_at
                FROM pipeline_segment_runs
                WHERE owner_id = %s
                ORDER BY updated_at DESC LIMIT 60
                """,
                (owner_id,),
            ).fetchall()
        ]
        llm_usage = [
            {
                'track': r[0], 'stage': r[1], 'model': r[2], 'calls': int(r[3]),
                'input_tokens': int(r[4]), 'output_tokens': int(r[5]), 'cost_estimate': round(float(r[6]), 6),
            }
            for r in conn.execute(
                """
                SELECT c.track, c.stage, c.model, COUNT(*)::int,
                       COALESCE(SUM(c.input_tokens), 0)::int,
                       COALESCE(SUM(c.output_tokens), 0)::int,
                       COALESCE(SUM(c.cost_estimate), 0)::float
                FROM llm_calls c
                WHERE c.is_shadow = false AND (
                    EXISTS (SELECT 1 FROM experience_proposals p WHERE p.owner_id = %s AND p.uid = c.proposal_uid)
                    OR EXISTS (SELECT 1 FROM pipeline_segment_runs s WHERE s.owner_id = %s AND s.session_id = c.session_id)
                )
                GROUP BY c.track, c.stage, c.model
                ORDER BY c.track ASC, c.stage ASC
                """,
                (owner_id, owner_id),
            ).fetchall()
        ]
        cursors = [
            {
                'scope_kind': r[0], 'scope_value': r[1], 'is_shadow': bool(r[2]),
                'last_created_at': iso(r[3]), 'last_source_ref': r[4],
                'processed_count': int(r[5]), 'completed': bool(r[6]), 'updated_at': iso(r[7]),
            }
            for r in conn.execute(
                """
                SELECT scope_kind, scope_value, is_shadow, last_created_at,
                       last_source_ref, processed_count, completed, updated_at
                FROM backfill_cursors WHERE owner_id = %s ORDER BY updated_at DESC LIMIT 30
                """,
                (owner_id,),
            ).fetchall()
        ]
        job_stats = [
            {'status': r[0], 'is_shadow': bool(r[1]), 'count': int(r[2])}
            for r in conn.execute(
                """
                SELECT status, is_shadow, COUNT(*)::int
                FROM backfill_jobs WHERE owner_id = %s
                GROUP BY status, is_shadow
                """,
                (owner_id,),
            ).fetchall()
        ]
        pilots = [
            {
                'run_id': r[0], 'track': r[1], 'pipeline_version': r[2],
                'sessions_total': int(r[3]), 'sessions_zero_moments': int(r[4]),
                'moments_detected': int(r[5]), 'proposals_generated': int(r[6]),
                'proposals_admitted_candidate': int(r[7]), 'tokens_total': int(r[8]),
                'llm_calls_total': int(r[9]), 'report': jval(r[10], {}), 'created_at': iso(r[11]),
            }
            for r in conn.execute(
                """
                SELECT run_id, track, pipeline_version, sessions_total, sessions_zero_moments,
                       moments_detected, proposals_generated, proposals_admitted_candidate,
                       tokens_total, llm_calls_total, report_json, created_at
                FROM shadow_pilot_runs WHERE owner_id = %s
                ORDER BY created_at DESC LIMIT 10
                """,
                (owner_id,),
            ).fetchall()
        ]
        calibrations = [
            {
                'source_track': r[0], 'category': r[1], 'reviewed_total': int(r[2]),
                'agreed_total': int(r[3]), 'agreement_rate': float(r[4]),
                'recommended_mode': r[5], 'created_at': iso(r[6]),
            }
            for r in conn.execute(
                """
                SELECT source_track, category, reviewed_total, agreed_total,
                       agreement_rate, recommended_mode, created_at
                FROM track_calibration_snapshots WHERE owner_id = %s
                ORDER BY created_at DESC LIMIT 20
                """,
                (owner_id,),
            ).fetchall()
        ]
        cleanups = [
            {
                'cleanup_id': r[0], 'approved_by': r[1], 'approved_at': iso(r[2]),
                'authorization_note': r[3], 'deleted_total': int(r[4]),
                'migrated_keep_total': int(r[5]), 'rescued_ids': jval(r[6], []),
                'table_dispositions': jval(r[7], {}), 'backup_sha256': r[8],
            }
            for r in conn.execute(
                """
                SELECT cleanup_id, approved_by, approved_at, authorization_note, deleted_total,
                       migrated_keep_total, rescued_ids_json, table_dispositions_json, backup_sha256
                FROM legacy_cleanup_registry WHERE owner_id = %s
                ORDER BY approved_at DESC LIMIT 10
                """,
                (owner_id,),
            ).fetchall()
        ]

    return {
        'ok': True,
        'owner_id': owner_id,
        'is_owner': is_owner,
        'can_inspect_owner_ops': can_ops,
        'policy': _safe_policy_dict(policy),
        'circuits': circuits,
        'segments': segments,
        'llm_usage': llm_usage,
        'backfill_cursors': cursors,
        'backfill_job_stats': job_stats,
        'shadow_pilots': pilots,
        'calibrations': calibrations,
        'legacy_cleanups': cleanups,
    }


def _collect_block_session_ids(item: dict[str, Any]) -> list[str]:
    sids: list[str] = []
    raw_list = item.get('session_ids')
    if isinstance(raw_list, list):
        for raw in raw_list:
            val = str(raw or '').strip()
            if val and val not in sids:
                sids.append(val)
    nsid = str(item.get('native_session_id') or '').strip()
    if nsid and nsid not in sids:
        sids.append(nsid)
    return sids


def _attach_history_experience_recalls(
    view: str,
    payload: dict[str, Any],
    params_or_body: dict[str, Any],
    *,
    actor: dict[str, Any],
    owner_id: str,
    is_owner: bool,
    lib: dict[str, Any],
    me: dict[str, Any],
    inspect: bool,
) -> None:
    """Enrich History responses with experience recall & adoption info when viewer has experience_read."""
    can_read_exp = is_owner or bool(lib.get('can_read_experience'))
    if not can_read_exp:
        return
    if view not in ('turns', 'project', 'unassigned', 'search'):
        return
    if view == 'turns':
        try:
            offset = int(params_or_body.get('offset') or params_or_body.get('cursor') or 0)
        except (TypeError, ValueError):
            offset = 0
        if offset != 0:
            return
    can_ops = can_inspect_owner_ops(actor, is_owner, lib, inspect=inspect)
    can_rate = bool(is_owner and str(actor.get('id') or '') == str(owner_id))
    actor_id = str(actor.get('id') or '')
    authorized_exp_owners: list[str] = [owner_id]
    for row in (me.get('libraries') or []):
        if not isinstance(row, dict):
            continue
        lid = str(row.get('id') or '').strip()
        if not lid or lid in authorized_exp_owners:
            continue
        if lid == actor_id or bool(row.get('can_read_experience')):
            authorized_exp_owners.append(lid)

    try:
        if view == 'turns':
            sids = _collect_block_session_ids(payload)
            if not sids:
                payload['experience_recalls'] = []
                return
            with open_exp_pg(role='coordinator' if can_ops else 'reader') as (_settings, conn):
                payload['experience_recalls'] = fetch_session_deliveries_for_history(
                    conn,
                    recipient_id=owner_id,
                    owner_id=owner_id,
                    authorized_exp_owners=authorized_exp_owners,
                    can_ops=can_ops,
                    can_rate=can_rate,
                    session_ids=sids,
                )
            return

        rows_key = 'items' if view == 'search' else 'blocks'
        block_rows = payload.get(rows_key)
        if not isinstance(block_rows, list) or not block_rows:
            return
        per_block_sids: list[tuple[dict[str, Any], list[str]]] = []
        all_sids: list[str] = []
        seen_sids: set[str] = set()
        for blk in block_rows:
            if not isinstance(blk, dict):
                continue
            bsids = _collect_block_session_ids(blk)
            if not bsids:
                continue
            per_block_sids.append((blk, bsids))
            for sid in bsids:
                if sid not in seen_sids:
                    seen_sids.add(sid)
                    all_sids.append(sid)
        if not all_sids:
            return
        with open_exp_pg(role='coordinator' if can_ops else 'reader') as (_settings, conn):
            summary_map = fetch_session_recall_summaries_for_history(
                conn,
                recipient_id=owner_id,
                owner_id=owner_id,
                authorized_exp_owners=authorized_exp_owners,
                can_ops=can_ops,
                session_ids=all_sids,
            )
        if not summary_map:
            return
        for blk, bsids in per_block_sids:
            agg = {
                'delivered_count': 0,
                'unique_notes': 0,
                'adopted_count': 0,
                'success_count': 0,
                'failure_count': 0,
                'not_used_count': 0,
                'inapplicable_count': 0,
                'unknown_count': 0,
            }
            for sid in bsids:
                s = summary_map.get(sid)
                if not s:
                    continue
                for k in agg:
                    agg[k] += int(s.get(k) or 0)
            if agg['delivered_count'] > 0:
                blk['recall_summary'] = agg
    except Exception:
        # Never break History reading if experience PG is momentarily unavailable or unconfigured.
        return


def handle_history(console: Any, session: Any, method: str, params_or_body: dict[str, Any]) -> dict[str, Any]:
    target = params_or_body.get('owner_id')
    is_manage = (method == 'POST')
    inspect = parse_bool_flag(params_or_body.get('inspect'))
    actor, owner_id, is_owner, lib, me = resolve_actor_and_library(
        console, session, target, need_history=True, require_write=is_manage,
        inspect=inspect,
    )
    env = {'EVOLVMEM_CONSOLE_OWNER_ID': owner_id, 'EVOLVMEM_HISTORY_CANDIDATE_NAMESPACE': owner_id}

    _ATTR_ACTIONS = (
        'bind_workspace', 'batch_bind_workspaces', 'unbind_workspace',
        'merge_project', 'batch_merge_projects', 'unmerge_project',
        'rename_project', 'create_project', 'update_project', 'batch_update_projects',
        'rollback_db_move', 'sync_existing_merges', 'assign_blocks', 'unassign_blocks', 'split_block_messages',
        'purge_project_preview', 'purge_project', 'set_fingerprints',
        'ai_classify_block', 'batch_split_block_messages',
        'ai_classify_blocks', 'batch_triage_blocks',
        'ai_classify_memories', 'batch_triage_memories', 'retire_empty_project',
    )
    if is_manage:
        action = str(params_or_body.get('action') or '').strip()
        if action in ('delete', 'restore'):
            target_path = f'/api/history-candidate/management/{action}'
        elif action in _ATTR_ACTIONS:
            target_path = '/api/history-candidate/management/attribution'
        else:
            raise V2ApiError('invalid_history_manage_action', 400)
        status, payload = dispatch_pg_history_api(
            'POST', target_path, params_or_body,
            {'x-evolvmem-action': 'history-manage'}, environ=env, owner_verified=is_owner,
        )
        return {'http_status': status, **payload}

    view = str(params_or_body.get('view') or 'projects').strip()
    if view == 'projects':
        path = '/api/history-candidate/projects'
    elif view == 'project':
        proj = str(params_or_body.get('project_id') or '').strip()
        if not _valid_project_key(proj):
            raise V2ApiError('invalid_project_id', 400)
        path = f'/api/history-candidate/project/{quote(proj, safe="")}'
    elif view == 'memories':
        proj = str(params_or_body.get('project_id') or '').strip()
        if not _valid_project_key(proj):
            raise V2ApiError('invalid_project_id', 400)
        path = f'/api/history-candidate/project/{quote(proj, safe="")}/memories'
    elif view == 'scattered':
        proj = str(params_or_body.get('project_id') or '').strip()
        if not _valid_project_key(proj):
            raise V2ApiError('invalid_project_id', 400)
        path = f'/api/history-candidate/project/{quote(proj, safe="")}/scattered'
    elif view == 'attribution_rules':
        path = '/api/history-candidate/attribution/rules'
    elif view == 'search':
        path = '/api/history-candidate/search'
    elif view == 'unassigned':
        path = '/api/history-candidate/unassigned'
    elif view == 'trash':
        if not is_owner:
            raise V2ApiError('owner_only_trash', 403)
        path = '/api/history-candidate/management/trash'
    elif view == 'coverage':
        proj = str(params_or_body.get('project_id') or '').strip()
        if not _valid_project_key(proj):
            raise V2ApiError('invalid_project_id', 400)
        path = f'/api/history-candidate/coverage/{quote(proj, safe="")}'
    elif view == 'turns':
        blk = str(params_or_body.get('block_id') or '').strip()
        if not blk or not _HISTORY_BLOCK_ID_RE.fullmatch(blk):
            raise V2ApiError('invalid_block_id', 400)
        path = f'/api/history-candidate/block/{blk}/turns'
    elif view == 'resolve_session':
        sid = str(params_or_body.get('session_id') or '').strip()
        if not sid or len(sid) > 128 or '/' in sid or any(ord(c) < 32 for c in sid):
            raise V2ApiError('invalid_session_id', 400)
        path = f'/api/history-candidate/session/{quote(sid, safe="")}'
    else:
        raise V2ApiError('invalid_history_view', 400)

    try:
        # ACL already enforced by resolve_actor_and_library(need_history=True)
        status, payload = dispatch_pg_history_api('GET', path, params_or_body, {}, environ=env, owner_verified=True)
        if view == 'turns' and status == 200 and payload.get('ok'):
            for message in payload.get('messages', []):
                message['attachments'] = public_attachments(
                    message, owner_id=owner_id, block_id=blk, revision=payload.get('indexed_revision') or '',
                    archives=payload.get('indexed_archive_ids') or [], inspect=inspect,
                )
                message.pop('archive_id', None)
        if status == 200 and payload.get('ok'):
            _attach_history_experience_recalls(
                view, payload, params_or_body,
                actor=actor, owner_id=owner_id, is_owner=is_owner, lib=lib, me=me, inspect=inspect,
            )
        err = str((payload or {}).get('error') or '')
        if status == 400 and err.startswith(('unmapped_user_history_db', 'missing_history_pg_target', 'missing_console_owner_id')):
            return {
                'http_status': 200, 'ok': True, 'owner_id': owner_id, 'is_owner': is_owner,
                'pg_connected': False, 'projects': [], 'blocks': [], 'items': [], 'messages': [], 'detail': err,
            }
        return {'http_status': status, 'owner_id': owner_id, 'is_owner': is_owner, **payload}
    except Exception:
        return {
            'http_status': 200, 'ok': True, 'owner_id': owner_id, 'is_owner': is_owner,
            'pg_connected': False, 'projects': [], 'blocks': [], 'items': [], 'messages': [], 'detail': 'history_pg_unconfigured',
        }


def get_evolution_and_skills(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    inspect = parse_bool_flag(params.get('inspect'))
    actor, owner_id, is_owner, _lib, _me = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=True, inspect=inspect,
    )
    can_ops = can_inspect_owner_ops(actor, is_owner, _lib, inspect=inspect)
    with open_exp_pg(role='coordinator' if can_ops else 'reader') as (_settings, conn):
        habits = personal_habits.dashboard(conn, owner_id, can_ops)
        handbook_targets = handbook.targets_for(conn, owner_id) if is_owner else {'restricted': True, 'owner_id': owner_id}
        pitfall_events = (latest_events(conn, owner_id)
                          if can_ops and str(params.get('include_pitfalls', '')) == '1' else None)
        category_gates = category_policy.dashboard(conn, owner_id, own=can_ops)
        effects = (effect_metrics.dashboard(conn, owner_id)
                   if can_ops and str(params.get('include_effects', '')) == '1' else None)
        trials = []
        if can_ops:
            trials = [
                {
                    'trial_id': int(r[0]), 'challenger_note_id': r[1], 'incumbent_note_id': r[2],
                    'relation': r[3], 'required_successes': int(r[4]),
                    'success_count': int(r[5]), 'failure_count': int(r[6]),
                    'status': r[7], 'updated_at': iso(r[8]),
                }
                for r in conn.execute(
                    """
                    SELECT id, challenger_note_id, incumbent_note_id, relation, required_successes,
                           success_count, failure_count, status, updated_at
                    FROM challenger_trials WHERE owner_id = %s
                    ORDER BY updated_at DESC LIMIT 30
                    """,
                    (owner_id,),
                ).fetchall()
            ]
        relations = [
            {
                'relation_id': int(r[0]), 'from_uid': r[1], 'to_uid': r[2],
                'relation': r[3], 'confidence': None,
                'reason': r[4] or '', 'proposal_uid': r[5], 'created_at': iso(r[6]),
            }
            for r in conn.execute(
                """
                SELECT relation_id, from_uid, to_uid, relation, reason, proposal_uid, created_at
                FROM experience_relations WHERE owner_id = %s
                ORDER BY relation_id DESC LIMIT 40
                """,
                (owner_id,),
            ).fetchall()
        ]
        impressions = [
            {'item_uid': r[0], 'channel': r[1], 'agent_client': r[2] or '', 'model': r[3] or '', 'hits': int(r[4])}
            for r in conn.execute(
                """
                SELECT item_uid, channel, agent_client, model, COUNT(*)::int
                FROM retrieval_impressions WHERE owner_id = %s AND delivery_state = 'delivered'
                GROUP BY item_uid, channel, agent_client, model
                ORDER BY 5 DESC LIMIT 30
                """,
                (owner_id,),
            ).fetchall()
        ]
        eff_sql = """
            SELECT n.id, n.category, n.kind, n.problem, n.status, n.use_count, n.last_used_at,
                   n.confidence_a, n.confidence_b, n.stability,
                   COUNT(i.id)::int AS total_impressions,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered')::int AS delivered_count,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered' AND i.usage_result->>'adoption' = 'used')::int AS adopted_count,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered' AND i.usage_result->>'adoption' = 'used' AND i.usage_result->>'outcome' = 'success')::int AS success_count,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered' AND i.usage_result->>'adoption' = 'used' AND i.usage_result->>'outcome' = 'failure')::int AS failure_count,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered' AND i.usage_result->>'adoption' = 'not_used')::int AS not_used_count,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered' AND i.usage_result->>'adoption' = 'inapplicable')::int AS inapplicable_count,
                   COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered' AND (i.usage_result IS NULL OR COALESCE(i.usage_result->>'adoption', 'unknown') NOT IN ('used', 'not_used', 'inapplicable')))::int AS unknown_count,
                   MAX(i.delivered_at) FILTER (WHERE i.delivery_state = 'delivered') AS last_delivered_at
            FROM experience_notes n
            JOIN retrieval_impressions i ON i.owner_id = n.owner_id AND i.item_uid = n.id
            WHERE n.owner_id = %s AND n.deleted_at IS NULL
              AND (%s OR (n.status = 'active' AND i.recipient_id = %s))
            GROUP BY n.id, n.category, n.kind, n.problem, n.status, n.use_count, n.last_used_at,
                     n.confidence_a, n.confidence_b, n.stability
            HAVING COUNT(i.id) FILTER (WHERE i.delivery_state = 'delivered') > 0
            ORDER BY delivered_count DESC, adopted_count DESC, n.updated_at DESC
            LIMIT 30
        """
        experience_effectiveness = [
            {
                'note_id': r[0],
                'category': r[1],
                'kind': r[2] or 'pitfall',
                'problem': r[3] or '',
                'status': r[4] or 'active',
                'use_count': int(r[5] or 0),
                'last_used_at': iso(r[6]),
                'confidence_a': r[7],
                'confidence_b': r[8],
                'stability': r[9],
                'total_impressions': int(r[10] or 0),
                'delivered_count': int(r[11] or 0),
                'adopted_count': int(r[12] or 0),
                'success_count': int(r[13] or 0),
                'failure_count': int(r[14] or 0),
                'not_used_count': int(r[15] or 0),
                'inapplicable_count': int(r[16] or 0),
                'unknown_count': int(r[17] or 0),
                'last_delivered_at': iso(r[18]),
            }
            for r in conn.execute(eff_sql, (owner_id, can_ops, str(actor['id']))).fetchall()
        ]
        candidates = [
            {
                'id': r[0], 'category': r[1], 'kind': r[2], 'problem': r[3],
                'reusable_experience': r[4], 'occurrence_count': int(r[5]), 'importance': int(r[6]),
            }
            for r in conn.execute(
                """
                SELECT id, category, kind, problem, reusable_experience, occurrence_count, importance
                FROM experience_notes
                WHERE owner_id = %s AND deleted_at IS NULL AND status = 'active'
                  AND (occurrence_count >= 2 OR kind = 'habit' OR pinned = true)
                ORDER BY occurrence_count DESC, importance DESC LIMIT 30
                """,
                (owner_id,),
            ).fetchall()
        ]

    if not is_owner:
        skills_payload = {
            'skills': [],
            'rows': [],
            'restricted': False,
            'global_catalog_omitted': True,
            'owner_id': owner_id,
        }
    else:
        skills_payload = {'skills': [], 'restricted': not bool(actor.get('is_admin'))}
        if actor.get('is_admin'):
            st, _, sk = console.dispatch('GET', '/skills', {}, session)
            if st == 200 and isinstance(sk, dict):
                skills_payload = sk

    return {
        'ok': True,
        'owner_id': owner_id,
        'is_owner': is_owner,
        'can_inspect_owner_ops': can_ops,
        'category_gates': category_gates,
        'effects': effects,
        'trials': trials,
        'relations': relations,
        'impressions': impressions,
        'experience_effectiveness': experience_effectiveness,
        'habit_and_skill_candidates': candidates,
        'personal_habits': habits,
        'handbook_targets': handbook_targets,
        'pitfall_events': pitfall_events,
        'skills_catalog': skills_payload,
    }


def _scope_team_access_for_owner(snap: dict[str, Any], owner_id: str) -> dict[str, Any]:
    oid_l = owner_id.lower()
    hdbs = snap.get('history_dbs') or {}
    pids = snap.get('principal_ids') or {}
    mstat = snap.get('member_status') or {}
    creds = [c for c in (snap.get('credentials') or []) if str(c.get('user_id') or '').strip().lower() == oid_l]
    scoped_hdbs = {k: v for k, v in hdbs.items() if str(k).strip().lower() == oid_l}
    scoped_pids = {k: v for k, v in pids.items() if str(k).strip().lower() == oid_l}
    scoped_mstat = {k: v for k, v in mstat.items() if str(k).strip().lower() == oid_l}
    return {
        'mcp_url': snap.get('mcp_url'),
        'client_zip_url': snap.get('client_zip_url'),
        'mcp_host': snap.get('mcp_host'),
        'web_url': snap.get('web_url'),
        'sso_origin': snap.get('sso_origin'),
        'sso_enabled': bool(snap.get('sso_enabled')),
        'windows_bundle_available': bool(snap.get('windows_bundle_available')),
        'mcp_config_ready': bool(snap.get('mcp_config_ready')),
        'history_dbs': scoped_hdbs,
        'principal_ids': scoped_pids,
        'credentials': creds,
        'member_status': scoped_mstat,
        'feishu_directory': {'available': False, 'synced_at': '', 'sync_status': 'scoped', 'member_count': 0, 'departments': [], 'members': []},
    }


def get_control(console: Any, policy: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    inspect = parse_bool_flag(params.get('inspect'))
    actor, owner_id, is_owner, _lib, me = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=False, inspect=inspect,
    )
    can_ops = can_inspect_owner_ops(actor, is_owner, _lib, inspect=inspect)
    users_data: list[dict[str, Any]] = []
    pending_data: list[dict[str, Any]] = []
    grants_data: list[dict[str, Any]] = []
    team_access: dict[str, Any] | None = None
    scoped_to_owner = False
    if actor.get('is_admin'):
        st_u, _, u_res = console.dispatch('GET', '/users', {}, session)
        if st_u == 200 and isinstance(u_res, dict):
            users_data = u_res.get('users') or []
            pending_data = u_res.get('pending') or []
        st_g, _, g_res = console.dispatch('GET', '/grants', {}, session)
        if st_g == 200 and isinstance(g_res, dict):
            grants_data = g_res.get('grants') or g_res.get('rows') or []
        snap = get_team_access_snapshot(existing_users=users_data, console=console)
        if is_owner:
            team_access = snap
        else:
            scoped_to_owner = True
            oid_l = owner_id.lower()
            users_data = [u for u in users_data if str(u.get('id') or '').strip().lower() == oid_l]
            pending_data = []
            grants_data = [
                g for g in grants_data
                if str(g.get('owner_id') or '').strip().lower() == oid_l
                or str(g.get('viewer_id') or '').strip().lower() == oid_l
            ]
            team_access = _scope_team_access_for_owner(snap, owner_id)

    reputation: list[dict[str, Any]] = []
    if can_ops:
        with open_exp_pg(role='coordinator') as (_settings, conn):
            reputation = _model_reputation_rollup(conn, owner_id)

    registration_requests: dict[str, Any] = {'pending_count': 0, 'items': []}
    if actor.get('is_admin') and is_owner:
        registration_requests = list_admin_registration_requests(console, existing_users=users_data)

    return {
        'ok': True,
        'current_user': actor,
        'owner_id': owner_id,
        'is_owner': is_owner,
        'can_inspect_owner_ops': can_ops,
        'scoped_to_owner': scoped_to_owner,
        'library_owner_label': _lib.get('display_name') or owner_id,
        'policy': _safe_policy_dict(policy),
        'libraries': me.get('libraries') or [],
        'users': users_data,
        'pending': pending_data,
        'grants': grants_data,
        'team_access': team_access,
        'registration_requests': registration_requests,
        'model_reputation': reputation,
    }


def post_control_action(console: Any, session: Any, body: dict[str, Any]) -> dict[str, Any]:
    if parse_bool_flag(body.get('inspect')):
        raise V2ApiError('inspection_read_only', 403)
    actor, owner_id, _is_owner, _lib, _me = resolve_actor_and_library(console, session, None)
    if not actor.get('is_admin'):
        raise V2ApiError('admin_required', 403)
    action = str(body.get('action') or '').strip()
    if action == 'reset_circuit':
        track = str(body.get('track') or 'live').strip()
        if track not in ('live', 'backfill'):
            raise V2ApiError('invalid_track', 400)
        with open_exp_pg(role='coordinator') as (_settings, conn):
            conn.execute(
                """
                INSERT INTO pipeline_circuit_state(
                    owner_id, track, paused, pause_reason, consecutive_bad_days, metrics_json, updated_at
                ) VALUES (%s, %s, false, '', 0, jsonb_build_object('reset_at', now()::text), now())
                ON CONFLICT (owner_id, track) DO UPDATE SET
                    paused = false, pause_reason = '', consecutive_bad_days = 0,
                    metrics_json = jsonb_set(COALESCE(pipeline_circuit_state.metrics_json, '{}'::jsonb), '{reset_at}', to_jsonb(now()::text), true),
                    updated_at = now()
                """,
                (owner_id, track),
            )
        return {'http_status': 200, 'ok': True, 'track': track, 'paused': False}
    if action == 'set_grant':
        payload = {
            'viewer_id': body.get('viewer_id'),
            'owner_id': body.get('owner_id'),
            'history_read': bool(body.get('history_read')),
            'experience_read': bool(body.get('experience_read')),
            'revision': int(body.get('revision') or 0),
        }
        status, _, res = console.dispatch('POST', '/grants', payload, session)
        return {'http_status': status, **(res if isinstance(res, dict) else {'ok': False})}
    if action in ('create_user', 'update_user'):
        uid = str(body.get('id') or '').strip()
        if not uid:
            raise V2ApiError('invalid_user_id', 400)
        path = '/users' if action == 'create_user' else f'/users/{uid}'
        allowed_keys = ('id', 'display_name', 'open_id', 'enabled') if action == 'create_user' else ('display_name', 'open_id', 'enabled', 'revision')
        payload = {k: v for k, v in body.items() if k in allowed_keys}
        if 'revision' in payload and payload['revision'] is not None:
            payload['revision'] = int(payload['revision'])
        if 'open_id' in payload:
            oid_s = str(payload['open_id'] or '').strip()
            payload['open_id'] = oid_s if oid_s else None
            if oid_s:
                from evolvmem.web_v2.api_team_access import load_feishu_directory, observe_feishu_directory_member
                fs_dir = load_feishu_directory()
                hit = next((m for m in (fs_dir.get('members') or []) if m.get('open_id') == oid_s), None)
                if hit is not None:
                    fs_name = str(hit.get('name') or '').strip()[:64]
                    if fs_name and (body.get('sync_feishu_name') or not str(payload.get('display_name') or '').strip()):
                        payload['display_name'] = fs_name
                    st_u, _, u_res = console.dispatch('GET', '/users', {}, session)
                    existing_users = (u_res.get('users') or []) if (st_u == 200 and isinstance(u_res, dict)) else []
                    target_u = next((u for u in existing_users if str(u.get('id') or '').lower() == uid.lower()), None)
                    bound_other = any(
                        str(u.get('open_id') or '') == oid_s and str(u.get('id') or '').lower() != uid.lower()
                        for u in existing_users
                    )
                    effective_name = str(
                        payload.get('display_name')
                        or (target_u.get('display_name') if target_u else '')
                        or uid
                    ).strip()
                    enabled_ok = ('enabled' not in payload) or isinstance(payload.get('enabled'), bool)
                    if not bound_other and effective_name and enabled_ok:
                        if action == 'create_user' and target_u is None:
                            observe_feishu_directory_member(console, oid_s, fs_name or effective_name)
                        elif action == 'update_user' and target_u is not None and not target_u.get('is_admin'):
                            rev_ok = (
                                payload.get('revision') is None
                                or int(target_u.get('revision') or 0) == int(payload['revision'])
                            )
                            if rev_ok and str(target_u.get('open_id') or '') != oid_s:
                                observe_feishu_directory_member(console, oid_s, fs_name or effective_name)
        status, _, res = console.dispatch('POST', path, payload, session)
        return {'http_status': status, **(res if isinstance(res, dict) else {'ok': False})}
    if action == 'provision_colleague':
        res = provision_colleague(console, session, actor, owner_id, body)
        return {'http_status': 200, **res}
    if action == 'ensure_history_db':
        uid = str(body.get('user_id') or body.get('id') or '').strip()
        res = ensure_user_history_db(uid)
        return {'http_status': 200, **res}
    if action == 'issue_mcp_token':
        uid = str(body.get('user_id') or body.get('id') or '').strip()
        st_u, _, u_res = console.dispatch('GET', '/users', {}, session)
        if st_u != 200 or not isinstance(u_res, dict):
            raise V2ApiError('control_users_unavailable', 500)
        exists = any(str(u.get('id') or '').lower() == uid.lower() for u in (u_res.get('users') or []))
        if not exists:
            raise V2ApiError('user_not_found', 404)
        tok = issue_mcp_token(
            uid,
            device_id=str(body.get('device_id') or ''),
            label=str(body.get('label') or body.get('device_label') or ''),
            replace_device=bool(body.get('replace_device', True)),
        )
        paths = resolve_team_paths()
        from evolvmem.web_v2.api_team_access import resolve_principal_ids
        pids = resolve_principal_ids(console=console, existing_users=u_res.get('users') or [])
        return {
            'http_status': 200,
            'ok': True,
            'token': tok,
            'principal_id': pids.get(uid.lower(), ''),
            'endpoints': {
                'mcp_url': paths['mcp_url'],
                'client_zip_url': paths['client_zip_url'],
                'mcp_host': paths['mcp_host'],
                'web_url': paths['web_url'],
                'sso_origin': paths['sso_origin'],
                'sso_enabled': bool(paths['sso_enabled']),
            },
        }
    if action == 'revoke_mcp_token':
        tid = str(body.get('token_id') or '').strip()
        res = revoke_mcp_token(
            tid,
            actor_user_id=str(actor.get('id') or owner_id),
            force=bool(body.get('force', False)),
        )
        return {'http_status': 200, **res}
    if action == 'cleanup_colleague':
        res = cleanup_colleague_resources(console, session, actor, owner_id, body)
        return {'http_status': 200, **res}
    if action == 'approve_registration':
        res = approve_registration_request(console, session, actor, owner_id, body)
        return {'http_status': 200, **res}
    if action == 'reject_registration':
        res = reject_registration_request(console, actor, body)
        return {'http_status': 200, **res}
    raise V2ApiError('invalid_control_action', 400)
