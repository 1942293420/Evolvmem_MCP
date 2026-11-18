"""Exact zero-model matching for observed tool failures. Only hooks confirm exposure."""
from __future__ import annotations

import json
import time
import uuid

from evolvmem.pitfall_hook import EVENT_KEY_RE, SIGNATURE_RE, error_signature
from .hybrid_search import _budget
from .outcome_rules import command_keys

# Provenance metadata attached to historical imports has no applicability meaning.
_METADATA = {"legacy_id", "source_ref", "error_signature"}
_ACTIVE = """owner_id = ANY(%s::text[]) AND kind='pitfall' AND status='active'
             AND deleted_at IS NULL AND confidence_a >= confidence_b
             AND (valid_from IS NULL OR valid_from <= CURRENT_TIMESTAMP)
             AND (valid_until IS NULL OR valid_until > CURRENT_TIMESTAMP)
             AND jsonb_typeof(scope)='object'
             AND lower(btrim(COALESCE(scope->>'project',''))) IN ('',lower(btrim(%s)))
             AND lower(btrim(COALESCE(scope->>'repo',''))) IN ('',lower(btrim(%s)))"""


def scope_specificity(scope, project, observed):
    """A missing/unsupported requirement abstains; generic notes can match known facts."""
    if not isinstance(scope, dict) or not isinstance(scope.get("constraints", {}), dict):
        return None
    requirements = [(k, v) for k, v in scope.items() if k not in _METADATA | {"constraints"}]
    requirements.extend(scope.get("constraints", {}).items())
    matched = set()
    for name, wanted in requirements:
        if not isinstance(wanted, str):
            return None
        if not wanted.strip():
            continue
        key = name.strip().casefold()
        if key in ("project", "repo", "项目"):
            key, actual = "project", project
        else:
            actual = observed.get(key)
        if not isinstance(actual, str) or wanted.strip().casefold() != actual.strip().casefold():
            return None
        matched.add(key)
    return len(matched)


def _matches(problem, scope, signature):
    source = scope.get("error_signature", problem)
    return isinstance(source, str) and (source == signature or error_signature(source) == signature)


def _choose(conn, owners, project, observed, signature, recipient, deadline):
    # Read the narrow partial index by owner; no embedding, model, global
    # top-k cap or stale client cache. Stream candidates in bounded batches.
    best = None
    _budget(conn, deadline)
    with conn.cursor(name="instant_pitfalls") as cur:
        cur.execute(f"""SELECT id,owner_id,problem,scope,revision,pinned,importance,confidence_a,confidence_b
                        FROM experience_notes WHERE {_ACTIVE}""", (owners, project, project))
        while rows := cur.fetchmany(80):
            if time.monotonic() >= deadline:
                raise TimeoutError("pitfall_deadline_exceeded")
            for nid, owner, problem, scope, revision, pinned, importance, a, b in rows:
                specificity = scope_specificity(scope, project, observed)
                if specificity is None or not _matches(problem, scope, signature):
                    continue
                rank = (specificity, a / max(a+b, 1), pinned, importance, owner == recipient, owner, nid)
                if best is None or rank > best[0]:
                    best = rank, nid, revision
    if best is None:
        return None
    # A concurrent edit/retirement cannot offer an old preview. This snapshot
    # and the INSERT below are in the same transaction.
    _budget(conn, deadline)
    return conn.execute(f"""SELECT id,owner_id,problem,solution,reusable_experience,scope,category
                            FROM experience_notes WHERE id=%s AND revision=%s AND {_ACTIVE} FOR SHARE""",
                        (best[1], best[2], owners, project, project)).fetchone()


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
        candidate = _choose(conn, owners, project, observed, signature, owner_id, deadline)
        if candidate is None:
            return result
        nid, source_owner, problem, solution, rule, scope, category = candidate
        if scope_specificity(scope, project, observed) is None or not _matches(problem, scope, signature):
            return result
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
