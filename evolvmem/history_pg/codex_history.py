"""Identify a Codex rollout and its own records without reading conversation text."""
from __future__ import annotations

from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key


def _id(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else ''


def _relationship(payload):
    sid = _id(payload.get('id'))
    source = payload.get('source')
    base = payload.get('history_base')
    base = base if isinstance(base, dict) else {}
    system_parent = _id(payload.get('parent_thread_id'))
    fork_parent = _id(payload.get('forked_from_id'))
    base_parent = _id(base.get('thread_id'))
    if system_parent or (isinstance(source, dict) and 'subagent' in source):
        return 'subagent', system_parent or fork_parent, None, False
    # Codex Desktop >= 0.169.1 splits long threads into paginated rollouts where Page 2+
    # sets history_mode='paginated' and history_base.thread_id == payload['id'].
    self_paginated = bool(
        sid and base_parent == sid and payload.get('history_mode') == 'paginated'
        and fork_parent != sid
    )
    eff_base_parent = '' if self_paginated else base_parent
    parent = fork_parent or eff_base_parent
    if self_paginated:
        cutoff = payload.get('forked_from_ordinal_exclusive')
    else:
        cutoff = payload.get('forked_from_ordinal_exclusive', base.get('end_ordinal_exclusive'))
    ordinal = cutoff if type(cutoff) is int and cutoff >= 0 else None
    conflict = bool(fork_parent and eff_base_parent and fork_parent != eff_base_parent)
    if not self_paginated and parent and ordinal is not None and base.get('end_ordinal_exclusive', ordinal) != ordinal:
        conflict = True
    return ('fork' if parent else 'root'), parent, ordinal if parent else None, conflict


class CodexThreadHistory:
    """Stream native records. Only the leading session_meta owns the archive.

    A paginated history_base references *parent* ordinals in another file.
    Older inline rollouts delimit the copy with ancestor metadata and resume
    with the current thread's settings. An unproven boundary stays inherited.
    """

    def __init__(self, expected_session_id='', envelope_ids=()):
        self.expected = _id(expected_session_id)
        self.ids = {v for v in map(_id, envelope_ids) if v}
        self.session_id = ''
        self.parent_session_id = ''
        self.thread_kind = 'unknown'
        self.fork_ordinal = None
        self.started_at = ''
        self.continuation_base_ordinal = None
        self.continuation_base_byte_offset = None
        self._has_header = False
        self._ancestors = set()
        self._inherited = False
        self._mismatch = False
        self.paths = {}

    def observe(self, row):
        """Return whether this record belongs to the current non-agent thread."""
        if not isinstance(row, dict) or not isinstance(row.get('payload'), dict):
            return False
        kind, payload = row.get('type'), row['payload']
        if kind == 'session_meta':
            sid = _id(payload.get('id'))
            relation, parent, ordinal, conflict = _relationship(payload)
            if not self._has_header:
                self._has_header = True
                self.session_id = sid
                self.thread_kind, self.parent_session_id, self.fork_ordinal = relation, parent, ordinal
                stamp = payload.get('timestamp') or row.get('timestamp')
                self.started_at = stamp if isinstance(stamp, str) else ''
                if (sid and payload.get('history_mode') == 'paginated'
                        and isinstance(payload.get('history_base'), dict)
                        and _id(payload['history_base'].get('thread_id')) == sid
                        and _id(payload.get('forked_from_id')) != sid):
                    end_ord = payload['history_base'].get('end_ordinal_exclusive')
                    end_off = payload['history_base'].get('end_byte_offset')
                    self.continuation_base_ordinal = end_ord if type(end_ord) is int and end_ord >= 0 else None
                    self.continuation_base_byte_offset = end_off if type(end_off) is int and end_off >= 0 else None
                if sid:
                    self.ids.add(sid)
                if parent:
                    self._ancestors.add(parent)
                self._mismatch = conflict or bool(sid and sid == parent)
            elif sid and sid == self.session_id:
                self._inherited = False
            elif sid and sid in self._ancestors:
                self._inherited = True
                if parent and parent != self.session_id:
                    self._ancestors.add(parent)
            else:
                if sid:
                    self.ids.add(sid)
                self._mismatch = True
        elif (self._inherited and kind == 'event_msg' and payload.get('type') == 'thread_settings_applied'
              and _id(payload.get('thread_id')) == self.session_id):
            self._inherited = False
        if self._inherited or self._mismatch:
            return False
        if kind in ('session_meta', 'turn_context'):
            path = normalize_workspace_path(payload.get('cwd'))
            if path:
                self.paths[workspace_key(path)] = path
        return self.thread_kind != 'subagent'

    def metadata(self):
        if self._mismatch or len(self.ids) > 1 or (self.expected and self.ids and self.ids != {self.expected}):
            reason = 'session_mismatch'
        elif self.thread_kind == 'subagent':
            reason = 'subagent_session'
        elif len(self.paths) > 1:
            reason = 'mixed_workspace'
        else:
            reason = 'verified' if self.paths else 'workspace_unknown'
        return dict(reason=reason, workspace_path=next(iter(self.paths.values())) if reason == 'verified' else '',
                    native_ids=sorted(self.ids), native_session_id=self.session_id, thread_kind=self.thread_kind,
                    parent_session_id=self.parent_session_id, fork_parent_ordinal_exclusive=self.fork_ordinal,
                    unverified_inline_tail=self._inherited,
                    continuation_base_ordinal=self.continuation_base_ordinal,
                    continuation_base_byte_offset=self.continuation_base_byte_offset)
