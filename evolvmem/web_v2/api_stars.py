"""Small, read-only projection of active experience notes for the V2 star field."""
from __future__ import annotations

from typing import Any

from evolvmem.web_v2.common import V2ApiError, iso, open_exp_pg, resolve_actor_and_library

# Keep both transfer volume and the amount of work on each animation frame bounded.
STAR_LIMIT = 1600
SEARCH_LIMIT = 8


def get_stars(console: Any, session: Any, params: dict[str, Any]) -> dict[str, Any]:
    _, owner, _, _, _ = resolve_actor_and_library(
        console, session, params.get("owner_id"), need_experience=True
    )
    key = str(params.get("note_id") or "").strip()
    query = str(params.get("q") or "").strip()
    if len(key) > 128 or len(query) > 256 or "\x00" in key + query or (key and query):
        raise V2ApiError("invalid_star_filter")
    # Always re-check the owner and visibility, including when opening an old search result.
    visible = "owner_id = %s AND status = 'active' AND deleted_at IS NULL"
    with open_exp_pg(role="reader") as (_, conn):
        if key:
            row = conn.execute(
                f"""SELECT id, category, problem, updated_at, solution, reusable_experience
                    FROM experience_notes WHERE {visible} AND id = %s""",
                (owner, key),
            ).fetchone()
            if not row:
                raise V2ApiError("experience_not_found", 404)
            return {"ok": True, "owner_id": owner, "item": {
                "id": row[0], "category": row[1], "problem": row[2], "updated": iso(row[3]),
                "solution": row[4] or "", "reusable": row[5] or "",
            }}
        limit = SEARCH_LIMIT if query else STAR_LIMIT
        args: list[Any] = [owner]
        if query:
            # Substring semantics also for % and _. Matches across the full allowed library.
            visible += """
                AND (strpos(lower(problem), lower(%s)) > 0
                     OR strpos(lower(solution), lower(%s)) > 0
                     OR strpos(lower(reusable_experience), lower(%s)) > 0)"""
            args.extend([query] * 3)
        rows = conn.execute(
            f"""SELECT id, category, left(problem, 320), updated_at
                FROM experience_notes WHERE {visible}
                ORDER BY updated_at DESC NULLS LAST, id LIMIT %s""",
            (*args, limit + 1),
        ).fetchall()
    return {
        "ok": True, "owner_id": owner, "has_more": len(rows) > limit,
        "items": [
            {"id": row[0], "category": row[1], "problem": row[2], "updated": iso(row[3])}
            for row in rows[:limit]
        ],
    }
