"""Codex user-image descriptors. No client path, external URL or data URI leaves this API."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.parse import urlencode


MAX_IMAGE_BYTES = 16 * 1024**2
MAX_IMAGES = 64
SHA256 = re.compile(r'[0-9a-f]{64}')
_TAG = re.compile(r'<image\b([^<>]{0,4096})>(?:\s*</image\s*>)?', re.I)
_NAME = re.compile(r"""\bname\s*=\s*(?:"([^"]*)"|'([^']*)'|\[([^\]]*)\]|([^\s/>]+))""", re.I)
_PATH = re.compile(r"""\bpath\s*=\s*(?:"[^"]+"|'[^']+')""", re.I)
_DATA = re.compile(r'data:(image/[a-z0-9.+-]{1,40});base64,', re.I)
_MIME = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}


class ImageUnavailable(ValueError):
    """Only stable, content-free error codes may be passed back to the reader."""

    def __init__(self, code='history_image_not_found', status=404):
        super().__init__(code)
        self.code, self.status = code, status


def _name(value, index):
    if not isinstance(value, str) or value[:8].lower().startswith(('data:', 'http:', 'https:')):
        return f'图片 {index + 1}'
    value = re.split(r'[/\\]', value)[-1].strip().strip('[]')
    value = ''.join(c for c in value if c.isprintable())[:160].strip()
    return value or f'图片 {index + 1}'


def _tag_name(tag):
    named = _NAME.search(tag[1])
    return next((s for s in named.groups() if s), '') if named else ''


def _flat_names(content):
    """Old text indexes joined native parts with LF. Only accept a trailing native wrapper group."""
    if not isinstance(content, str) or not re.search(r'<image\b', content, re.I):
        return []
    lines = content.rstrip().split('\n')
    labels = []
    pos = len(lines)
    while pos:
        part = lines[pos - 1].strip()
        if not part or part.lower() == '</image>':
            pos -= 1
            continue
        match = _TAG.fullmatch(part)
        if not match or not _PATH.search(match[1]):
            break
        labels.append(_tag_name(match))
        pos -= 1
    if not labels:
        return []
    fence = ''
    for line in lines[:pos]:
        mark = re.match(r'^[ \t]{0,3}(\x60{3,}|~{3,})', line)
        if mark:
            if not fence:
                fence = mark[1]
            elif mark[1][0] == fence[0] and len(mark[1]) >= len(fence):
                fence = ''
    return [] if fence else labels[::-1][:MAX_IMAGES]


def image_slots(parts):
    """Pair structural input_text wrappers with input_image items in their native order."""
    if isinstance(parts, str):
        parts = [{'type': 'input_text', 'text': parts}]
    slots, pending = [], []
    for part in parts if isinstance(parts, list) else ():
        if not isinstance(part, dict):
            continue
        if part.get('type') in ('input_text', 'text'):
            value = part.get('text')
            tag = _TAG.fullmatch(value.strip()) if isinstance(value, str) and len(value) <= 4112 else None
            if tag and len(slots) <= MAX_IMAGES:
                pending.append(len(slots))
                slots.append([_name(_tag_name(tag), len(slots)), None, bool(_PATH.search(tag[1]))])
        elif part.get('type') == 'input_image':
            url = part.get('image_url')
            if isinstance(url, dict):
                url = url.get('url')
            if pending:
                slot = slots[pending.pop(0)]
                slot[1], slot[2] = url, True
            elif len(slots) <= MAX_IMAGES:
                slots.append([_name(part.get('name'), len(slots)), url, True])
    return [(name, value) for name, value, reference in slots if reference or value is not None]


def sniff_raster(raw):
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if raw.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if raw.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
        return 'image/webp'
    return ''


def decode_image(value):
    if not isinstance(value, str) or value[:5].lower() != 'data:':
        return 'missing', '', b''
    header = _DATA.match(value, 0, 70)
    if not header or header[1].lower() not in _MIME:
        return 'unsupported', '', b''
    mime = header[1].lower()
    if len(value) - header.end() > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
        return 'too_large', '', b''
    try:
        raw = base64.b64decode(value[header.end():], validate=True)
    except (ValueError, binascii.Error):
        return 'invalid', '', b''
    if len(raw) > MAX_IMAGE_BYTES:
        return 'too_large', '', b''
    if sniff_raster(raw) != mime:
        return 'invalid', '', b''
    return 'recovered', mime, raw


def codex_image_descriptors(content_parts, *, source_line=0, source_offset=None, source_bytes=None, source_sha=''):
    from evolvmem.history_pg.native_projection import image_receipt
    result = []
    for index, (name, value) in enumerate(image_slots(content_parts)):
        if index == MAX_IMAGES:
            result.append({'kind':'codex_image', 'name':'其他图片', 'status':'too_large'})
            break
        receipt = image_receipt(value)
        descriptor = {'kind':'codex_image', 'name':name, 'status':receipt.status}
        if receipt.size:
            descriptor.update(sha256=receipt.sha, mime_type=receipt.mime,
                              source_line=int(source_line or 0), bytes=receipt.size)
            if source_offset is not None and source_bytes is not None and source_sha:
                descriptor.update(source_offset=source_offset, source_bytes=source_bytes, source_sha=source_sha)
        result.append(descriptor)
    return result


def message_attachments(message, archives):
    if message.get('role') != 'user':
        return []
    saved = message.get('attachments')
    if not isinstance(saved, list) or not saved:
        status = 'archived' if archives or message.get('archive_id') else 'missing'
        return [dict(name=_name(name, i), status=status) for i, name in
                enumerate(_flat_names(message.get('content')))]
    result = []
    for index, entry in enumerate(saved[:MAX_IMAGES + 1]):
        if isinstance(entry, str):
            entry = {'sha256':entry}
        entry = entry if isinstance(entry, dict) else {}
        mime = entry.get('mime_type')
        digest = entry.get('sha256')
        named = _name(entry.get('name') or entry.get('filename'), index)
        status = entry.get('status')
        if isinstance(digest, str) and SHA256.fullmatch(digest) and status in ('recovered', None, ''):
            if mime and mime not in _MIME:
                result.append({'name':named, 'status':'unsupported'})
                continue
            descriptor = {'name':named, 'status':'recovered', 'sha256':digest,
                           'kind':'codex_image' if entry.get('kind') == 'codex_image' else 'attachment',
                           'source_line':entry.get('source_line') or 0}
            for key in ('source_offset', 'source_bytes', 'source_sha'):
                if key in entry:
                    descriptor[key] = entry[key]
            result.append(descriptor)
        else:
            result.append({'name':named, 'status':status if status in ('too_large', 'unsupported', 'invalid') else 'missing'})
    return result


def image_revision(message, owner_id, block_id, revision, archives):
    timestamp = message.get('recorded_at') or ''
    try:
        dt = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        timestamp = dt.isoformat()
    except (AttributeError, ValueError):
        pass
    evidence = [owner_id, block_id, revision, archives, message['ordinal'], message.get('role'),
                message.get('archive_id'), timestamp, message.get('content'), message.get('attachments')]
    return hashlib.sha256(json.dumps(evidence, ensure_ascii=False, separators=(',', ':'),
                                     sort_keys=True).encode('utf-8')).hexdigest()


def public_attachments(message, *, owner_id, block_id, revision, archives, inspect=False):
    descriptors = message_attachments(message, archives)
    if not descriptors:
        return []
    token = image_revision(message, owner_id, block_id, revision, archives)
    result = []
    for index, descriptor in enumerate(descriptors):
        public = {'name':descriptor['name'], 'status':descriptor['status']}
        if descriptor['status'] in ('recovered', 'archived'):
            params = {'owner_id':owner_id, 'block_id':block_id, 'ordinal':message['ordinal'],
                      'index':index, 'revision':token}
            if inspect:
                params['inspect'] = '1'
            public['url'] = '/api/console-v2/history/image?' + urlencode(params)
        result.append(public)
    return result
