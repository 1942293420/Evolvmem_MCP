"""Task 2.5/2.10: MCP specs and handlers for experience_v2 tools."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import math
import time
import uuid
from typing import Any, Sequence

from evolvmem.experience_v2.delivery import HOOK_SURFACES
from evolvmem.experience_v2.recall_tuning import VALID_CATEGORIES, normalize_recall_tuning
from evolvmem.pitfall_hook import EVENT_KEY_RE, SIGNATURE_RE
from evolvmem.experience_v2.changes_sync import (
    changes_since,
    experience_catalog_summary,
    get_pg_experiences_by_ids,
    recall_pg_experiences,
)
from evolvmem.experience_v2.gate.dedupe import _encode_text, _resolve_gate_mode, run_l1_dedupe
from evolvmem.experience_v2.gate.rules import SqliteHistoryEvidenceVerifier, run_l0_gate
from evolvmem.experience_v2.writer import ExperienceWriter, TicketIssuer
from evolvmem.experience_v2.control.agent_identity import AgentAttribution
from evolvmem.experience_v2.control.reputation_policy import (
    ReputationCoordinator,
    ReputationPolicyConfig,
    TrustedChannel,
)
from evolvmem.experience_v2.gate.propose import (
    CATEGORIES,
    ProposalPolicyError,
    ProposalService,
    VALID_KINDS,
    VALID_OPS,
)
from evolvmem.experience_v2.pg_experience_store import (
    PgExperienceUnavailableError,
    load_pg_experience_settings,
    open_experience_conn,
)
from evolvmem.experience_v2.deadline_pg import open_experience_deadline
from evolvmem.manual_experience_mcp import ManualMcpError
from evolvmem.product_policy import load_policy

EXPERIENCE_V2_MCP_SPECS: dict[str, dict[str, Any]] = {
    'experience_propose': {
        'name': 'experience_propose',
        'description': (
            'Submit a reusable engineering experience proposal into the gated PG inbox '
            'under model tier and session quota enforcement. Returns proposal uid and state.'
        ),
        'annotations': {'readOnlyHint': False, 'openWorldHint': False},
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'op': {'type': 'string', 'enum': sorted(VALID_OPS)},
                'target_uid': {'type': 'string', 'minLength': 1, 'maxLength': 80},
                'category': {'type': 'string', 'enum': list(CATEGORIES)},
                'kind': {'type': 'string', 'enum': sorted(VALID_KINDS)},
                'problem': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
                'solution': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
                'reusable_experience': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
                'misbelief': {'type': 'string', 'maxLength': 400},
                'scope': {'type': 'object'},
                'evidence': {'type': 'array', 'items': {'type': 'object'}},
                'importance': {'type': 'integer', 'minimum': 1, 'maximum': 10},
                'pinned': {'type': 'boolean'},
                'session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'request_id': {'type': 'string', 'minLength': 8, 'maxLength': 128},
                'source_track': {'type': 'string', 'enum': ['live', 'backfill']},
            },
            'required': ['category', 'problem', 'solution', 'reusable_experience', 'request_id'],
        },
    },
    'experience_changes_since': {
        'name': 'experience_changes_since',
        'description': (
            'Return incremental PG experience changes since the given sequence cursor '
            '(or bootstrap the latest cursor without payload).'
        ),
        'annotations': {'readOnlyHint': True, 'openWorldHint': False},
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'cursor': {'type': 'integer', 'minimum': 0},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200},
                'bootstrap_only': {'type': 'boolean'},
            },
            'required': ['cursor'],
        },
    },
    'experience_feedback_report': {
        'name': 'experience_feedback_report',
        'description': (
            'Report whether recalled experiences from experience_recall were applied ' 
            'and whether they succeeded or failed in the current session.'
        ),
        'annotations': {'readOnlyHint': False, 'openWorldHint': False},
        'inputSchema': {
            'type': 'object',
            'additionalProperties': False,
            'properties': {
                'session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'delivery_id': {'type': 'string', 'format': 'uuid'},
                'item_uid': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                'adoption': {'type': 'string', 'enum': ['used', 'not_used', 'inapplicable']},
                'outcome': {'type': 'string', 'enum': ['success', 'failure', 'unknown']},
                'note': {'type': 'string', 'maxLength': 400},
            },
            'required': ['session_id', 'adoption', 'outcome'],
        },
    },
}


EXPERIENCE_RECALL_SPEC = {
    "name": "experience_recall",
    "description": "Recall relevant experiences from the authenticated user's authorized owners. After applying or skipping recalled experiences in this session, report the outcome via experience_feedback_report.",
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object", "additionalProperties": False, "required": ["query", "session_id"],
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 4000},
            "project": {"type": "string", "maxLength": 300},
            "constraints": {"type": "object", "maxProperties": 20,
                "propertyNames": {"minLength": 1, "maxLength": 100},
                "additionalProperties": {"type": "string", "maxLength": 1000}},
            "mode": {"type": "string", "enum": ["hook", "full"]},
            "category": {
                "type": "string",
                "enum": list(VALID_CATEGORIES),
                "description": "Optional domain category filter for targeted zero-token recall.",
            },
            "surface": {"type": "string", "enum": list(HOOK_SURFACES), "description": "Hook delivery entry point; omit for direct MCP calls."},
            "event_key": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                          "description": "Instant trigger only. Digest of the native tool call ID; query must be its normalized error fingerprint."},
            "workspace_key": {"type":"string", "pattern":"^[0-9a-f]{32}$",
                              "description":"Instant trigger only. Existing device/workspace fingerprint for a verified project lookup."},
            "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 1800},
            "session_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "workstream_id": {"type": "string", "maxLength": 128,
                "description": "Deprecated continuity identifier; never used as a session identifier."},
        },
    },
}


def valid_experience_recall_args(args):
    schema = EXPERIENCE_RECALL_SPEC["inputSchema"]
    if (not isinstance(args, dict) or set(args)-set(schema["properties"])
            or "query" not in args):
        return False
    if not isinstance(args.get("session_id"), str) or not args["session_id"].strip():
        return False
    if "surface" in args and (args.get("mode") != "hook" or args["surface"] not in HOOK_SURFACES):
        return False
    if args.get("surface") == "instant-trigger":
        if (not isinstance(args.get("event_key"), str) or not EVENT_KEY_RE.fullmatch(args["event_key"])
                or not isinstance(args.get("query"), str) or not SIGNATURE_RE.fullmatch(args["query"])):
            return False
        if "workspace_key" in args and (not isinstance(args["workspace_key"], str)
                or len(args["workspace_key"]) != 32 or any(c not in "0123456789abcdef" for c in args["workspace_key"])):
            return False
    elif "event_key" in args or "workspace_key" in args:
        return False
    query = args["query"]
    if (not isinstance(query, str) or not query.strip() or len(query) > 4000
            or any(ord(c) < 32 and c not in "\n\r\t" for c in query)):
        return False
    if "project" in args and (not isinstance(args["project"], str) or len(args["project"]) > 300):
        return False
    if "category" in args and (not isinstance(args["category"], str) or args["category"] not in VALID_CATEGORIES):
        return False
    constraints = args.get("constraints", {})
    if (not isinstance(constraints, dict) or len(constraints) > 20
            or any(not isinstance(k, str) or not 1 <= len(k) <= 100
                or not isinstance(v, str) or len(v) > 1000 for k, v in constraints.items())):
        return False
    if args.get("mode", "full") not in ("hook", "full"):
        return False
    if type(args.get("timeout_ms", 1800)) is not int or not 1 <= args.get("timeout_ms", 1800) <= 1800:
        return False
    return all(key not in args or isinstance(args[key], str)
        and (1 if key == "session_id" else 0) <= len(args[key]) <= 128
        for key in ("session_id", "workstream_id"))


EXPERIENCE_GET_SPEC = {
    "name": "experience_get",
    "description": (
        "Fetch full L2 details (problem, solution, conditions, verification) for 1-5 experience IDs "
        "discovered via L1 clues or directory search, and record the expansion in recall analytics. "
        "Report usage via experience_feedback_report."
    ),
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["ids", "session_id"],
        "properties": {
            "ids": {
                "type": "array",
                "minItems": 1,
                "maxItems": 5,
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
            },
            "session_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "project": {"type": "string", "maxLength": 300},
            "delivery_ids": {
                "type": "array",
                "minItems": 1,
                "maxItems": 5,
                "items": {"type": "string", "format": "uuid"},
            },
        },
    },
}


def valid_experience_get_args(args) -> bool:
    schema = EXPERIENCE_GET_SPEC["inputSchema"]
    if not isinstance(args, dict) or set(args) - set(schema["properties"]):
        return False
    ids = args.get("ids")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 5
            or any(not isinstance(i, str) or not i.strip() or len(i) > 128
                   or any(ord(c) < 32 for c in i) for i in ids)):
        return False
    session_id = args.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128:
        return False
    if "project" in args and (not isinstance(args["project"], str) or len(args["project"]) > 300):
        return False
    if "category" in args and (not isinstance(args["category"], str) or args["category"] not in VALID_CATEGORIES):
        return False
    if "delivery_ids" in args:
        dids = args["delivery_ids"]
        if not isinstance(dids, list) or not 1 <= len(dids) <= 5:
            return False
        for d in dids:
            if not isinstance(d, str):
                return False
            try:
                uuid.UUID(d)
            except ValueError:
                return False
    return True


class _PrecomputedEmbedder:
    def __init__(self, vec: list[float]):
        self._vec = vec

    def encode(self, _text: str, _kind: str = 'document') -> list[float]:
        return self._vec


def _precompute_vector(embedder: Any, args: dict[str, Any]) -> list[float] | None:
    if embedder is None or not getattr(embedder, 'is_loaded', True):
        return None
    doc_text = f"{args.get('problem', '')}\n{args.get('solution', '')}\n{args.get('reusable_experience', '')}"
    try:
        return _encode_text(embedder, doc_text)
    except Exception:
        return None


def _build_live_gate_hook(
    *,
    owner_id: str = '',
    history_db_paths: Sequence[Path | str],
    vec: list[float] | None,
    ticket_secret: bytes,
    gate_mode: str | dict[str, str],
    category: str,
):
    from evolvmem.product_policy import load_policy
    if load_policy().history_pg_enabled:
        import os
        from evolvmem.experience_v2.pipeline.pg_history_reader import PgHistoryEvidenceVerifier, PgHistoryReader
        uid = str(owner_id or os.environ.get('EVOLVMEM_CONSOLE_OWNER_ID') or '').strip()
        verifier = PgHistoryEvidenceVerifier(PgHistoryReader(user_id=uid))
    else:
        existing = [Path(p) for p in history_db_paths if p and str(p).strip() and Path(p).is_file()]
        verifier = SqliteHistoryEvidenceVerifier(existing) if existing else None

    def _hook(conn, uid: str) -> dict[str, Any]:
        l0 = run_l0_gate(conn, uid, evidence_verifier=verifier, require_evidence=True)
        if l0['verdict'] != 'pass':
            return l0
        if vec is not None:
            return run_l1_dedupe(
                conn,
                uid,
                embedder=_PrecomputedEmbedder(vec),
                ticket_issuer=TicketIssuer(ticket_secret, gate_id='L1_dedupe'),
                writer=ExperienceWriter(ticket_secret),
                gate_mode=gate_mode, configured_judge=load_policy().ai_processing_enabled,
            )
        mode = _resolve_gate_mode(gate_mode, category)
        if mode in ('review', 'partial', 'auto'):
            conn.execute("UPDATE experience_proposals SET state = 'review', updated_at = now() WHERE uid = %s", (uid,))
        return l0

    return _hook


def call_experience_v2_tool(
    tool_name: str,
    args: dict[str, Any],
    *,
    owner_id: str,
    actor_id: str,
    attribution: AgentAttribution,
    channel: TrustedChannel = TrustedChannel.MCP_CLIENT,
    reputation_config: ReputationPolicyConfig | None = None,
    gate_hook=None,
    history_db_paths: Sequence[Path | str] | None = None,
    embedder: Any = None,
    settings: Any = None,
) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ManualMcpError('invalid_arguments')
    policy = load_policy()
    if not policy.valid or not policy.experience_v2_enabled:
        raise ManualMcpError('experience_v2_disabled')
    if tool_name not in EXPERIENCE_V2_MCP_SPECS:
        raise ManualMcpError('unknown_tool')

    spec = EXPERIENCE_V2_MCP_SPECS[tool_name]['inputSchema']
    if set(args) - set(spec['properties']) or set(spec.get('required', [])) - set(args):
        raise ManualMcpError('invalid_arguments')

    pre_vec = _precompute_vector(embedder, args) if (tool_name == 'experience_propose' and gate_hook is None and history_db_paths is not None) else None
    try:
        settings = settings if settings is not None else load_pg_experience_settings()
        if tool_name == 'experience_propose' and gate_hook is None and history_db_paths is not None:
            gate_hook = _build_live_gate_hook(
                owner_id=owner_id,
                history_db_paths=history_db_paths,
                vec=pre_vec,
                ticket_secret=settings.ticket_secret,
                gate_mode=policy.experience_gate_mode,
                category=str(args.get('category') or ''),
            )
        with open_experience_conn(settings, role='coordinator') as conn:
            if tool_name == 'experience_changes_since':
                return changes_since(
                    conn,
                    owner_id=owner_id,
                    cursor=int(args.get('cursor', 0)),
                    limit=int(args.get('limit', 50)),
                    bootstrap_only=bool(args.get('bootstrap_only', False)),
                )
            if tool_name == 'experience_feedback_report':
                return _handle_feedback_report(conn, settings=settings, owner_id=owner_id,
                                              actor_id=actor_id, attribution=attribution, args=args)
            from evolvmem.experience_v2.gate.propose import _ConfigOnlyReputationStore
            engine = (
                ReputationCoordinator(_ConfigOnlyReputationStore(), config=reputation_config)
                if reputation_config is not None else None
            )
            svc = ProposalService(reputation_engine=engine)
            return svc.propose(
                conn,
                owner_id=owner_id,
                actor_id=actor_id,
                channel=channel,
                attribution=attribution,
                body=args,
                source_kind='agent',
                gate_hook=gate_hook,
            )
    except PgExperienceUnavailableError:
        raise ManualMcpError('pg_experience_unavailable') from None
    except ProposalPolicyError as exc:
        raise ManualMcpError(exc.code) from None


def _handle_feedback_report(
    conn,
    *,
    settings,
    owner_id: str,
    actor_id: str,
    attribution: AgentAttribution,
    args: dict[str, Any],
) -> dict[str, Any]:
    from psycopg.types.json import Jsonb
    from evolvmem.experience_v2 import confidence as conf_mod
    from evolvmem.experience_v2.delivery import HOOK_SURFACES
    from evolvmem.experience_v2.outcome_worker import RULES_VERSION
    from evolvmem.experience_v2.writer import ExperienceWriteError

    session_id = str(args.get('session_id') or '').strip()
    adoption = args.get('adoption')
    outcome = args.get('outcome')
    delivery_id = args.get('delivery_id')
    item_uid = args.get('item_uid')
    if (not session_id or len(session_id) > 128
            or adoption not in ('used', 'not_used', 'inapplicable')
            or outcome not in ('success', 'failure', 'unknown')
            or (not delivery_id and not item_uid)):
        raise ManualMcpError('invalid_arguments')
    if delivery_id is not None:
        try:
            delivery_id = str(uuid.UUID(str(delivery_id)))
        except ValueError:
            raise ManualMcpError('invalid_arguments') from None
    if item_uid is not None:
        item_uid = str(item_uid).strip()
        if not item_uid or len(item_uid) > 128:
            raise ManualMcpError('invalid_arguments')
    note_text = str(args.get('note') or '').strip()[:400]
    effective_outcome = outcome if adoption == 'used' else 'unknown'
    with conn.transaction():
        if delivery_id is not None:
            row = conn.execute(
                """SELECT delivery_id::text, owner_id, item_uid, channel, usage_result, outcome_check_status FROM retrieval_impressions
                   WHERE delivery_id = %s::uuid AND recipient_id = %s AND session_id = %s FOR UPDATE""",
                (delivery_id, owner_id, session_id),
            ).fetchone()
            if row and item_uid and row[2] != item_uid:
                raise ManualMcpError('invalid_arguments')
        else:
            row = conn.execute(
                """SELECT delivery_id::text, owner_id, item_uid, channel, usage_result, outcome_check_status FROM retrieval_impressions
                   WHERE recipient_id = %s AND session_id = %s AND item_uid = %s
                   ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE""",
                (owner_id, session_id, item_uid),
            ).fetchone()
        if not row:
            raise ManualMcpError('impression_not_found')
        matched_delivery_id, note_owner_id, matched_item_uid, surface, prior, status = row
        if not matched_delivery_id:
            raise ManualMcpError('impression_not_found')
        usage_result = {
            'adoption': adoption,
            'outcome': effective_outcome,
            'reason': 'agent_explicit_report',
            'note': note_text,
            'evidence': [{'kind': 'agent_report', 'actor': str(actor_id or owner_id),
                          'client': attribution.client if attribution else ''}],
            'reported_at': datetime.now(timezone.utc).isoformat(),
            'rules_version': RULES_VERSION,
            'llm_calls': 0,
        }
        # Archive evidence and owner verdicts outrank agent statements. Keep the
        # report alongside them, without blocking future transcript attribution.
        prior = prior if isinstance(prior, dict) else {}
        separate = (surface in HOOK_SURFACES or status == 'manual_verified'
                    or prior.get('reason') == 'owner_manual_feedback' or prior.get('source'))
        if separate:
            usage_result = {
                'adoption': 'unknown', 'outcome': 'unknown', 'reason': 'awaiting_analysis',
                'evidence': [], 'llm_calls': 0, **prior, 'agent_report': usage_result,
            }
        conn.execute(
            """UPDATE retrieval_impressions
               SET delivery_state = CASE WHEN delivery_state = 'offered' THEN 'delivered' ELSE delivery_state END,
                   delivered_at = COALESCE(delivered_at, clock_timestamp()),
                   delivery_evidence = COALESCE(NULLIF(delivery_evidence, ''), 'agent_feedback_confirmed'),
                   usage_result = %s,
                   outcome_check_status = %s
               WHERE delivery_id = %s::uuid""",
            (Jsonb(usage_result), status if separate else 'reported', matched_delivery_id),
        )
    usage_updated = False
    try:
        res = conf_mod.refresh_note(conn, settings.ticket_secret, note_owner_id, matched_item_uid)
        usage_updated = 'experience' in (res or {})
    except ExperienceWriteError:
        usage_updated = False
    return {
        'ok': True,
        'delivery_id': matched_delivery_id,
        'item_uid': matched_item_uid,
        'adoption': adoption,
        'outcome': effective_outcome,
        'usage_updated': usage_updated,
        'confidence_updated': False,  # The report itself carries no outcome vote.
    }


def call_pg_experience_recall(
    args: dict[str, Any],
    *,
    owner_id: str,
    attribution: AgentAttribution | None = None,
    channel: str = 'mcp',
    settings: Any = None,
    deadline: float | None = None,
    authorized_owner_ids: list[str] | None = None,
    tuning: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not valid_experience_recall_args(args):
        return {'error': 'invalid_arguments'}
    requested = args.get('timeout_ms', 1800)
    if type(requested) is not int or requested <= 0:
        return {'error': 'invalid_arguments'}
    started = time.monotonic()
    if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
        return {'error': 'invalid_arguments'}
    until = min(started + min(1800, requested)/1000, deadline) if deadline is not None else started + min(1800, requested)/1000
    session_id = args.get('session_id')
    if session_id is not None and (not isinstance(session_id, str) or not 1 <= len(session_id) <= 128):
        return {'error': 'invalid_arguments'}
    try:
        with open_experience_deadline(settings, role='coordinator', deadline=until) as conn:
            if args.get('surface') == 'instant-trigger':
                from evolvmem.experience_v2.pitfall_trigger import recall_pitfall
                return recall_pitfall(conn, owner_id=owner_id, authorized_owner_ids=authorized_owner_ids,
                    signature=args['query'], event_key=args['event_key'], session_id=session_id,
                    project=args.get('project', ''), constraints=args.get('constraints', {}),
                    agent_client=attribution.client if attribution else '', model=attribution.model if attribution else '',
                    deadline=until)
            return recall_pg_experiences(
                conn, owner_id=owner_id, query=args.get('query'),
                project=str(args.get('project') or ''), constraints=args.get('constraints'),
                category=args.get('category'),
                mode=str(args.get('mode') or 'full'), channel=args.get('surface', 'prompt-submit') if args.get('mode') == 'hook' else channel, session_id=session_id,
                agent_client=attribution.client if attribution is not None else '',
                model=attribution.model if attribution is not None else '',
                deadline=until, authorized_owner_ids=authorized_owner_ids, tuning=tuning,
            )
    except TimeoutError:
        return {'error': 'request_timeout'}
    except ValueError:
        return {'error': 'invalid_arguments'}
    except PgExperienceUnavailableError:
        return {'error': 'pg_experience_unavailable'}


def call_pg_experience_catalog(
    *,
    owner_id: str,
    project: str = '',
    settings: Any = None,
    deadline: float | None = None,
    authorized_owner_ids: list[str] | None = None,
    tuning: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    until = min(started + 0.8, deadline) if deadline is not None else started + 0.8
    owners = [owner_id] if authorized_owner_ids is None else authorized_owner_ids
    eff = normalize_recall_tuning(tuning)
    with open_experience_deadline(settings, role='reader', deadline=until) as conn:
        return experience_catalog_summary(
            conn,
            owner_ids=owners, recipient_id=owner_id,
            project=project,
            pinned_enabled=bool(eff['l0_pinned_enabled']),
            pinned_limit=int(eff['l0_pinned_limit']),
            pinned_max_chars=int(eff['l0_pinned_max_chars']),
        )


def call_pg_experience_get(
    args: dict[str, Any],
    *,
    owner_id: str,
    attribution: AgentAttribution | None = None,
    settings: Any = None,
    deadline: float | None = None,
    authorized_owner_ids: list[str] | None = None,
) -> dict[str, Any]:
    if not valid_experience_get_args(args):
        return {'error': 'invalid_arguments'}
    started = time.monotonic()
    if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
        return {'error': 'invalid_arguments'}
    until = min(started + 1.8, deadline) if deadline is not None else started + 1.8
    try:
        with open_experience_deadline(settings, role='coordinator', deadline=until) as conn:
            return get_pg_experiences_by_ids(
                conn,
                owner_id=owner_id,
                ids=list(args['ids']),
                session_id=str(args['session_id']).strip(),
                project=str(args.get('project') or ''),
                agent_client=attribution.client if attribution is not None else '',
                model=attribution.model if attribution is not None else '',
                deadline=until,
                authorized_owner_ids=authorized_owner_ids,
            )
    except TimeoutError:
        return {'error': 'request_timeout'}
    except ValueError:
        return {'error': 'invalid_arguments'}
    except PgExperienceUnavailableError:
        return {'error': 'pg_experience_unavailable'}
