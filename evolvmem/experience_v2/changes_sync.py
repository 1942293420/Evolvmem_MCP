"""Stage 2 Task 2.10: Incremental experience change feed, PG LISTEN/NOTIFY & PG recall."""
from __future__ import annotations

from datetime import datetime
import json
import re
import uuid
from typing import Any

import psycopg

from .outcome_rules import command_keys

_CHANNEL_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')
_TERM_RE = re.compile(r'[A-Za-z0-9_.-]{2,}|[\u4e00-\u9fff]{1,2}')


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat(timespec='seconds')
    return str(val)


def _extract_terms(text: str) -> set[str]:
    lowered = (text or '').lower()
    return {m.group(0) for m in _TERM_RE.finditer(lowered)}


class ExperienceChangeListener:
    """Dedicated autocommit psycopg listener subscribing to PG LISTEN experience_changes."""

    def __init__(self, dsn: str, *, channel: str = 'experience_changes'):
        if not _CHANNEL_RE.fullmatch(channel):
            raise ValueError('invalid_notify_channel')
        self._dsn = dsn
        self._channel = channel
        self._conn = None

    def __enter__(self) -> ExperienceChangeListener:
        self._conn = psycopg.connect(self._dsn, autocommit=True)
        self._conn.execute(f'LISTEN {self._channel}')
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def poll(self, *, timeout: float = 1.0, max_events: int = 32) -> list[dict[str, Any]]:
        if self._conn is None:
            raise RuntimeError('listener_not_open')
        events: list[dict[str, Any]] = []
        for notify in self._conn.notifies(timeout=max(0.05, float(timeout)), stop_after=max(1, int(max_events))):
            try:
                payload = json.loads(notify.payload)
            except Exception:
                payload = {'raw': notify.payload}
            if isinstance(payload, dict):
                payload.setdefault('channel', notify.channel)
                events.append(payload)
            break_check = len(events) >= max_events
            if break_check:
                break
        return events


def changes_since(
    conn,
    *,
    owner_id: str,
    cursor: int = 0,
    limit: int = 50,
    bootstrap_only: bool = False,
) -> dict[str, Any]:
    if not owner_id:
        raise ValueError('owner_required')
    safe_cursor = max(0, int(cursor))
    safe_limit = max(1, min(int(limit), 200))

    max_row = conn.execute(
        'SELECT COALESCE(MAX(seq), 0) FROM experience_events WHERE owner_id = %s',
        (owner_id,),
    ).fetchone()
    latest_seq = int(max_row[0] if max_row else 0)

    if bootstrap_only:
        return {
            'ok': True,
            'cursor': safe_cursor,
            'next_cursor': latest_seq,
            'has_more': False,
            'changes': [],
        }

    rows = conn.execute(
        """
        SELECT e.seq, e.event_id, e.action, e.note_id, e.agent_client, e.model,
               e.after_json, e.created_at,
               n.status, n.deleted_at, n.category, n.problem, n.solution, n.reusable_experience, n.revision
        FROM experience_events AS e
        LEFT JOIN experience_notes AS n
          ON n.owner_id = e.owner_id AND n.id = e.note_id
        WHERE e.owner_id = %s AND e.seq > %s
          AND (e.action <> 'feedback_score' OR
               (e.before_json->>'status') IS DISTINCT FROM (e.after_json->>'status'))
        ORDER BY e.seq ASC
        LIMIT %s
        """,
        (owner_id, safe_cursor, safe_limit + 1),
    ).fetchall()

    has_more = len(rows) > safe_limit
    page = rows[:safe_limit]
    next_cursor = int(page[-1][0]) if has_more else max(safe_cursor, latest_seq, int(page[-1][0]) if page else 0)
    changes: list[dict[str, Any]] = []
    for row in page:
        seq, event_id, action, note_id, agent_client, model, after_json, created_at = row[:8]
        n_status, n_deleted_at, n_cat, n_prob, n_sol, n_reusable, n_rev = row[8:]
        tombstone = bool(n_deleted_at is not None or n_status in ('retired', 'dormant') or action in ('delete', 'retire'))
        changes.append({
            'seq': int(seq),
            'event_id': event_id,
            'action': action,
            'note_id': note_id,
            'agent_client': agent_client or '',
            'model': model or '',
            'created_at': _iso(created_at),
            'tombstone': tombstone,
            'note': (
                None if tombstone else {
                    'id': note_id,
                    'category': n_cat or (after_json or {}).get('category', ''),
                    'problem': n_prob or (after_json or {}).get('problem', ''),
                    'solution': n_sol or (after_json or {}).get('solution', ''),
                    'reusable_experience': n_reusable or (after_json or {}).get('reusable_experience', ''),
                    'revision': int(n_rev or (after_json or {}).get('revision', 1)),
                }
            ),
        })

    return {
        'ok': True,
        'cursor': safe_cursor,
        'next_cursor': next_cursor,
        'has_more': has_more,
        'changes': changes,
    }


def _shrink_preview_to_budget(preview: dict[str, Any], max_chars: int) -> dict[str, Any] | None:
    """Trim only long text fields on the #1 hit when a caller passes a tight max_chars."""
    trimmed = dict(preview)
    for sol_cap, exp_cap, prob_cap in ((600, 300, 240), (320, 160, 180), (160, 80, 120), (80, 40, 80)):
        trimmed['problem'] = str(preview.get('problem') or '')[:prob_cap]
        trimmed['solution'] = str(preview.get('solution') or '')[:sol_cap]
        trimmed['reusable_experience'] = str(preview.get('reusable_experience') or '')[:exp_cap]
        trimmed['steps'] = [trimmed['solution'][:min(300, sol_cap)]]
        trimmed['applicability'] = [trimmed['reusable_experience'][:min(150, exp_cap)]]
        cost = len(json.dumps(trimmed, ensure_ascii=False, separators=(',', ':')))
        if cost <= max_chars:
            return trimmed
    return None


def _build_experience_preview(
    note: dict[str, Any],
    *,
    project: str,
    observed: dict[str, Any],
    match_reason: str,
) -> dict[str, Any]:
    scope = note['scope'] if isinstance(note['scope'], dict) else {}
    evidence = note['evidence'] if isinstance(note['evidence'], list) else []
    scope_project = str(scope.get('project') or scope.get('repo') or '')
    verification = [e for e in evidence if isinstance(e, dict)]
    return {
        'id': note['id'], 'owner_id': note['owner_id'], 'project': scope_project,
        'category': note['category'], 'problem': note['problem'][:300],
        'solution': note['solution'][:1200],
        'reusable_experience': note['reusable_experience'][:600],
        'conditions': scope, 'steps': [note['solution'][:600]],
        'applicability': [note['reusable_experience'][:300]], 'exclusions': [],
        'transferable': not bool(scope_project), 'parent_experience_id': None,
        'validation_level': ('user_authored' if note['origin'] == 'manual'
            else 'evidence_available' if verification else 'active'),
        'success_count': sum(e.get('outcome') in ('success', 'confirmed') for e in verification),
        'failure_count': sum(e.get('outcome') in ('failure', 'contradicted') for e in verification),
        'occurrence_count': int(note['occurrence_count']), 'verification': verification[:2],
        'score': round(note['score'], 4), 'keyword_score': note['keyword_score'],
        'cosine': note['cosine'], 'match_types': note['match_types'],
        'match_reason': match_reason,
        'adaptation_required': bool(scope_project.strip().lower() != project.strip().lower() or any(
            k not in observed for k in scope if k not in ('project', 'repo'))),
        'instruction': '结合当前项目与约束核对前置条件后再执行。',
        'delivery_id': str(uuid.uuid4()),
    }


def _append_preview_and_impression(
    conn,
    *,
    selected: list[dict[str, Any]],
    used_chars: int,
    max_chars: int,
    note: dict[str, Any],
    preview: dict[str, Any],
    session_id: str | None,
    channel: str,
    agent_client: str,
    model: str,
    owner_id: str,
    project: str,
    until: float | None,
) -> int:
    from evolvmem.experience_v2.hybrid_search import _budget

    cost = len(json.dumps(preview, ensure_ascii=False, separators=(',', ':')))
    if used_chars + cost > max_chars:
        if not selected:
            fitted = _shrink_preview_to_budget(preview, max_chars)
            if fitted is None:
                return used_chars
            preview = fitted
            cost = len(json.dumps(preview, ensure_ascii=False, separators=(',', ':')))
        else:
            return used_chars
    selected.append(preview)
    used_chars += cost
    _budget(conn, until)
    conn.execute(
        """INSERT INTO retrieval_impressions
            (owner_id,item_uid,session_id,channel,rank,agent_client,model,delivery_id,recipient_id,
             project,score,match_types,outcome_command_keys,delivery_state)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'offered')""",
        (note['owner_id'], note['id'], session_id, channel, len(selected), agent_client or '', model or '',
         preview['delivery_id'], owner_id, project, note['score'], list(note['match_types']), command_keys(preview['solution'])),
    )
    return used_chars


def _fetch_l0_pinned_rows(
    conn,
    owner_ids: list[str],
    project: str,
    limit: int,
) -> list[tuple[str, str, str, str]]:
    if not owner_ids or limit <= 0:
        return []
    proj = str(project or '').strip()
    cur = conn.execute(
        """SELECT id, category, problem, reusable_experience
             FROM experience_notes
            WHERE owner_id = ANY(%s::text[])
              AND status = 'active'
              AND deleted_at IS NULL
              AND pinned = TRUE
              AND (valid_from IS NULL OR valid_from <= CURRENT_TIMESTAMP)
              AND (valid_until IS NULL OR valid_until > CURRENT_TIMESTAMP)
              AND (coalesce(scope->>'project', scope->>'repo', '') = ''
                   OR (%s <> '' AND lower(btrim(coalesce(scope->>'project', scope->>'repo', ''))) = lower(btrim(%s))))
            ORDER BY CASE WHEN %s <> '' AND lower(btrim(coalesce(scope->>'project', scope->>'repo', ''))) = lower(btrim(%s))
                          THEN 0 ELSE 1 END,
                     importance DESC, updated_at DESC, id ASC
            LIMIT %s""",
        (owner_ids, proj, proj, proj, proj, int(limit)),
    )
    return list(cur.fetchall() or [])


def experience_catalog_summary(
    conn,
    *,
    owner_ids: list[str],
    project: str = '',
    pinned_enabled: bool = True,
    pinned_limit: int = 5,
    pinned_max_chars: int = 500,
) -> dict[str, Any]:
    """Return read-only active experience counts by category and optional L0 pinned ironclad rules."""
    owners = list(dict.fromkeys(str(o).strip() for o in (owner_ids or []) if str(o).strip()))
    if not owners:
        return {'total': 0, 'by_category': {}, 'habit_count': 0, 'project_count': 0, 'pinned_rules': []}
    proj = str(project or '').strip()
    rows = conn.execute(
        """SELECT category,
                  count(*)::int AS cnt,
                  count(*) FILTER (WHERE kind = 'habit')::int AS habit_cnt,
                  count(*) FILTER (
                      WHERE %s <> '' AND lower(btrim(COALESCE(scope->>'project', scope->>'repo', ''))) = lower(btrim(%s))
                  )::int AS proj_cnt
             FROM experience_notes
            WHERE owner_id = ANY(%s::text[])
              AND status = 'active'
              AND deleted_at IS NULL
              AND (valid_from IS NULL OR valid_from <= CURRENT_TIMESTAMP)
              AND (valid_until IS NULL OR valid_until > CURRENT_TIMESTAMP)
            GROUP BY category
            ORDER BY cnt DESC, category ASC""",
        (proj, proj, owners),
    ).fetchall()
    by_category: dict[str, int] = {}
    total = habit_count = project_count = 0
    for cat, cnt, hcnt, pcnt in rows:
        c_int = int(cnt or 0)
        if cat:
            by_category[str(cat)] = c_int
        total += c_int
        habit_count += int(hcnt or 0)
        project_count += int(pcnt or 0)
    pinned_rules: list[dict[str, str]] = []
    if pinned_enabled and pinned_limit > 0 and pinned_max_chars > 0:
        used_chars = 0
        for nid, cat, problem, reusable in _fetch_l0_pinned_rows(conn, owners, proj, int(pinned_limit)):
            rule_text = ' '.join(str(reusable or problem or '').split())[:80]
            if not rule_text:
                continue
            if used_chars + len(rule_text) > pinned_max_chars:
                if not pinned_rules and pinned_max_chars > 0:
                    rule_text = rule_text[:pinned_max_chars]
                else:
                    break
            used_chars += len(rule_text)
            pinned_rules.append({
                'id': str(nid),
                'category': str(cat or ''),
                'rule': rule_text,
            })
    return {
        'total': total,
        'by_category': by_category,
        'habit_count': habit_count,
        'project_count': project_count,
        'pinned_rules': pinned_rules,
    }


def get_pg_experiences_by_ids(
    conn,
    *,
    owner_id: str,
    ids: list[str],
    session_id: str,
    project: str = '',
    max_chars: int = 8000,
    agent_client: str = '',
    model: str = '',
    deadline: float | None = None,
    authorized_owner_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch full L2 details for 1-5 experience IDs and record mcp_expand impressions."""
    import time
    from evolvmem.experience_v2.hybrid_search import _budget

    if (not isinstance(owner_id, str) or not owner_id.strip()
            or not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128
            or not isinstance(project, str) or len(project) > 300):
        raise ValueError('invalid_recall_arguments')
    if type(max_chars) is not int or not 1 <= max_chars <= 16000:
        raise ValueError('invalid_recall_budget')
    if (not isinstance(ids, (list, tuple)) or not 1 <= len(ids) <= 5
            or any(not isinstance(i, str) or not i.strip() or len(i) > 128 for i in ids)):
        raise ValueError('invalid_recall_arguments')
    dedup_ids = list(dict.fromkeys(i.strip() for i in ids))
    owners = [owner_id] if authorized_owner_ids is None else list(
        dict.fromkeys(str(o).strip() for o in authorized_owner_ids if str(o).strip())
    )
    if not owners:
        raise ValueError('invalid_authorized_owners')

    started = time.monotonic()
    until = min(started + 1.8, deadline) if deadline is not None else started + 1.8
    if until <= started:
        raise TimeoutError('experience_recall_deadline_exceeded')
    _budget(conn, until)

    cur = conn.execute(
        """SELECT n.id, n.owner_id, n.category, n.kind, n.origin, n.problem, n.solution,
                  n.reusable_experience, n.scope, n.evidence, n.occurrence_count
             FROM experience_notes n
            WHERE n.owner_id = ANY(%s::text[])
              AND n.id = ANY(%s::text[])
              AND n.status = 'active'
              AND n.deleted_at IS NULL
              AND (n.valid_from IS NULL OR n.valid_from <= CURRENT_TIMESTAMP)
              AND (n.valid_until IS NULL OR n.valid_until > CURRENT_TIMESTAMP)""",
        (owners, dedup_ids),
    )
    cols = [d.name for d in cur.description]
    owner_rank = {o: idx for idx, o in enumerate(owners)}
    by_id: dict[str, dict[str, Any]] = {}
    for row in cur.fetchall():
        note = dict(zip(cols, row))
        nid = str(note['id'])
        prev = by_id.get(nid)
        cur_pri = (0 if note['owner_id'] == owner_id else 1, owner_rank.get(note['owner_id'], len(owners)))
        if prev is None:
            by_id[nid] = note
        else:
            prev_pri = (0 if prev['owner_id'] == owner_id else 1, owner_rank.get(prev['owner_id'], len(owners)))
            if cur_pri < prev_pri:
                by_id[nid] = note

    selected: list[dict[str, Any]] = []
    used_chars = 0
    for nid in dedup_ids:
        note = by_id.get(nid)
        if note is None:
            continue
        note.update(score=1.0, keyword_score=1.0, cosine=None, match_types=['expand'])
        preview = _build_experience_preview(
            note, project=project, observed={}, match_reason='按需展开 (L2)',
        )
        used_chars = _append_preview_and_impression(
            conn,
            selected=selected,
            used_chars=used_chars,
            max_chars=max_chars,
            note=note,
            preview=preview,
            session_id=session_id,
            channel='mcp_expand',
            agent_client=agent_client,
            model=model,
            owner_id=owner_id,
            project=project,
            until=until,
        )
    _budget(conn, until)
    conn.commit()
    return {
        'results': selected,
        'count': len(selected),
        'missing_ids': [i for i in dedup_ids if i not in by_id],
        'used_chars': used_chars,
        'source': 'pg_experience_v2',
        'channel': 'mcp_expand',
        'feedback_hint': '采纳或跳过展开的经验后，请调用 experience_feedback_report 回报 delivery_id、adoption 和 outcome。',
    }


def recall_pg_experiences(
    conn,
    *,
    owner_id: str,
    query: str | None = None,
    project: str = '',
    constraints: dict[str, Any] | None = None,
    category: str | None = None,
    mode: str = 'full',
    max_chars: int = 3600,
    channel: str = 'mcp',
    session_id: str | None = None,
    agent_client: str = '',
    model: str = '',
    deadline: float | None = None,
    embedding_client=None,
    authorized_owner_ids: list[str] | None = None,
    tuning: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Adapt shared retrieval to MCP previews; only this adapter logs exposures.

    authorized_owner_ids must come from the authenticated host, never tool args.
    Without it, a request can only search its own owner_id.
    """
    import time
    from evolvmem.experience_v2.hybrid_search import hybrid_search, _validate, _budget
    from evolvmem.experience_v2.recall_tuning import (
        VALID_CATEGORIES, channel_search_params, normalize_recall_tuning,
    )

    if not owner_id or mode not in ('full', 'hook'):
        raise ValueError('invalid_recall_arguments')
    if type(max_chars) is not int or not 1 <= max_chars <= 16000:
        raise ValueError('invalid_recall_budget')
    cat_filter = str(category).strip() if isinstance(category, str) and category.strip() else None
    if category is not None and (not isinstance(category, str) or (cat_filter is not None and cat_filter not in VALID_CATEGORIES)):
        raise ValueError('invalid_recall_filter')

    eff_tuning = normalize_recall_tuning(tuning)
    if channel == 'context-trigger' and (
        not eff_tuning['context_trigger_enabled']
        or not eff_tuning['context_categories']
        or (cat_filter is not None and cat_filter not in eff_tuning['context_categories'])
    ):
        return {
            'results': [],
            'used_chars': 0,
            'source': 'pg_experience_v2',
            'diagnostics': {'disabled_by_policy': True, 'channel': channel, 'category': cat_filter or ''},
            'feedback_hint': '采纳或跳过召回经验后，请调用 experience_feedback_report 回报 delivery_id、adoption 和 outcome。',
        }

    owners = [owner_id] if authorized_owner_ids is None else authorized_owner_ids
    observed = {} if constraints is None else constraints
    chan_params = channel_search_params(eff_tuning, mode=mode, channel=channel)
    search_limit = int(chan_params['limit'])
    min_similarity = float(chan_params['min_similarity'])
    min_keyword_score = float(chan_params['min_keyword_score'])
    min_keyword_matches = int(chan_params['min_keyword_matches'])
    relative_floor = float(chan_params['relative_floor'])
    relative_margin = float(chan_params['relative_margin'])
    _validate(
        owners, query, None, None, observed, 'active', search_limit, 0,
        deadline, min_similarity, project,
        min_keyword_score=min_keyword_score, min_keyword_matches=min_keyword_matches,
    )
    started = time.monotonic()
    until = min(started + 1.8, deadline) if deadline is not None else started + 1.8
    if until <= started:
        raise TimeoutError('experience_recall_deadline_exceeded')

    exclude_ids: list[str] = []
    if mode == 'hook' and session_id:
        _budget(conn, until)
        rows = conn.execute(
            "SELECT DISTINCT item_uid FROM retrieval_impressions "
            "WHERE recipient_id=%s AND session_id=%s AND delivery_state='delivered'",
            (owner_id, session_id),
        ).fetchall()
        exclude_ids = [str(r[0]) for r in rows if r and r[0]]
    if channel == 'context-trigger' and eff_tuning['l0_pinned_enabled'] and int(eff_tuning['l0_pinned_limit']) > 0:
        _budget(conn, until)
        pinned_rows = _fetch_l0_pinned_rows(conn, owners, project, int(eff_tuning['l0_pinned_limit']))
        pinned_ids = [str(r[0]) for r in pinned_rows if r and r[0]]
        if pinned_ids:
            exclude_ids = list(dict.fromkeys([*exclude_ids, *pinned_ids]))

    vector, contract, embedding_error = None, None, ''
    try:
        if embedding_client is None:
            from evolvmem.experience_v2.embedding_client import EmbeddingClient
            embedding_client = EmbeddingClient.from_environment()
        if embedding_client is None:
            embedding_error = 'embedding_unconfigured'
        else:
            contract = embedding_client.retrieval_contract_id
            vector = embedding_client.encode_query(query.strip(), deadline=min(until - 0.2, time.monotonic() + .65))
    except Exception as exc:
        # Keep a stable reason without relaying service responses or secrets.
        code = getattr(exc, 'code', '') or str(exc)
        embedding_error = code if re.fullmatch(r'[a-z][a-z0-9_]{2,63}', code) else 'embedding_unavailable'
        vector, contract = None, None
    encoded = time.monotonic()
    extra_search_kw: dict[str, Any] = {}
    if channel == 'context-trigger' and cat_filter is None:
        extra_search_kw['categories'] = eff_tuning['context_categories']
    result = hybrid_search(
        conn, owner_ids=owners, query=query,
        query_vector=vector, contract_id=contract, project=project, constraints=observed,
        category=cat_filter,
        limit=search_limit, deadline=until,
        min_similarity=min_similarity, min_keyword_score=min_keyword_score,
        min_keyword_matches=min_keyword_matches, exclude_ids=exclude_ids or None,
        relative_floor=relative_floor, relative_margin=relative_margin,
        **extra_search_kw,
    )
    merged_items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    if channel == 'session-start':
        _budget(conn, until)
        proj_norm = project.strip()
        excl_sql = ' AND n.id <> ALL(%s)' if exclude_ids else ''
        excl_params = [exclude_ids] if exclude_ids else []
        cur = conn.execute(
            f"""SELECT n.id, n.owner_id, n.category, n.kind, n.origin, n.problem, n.solution,
                       n.reusable_experience, n.scope, n.evidence, n.occurrence_count
                  FROM experience_notes n
                 WHERE n.owner_id = ANY(%s)
                   AND n.deleted_at IS NULL
                   AND n.status = 'active'
                   AND n.kind = 'habit'
                   AND (coalesce(n.scope->>'project', n.scope->>'repo', '') = ''
                        OR (%s <> '' AND lower(coalesce(n.scope->>'project', n.scope->>'repo', '')) = lower(%s)))
                   {excl_sql}
                 ORDER BY CASE WHEN %s <> '' AND lower(coalesce(n.scope->>'project', n.scope->>'repo', '')) = lower(%s)
                               THEN 0 ELSE 1 END,
                          n.pinned DESC, n.importance DESC, n.updated_at DESC, n.id ASC
                 LIMIT 4""",
            (owners, proj_norm, proj_norm, *excl_params, proj_norm, proj_norm),
        )
        cols = [d.name for d in cur.description]
        for r in cur.fetchall():
            item = dict(zip(cols, r))
            item.update(score=1.0, keyword_score=1.0, cosine=None, match_types=['keyword'], _habit_startup=True)
            key = (str(item['owner_id']), str(item['id']))
            if key not in seen_keys:
                seen_keys.add(key)
                merged_items.append(item)
    for item in result['items']:
        key = (str(item['owner_id']), str(item['id']))
        if key not in seen_keys:
            seen_keys.add(key)
            merged_items.append(item)

    selected, used_chars = [], 0
    for note in merged_items:
        match_reason = (
            '个人常驻习惯' if note.get('_habit_startup')
            else 'PG关键词与语义匹配' if len(note['match_types']) == 2
            else 'PG语义匹配' if 'vector' in note['match_types'] else 'PG关键词匹配'
        )
        preview = _build_experience_preview(
            note, project=project, observed=observed, match_reason=match_reason,
        )
        used_chars = _append_preview_and_impression(
            conn,
            selected=selected,
            used_chars=used_chars,
            max_chars=max_chars,
            note=note,
            preview=preview,
            session_id=session_id,
            channel=channel,
            agent_client=agent_client,
            model=model,
            owner_id=owner_id,
            project=project,
            until=until,
        )
    _budget(conn, until)
    conn.commit()
    diagnostics = dict(result['diagnostics'])
    diagnostics['session_dedup_excluded'] = len(exclude_ids)
    diagnostics['tuning'] = {
        'channel': channel,
        'limit': search_limit,
        'min_similarity': min_similarity,
        'min_keyword_score': min_keyword_score,
        'min_keyword_matches': min_keyword_matches,
        'relative_floor': relative_floor,
        'relative_margin': relative_margin,
    }
    if embedding_error:
        diagnostics['embedding_error'] = embedding_error
    diagnostics.update(embedding_ms=round((encoded-started)*1000, 2),
                       total_ms=round((time.monotonic()-started)*1000, 2))
    return {'results': selected, 'used_chars': used_chars,
            'source': 'pg_experience_v2', 'diagnostics': diagnostics,
            'feedback_hint': '采纳或跳过召回经验后，请调用 experience_feedback_report 回报 delivery_id、adoption 和 outcome。'}
