"""Exact zero-model matching for observed tool failures. Only hooks confirm exposure."""
from __future__ import annotations

import json
import time
import uuid

from evolvmem.pitfall_hook import EVENT_KEY_RE, SIGNATURE_RE, error_signature
from .hybrid_search import _SHA, _budget
from .outcome_rules import command_keys

# Provenance metadata attached to historical imports has no applicability meaning.
_METADATA = {"legacy_id", "source_ref", "error_signature"}
_ACTIVE_SCOPE = """owner_id = ANY(%s::text[]) AND status='active'
             AND deleted_at IS NULL AND confidence_a >= confidence_b
             AND (valid_from IS NULL OR valid_from <= CURRENT_TIMESTAMP)
             AND (valid_until IS NULL OR valid_until > CURRENT_TIMESTAMP)
             AND jsonb_typeof(scope)='object'
             AND lower(btrim(COALESCE(scope->>'project',''))) IN ('',lower(btrim(%s)))
             AND lower(btrim(COALESCE(scope->>'repo',''))) IN ('',lower(btrim(%s)))"""

ACTIVE_PITFALL_FILTER = "kind='pitfall' AND " + _ACTIVE_SCOPE
BINDABLE_NOTE_FILTER = "(kind='pitfall' OR (origin='manual' AND kind IS NULL)) AND " + _ACTIVE_SCOPE


def scope_requirements(scope):
    if not isinstance(scope, dict) or not isinstance(scope.get("constraints", {}), dict):
        return None
    requirements = [(k, v) for k, v in scope.items() if k not in _METADATA | {"constraints"}]
    requirements.extend(scope.get("constraints", {}).items())
    parsed = {}
    for name, wanted in requirements:
        if not isinstance(name, str) or not isinstance(wanted, str):
            return None
        key = name.strip().casefold()
        if key in ("project", "repo", "项目"):
            key = "project"
        if wanted.strip():
            value = wanted.strip()
            if key in parsed and parsed[key].casefold() != value.casefold():
                return None
            parsed[key] = value
    return list(parsed.items())


def project_requirements(scope, project):
    """Conditions the owner is connecting to. Every stored project restriction must agree."""
    requirements = scope_requirements(scope)
    if requirements is None or any(wanted.casefold() != project.strip().casefold()
                                   for key, wanted in requirements if key == "project"):
        return None
    return requirements


def scope_specificity(scope, project, observed):
    """A missing/unsupported requirement abstains; generic notes can match known facts."""
    requirements = project_requirements(scope, project)
    if requirements is None:
        return None
    matched = set()
    for key, wanted in requirements:
        actual = project if key == "project" else observed.get(key)
        if not isinstance(actual, str) or wanted.casefold() != actual.strip().casefold():
            return None
        matched.add(key)
    return len(matched)


def _matches(problem, scope, signature):
    source = scope.get("error_signature", problem)
    return isinstance(source, str) and (source == signature or error_signature(source) == signature)


def without_signature(scope):
    cleaned = dict(scope) if isinstance(scope, dict) else {}
    cleaned.pop("error_signature", None)
    constraints = cleaned.get("constraints")
    if isinstance(constraints, dict) and "error_signature" in constraints:
        cleaned["constraints"] = {key: value for key, value in constraints.items() if key != "error_signature"}
    return cleaned


def reconciled_scope(original, suggested):
    """Keep verified conditions on their original note when a judge suggests a scope split."""
    updated = without_signature(suggested)
    if not isinstance(original, dict) or not original.get("error_signature"):
        return updated
    if isinstance(original.get("constraints"), dict) and isinstance(updated.get("constraints"), dict):
        additions = {**updated["constraints"], **original["constraints"]}
        return {**updated, **original, "constraints": additions}
    return {**updated, **original}


def _choose(conn, owners, project, observed, signature, recipient, deadline):
    # Read the narrow partial index by owner; no embedding, model, global
    # top-k cap or stale client cache. Stream candidates in bounded batches.
    best = None
    ambiguous = False
    _budget(conn, deadline)
    with conn.cursor(name="instant_pitfalls") as cur:
        cur.execute(f"""SELECT id,owner_id,problem,scope,revision,pinned,importance,confidence_a,confidence_b
                        FROM experience_notes n WHERE {ACTIVE_PITFALL_FILTER}
                        AND (origin NOT IN ('pipeline','agent') OR (origin='pipeline' AND scope->>'error_signature'=%s AND EXISTS (
                          SELECT 1 FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(evidence)='array' THEN evidence ELSE '[]'::jsonb END) proof
                          WHERE proof->>'kind'='native_tool_failure' AND proof->>'signature'=%s
                            AND proof->>'candidate_sha256'={_SHA}
                            AND scope - 'error_signature' @> (proof->'applicability'))))""",
                    (owners, project, project, signature, signature))
        while rows := cur.fetchmany(80):
            if time.monotonic() >= deadline:
                raise TimeoutError("pitfall_deadline_exceeded")
            for nid, owner, problem, scope, revision, pinned, importance, a, b in rows:
                specificity = scope_specificity(scope, project, observed)
                if specificity is None or not _matches(problem, scope, signature):
                    continue
                rank = (specificity, owner == recipient, bool(pinned))
                if best is None or rank > best[0]:
                    best = rank, nid, revision
                    ambiguous = False
                elif rank == best[0]:
                    ambiguous = True
    if best is None or ambiguous:
        return None
    # A concurrent edit/retirement cannot offer an old preview. This snapshot
    # and the INSERT below are in the same transaction.
    _budget(conn, deadline)
    return conn.execute(f"""SELECT id,owner_id,problem,solution,reusable_experience,scope,category
                            FROM experience_notes WHERE id=%s AND revision=%s AND {ACTIVE_PITFALL_FILTER} FOR SHARE""",
                        (best[1], best[2], owners, project, project)).fetchone()


def _confirmed_note(conn, recipient, owners, project, observed, signature, deadline):
    if not has_bound_project(project) or recipient not in owners:
        return None
    _budget(conn, deadline)
    binding = conn.execute("""SELECT note_id,note_revision FROM experience_pitfall_bindings
        WHERE owner_id=%s AND project=%s AND signature=%s AND note_id IS NOT NULL FOR SHARE""",
        (recipient, project, signature)).fetchone()
    if not binding:
        return None
    row = conn.execute(f"""SELECT id,owner_id,problem,solution,reusable_experience,scope,category
        FROM experience_notes WHERE id=%s AND revision=%s AND {BINDABLE_NOTE_FILTER} FOR SHARE""",
        (*binding, [recipient], project, project)).fetchone()
    return row if row and scope_specificity(row[5], project, observed) is not None else None


def has_bound_project(project):
    return isinstance(project, str) and project.strip().casefold() not in {
        '', 'unknown', 'unbound', '(unknown)', '__unbound__'}


def recall_pitfall(conn, *, owner_id, authorized_owner_ids, project, constraints, session_id,
                   agent_client, model, signature, event_key, deadline):
    if not (isinstance(signature, str) and SIGNATURE_RE.fullmatch(signature) and
            isinstance(event_key, str) and EVENT_KEY_RE.fullmatch(event_key) and owner_id and session_id):
        raise ValueError("invalid_pitfall_event")
    result = {"source":"pg_experience_v2", "results":[], "llm_calls":0,
              "diagnostics":{"mode":"exact_pitfall_signature"}}
    owners = [owner_id] if authorized_owner_ids is None else authorized_owner_ids
    observed = {key.strip().casefold(): value for key, value in (constraints or {}).items()}
    with conn.transaction():
        _budget(conn, deadline)
        fresh = conn.execute("""INSERT INTO experience_pitfall_events
            (owner_id,project,session_id,event_key,signature) VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (owner_id,session_id,event_key) DO UPDATE SET source_track='live',
                project=COALESCE(NULLIF(EXCLUDED.project,''), experience_pitfall_events.project)
            WHERE experience_pitfall_events.source_track='backfill'
                AND experience_pitfall_events.signature=EXCLUDED.signature
                AND experience_pitfall_events.delivery_id IS NULL
                AND (experience_pitfall_events.project='' OR EXCLUDED.project=''
                    OR experience_pitfall_events.project=EXCLUDED.project)
            RETURNING event_key""",
            (owner_id,project,session_id,event_key,signature)).fetchone()
        if not fresh:
            return result
        candidate = _confirmed_note(conn, owner_id, owners, project, observed, signature, deadline)
        if candidate is None:
            candidate = _choose(conn, owners, project, observed, signature, owner_id, deadline)
            if candidate and (scope_specificity(candidate[5], project, observed) is None
                              or not _matches(candidate[2], candidate[5], signature)):
                candidate = None
        if candidate is None:
            return result
        nid, source_owner, problem, solution, rule, scope, category = candidate
        delivery_id = str(uuid.uuid4())
        preview = {"id":nid, "category":category, "problem":problem, "solution":solution,
                   "reusable_experience":rule, "delivery_id":delivery_id}
        # Never return a clipped solution or attach a receipt to an incomplete note.
        if len(json.dumps([preview], ensure_ascii=False, separators=(",",":")).encode("utf-8")) > 4800:
            return result
        _budget(conn, deadline)
        conn.execute("""INSERT INTO retrieval_impressions
            (owner_id,item_uid,session_id,channel,rank,agent_client,model,delivery_id,recipient_id,
             project,score,match_types,outcome_command_keys,delivery_state)
            VALUES (%s,%s,%s,'instant-trigger',1,%s,%s,%s,%s,%s,1.0,ARRAY['error_signature'],%s,'offered')""",
            (source_owner,nid,session_id,agent_client or "",model or "",delivery_id,owner_id,project,command_keys(solution)))
        conn.execute("""UPDATE experience_pitfall_events SET delivery_id=%s
                        WHERE owner_id=%s AND session_id=%s AND event_key=%s""",
                     (delivery_id,owner_id,session_id,event_key))
        result["results"] = [preview]
    return result


def _proven_candidates(conn, owner, project):
    """Only an attributable problem or unchanged native evidence can auto-link.

    A solution often quotes unrelated errors. Never use examples, an agent's
    unverified assertion, or an id-based tie-break as the owner's decision.
    """
    notes = conn.execute(
        f"""SELECT id,revision,problem,scope FROM experience_notes n WHERE {BINDABLE_NOTE_FILTER}
            AND (origin IN ('manual','legacy') OR (origin='pipeline' AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(
                    CASE WHEN jsonb_typeof(evidence)='array' THEN evidence ELSE '[]'::jsonb END) proof
                WHERE proof->>'kind'='native_tool_failure'
                    AND proof->>'signature'=n.scope->>'error_signature'
                    AND proof->>'candidate_sha256'={_SHA}
                    AND n.scope - 'error_signature' @> (proof->'applicability'))))""",
        ([owner], project, project),
    ).fetchall()
    groups = {}
    for nid, revision, problem, scope in notes:
        if project_requirements(scope, project) is None:
            continue
        signature = scope.get("error_signature", problem)
        if not isinstance(signature,str):
            continue
        if not SIGNATURE_RE.fullmatch(signature):
            signature = error_signature(signature)
        if signature:
            groups.setdefault(signature, []).append((nid, int(revision)))
    return groups


def auto_bind_pitfall_events(conn, owner_id: str) -> dict[str, int]:
    """Zero-token deterministic binder linking unbound pitfall events to matching active notes."""
    unbound = conn.execute(
        """SELECT DISTINCT ON (e.project, e.signature) e.project, e.signature, e.session_id, e.event_key
           FROM experience_pitfall_events e
           WHERE e.owner_id = %s AND e.project <> ''
             AND NOT EXISTS (
                 SELECT 1 FROM experience_pitfall_bindings b
                 WHERE b.owner_id = e.owner_id AND b.project = e.project AND b.signature = e.signature
             )
           ORDER BY e.project, e.signature, e.observed_at DESC, e.event_key DESC""",
        (owner_id,),
    ).fetchall()
    bound = 0
    prior_project, candidates = None, {}
    for project, signature, session_id, event_key in unbound:
        if not has_bound_project(project):
            continue
        if project != prior_project:
            candidates = _proven_candidates(conn, owner_id, project)
            prior_project = project
        matching = candidates.get(signature, [])
        if len(matching)!=1:
            continue
        note_id, note_revision = matching[0]
        row = conn.execute(
            """INSERT INTO experience_pitfall_bindings
                   (owner_id, project, signature, note_id, note_revision, session_id, event_key, revision)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 1)
               ON CONFLICT (owner_id, project, signature) DO NOTHING
               RETURNING note_id""",
            (owner_id, project, signature, note_id, note_revision, session_id, event_key),
        ).fetchone()
        if row:
            bound += 1
    return {"checked": len(unbound), "bound": bound}


def auto_bind_unbound_owners(conn) -> dict[str, int]:
    owners = [
        row[0]
        for row in conn.execute(
            """SELECT DISTINCT e.owner_id FROM experience_pitfall_events e
               WHERE e.project <> '' AND NOT EXISTS (
                   SELECT 1 FROM experience_pitfall_bindings b
                   WHERE b.owner_id = e.owner_id AND b.project = e.project AND b.signature = e.signature
               )"""
        ).fetchall()
    ]
    total_checked = total_bound = 0
    for owner in owners:
        res = auto_bind_pitfall_events(conn, owner)
        total_checked += res["checked"]
        total_bound += res["bound"]
    return {"owners": len(owners), "checked": total_checked, "bound": total_bound}
