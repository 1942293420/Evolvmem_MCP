"""Deterministic KeyMoment detector and context window compressor (§3.4)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from evolvmem.experience_v2.llm_meter import estimate_tokens
from evolvmem.experience_v2.pipeline.events import ParsedSessionEvents, strip_code_blocks

_ROUTINE_CMD_RE = re.compile(
    r"(?:^\s*(?:git\s+(?:status|diff|log|branch)|ls\b|pwd\b|echo\b|Get-ChildItem\b|Select-String\b|dir\b)|"
    r"tab\.getScreenshot|cua\.getState|tools\.clock__|tools\.write_stdin|manage_task\b)",
    re.IGNORECASE,
)

# Client/shell boilerplate lines that drown real tracebacks when tool results are clipped.
_HARNESS_BOILERPLATE_LINE_RE = re.compile(
    r"(?:InitializeDefaultDrives\s+operation\s+on\s+the\s+FileSystem\s+provider\s+failed|"
    r"The\s+tool's\s+output\s+was\s+truncated\s+due\s+to\s+being\s+too\s+long|"
    r"You\s+can\s+find\s+the\s+full\s+output\s+in\s+a\s+file\s+at\s+file:///|"
    r"Here\s+is\s+a\s+preview\s+with\s+the\s+middle\s+of\s+the\s+output\s+truncated|"
    r"Tool\s+is\s+running\s+as\s+a\s+background\s+task\s+with\s+task\s+id|"
    r"\.system_generated[/\\]steps[/\\]\d+[/\\]output\.txt)",
    re.IGNORECASE,
)

# Tool-invocation typos and client-harness noise that are NOT engineering pitfalls when no code edit fixed them.
_PURE_HARNESS_NOISE_RE = re.compile(
    r"(?:InitializeDefaultDrives\s+operation\s+on\s+the\s+FileSystem\s+provider\s+failed|"
    r"invalid\s+line\s+range|StartLine\s*>\s*EndLine|"
    r"task\s+is\s+not\s+running\s*\(status:\s*DONE\)|"
    r"exec\s+cell\s+\d+\s+not\s+found|"
    r"Tool\s+is\s+running\s+as\s+a\s+background\s+task|"
    r"approval\s+request\s+failed|pre-tool\s+hook)",
    re.IGNORECASE,
)

_TYPO_FUMBLE_OUTPUT_RE = re.compile(
    r"(?:ParameterBindingException|ParserError|Unexpected\s+token|"
    r"fatal:\s*not\s+a\s+git\s+repository|Cannot\s+find\s+path|"
    r"file\s+does\s+not\s+exist|No\s+such\s+file\s+or\s+directory)",
    re.IGNORECASE,
)

MOMENT_KINDS: tuple[str, ...] = (
    "fail_to_success",
    "user_correction",
    "abandoned_approach",
    "high_cost_segment",
    "external_surprise",
    "preference_expression",
)


@dataclass(frozen=True, slots=True)
class KeyMoment:
    moment_id: str
    session_id: str
    kind: str
    title: str
    event_range: tuple[int, int]
    snippet_text: str
    snippet_tokens: int
    evidence_pointers: tuple[dict[str, Any], ...]
    score: float
    llm_calls_used: int = 0


def _clip_line(text: str, limit: int = 260) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def _strip_harness_boilerplate(text: str) -> str:
    kept = [ln for ln in str(text or "").splitlines() if not _HARNESS_BOILERPLATE_LINE_RE.search(ln)]
    return "\n".join(kept).strip()


def _clip_tool_result(text: str, limit: int = 640) -> str:
    """Strip client boilerplate and preserve head + tail so tracebacks at the end are never lost."""
    cleaned = _strip_harness_boilerplate(text)
    single = " ".join(cleaned.split())
    if not single:
        single = " ".join(str(text or "").split())
    if len(single) <= limit:
        return single
    head_len = min(200, limit // 3)
    tail_len = max(120, limit - head_len - 13)
    return f"{single[:head_len]} ...[tail]... {single[-tail_len:]}"


def _is_harness_fumble_outcome(outcome: Any, *, has_code_edit: bool = False) -> bool:
    """Return True if a tool error is pure client-harness boilerplate or an unedited CLI syntax/path typo."""
    raw = str(getattr(outcome, "output_excerpt", "") or "")
    sig = str(getattr(outcome, "error_signature", "") or "")
    cmd = str(getattr(outcome, "command_or_target", "") or "")
    blob = f"{sig}\n{raw}"
    # If boilerplate stripping removes everything meaningful, it was pure provider/harness noise.
    if _PURE_HARNESS_NOISE_RE.search(blob):
        stripped = _strip_harness_boilerplate(raw)
        if not stripped or not any(ch.isalnum() for ch in stripped):
            return True
        if re.search(r"invalid\s+line\s+range|task\s+is\s+not\s+running|exec\s+cell\s+\d+\s+not\s+found|approval\s+request\s+failed|pre-tool\s+hook", blob, re.IGNORECASE):
            return True
    if not has_code_edit and _TYPO_FUMBLE_OUTPUT_RE.search(blob):
        # Routine directory/git/read typo without any file edit is a classic agent tool_fumble.
        if _ROUTINE_CMD_RE.search(cmd) or re.search(r"\b(?:read_file|write_file|edit_file|git\s+status|Select-String|Get-ChildItem)\b", cmd, re.IGNORECASE):
            return True
        if re.search(r"ParameterBindingException|ParserError|Unexpected\s+token|fatal:\s*not\s+a\s+git\s+repository", blob, re.IGNORECASE):
            return True
    return False


def _build_window_snippet(
    parsed: ParsedSessionEvents,
    start_idx: int,
    end_idx: int,
    max_snippet_tokens: int,
    user_statement: str = "",
) -> str:
    lines: list[str] = [f"session={parsed.session_id} adapter={parsed.adapter} project={parsed.project}"]
    lo = max(0, start_idx - 2)
    hi = end_idx + 2
    for ev in parsed.events:
        idx = int(ev.get("index", 0))
        if idx < lo or idx > hi or (user_statement and idx != end_idx):
            continue
        k = ev.get("kind")
        if k == "message":
            txt = strip_code_blocks(str(ev.get("text") or "")) if ev.get("role") == "user" else str(ev.get("text") or "")
            lines.append(f"[{idx}] {ev.get('role')}: {_clip_line(user_statement or txt, 280)}")
        elif k == "tool_call":
            target = ev.get("command") or ev.get("path") or ev.get("tool")
            lines.append(f"[{idx}] call {ev.get('tool')}: {_clip_line(str(target), 180)}")
        elif k == "tool_result":
            rc = ev.get("exit_code")
            lines.append(f"[{idx}] result exit={rc}: {_clip_tool_result(str(ev.get('text') or ''), 640)}")

    text = "\n".join(lines)
    while estimate_tokens(text) > max_snippet_tokens and len(lines) > 2:
        lines.pop(1)
        text = "\n".join(lines)
    if estimate_tokens(text) > max_snippet_tokens:
        # Hard byte-safe char trim strictly respecting max_snippet_tokens.
        char_cap = max(200, max_snippet_tokens * 2)
        text = text[:char_cap]
        while estimate_tokens(text) > max_snippet_tokens and len(text) > 64:
            text = text[: int(len(text) * 0.8)]
    return text


def _make_moment(
    parsed: ParsedSessionEvents,
    kind: str,
    title: str,
    start_idx: int,
    end_idx: int,
    score: float,
    max_snippet_tokens: int,
    user_statement: str = "",
) -> KeyMoment:
    snippet = _build_window_snippet(parsed, start_idx, end_idx, max_snippet_tokens, user_statement)
    toks = estimate_tokens(snippet)
    mid = hashlib.sha256(f"{parsed.session_id}:{kind}:{start_idx}:{end_idx}".encode("utf-8")).hexdigest()[:16]
    base_hash = parsed.evidence_pointers[0]["content_hash"] if parsed.evidence_pointers else "sha256:none"
    ptrs = (
        {
            "session_id": parsed.session_id,
            "source_ref": parsed.source_ref,
            "event_range": [start_idx, end_idx],
            "content_hash": base_hash,
        },
    )
    if user_statement and parsed.evidence_pointers and "native_row_offset" in parsed.evidence_pointers[0]:
        ptrs[0]["native_anchor_position"] = end_idx + parsed.evidence_pointers[0]["native_row_offset"]
    return KeyMoment(
        moment_id=f"km_{mid}",
        session_id=parsed.session_id,
        kind=kind,
        title=title[:120],
        event_range=(start_idx, end_idx),
        snippet_text=snippet,
        snippet_tokens=toks,
        evidence_pointers=ptrs,
        score=score,
        llm_calls_used=0,
    )


def detect_key_moments(parsed: ParsedSessionEvents, max_snippet_tokens: int = 3000) -> tuple[KeyMoment, ...]:
    """Identify high-value session moments and compress snippets under max_snippet_tokens."""
    moments: list[KeyMoment] = []
    seen_ranges: set[tuple[str, int, int]] = set()

    def add(kind: str, title: str, lo: int, hi: int, score: float, user_statement: str = "") -> None:
        key = (kind, lo, hi)
        if key in seen_ranges:
            return
        seen_ranges.add(key)
        moments.append(_make_moment(parsed, kind, title, lo, hi, score, max_snippet_tokens, user_statement))

    outcomes = parsed.tool_outcomes
    has_f2s = False
    for idx_e, err in enumerate(outcomes):
        if not err.is_error:
            continue
        ok = next((o for o in outcomes[idx_e + 1 :] if not o.is_error and o.exit_code == 0), None)
        if ok is None:
            continue
        near = (ok.event_index - err.event_index) <= 15
        edited = any(err.event_index < fe.event_index < ok.event_index for fe in parsed.file_edits)
        if _is_harness_fumble_outcome(err, has_code_edit=edited):
            continue
        if near or edited:
            add(
                "fail_to_success",
                f"Recovered from {err.error_signature or err.command_or_target}",
                err.event_index,
                ok.event_index,
                0.9,
            )
            has_f2s = True
            break

    has_abandon = False
    for rb in parsed.rollbacks:
        idxs = [int(e.get("index", 0)) for e in parsed.events]
        lo, hi = (min(idxs), max(idxs)) if idxs else (0, 0)
        add("abandoned_approach", f"Abandon/rollback: {_clip_line(rb, 60)}", lo, hi, 0.85)
        has_abandon = True
        break
    if not has_abandon:
        for u in parsed.user_intents:
            if u.kind == "abandon":
                add("abandoned_approach", f"User abandoned approach: {_clip_line(u.excerpt, 60)}", u.event_index, u.event_index, 0.85, u.excerpt)
                has_abandon = True
                break

    for u in parsed.user_intents:
        if u.kind == "correction":
            add("user_correction", f"User correction: {_clip_line(u.excerpt, 60)}", u.event_index, u.event_index, 0.9, u.excerpt)
        elif u.kind == "preference":
            add("preference_expression", f"User preference: {_clip_line(u.excerpt, 60)}", u.event_index, u.event_index, 0.85, u.excerpt)

    eligible_retries = [
        r for r in parsed.retries
        if r.count >= 3 and len(r.command_or_target.strip()) > 8 and not _ROUTINE_CMD_RE.search(r.command_or_target)
    ]
    if eligible_retries:
        top_r = max(eligible_retries, key=lambda r: r.count)
        lo, hi = min(top_r.event_indices), max(top_r.event_indices)
        add("high_cost_segment", f"Repeated command ({top_r.count}x): {_clip_line(top_r.command_or_target, 50)}", lo, hi, 0.8)

    if not has_f2s:
        for o in outcomes:
            if o.is_error and o.error_signature and not _is_harness_fumble_outcome(o, has_code_edit=False):
                add("external_surprise", f"External failure: {o.error_signature}", o.event_index, o.event_index, 0.78)
                break

    moments.sort(key=lambda m: (-m.score, m.event_range[0]))
    return tuple(moments[:3])
