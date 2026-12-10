"""Data models, HMAC admission tickets, and formatting helpers for ExperienceWriter."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
from typing import Any, Literal

from evolvmem.product_policy import EXPERIENCE_CATEGORIES as CATEGORIES

_SELECT_COLS = (
    'id, owner_id, category, problem, solution, reusable_experience, origin, kind, '
    'misbelief, scope, evidence, occurrence_count, importance, pinned, status, '
    'confidence_a, confidence_b, stability, last_used_at, use_count, valid_from, valid_until, '
    'proposal_uid, source_actor, source_device_id, source_agent, source_model, '
    'revision, deleted_at, created_at, updated_at, retrieval_embedding_contract, '
    'retrieval_embedding_content_sha256, retrieval_embedding_updated_at'
)


class TicketVerificationError(PermissionError):
    """Raised when an AdmissionTicket is missing, forged, tampered, or unverified."""


class ExperienceWriteError(ValueError):
    """Domain/concurrency write error matching manual_experiences semantics."""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class AdmissionTicket:
    proposal_uid: str
    decision_id: str
    lane: Literal['user_fast', 'gated']
    issued_by: str
    signature: str


@dataclass(frozen=True)
class Op:
    action: Literal['create', 'update', 'delete', 'retire', 'restore', 'merge_evidence', 'import_manual', 'rollback', 'reconcile_state', 'reembed', 'feedback_score', 'wake', 'sleep']
    owner_id: str
    actor_id: str
    request_id: str
    note_id: str | None = None
    category: str | None = None
    problem: str | None = None
    solution: str | None = None
    reusable_experience: str | None = None
    expected_revision: int | None = None
    expected_content_sha256: str | None = None
    origin: str = 'manual'
    kind: str | None = None
    misbelief: str = ''
    scope: dict[str, Any] = field(default_factory=dict)
    update_scope: bool = False
    evidence: list[dict[str, Any]] = field(default_factory=list)
    importance: int = 5
    pinned: bool = False
    status: str = 'active'
    embedding: list[float] | None = None
    source_device_id: str = ''
    agent_client: str = ''
    model: str = ''
    deleted_at: Any = None
    created_at: Any = None
    updated_at: Any = None
    revision: int | None = None
    target_event_seq: int | None = None
    restore_snapshot: dict[str, Any] | None = None
    valid_from: Any = None
    valid_until: Any = None


def _secret_bytes(secret: bytes | str) -> bytes:
    if isinstance(secret, bytes):
        out = secret
    elif isinstance(secret, str):
        out = secret.encode('utf-8')
    else:
        raise TicketVerificationError('invalid_ticket_secret')
    if not out:
        raise TicketVerificationError('empty_ticket_secret')
    return out


def _canonical_ticket_msg(proposal_uid: str, decision_id: str, lane: str, issued_by: str) -> bytes:
    return f'{proposal_uid}\n{decision_id}\n{lane}\n{issued_by}'.encode('utf-8')


class TicketIssuer:
    def __init__(self, secret: bytes | str, *, gate_id: str = 'gate-v2'):
        self._secret = _secret_bytes(secret)
        self.gate_id = str(gate_id).strip() or 'gate-v2'

    def issue(self, *, proposal_uid: str, decision_id: str, lane: Literal['user_fast', 'gated']) -> AdmissionTicket:
        if lane not in ('user_fast', 'gated'):
            raise TicketVerificationError('invalid_ticket_lane')
        p_uid = str(proposal_uid or '').strip()
        d_id = str(decision_id or '').strip()
        if not p_uid or not d_id:
            raise TicketVerificationError('invalid_ticket_fields')
        sig = hmac.new(self._secret, _canonical_ticket_msg(p_uid, d_id, lane, self.gate_id), hashlib.sha256).hexdigest()
        return AdmissionTicket(proposal_uid=p_uid, decision_id=d_id, lane=lane, issued_by=self.gate_id, signature=sig)


def _json_canon(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def _new_exp_id() -> str:
    alphabet = '0123456789abcdefghjkmnpqrstvwxyz'
    ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    chars: list[str] = []
    for _ in range(10):
        chars.append(alphabet[ms % 32])
        ms //= 32
    chars.reverse()
    rand = ''.join(secrets.choice(alphabet) for _ in range(16))
    return 'exp-' + ''.join(chars) + rand


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    return str(val)


def _vec_literal(embedding: list[float] | None) -> str | None:
    if embedding is None:
        return None
    return '[' + ','.join(f'{float(x):.8g}' for x in embedding) + ']'


def _projection_update(projection, clear, legacy, now):
    if projection is None and not clear:
        return '', ()
    sql = (', embedding = %s::vector, retrieval_embedding = %s::vector, '
           'retrieval_embedding_contract = %s, retrieval_embedding_content_sha256 = %s, '
           'retrieval_embedding_updated_at = %s')
    values = (legacy, _vec_literal(projection.retrieval_embedding) if projection else None,
              projection.contract_id if projection else None, projection.content_sha256 if projection else None,
              now if projection else None)
    return sql, values


def _row_to_note(row: tuple[Any, ...]) -> dict[str, Any]:
    cols = [c.strip() for c in _SELECT_COLS.split(',')]
    data = dict(zip(cols, row))
    for k in ('last_used_at', 'valid_from', 'valid_until', 'deleted_at', 'created_at', 'updated_at', 'retrieval_embedding_updated_at'):
        data[k] = _iso(data[k])
    return data
