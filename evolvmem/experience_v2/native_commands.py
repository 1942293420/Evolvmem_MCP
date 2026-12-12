"""Recognize bounded, single-command envelopes without running transcript code."""
from __future__ import annotations

import json
import re


_SINGLE = re.compile(r'\s*text\(\s*await\s+tools\.exec_command\(\s*(\{[^\n]*\})\s*\)\s*\)\s*;?\s*')
_HEADER = re.compile(r'\AScript completed\r?\nWall time \d+(?:\.\d+)? seconds\r?\nOutput:\s*')
_AGY_COMPACT = re.compile(r"\ACommand exited with code (-?\d{1,10})\.\r?\n(?=\S)")
_AGY_NESTED = re.compile(
    r"[\r\n][^\S\r\n]*(?:Created At:|Completed At:|Command output:|(?:Command|Process) exited with code )",
    re.I,
)
_AGY_HEADER = re.compile(
    r"\ACreated At: [0-9TZ+:.\- ]{10,48}\r?\nCompleted At: [0-9TZ+:.\- ]{10,48}\r?\n"
    r"(?:The tool's output was truncated due to being too long\.[^\r\n]{0,1024}\r?\n\r?\n"
    r"Here is a preview with the middle of the output truncated:\r?\n)?"
    r"(?:Command|Process) exited with code (-?\d{1,10})\.\r?\n\r?\nCommand output:\r?\n"
)


def codex_args(payload):
    if payload.get('type') != 'custom_tool_call' or payload.get('name') not in ('exec','functions.exec'):
        return None
    raw = payload.get('input')
    if not isinstance(raw,str) or len(raw)>65536 or not (single := _SINGLE.fullmatch(raw)):
        return None
    try:
        data=json.loads(re.sub(
            r'([{,]\s*)(cmd|workdir|yield_time_ms|max_output_tokens|sandbox_permissions|justification|tty)\s*:',
            r'\1"\2":', single[1]))
    except (ValueError, RecursionError):
        return None
    if isinstance(data,dict) and isinstance(data.get('cmd'),str) and data['cmd'].strip():
        return data
    return None


def codex_result(output):
    if isinstance(output,list):
        if len(output)!=2 or not all(isinstance(p,dict) and p.get('type')=='input_text'
                                     and isinstance(p.get('text'),str) for p in output):
            return None
        if not _HEADER.fullmatch(output[0]['text']):
            return None
        text=output[1]['text']
    elif isinstance(output,str) and (match:=_HEADER.match(output)):
        text=output[match.end():]
    else:
        return None
    if len(text)>2*1024*1024:
        return None
    try:
        result=json.loads(text)
    except (ValueError, RecursionError):
        return None
    if (isinstance(result,dict) and isinstance(result.get('chunk_id'),str) and result['chunk_id']
            and type(result.get('exit_code')) is int and isinstance(result.get('output'),str)
            and result.get('session_id') is None):
        return result
    return None


def agy_key(row):
    index=row.get("step_index")
    if row.get("type")!="GENERIC" or type(index) is not int or not 0<index<2**63:
        return None
    return f"agy-step-{index}"


def agy_result(previous,row):
    """Unambiguous run_command only. DONE describes the tool, not the command."""
    key=agy_key(row)
    if (not key or row.get("source")!="MODEL" or row.get("status")!="DONE"
            or previous.get("type")!="PLANNER_RESPONSE"
            or type(previous.get("step_index")) is not int
            or previous["step_index"]+1!=row["step_index"]):
        return None
    calls=previous.get("tool_calls")
    if (not isinstance(calls,list) or len(calls)!=1 or not isinstance(calls[0],dict)
            or calls[0].get("name")!="run_command"):
        return None
    text = row.get("content")
    if (not isinstance(text, str) or previous.get("error") or row.get("error")
            or previous.get("source", "MODEL") != "MODEL" or previous.get("status", "DONE") != "DONE"):
        return None
    if match := _AGY_HEADER.match(text[:1500]):
        return key, int(match[1]), text[match.end():]
    # Older transcripts have a single status line followed directly by output.
    # Without the timestamps, require both native records to be complete and
    # reject quoted or nested envelopes rather than choosing an exit code.
    if (previous.get("source") == "MODEL" and previous.get("status") == "DONE"
            and len(text) <= 2 * 1024 * 1024 and (match := _AGY_COMPACT.match(text))
            and not _AGY_NESTED.search(text, match.end() - 1)):
        return key, int(match[1]), text[match.end():]
    return None
