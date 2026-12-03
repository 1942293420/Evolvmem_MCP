"""Native Antigravity transcript parser for EvolvMem."""
from __future__ import annotations

import json
import re

from evolvmem.codex_transcript import SUBAGENT_SESSION_REASON, same_client_workspace
from evolvmem.lan_sharing import LanError

SOURCE_FORMAT = 'antigravity-session-jsonl-v1'
HEADER_TYPE = 'antigravity_session'

_USER_REQUEST_RE = re.compile(r'<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>', re.S)
_TRAILING_META_RE = re.compile(
    r'\s*<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>[\s\S]*$', re.S
)


def clean_user_request(text: object) -> str:
    """Extract the user's request text without Antigravity wrapper/metadata tags."""
    if not isinstance(text, str):
        return ''
    raw = text.strip()
    if not raw:
        return ''
    m = _USER_REQUEST_RE.search(raw)
    if m:
        return m.group(1).strip()
    return _TRAILING_META_RE.sub('', raw).strip()


def validate_header(header: object, session_id: str) -> dict:
    """Validate line 0 of an antigravity-session-jsonl-v1 transcript."""
    if not isinstance(header, dict):
        raise LanError('invalid_antigravity_transcript')
    if (header.get('type') != HEADER_TYPE
            or type(header.get('version')) is not int or header.get('version') != 1
            or header.get('id') != session_id
            or not isinstance(header.get('cwd'), str)):
        raise LanError('invalid_antigravity_transcript')
    ws_paths = header.get('workspace_paths')
    if ws_paths is not None and (not isinstance(ws_paths, list) or any(not isinstance(p, str) for p in ws_paths)):
        raise LanError('invalid_antigravity_transcript')
    parent = header.get('parent_conversation_id')
    if parent is not None and not isinstance(parent, str):
        raise LanError('invalid_antigravity_transcript')
    depth = header.get('nesting_depth')
    if depth is not None and (type(depth) is not int or depth < 0):
        raise LanError('invalid_antigravity_transcript')
    app_dir = header.get('app_data_dir')
    if app_dir is not None and not isinstance(app_dir, str):
        raise LanError('invalid_antigravity_transcript')
    return header


def validate_event_row(row: object) -> dict:
    """Validate an event row following the antigravity_session header."""
    if not isinstance(row, dict):
        raise LanError('invalid_antigravity_transcript')
    rtype = row.get('type')
    if not isinstance(rtype, str) or not rtype.strip() or rtype == HEADER_TYPE:
        raise LanError('invalid_antigravity_transcript')
    return row


def parse_transcript(raw: bytes, session_id: str) -> tuple[list[dict], list[dict]]:
    if not raw or not raw.endswith(b'\n'):
        raise LanError('invalid_transcript')
    try:
        lines = raw.decode('utf-8').split('\n')[:-1]
        if not lines:
            raise ValueError()
        rows = [json.loads(line) for line in lines if line.strip()]
        if not rows or any(not isinstance(row, dict) for row in rows):
            raise ValueError()
    except (ValueError, TypeError, UnicodeError):
        raise LanError('invalid_antigravity_transcript') from None

    validate_header(rows[0], session_id)
    for row in rows[1:]:
        validate_event_row(row)
    return rows, dialogue_messages(rows)


def workspace_details(rows: list[dict]) -> dict:
    header = rows[0] if rows and isinstance(rows[0], dict) else {}
    cwd = str(header.get('cwd') or '')
    if not cwd and isinstance(header.get('workspace_paths'), list):
        for p in header['workspace_paths']:
            if isinstance(p, str) and p.strip():
                cwd = p.strip()
                break
    parent = str(header.get('parent_conversation_id') or '')
    depth = header.get('nesting_depth')
    depth_val = depth if type(depth) is int else 0
    subagent = bool(parent) or depth_val > 0
    if subagent:
        reason = SUBAGENT_SESSION_REASON
    elif cwd and same_client_workspace(cwd, cwd):
        reason = ''
    else:
        reason = 'workspace_unknown'
    return dict(
        cwd=cwd,
        attribution_reason=reason,
        parent_session_id=parent,
        subagent=subagent,
        native_subagent=subagent,
    )


def dialogue_messages(rows: list[dict]) -> list[dict]:
    """Derived text view from Antigravity transcript rows."""
    messages: list[dict] = []
    start_idx = 1 if rows and isinstance(rows[0], dict) and rows[0].get('type') == HEADER_TYPE else 0
    for row in rows[start_idx:]:
        if not isinstance(row, dict):
            continue
        rtype = row.get('type')
        source = row.get('source')
        recorded_at = str(row.get('created_at') or '')
        if rtype == 'USER_INPUT' and source == 'USER_EXPLICIT':
            text = clean_user_request(row.get('content'))
            if text:
                messages.append(dict(role='user', content=text, recorded_at=recorded_at))
        elif rtype == 'PLANNER_RESPONSE':
            content = row.get('content')
            if isinstance(content, str) and content.strip():
                messages.append(dict(role='assistant', content=content.strip(), recorded_at=recorded_at))
        elif rtype == 'GENERIC':
            content = row.get('content')
            if isinstance(content, str) and content.strip():
                messages.append(dict(role='tool', content=content.strip(), recorded_at=recorded_at))
    return messages
