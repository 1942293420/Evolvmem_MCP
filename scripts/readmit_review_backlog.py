"""Re-run L3 reconcile in auto mode for pipeline proposals stuck in 'review'."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import logging
import os
import sys
from typing import Any, Sequence

from evolvmem.experience_v2.gate import category_policy
from evolvmem.experience_v2.gate.reconcile import run_l3_reconcile_gate
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn
from evolvmem.experience_v2.pipeline.live_worker import (
    DEFAULT_JUDGE_MODEL,
    _resolve_transports,
    resolve_owner_id,
)
from evolvmem.experience_v2.pipeline.scheduler import PipelineScheduler
from evolvmem.product_policy import load_policy


_ELIGIBLE_SQL = """
WITH latest_l3 AS (
    SELECT DISTINCT ON (proposal_uid)
           proposal_uid, verdict, confidence, created_at
      FROM proposal_decisions
     WHERE layer = 'L3'
     ORDER BY proposal_uid, created_at DESC, decision_id DESC
)
SELECT p.uid,
       p.owner_id,
       p.category,
       lower(coalesce(p.scope->>'project', p.scope->>'repo', '')) AS project,
       l3.confidence,
       p.created_at
  FROM experience_proposals p
  JOIN latest_l3 l3 ON l3.proposal_uid = p.uid
 WHERE p.state = 'review'
   AND p.source_kind = 'pipeline'
   AND coalesce(p.kind, '') <> 'habit'
   AND NOT p.pinned
   AND p.importance < 8
   AND l3.verdict = 'pass'
   AND l3.confidence >= 0.8
 ORDER BY p.created_at ASC, p.uid ASC
"""


def _select_eligible(conn, *, owner_id: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    rows = conn.execute(_ELIGIBLE_SQL).fetchall()
    out: list[dict[str, Any]] = []
    for uid, row_owner, category, project, confidence, created_at in rows:
        if owner_id and row_owner != owner_id:
            continue
        out.append({
            'uid': str(uid),
            'owner_id': str(row_owner),
            'category': str(category or ''),
            'project': str(project or ''),
            'confidence': float(confidence) if confidence is not None else 0.0,
            'created_at': created_at.isoformat() if created_at is not None else None,
        })
    if limit is not None and limit > 0:
        out = out[:limit]
    return out


def _check_auto_guard(conn, owners: set[str]) -> None:
    if category_policy.enabled():
        raise SystemExit(
            'ABORT: EVOLVMEM_CATEGORY_GATES_ENABLED=1 is still set; disable category gates before --apply.'
        )
    for owner in sorted(owners):
        ctrl = category_policy.owner_control(conn, owner)
        if ctrl['revision'] > 0:
            raise SystemExit(
                f"ABORT: owner {owner!r} has experience_owner_gate_control revision={ctrl['revision']} (> 0)."
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Dry-run or re-admit pipeline proposals held in review via L3 auto gate.',
    )
    parser.add_argument('--apply', action='store_true', help='Actually run L3 reconcile in auto mode')
    parser.add_argument('--limit', type=int, default=None, help='Maximum eligible proposals to process')
    parser.add_argument('--owner', default=None, help='Optional owner_id filter (defaults to all eligible)')
    parser.add_argument('--judge-model', default=DEFAULT_JUDGE_MODEL, help='Judge model name')
    args = parser.parse_args(list(argv) if argv is not None else None)

    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    policy = load_policy()
    settings = load_pg_experience_settings()

    with open_experience_conn(settings, role='coordinator') as conn:
        conn.commit()
        conn.autocommit = True

        eligible = _select_eligible(conn, owner_id=args.owner, limit=args.limit)
        by_category = Counter(item['category'] for item in eligible)
        by_project = Counter(item['project'] or '(none)' for item in eligible)

        summary: dict[str, Any] = {
            'mode': 'apply' if args.apply else 'dry_run',
            'eligible_count': len(eligible),
            'by_category': dict(by_category.most_common()),
            'by_project': dict(by_project.most_common()),
        }

        if not args.apply:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        owners = {item['owner_id'] for item in eligible}
        if not owners:
            owners = {resolve_owner_id(conn, args.owner or os.environ.get('EVOLVMEM_CONSOLE_OWNER_ID'))}
        _check_auto_guard(conn, owners)

        if not eligible:
            summary['processed'] = 0
            summary['errors'] = 0
            summary['resulting_states'] = {}
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        flash_model = 'deepseek-v4-flash'
        strong_model = 'deepseek-chat'
        judge_model = args.judge_model
        f_tr, s_tr, j_tr = _resolve_transports(flash_model, strong_model, judge_model, None, None, None)

        primary_owner = args.owner or next(iter(sorted(owners)))
        scheduler = PipelineScheduler(
            history_reader=None,  # type: ignore[arg-type]
            policy=policy,
            owner_id=primary_owner,
            flash_model=flash_model,
            strong_model=strong_model,
            judge_model=judge_model,
            flash_transport=f_tr,
            strong_transport=s_tr,
            judge_transport=j_tr,
            embedder=None,
            track='live',
            ticket_secret=settings.ticket_secret,
            gate_mode='auto',
        )

        processed_uids: list[str] = []
        errors: list[dict[str, str]] = []
        for idx, item in enumerate(eligible, start=1):
            uid = item['uid']
            try:
                with conn.transaction():
                    res = run_l3_reconcile_gate(
                        conn,
                        uid,
                        judge_model=scheduler.judge_model,
                        judge_transport=scheduler.judge_transport,
                        writer=scheduler._writer,
                        ticket_issuer=scheduler._issuer,
                        gate_mode='auto',
                        budget=scheduler.budget,
                    )
                processed_uids.append(uid)
                logging.info(
                    '[%d/%d] %s verdict=%s relation=%s new_note=%s',
                    idx, len(eligible), uid, res.get('verdict'), res.get('relation'), res.get('new_note_id'),
                )
            except Exception as exc:
                logging.exception('[%d/%d] %s failed: %s', idx, len(eligible), uid, exc)
                errors.append({'uid': uid, 'error': f'{type(exc).__name__}: {exc}'})

        state_counts: dict[str, int] = {}
        if processed_uids:
            rows = conn.execute(
                'SELECT state, COUNT(*)::int FROM experience_proposals WHERE uid = ANY(%s) GROUP BY state ORDER BY 2 DESC',
                (processed_uids,),
            ).fetchall()
            state_counts = {str(st): int(cnt) for st, cnt in rows}

        summary['processed'] = len(processed_uids)
        summary['errors'] = len(errors)
        if errors:
            summary['error_samples'] = errors[:10]
        summary['resulting_states'] = state_counts
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
