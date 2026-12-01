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


def owner_control(conn, owner):
    row = conn.execute("""SELECT force_review, revision, changed_at
        FROM experience_owner_gate_control WHERE owner_id=%s""", (owner,)).fetchone()
    if row is None:
        return {'force_review': False, 'revision': 0, 'changed_at': None}
    return {'force_review': row[0], 'revision': row[1], 'changed_at': row[2].isoformat()}


def _lock_owner(conn, owner, *, shared):
    # Also serializes the very first switch when there is no control row to lock.
    lock = 'pg_advisory_xact_lock_shared' if shared else 'pg_advisory_xact_lock'
    conn.execute(f'SELECT {lock}(hashtextextended(%s, 0))', ('experience-gate-owner:' + owner,))


def locked_owner_control(conn, owner):
    _lock_owner(conn, owner, shared=True)
    return owner_control(conn, owner)


def uses_calibration(conn, owner):
    return enabled() or owner_control(conn, owner)['revision'] > 0


class ControlConflict(ValueError):
    """The owner changed the switch from a newer page."""


def set_owner_control(conn, owner, *, force_review, expected_revision):
    with conn.transaction():
        _lock_owner(conn, owner, shared=False)
        current = owner_control(conn, owner)
        if current['force_review'] == force_review:
            return current
        if current['revision'] != expected_revision:
            raise ControlConflict('gate_control_changed')
        row = conn.execute("""INSERT INTO experience_owner_gate_control(owner_id,force_review,revision)
            VALUES (%s,%s,1) ON CONFLICT(owner_id) DO UPDATE SET force_review=excluded.force_review,
            revision=experience_owner_gate_control.revision+1,changed_at=clock_timestamp()
            RETURNING revision,changed_at""", (owner, force_review)).fetchone()
        conn.execute("""INSERT INTO experience_owner_gate_changes(owner_id,revision,force_review,changed_at)
            VALUES (%s,%s,%s,%s)""", (owner, row[0], force_review, row[1]))
        for track in TRACKS:
            for category in CATEGORIES:
                evaluate_group(conn, owner, track, category, reset_to_review=True)
        return {'force_review': force_review, 'revision': row[0], 'changed_at': row[1].isoformat()}


def sample_for_review(proposal_uid):
    """Keep about one in ten server-generated proposals for independent human review."""
    return int.from_bytes(hashlib.sha256(proposal_uid.encode()).digest()[:8], 'big') % 10 == 0


def statistics(conn, owner, track, category, *, since=None):
    # An explicit request for human judgment has no machine yes/no to compare.
    row = conn.execute(f"""
        WITH decisions AS (
            SELECT created_at,review_id,
                CASE WHEN gate_verdict IN ('pass','merge','reject')
                     THEN (gate_verdict IN ('pass','merge')) =
                          (user_verdict IN ('accept','edit_accept','rescue')) END AS agreed
            FROM review_decisions WHERE {_GROUP} AND created_at >= coalesce(%s::timestamptz, '-infinity'::timestamptz)
        ), ranked AS (
            SELECT agreed, count(agreed) OVER (
                ORDER BY created_at DESC, review_id DESC ROWS UNBOUNDED PRECEDING
            ) AS sample FROM decisions
        )
        SELECT count(*),count(agreed),count(*) FILTER (WHERE agreed),
               count(*) FILTER (WHERE agreed AND sample<=20) FROM ranked
        """, (owner, track, category, since)).fetchone()
    return dict(zip(('reviewed', 'evaluable', 'agreed', 'recent_agreed'), row))


def qualifies(mode, stats):
    minimum, lifetime, rolling = THRESHOLDS[mode]
    n = stats['evaluable']
    return (n >= minimum and 100 * stats['agreed'] >= lifetime * n
            and 100 * stats['recent_agreed'] >= rolling * min(n, 20))


def evaluate_group(conn, owner, track, category, *, reset_to_review=False):
    if not owner or track not in TRACKS or category not in CATEGORIES:
        raise ValueError('invalid_calibration_group')
    key = (owner, track, category)
    with conn.transaction():
        control = locked_owner_control(conn, owner)
        conn.execute("""INSERT INTO category_gate_policy(owner_id,source_track,category)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", key)
        current, at_change = conn.execute(f"""SELECT mode,last_change_sample FROM category_gate_policy
            WHERE {_GROUP} FOR UPDATE""", key).fetchone()
        # Read after acquiring the row lock so concurrent human reviews cannot
        # publish a stale evaluation over a newer decision.
        stats = statistics(conn, *key, since=control['changed_at'])
        n = stats['evaluable']
        mode, reason = current, None
        if control['force_review'] or reset_to_review:
            mode, at_change = 'review', n
            if current != 'review':
                reason = 'owner_downgrade'
        elif current != 'review' and not qualifies(current, stats):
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


def admission_mode(conn, owner, track, category, proposal_uid, *, fixed_allows=True):
    # A shared lock at the actual write boundary orders admissions against
    # concurrent rollbacks in the same group. Missing calibration starts in review.
    control = locked_owner_control(conn, owner)
    if control['force_review']:
        return 'review'
    if not enabled():
        if control['revision'] == 0:
            return None  # No personal override. Preserve the configured fixed gate.
        if not fixed_allows:
            return 'review'
    row = conn.execute(f'SELECT mode FROM category_gate_policy WHERE {_GROUP} FOR SHARE',
                       (owner, track, category)).fetchone()
    return 'review' if not row or sample_for_review(proposal_uid) else row[0]


def dashboard(conn, owner, *, own=False):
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
    control = owner_control(conn, owner) if own else None
    return {'enabled': enabled() or bool(control and control['revision']),
            'sample_window_start': control['changed_at'] if control else None,
            'groups': groups, 'events': events, 'thresholds': THRESHOLDS}


def refresh_library(settings, stop):
    from evolvmem.experience_v2.pg_experience_store import open_experience_conn
    with open_experience_conn(settings) as conn:
        if enabled():
            owners = conn.execute("""SELECT owner_id FROM experience_proposals UNION SELECT owner_id FROM review_decisions
            UNION SELECT owner_id FROM experience_notes UNION SELECT owner_id FROM category_gate_policy
            ORDER BY owner_id""").fetchall()
        else:
            owners = conn.execute('SELECT owner_id FROM experience_owner_gate_control ORDER BY owner_id').fetchall()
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
