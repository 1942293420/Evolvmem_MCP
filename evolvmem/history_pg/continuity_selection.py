"""Resolve a task separately from its chat snapshots. No read path moves focus."""
from __future__ import annotations

import hashlib
import json

from evolvmem.lan_sharing import LanError


def session_key(args):
    sid = str(args.get("session_id") or "").strip()
    return hashlib.sha256(sid.encode()).hexdigest() if sid else ""


# Recover pre-upgrade pointers on read. Never carry a formal item to a different
# project, re-enable a retired item or treat an empty legacy stub as progress.
SOURCE = """
FROM em_runtime.continuity_workstreams w
JOIN em_runtime.context_items cur ON cur.id=w.current_context_id AND cur.status='active'
LEFT JOIN LATERAL (
    SELECT ci.id FROM em_runtime.context_items ci
    JOIN em_runtime.context_layers progress ON progress.item_id=ci.id AND progress.layer='l1'
    WHERE cur.content_type='session_backfill' AND ci.identity_key='continuity:'||w.id
      AND ci.content_type='continuity' AND ci.project=w.project AND ci.status='active'
      AND btrim(progress.content) NOT IN ('','Checkpoint saved')
    ORDER BY ci.updated_at DESC,ci.id DESC LIMIT 1
) prior ON true
"""
VISIBLE = """NOT EXISTS (
    SELECT 1 FROM em_history.management_trash tp
    WHERE tp.kind='project' AND COALESCE(NULLIF(tp.project,''),tp.key)=w.project)"""
SOURCE_COLUMNS = """
    COALESCE(prior.id,cur.id) AS effective_id,
    CASE WHEN prior.id IS NOT NULL THEN 'recovered'
         WHEN cur.content_type='session_backfill' THEN 'snapshot'
         ELSE 'formal' END AS checkpoint_source
"""


def describe(row):
    return {
        "checkpoint_source": row["checkpoint_source"],
        "snapshot_context_id": row["current_context_id"] if row["checkpoint_source"] != "formal" else None,
    }


def candidates(rows):
    return [dict(workstream_id=r["id"], project=r["project"], status=r["status"],
                 checkpoint_revision=int(r["checkpoint_revision"]), updated_at=r["updated_at"],
                 snippet=r["title"][:160], **describe(r)) for r in rows[:10]]


def select_task(conn, projects, fp, args, *, write=False, target=""):
    """Return (task, ambiguous alternatives). Writes never pick a different task by recency."""
    if not projects and not target:
        return None, []
    clauses, params = [VISIBLE], []
    if projects:
        clauses.append("lower(w.project)=ANY(%s)")
        params.append(projects)
    if target:
        clauses.append("w.id=%s")
        params.append(target)
    else:
        clauses.append("w.status IN ('open','paused','blocked')")
    if write:
        clauses.append("w.workspace_fingerprint=%s")
        params.append(fp)
        clauses.append("(cur.content_type<>'session_backfill' OR prior.id IS NOT NULL)")
    key = "" if target else session_key(args)
    match_sql, match_join, match_args = "false", "", []
    if key:
        # Resolve membership inside PG. Do not copy each task's L2 payload (which
        # may contain evidence, private decisions, etc.) into a navigation read.
        match_sql = """CASE WHEN pg_input_is_valid(detail.content,'jsonb')
            THEN (detail.content::jsonb->>'session_key'=%s OR
                  detail.content::jsonb->>'session_id'=%s) ELSE false END"""
        match_join = """ LEFT JOIN em_runtime.context_layers detail
            ON detail.item_id=COALESCE(prior.id,cur.id) AND detail.layer='l2' """
        match_args = [key, str(args["session_id"]).strip()]
    sql = ("SELECT w.*, " + SOURCE_COLUMNS + """,
        left(COALESCE(NULLIF(btrim(label.content),''),summary.content,''),180) AS title,
        """ + match_sql + """ AS session_match,
        f.workstream_id IS NOT NULL AS focused,COALESCE(f.revision,0) AS focus_rev
        """ + SOURCE + match_join + """
        LEFT JOIN em_runtime.context_layers label ON label.item_id=COALESCE(prior.id,cur.id)
            AND label.layer='l0'
        LEFT JOIN em_runtime.context_layers summary ON summary.item_id=COALESCE(prior.id,cur.id)
            AND summary.layer='l1' AND COALESCE(btrim(label.content),'')=''
        LEFT JOIN em_runtime.continuity_focus f ON f.project=w.project
            AND f.workspace_fingerprint=%s AND f.workstream_id=w.id
        WHERE """ + " AND ".join(clauses) + " ORDER BY w.updated_at DESC,w.id" +
        (" FOR UPDATE OF w" if write else ""))
    rows = conn.execute(sql, [*match_args, fp, *params]).fetchall()
    if target:
        return (rows[0] if rows else None), []
    # An explicit session can move between clients. Resolve it before narrowing
    # by the local workspace or choosing an unrelated formal task.
    exact = [r for r in rows if r["session_match"]] if key else []
    if exact or (write and key):
        rows = exact
    formal = [r for r in rows if r["checkpoint_source"] != "snapshot"]
    rows = formal or rows
    same = [r for r in rows if fp and r["workspace_fingerprint"] == fp]
    if not write and not key and fp:
        focus = [r for r in formal if r["focused"]]
        if len(focus) == 1:
            return focus[0], []
    rows = same or rows
    if key and not exact and any(r["project"] in ("general", "codex") for r in rows):
        return None, candidates(rows)
    if len(rows) > 1:
        if write:
            raise LanError("ambiguous_workstream")
        return None, candidates(rows)
    return (rows[0] if rows else None), []


def merged_checkpoint(conn, task, args):
    """Status-only updates and partial saves retain existing work and evidence."""
    layer = conn.execute("""SELECT content FROM em_runtime.context_layers
        WHERE item_id=(SELECT id FROM em_runtime.context_items
            WHERE identity_key=%s AND content_type='continuity' AND status='active' AND project=%s
            ORDER BY updated_at DESC,id DESC LIMIT 1) AND layer='l2'""",
        ("continuity:" + task["id"], task["project"])).fetchone()
    try:
        prev = json.loads(layer["content"]) if layer else {}
    except ValueError:
        prev = {}
    if not isinstance(prev, dict):
        prev = {}
    if "next_step" in args or "next_action" in args:
        prev.pop("next_step", None)
        prev.pop("next_action", None)
    if args.get("objective") and not args.get("summary"):
        prev.pop("summary", None)
    values = {**prev, **args}
    if str(args.get("summary") or "").strip() in ("", "Checkpoint saved") and prev.get("summary"):
        values["summary"] = prev["summary"]
    values["session_key"] = prev.get("session_key") or session_key(args)
    return values
