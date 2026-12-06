"""Recall funnel and single-impression provenance for the v2 console."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone

from evolvmem.history_pg.config import load_pg_history_config
from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, DSH_FORMAT
from evolvmem.web_v2.api_experiences import _load_session_excerpt_for_review
from evolvmem.web_v2.common import (
    V2ApiError, can_inspect_owner_ops, clamp_int, iso, open_exp_pg, resolve_actor_and_library,
)

_SHANGHAI = timezone(timedelta(hours=8))
_FORMATS = {ANTIGRAVITY_FORMAT: 'antigravity', CODEX_FORMAT: 'codex', DSH_FORMAT: 'dsh', 'dsh-jsonl': 'dsh'}
_UNATTRIBUTED = {'', 'unknown', 'unified-mcp'}
_SOURCES = ('owner_manual_feedback', 'agent_explicit_report', 'archive_rule', 'llm_semantic_review', 'pending_unknown')
_TOTALS = ('recalled', 'offered_only', 'delivered', 'evaluated', 'adopted', 'helpful', 'failed',
           'used_unverified', 'not_used', 'inapplicable', 'unknown', 'legacy_unverified')
_DIMENSIONS = {'client': 'resolved_client', 'channel': 'channel', 'project': 'project', 'category': 'category'}


def _identity(console, session, params):
    inspect = str(params.get('inspect') or '') == '1'
    actor, owner, own, lib, me = resolve_actor_and_library(
        console, session, params.get('owner_id'), need_experience=True, inspect=inspect,
    )
    ops = can_inspect_owner_ops(actor, own, lib, inspect=inspect)
    scope = params.get('scope') or ('my_agent' if own else 'library')
    if scope not in ('library', 'my_agent'):
        raise V2ApiError('invalid_recall_scope')
    libraries = {str(row['id']): row for row in me.get('libraries', []) if row.get('id')}
    return dict(actor=actor['id'], owner=owner, own=own, lib=lib, ops=ops, libraries=libraries,
                scope=scope if ops else 'library')


def _history_allowed(view, recipient):
    # Check both the selected library's history capability and the archive's actual owner.
    return bool((view['own'] or view['lib'].get('can_read_history')) and recipient and (
        recipient == view['actor'] or view['libraries'].get(recipient, {}).get('can_read_history')))


def _historical_clients(recipient, sessions):
    try:
        cfg = load_pg_history_config()
        db = cfg.resolve_user_history_db(recipient)
        with cfg.connect(db, role_kind='reader') as conn:
            rows = conn.execute("""
                SELECT session_id, min(source_format) FROM em_runtime.lan_session_uploads
                WHERE session_id = ANY(%s)
                GROUP BY session_id HAVING count(DISTINCT source_format) = 1
            """, (sorted(sessions),)).fetchall()
        return {sid: _FORMATS[fmt] for sid, fmt in rows if fmt in _FORMATS}
    except Exception:
        # Older installations may lack archive storage, history credentials or this table.
        return {}


def _positive_id(raw, code):
    value = str(raw or '')
    if not value.isascii() or not value.isdigit() or len(value) > 19 or not 0 < int(value) < 2**63:
        raise V2ApiError(code)
    return int(value)


def _impressions(view, *, since=None, until=None, impression_id=None):
    from psycopg.rows import dict_row

    owner, actor = view['owner'], view['actor']
    own_rows = 'i.owner_id = %s' if view['ops'] else (
        "(i.owner_id = %s AND i.recipient_id = %s AND n.status = 'active' AND n.deleted_at IS NULL)"
    )
    args = [owner] if view['ops'] else [owner, actor]
    where = own_rows
    if view['scope'] == 'my_agent' or (impression_id is not None and view['own']):
        owners = [key for key, lib in view['libraries'].items() if key == actor or lib.get('can_read_experience')]
        my_rows = """(i.recipient_id = %s AND i.owner_id = ANY(%s)
                     AND (i.owner_id = %s OR (n.status = 'active' AND n.deleted_at IS NULL)))"""
        my_args = [actor, owners, actor]
        if impression_id is not None and view['own']:
            where, args = f'({own_rows} OR {my_rows})', args + my_args
        else:
            where, args = my_rows, my_args
    if since:
        where += ' AND i.created_at >= %s AND i.created_at < %s'
        args.extend([since, until])
    if impression_id is not None:
        where += ' AND i.id = %s'
        args.append(impression_id)
    query = f"""
        SELECT i.id, i.created_at, i.delivered_at, i.delivery_state, i.delivery_id::text,
               i.delivery_evidence, i.session_id, coalesce(i.project,'') AS project, i.agent_client,
               i.model, i.channel, i.rank, i.score, i.match_types, i.item_uid AS note_id,
               n.id IS NOT NULL AS has_note, i.owner_id, i.recipient_id, n.category, n.kind,
               n.problem, n.solution, n.reusable_experience, i.outcome_check_status AS check_status,
               i.usage_result
        FROM retrieval_impressions i LEFT JOIN experience_notes n
          ON n.owner_id = i.owner_id AND n.id = i.item_uid AND n.deleted_at IS NULL
        WHERE {where} ORDER BY i.id DESC
    """
    with open_exp_pg(role='reader') as (_, conn):
        with conn.cursor(name='recall_analytics', row_factory=dict_row) as cur:
            cur.execute(query, args)
            while batch := cur.fetchmany(500):
                missing = defaultdict(set)
                for row in batch:
                    recipient = row['recipient_id']
                    if (row['agent_client'] or '').lower() in _UNATTRIBUTED and row['session_id'] and _history_allowed(view, recipient):
                        missing[recipient].add(row['session_id'])
                inferred = {recipient: _historical_clients(recipient, sids) for recipient, sids in missing.items()}
                for row in batch:
                    original = row['agent_client'] or ''
                    guessed = inferred.get(row['recipient_id'], {}).get(row['session_id']) if original.lower() in _UNATTRIBUTED else None
                    usage = row.pop('usage_result') or {}
                    yield {
                        **row, 'resolved_client': guessed or original or 'unknown', 'client_inferred': bool(guessed),
                        'created_at': row['created_at'].isoformat(),
                        'delivered_at': row['delivered_at'].isoformat() if row['delivered_at'] else None,
                        'adoption': usage.get('adoption') or 'unknown', 'outcome': usage.get('outcome') or 'unknown',
                        'reason': usage.get('reason') or 'awaiting_analysis', 'note': usage.get('note') or '',
                        'review_model': usage.get('review_model') or '',
                        'evidence_lines': [e['line'] for e in usage.get('evidence') or []
                                           if isinstance(e, dict) and type(e.get('line')) is int],
                        'can_rate': bool(view['own'] and row['recipient_id'] == actor == row['owner_id']
                                         and row['delivery_state'] == 'delivered'),
                    }


def _classify(row):
    state = row['delivery_state']
    if state == 'legacy_unverified':
        return ('legacy_unverified',)
    if state == 'offered':
        return ('recalled', 'offered_only')
    base = ('recalled', 'delivered')
    adoption = row['adoption']
    if adoption == 'used':
        result = {'success': 'helpful', 'failure': 'failed'}.get(row['outcome'], 'used_unverified')
        return (*base, 'evaluated', 'adopted', result)
    if adoption in ('not_used', 'inapplicable'):
        return (*base, 'evaluated', adoption)
    return (*base, 'unknown')


def _verification_source(row, flags):
    if 'delivered' not in flags:
        return None
    reason = row['reason']
    return reason if reason in _SOURCES else ('archive_rule' if 'evaluated' in flags else 'pending_unknown')


def _totals(counts):
    def ratio(num, den):
        return num / den if den else None
    delivered, adopted, evaluated = (counts[k] for k in ('delivered', 'adopted', 'evaluated'))
    return {
        **{k + '_total': counts[k] for k in _TOTALS},
        'delivery_rate': ratio(delivered, counts['recalled']),
        'evaluation_coverage_rate': ratio(evaluated, delivered),
        'adoption_rate_delivered': ratio(adopted, delivered),
        'adoption_rate_evaluated': ratio(adopted, evaluated),
        'helpful_rate_delivered': ratio(counts['helpful'], delivered),
        'helpful_rate_adopted': ratio(counts['helpful'], adopted),
        'noise_rate_delivered': ratio(counts['not_used'] + counts['inapplicable'], delivered),
    }


def get_recall_analytics(console, session, params):
    view = _identity(console, session, params)
    raw_days = str(params.get('days', 30))
    if raw_days not in ('7', '30', '90', '0'):
        raise V2ApiError('invalid_recall_days')
    days = int(raw_days)
    today = datetime.now(_SHANGHAI).date()
    end = datetime.combine(today + timedelta(days=1), time.min, _SHANGHAI)
    start = end - timedelta(days=days) if days else None
    before = _positive_id(params['before_id'], 'invalid_delivery_cursor') if params.get('before_id') else None
    limit = clamp_int(params.get('limit'), 30, 1, 100)
    verdict = params.get('verdict') or 'all'
    if verdict not in ('all', 'recalled', 'delivered', 'evaluated', 'adopted', 'helpful', 'failed',
                       'not_used', 'inapplicable', 'unused', 'unknown', 'offered_only', 'legacy_unverified'):
        raise V2ApiError('invalid_recall_verdict')
    source = params.get('source') or ''
    if source not in ('', 'all', *_SOURCES):
        raise V2ApiError('invalid_recall_source')

    counts = Counter()
    sources = Counter()
    daily = defaultdict(Counter)
    groups = {key: defaultdict(Counter) for key in _DIMENSIONS}
    options = {key: set() for key in _DIMENSIONS}
    board = defaultdict(Counter)
    note_labels = {}
    notes, sessions = set(), set()
    items, total_matching = [], 0
    search = str(params.get('q') or '').strip().casefold()
    for row in _impressions(view, since=start, until=end):
        keys = {key: row[field] or ('__empty__' if key == 'project' else '') for key, field in _DIMENSIONS.items()}
        for key, value in keys.items():
            if value:
                options[key].add(value)
        if any(params.get(key) not in (None, '', 'all', value) for key, value in keys.items()):
            continue
        if params.get('note_id') and row['note_id'] != params['note_id']:
            continue
        flags = _classify(row)
        if verdict == 'unused':
            if 'not_used' not in flags and 'inapplicable' not in flags:
                continue
        elif verdict != 'all' and verdict not in flags:
            continue
        verification_source = _verification_source(row, flags)
        if source not in ('', 'all') and verification_source != source:
            continue
        if search and not any(search in str(row.get(field) or '').casefold() for field in (
            'note_id', 'problem', 'solution', 'reusable_experience', 'session_id', 'project',
            'resolved_client', 'channel', 'model', 'category', 'reason', 'note', 'delivery_id',
        )):
            continue
        total_matching += 1
        if len(items) <= limit and (before is None or row['id'] < before):
            items.append({**row, 'verification_source': verification_source})
        counts.update(flags)
        if 'legacy_unverified' in flags:
            # Only the explicit legacy drill-down shows its client/channel distribution;
            # legacy deliveries remain outside the current funnel and attribution metrics.
            if verdict == 'legacy_unverified':
                for key in ('client', 'channel'):
                    groups[key][keys[key]].update(flags)
            continue
        if row['session_id']:
            sessions.add((row['recipient_id'], row['session_id']))
        nid = (row['owner_id'], row['note_id'])
        notes.add(nid)
        board[nid].update(flags)
        note_labels[nid] = {k: row[k] for k in ('note_id', 'owner_id', 'problem', 'category', 'kind',
                                                'solution', 'reusable_experience', 'has_note')}
        for key, value in keys.items():
            groups[key][value].update(flags)
        date = datetime.fromisoformat(row['created_at']).astimezone(_SHANGHAI).date()
        daily[date].update(flags)
        if verification_source is not None:
            sources[verification_source] += 1

    def breakdown(key):
        count_key = 'legacy_unverified' if verdict == 'legacy_unverified' else 'recalled'
        ranked = sorted(groups[key].items(), key=lambda pair: (-pair[1][count_key], pair[0]))
        if key == 'project':
            ranked = ranked[:15]
        return [dict(key=value, label=value, **_totals(counter)) for value, counter in ranked]

    dates = ([start.date() + timedelta(days=n) for n in range(days)] if days else sorted(daily)[-60:])
    helpful = sorted((key for key in board if board[key]['helpful']), key=lambda k: (-board[k]['helpful'], k))
    def noise(key):
        return board[key]['not_used'] + board[key]['inapplicable']
    noisy = sorted((key for key in board if noise(key)), key=lambda k: (-noise(k), -noise(k)/board[k]['delivered'], k))
    def leaders(keys):
        return [{**note_labels[key], **_totals(board[key])} for key in keys[:10]]

    return {
        'ok': True, 'owner_id': view['owner'], 'is_owner': view['own'], 'can_inspect_owner_ops': view['ops'],
        'scope': view['scope'], 'days': days,
        'funnel': {**_totals(counts), 'distinct_notes': len(notes), 'distinct_sessions': len(sessions)},
        'verification_sources': {s: sources[s] for s in _SOURCES},
        'daily_trend': [dict(date=d.isoformat(), recalled=daily[d]['recalled'], delivered=daily[d]['delivered'],
                             adopted=daily[d]['adopted'], helpful=daily[d]['helpful'], unknown=daily[d]['unknown'],
                             unused=daily[d]['inapplicable'] + daily[d]['not_used']) for d in dates],
        **{'by_' + key: breakdown(key) for key in _DIMENSIONS},
        'leaderboards': {'top_helpful': leaders(helpful), 'high_noise': leaders(noisy)},
        'filter_options': {plural: sorted(options[key]) for key, plural in (
            ('client', 'clients'), ('channel', 'channels'), ('category', 'categories'), ('project', 'projects'))},
        'traces': {'items': items[:limit], 'total_matching': total_matching,
                   'next_before_id': items[limit - 1]['id'] if len(items) > limit else None},
    }


def get_recall_chain(console, session, params):
    view = _identity(console, session, params)
    iid = _positive_id(params.get('impression_id'), 'invalid_impression_id')
    rows = list(_impressions(view, impression_id=iid))
    if not rows:
        raise V2ApiError('impression_not_found', 404)
    row = rows[0]
    dialogue = {'permitted': False, 'available': False, 'messages': []}
    stamp = datetime.fromisoformat(row['created_at'])
    delivered = datetime.fromisoformat(row['delivered_at']) if row['delivered_at'] else None
    if _history_allowed(view, row['recipient_id']):
        excerpt, ref, kind = _load_session_excerpt_for_review(str(row['recipient_id']), str(row['session_id'] or ''), delivered or stamp)
        dialogue = dict(permitted=True, available=bool(excerpt), source_kind=kind, archive_ref=ref,
                        messages=[{**msg, 'at': iso(msg.get('at'))} for msg in excerpt], evidence_lines=row['evidence_lines'])
    return {'ok': True, 'chain': {
        'impression': row,
        'experience': {k: row[k] for k in ('note_id', 'owner_id', 'category', 'kind', 'problem', 'solution',
                                            'reusable_experience', 'has_note')},
        'receipt': {**{k: row[k] for k in ('delivery_state', 'delivery_id', 'delivery_evidence', 'created_at', 'delivered_at')},
                    'latency_ms': round((delivered - stamp).total_seconds() * 1000) if delivered else None},
        'dialogue': dialogue,
        'outcome': {k: row[k] for k in ('adoption', 'outcome', 'reason', 'check_status', 'note',
                                         'review_model', 'evidence_lines', 'can_rate')},
    }}
