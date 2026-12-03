from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path

import pytest

from evolvmem import antigravity_transcript as agy
from evolvmem import transcript_formats
from evolvmem.codex_transcript import payload_is_subagent
from evolvmem.experience_v2.control.agent_identity import normalize_client_slug
from evolvmem.experience_v2.outcome_llm_review import extract_native_turn_excerpt
from evolvmem.experience_v2.outcome_rules import Exposure, attribute, command_key
from evolvmem.experience_v2.pipeline.events import parse_session_events
from evolvmem.experience_v2.pipeline.history_reader import HistorySession, HistorySessionSummary
from evolvmem.history_pg import capture_v3
from evolvmem.history_pg.archive_v3 import VersionStore
from evolvmem.history_pg.continuity_backfill_pg import _source_summary
from evolvmem.history_pg.live_history_sync import _extract_timed_messages
from evolvmem.lan_sharing import LanError


def _sample_lines(sid: str = "conv-123", *, cwd: str = r"D:\Antigravity\Evolvmem", parent: str = "", depth: int = 0) -> list[dict]:
    return [
        {
            "type": "antigravity_session",
            "version": 1,
            "id": sid,
            "cwd": cwd,
            "workspace_paths": [cwd] if cwd else [],
            "parent_conversation_id": parent,
            "nesting_depth": depth,
            "app_data_dir": "antigravity",
        },
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-12-03T14:05:57Z",
            "content": "<USER_REQUEST>\nRun pytest tests/test_antigravity_integration.py\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal\n</ADDITIONAL_METADATA>",
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-03T14:05:58Z",
            "model": "gemini-4-neon-high",
            "tool_calls": [
                {
                    "name": "run_command",
                    "args": {
                        "CommandLine": "\"pytest tests/test_antigravity_integration.py\"",
                        "WaitMsBeforeAsync": "5000",
                    },
                }
            ],
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "created_at": "2026-12-03T14:06:00Z",
            "content": "Command exited with code 0.\n3 passed in 0.12s",
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-12-03T14:06:01Z",
            "model": "gemini-4-neon-high",
            "content": "All tests passed.",
        },
    ]


def _encode_jsonl(rows: list[dict]) -> bytes:
    return ("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n").encode("utf-8")


class _MemTail:
    def __init__(self, data: bytes):
        self.data = data

    def open(self, total: int):
        return io.BytesIO(self.data[:total])


def test_antigravity_transcript_parse_and_clean():
    raw = _encode_jsonl(_sample_lines())
    rows, msgs = transcript_formats.parse_transcript(raw, "conv-123", format=transcript_formats.ANTIGRAVITY_FORMAT)
    assert transcript_formats.adapter_name(transcript_formats.ANTIGRAVITY_FORMAT) == "antigravity"
    assert len(rows) == 5
    assert [m["role"] for m in msgs] == ["user", "tool", "assistant"]
    assert msgs[0]["content"] == "Run pytest tests/test_antigravity_integration.py"
    assert msgs[2]["content"] == "All tests passed."
    det = transcript_formats.workspace_details(rows, format=transcript_formats.ANTIGRAVITY_FORMAT)
    assert det["cwd"] == r"D:\Antigravity\Evolvmem"
    assert det["attribution_reason"] == ""
    assert det["subagent"] is False

    sub_raw = _encode_jsonl(_sample_lines("sub-1", parent="conv-123", depth=1))
    sub_rows, _ = agy.parse_transcript(sub_raw, "sub-1")
    sub_det = agy.workspace_details(sub_rows)
    assert sub_det["subagent"] is True
    assert sub_det["attribution_reason"] == "subagent_session"
    assert payload_is_subagent({"source_format": transcript_formats.ANTIGRAVITY_FORMAT, "session_id": "sub-1", "transcript": sub_raw.decode("utf-8")}) is True

    with pytest.raises(LanError):
        agy.parse_transcript(raw, "wrong-id")
    with pytest.raises(LanError):
        agy.parse_transcript(b"{not-json}\n", "conv-123")


def test_capture_v3_and_history_backfill_antigravity(tmp_path: Path):
    rows = _sample_lines()
    prefix_bytes = _encode_jsonl(rows[:3])
    full_bytes = _encode_jsonl(rows)
    prefix_sha = hashlib.sha256(prefix_bytes).hexdigest()
    full_sha = hashlib.sha256(full_bytes).hexdigest()

    store = VersionStore(tmp_path / "cas", "test_db", create=True)

    p1, m1, r1 = capture_v3.finish(
        store,
        _MemTail(prefix_bytes),
        len(prefix_bytes),
        prefix_sha,
        "conv-123",
        capture_v3.Base("", 0),
        None,
        fmt=transcript_formats.ANTIGRAVITY_FORMAT,
    )
    assert r1 == ""
    assert p1.is_file()

    # Incremental append (tail contains only appended suffix bytes after base.size)
    suffix_bytes = full_bytes[len(prefix_bytes):]
    parent_info = {
        "path": p1,
        "logical_bytes": len(prefix_bytes),
        "manifest_sha256": m1,
        "attribution_reason": r1,
    }
    p2, _, r2 = capture_v3.finish(
        store,
        _MemTail(suffix_bytes),
        len(full_bytes),
        full_sha,
        "conv-123",
        capture_v3.Base(prefix_sha, len(prefix_bytes)),
        parent_info,
        fmt=transcript_formats.ANTIGRAVITY_FORMAT,
    )
    assert r2 == ""
    assert p2.is_file()

    timed, det = _extract_timed_messages(full_bytes, "conv-123", transcript_formats.ANTIGRAVITY_FORMAT)
    assert det["cwd"] == r"D:\Antigravity\Evolvmem"
    assert [m["role"] for m in timed] == ["user", "assistant"]
    assert timed[0]["content"] == "Run pytest tests/test_antigravity_integration.py"

    cwd, first_q, last_q, count = _source_summary(io.BytesIO(full_bytes), "conv-123", transcript_formats.ANTIGRAVITY_FORMAT)
    assert cwd == r"D:\Antigravity\Evolvmem"
    assert "Run pytest" in first_q
    assert "Run pytest" in last_q
    assert count == 3


def test_experience_events_outcomes_and_identity():
    rows = _sample_lines()
    raw = _encode_jsonl(rows)
    summary = HistorySessionSummary(
        session_id="conv-123",
        adapter="antigravity",
        source_format=transcript_formats.ANTIGRAVITY_FORMAT,
        project="evolvmem",
        source_ref="archive:1",
        library="personal",
        external_session_id="conv-123",
        created_at="2026-12-03T14:05:57Z",
    )
    parsed = parse_session_events(HistorySession(summary=summary, records=(), raw_bytes=raw))
    assert any(o.exit_code == 0 and not o.is_error for o in parsed.tool_outcomes)
    assert any(c.get("tool") == "run_command" for c in parsed.events if c.get("kind") == "tool_call")

    exp = Exposure(
        token="exp-1",
        note="note-1",
        at=datetime(2026, 12, 3, 14, 5, 57, 500000, tzinfo=timezone.utc),
        keys=(command_key("pytest tests/test_antigravity_integration.py"),),
    )
    res = attribute(rows, transcript_formats.ANTIGRAVITY_FORMAT, [exp])
    assert res["exp-1"]["adoption"] == "used"
    assert res["exp-1"]["outcome"] == "success"

    excerpt = extract_native_turn_excerpt(rows, transcript_formats.ANTIGRAVITY_FORMAT, exp.at)
    assert any(e["role"] == "user" for e in excerpt)
    assert any(e["role"] == "assistant" for e in excerpt)

    assert normalize_client_slug("antigravity") == "antigravity"
    assert normalize_client_slug("Antigravity-IDE") == "antigravity"
    assert normalize_client_slug("agy") == "antigravity"
