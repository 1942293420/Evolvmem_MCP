"""Name a Codex conversation from its user's first readable request."""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable, Mapping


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


def history_session_title(messages: Iterable[Mapping]) -> str:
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
        "SELECT b.block_id,b.title,b.block_sha256 FROM em_history.blocks b WHERE adapter='codex' AND ("
        "b.title ~* %s OR (b.kind='live_session' AND b.message_count>0 AND "
        "NOT EXISTS (SELECT 1 FROM em_history.messages m WHERE m.block_id=b.block_id AND m.role='user') AND "
        "b.title = (SELECT left(trim(regexp_replace(m.content, '\\s+', ' ', 'g')),120) FROM em_history.messages m "
        "WHERE m.block_id=b.block_id ORDER BY ordinal LIMIT 1))) ORDER BY b.block_id", (prefix,),
    ).fetchall()
    changed = raced = 0
    for block_id, title, digest in blocks:
        readable = history_session_title(_user_messages(conn, block_id))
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
