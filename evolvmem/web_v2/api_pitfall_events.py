"""The owner's latest identifiable tool failures and receipt-backed notification state."""
from .common import iso


def latest_events(conn, owner):
    rows = conn.execute("""
        SELECT e.observed_at,e.project,e.session_id,split_part(e.signature,'-',2),
               i.delivery_state,n.id,n.problem
        FROM experience_pitfall_events e
        LEFT JOIN retrieval_impressions i ON i.delivery_id=e.delivery_id
            AND i.recipient_id=e.owner_id AND i.session_id=e.session_id AND i.channel='instant-trigger'
        LEFT JOIN experience_notes n ON n.id=i.item_uid AND n.owner_id=e.owner_id
            AND n.owner_id=i.owner_id AND n.deleted_at IS NULL
        WHERE e.owner_id=%s ORDER BY e.observed_at DESC,e.event_key DESC LIMIT 30
        """, (owner,)).fetchall()
    return [dict(time=iso(stamp), project=project, session=session, kind=kind,
                 state=state or 'silent', note_id=note_id, problem=problem)
            for stamp, project, session, kind, state, note_id, problem in rows]
