"""Read-only folder projection of history, independent of business project bindings."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import unquote

from evolvmem.history_pg.candidate_reader import (
    PgHistoryCandidateReader, _LEGACY_VISIBLE_BLOCK_SQL, _VISIBLE_BLOCK_SQL,
)
from evolvmem.history_pg.history_date_range import HistoryDateRange
from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key, workspace_name

BLOCK_INDEX_PREFIX = 'workspace_projection:v1:block:'
FOLDER_INDEX_PREFIX = 'workspace_projection:v1:folder:'
_KEY_RE = re.compile(r'workspace-[0-9a-f]{32}')
_THREAD_FIELDS = ('native_session_id', 'thread_kind', 'parent_session_id', 'parent_block_id', 'child_blocks', 'fork_parent_ordinal_exclusive')


def _response_time(value: str, basis: str) -> str:
    # DSH live timestamps were filled from session_archives.created_at. That
    # writer's zone-less format is explicitly UTC; other legacy values are not
    # assigned a timezone here. Preserve the database's original evidence.
    if (isinstance(value, str) and basis == 'archive_fallback'
            and re.fullmatch(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?', value)):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc).isoformat()
        except (ValueError, TypeError):
            pass
    return value


class WorkspaceHistoryReader(PgHistoryCandidateReader):
    """Use only verified native metadata; never infer a folder from a project label."""

    def __init__(self, *args: Any, date_from: str = '', date_to: str = '', **kwargs: Any) -> None:
        self._dates = HistoryDateRange(date_from, date_to)
        super().__init__(*args, **kwargs)

    def _blocks(self, *, include_workspace_trash: bool = False, include_all_trash: bool = False, include_memberships: bool = False, apply_dates: bool = True, focus_block: str | None = None, only_block_ids: list[str] | None = None) -> list[dict[str, Any]]:
        if only_block_ids is not None and not only_block_ids:
            return []
        visibility = 'TRUE' if include_all_trash else _LEGACY_VISIBLE_BLOCK_SQL if include_workspace_trash else _VISIBLE_BLOCK_SQL
        with self._cfg.connect(self._dbname, role_kind='reader') as conn:
            focus_filter = ''
            params = [BLOCK_INDEX_PREFIX, FOLDER_INDEX_PREFIX]
            if only_block_ids is not None:
                focus_filter += ' AND b.block_id = ANY(%s)'
                params.append(list(only_block_ids))
            if focus_block is not None:
                focus = conn.execute(
                    'SELECT b.native_session_id,m.value FROM em_history.blocks b '
                    'LEFT JOIN em_history.candidate_meta m ON m.key=%s || b.block_id '
                    f'WHERE b.block_id=%s AND {visibility}', (BLOCK_INDEX_PREFIX, focus_block),
                ).fetchone()
                if not focus:
                    return []
                try:
                    metadata = json.loads(focus[1] or '{}')
                except (ValueError, TypeError):
                    metadata = {}
                metadata = metadata if isinstance(metadata, dict) else {}
                native_id = metadata.get('native_session_id') or focus[0] or ''
                related = [s for s in (focus[0], native_id, metadata.get('parent_session_id')) if isinstance(s, str) and s]
                # Include duplicate native IDs so the normal ambiguity and device
                # tests still apply. Only this family's metadata crosses the wire.
                parsed = "(CASE WHEN pg_input_is_valid(m.value,'jsonb') THEN m.value::jsonb END)"
                focus_filter = (
                    " AND (b.block_id=%s OR (b.adapter='codex' AND (b.native_session_id=ANY(%s) "
                    f"OR {parsed}->>'native_session_id'=ANY(%s) "
                    f"OR NULLIF({parsed}->>'parent_session_id','')=%s)))"
                )
                params.extend((focus_block, related, related, native_id))
            rows = conn.execute(
                'SELECT b.block_id,b.title,b.adapter,b.message_count,b.turn_count,'
                'b.observed_first_at,b.observed_last_at,b.attachment_recovered,m.value,f.value,'
                'b.source_archive_ids,b.block_sha256,b.kind,b.native_session_id,b.native_device_id '
                'FROM em_history.blocks b '
                'LEFT JOIN em_history.candidate_meta m ON m.key = %s || b.block_id '
                'LEFT JOIN em_history.candidate_meta f ON f.key = %s || b.block_id '
                f'WHERE {visibility}{focus_filter} ORDER BY b.observed_last_at DESC,b.block_id',
                params,
            ).fetchall()
        result = []
        by_thread = {}
        forks = []
        for row in rows:
            try:
                metadata = json.loads(row[8] or '{}')
            except (ValueError, TypeError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            path = normalize_workspace_path(metadata.get('workspace_path'))
            key = workspace_key(path)
            reason = str(metadata.get('reason') or 'unknown')
            current = metadata.get('source_archive_ids') == row[10] and metadata.get('block_sha256') == row[11]
            native = metadata if current and metadata.get('version') == 1 and row[2] == 'codex' else {}
            if native.get('reason') == 'subagent_session' or native.get('thread_kind') == 'subagent':
                continue
            if (metadata.get('version') != 1 or reason != 'verified'
                    or not key or row[9] != key
                    or not current):
                path, key = '', ''
                if reason == 'verified':
                    reason = 'index_stale' if not current else 'invalid_workspace_index'
            time_basis = 'archive_fallback' if row[2] == 'dsh' and row[12] == 'live_session' else 'recorded'
            block = {
                'block_id': str(row[0]), 'title': row[1], 'adapter': row[2],
                'message_count': int(row[3] or 0), 'turn_count': int(row[4] or 0),
                'observed_first_at': _response_time(row[5], time_basis),
                'observed_last_at': _response_time(row[6], time_basis), 'time_basis': time_basis,
                'attachment_count': int(row[7] or 0),
                'workspace_path': path, 'projects': [key] if key else [],
                'workspace_reason': 'verified' if key else reason,
                'native_session_id': str(native.get('native_session_id') or row[13] or ''),
                'thread_kind': native.get('thread_kind') or 'unknown',
                'parent_session_id': native.get('parent_session_id') or '',
                'fork_parent_ordinal_exclusive': native.get('fork_parent_ordinal_exclusive'),
                'parent_block_id': '', 'child_blocks': [],
            }
            result.append(block)
            device = native.get('native_device_id') or row[14]
            if device and block['native_session_id'] and row[2] == 'codex' and reason not in (
                    'session_mismatch', 'device_mismatch', 'conflicting_thread_metadata'):
                by_thread.setdefault((device, block['native_session_id']), []).append(block)
                if block['thread_kind'] == 'fork' and block['parent_session_id']:
                    forks.append((device, block))
        # Link only visible, unambiguous blocks from the same user's database
        # and source device. Multiple stored portions of a parent remain intact.
        for device, child in forks:
            parents = by_thread.get((device, child['parent_session_id']), [])
            if len(parents) == 1:
                parent = parents[0]
                child['parent_block_id'] = parent['block_id']
                parent['child_blocks'].append({'block_id': child['block_id'], 'title': child['title']})
        if result:
            by_id = {b['block_id']: b for b in result}
            for b in result:
                nsid = str(b.get('native_session_id') or '').strip()
                b['session_ids'] = [nsid] if nsid else []
            with self._cfg.connect(self._dbname, role_kind='reader') as conn:
                if include_memberships:
                    memberships = conn.execute('SELECT block_id,project FROM em_history.block_projects WHERE block_id = ANY(%s)', (list(by_id),)).fetchall()
                    for bid, project in memberships:
                        by_id[bid].setdefault('legacy_projects', []).append(project)
                src_rows = conn.execute(
                    'SELECT block_id, native_session_id, external_session_id FROM em_history.sources WHERE block_id = ANY(%s)',
                    (list(by_id),),
                ).fetchall()
                for bid, s_native, s_ext in src_rows:
                    blk = by_id.get(str(bid))
                    if blk is None:
                        continue
                    sids = blk['session_ids']
                    for raw_sid in (s_native, s_ext):
                        val = str(raw_sid or '').strip()
                        if val and val not in sids:
                            sids.append(val)
        return [b for b in result if not apply_dates or self._dates.includes(b['observed_last_at'])]

    @staticmethod
    def _group(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        projects: dict[str, dict[str, Any]] = {}
        for block in blocks:
            if not block['projects']:
                continue
            key = block['projects'][0]
            project = projects.setdefault(key, {
                'project': key, 'display_name': workspace_name(block['workspace_path']),
                'workspace_path': block['workspace_path'], 'status': 'active',
                'block_count': 0, 'message_count': 0, 'turn_count': 0, 'attachment_count': 0,
                'first_at': block['observed_first_at'], 'last_at': block['observed_last_at'],
                'summary': '按会话记录中的实际工作文件夹归组。',
            })
            project['block_count'] += 1
            for field in ('message_count', 'turn_count', 'attachment_count'):
                project[field] += block[field]
            first, last = block['observed_first_at'], block['observed_last_at']
            if first and (not project['first_at'] or first < project['first_at']):
                project['first_at'] = first
            if last and (not project['last_at'] or last > project['last_at']):
                project['last_at'] = last
        return sorted(projects.values(), key=lambda p: (str(p['last_at'] or ''), p['project']), reverse=True)

    def projects(self) -> dict[str, Any]:
        all_blocks = self._blocks(apply_dates=False)
        blocks = [b for b in all_blocks if self._dates.includes(b['observed_last_at'])]
        groups = self._group(all_blocks)
        matches = {p['project']: p for p in self._group(blocks)}
        for group in groups:
            for field in ('block_count', 'message_count', 'turn_count', 'attachment_count'):
                group['total_' + field] = group[field]
                group[field] = matches.get(group['project'], {}).get(field, 0)
        return {
            'ok': True, 'grouping': 'workspace', 'projects': groups,
            'unassigned_count': sum(not b['projects'] for b in blocks),
            'total_unassigned_count': sum(not b['projects'] for b in all_blocks),
        }

    def unassigned(self) -> dict[str, Any]:
        return {'ok': True, 'grouping': 'workspace', 'blocks': [b for b in self._blocks() if not b['projects']]}

    def project_overview(self, project: str) -> dict[str, Any]:
        key = unquote(project)
        all_blocks = [b for b in self._blocks(apply_dates=False) if b['projects'] == [key]]
        blocks = [b for b in all_blocks if self._dates.includes(b['observed_last_at'])]
        groups = self._group(all_blocks)
        if not groups:
            return {'ok': False, 'error': 'project_not_found'}
        group = groups[0]
        matched = self._group(blocks)
        for field in ('block_count', 'message_count', 'turn_count', 'attachment_count'):
            group['total_' + field] = group[field]
            group[field] = matched[0][field] if matched else 0
        return {'ok': True, 'grouping': 'workspace', **group, 'blocks': blocks}

    def block_page(self, block_id: str) -> dict[str, Any]:
        result = super().block_page(block_id)
        if result.get('ok'):
            block = next((b for b in self._blocks(apply_dates=False, focus_block=unquote(block_id)) if b['block_id'] == unquote(block_id)), None)
            if block is None:
                return {'ok': False, 'error': 'block_not_found'}
            result['block'].update({field: block[field] for field in (*_THREAD_FIELDS, 'projects', 'workspace_path', 'workspace_reason', 'observed_first_at', 'observed_last_at', 'time_basis')})
            for message in result['messages']:
                message['time_basis'] = block['time_basis']
                message['recorded_at'] = _response_time(message['recorded_at'], block['time_basis'])
        return result

    def block_turn_page(self, block_id: str, *, offset: int = 0, limit: int = 50,
                        tail: bool = False, expected_revision: str | None = None) -> dict[str, Any]:
        result = super().block_turn_page(block_id, offset=offset, limit=limit, tail=tail, expected_revision=expected_revision)
        if result.get('ok'):
            block = next((b for b in self._blocks(apply_dates=False, focus_block=unquote(block_id)) if b['block_id'] == unquote(block_id)), None)
            if block is None:
                return {'ok': False, 'error': 'block_not_found'}
            result['time_basis'] = block['time_basis']
            result.update({field: block[field] for field in _THREAD_FIELDS})
            merged_sids: list[str] = []
            for raw_sid in (*(result.get('session_ids') or ()), *(block.get('session_ids') or ()), block.get('native_session_id') or ''):
                val = str(raw_sid or '').strip()
                if val and val not in merged_sids:
                    merged_sids.append(val)
            result['session_ids'] = merged_sids
            for message in result['messages']:
                message['time_basis'] = block['time_basis']
                message['recorded_at'] = _response_time(message['recorded_at'], block['time_basis'])
        return result

    def hybrid_search(self, query: str, *, query_vec=None, project=None, limit=20, scope=''):
        if scope not in ('', 'projects', 'unassigned'):
            raise ValueError('invalid_workspace_search_scope')
        if not project and scope == '' and not self._dates.enabled:
            hits = super().hybrid_search(query, query_vec=query_vec, limit=max(limit * 2, 40), block_ids=None)
            if not hits:
                return []
            by_id = {b['block_id']: b for b in self._blocks(apply_dates=False, only_block_ids=[h['block_id'] for h in hits])}
            enriched = []
            for hit in hits:
                block = by_id.get(hit['block_id'])
                if block is None:
                    continue
                hit.update({field: block[field] for field in (*_THREAD_FIELDS, 'session_ids', 'projects', 'workspace_path', 'workspace_reason',
                    'observed_first_at', 'observed_last_at', 'turn_count', 'message_count', 'time_basis')})
                enriched.append(hit)
                if len(enriched) >= limit:
                    break
            return enriched
        blocks = self._blocks()
        if scope == 'unassigned':
            blocks = [b for b in blocks if not b['projects']]
        if project:
            blocks = [b for b in blocks if b['projects'] == [project]]
        by_id = {b['block_id']: b for b in blocks}
        hits = super().hybrid_search(query, query_vec=query_vec, limit=limit, block_ids=list(by_id))
        for hit in hits:
            block = by_id[hit['block_id']]
            hit.update({field: block[field] for field in (*_THREAD_FIELDS, 'session_ids', 'projects', 'workspace_path', 'workspace_reason',
                'observed_first_at', 'observed_last_at', 'turn_count', 'message_count', 'time_basis')})
        return hits

    def manage(self, action: str, *, kind='block', project='', key='', title='', request_id=''):
        if action.strip().lower() == 'trash':
            result = super().manage('trash')
            needs_memberships = any(it['kind'] in ('project', 'project_block') for it in result['items'])
            blocks = self._blocks(include_all_trash=True, include_memberships=needs_memberships, apply_dates=False)
            by_id, by_workspace, by_project = {}, {}, {}
            for block in blocks:
                by_id[block['block_id']] = block
                for folder in block['projects']:
                    by_workspace.setdefault(folder, []).append(block)
                for project in block.get('legacy_projects', []):
                    by_project.setdefault(project, []).append(block)
            items = []
            for item in result['items']:
                kind, key = item['kind'], item['key']
                if kind == 'workspace':
                    group_blocks = by_workspace.get(key, [])
                elif kind == 'project':
                    group_blocks = by_project.get(item.get('project') or key, [])
                else:
                    block = by_id.get(key)
                    group_blocks = [block] if block and (kind != 'project_block' or item.get('project') in block.get('legacy_projects', [])) else []
                matches = [b for b in group_blocks if self._dates.includes(b['observed_last_at'])]
                if self._dates.enabled and not matches:
                    continue
                item['total_block_count'] = len(group_blocks)
                item['block_count'] = len(matches)
                item['workspace_path'] = group_blocks[0]['workspace_path'] if group_blocks and kind == 'workspace' else ''
                if group_blocks:
                    item['last_at'] = max((b['observed_last_at'] or '' for b in group_blocks))
                    item['first_at'] = min((b['observed_first_at'] or '' for b in group_blocks))
                    for field in ('message_count', 'turn_count', 'attachment_count'):
                        item['total_' + field] = sum(b[field] for b in group_blocks)
                        item[field] = sum(b[field] for b in matches)
                items.append(item)
            result['items'] = items
            return result
        if kind == 'workspace' and action.strip().lower() != 'trash':
            if not _KEY_RE.fullmatch(key) or project != key:
                raise ValueError('invalid_workspace_key')
            if action.strip().lower() == 'delete':
                blocks = self._blocks(include_workspace_trash=True, apply_dates=False)
                if not any(b['projects'] == [key] for b in blocks):
                    raise ValueError('workspace_not_found')
        return super().manage(action, kind=kind, project=project, key=key, title=title, request_id=request_id)
