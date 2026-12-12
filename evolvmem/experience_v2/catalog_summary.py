"""Read-only L0 navigation counts and bounded pinned rules."""
from __future__ import annotations

from typing import Any

from .decision_context import HABIT_SCOPE_SQL


def _fetch_l0_pinned_rows(
    conn,
    owner_ids: list[str],
    project: str,
    limit: int,
    recipient_id: str | None = None,
) -> list[tuple[str, str, str, str]]:
    if not owner_ids or limit <= 0:
        return []
    proj = str(project or '').strip()
    cur = conn.execute(
        f"""SELECT id, category, problem, reusable_experience
             FROM experience_notes n
            WHERE owner_id = ANY(%s::text[])
              AND status = 'active'
              AND deleted_at IS NULL
              AND pinned = TRUE
              AND (n.kind IS DISTINCT FROM 'habit' OR ({HABIT_SCOPE_SQL}))
              AND (valid_from IS NULL OR valid_from <= CURRENT_TIMESTAMP)
              AND (valid_until IS NULL OR valid_until > CURRENT_TIMESTAMP)
              AND (coalesce(scope->>'project', scope->>'repo', '') = ''
                   OR (%s <> '' AND lower(btrim(coalesce(scope->>'project', scope->>'repo', ''))) = lower(btrim(%s))))
            ORDER BY CASE WHEN %s <> '' AND lower(btrim(coalesce(scope->>'project', scope->>'repo', ''))) = lower(btrim(%s))
                          THEN 0 ELSE 1 END,
                     importance DESC, updated_at DESC, id ASC
            LIMIT %s""",
        (owner_ids, recipient_id, proj, proj, proj, proj, proj, proj, int(limit)),
    )
    return list(cur.fetchall() or [])


def experience_catalog_summary(
    conn,
    *,
    owner_ids: list[str],
    recipient_id: str | None = None,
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
        recipient = recipient_id or (owners[0] if len(owners) == 1 else None)
        for nid, cat, problem, reusable in _fetch_l0_pinned_rows(conn, owners, proj, int(pinned_limit), recipient):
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
