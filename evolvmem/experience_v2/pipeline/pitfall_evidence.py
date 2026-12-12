"""Bind a failure-anchored proposal to the same native tool call as the client hook."""
from collections import defaultdict
from functools import cached_property

from evolvmem.experience_v2.backfill.pitfall_observations import _NATIVE_ID, native_failures, native_session_rows
from evolvmem.experience_v2.embedding_client import note_content_sha256
from evolvmem.experience_v2.pitfall_trigger import has_bound_project, scope_specificity, without_signature
from evolvmem.pitfall_hook import error_signature, event_key
from evolvmem.experience_v2.native_commands import agy_key


def _result_calls(adapter, row):
    if adapter == "antigravity":
        return [agy_key(row)]
    if adapter == "claude":
        message = row.get("message") or {}
        parts = message.get("content") if isinstance(message,dict) else None
        if row.get("type") == "user" and isinstance(parts,list) and message.get("role") == "user":
            return [p.get("tool_use_id") for p in parts if isinstance(p,dict)
                    and p.get("type") == "tool_result" and p.get("is_error") is True]
    else:
        p = row.get("payload")
        if isinstance(p,dict):
            if row.get("type") == "response_item" and p.get("type") in ("function_call_output","custom_tool_call_output"):
                return [p.get("call_id")]
            if row.get("type") == "event_msg" and p.get("type") == "exec_command_end":
                return [p.get("call_id")]
            item = p.get("item")
            if (row.get("type") == "event_msg" and p.get("type") == "item_completed"
                    and isinstance(item,dict) and item.get("type") in ("CommandExecution", "McpToolCall")):
                return [item.get("id")]
    return []


def _platform(rows):
    platforms = set()
    aliases = {"linux":"linux", "windows":"windows", "win32":"windows","darwin":"darwin","macos":"darwin"}
    for row in rows:
        if row.get("type") == "session_meta":
            meta = row["payload"]
            for field in ("platform","os","platform_os"):
                raw = meta.get(field)
                if isinstance(raw,str) and raw.strip():
                    platforms.add(aliases.get(raw.strip().casefold()))
    return platforms.pop() if len(platforms) == 1 else None


def _tool_for_call(rows, adapter, call):
    if adapter == "antigravity":
        return "run_command"  # agy_result verified the single preceding native call.
    names = set()
    for row in rows:
        if adapter == "claude":
            message = row.get("message")
            parts = message.get("content") if isinstance(message, dict) else None
            if row.get("type") == "assistant" and isinstance(parts, list):
                names.update(part["name"].lower() for part in parts if isinstance(part, dict)
                             and part.get("type") == "tool_use" and part.get("id") == call
                             and isinstance(part.get("name"), str))
        else:
            payload = row.get("payload")
            if not isinstance(payload, dict):
                continue
            if (row.get("type") == "response_item" and payload.get("type") in ("function_call", "custom_tool_call")
                    and payload.get("call_id") == call and isinstance(payload.get("name"), str)):
                names.add(payload["name"].removeprefix("functions.").lower())
            item = payload.get("item")
            if (row.get("type") == "event_msg" and payload.get("type") == "item_completed"
                    and isinstance(item, dict) and item.get("type") == "McpToolCall" and item.get("id") == call):
                names.add("mcp")
    families = {"mcp" if name.startswith("mcp__") else name for name in names}
    return families.pop() if len(families) == 1 else None


class CandidateFailures:
    def __init__(self, session, owner):
        self.session = session
        self.owner = owner

    @cached_property
    def _archive(self):
        session = self.session
        summary = session.summary
        if (not session.native_records or not self.owner or summary.history_owner_id != self.owner
                or summary.library != "personal" or not summary.source_ref.startswith("archive:")
                or not has_bound_project(summary.project)):
            return None
        native = native_session_rows(session)
        if native is None:
            return None
        sid, rows = native
        # The detector counts decoded records from zero. History pointers are one-based.
        if len(rows) != len(session.records):
            return None
        failures = defaultdict(set)
        for call, _, output in native_failures(summary.adapter,rows):
            if isinstance(call,str) and _NATIVE_ID.fullmatch(call):
                failures[call].add(error_signature(output))
        return sid, rows, failures, _platform(rows)

    def bind(self, candidate, moment):
        scope = without_signature(candidate.get("scope"))
        evidence = candidate.get("evidence", [])
        if (candidate.get("kind") != "pitfall" or moment is None
                or moment.kind not in ("external_surprise","fail_to_success") or self._archive is None):
            return scope, evidence
        sid, rows, failures, platform = self._archive
        summary = self.session.summary
        start, end = moment.event_range
        if (moment.session_id != summary.session_id or not 0 <= start <= end < len(rows)
                or not any(p.get("source_ref") == summary.source_ref and p.get("session_id") == summary.session_id
                    and p.get("event_range") == [start,end] for p in moment.evidence_pointers)):
            return scope, evidence
        if summary.adapter == "claude":
            # The detector indexes a whole message. With parallel results its
            # moment can refer to success text printed next to an actual failure.
            message = rows[start].get("message")
            parts = message.get("content") if isinstance(message, dict) else None
            if not isinstance(parts, list) or sum(
                    isinstance(part, dict) and part.get("type") == "tool_result" for part in parts) != 1:
                return scope, evidence
        line = self.session.records[start].event_index
        if not any(original.get("library") == summary.library and original.get("source") == summary.source_ref
                   and original.get("line_no", original.get("event")) == line for original in evidence):
            return scope, evidence
        anchor = {c for c in _result_calls(summary.adapter,rows[start]) if isinstance(c,str) and c in failures}
        if len(anchor) != 1:
            return scope, evidence
        call = anchor.pop()
        signatures = {sig for i in range(start,end+1) for c in _result_calls(summary.adapter,rows[i])
                      if isinstance(c,str) for sig in failures.get(c,())}
        if len(signatures) != 1 or not (signature := signatures.pop()):
            return scope, evidence
        facts = {"client":summary.adapter}
        if platform:
            facts["os"] = platform
        nested = scope.get("constraints", {})
        if "tool" in scope or (isinstance(nested, dict) and "tool" in nested):
            facts["tool"] = _tool_for_call(rows, summary.adapter, call)
        project = summary.project.strip()
        if scope_specificity(scope,project,facts) is None:
            return scope, evidence
        scope.update(project=project, client=summary.adapter)
        if platform:
            scope["os"] = platform
        pointer = {"library":summary.library, "source":summary.source_ref, "event":line, "line_no":line,
                   "kind":"native_tool_failure", "session_id":sid, "event_key":event_key(summary.adapter,call),
                   "signature":signature, "applicability":dict(scope), "candidate_sha256":note_content_sha256(candidate)}
        scope["error_signature"] = signature
        retained = [pointer]
        for original in evidence:
            if (original.get("library") == summary.library and original.get("source") == summary.source_ref
                    and original.get("line_no", original.get("event")) == line):
                # Enrich the existing anchor, retaining any additional verified metadata.
                retained[0] = {**original, **retained[0]}
            elif original not in retained:
                retained.append(original)
        return scope, retained
