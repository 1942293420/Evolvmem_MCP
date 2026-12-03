"""Deterministic zero-LLM event parser for Codex, DSH, Claude, and Kimi transcripts (搂3.3)."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from evolvmem import transcript_formats
from evolvmem.codex_transcript import workspace_details as codex_workspace_details
from evolvmem.conversation import clean_messages
from evolvmem.experience_v2.pipeline.history_reader import HistorySession
from evolvmem.lan_sharing import LanError

_CODE_FENCE_RE = re.compile(r"(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`)")
_EXIT_CODE_RE = re.compile(r"(?:(?:process|command)\s+exited\s+with\s+code\s+|exit[_\s]?code\s*[=:]?\s*)(\d+)", re.IGNORECASE)
_ERROR_SIG_RE = re.compile(
    r"((?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]{0,127}(?:Error|Exception)|ECONNREFUSED|EACCES|ENOENT|TS\d{4}|error\[[A-Z0-9]+\]|Operation not permitted)"
)
_ROLLBACK_CMD_RE = re.compile(r"\b(git\s+(?:checkout|restore|reset|revert)|roll\s*back)\b", re.IGNORECASE)

_INTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("preference", re.compile(r"(?:\b(?:always\s+(?:prefer|use|keep)|never\s+use|please\s+remember|prefer\s+\S+\s+over)\b|以后(?:都|一律|默认)|请记住|默认用|优先使用|我习惯)", re.IGNORECASE)),
    ("correction", re.compile(r"(?:\b(?:actually\s+use|instead\s+of|don'?t\s+(?:kill|use|do|retry)|wrong\b|not\s+that)\b|不对[，,。！\s]|不是这个|搞错了|弄错了|别这么|不要直接)", re.IGNORECASE)),
    ("abandon", re.compile(r"(?:\b(?:abandon|drop\s+the|discard|give\s+up|switch\s+to\s+podman|roll\s*back\s+to)\b|放弃(?:这个)?方案|换个方案|回滚掉)", re.IGNORECASE)),
    ("confirmation", re.compile(r"(?:\b(?:confirmed|that\s+worked|that\s+fixed|looks\s+good|go\s+ahead|yes,\s*proceed)\b|修好了|验证通过)", re.IGNORECASE)),
)


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    event_index: int
    tool_name: str
    command_or_target: str
    exit_code: int | None
    is_error: bool
    error_signature: str
    output_excerpt: str


@dataclass(frozen=True, slots=True)
class FileEditEvent:
    event_index: int
    path: str
    action: str


@dataclass(frozen=True, slots=True)
class RetrySequence:
    command_or_target: str
    count: int
    event_indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class UserIntentSignal:
    event_index: int
    kind: str
    excerpt: str


@dataclass(frozen=True, slots=True)
class ParsedSessionEvents:
    session_id: str
    adapter: str
    source_format: str
    project: str
    source_ref: str
    events: tuple[dict[str, Any], ...]
    tool_outcomes: tuple[ToolOutcome, ...]
    file_edits: tuple[FileEditEvent, ...]
    rollbacks: tuple[str, ...]
    retries: tuple[RetrySequence, ...]
    user_intents: tuple[UserIntentSignal, ...]
    evidence_pointers: tuple[dict[str, Any], ...]
    llm_calls_used: int = 0


def strip_code_blocks(text: str) -> str:
    """Remove fenced/inline code spans so quoted snippets never trigger user intents."""
    return _CODE_FENCE_RE.sub(" ", text)


def _user_input(text: str) -> str:
    """Keep an actual user turn, including text appended after a client wrapper."""
    text = text.strip()
    if (text.startswith("The following is the Codex agent history whose request action you are assessing.")
            and ">>> RETAINED USER INSTRUCTIONS" in text):
        return ""
    if text.startswith("Another language model started to solve this problem and produced a summary of its thinking process."):
        return ""
    if text.startswith("# AGENTS.md instructions") and "<INSTRUCTIONS>" not in text:
        return ""
    if "<" in text or "[BEGIN EVOLVMEM" in text or text.startswith("# AGENTS.md instructions"):
        messages = clean_messages([{"role": "user", "content": text}])
        return messages[0]["content"] if messages else ""
    return text


def classify_user_intent(text: str, event_index: int = 0) -> tuple[UserIntentSignal, ...]:
    cleaned = strip_code_blocks(text).strip()
    if not cleaned:
        return ()
    found: list[UserIntentSignal] = []
    for kind, pattern in _INTENT_PATTERNS:
        match = pattern.search(cleaned)
        if not match:
            continue
        if kind == "correction" and cleaned.strip(" \t\r\n,.?!，。？！").casefold() in {
            "wrong", "that's wrong", "not that", "不对", "搞错了", "弄错了", "不是这个",
        }:
            continue
        # Long user messages may contain their actual correction far beyond the
        # first 200 characters. Preserve the matched statement in the model input.
        start = max(0, match.start() - 60) if match.end() > 160 else 0
        found.append(UserIntentSignal(event_index=event_index, kind=kind, excerpt=cleaned[start:start + 280]))
    return tuple(found)


def _extract_error_signature(text: str) -> str:
    match = _ERROR_SIG_RE.search(text)
    return match.group(1) if match else ""


def _extract_exit_code(text: str) -> int | None:
    ls = text.lstrip()
    if ls.startswith("Script completed"):
        return 0
    if ls.startswith("Script failed"):
        return 1
    match = _EXIT_CODE_RE.search(text)
    if match:
        return int(match.group(1))
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and isinstance(obj.get("exit_code"), int):
            return obj["exit_code"]
    except (ValueError, TypeError):
        pass
    return None


def _parse_json_lines(raw: bytes) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _json_arg_dict(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            obj = json.loads(raw_args)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            return {"raw": raw_args}
    return {}


def _extract_from_codex(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Only the leading session's own metadata identifies it; later records
    # can contain lineage from a normal user fork.
    header = next((r for r in rows if r.get("type") == "session_meta"), None)
    worker = bool(header and codex_workspace_details([header])["subagent"])
    if worker:
        source = header["payload"].get("source")
        subagent = source.get("subagent") if isinstance(source, dict) else None
        if isinstance(subagent, dict) and subagent.get("other") == "guardian":
            return []
    norm: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        rtype = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        kind = payload.get("type")
        if rtype == "response_item":
            if kind == "message" and payload.get("role") in ("user", "assistant"):
                parts = payload.get("content", [])
                text = parts if isinstance(parts, str) else "\n".join(
                    p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)
                )
                norm.append({"index": idx, "kind": "message", "role": payload["role"], "text": text})
            elif kind in ("function_call", "custom_tool_call"):
                raw_args = payload.get("arguments") if payload.get("arguments") is not None else payload.get("input")
                args = _json_arg_dict(raw_args)
                cmd = str(args.get("cmd") or args.get("command") or args.get("code") or args.get("raw") or "")[:400]
                norm.append({
                    "index": idx, "kind": "tool_call", "call_id": str(payload.get("call_id") or ""),
                    "tool": str(payload.get("name") or ""), "command": cmd,
                    "path": str(args.get("path") or ""), "action": str(args.get("action") or ""),
                })
            elif kind in ("function_call_output", "custom_tool_call_output"):
                out = payload.get("output", "")
                if isinstance(out, list):
                    text = "".join(p.get("text", "") for p in out if isinstance(p, dict) and isinstance(p.get("text"), str))
                else:
                    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
                norm.append({
                    "index": idx, "kind": "tool_result", "call_id": str(payload.get("call_id") or ""),
                    "exit_code": _extract_exit_code(text), "text": text,
                })
        elif rtype == "event_msg" and kind in ("user_message", "agent_message"):
            norm.append({
                "index": idx, "kind": "message",
                "role": "user" if kind == "user_message" else "assistant",
                "text": str(payload.get("message") or ""),
            })
    if worker:
        # A delegated prompt is not first-hand human feedback. Keep the worker's
        # tool calls/results, which independently support operational experience.
        return [ev for ev in norm if ev.get("role") != "user"]
    return norm


def _extract_from_dsh(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for idx, row in enumerate(rows[1:] if rows and rows[0].get("type") == "session" else rows):
        rtype = row.get("type", "")
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        if rtype in ("user/message", "assistant/message"):
            source = data.get("source")
            if rtype == "user/message" and isinstance(source, dict) and source.get("kind") not in (None, "user"):
                continue
            msg = data if rtype == "user/message" else data.get("message", {})
            parts = msg.get("content", []) if isinstance(msg, dict) else []
            text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str))
            norm.append({"index": idx, "kind": "message", "role": "user" if rtype == "user/message" else "assistant", "text": text})
        elif rtype == "tool/call":
            inp = _json_arg_dict(data.get("input"))
            norm.append({
                "index": idx, "kind": "tool_call", "call_id": str(data.get("callId") or ""),
                "tool": str(data.get("name") or ""), "command": str(inp.get("command") or inp.get("cmd") or ""),
                "path": str(inp.get("path") or ""), "action": str(inp.get("action") or ""),
            })
        elif rtype == "tool/result":
            msg = data.get("message") if isinstance(data.get("message"), dict) else {}
            parts = msg.get("content", []) if isinstance(msg, dict) else []
            text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str))
            rc = msg.get("exitCode") if isinstance(msg.get("exitCode"), int) else _extract_exit_code(text)
            norm.append({"index": idx, "kind": "tool_result", "call_id": str(msg.get("callId") or ""), "exit_code": rc, "text": text})
    return norm


def _extract_from_claude(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        role = str(msg.get("role") or row.get("type") or "")
        content = msg.get("content")
        if isinstance(content, str):
            norm.append({"index": idx, "kind": "message", "role": role, "text": content})
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    norm.append({"index": idx, "kind": "message", "role": role, "text": str(part.get("text") or "")})
                elif ptype == "tool_use":
                    inp = _json_arg_dict(part.get("input"))
                    tname = str(part.get("name") or "")
                    action = "edit" if tname == "Edit" else ("create" if tname == "Write" else "")
                    norm.append({
                        "index": idx, "kind": "tool_call", "call_id": str(part.get("id") or ""),
                        "tool": tname, "command": str(inp.get("command") or ""),
                        "path": str(inp.get("file_path") or inp.get("path") or ""), "action": action,
                    })
                elif ptype == "tool_result":
                    text = part.get("content", "")
                    text_s = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
                    rc = _extract_exit_code(text_s)
                    if rc is None and part.get("is_error"):
                        rc = 1
                    norm.append({
                        "index": idx, "kind": "tool_result", "call_id": str(part.get("tool_use_id") or ""),
                        "exit_code": rc, "text": text_s,
                    })
    return norm


def _extract_from_kimi(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        rtype = str(row.get("type") or "")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if rtype == "turn.prompt":
            norm.append({"index": idx, "kind": "message", "role": "user", "text": str(payload.get("text") or "")})
        elif rtype == "context.append_loop_event":
            kind = str(payload.get("kind") or "")
            if kind == "tool_call":
                args = _json_arg_dict(payload.get("args"))
                norm.append({
                    "index": idx, "kind": "tool_call", "call_id": str(payload.get("call_id") or ""),
                    "tool": str(payload.get("name") or ""), "command": str(args.get("command") or ""),
                    "path": str(args.get("path") or ""), "action": str(args.get("action") or ""),
                })
            elif kind == "tool_result":
                text = str(payload.get("output") or "")
                rc = payload.get("exit_code") if isinstance(payload.get("exit_code"), int) else _extract_exit_code(text)
                norm.append({"index": idx, "kind": "tool_result", "call_id": str(payload.get("call_id") or ""), "exit_code": rc, "text": text})
            elif kind in ("assistant_message", "user_message"):
                norm.append({
                    "index": idx, "kind": "message",
                    "role": "user" if kind == "user_message" else "assistant",
                    "text": str(payload.get("content") or ""),
                })
    return norm


def _unquote_agy_arg(val: Any) -> str:
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                decoded = json.loads(s)
                if isinstance(decoded, str):
                    return decoded
            except ValueError:
                pass
        return val
    return str(val or "")


def _extract_from_antigravity(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from evolvmem.antigravity_transcript import HEADER_TYPE, clean_user_request, workspace_details as agy_details
    header = next((r for r in rows if isinstance(r, dict) and r.get("type") == HEADER_TYPE), None)
    worker = bool(header and agy_details([header])["subagent"])
    norm: list[dict[str, Any]] = []
    last_call_id = ""
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        rtype = str(row.get("type") or "")
        if rtype == HEADER_TYPE:
            continue
        if rtype == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
            text = clean_user_request(row.get("content"))
            if text and not worker:
                norm.append({"index": idx, "kind": "message", "role": "user", "text": text})
        elif rtype == "PLANNER_RESPONSE":
            content = row.get("content")
            if isinstance(content, str) and content.strip():
                norm.append({"index": idx, "kind": "message", "role": "assistant", "text": content.strip()})
            tool_calls = row.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc_idx, tc in enumerate(tool_calls):
                    if not isinstance(tc, dict):
                        continue
                    tname = str(tc.get("name") or "")
                    args = tc.get("args") if isinstance(tc.get("args"), dict) else _json_arg_dict(tc.get("args"))
                    cid = f"agy-{idx}-{tc_idx}"
                    last_call_id = cid
                    cmd = _unquote_agy_arg(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")[:400]
                    path = _unquote_agy_arg(args.get("Path") or args.get("path") or args.get("file_path") or "")
                    action = "create" if tname == "write_file" else ("edit" if tname == "edit_file" else "")
                    norm.append({
                        "index": idx, "kind": "tool_call", "call_id": cid,
                        "tool": tname, "command": cmd, "path": path, "action": action,
                    })
        elif rtype == "GENERIC":
            text = str(row.get("content") or "")
            err = str(row.get("error") or "")
            combined = f"{text}\n{err}".strip() if err else text
            rc = _extract_exit_code(combined)
            if rc is None and err:
                rc = 1
            if combined:
                norm.append({
                    "index": idx, "kind": "tool_result", "call_id": last_call_id,
                    "exit_code": rc, "text": combined,
                })
            last_call_id = ""
    return norm


def _normalize_events(session: HistorySession) -> list[dict[str, Any]]:
    s = session.summary
    if session.native_records:
        # PgHistoryReader already decoded the native rows for evidence. A second
        # decode retains two complete JSON trees for the same archive.
        extract = {'codex': _extract_from_codex, 'dsh': _extract_from_dsh,
                   'claude': _extract_from_claude, 'kimi': _extract_from_kimi,
                   'antigravity': _extract_from_antigravity}.get(s.adapter)
        if extract is not None:
            return extract([r.raw_event for r in session.records if isinstance(r.raw_event,dict)])
    if session.raw_bytes:
        fmt = s.source_format
        if fmt in transcript_formats.SOURCE_FORMATS:
            try:
                rows, _ = transcript_formats.parse_transcript(session.raw_bytes, s.logical_session_id or s.session_id, format=fmt)
                if fmt == transcript_formats.DSH_FORMAT:
                    return _extract_from_dsh(rows)
                if fmt == transcript_formats.ANTIGRAVITY_FORMAT:
                    return _extract_from_antigravity(rows)
                return _extract_from_codex(rows)
            except LanError:
                pass
        rows = _parse_json_lines(session.raw_bytes)
        if s.adapter == "claude" or fmt.startswith("claude"):
            return _extract_from_claude(rows)
        if s.adapter == "kimi" or fmt.startswith("kimi"):
            return _extract_from_kimi(rows)
        if fmt == transcript_formats.ANTIGRAVITY_FORMAT or s.adapter == "antigravity":
            return _extract_from_antigravity(rows)
        if fmt == transcript_formats.DSH_FORMAT or s.adapter == "dsh":
            return _extract_from_dsh(rows)
        return _extract_from_codex(rows)

    norm: list[dict[str, Any]] = []
    for rec in session.records:
        if rec.role == "tool":
            norm.append({
                "index": rec.event_index, "kind": "tool_result", "call_id": "",
                "exit_code": _extract_exit_code(rec.content), "text": rec.content,
            })
        else:
            norm.append({"index": rec.event_index, "kind": "message", "role": rec.role, "text": rec.content})
    return norm


def parse_session_events(session: HistorySession) -> ParsedSessionEvents:
    """Deterministically parse multi-client HistorySession into typed events with 0 LLM calls."""
    norm = []
    for ev in _normalize_events(session):
        if ev.get("kind") == "message" and ev.get("role") == "user":
            content = _user_input(str(ev.get("text") or ""))
            if not content:
                continue
            ev = dict(ev, text=content)
        norm.append(ev)
    calls_by_id: dict[str, dict[str, Any]] = {}
    outcomes: list[ToolOutcome] = []
    edits: list[FileEditEvent] = []
    rollbacks: list[str] = []
    cmd_hits: dict[str, list[int]] = {}
    intents: list[UserIntentSignal] = []
    seen_user_texts: set[str] = set()

    for ev in norm:
        idx = int(ev.get("index", 0))
        kind = ev.get("kind")
        if kind == "tool_call":
            cid = str(ev.get("call_id") or f"idx_{idx}")
            calls_by_id[cid] = ev
            cmd = str(ev.get("command") or "").strip()
            path = str(ev.get("path") or "").strip()
            action = str(ev.get("action") or "").strip().lower()
            if cmd:
                cmd_hits.setdefault(cmd, []).append(idx)
                if _ROLLBACK_CMD_RE.search(cmd):
                    rollbacks.append(cmd)
                if cmd.startswith("rm ") and path == "":
                    edits.append(FileEditEvent(event_index=idx, path=cmd.split()[-1], action="delete"))
            if path and action in ("create", "edit", "delete", "rollback"):
                edits.append(FileEditEvent(event_index=idx, path=path, action=action))
                if action == "rollback":
                    rollbacks.append(path)
        elif kind == "tool_result":
            cid = str(ev.get("call_id") or "")
            call = calls_by_id.get(cid, {})
            text = str(ev.get("text") or "")
            rc = ev.get("exit_code")
            sig = _extract_error_signature(text)
            if rc is not None:
                is_err = rc != 0
            else:
                is_err = ("Traceback (most recent call last)" in text) or (bool(sig) and not text.lstrip().startswith("Wall time:"))
            outcomes.append(
                ToolOutcome(
                    event_index=idx,
                    tool_name=str(call.get("tool") or "tool"),
                    command_or_target=str(call.get("command") or call.get("path") or ""),
                    exit_code=rc,
                    is_error=is_err,
                    error_signature=sig,
                    output_excerpt=text[:240],
                )
            )
        elif kind == "message" and ev.get("role") == "user":
            raw_u = str(ev.get("text") or "").strip()
            if raw_u in seen_user_texts:
                continue
            seen_user_texts.add(raw_u)
            sigs = classify_user_intent(raw_u, event_index=idx)
            intents.extend(sigs)
            for s in sigs:
                if s.kind == "abandon" and "roll" in s.excerpt.lower():
                    rollbacks.append(s.excerpt[:120])

    retries = tuple(
        RetrySequence(command_or_target=cmd, count=len(idxs), event_indices=tuple(idxs))
        for cmd, idxs in cmd_hits.items()
        if len(idxs) >= 2
    )
    digest = hashlib.sha256(
        session.raw_bytes if session.raw_bytes else "\n".join(r.content for r in session.records).encode("utf-8")
    ).hexdigest()
    max_idx = max((int(e.get("index", 0)) for e in norm), default=0)
    pointers = (
        {
            "session_id": session.summary.session_id,
            "source_ref": session.summary.source_ref,
            "event_range": [0, max_idx],
            "content_hash": f"sha256:{digest}",
        },
    )
    if session.native_records and session.records and session.summary.adapter in ("codex", "claude", "dsh", "kimi"):
        # Keep historical adapter indices (which also key incremental cursors).
        # A DSH session header is skipped; the other native readers count it.
        header = session.records[0].raw_event or {}
        pointers[0]["native_row_offset"] = int(session.summary.adapter == "dsh" and header.get("type") == "session")
    return ParsedSessionEvents(
        session_id=session.summary.session_id,
        adapter=session.summary.adapter,
        source_format=session.summary.source_format,
        project=session.summary.project,
        source_ref=session.summary.source_ref,
        events=tuple(norm),
        tool_outcomes=tuple(outcomes),
        file_edits=tuple(edits),
        rollbacks=tuple(dict.fromkeys(rollbacks)),
        retries=retries,
        user_intents=tuple(intents),
        evidence_pointers=pointers,
        llm_calls_used=0,
    )
