"""Receipt validation and durable retry of confirmed MCP transport writes."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import os
import threading
import uuid

from .pg_experience_store import open_experience_conn

HOOK_SURFACES = ("session-start", "prompt-submit", "instant-trigger", "context-trigger")
ACK_SPEC = {
    "name": "experience_delivery_confirm",
    "description": "Client receipt for complete experience entries emitted by a hook. Replays are idempotent.",
    "annotations": {"readOnlyHint": False},
    "inputSchema": {"type": "object", "additionalProperties": False,
                    "required": ["session_id", "surface", "delivery_ids", "emitted_at"],
                    "properties": {"session_id": {"type": "string", "minLength": 1, "maxLength": 128},
                        "surface": {"enum": list(HOOK_SURFACES)}, "emitted_at": {"type": "string", "format": "date-time"},
                        "delivery_ids": {"type": "array", "minItems": 1, "maxItems": 5, "uniqueItems": True,
                                         "items": {"type": "string", "format": "uuid"}}}},
}


LIST_SPEC = {
    "name": "experience_delivery_list",
    "description": "List confirmed experience deliveries and evidence-based usage results for your own chat.",
    "annotations": {"readOnlyHint": True},
    "inputSchema": {"type": "object", "additionalProperties": False, "required": ["session_id"],
                    "properties": {"session_id": {"type": "string", "minLength": 1, "maxLength": 128},
                                   "before_id": {"type": "integer", "minimum": 1}}},
}


def list_deliveries(conn, recipient, args):
    session = args.get("session_id")
    before = args.get("before_id", 2**63-1)
    if (set(args) - {"session_id", "before_id"} or not isinstance(session, str)
            or not session.strip() or len(session) > 128 or type(before) is not int or not 1 <= before < 2**63):
        raise ValueError("invalid_delivery_query")
    cursor = conn.execute(
        """SELECT id,item_uid,owner_id,session_id,channel,rank,score,match_types,project,
                  delivered_at::text,delivery_evidence,delivery_id::text,
                  COALESCE(usage_result,'{"adoption":"unknown","outcome":"unknown","reason":"awaiting_analysis","evidence":[],"llm_calls":0}'::jsonb)
                    || jsonb_build_object('check_status',outcome_check_status) AS usage_result
           FROM retrieval_impressions WHERE recipient_id=%s AND session_id=%s AND delivery_state='delivered'
           AND id<%s ORDER BY id DESC LIMIT 51""", (recipient,session,before))
    rows = cursor.fetchall()
    return {"deliveries": [dict(zip((d.name for d in cursor.description), r)) for r in rows[:50]],
            "next_before_id": rows[49][0] if len(rows)>50 else None}


def confirm(conn, recipient, args, *, transport=False):
    if set(args) != {"session_id", "surface", "delivery_ids", "emitted_at"}:
        raise ValueError("invalid_delivery_receipt")
    session, channel, ids = args["session_id"], args["surface"], args["delivery_ids"]
    if (not isinstance(session, str) or not session.strip() or len(session) > 128
            or channel not in (("mcp", "mcp_expand") if transport else HOOK_SURFACES)
            or not isinstance(ids, list) or not 1 <= len(ids) <= 5
            or not all(isinstance(i, str) and str(uuid.UUID(i)) == i for i in ids)
            or len(set(ids)) != len(ids) or not isinstance(args["emitted_at"], str)):
        raise ValueError("invalid_delivery_receipt")
    stamp = datetime.fromisoformat(args["emitted_at"].replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("invalid_delivery_time")
    with conn.transaction():
        rows = conn.execute(
            """SELECT delivery_id FROM retrieval_impressions WHERE recipient_id=%s AND session_id=%s
               AND channel=%s AND delivery_id=ANY(%s::uuid[]) ORDER BY delivery_id FOR UPDATE""",
            (recipient, session, channel, ids),
        ).fetchall()
        if len(rows) != len(ids):
            raise ValueError("invalid_delivery_receipt")
        conn.execute(
            """UPDATE retrieval_impressions SET delivery_state='delivered',
               delivered_at=GREATEST(created_at,LEAST(clock_timestamp(),%s)), delivery_evidence=%s
               WHERE delivery_id=ANY(%s::uuid[]) AND (delivery_state='offered'
                  OR (delivery_state='delivered' AND delivery_evidence='agent_feedback_confirmed'))""",
            (stamp, "mcp_response_sent" if transport else "hook_output_written", ids),
        )
    return {"confirmed": len(ids)}


class TransportReceipts:
    """Prepare before publishing, release after socket/stdio write, retry in background."""
    def __init__(self, directory, settings):
        self.root = Path(directory)
        self.settings = settings
        self.wake = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        if self.root.exists() and any(self.root.glob("*.ready")):
            self.start()

    def start(self):
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, name="mcp-delivery-receipts", daemon=True)
                self.thread.start()

    def prepare(self, recipient, session, items, *, surface="mcp"):
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        path = self.root / (uuid.uuid4().hex + ".pending")
        args = dict(session_id=session, surface=surface, delivery_ids=[r["delivery_id"] for r in items],
                    emitted_at=datetime.now(timezone.utc).isoformat())
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            json.dump([recipient, args], f)
            f.flush()
            os.fsync(f.fileno())
        return path

    def sent(self, path):
        try:
            os.utime(path, None)
            path.rename(path.with_suffix(".ready"))
            self.start()
            self.wake.set()
        except (OSError, RuntimeError):
            # The response has already been emitted. Never reply twice.
            logging.getLogger(__name__).exception("MCP delivery receipt promotion pending")

    def drain(self):
        for path in sorted(self.root.glob("*.ready")):
            try:
                recipient, args = json.loads(path.read_text())
                args["emitted_at"] = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
                with open_experience_conn(self.settings(), role="coordinator") as conn:
                    confirm(conn, recipient, args, transport=True)
                path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
            except ValueError:
                logging.getLogger(__name__).warning("Invalid MCP delivery receipt %s", path.name)
                continue
            except Exception:
                logging.getLogger(__name__).warning("MCP delivery receipt awaiting retry")
                return

    def _run(self):
        while True:
            self.wake.wait(15)
            self.wake.clear()
            self.drain()
