"""Manually move mistakenly rejected L2 proposals back to the human review inbox."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import uuid

from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn


def rescue_proposals(conn, uids: list[str], *, reason: str = "L2 misrejection manual rescue", dry_run: bool = False) -> dict[str, object]:
    """Re-open rejected proposals in state='review' without skipping human review."""
    clean_uids = [u.strip() for u in uids if u and u.strip()]
    if not clean_uids:
        return {"requested": 0, "eligible": [], "skipped": [], "rescued": 0}
    rows = conn.execute(
        """SELECT p.uid, p.state, p.category, coalesce(p.kind, ''), p.problem,
                  EXISTS(SELECT 1 FROM review_decisions r WHERE r.proposal_uid = p.uid AND r.owner_id = p.owner_id) AS reviewed
           FROM experience_proposals p WHERE p.uid = ANY(%s)""",
        (clean_uids,),
    ).fetchall()
    by_uid = {r[0]: r for r in rows}
    eligible: list[str] = []
    skipped: list[dict[str, str]] = []
    for uid in clean_uids:
        row = by_uid.get(uid)
        if not row:
            skipped.append({"uid": uid, "reason": "not_found"})
        elif row[1] != "rejected":
            skipped.append({"uid": uid, "reason": f"state_is_{row[1]}"})
        elif row[5]:
            skipped.append({"uid": uid, "reason": "already_reviewed_by_human"})
        else:
            eligible.append(uid)

    if dry_run or not eligible:
        return {"requested": len(clean_uids), "eligible": eligible, "skipped": skipped, "rescued": 0, "dry_run": dry_run}

    with conn.transaction():
        conn.execute(
            "UPDATE experience_proposals SET state = 'review', updated_at = now() WHERE uid = ANY(%s) AND state = 'rejected'",
            (eligible,),
        )
        conn.execute(
            """UPDATE experience_review_members
               SET closed_with = NULL, historical_anchor = NULL
               WHERE proposal_uid = ANY(%s)""",
            (eligible,),
        )
        for uid in eligible:
            conn.execute(
                """INSERT INTO proposal_decisions(decision_id, proposal_uid, layer, verdict, reason_code, confidence, judge_model, detail)
                   VALUES (%s, %s, 'L4', 'review', NULL, NULL, 'manual-rescue-audit', %s)""",
                (f"dec-l4-{uuid.uuid4().hex[:18]}", uid, reason[:200]),
            )
    return {"requested": len(clean_uids), "eligible": eligible, "skipped": skipped, "rescued": len(eligible), "dry_run": False}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rescue misrejected experience proposals back into review inbox.")
    ap.add_argument("--uids", nargs="*", default=[], help="Proposal UIDs to move from rejected -> review")
    ap.add_argument("--file", help="Path to newline-separated UIDs file")
    ap.add_argument("--reason", default="L2 misrejection manual rescue", help="Audit detail recorded in L4 decision log")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    uids = list(args.uids)
    if args.file:
        for line in Path(args.file).read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                uids.append(line)
    if not uids:
        print("No proposal UIDs provided.", file=sys.stderr)
        return 2
    settings = load_pg_experience_settings()
    with open_experience_conn(settings, role="coordinator") as conn:
        result = rescue_proposals(conn, uids, reason=args.reason, dry_run=args.dry_run)
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
