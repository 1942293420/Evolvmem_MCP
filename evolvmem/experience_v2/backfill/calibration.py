"""Task B.4: Track-isolated calibration (precedents, agreement rate & auto-switch readiness)."""
from __future__ import annotations

import json
import os
from typing import Any, Literal

from evolvmem.experience_v2.gate.category_policy import qualifies, statistics
from evolvmem.experience_v2.gate.review_inbox import ADMITTING_VERDICTS, VALID_TRACKS
from evolvmem.experience_v2.pipeline.pilot import scrub_pilot_text
from evolvmem.experience_v2.writer import CATEGORIES


def get_track_precedents(
    conn,
    *,
    owner_id: str,
    source_track: Literal['live', 'backfill'],
    category: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Return strictly track- and category-isolated scrubbed review precedents."""
    if source_track not in VALID_TRACKS or category not in CATEGORIES:
        raise ValueError('invalid_track_or_category')
    safe_limit = max(1, min(int(limit), 100))
    rows = conn.execute(
        """
        SELECT r.review_id, r.gate_verdict, r.user_verdict, r.user_reason,
               p.kind, p.problem, p.solution, p.reusable_experience, r.created_at
        FROM review_decisions AS r
        JOIN experience_proposals AS p ON p.uid = r.proposal_uid
        WHERE r.owner_id = %s
          AND r.source_track = %s
          AND r.category = %s
        ORDER BY r.created_at DESC, r.review_id DESC
        LIMIT %s
        """,
        (owner_id, source_track, category, safe_limit),
    ).fetchall()
    extra = [os.environ.get('USER', ''), os.environ.get('USERNAME', '')]
    return [
        {
            'review_id': row[0],
            'gate_verdict': row[1],
            'user_verdict': row[2],
            'user_reason': scrub_pilot_text(row[3], extra_terms=extra) if row[3] is not None else None,
            'admitted': row[2] in ADMITTING_VERDICTS,
            'kind': row[4],
            'problem': scrub_pilot_text(row[5], extra_terms=extra),
            'solution': scrub_pilot_text(row[6], extra_terms=extra),
            'reusable_experience': scrub_pilot_text(row[7], extra_terms=extra),
        }
        for row in rows
    ]


def compute_track_calibration(
    conn,
    *,
    owner_id: str,
    source_track: Literal['live', 'backfill'],
    category: str,
    precedent_limit: int = 10,
    persist_snapshot: bool = True,
) -> dict[str, Any]:
    """Compute track-isolated agreement rate, rolling-20 rate, and recommended gate mode."""
    if source_track not in VALID_TRACKS or category not in CATEGORIES:
        raise ValueError('invalid_track_or_category')

    stats = statistics(conn, owner_id, source_track, category)
    reviewed_total, evaluable_total, agreed_total = stats['reviewed'], stats['evaluable'], stats['agreed']
    agreement_rate = round(agreed_total / evaluable_total, 4) if evaluable_total else 0.0
    rolling20_rate = round(stats['recent_agreed'] / min(20, evaluable_total), 4) if evaluable_total else 0.0
    recommended_mode = next((m for m in ('auto', 'partial') if qualifies(m, stats)), 'review')

    precedents = get_track_precedents(
        conn, owner_id=owner_id, source_track=source_track, category=category, limit=precedent_limit,
    )

    if persist_snapshot:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO track_calibration_snapshots(
                    owner_id, source_track, category, reviewed_total, agreed_total,
                    agreement_rate, precedents_json, recommended_mode
                ) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                """,
                (
                    owner_id, source_track, category, reviewed_total, agreed_total,
                    agreement_rate, json.dumps(precedents, ensure_ascii=False), recommended_mode,
                ),
            )

    return {
        'owner_id': owner_id,
        'source_track': source_track,
        'category': category,
        'reviewed_total': reviewed_total,
        'evaluable_total': evaluable_total,
        'agreed_total': agreed_total,
        'agreement_rate': agreement_rate,
        'rolling20_rate': rolling20_rate,
        'recommended_mode': recommended_mode,
        'precedents': precedents,
    }
