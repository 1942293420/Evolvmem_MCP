"""Read native LF records in bounded pieces, keeping byte positions in the original."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import hashlib
import io
import json

from evolvmem.history_pg.history_images import MAX_IMAGE_BYTES, _DATA, _MIME, sniff_raster
from evolvmem.stream_json import JsonReader, StringSink, ValueProbe


SMALL_RECORD = 128 * 1024
_IMAGE = object()
_SUMMARY = object()
META = {k: True for k in ('type', 'id', 'cwd', 'timestamp', 'parent_thread_id', 'forked_from_id',
                            'forked_from_ordinal_exclusive', 'thread_id')}
META.update(source={'subagent': ValueProbe()}, history_base={'thread_id': True, 'end_ordinal_exclusive': True})
METADATA = {'type': True, 'timestamp': True, 'payload': META}
PART = {'type': True, 'text': True, 'name': True, 'image_url': _IMAGE}
DIALOGUE = {'type': True, 'timestamp': True, 'payload': {
    **META, 'role': True, 'channel': True, 'recipient': True, 'content': [PART], 'message': True, 'images': [_IMAGE]}}


@dataclass
class ImageReceipt:
    status: str
    mime: str = ''
    size: int = 0
    sha: str = ''
    data: bytes = b''
    sequence: int = 0


class _ImageSink:
    """Validate standard Base64 while retaining bytes only for one named image slot."""
    def __init__(self, keep, sequence):
        self.receipt = ImageReceipt('missing', sequence=sequence)
        self.pending = ''
        self.header = ''
        self.mime = ''
        self.done = False
        self.size = 0
        self.digest = hashlib.sha256()
        self.start = b''
        self.output = io.BytesIO() if keep else None

    def _decode(self, text):
        try:
            raw = base64.b64decode(text, validate=True)
        except (ValueError, binascii.Error):
            self.receipt.status, self.done = 'invalid', True
            return
        self.size += len(raw)
        if self.size > MAX_IMAGE_BYTES:
            self.receipt.status, self.done = 'too_large', True
            return
        self.start = (self.start + raw[:12])[:12]
        self.digest.update(raw)
        if self.output is not None:
            self.output.write(raw)

    def write(self, text):
        if self.done:
            return
        if not self.mime:
            initial = self.header + text[:80]
            if ',' not in initial:
                self.header = initial
                if len(initial) >= 80:
                    self.done = True
                    self.receipt.status = 'unsupported' if initial[:5].lower() == 'data:' else 'missing'
                return
            header = initial.split(',', 1)[0] + ','
            match = _DATA.fullmatch(header)
            if not match or match[1].lower() not in _MIME:
                self.receipt.status = 'unsupported' if header[:5].lower() == 'data:' else 'missing'
                self.done = True
                return
            text = text[len(header) - len(self.header):]
            self.mime = match[1].lower()
        combined = self.pending + text
        upto = max(0, ((len(combined) - 1) // 4) * 4)
        head, self.pending = combined[:upto], combined[upto:]
        if '=' in head:
            self.receipt.status, self.done = 'invalid', True
        elif head:
            self._decode(head)

    def finish(self):
        if not self.done and self.mime:
            self._decode(self.pending)
            if not self.done and sniff_raster(self.start) == self.mime:
                return ImageReceipt('recovered', self.mime, self.size, self.digest.hexdigest(),
                                    self.output.getvalue() if self.output is not None else b'', self.receipt.sequence)
            if not self.done:
                self.receipt.status = 'invalid'
        return self.receipt


class _SummarySink:
    """Keep the beginning and end needed by deterministic command-result matching."""
    def __init__(self):
        self.start = self.end = ''
        self.size = 0

    def write(self, text):
        self.size += len(text)
        self.start += text[:max(0, 4096 - len(self.start))]
        self.end = (self.end + text[-4096:])[-4096:]

    def finish(self):
        if self.size <= 4096:
            return self.start
        if self.size <= 8192:
            return self.start + self.end[8192 - self.size:]
        return self.start + '\n[omitted]\n' + self.end


class _Reader(JsonReader):
    def value(self, keep=True, depth=0):
        if keep is _IMAGE or keep is _SUMMARY:
            self.white()
            if self.peek() == '"':
                if keep is _IMAGE:
                    idx = self.image_count
                    self.image_count += 1
                    sink = _ImageSink(idx == self.keep_image, idx)
                else:
                    sink = _SummarySink()
                self.string(StringSink(sink))
                return sink.finish()
            if keep is _IMAGE and self.peek() == '{':
                return super().value({'url': _IMAGE}, depth)
            return super().value(False, depth)
        return super().value(keep, depth)


class _Record(io.RawIOBase):
    """Bound a TextIOWrapper to this single LF record without losing readahead."""
    def __init__(self, stream, prefix):
        self.stream, self.prefix = stream, prefix
        self.finished = False
        self.ends_lf = False

    def readable(self):
        return True

    def readinto(self, buf):
        if self.finished or not len(buf):
            return 0
        if self.prefix:
            data, self.prefix = self.prefix[:len(buf)], self.prefix[len(buf):]
        else:
            data = self.stream.readline(len(buf))
        self.ends_lf = data.endswith(b'\n')
        self.finished = self.ends_lf or not data
        buf[:len(data)] = data
        return len(data)


def iter_records(stream, projection=DIALOGUE, *, keep_image=None, first_line=1, only_one=False,
                 require_complete=False, keep_blank=False):
    """Yield (physical line, native byte offset, byte count, selected row)."""
    number = first_line - 1
    while True:
        start = stream.tell()
        head = stream.readline(SMALL_RECORD + 1)
        if not head:
            return
        number += 1
        if head.endswith(b'\n') or len(head) <= SMALL_RECORD:
            if require_complete and not head.endswith(b'\n'):
                raise ValueError('invalid_transcript')
            if head.strip():
                row = json.loads(head)
            else:
                row = None
        else:
            if callable(projection):
                # A DSH tool result uses the same field name as human dialogue.
                # Identify the large record without retaining that field first.
                stream.seek(start)
                header = next(iter_records(stream, {'type': True}, only_one=True, keep_blank=True))[3]
                selector = projection(header)
                stream.seek(start)
                head = stream.readline(SMALL_RECORD + 1)
            else:
                selector = projection
            record = _Record(stream, head)
            with io.TextIOWrapper(io.BufferedReader(record), encoding='utf-8-sig' if not start else 'utf-8', newline='') as text:
                reader = _Reader(text, max_string=32 * 1024**2)
                reader.image_count = 0
                reader.keep_image = keep_image
                reader.white()
                row = reader.value(selector) if reader.peek() else None
                reader.finish()
                if callable(projection) and isinstance(row, dict):
                    for name in reader.root_keys:
                        row.setdefault(name, None)
                if require_complete and not record.ends_lf:
                    raise ValueError('invalid_transcript')
        if row is not None and not isinstance(row, dict):
            raise ValueError('invalid_archive_record')
        if row is not None or keep_blank:
            yield number, start, stream.tell() - start, row
        if only_one:
            return


def image_receipt(value):
    if isinstance(value, ImageReceipt):
        return value
    from evolvmem.history_pg.history_images import decode_image
    status, mime, data = decode_image(value)
    return ImageReceipt(status, mime, len(data), hashlib.sha256(data).hexdigest() if data else '', data)


# The upload parser has already validated the stored DSH record schema. Check
# the header and sequence again while deriving visible text from an authorized head.
_DSH_TEXT = {k: True for k in ('role', 'type', 'text')}
_DSH_MESSAGE = {'role': True, 'source': {'kind': True}, 'content': [_DSH_TEXT]}
_DSH_HEAD = {k: True for k in ('type', 'version', 'id', 'createdAt', 'isSeeded', 'delegationDepth',
                                'cwd', 'parentSession', 'origin', 'agentPreset', 'seq', 'time', 'ignorable')}
_DSH_ROW = {**_DSH_HEAD, 'data': {**_DSH_MESSAGE, 'message': _DSH_MESSAGE}}


def _dsh_fields(header):
    if isinstance(header, dict) and header.get('type') in ('user/message', 'assistant/message'):
        return _DSH_ROW
    bounded = {**_DSH_MESSAGE, 'content': [{'type': True, 'text': _SUMMARY}]}
    return {**_DSH_HEAD, 'data': {**bounded, 'message': bounded}}


def dsh_messages(stream, session_id):
    from evolvmem import dsh_transcript as dsh
    from evolvmem.lan_sharing import LanError
    rows = iter_records(stream, _dsh_fields, require_complete=True, keep_blank=True)
    header = next(rows, (0, 0, 0, None))[3]
    dsh.parse_transcript(json.dumps(header).encode() + b'\n', session_id)

    def messages():
        for seq, (_, _, _, row) in enumerate(rows):
            if (not isinstance(row, dict) or not dsh._EVENT_REQUIRED <= row.keys()
                    or row.keys() - dsh._EVENT_REQUIRED - dsh._EVENT_OPTIONAL
                    or not isinstance(row['type'], str) or row['type'] in ('', 'session')
                    or not dsh._integer(row['seq']) or row['seq'] != seq
                    or not dsh._integer(row['time'], -9007199254740991)
                    or not isinstance(row['data'], dict) or ('ignorable' in row and row['ignorable'] is not True)):
                raise LanError('invalid_dsh_transcript')
            yield from dsh.dialogue_messages((header, row))
    return header, messages()


def antigravity_messages(stream, session_id):
    from evolvmem import antigravity_transcript as agy
    from evolvmem.lan_sharing import LanError
    selector = {
        'type': True, 'version': True, 'id': True, 'cwd': True,
        'workspace_paths': [True], 'parent_conversation_id': True, 'nesting_depth': True,
        'app_data_dir': True, 'source': True, 'created_at': True, 'content': True,
    }
    rows = iter_records(stream, selector, require_complete=True, keep_blank=True)
    header = next(rows, (0, 0, 0, None))[3]
    agy.validate_header(header, session_id)

    def messages():
        for _, _, _, row in rows:
            if row is None:
                continue
            agy.validate_event_row(row)
            yield from agy.dialogue_messages((header, row))
    return header, messages()


OUTCOME_PART = {'type': True, 'text': _SUMMARY}
OUTCOME_MSG = {'role': True, 'toolCallId': True, 'callId': True, 'exitCode': True,
               'content': [OUTCOME_PART], 'source': {'kind': True}}
OUTCOME = {**_DSH_HEAD, 'timestamp': True,
           'step_index': True, 'source': True, 'created_at': True, 'content': _SUMMARY,
           'tool_calls': [{'name': True, 'args': _SUMMARY}], 'error': _SUMMARY,
           'workspace_paths': [True], 'parent_conversation_id': True, 'nesting_depth': True,
           'payload': {
    'type': True, 'id': True, 'cwd': True, 'role': True, 'call_id': True, 'name': True,
    'arguments': _SUMMARY, 'input': _SUMMARY, 'message': _SUMMARY, 'content': [OUTCOME_PART],
    'aggregated_output': _SUMMARY, 'output': _SUMMARY, 'exit_code': True},
    'data': {**OUTCOME_MSG, 'message': OUTCOME_MSG, 'name': True, 'callId': True,
             'arguments': {'cmd': True, 'command': True, 'cwd': True, 'workdir': True},
             'input': {'cmd': True, 'command': True, 'cwd': True, 'workdir': True}, 'reason': {'kind': True}}}
