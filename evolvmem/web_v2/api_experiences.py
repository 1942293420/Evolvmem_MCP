"""Web Console v2 Experience Library (M3) & Model Rollback endpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import uuid

from psycopg.types.json import Jsonb

from evolvmem.experience_v2 import confidence as conf_mod
from evolvmem.experience_v2.gate.propose import VALID_KINDS
from evolvmem.experience_v2.gate.rollback import (
    ModelRollbackService,
    RollbackPlan,
    RollbackPlanRequiredError,
)
from evolvmem.experience_v2.interception_store import (
    fetch_proposal_gate_chain,
    query_interception_funnel,
)
from evolvmem.experience_v2.llm_meter import BudgetDeferred, LlmTransportError
from evolvmem.experience_v2.outcome_llm_review import (
    extract_history_messages_excerpt,
    extract_native_turn_excerpt,
    review_delivery_with_llm,
)
from evolvmem.experience_v2.outcome_worker import RULES_VERSION, _rows as _outcome_archive_rows
from evolvmem.experience_v2.writer import (
    CATEGORIES,
    ExperienceWriteError,
    ExperienceWriter,
    Op,
    TicketIssuer,
)
from evolvmem.web_v2.common import (
    V2ApiError,
    clamp_int,
    iso,
    jval,
    open_exp_pg,
    parse_iso_dt,
    can_inspect_owner_ops,
    resolve_actor_and_library,
)

_MANUAL_VERDICTS: dict[str, tuple[str, str]] = {
    'helpful': ('used', 'success'),
    'failed': ('used', 'failure'),
    'used': ('used', 'unknown'),
    'not_used': ('not_used', 'unknown'),
    'inapplicable': ('inapplicable', 'unknown'),
}


def _empty_recall_stats() -> dict[str, Any]:
    return {
        'total_impressions': 0,
        'delivered_count': 0,
        'adopted_count': 0,
        'success_count': 0,
        'failure_count': 0,
        'not_used_count': 0,
        'inapplicable_count': 0,
        'unknown_count': 0,
        'last_delivered_at': None,
    }


def _fetch_note_recall_stats(
    conn,
    owner_id: str,
    note_ids: list[str],
    *,
    recipient_filter: str | None = None,
) -> dict[str, dict[str, Any]]:
    if not note_ids:
        return {}
    rec_clause = ' AND recipient_id = %s' if recipient_filter is not None else ''
    args: list[Any] = [owner_id, note_ids]
    if recipient_filter is not None:
        args.append(recipient_filter)
    rows = conn.execute(
        f"""
        SELECT item_uid,
               COUNT(*)::int AS total_impressions,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered')::int AS delivered_count,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND usage_result->>'adoption' = 'used')::int AS adopted_count,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND usage_result->>'adoption' = 'used' AND usage_result->>'outcome' = 'success')::int AS success_count,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND usage_result->>'adoption' = 'used' AND usage_result->>'outcome' = 'failure')::int AS failure_count,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND usage_result->>'adoption' = 'not_used')::int AS not_used_count,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND usage_result->>'adoption' = 'inapplicable')::int AS inapplicable_count,
               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND (usage_result IS NULL OR COALESCE(usage_result->>'adoption', 'unknown') NOT IN ('used', 'not_used', 'inapplicable')))::int AS unknown_count,
               MAX(delivered_at) FILTER (WHERE delivery_state = 'delivered') AS last_delivered_at
        FROM retrieval_impressions
        WHERE owner_id = %s AND item_uid = ANY(%s){rec_clause}
        GROUP BY item_uid
        """,
        args,
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out[str(r[0])] = {
            'total_impressions': int(r[1] or 0),
            'delivered_count': int(r[2] or 0),
            'adopted_count': int(r[3] or 0),
            'success_count': int(r[4] or 0),
            'failure_count': int(r[5] or 0),
            'not_used_count': int(r[6] or 0),
            'inapplicable_count': int(r[7] or 0),
            'unknown_count': int(r[8] or 0),
            'last_delivered_at': iso(r[9]),
        }
    return out


def _format_note_row(row: tuple[Any, ...], *, recall_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    (
        nid, category, kind, problem, solution, reusable, misbelief,
        scope, evidence, status, origin, src_agent, src_model,
        occ, imp, pinned, rev, valid_from, valid_until,
        last_used, use_cnt, created_at, updated_at, confidence_a, confidence_b, stability,
    ) = row
    ev_list = jval(evidence, [])
    return {
        'id': nid,
        'category': category,
        'kind': kind or 'pitfall',
        'confidence_a': confidence_a, 'confidence_b': confidence_b, 'stability': stability,
        'problem': problem,
        'solution': solution,
        'reusable_experience': reusable,
        'misbelief': misbelief or '',
        'scope': jval(scope, {}),
        'evidence': ev_list,
        'evidence_count': len(ev_list) if isinstance(ev_list, list) else 0,
        'status': status,
        'origin': origin,
        'source_agent': src_agent or '',
        'source_model': src_model or '',
        'occurrence_count': int(occ or 0),
        'importance': int(imp or 5),
        'pinned': bool(pinned),
        'revision': int(rev or 1),
        'valid_from': iso(valid_from),
        'valid_until': iso(valid_until),
        'last_used_at': iso(last_used),
        'use_count': int(use_cnt or 0),
        'recall_stats': recall_stats if recall_stats is not None else _empty_recall_stats(),
        'created_at': iso(created_at),
        'updated_at': iso(updated_at),
    }


def _format_delivery_row(row: tuple[Any, ...], *, can_rate: bool = False) -> dict[str, Any]:
    rid, did, nid, available, problem, channel, client, model, stamp, usage, check, chat, project, hits = row
    result = usage if isinstance(usage, dict) else {}
    return {
        'id': rid,
        'delivery_id': str(did) if did else None,
        'note_id': nid,
        'has_note': bool(available),
        'problem': problem or '',
        'channel': channel,
        'agent_client': client,
        'model': model,
        'delivered_at': iso(stamp),
        'session_id': chat,
        'project': project,
        'hits': hits,
        'check_status': check,
        'adoption': result.get('adoption', 'unknown'),
        'outcome': result.get('outcome', 'unknown'),
        'reason': result.get('reason', 'awaiting_analysis'),
        'note': str(result.get('note') or ''),
        'review_model': str(result.get('review_model') or ''),
        'llm_calls': int(result.get('llm_calls') or 0),
        'can_rate': bool(can_rate),
        'archive_id': (result.get('source') or {}).get('archive_id'),
        'evidence_lines': [p['line'] for p in result.get('evidence', []) if isinstance(p, dict) and type(p.get('line')) is int],
    }


def _note_counts(conn, owner_id: str, *, is_owner: bool) -> tuple[dict[str, int], dict[str, int]]:
    status_counts = {'active': 0, 'challenger': 0, 'dormant': 0, 'contested': 0, 'retired': 0}
    cat_counts: dict[str, int] = {cat: 0 for cat in CATEGORIES}
    if is_owner:
        for st, cnt in conn.execute(
            """
            SELECT status, COUNT(*) FROM experience_notes
            WHERE owner_id = %s AND (deleted_at IS NULL OR status = 'retired')
            GROUP BY status
            """,
            (owner_id,),
        ).fetchall():
            status_counts[str(st)] = int(cnt)
        cat_rows = conn.execute(
            """
            SELECT category, COUNT(*) FROM experience_notes
            WHERE owner_id = %s AND deleted_at IS NULL
            GROUP BY category
            """,
            (owner_id,),
        ).fetchall()
    else:
        act_row = conn.execute(
            """
            SELECT COUNT(*) FROM experience_notes
            WHERE owner_id = %s AND deleted_at IS NULL AND status = 'active'
            """,
            (owner_id,),
        ).fetchone()
        status_counts['active'] = int(act_row[0]) if act_row else 0
        cat_rows = conn.execute(
            """
            SELECT category, COUNT(*) FROM experience_notes
            WHERE owner_id = %s AND deleted_at IS NULL AND status = 'active'
            GROUP BY category
            """,
            (owner_id,),
        ).fetchall()
    for cat, cnt in cat_rows:
        cat_counts[str(cat)] = int(cnt)
    return status_counts, cat_counts


def _note_project_counts(conn, owner_id: str, *, is_owner: bool) -> tuple[list[dict[str, Any]], int]:
    """Return case-folded scope.project / scope.repo counts for experience filtering."""
    vis_clause = "deleted_at IS NULL" if is_owner else "deleted_at IS NULL AND status = 'active'"
    rows = conn.execute(
        f"""
        SELECT COALESCE(NULLIF(btrim(scope->>'project'), ''), NULLIF(btrim(scope->>'repo'), ''), '') AS proj,
               COUNT(*)::int AS cnt
        FROM experience_notes
        WHERE owner_id = %s AND {vis_clause}
        GROUP BY 1
        ORDER BY cnt DESC, proj ASC
        """,
        (owner_id,),
    ).fetchall()
    merged: dict[str, dict[str, Any]] = {}
    unscoped_count = 0
    for proj, cnt in rows:
        p = str(proj or '').strip()
        c = int(cnt or 0)
        if not p:
            unscoped_count += c
            continue
        low = p.lower()
        if low in merged:
            merged[low]['count'] += c
        else:
            merged[low] = {'project': p, 'count': c}
    projects = sorted(merged.values(), key=lambda r: (-int(r['count']), r['project'].lower()))
    return projects, unscoped_count


def _load_history_project_catalog(owner_id: str, *, allow_history: bool) -> list[dict[str, Any]]:
    """Best-effort project display-name & formal catalog from the user's history PG DB."""
    if not allow_history or not owner_id:
        return []
    try:
        from evolvmem.history_pg.config import load_pg_history_config
        from evolvmem.history_pg.project_attribution_state import load_attribution_state

        cfg = load_pg_history_config()
        dbname = cfg.resolve_user_history_db(owner_id)
        with cfg.connect(dbname, role_kind='reader') as hconn:
            attr = load_attribution_state(hconn)
            pm = attr.get('project_meta') if isinstance(attr, dict) else {}
            pm = pm if isinstance(pm, dict) else {}
            rows = hconn.execute(
                """
                SELECT project, COALESCE(display_name, ''), COALESCE(status, 'active')
                FROM em_runtime.context_project_registry
                ORDER BY project ASC
                """
            ).fetchall()
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for proj, display_name, status in rows:
            p = str(proj or '').strip()
            if not p or p.lower() in seen:
                continue
            seen.add(p.lower())
            meta = pm.get(p) if isinstance(pm.get(p), dict) else {}
            out.append({
                'project': p,
                'display_name': str(display_name or p).strip() or p,
                'status': str(meta.get('lifecycle') or status or 'active'),
                'managed': bool(meta.get('managed')),
            })
        return out
    except Exception:
        return []


def list_experiences(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    target = params.get('owner_id')
    inspect = str(params.get('inspect') or '') == '1'
    actor, owner_id, is_owner, _lib, _me = resolve_actor_and_library(
        console, session, target, need_experience=True, inspect=inspect,
    )
    can_ops = can_inspect_owner_ops(actor, is_owner, _lib, inspect=inspect)
    raw_status = str(params.get('status') or 'active').strip().lower()
    if not can_ops:
        if raw_status not in ('active', ''):
            raise V2ApiError('peer_status_forbidden', 403)
        raw_status = 'active'

    category = str(params.get('category') or '').strip()
    kind = str(params.get('kind') or '').strip()
    origin = str(params.get('origin') or '').strip()
    raw_project = params.get('project', '')
    if raw_project is not None and not isinstance(raw_project, str):
        raise V2ApiError('invalid_recall_options', 400)
    project = str(raw_project or '').strip()
    if len(project) > 300:
        raise V2ApiError('invalid_recall_options', 400)
    sort_by = str(params.get('sort') or 'default').strip().lower()
    if sort_by not in ('default', 'delivered_desc', 'used_desc', 'noise_desc'):
        sort_by = 'default'
    if not isinstance(params.get('q', ''), str):
        raise V2ApiError('invalid_recall_query', 400)
    query = params.get('q', '').strip()
    limit = clamp_int(params.get('limit'), 60, 1, 200)
    offset = clamp_int(params.get('offset'), 0, 0, 5000)

    clauses = ['owner_id = %s']
    args: list[Any] = [owner_id]
    if not can_ops:
        clauses.append("deleted_at IS NULL AND status = 'active'")
    elif raw_status == 'retired':
        clauses.append("status = 'retired'")
    elif raw_status and raw_status != 'all':
        clauses.append('deleted_at IS NULL AND status = %s')
        args.append(raw_status)
    else:
        clauses.append("(deleted_at IS NULL OR status = 'retired')")
    if category and category != 'all':
        clauses.append('category = %s')
        args.append(category)
    if kind and kind != 'all':
        clauses.append('kind = %s')
        args.append(kind)
    if origin and origin != 'all':
        clauses.append('origin = %s')
        args.append(origin)
    if project and project != 'all':
        if project == '__empty__':
            clauses.append("COALESCE(NULLIF(btrim(scope->>'project'), ''), NULLIF(btrim(scope->>'repo'), ''), '') = ''")
        else:
            clauses.append("lower(btrim(COALESCE(NULLIF(btrim(scope->>'project'), ''), NULLIF(btrim(scope->>'repo'), ''), ''))) = lower(btrim(%s))")
            args.append(project)

    where_sql = ' AND '.join(clauses)
    role = 'coordinator' if can_ops else 'reader'
    rec_filter = None if can_ops else str(actor['id'])
    with open_exp_pg(role=role) as (_settings, conn):
        searched = None
        if query:
            from evolvmem.web_v2.experience_search import search_notes
            searched = search_notes(conn, owner_id=owner_id, params=params,
                status=raw_status or 'all', category=category if category != 'all' else '',
                origin=origin if origin != 'all' else '', kind=kind if kind != 'all' else '',
                limit=limit, offset=offset)
            columns = ('id category kind problem solution reusable_experience misbelief scope evidence '
                       'status origin source_agent source_model occurrence_count importance pinned revision '
                       'valid_from valid_until last_used_at use_count created_at updated_at confidence_a confidence_b stability').split()
            note_ids = [str(note.get('id')) for note in searched['items'] if note.get('id')]
            stats_map = _fetch_note_recall_stats(conn, owner_id, note_ids, recipient_filter=rec_filter)
            items = []
            for note in searched['items']:
                nid = str(note.get('id') or '')
                item = _format_note_row(tuple(note.get(k) for k in columns), recall_stats=stats_map.get(nid))
                item.update({k: note[k] for k in ('match_types', 'cosine', 'keyword_score', 'score')})
                items.append(item)
            total = searched['total']
        else:
            total_row = conn.execute(f'SELECT COUNT(*) FROM experience_notes WHERE {where_sql}', args).fetchone()
            if sort_by == 'default':
                rows = conn.execute(
                    f"""
                    SELECT id, category, kind, problem, solution, reusable_experience, misbelief,
                           scope, evidence, status, origin, source_agent, source_model,
                           occurrence_count, importance, pinned, revision, valid_from, valid_until,
                           last_used_at, use_count, created_at, updated_at, confidence_a, confidence_b, stability
                    FROM experience_notes
                    WHERE {where_sql}
                    ORDER BY pinned DESC, updated_at DESC, id ASC
                    LIMIT %s OFFSET %s
                    """,
                    [*args, limit, offset],
                ).fetchall()
            else:
                order_sql = {
                    'delivered_desc': 'COALESCE(s.stat_delivered, 0) DESC, COALESCE(s.stat_adopted, 0) DESC, updated_at DESC, id ASC',
                    'used_desc': 'COALESCE(s.stat_adopted, 0) DESC, use_count DESC, COALESCE(s.stat_delivered, 0) DESC, updated_at DESC, id ASC',
                    'noise_desc': 'COALESCE(s.stat_unhelpful, 0) DESC, COALESCE(s.stat_delivered, 0) DESC, COALESCE(s.stat_adopted, 0) ASC, updated_at DESC, id ASC',
                }[sort_by]
                rec_sql = ' AND recipient_id = %s' if rec_filter is not None else ''
                cte_args: list[Any] = [owner_id]
                if rec_filter is not None:
                    cte_args.append(rec_filter)
                rows = conn.execute(
                    f"""
                    WITH imp_stats AS (
                        SELECT item_uid,
                               COUNT(*) FILTER (WHERE delivery_state = 'delivered')::int AS stat_delivered,
                               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND usage_result->>'adoption' = 'used')::int AS stat_adopted,
                               COUNT(*) FILTER (WHERE delivery_state = 'delivered' AND (usage_result IS NULL OR COALESCE(usage_result->>'adoption', 'unknown') <> 'used'))::int AS stat_unhelpful
                        FROM retrieval_impressions
                        WHERE owner_id = %s{rec_sql}
                        GROUP BY item_uid
                    )
                    SELECT id, category, kind, problem, solution, reusable_experience, misbelief,
                           scope, evidence, status, origin, source_agent, source_model,
                           occurrence_count, importance, pinned, revision, valid_from, valid_until,
                           last_used_at, use_count, created_at, updated_at, confidence_a, confidence_b, stability
                    FROM experience_notes
                    LEFT JOIN imp_stats s ON s.item_uid = experience_notes.id
                    WHERE {where_sql}
                    ORDER BY {order_sql}
                    LIMIT %s OFFSET %s
                    """,
                    [*cte_args, *args, limit, offset],
                ).fetchall()
            total = int(total_row[0]) if total_row else 0
            note_ids = [str(r[0]) for r in rows]
            stats_map = _fetch_note_recall_stats(conn, owner_id, note_ids, recipient_filter=rec_filter)
            items = [_format_note_row(r, recall_stats=stats_map.get(str(r[0]))) for r in rows]
        status_counts, cat_counts = _note_counts(conn, owner_id, is_owner=can_ops)
        proj_counts, unscoped_count = _note_project_counts(conn, owner_id, is_owner=can_ops)
        funnel = query_interception_funnel(conn, owner_id=owner_id) if can_ops else None

    allow_hist_catalog = bool(is_owner or (isinstance(_lib, dict) and _lib.get('can_read_history')))
    project_catalog = _load_history_project_catalog(owner_id, allow_history=allow_hist_catalog)
    display_by_low = {c['project'].lower(): c['display_name'] for c in project_catalog}
    for row_p in proj_counts:
        dn = display_by_low.get(row_p['project'].lower(), '')
        if dn and dn != row_p['project']:
            row_p['display_name'] = dn

    return {
        'ok': True,
        'owner_id': owner_id,
        'is_owner': is_owner,
        'can_inspect_owner_ops': can_ops,
        'total': total,
        'status_counts': status_counts,
        'category_counts': cat_counts,
        'projects': proj_counts,
        'unscoped_count': unscoped_count,
        'project_catalog': project_catalog,
        'interception_funnel': funnel,
        'items': items,
        **({'diagnostics': searched['diagnostics']} if searched else {}),
    }


def list_delivery_records(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    actor, owner, is_owner, _, _ = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=True,
        inspect=str(params.get('inspect') or '') == '1',
    )
    limit = clamp_int(params.get('limit'), 25, 1, 100)
    before = str(params.get('before_id') or '')
    if before and (not before.isascii() or not before.isdigit() or len(before) > 19
                   or not 0 < int(before) < 2**63):
        raise V2ApiError('invalid_delivery_cursor', 400)
    note_id = str(params.get('note_id') or '').strip()
    if len(note_id) > 128:
        raise V2ApiError('invalid_note_id', 400)
    session_id = str(params.get('session_id') or '').strip()
    if len(session_id) > 128 or any(ord(c) < 32 for c in session_id):
        raise V2ApiError('invalid_session_id', 400)
    adoption_filter = str(params.get('adoption') or '').strip().lower()
    if adoption_filter not in ('', 'all', 'used', 'not_used', 'inapplicable', 'unknown'):
        raise V2ApiError('invalid_delivery_filter', 400)
    outcome_filter = str(params.get('outcome') or '').strip().lower()
    if outcome_filter not in ('', 'all', 'success', 'failure', 'unknown'):
        raise V2ApiError('invalid_delivery_filter', 400)

    where_extra = ['d.id < %s']
    extra_args: list[Any] = [int(before) if before else 2**63 - 1]
    if note_id:
        where_extra.append('d.item_uid = %s')
        extra_args.append(note_id)
    if session_id:
        where_extra.append('d.session_id = %s')
        extra_args.append(session_id)
    if adoption_filter and adoption_filter != 'all':
        if adoption_filter == 'unknown':
            where_extra.append("(d.usage_result IS NULL OR COALESCE(d.usage_result->>'adoption', 'unknown') NOT IN ('used', 'not_used', 'inapplicable'))")
        else:
            where_extra.append("d.usage_result->>'adoption' = %s")
            extra_args.append(adoption_filter)
    if outcome_filter and outcome_filter != 'all':
        if outcome_filter == 'unknown':
            where_extra.append("(d.usage_result IS NULL OR COALESCE(d.usage_result->>'outcome', 'unknown') NOT IN ('success', 'failure'))")
        else:
            where_extra.append("d.usage_result->>'outcome' = %s")
            extra_args.append(outcome_filter)
    where_sql = ' AND '.join(where_extra)

    with open_exp_pg(role='reader') as (_, conn):
        rows = conn.execute(
            f"""
            WITH delivered AS (
                SELECT i.id,i.delivery_id,i.item_uid,i.channel,i.agent_client,i.model,i.delivered_at,
                       i.usage_result,i.outcome_check_status,i.session_id,i.project,
                       count(*) OVER (PARTITION BY i.item_uid,i.channel,i.agent_client,i.model) AS hits
                FROM retrieval_impressions i
                WHERE i.recipient_id=%s AND i.owner_id=%s AND i.delivery_state='delivered'
            )
            SELECT d.id,d.delivery_id,d.item_uid,n.id IS NOT NULL,n.problem,d.channel,d.agent_client,d.model,
                   d.delivered_at,d.usage_result,d.outcome_check_status,d.session_id,d.project,d.hits
            FROM delivered d LEFT JOIN experience_notes n
                ON n.owner_id=%s AND n.id=d.item_uid AND n.deleted_at IS NULL
                AND (%s OR n.status='active')
            WHERE {where_sql} ORDER BY d.id DESC LIMIT %s
            """,
            (actor['id'], owner, owner, is_owner, *extra_args, limit + 1),
        ).fetchall()
    can_rate = bool(is_owner and str(actor['id']) == str(owner))
    items = [_format_delivery_row(r, can_rate=can_rate) for r in rows[:limit]]
    return {
        'ok': True,
        'items': items,
        'note_id': note_id or None,
        'session_id': session_id or None,
        'next_before_id': items[-1]['id'] if len(rows) > limit else None,
    }


def fetch_session_deliveries_for_history(
    conn,
    *,
    recipient_id: str,
    owner_id: str,
    authorized_exp_owners: list[str],
    can_ops: bool,
    can_rate: bool,
    session_ids: list[str],
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return chronological confirmed deliveries recalled inside a History session, enforcing note ACL."""
    clean_sids = [s for s in dict.fromkeys(str(x or '').strip() for x in session_ids) if s]
    clean_owners = [o for o in dict.fromkeys(str(x or '').strip() for x in authorized_exp_owners) if o]
    if not clean_sids or not clean_owners:
        return []
    rows = conn.execute(
        """
        SELECT i.id, i.delivery_id, i.item_uid, n.id IS NOT NULL, n.problem,
               i.channel, i.agent_client, i.model, i.delivered_at, i.usage_result,
               i.outcome_check_status, i.session_id, i.project,
               count(*) OVER (PARTITION BY i.owner_id, i.item_uid, i.channel, i.agent_client, i.model) AS hits,
               i.owner_id, n.category, n.kind, n.reusable_experience, n.solution,
               i.rank, i.score, i.match_types
        FROM retrieval_impressions i
        LEFT JOIN experience_notes n
          ON n.owner_id = i.owner_id
         AND n.id = i.item_uid
         AND n.deleted_at IS NULL
         AND ((%s AND i.owner_id = %s) OR n.status = 'active')
        WHERE i.recipient_id = %s
          AND i.owner_id = ANY(%s)
          AND i.delivery_state = 'delivered'
          AND i.session_id = ANY(%s)
          AND ((%s AND i.owner_id = %s) OR n.id IS NOT NULL)
        ORDER BY i.delivered_at ASC NULLS LAST, i.id ASC
        LIMIT %s
        """,
        (can_ops, owner_id, recipient_id, clean_owners, clean_sids, can_ops, owner_id, max(1, min(200, int(limit)))),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for r in rows:
        row_owner = str(r[14] or '')
        item = _format_delivery_row(r[:14], can_rate=bool(can_rate and row_owner == owner_id))
        item['owner_id'] = row_owner
        item['category'] = str(r[15] or '')
        item['kind'] = str(r[16] or 'pitfall')
        item['reusable_experience'] = str(r[17] or '')[:1200]
        item['solution'] = str(r[18] or '')[:1200]
        item['rank'] = int(r[19]) if r[19] is not None else None
        item['score'] = round(float(r[20]), 4) if r[20] is not None else None
        item['match_types'] = list(r[21]) if isinstance(r[21], (list, tuple)) else jval(r[21], [])
        items.append(item)
    return items


def fetch_session_recall_summaries_for_history(
    conn,
    *,
    recipient_id: str,
    owner_id: str,
    authorized_exp_owners: list[str],
    can_ops: bool,
    session_ids: list[str],
) -> dict[str, dict[str, int]]:
    """Batch-aggregate delivered/adopted/outcome counts per session_id for History session list badges."""
    clean_sids = [s for s in dict.fromkeys(str(x or '').strip() for x in session_ids) if s]
    clean_owners = [o for o in dict.fromkeys(str(x or '').strip() for x in authorized_exp_owners) if o]
    if not clean_sids or not clean_owners:
        return {}
    rows = conn.execute(
        """
        SELECT i.session_id,
               COUNT(*)::int AS delivered_count,
               COUNT(DISTINCT i.item_uid)::int AS unique_notes,
               COUNT(*) FILTER (WHERE i.usage_result->>'adoption' = 'used')::int AS adopted_count,
               COUNT(*) FILTER (WHERE i.usage_result->>'adoption' = 'used' AND i.usage_result->>'outcome' = 'success')::int AS success_count,
               COUNT(*) FILTER (WHERE i.usage_result->>'adoption' = 'used' AND i.usage_result->>'outcome' = 'failure')::int AS failure_count,
               COUNT(*) FILTER (WHERE i.usage_result->>'adoption' = 'not_used')::int AS not_used_count,
               COUNT(*) FILTER (WHERE i.usage_result->>'adoption' = 'inapplicable')::int AS inapplicable_count,
               COUNT(*) FILTER (WHERE i.usage_result IS NULL OR COALESCE(i.usage_result->>'adoption', 'unknown') NOT IN ('used', 'not_used', 'inapplicable'))::int AS unknown_count
        FROM retrieval_impressions i
        LEFT JOIN experience_notes n
          ON n.owner_id = i.owner_id
         AND n.id = i.item_uid
         AND n.deleted_at IS NULL
         AND ((%s AND i.owner_id = %s) OR n.status = 'active')
        WHERE i.recipient_id = %s
          AND i.owner_id = ANY(%s)
          AND i.delivery_state = 'delivered'
          AND i.session_id = ANY(%s)
          AND ((%s AND i.owner_id = %s) OR n.id IS NOT NULL)
        GROUP BY i.session_id
        """,
        (can_ops, owner_id, recipient_id, clean_owners, clean_sids, can_ops, owner_id),
    ).fetchall()
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        sid = str(r[0] or '')
        if not sid:
            continue
        out[sid] = {
            'delivered_count': int(r[1] or 0),
            'unique_notes': int(r[2] or 0),
            'adopted_count': int(r[3] or 0),
            'success_count': int(r[4] or 0),
            'failure_count': int(r[5] or 0),
            'not_used_count': int(r[6] or 0),
            'inapplicable_count': int(r[7] or 0),
            'unknown_count': int(r[8] or 0),
        }
    return out


def submit_delivery_feedback(console: Any, session: Any, body: dict[str, Any]) -> dict[str, Any]:
    actor, owner_id, _is_owner, _lib, _me = resolve_actor_and_library(
        console, session, body.get('owner_id'), need_experience=True, require_write=True,
    )
    raw_id = body.get('impression_id')
    if type(raw_id) is not int or not 0 < raw_id < 2**63:
        raise V2ApiError('invalid_impression_id', 400)
    verdict = str(body.get('verdict') or '').strip().lower()
    if verdict not in _MANUAL_VERDICTS:
        raise V2ApiError('invalid_delivery_verdict', 400)
    note_text = str(body.get('note') or '').strip()[:400]
    adoption, outcome = _MANUAL_VERDICTS[verdict]

    with open_exp_pg(role='coordinator') as (settings, conn):
        with conn.transaction():
            row = conn.execute(
                """
                SELECT i.id, i.delivery_id, i.item_uid, i.usage_result
                FROM retrieval_impressions i
                WHERE i.id = %s AND i.owner_id = %s AND i.recipient_id = %s AND i.delivery_state = 'delivered'
                FOR UPDATE
                """,
                (raw_id, owner_id, str(actor['id'])),
            ).fetchone()
            if not row:
                raise V2ApiError('delivery_not_found', 404)
            imp_id, _did, item_uid, prior = row
            prior_source = prior.get('source') if isinstance(prior, dict) and isinstance(prior.get('source'), dict) else None
            usage_result: dict[str, Any] = {
                'adoption': adoption,
                'outcome': outcome,
                'reason': 'owner_manual_feedback',
                'note': note_text,
                'evidence': [{'kind': 'owner_manual', 'actor': str(actor['id'])}],
                'reported_at': datetime.now(timezone.utc).isoformat(),
                'rules_version': RULES_VERSION,
                'llm_calls': 0,
            }
            if isinstance(prior, dict) and isinstance(prior.get('agent_report'), dict):
                usage_result['agent_report'] = prior['agent_report']
            elif isinstance(prior, dict) and prior.get('reason') == 'agent_explicit_report':
                usage_result['agent_report'] = prior
            if prior_source:
                usage_result['source'] = prior_source
            conn.execute(
                """
                UPDATE retrieval_impressions
                SET usage_result = %s,
                    outcome_check_status = 'manual_verified'
                WHERE id = %s
                """,
                (Jsonb(usage_result), imp_id),
            )
        confidence_updated = False
        try:
            res = conf_mod.refresh_note(conn, settings.ticket_secret, owner_id, str(item_uid))
            confidence_updated = 'experience' in (res or {})
        except ExperienceWriteError:
            confidence_updated = False

        updated_row = conn.execute(
            """
            WITH delivered AS (
                SELECT i.id,i.delivery_id,i.item_uid,i.channel,i.agent_client,i.model,i.delivered_at,
                       i.usage_result,i.outcome_check_status,i.session_id,i.project,
                       count(*) OVER (PARTITION BY i.item_uid,i.channel,i.agent_client,i.model) AS hits
                FROM retrieval_impressions i
                WHERE i.recipient_id=%s AND i.owner_id=%s AND i.delivery_state='delivered'
            )
            SELECT d.id,d.delivery_id,d.item_uid,n.id IS NOT NULL,n.problem,d.channel,d.agent_client,d.model,
                   d.delivered_at,d.usage_result,d.outcome_check_status,d.session_id,d.project,d.hits
            FROM delivered d LEFT JOIN experience_notes n
                ON n.owner_id=%s AND n.id=d.item_uid AND n.deleted_at IS NULL
            WHERE d.id = %s
            """,
            (str(actor['id']), owner_id, owner_id, imp_id),
        ).fetchone()
        note_row = conn.execute(
            """
            SELECT confidence_a, confidence_b, stability, use_count, last_used_at, status
            FROM experience_notes WHERE owner_id = %s AND id = %s
            """,
            (owner_id, str(item_uid)),
        ).fetchone()
        stats = _fetch_note_recall_stats(conn, owner_id, [str(item_uid)]).get(str(item_uid), _empty_recall_stats())

    return {
        'ok': True,
        'item': _format_delivery_row(updated_row, can_rate=True) if updated_row else None,
        'confidence_updated': confidence_updated,
        'recall_stats': stats,
        'note_confidence': (
            {
                'confidence_a': note_row[0],
                'confidence_b': note_row[1],
                'stability': note_row[2],
                'use_count': int(note_row[3] or 0),
                'last_used_at': iso(note_row[4]),
                'status': note_row[5],
            }
            if note_row else None
        ),
    }


def _load_session_excerpt_for_review(
    owner_id: str,
    session_id: str,
    delivered_at: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str]:
    """Load bounded dialogue excerpt from native archive first, then em_history messages."""
    from evolvmem.history_pg.archive_native import ArchiveSource as StoredArchive, open_native_archive
    from evolvmem.history_pg.candidate_reader import PgHistoryCandidateReader
    from evolvmem.history_pg.config import load_pg_history_config

    if not session_id:
        return [], None, 'llm_review_line'
    try:
        cfg = load_pg_history_config()
        dbname = cfg.resolve_user_history_db(owner_id)
    except Exception:
        return [], None, 'llm_review_line'

    try:
        with cfg.connect(dbname, role_kind='reader') as hconn:
            heads = hconn.execute(
                """
                SELECT a.id, h.device_id, u.source_format, h.sha256, a.payload_path, a.payload_sha256,
                       s.manifest_sha256, s.content_sha256, s.logical_bytes
                FROM em_runtime.lan_session_heads h
                JOIN em_runtime.lan_session_uploads u USING (device_id, session_id, sha256)
                JOIN em_runtime.session_archives a ON a.id = u.archive_id
                LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id = a.id
                WHERE h.session_id = %s AND a.state = 'available'
                  AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id = a.id)
                  AND u.received_bytes = u.total_bytes AND COALESCE(u.attribution_reason, '') != 'subagent_session'
                ORDER BY a.id DESC LIMIT 1
                """,
                (session_id,),
            ).fetchall()
        if heads:
            aid, device, fmt, digest, path, payload_sha, manifest, content, size = heads[0]
            stored = StoredArchive(aid, path, payload_sha, manifest or '', content or '', size)
            with open_native_archive(stored, namespace=dbname, cas_root=cfg.cas_root,
                                     session_id=session_id, expected_native_sha=digest) as stream:
                rows = list(_outcome_archive_rows(stream, fmt, session_id))
            excerpt = extract_native_turn_excerpt(rows, fmt, delivered_at)
            if excerpt:
                ref = {'archive_id': aid, 'device_id': device, 'sha256': digest, 'format': fmt}
                return excerpt, ref, 'llm_review_line'
    except Exception:
        pass

    try:
        with PgHistoryCandidateReader(cfg, dbname=dbname, user_id=owner_id) as reader:
            resolved = reader.resolve_session(session_id)
            if resolved.get('found') and isinstance(resolved.get('block'), dict):
                bid = str(resolved['block']['block_id'])
                page = reader.block_turn_page(bid, limit=80, tail=True)
                if page.get('ok'):
                    excerpt = extract_history_messages_excerpt(page.get('messages') or [], delivered_at)
                    if excerpt:
                        return excerpt, None, 'history_message'
    except Exception:
        pass
    return [], None, 'llm_review_line'


def ai_review_delivery(console: Any, session: Any, body: dict[str, Any]) -> dict[str, Any]:
    actor, owner_id, _is_owner, _lib, _me = resolve_actor_and_library(
        console, session, body.get('owner_id'), need_experience=True, require_write=True,
    )
    raw_id = body.get('impression_id')
    if type(raw_id) is not int or not 0 < raw_id < 2**63:
        raise V2ApiError('invalid_impression_id', 400)
    force = bool(body.get('force', False))

    with open_exp_pg(role='coordinator') as (_settings, conn):
        row = conn.execute(
            """
            SELECT i.id, i.item_uid, i.session_id, i.delivered_at, i.outcome_check_status, i.usage_result,
                   COALESCE(n.category, ''), COALESCE(n.problem, ''), COALESCE(n.solution, ''), COALESCE(n.reusable_experience, '')
            FROM retrieval_impressions i
            LEFT JOIN experience_notes n ON n.owner_id = i.owner_id AND n.id = i.item_uid
            WHERE i.id = %s AND i.owner_id = %s AND i.recipient_id = %s AND i.delivery_state = 'delivered'
            """,
            (raw_id, owner_id, str(actor['id'])),
        ).fetchone()
        if not row:
            raise V2ApiError('delivery_not_found', 404)
        imp_id, item_uid, chat_id, delivered_at, check_status, _prior, cat, prob, sol, reusable = row
        if check_status == 'manual_verified' and not force:
            raise V2ApiError('manual_feedback_exists', 409, '该记录已有人工校准结论，如需重新 AI 复核请确认覆盖。')
        if not (prob or sol or reusable):
            raise V2ApiError('experience_not_found', 404)

        excerpt, source_ref, ev_kind = _load_session_excerpt_for_review(owner_id, str(chat_id or ''), delivered_at)
        if not excerpt:
            raise V2ApiError('session_archive_unavailable', 404, '未在历史归档中找到该会话的对话片段，暂无法进行 AI 语义复核。')

        try:
            reviewed = review_delivery_with_llm(
                conn,
                owner_id=owner_id,
                session_id=str(chat_id or ''),
                experience={
                    'id': str(item_uid),
                    'category': str(cat),
                    'problem': str(prob),
                    'solution': str(sol),
                    'reusable_experience': str(reusable),
                },
                excerpt=excerpt,
                source_ref=source_ref,
                evidence_kind=ev_kind,
                rules_version=RULES_VERSION,
                raise_on_unavailable=True,
            )
        except BudgetDeferred as exc:
            raise V2ApiError('outcome_review_budget_deferred', 429, f'复核预算暂满：{exc.scope}') from None
        except LlmTransportError as exc:
            raise V2ApiError('outcome_review_llm_unavailable', 503, f'复核模型暂不可用：{exc}') from None
        if not isinstance(reviewed, dict):
            raise V2ApiError('outcome_review_failed', 502)

        with conn.transaction():
            conn.execute(
                """
                UPDATE retrieval_impressions
                SET usage_result = %s,
                    outcome_check_status = 'checked'
                WHERE id = %s AND owner_id = %s AND recipient_id = %s AND delivery_state = 'delivered'
                """,
                (Jsonb(reviewed), imp_id, owner_id, str(actor['id'])),
            )

        updated_row = conn.execute(
            """
            WITH delivered AS (
                SELECT i.id,i.delivery_id,i.item_uid,i.channel,i.agent_client,i.model,i.delivered_at,
                       i.usage_result,i.outcome_check_status,i.session_id,i.project,
                       count(*) OVER (PARTITION BY i.item_uid,i.channel,i.agent_client,i.model) AS hits
                FROM retrieval_impressions i
                WHERE i.recipient_id=%s AND i.owner_id=%s AND i.delivery_state='delivered'
            )
            SELECT d.id,d.delivery_id,d.item_uid,n.id IS NOT NULL,n.problem,d.channel,d.agent_client,d.model,
                   d.delivered_at,d.usage_result,d.outcome_check_status,d.session_id,d.project,d.hits
            FROM delivered d LEFT JOIN experience_notes n
                ON n.owner_id=%s AND n.id=d.item_uid AND n.deleted_at IS NULL
            WHERE d.id = %s
            """,
            (str(actor['id']), owner_id, owner_id, imp_id),
        ).fetchone()
    return {'ok': True, 'item': _format_delivery_row(updated_row, can_rate=True) if updated_row else None}


def get_experience_trace(console: Any, session: Any, note_id: str, params: dict[str, Any]) -> dict[str, Any]:
    target = params.get('owner_id')
    inspect = str(params.get('inspect') or '') == '1'
    actor, owner_id, is_owner, _lib, _me = resolve_actor_and_library(
        console, session, target, need_experience=True, inspect=inspect,
    )
    can_ops = can_inspect_owner_ops(actor, is_owner, _lib, inspect=inspect)
    role = 'coordinator' if can_ops else 'reader'
    rec_filter = None if can_ops else str(actor['id'])
    extra_filter = " AND status = 'active' AND deleted_at IS NULL" if not can_ops else ''
    with open_exp_pg(role=role) as (_settings, conn):
        row = conn.execute(
            f"""
            SELECT id, category, kind, problem, solution, reusable_experience, misbelief,
                   scope, evidence, status, origin, source_agent, source_model,
                   occurrence_count, importance, pinned, revision, valid_from, valid_until,
                   last_used_at, use_count, created_at, updated_at, confidence_a, confidence_b, stability
            FROM experience_notes
            WHERE owner_id = %s AND id = %s{extra_filter}
            """,
            (owner_id, note_id),
        ).fetchone()
        if not row:
            raise V2ApiError('experience_not_found', 404)
        stats_map = _fetch_note_recall_stats(conn, owner_id, [note_id], recipient_filter=rec_filter)
        note = _format_note_row(row, recall_stats=stats_map.get(note_id))

        rel_rows = conn.execute(
            """
            SELECT relation_id, from_uid, to_uid, relation, proposal_uid, reason, created_at
            FROM experience_relations
            WHERE owner_id = %s AND (from_uid = %s OR to_uid = %s)
            ORDER BY relation_id DESC LIMIT 30
            """,
            (owner_id, note_id, note_id),
        ).fetchall()
        relations = [
            {
                'relation_id': int(r[0]), 'from_uid': r[1], 'to_uid': r[2],
                'relation': r[3], 'proposal_uid': r[4],
                'confidence': None,
                'reason': r[5] or '', 'created_at': iso(r[6]),
            }
            for r in rel_rows
        ]
        if not can_ops:
            return {
                'ok': True, 'owner_id': owner_id, 'is_owner': is_owner,
                'can_inspect_owner_ops': False,
                'note': note, 'relations': relations,
                'events': [], 'trials': [], 'gate_chain': None,
            }

        ev_rows = conn.execute(
            """
            SELECT seq, event_id, action, actor_id, agent_client, model,
                   proposal_uid, request_id, rolled_back_by_seq, created_at
            FROM experience_events
            WHERE owner_id = %s AND note_id = %s
            ORDER BY seq DESC LIMIT 50
            """,
            (owner_id, note_id),
        ).fetchall()
        events = [
            {
                'seq': int(e[0]), 'event_id': e[1], 'action': e[2], 'actor_id': e[3],
                'agent_client': e[4] or '', 'model': e[5] or '',
                'proposal_uid': e[6], 'decision_id': None, 'request_id': e[7],
                'rolled_back_by_seq': e[8], 'created_at': iso(e[9]),
            }
            for e in ev_rows
        ]
        trial_rows = conn.execute(
            """
            SELECT id, challenger_note_id, incumbent_note_id, relation, proposal_uid,
                   required_successes, success_count, failure_count, status, created_at, updated_at
            FROM challenger_trials
            WHERE owner_id = %s AND (challenger_note_id = %s OR incumbent_note_id = %s)
            ORDER BY id DESC LIMIT 10
            """,
            (owner_id, note_id, note_id),
        ).fetchall()
        trials = [
            {
                'trial_id': int(t[0]), 'challenger_note_id': t[1], 'incumbent_note_id': t[2],
                'relation': t[3], 'proposal_uid': t[4], 'required_successes': int(t[5]),
                'success_count': int(t[6]), 'failure_count': int(t[7]),
                'status': t[8], 'created_at': iso(t[9]), 'updated_at': iso(t[10]),
            }
            for t in trial_rows
        ]
        prop_uid = next((e['proposal_uid'] for e in reversed(events) if e['proposal_uid']), None)
        if not prop_uid and trials:
            prop_uid = trials[0].get('proposal_uid')
        gate_chain = (
            fetch_proposal_gate_chain(conn, prop_uid, problem=note['problem'], scope=note['scope'])
            if prop_uid else None
        )

    return {
        'ok': True, 'owner_id': owner_id, 'is_owner': is_owner,
        'can_inspect_owner_ops': can_ops,
        'note': note, 'relations': relations,
        'events': events, 'trials': trials, 'gate_chain': gate_chain,
    }


def write_experience(console: Any, session: Any, body: dict[str, Any]) -> dict[str, Any]:
    actor, owner_id, _is_owner, _lib, _me = resolve_actor_and_library(
        console, session, body.get('owner_id'), need_experience=True, require_write=True,
    )
    action = str(body.get('action') or '').strip().lower()
    if action not in ('create', 'update', 'retire', 'delete', 'wake', 'sleep'):
        raise V2ApiError('invalid_experience_action', 400)
    req_id = str(body.get('request_id') or f'v2-manual-{uuid.uuid4().hex[:16]}').strip()
    note_id = str(body.get('note_id') or body.get('id') or '').strip() or None
    if action != 'create' and not note_id:
        raise V2ApiError('note_id_required', 400)
    expected_revision = body.get('expected_revision')
    if action in ('update', 'wake', 'sleep') and expected_revision is None:
        raise V2ApiError('expected_revision_required', 400)
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 1):
        raise V2ApiError('invalid_expected_revision', 400)

    cat = str(body.get('category') or '系统环境经验')
    kind = str(body.get('kind') or 'pitfall')
    if action in ('create', 'update'):
        if cat not in CATEGORIES:
            raise V2ApiError('invalid_category', 400)
        if kind not in VALID_KINDS:
            raise V2ApiError('invalid_kind', 400)
        if not (str(body.get('problem') or '').strip() and str(body.get('solution') or '').strip()
                and str(body.get('reusable_experience') or '').strip()):
            raise V2ApiError('empty_experience_fields', 400)

    scope_provided = action == 'update' and 'scope' in body and body.get('scope') is not None
    raw_scope = body.get('scope')
    if raw_scope is not None and not isinstance(raw_scope, dict):
        raise V2ApiError('invalid_experience_scope', 400)
    clean_scope: dict[str, Any] = {}
    if isinstance(raw_scope, dict):
        if len(raw_scope) > 20:
            raise V2ApiError('invalid_experience_scope', 400)
        for sk, sv in raw_scope.items():
            if not isinstance(sk, str) or not 1 <= len(sk) <= 100 or sk == 'error_signature':
                continue
            if sv is None:
                continue
            sval = str(sv).strip() if isinstance(sv, str) else sv
            if isinstance(sval, str):
                if not sval:
                    continue
                if len(sval) > (200 if sk in ('project', 'repo') else 1000):
                    raise V2ApiError('invalid_experience_scope', 400)
            clean_scope[sk] = sval

    with open_exp_pg(role='coordinator') as (settings, conn):
        issuer = TicketIssuer(settings.ticket_secret, gate_id='manual_console_v2')
        writer = ExperienceWriter(settings.ticket_secret)
        ticket = issuer.issue(
            proposal_uid=f'manual:{req_id}',
            decision_id=f'user_fast:{uuid.uuid4().hex[:16]}',
            lane='user_fast',
        )
        op = Op(
            action=action,
            owner_id=owner_id,
            actor_id=str(actor['id']),
            request_id=req_id,
            note_id=note_id,
            category=cat if action in ('create', 'update') else None,
            problem=str(body.get('problem') or '').strip() if action in ('create', 'update') else None,
            solution=str(body.get('solution') or '').strip() if action in ('create', 'update') else None,
            reusable_experience=str(body.get('reusable_experience') or '').strip() if action in ('create', 'update') else None,
            expected_revision=expected_revision,
            origin='manual',
            kind=kind if action in ('create', 'update') else None,
            misbelief=str(body.get('misbelief') or '').strip(),
            scope=clean_scope,
            update_scope=scope_provided,
            evidence=body.get('evidence') if isinstance(body.get('evidence'), list) else [],
            importance=clamp_int(body.get('importance'), 5, 1, 10),
            pinned=bool(body.get('pinned', False)),
        )
        try:
            applied = writer.apply(conn, ticket, op)
        except ExperienceWriteError as exc:
            raise V2ApiError(exc.code, exc.status) from None

    return {
        'ok': True,
        'note': applied.get('experience'),
        'replayed': bool(applied.get('replayed', False)),
        'http_status': int(applied.get('http_status') or (201 if action == 'create' else 200)),
    }


def handle_model_rollback(console: Any, session: Any, body: dict[str, Any]) -> dict[str, Any]:
    actor, owner_id, _is_owner, _lib, _me = resolve_actor_and_library(
        console, session, body.get('owner_id'), need_experience=True, require_write=True,
    )
    mode = str(body.get('mode') or 'dry_run').strip().lower()
    if mode not in ('dry_run', 'execute'):
        raise V2ApiError('invalid_rollback_mode', 400)

    with open_exp_pg(role='coordinator') as (settings, conn):
        svc = ModelRollbackService(ticket_secret=settings.ticket_secret)
        try:
            if mode == 'dry_run':
                plan = svc.plan_model_rollback(
                    conn,
                    owner_id=owner_id,
                    agent_client=str(body.get('agent_client') or '').strip(),
                    model=str(body.get('model') or '').strip(),
                    since=parse_iso_dt(body.get('since')),
                    until=parse_iso_dt(body.get('until')),
                )
                return {
                    'ok': True,
                    'mode': 'dry_run',
                    'plan': {
                        'plan_id': plan.plan_id,
                        'owner_id': plan.owner_id,
                        'agent_client': plan.agent_client,
                        'model': plan.model,
                        'since_iso': plan.since_iso,
                        'until_iso': plan.until_iso,
                        'event_seqs': list(plan.event_seqs),
                        'operations': list(plan.operations),
                        'pre_state_digest': plan.pre_state_digest,
                        'signature': plan.signature,
                    },
                }

            raw_plan = body.get('plan')
            if not isinstance(raw_plan, dict):
                raise V2ApiError('dry_run_plan_required', 400)
            req_id = str(body.get('request_id') or f'rb-{uuid.uuid4().hex[:16]}').strip()
            plan = RollbackPlan(
                plan_id=str(raw_plan.get('plan_id') or ''),
                owner_id=owner_id,
                agent_client=str(raw_plan.get('agent_client') or ''),
                model=str(raw_plan.get('model') or ''),
                since_iso=raw_plan.get('since_iso'),
                until_iso=raw_plan.get('until_iso'),
                event_seqs=tuple(int(s) for s in (raw_plan.get('event_seqs') or ())),
                operations=tuple(dict(op) for op in (raw_plan.get('operations') or ())),
                pre_state_digest=str(raw_plan.get('pre_state_digest') or ''),
                signature=str(raw_plan.get('signature') or ''),
            )
            res = svc.execute_model_rollback(conn, plan=plan, actor_id=str(actor['id']), request_id=req_id)
            return {**res, 'mode': 'execute'}
        except RollbackPlanRequiredError as exc:
            raise V2ApiError(exc.code, exc.status) from None
        except ExperienceWriteError as exc:
            raise V2ApiError(exc.code, exc.status) from None
