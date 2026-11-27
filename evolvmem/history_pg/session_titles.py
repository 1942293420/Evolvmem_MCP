"""Name a Codex conversation from its client session title or first readable request."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any


CLIENT_TITLE_META_PREFIX = 'session_title:v1:'
MAX_CLIENT_TITLE_LENGTH = 160
_IGNORED_CLIENT_TITLES = frozenset({'guardian review'})
_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]+')

_FILES = re.compile(r'^\s*#{1,6}\s+Files mentioned by the user\s*[:：]?\s*$', re.I)
_REQUEST = re.compile(r'^\s*#{1,6}\s+My request\s*[:：]?\s*$', re.I)
_IMAGE_TAG = re.compile(
    r'<image\s+name=(?:"\[Image #\d+\]"|\[Image #\d+\])(?:\s+path="[^"\r\n]*")?\s*>\s*</image>$', re.I,
)
_SPACE_ENTITY = re.compile(r'&#(?:x20|xa0|32|160);|&nbsp;', re.I)
_INJECTION = re.compile(
    r'^(?:# AGENTS\.md instructions\b|<(?:external_codex_[\w.-]+|environment_context|'
    r'permissions instructions|collaboration_mode|skill|subagent_notification|send_user_message_question_reply)(?:[\s>]))', re.I,
)


def normalize_client_session_title(raw: Any, *, max_len: int = MAX_CLIENT_TITLE_LENGTH) -> str:
    """Normalize a client-reported session title (e.g. Codex session_index thread_name)."""
    if not isinstance(raw, str):
        return ''
    cleaned = ' '.join(_CONTROL_CHARS.sub(' ', raw).split()).strip()
    if not cleaned or cleaned.casefold() in _IGNORED_CLIENT_TITLES:
        return ''
    return cleaned[:max_len].strip()


def _parse_iso_dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _meta_value(row: Any) -> str:
    """Read the single ``value`` column from a tuple row or a psycopg ``dict_row``."""
    if not row:
        return ''
    if isinstance(row, Mapping):
        val = row.get('value')
    else:
        val = row[0]
    return '' if val is None else str(val)


def load_client_session_title(conn: Any, session_id: str) -> str:
    """Return the persisted client session title for ``session_id`` if present."""
    sid = str(session_id or '').strip()
    if not sid:
        return ''
    row = conn.execute(
        'SELECT value FROM em_history.candidate_meta WHERE key = %s',
        (f'{CLIENT_TITLE_META_PREFIX}{sid}',),
    ).fetchone()
    raw_val = _meta_value(row)
    if not raw_val:
        return ''
    try:
        parsed = json.loads(str(raw_val))
    except (ValueError, TypeError):
        return normalize_client_session_title(str(raw_val))
    if isinstance(parsed, Mapping):
        return normalize_client_session_title(parsed.get('title'))
    return normalize_client_session_title(parsed)


def save_client_session_title(
    conn: Any,
    *,
    session_id: str,
    title: str,
    device_id: str = '',
    updated_at: str = '',
    source: str = 'client_session_title',
) -> dict[str, Any]:
    """Persist a client session title and propagate it to existing non-split blocks."""
    sid = str(session_id or '').strip()
    clean = normalize_client_session_title(title)
    if not sid or not clean:
        return {'saved': False, 'updated_blocks': 0, 'title': ''}

    meta_key = f'{CLIENT_TITLE_META_PREFIX}{sid}'
    existing_row = conn.execute(
        'SELECT value FROM em_history.candidate_meta WHERE key = %s',
        (meta_key,),
    ).fetchone()
    incoming_dt = _parse_iso_dt(updated_at)
    raw_val = _meta_value(existing_row)
    if raw_val:
        try:
            existing_data = json.loads(str(raw_val))
        except (ValueError, TypeError):
            existing_data = {}
        if isinstance(existing_data, Mapping):
            existing_dt = _parse_iso_dt(existing_data.get('updated_at'))
            if incoming_dt is not None and existing_dt is not None and incoming_dt < existing_dt:
                return {
                    'saved': False,
                    'stale': True,
                    'updated_blocks': 0,
                    'title': normalize_client_session_title(existing_data.get('title')),
                }

    ts = str(updated_at or '').strip() or datetime.now(timezone.utc).isoformat()
    dev = str(device_id or '').strip()
    payload = json.dumps(
        {'title': clean, 'device_id': dev, 'updated_at': ts, 'source': str(source or 'client_session_title')},
        ensure_ascii=False,
    )
    conn.execute(
        'INSERT INTO em_history.candidate_meta (key, value) VALUES (%s, %s) '
        'ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value',
        (meta_key, payload),
    )
    updated_blocks = conn.execute(
        "UPDATE em_history.blocks SET title = %s "
        "WHERE kind != 'split_segment' AND block_id NOT LIKE 'split-%%' "
        "  AND (block_id = %s OR native_session_id = %s) "
        "  AND (%s = '' OR native_device_id = '' OR native_device_id = %s OR device_id = '' OR device_id = %s) "
        "  AND title IS DISTINCT FROM %s",
        (clean, f'live-{sid}', sid, dev, dev, dev, clean),
    ).rowcount or 0
    return {'saved': True, 'updated_blocks': int(updated_blocks), 'title': clean}


def history_session_title(messages: Iterable[Mapping], *, client_title: str = '') -> str:
    explicit = normalize_client_session_title(client_title)
    if explicit:
        return explicit
    for msg in messages:
        if msg.get('role') != 'user':
            continue
        content = str(msg.get('content') or '').strip()
        if _INJECTION.match(content):
            continue
        lines = content.splitlines()
        if lines and _FILES.fullmatch(lines[0]):
            boundary = next((i for i, line in enumerate(lines) if _REQUEST.fullmatch(line)), None)
            if boundary is not None:
                content = '\n'.join(lines[boundary + 1:]).strip()
                # Strip only Codex's empty trailing tags. Preserve literal examples within the request.
                image_count = 0
                while (tag := _IMAGE_TAG.search(content)) is not None:
                    image_count += 1
                    content = content[:tag.start()].rstrip()
                if not content and image_count:
                    return f'图片提问（{image_count} 张）'
        readable = ' '.join(_SPACE_ENTITY.sub(' ', content).split())
        if readable:
            return readable[:120]
        if images := msg.get('attachments'):
            return f'图片提问（{len(images)} 张）'
    return '尚未记录用户提问'


def _user_messages(conn, block_id):
    after = 0
    while True:
        rows = conn.execute(
            "SELECT ordinal, content, attachments FROM em_history.messages WHERE block_id=%s AND role='user' "
            "AND ordinal>%s ORDER BY ordinal LIMIT 8", (block_id, after),
        ).fetchall()
        if not rows:
            return
        for after, content, attachments in rows:
            yield {'role': 'user', 'content': content, 'attachments': json.loads(attachments or '[]')}


def repair_generated_titles(conn, *, apply=False):
    """Repair generated projection titles only. Recheck version and title against concurrent uploads."""
    prefix = (r'^\s*(#{0,6}\s*Files mentioned by the user\s*[:：]|# AGENTS\.md instructions\y|'
              r'<(external_codex_[\w.-]+|environment_context|collaboration_mode|permissions instructions|skill|'
              r'subagent_notification|send_user_message_question_reply)[\s>])')
    blocks = conn.execute(
        "SELECT b.block_id,b.title,b.block_sha256,b.native_session_id FROM em_history.blocks b WHERE adapter='codex' AND ("
        "b.title ~* %s OR (b.kind='live_session' AND b.message_count>0 AND "
        "NOT EXISTS (SELECT 1 FROM em_history.messages m WHERE m.block_id=b.block_id AND m.role='user') AND "
        "b.title = (SELECT left(trim(regexp_replace(m.content, '\\s+', ' ', 'g')),120) FROM em_history.messages m "
        "WHERE m.block_id=b.block_id ORDER BY ordinal LIMIT 1))) ORDER BY b.block_id", (prefix,),
    ).fetchall()
    changed = raced = 0
    for block_id, title, digest, native_session_id in blocks:
        client_title = load_client_session_title(conn, native_session_id) if native_session_id else ''
        readable = history_session_title(_user_messages(conn, block_id), client_title=client_title)
        if readable == title:
            continue
        if apply and not conn.execute(
            'UPDATE em_history.blocks SET title=%s WHERE block_id=%s AND title=%s AND block_sha256=%s',
            (readable, block_id, title, digest),
        ).rowcount:
            raced += 1
        else:
            changed += 1
    return {'examined': len(blocks), 'changed' if apply else 'would_change': changed, 'raced': raced}


if __name__ == '__main__':
    from evolvmem.history_pg.config import load_pg_history_config
    parser = argparse.ArgumentParser(description='Repair generated Codex titles in one history library')
    parser.add_argument('--owner', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    cfg = load_pg_history_config()
    with cfg.connect(cfg.resolve_user_history_db(args.owner), role_kind='writer' if args.apply else 'reader') as conn:
        print(json.dumps(repair_generated_titles(conn, apply=args.apply)))
