"""Per-owner, per-source, per-category admission policy and human calibration."""
from __future__ import annotations

import hashlib
import os

from evolvmem.experience_v2.writer import CATEGORIES

TRACKS = ('live', 'backfill')
# Number of comparable human decisions, lifetime agreement %, rolling-20 agreement %.
THRESHOLDS = {'partial': (20, 80, 75), 'auto': (50, 90, 85)}
_GROUP = 'owner_id=%s AND source_track=%s AND category=%s'


def enabled():
    return os.environ.get('EVOLVMEM_CATEGORY_GATES_ENABLED') == '1'


def sample_for_review(proposal_uid):
    """Keep about one in ten server-generated proposals for independent human review."""
    return int.from_bytes(hashlib.sha256(proposal_uid.encode()).digest()[:8], 'big') % 10 == 0


def statistics(conn, owner, track, category):
    # An explicit request for human judgment has no machine yes/no to compare.
    row = conn.execute(f"""
        WITH decisions AS (
            SELECT created_at,review_id,
                CASE WHEN gate_verdict IN ('pass','merge','reject')
                     THEN (gate_verdict IN ('pass','merge')) =
                          (user_verdict IN ('accept','edit_accept','rescue')) END AS agreed
            FROM review_decisions WHERE {_GROUP}
        ), ranked AS (
            SELECT agreed, count(agreed) OVER (
                ORDER BY created_at DESC, review_id DESC ROWS UNBOUNDED PRECEDING
            ) AS sample FROM decisions
        )
        SELECT count(*),count(agreed),count(*) FILTER (WHERE agreed),
               count(*) FILTER (WHERE agreed AND sample<=20) FROM ranked
        """, (owner, track, category)).fetchone()
    return dict(zip(('reviewed', 'evaluable', 'agreed', 'recent_agreed'), row))


def qualifies(mode, stats):
    minimum, lifetime, rolling = THRESHOLDS[mode]
    n = stats['evaluable']
    return (n >= minimum and 100 * stats['agreed'] >= lifetime * n
            and 100 * stats['recent_agreed'] >= rolling * min(n, 20))


def evaluate_group(conn, owner, track, category):
    if not owner or track not in TRACKS or category not in CATEGORIES:
        raise ValueError('invalid_calibration_group')
    key = (owner, track, category)
    with conn.transaction():
        conn.execute("""INSERT INTO category_gate_policy(owner_id,source_track,category)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", key)
        current, at_change = conn.execute(f"""SELECT mode,last_change_sample FROM category_gate_policy
            WHERE {_GROUP} FOR UPDATE""", key).fetchone()
        # Read after acquiring the row lock so concurrent human reviews cannot
        # publish a stale evaluation over a newer decision.
        stats = statistics(conn, *key)
        n = stats['evaluable']
        mode, reason = current, None
        if current != 'review' and not qualifies(current, stats):
            mode = 'review'
            rolling = THRESHOLDS[current][2]
            reason = 'rolling_decline' if 100 * stats['recent_agreed'] < rolling * min(n, 20) else 'cumulative_decline'
        elif n > at_change and current != 'auto':
            higher = 'partial' if current == 'review' else 'auto'
            if qualifies(higher, stats):
                mode, reason = higher, 'threshold_met'
        if reason:
            conn.execute("""INSERT INTO category_gate_events
                (owner_id,source_track,category,from_mode,to_mode,reason,evaluable,agreed,recent_agreed)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (*key, current, mode, reason, n, stats['agreed'], stats['recent_agreed']))
            at_change = n
        conn.execute(f"""UPDATE category_gate_policy SET mode=%s, reviewed=%s, evaluable=%s,
            agreed=%s,recent_agreed=%s,last_change_sample=%s,evaluated_at=clock_timestamp()
            WHERE {_GROUP}""", (mode, stats['reviewed'], n, stats['agreed'], stats['recent_agreed'], at_change, *key))
    return {'mode': mode, **stats, 'change_reason': reason}


def admission_mode(conn, owner, track, category, proposal_uid):
    # A shared lock at the actual write boundary orders admissions against
    # concurrent rollbacks in the same group. Missing calibration starts in review.
    row = conn.execute(f'SELECT mode FROM category_gate_policy WHERE {_GROUP} FOR SHARE',
                       (owner, track, category)).fetchone()
    return 'review' if not row or sample_for_review(proposal_uid) else row[0]


def dashboard(conn, owner):
    rows = conn.execute("""SELECT source_track,category,mode,reviewed,evaluable,agreed,recent_agreed,evaluated_at
        FROM category_gate_policy WHERE owner_id=%s""", (owner,)).fetchall()
    by_group = {(r[0], r[1]): r[2:] for r in rows}
    groups = []
    for track in TRACKS:
        for category in CATEGORIES:
            mode, reviewed, n, agreed, recent, stamp = by_group.get((track, category), ('review', 0, 0, 0, 0, None))
            groups.append(dict(source_track=track, category=category, mode=mode, reviewed=reviewed,
                               evaluable=n, agreed=agreed, recent_agreed=recent,
                               evaluated_at=stamp.isoformat() if stamp else None))
    events = [
        dict(source_track=t, category=c, from_mode=old, to_mode=new, reason=reason,
             evaluable=n, agreed=a, recent_agreed=r, created_at=stamp.isoformat())
        for t, c, old, new, reason, n, a, r, stamp in conn.execute("""
            SELECT source_track,category,from_mode,to_mode,reason,evaluable,agreed,recent_agreed,created_at
            FROM category_gate_events WHERE owner_id=%s ORDER BY id DESC LIMIT 30""", (owner,)).fetchall()
    ]
    return {'enabled': enabled(), 'groups': groups, 'events': events, 'thresholds': THRESHOLDS}


def refresh_library(settings, stop):
    from evolvmem.experience_v2.pg_experience_store import open_experience_conn
    with open_experience_conn(settings) as conn:
        owners = conn.execute("""SELECT owner_id FROM experience_proposals UNION SELECT owner_id FROM review_decisions
            UNION SELECT owner_id FROM experience_notes UNION SELECT owner_id FROM category_gate_policy
            ORDER BY owner_id""").fetchall()
    checked = changed = 0
    for (owner,) in owners:
        for track in TRACKS:
            for category in CATEGORIES:
                if stop.is_set():
                    return checked, changed
                with open_experience_conn(settings) as conn:
                    result = evaluate_group(conn, owner, track, category)
                checked += 1
                changed += int(bool(result['change_reason']))
    return checked, changed
