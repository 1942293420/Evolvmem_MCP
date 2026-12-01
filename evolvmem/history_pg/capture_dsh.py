"""Validate DSH v4 append streams without retaining dialogue, image or tool bodies."""
import io

from evolvmem import dsh_transcript as dsh
from evolvmem.lan_sharing import LanError
from evolvmem.stream_json import JsonReader


_DATA = object()
_FIELDS = {key: True for key in (*dsh._HEADER_REQUIRED, *dsh._HEADER_OPTIONAL, "seq", "time", "ignorable")}
_FIELDS["data"] = _DATA


class _Reader(JsonReader):
    """DSH rejects duplicate keys at every depth, including discarded event data."""

    def value(self, keep=True, depth=0):
        self.white()
        if self.peek() != "{":
            if keep is _DATA:
                raise ValueError("event data must be an object")
            return super().value(keep, depth)
        if depth > self.max_depth:
            raise ValueError("archive_json_depth_exceeded")
        self.take()
        self.white()
        result = {} if depth == 0 else None
        if self.peek() == "}":
            self.take()
            return result
        seen = set()
        while True:
            self.white()
            key = self.string(True, key=True)
            if key in seen:
                raise ValueError("duplicate DSH key")
            seen.add(key)
            self._account(64)
            self.white()
            if self.take() != ":":
                raise ValueError("invalid DSH object")
            selected = _FIELDS.get(key, False) if depth == 0 else False
            if selected and selected is not _DATA:
                self.white()
                if self.peek() in ("{", "["):
                    raise ValueError("invalid DSH scalar")
            value = self.value(selected, depth + 1)
            if result is not None:
                result[key] = value
            self.white()
            separator = self.take()
            if separator == "}":
                return result
            if separator != ",":
                raise ValueError("invalid DSH object")


def _rows(stream):
    text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
    reader = _Reader(text)
    try:
        while reader.peek():
            line = reader.line
            reader.retained = 0
            reader.white()
            if reader.line != line or reader.peek() != "{":
                raise ValueError("expected DSH record")
            row = reader.value(_FIELDS)
            while reader.peek() in (" ", "\t", "\r"):
                reader.take()
            if reader.line != line or reader.take() != "\n":
                raise ValueError("incomplete DSH record")
            yield row
    except LanError:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise LanError("invalid_dsh_transcript") from None
    finally:
        text.detach()


def _header(row, sid):
    if (not dsh._HEADER_REQUIRED <= row.keys() or row.keys() - dsh._HEADER_REQUIRED - dsh._HEADER_OPTIONAL
            or row["type"] != "session" or type(row["version"]) is not int or row["version"] != 4
            or row["id"] != sid or not dsh._integer(row["createdAt"]) or type(row["isSeeded"]) is not bool
            or not dsh._integer(row["delegationDepth"])
            or any(k in row and not isinstance(row[k], str) for k in ("cwd", "parentSession", "agentPreset"))
            or ("origin" in row and row["origin"] != "subagent")):
        raise LanError("invalid_dsh_transcript")
    if row["isSeeded"]:
        raise LanError("unsupported_dsh_seeded_session")
    return dsh.workspace_details([row])["attribution_reason"]


def _event(row, sequence):
    if (not dsh._EVENT_REQUIRED <= row.keys() or row.keys() - dsh._EVENT_REQUIRED - dsh._EVENT_OPTIONAL
            or not isinstance(row["type"], str) or not row["type"] or row["type"] == "session"
            or not dsh._integer(row["seq"]) or row["seq"] != sequence
            or not dsh._integer(row["time"], -9007199254740991)
            or ("ignorable" in row and row["ignorable"] is not True)):
        raise LanError("invalid_dsh_transcript")


def _first(stream):
    rows = _rows(stream)
    try:
        return next(rows, None)
    finally:
        rows.close()


def _base_state(parent, sid):
    parent.seek(0)
    first = _first(parent)
    if first is None:
        raise LanError("invalid_dsh_transcript")
    reason = _header(first, sid)
    end = parent.seek(0, 2)
    parent.seek(end - 1)
    if parent.read(1) != b"\n":
        raise LanError("invalid_dsh_transcript")
    # The archive is immutable and already validated. Sequence numbers make
    # the next event verifiable from its final physical record.
    pos = end - 1
    while pos:
        start = max(0, pos - 65536)
        parent.seek(start)
        found = parent.read(pos - start).rfind(b"\n")
        if found >= 0:
            parent.seek(start + found + 1)
            last = _first(parent)
            if last is None:
                raise LanError("invalid_dsh_transcript")
            _event(last, last.get("seq"))
            return reason, last["seq"] + 1
        pos = start
    return reason, 0


def validate(stream, sid, parent=None):
    end = stream.seek(0, 2)
    if not end:
        raise LanError("invalid_transcript")
    stream.seek(end - 1)
    if stream.read(1) != b"\n":
        raise LanError("invalid_transcript")
    stream.seek(0)
    rows = _rows(stream)
    try:
        if parent is None:
            header = next(rows, None)
            if header is None:
                raise LanError("invalid_dsh_transcript")
            reason, sequence = _header(header, sid), 0
        else:
            reason, sequence = _base_state(parent, sid)
        for row in rows:
            _event(row, sequence)
            sequence += 1
        return reason
    finally:
        rows.close()
