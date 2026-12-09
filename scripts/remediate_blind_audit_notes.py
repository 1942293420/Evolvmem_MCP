"""Ticketed, auditable dry-run/apply remediation for blind-audited experience notes.

All mutations go strictly through ExperienceWriter + TicketIssuer (zero raw SQL writes
to experience_notes) so every action is recorded in experience_events and reversible.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from typing import Any, Sequence

from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn
from evolvmem.experience_v2.pipeline.live_worker import resolve_owner_id
from evolvmem.experience_v2.writer import CATEGORIES, ExperienceWriter, Op, TicketIssuer


def apply_remediation_plan(
    conn,
    *,
    owner_id: str,
    actions: Sequence[dict[str, Any]],
    writer: ExperienceWriter,
    ticket_issuer: TicketIssuer,
    actor_id: str | None = None,
    apply: bool = False,
    batch_tag: str = 'blind-audit-20261209',
) -> dict[str, Any]:
    """Preview (apply=False) or execute (apply=True) a manifest of ticketed note actions.

    Supported action items:
      - {"op": "retire", "note_id": "...", "reason": "..."}
      - {"op": "merge_retire", "note_id": "...", "into_note_id": "...", "reason": "..."}
      - {"op": "reclassify", "note_id": "...", "category": "...", "reason": "..."}
      - {"op": "repair_text", "note_id": "...", "reusable_experience": "...", "problem": ..., "solution": ..., "category": ...}
    """
    actor = (actor_id or owner_id).strip()
    counts: Counter[str] = Counter()
    skipped: list[dict[str, str]] = []
    planned: list[dict[str, Any]] = []

    for idx, item in enumerate(actions, 1):
        op_kind = str(item.get('op') or '').strip()
        nid = str(item.get('note_id') or '').strip()
        reason = str(item.get('reason') or '').strip()
        if not nid or op_kind not in ('retire', 'merge_retire', 'reclassify', 'repair_text'):
            skipped.append({'note_id': nid, 'reason': f'invalid_action:{op_kind}'})
            continue

        row = conn.execute(
            """
            SELECT id, category, problem, solution, reusable_experience, evidence, status, deleted_at, revision
            FROM experience_notes
            WHERE owner_id = %s AND id = %s
            """,
            (owner_id, nid),
        ).fetchone()
        if row is None:
            skipped.append({'note_id': nid, 'reason': 'not_found'})
            continue
        _, cur_cat, cur_prob, cur_sol, cur_reus, cur_ev, cur_status, cur_deleted, cur_rev = row
        allowed_statuses = ('active', 'contested') if op_kind in ('retire', 'merge_retire') else ('active',)
        if cur_deleted is not None or cur_status not in allowed_statuses:
            skipped.append({'note_id': nid, 'reason': f'not_active:{cur_status}'})
            continue

        target_id = str(item.get('into_note_id') or '').strip()
        if op_kind == 'merge_retire':
            if not target_id or target_id == nid:
                skipped.append({'note_id': nid, 'reason': 'missing_merge_target'})
                continue
            t_row = conn.execute(
                "SELECT id FROM experience_notes WHERE owner_id = %s AND id = %s AND status = 'active' AND deleted_at IS NULL",
                (owner_id, target_id),
            ).fetchone()
            if t_row is None:
                skipped.append({'note_id': nid, 'reason': f'merge_target_inactive:{target_id}'})
                continue

        new_cat = str(item.get('category') or cur_cat).strip()
        if op_kind in ('reclassify', 'repair_text') and new_cat not in CATEGORIES:
            skipped.append({'note_id': nid, 'reason': f'invalid_category:{new_cat}'})
            continue

        planned.append({
            'op': op_kind,
            'note_id': nid,
            'into_note_id': target_id or None,
            'from_category': cur_cat,
            'to_category': new_cat if op_kind in ('reclassify', 'repair_text') else cur_cat,
            'revision': int(cur_rev),
            'reason': reason,
        })
        counts[op_kind] += 1

        if not apply:
            continue

        prop_uid = f'remediate:{batch_tag}:{nid}'
        dec_id = f'dec-rem-{batch_tag}-{idx}'
        ticket = ticket_issuer.issue(proposal_uid=prop_uid, decision_id=dec_id, lane='user_fast')
        if op_kind == 'merge_retire':
            ev_list = cur_ev if isinstance(cur_ev, list) else json.loads(cur_ev or '[]')
            if not ev_list:
                ev_list = [{'kind': 'merged_duplicate', 'source_note_id': nid, 'reason': reason[:120]}]
            writer.apply(
                conn,
                ticket,
                Op(
                    action='merge_evidence',
                    owner_id=owner_id,
                    actor_id=actor,
                    request_id=f'rem:{batch_tag}:merge:{nid}:into:{target_id}',
                    note_id=target_id,
                    evidence=ev_list,
                    origin='manual',
                    agent_client='remediate-cli',
                    model='blind-audit',
                ),
            )
            writer.apply(
                conn,
                ticket,
                Op(
                    action='retire',
                    owner_id=owner_id,
                    actor_id=actor,
                    request_id=f'rem:{batch_tag}:retire:{nid}',
                    note_id=nid,
                    origin='manual',
                    agent_client='remediate-cli',
                    model='blind-audit',
                ),
            )
        elif op_kind == 'retire':
            writer.apply(
                conn,
                ticket,
                Op(
                    action='retire',
                    owner_id=owner_id,
                    actor_id=actor,
                    request_id=f'rem:{batch_tag}:retire:{nid}',
                    note_id=nid,
                    origin='manual',
                    agent_client='remediate-cli',
                    model='blind-audit',
                ),
            )
        elif op_kind in ('reclassify', 'repair_text'):
            new_prob = str(item.get('problem') or cur_prob).strip()
            new_sol = str(item.get('solution') or cur_sol).strip()
            new_reus = str(item.get('reusable_experience') or cur_reus).strip()
            writer.apply(
                conn,
                ticket,
                Op(
                    action='update',
                    owner_id=owner_id,
                    actor_id=actor,
                    request_id=f'rem:{batch_tag}:update:{nid}',
                    note_id=nid,
                    category=new_cat,
                    problem=new_prob,
                    solution=new_sol,
                    reusable_experience=new_reus,
                    expected_revision=int(cur_rev),
                    origin='manual',
                    agent_client='remediate-cli',
                    model='blind-audit',
                ),
            )

    return {
        'mode': 'apply' if apply else 'dry_run',
        'owner_id': owner_id,
        'batch_tag': batch_tag,
        'total_manifest': len(actions),
        'matched': len(planned),
        'skipped_count': len(skipped),
        'by_op': dict(counts),
        'skipped_sample': skipped[:20],
        'planned_sample': planned[:25],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Dry-run or apply ticketed remediation manifest on experience_notes.')
    parser.add_argument('--manifest', required=True, help='Path to JSON remediation manifest')
    parser.add_argument('--owner-id', default=None, help='Target owner_id (defaults to primary owner)')
    parser.add_argument('--batch-tag', default='blind-audit-20261209', help='Idempotency batch tag')
    parser.add_argument('--apply', action='store_true', help='Apply ticketed mutations (default is dry-run)')
    args = parser.parse_args(list(argv) if argv is not None else None)

    raw = json.loads(Path(args.manifest).read_text(encoding='utf-8'))
    actions = raw.get('actions', raw) if isinstance(raw, dict) else raw
    if not isinstance(actions, list):
        raise SystemExit('Manifest must be a list or {"actions": [...]}')

    settings = load_pg_experience_settings()
    writer = ExperienceWriter(settings.ticket_secret)
    issuer = TicketIssuer(settings.ticket_secret, gate_id='blind-audit-remediation')

    with open_experience_conn(settings, role='coordinator') as conn:
        conn.commit()
        conn.autocommit = True
        owner = resolve_owner_id(conn, args.owner_id)
        summary = apply_remediation_plan(
            conn,
            owner_id=owner,
            actions=actions,
            writer=writer,
            ticket_issuer=issuer,
            apply=bool(args.apply),
            batch_tag=args.batch_tag,
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
