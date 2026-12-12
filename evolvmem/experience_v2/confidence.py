"""Recompute confidence from current attributed outcomes. No incremental counters or model calls."""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

from .pg_experience_store import open_experience_conn
from .writer import ExperienceWriter, ExperienceWriteError, Op, TicketIssuer

MIN_SESSIONS = 3
HALF_LIFE_DAYS = 90
SLEEP_THRESHOLD = 0.45

# The scorer and handbook must agree on what constitutes an attributable vote.
# Each consumer applies its own owner, session, project and revision boundary.
VERIFIED_USAGE = """
    delivery_state='delivered' AND recipient_id IS NOT NULL AND session_id <> ''
    AND delivered_at IS NOT NULL AND usage_result->>'adoption'='used'
    AND (
        (
            usage_result->'source'->>'archive_id' IS NOT NULL
            AND usage_result->'source'->>'sha256' ~ '^[a-f0-9]{64}$'
            AND (
                (usage_result->>'reason' IN ('user_reported_success','user_reported_failure','user_corrected_method')
                 AND usage_result @? '$.evidence[*] ? (@.kind == "user" && @.line.type() == "number" && @.line >= 1)')
                OR (usage_result->>'reason' IN ('command_recovered','failed_then_passed','targeted_test_passed','verification_failed')
                 AND usage_result @? '$.evidence[*] ? (@.kind == "result" && @.line.type() == "number" && @.line >= 1)')
            )
        )
        OR (
            usage_result->>'reason' = 'owner_manual_feedback'
            AND usage_result @? '$.evidence[*] ? (@.kind == "owner_manual")'
        )
    )
    AND usage_result->>'outcome' IN ('success','failure')
"""

# Adoption is a separate count. An agent can attest to using a suggestion,
# but a self-report or an incidental command exit cannot vote on its success.
VERIFIED_USE_EVENT = """
    delivery_state='delivered' AND recipient_id IS NOT NULL AND session_id <> ''
    AND delivered_at IS NOT NULL AND ((
        coalesce(usage_result->>'adoption','unknown')='unknown'
        AND usage_result->'agent_report'->>'adoption'='used'
        AND usage_result->'agent_report'->>'reason'='agent_explicit_report'
        AND usage_result @? '$.agent_report.evidence[*] ? (@.kind == "agent_report")'
    ) OR (usage_result->>'adoption'='used'
    AND (
        (
            usage_result->'source'->>'archive_id' IS NOT NULL
            AND usage_result->'source'->>'sha256' ~ '^[a-f0-9]{64}$'
            AND (
                (usage_result->>'reason' IN ('user_reported_success','user_reported_failure','user_corrected_method','user_reported_use')
                 AND usage_result @? '$.evidence[*] ? (@.kind == "user" && @.line.type() == "number" && @.line >= 1)')
                OR (usage_result->>'reason' IN ('command_recovered','failed_then_passed','targeted_test_passed','verification_failed','rule_signature_matched_succeeded','rule_signature_matched_failed')
                 AND usage_result @? '$.evidence[*] ? (@.kind == "result" && @.line.type() == "number" && @.line >= 1)')
                OR (usage_result->>'reason' = 'rule_signature_referenced'
                 AND usage_result @? '$.evidence[*] ? ((@.kind == "call" || @.kind == "tool_call") && @.line.type() == "number" && @.line >= 1)')
            )
        )
        OR (
            usage_result->>'reason' = 'agent_explicit_report'
            AND usage_result @? '$.evidence[*] ? (@.kind == "agent_report")'
        )
        OR (
            usage_result->>'reason' = 'owner_manual_feedback'
            AND usage_result @? '$.evidence[*] ? (@.kind == "owner_manual")'
        )
    )))
"""


def usage_stats(db, owner, note):
    # A wake or content revision starts a new confidence period, while use_count includes reported adoption.
    rows = db.execute(f"""
        WITH boundary AS (
            SELECT max(created_at) AS at FROM experience_events
            WHERE owner_id=%s AND note_id=%s AND action IN ('wake','update','rollback')
        ), votes AS (
            SELECT DISTINCT ON (recipient_id,session_id)
                   usage_result->>'outcome' AS outcome, delivered_at
            FROM retrieval_impressions, boundary
            WHERE owner_id=%s AND item_uid=%s AND {VERIFIED_USAGE}
              AND (boundary.at IS NULL OR delivered_at > boundary.at)
            ORDER BY recipient_id,session_id,delivered_at DESC,id DESC
        ), uses AS (
            SELECT DISTINCT ON (recipient_id,session_id) delivered_at
            FROM retrieval_impressions
            WHERE owner_id=%s AND item_uid=%s AND {VERIFIED_USE_EVENT}
            ORDER BY recipient_id,session_id,delivered_at DESC,id DESC
        )
        SELECT (SELECT count(*) FILTER (WHERE outcome='success') FROM votes),
               (SELECT count(*) FILTER (WHERE outcome='failure') FROM votes),
               (SELECT max(delivered_at) FROM votes),
               (SELECT count(*) FROM uses),
               (SELECT max(delivered_at) FROM uses)
        """, (owner,note,owner,note,owner,note)).fetchone()
    positive, negative, last, use_count, last_used_at = rows
    a, b = 1 + positive, 1 + negative
    if last is None:
        return a, b, None, int(use_count or 0), last_used_at
    age_days = max(0, (datetime.now(timezone.utc).date() - last.astimezone(timezone.utc).date()).days)
    stability = a / (a + b) * 2 ** (-age_days / HALF_LIFE_DAYS)
    return a, b, round(stability, 6), int(use_count or 0), last_used_at


def posterior(db, owner, note):
    a, b, stability, _, _ = usage_stats(db, owner, note)
    return a, b, stability


def refresh_note(db, secret, owner, note):
    request = uuid.uuid4().hex
    ticket = TicketIssuer(secret, gate_id='confidence-worker').issue(
        proposal_uid='confidence:'+request, decision_id=request, lane='user_fast')
    return ExperienceWriter(secret).apply(db, ticket, Op(
        action='feedback_score', owner_id=owner, actor_id='confidence-worker',
        note_id=note, request_id=request, agent_client='confidence-worker'))


def refresh_library(settings, stop):
    """Bound read pages; commit each note independently so editors can interleave."""
    cursor = ''
    checked = changed = 0
    while not stop.is_set():
        with open_experience_conn(settings, role='reader') as db:
            page = db.execute("""
                SELECT n.id,n.owner_id FROM experience_notes n
                WHERE n.id>%s AND n.deleted_at IS NULL AND n.status IN ('active','dormant')
                  AND (n.stability IS NOT NULL OR n.use_count > 0 OR EXISTS (
                     SELECT 1 FROM retrieval_impressions i WHERE i.owner_id=n.owner_id AND i.item_uid=n.id
                        AND i.delivery_state='delivered'
                        AND (i.usage_result->>'outcome' IN ('success','failure')
                             OR i.usage_result->>'reason' IN ('agent_explicit_report','owner_manual_feedback','rule_signature_referenced','rule_signature_matched_succeeded','rule_signature_matched_failed','user_reported_use'))))
                ORDER BY n.id LIMIT 100
                """,(cursor,)).fetchall()
        if not page:
            break
        for note, owner in page:
            if stop.is_set():
                break
            try:
                with open_experience_conn(settings) as db:
                    result = refresh_note(db, settings.ticket_secret, owner, note)
            except ExperienceWriteError as exc:
                if exc.code == 'experience_not_found':
                    continue
                raise
            checked += 1
            changed += int('experience' in result)
        cursor = page[-1][0]
    return checked, changed
