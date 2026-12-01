"""Public read contracts for the PostgreSQL history MCP tools."""
from __future__ import annotations

from datetime import datetime, timezone

from evolvmem.lan_sharing import LanError


def _spec(name, description, properties, required=()):
    return {"name": name, "description": description, "annotations": {"readOnlyHint": True},
            "inputSchema": {"type": "object", "additionalProperties": False,
                            "properties": properties, "required": list(required)}}


def _limit(maximum):
    return {"type": "integer", "minimum": 1, "maximum": maximum}


_TEXT = {"type": "string"}
_DATE = {"type": "string", "format": "date-time"}
SPECS = {
    "history_block": _spec("history_block",
        "Read indexed dialogue in chronological order. Set tail=true for the last page. "
        "Use next_offset to continue. Pin expected_revision to detect live archive changes.",
        {"block_id": {"type": "string", "minLength": 1}, "limit": _limit(200),
         "offset": {"type": "integer", "minimum": 0}, "tail": {"type": "boolean"},
         "expected_revision": _TEXT}, ["block_id"]),
    "history_search": _spec("history_search",
        "Search the authenticated library. Supply the canonical project to restrict results. "
        "order=latest lists conversations by last recorded activity, also with empty query. "
        "since (inclusive) and until (exclusive) filter that same activity timestamp.",
        {"project": _TEXT, "query": _TEXT, "limit": _limit(100),
         "order": {"type": "string", "enum": ["relevance", "latest"]}, "since": _DATE, "until": _DATE}),
    "context_project_recall": _spec("context_project_recall",
        "Resolve mentioned project names and aliases in a prompt in the authenticated library.",
        {"query": _TEXT, "max_chars": {"type": "integer", "minimum": 200, "maximum": 8000}}, ["query"]),
}


def validate(name, args):
    spec = SPECS[name]["inputSchema"]
    fields = spec["properties"]
    if set(args) - fields.keys() or not set(spec["required"]) <= args.keys():
        raise LanError("invalid_arguments")
    for key, value in args.items():
        rule = fields[key]
        if type(value) is not {"string": str, "integer": int, "boolean": bool}[rule["type"]]:
            raise LanError("invalid_arguments")
        if "minimum" in rule and (value < rule["minimum"] or value > rule.get("maximum", 2**63 - 1)):
            raise LanError("invalid_arguments")
        if "enum" in rule and value not in rule["enum"]:
            raise LanError("invalid_arguments")
    if name == "history_block" and (not args["block_id"].strip() or args.get("tail") and "offset" in args):
        raise LanError("invalid_arguments")


def search(reader, args):
    bounds = {}
    for key in ("since", "until"):
        if key in args:
            dt = datetime.fromisoformat(args[key].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise LanError("invalid_arguments")
            bounds[key] = dt.astimezone(timezone.utc)
    if len(bounds) == 2 and bounds["since"] >= bounds["until"]:
        raise LanError("invalid_arguments")
    return reader.hybrid_search(args.get("query", ""), project=args.get("project") or None,
                                limit=args.get("limit", 10), order=args.get("order", "relevance"), **bounds)
