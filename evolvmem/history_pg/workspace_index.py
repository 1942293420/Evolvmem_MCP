"""Verified workspace metadata index; never changes business project attribution.

Run out of the HTTP request path. Only native metadata and recovery source cwd
are considered; conversation text, assistant claims and project aliases are not.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path
import time
from typing import Any

from evolvmem.history_pg.archive_native import ArchiveReadError, ArchiveSource, archive_path, open_native_archive
from evolvmem.history_pg.native_projection import METADATA, iter_records
from evolvmem.history_pg.codex_history import CodexThreadHistory
from evolvmem.history_pg.config import load_pg_history_config
from evolvmem.history_pg.workspace_paths import normalize_workspace_path, workspace_key

BLOCK_PREFIX = 'workspace_projection:v1:block:'
FOLDER_PREFIX = 'workspace_projection:v1:folder:'
AGENT_PREFIX = 'workspace_projection:v1:agent:'
SOURCE_PREFIX = 'workspace_projection:v1:archive:'
MAX_METADATA_BYTES = 256 * 1024 * 1024
INDEXER_VERSION = 4
PASS_SOURCE_LIMIT = 8
PASS_BYTES = 256 * 1024 * 1024
PASS_SECONDS = 30
STABLE_REASONS = {'verified', 'workspace_unknown', 'mixed_workspace', 'subagent_session',
                  'session_mismatch', 'conflicting_thread_metadata', 'unsupported_adapter'}


def _envelope_ids(envelope):
    source = envelope.get('source')
    return (envelope.get('session_id'), source.get('session_id') if isinstance(source, dict) else None)


def extract_workspace_metadata(raw: bytes, adapter: str, expected_session_id: str = '') -> dict[str, Any]:
    """Read explicit Codex session/turn metadata, never paths quoted in messages."""
    if adapter != 'codex':
        return {'workspace_path': '', 'reason': 'unsupported_adapter'}
    envelope_ids = ()
    # Old encrypted archives contain a JSON envelope around the native JSONL.
    stripped = raw.strip()
    if stripped.startswith(b'{') and b'\n' not in stripped:
        try:
            envelope = json.loads(stripped)
        except (ValueError, UnicodeError):
            return {'workspace_path': '', 'reason': 'invalid_metadata'}
        if isinstance(envelope, dict) and isinstance(envelope.get('transcript'), str):
            envelope_ids = _envelope_ids(envelope)
            raw = envelope['transcript'].encode('utf-8')
    history = CodexThreadHistory(expected_session_id, envelope_ids)
    for line in io.BytesIO(raw):
        if not any(marker in line for marker in (b'"session_meta"', b'"turn_context"', b'"thread_settings_applied"')):
            continue
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        history.observe(row)
    return history.metadata()


def _json_ids(value: str) -> list[int]:
    try:
        arr = json.loads(value or '[]')
        return sorted({int(i) for i in arr if str(i).isdigit()}) if isinstance(arr, list) else []
    except (ValueError, TypeError):
        return []


def _load_inputs(conn, block_ids=None):
    sql = 'SELECT block_id,adapter,native_session_id,native_device_id,source_archive_ids,block_sha256 FROM em_history.blocks'
    rows = conn.execute(sql + (' WHERE block_id = ANY(%s)' if block_ids is not None else ''), (list(block_ids),) if block_ids is not None else ()).fetchall()
    blocks = {r[0]: {'block_id': r[0], 'adapter': r[1], 'session_id': r[2], 'device_id': r[3], 'source_ids_raw': r[4], 'block_sha256': r[5], 'archive_ids': _json_ids(r[4]), 'recovery': []} for r in rows}
    if not blocks:
        return blocks, {}
    for bid, aid in conn.execute('SELECT block_id,archive_id FROM em_history.sources WHERE block_id = ANY(%s)', (list(blocks),)).fetchall():
        blocks[bid]['archive_ids'].append(int(aid))
    for bid, adapter, cwd, sha, source_path in conn.execute('SELECT block_id,adapter,cwd,source_sha256,source_path FROM em_history.recovery_sources WHERE block_id = ANY(%s)', (list(blocks),)).fetchall():
        blocks[bid]['recovery'].append([adapter, cwd, sha, source_path])
    ids = sorted({i for b in blocks.values() for i in b['archive_ids']})
    archives = {}
    if ids:
        for r in conn.execute('SELECT a.id,a.adapter,a.payload_path,a.payload_sha256,a.state,a.device_id,a.external_session_id,s.manifest_sha256,s.content_sha256,s.logical_bytes FROM em_runtime.session_archives a LEFT JOIN em_runtime.session_archive_storage s ON s.archive_id=a.id WHERE a.id = ANY(%s)', (ids,)).fetchall():
            archives[int(r[0])] = dict(zip(('id','adapter','path','sha256','state','device_id','external_id','manifest_sha256','content_sha256','logical_bytes'), r))
    for b in blocks.values():
        b['archive_ids'] = sorted(set(b['archive_ids']))
        b['recovery'].sort(key=str)
    return blocks, archives


def _source(a):
    return ArchiveSource(a['id'], a['path'], a['sha256'], a.get('manifest_sha256') or '',
                         a.get('content_sha256') or '', a.get('logical_bytes'))


def _evidence(block, archives, data_dir, cas_root, namespace):
    evidence = {}
    for aid in block['archive_ids']:
        a = archives.get(aid)
        stat = None
        if a:
            try:
                st = archive_path(_source(a), data_dir=data_dir, cas_root=cas_root, namespace=namespace).stat()
                stat = [st.st_size, st.st_mtime_ns]
            except (OSError, ValueError):
                pass
        evidence[aid] = [a, stat]
    return evidence


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _fingerprint(block, evidence, version=INDEXER_VERSION):
    return _digest([version, block, list(evidence.values())])


def _previous_fingerprint_matches(previous, block, evidence, data_dir):
    # v3 computed the same reviewed workspace relationships. Accept an existing
    # completed result only while all receipts, disk stamps and scoped paths match.
    if previous.get('version') != 1 or previous.get('reason') not in STABLE_REASONS:
        return False
    observed = {row.get('archive_id'): row.get('reason') for row in previous.get('source_evidence', [])
                if isinstance(row, dict)}
    for aid, (archive, stamp) in evidence.items():
        if not stamp or not archive or archive['state'] != 'available':
            return False
        if archive['adapter'] != 'codex':
            continue
        path = Path(archive['path'])
        if path.suffix in ('.gz', '.evm3'):
            return False
        if path.suffix == '.bin':
            if path.parent not in (Path('session_archives'), data_dir / 'session_archives'):
                return False
        elif observed.get(aid) in (None, 'workspace_unknown'):
            # The old plaintext parser could report unknown for a gzip source
            # without a .gz suffix. Reopen ambiguous rows with the current reader.
            return False
    return previous.get('fingerprint') == _fingerprint(block, evidence, 3)


def _same_verified_sources(previous, block, archives):
    if (previous.get('version') != 1 or previous.get('reason') != 'verified'
            or previous.get('block_sha256') != block['block_sha256']
            or previous.get('source_archive_ids') != block['source_ids_raw']):
        return False
    evidence = previous.get('source_evidence') or []
    original = {s['archive_id']: s.get('payload_sha256') for s in evidence if isinstance(s, dict) and 'archive_id' in s}
    if not original or any(aid not in archives for aid in block['archive_ids']):
        return False
    current = {aid: archives[aid]['sha256'] for aid in block['archive_ids']}
    recovery = {s.get('source_sha256') for s in evidence if isinstance(s, dict) and s.get('kind') == 'recovery_cwd'}
    return original == current and recovery == {sha for adapter, cwd, sha, _ in block['recovery']
                                                 if adapter == block['adapter'] and normalize_workspace_path(cwd)}


def _archive_metadata(a, data_dir, cas_root, namespace, session_id):
    if a['adapter'] != 'codex':
        return {'workspace_path': '', 'reason': 'unsupported_adapter'}
    if a['state'] != 'available':
        return {'workspace_path': '', 'reason': 'archive_unavailable'}
    try:
        with open_native_archive(_source(a), data_dir=data_dir, cas_root=cas_root,
                                 namespace=namespace, session_id=session_id) as native:
            history = CodexThreadHistory(session_id)
            for _, _, _, row in iter_records(native, METADATA):
                history.observe(row)
            return history.metadata()
    except ArchiveReadError as exc:
        reason = 'archive_unreadable' if exc.reason == 'missing_cas_payload' else exc.reason
        return {'workspace_path': '', 'reason': reason}
    except (OSError, ValueError, TypeError):
        return {'workspace_path': '', 'reason': 'archive_verification_failed'}


class _SourceMetadata:
    """Checkpoint each verified input independently of the block's current head."""

    def __init__(self, cfg, dbname, data_dir, apply, force, limit):
        self.cfg, self.dbname, self.data_dir = cfg, dbname, data_dir
        self.apply, self.force, self.limit = apply, force, limit
        self.cache = {}
        self.reads = self.bytes = 0
        self.deadline = time.monotonic() + PASS_SECONDS

    def keys(self, block):
        session = hashlib.sha256(block['session_id'].encode()).hexdigest()
        keys = {aid: SOURCE_PREFIX + str(aid) + ':' + session for aid in block['archive_ids']}
        missing = [key for key in keys.values() if key not in self.cache]
        if missing and not self.force:
            with self.cfg.connect(self.dbname, role_kind='reader') as conn:
                rows = conn.execute('SELECT key,value FROM em_history.candidate_meta WHERE key = ANY(%s)',
                                    (missing,)).fetchall()
            for key, value in rows:
                self.cache[key] = json.loads(value)
        return keys

    def get(self, key, archive, stamp, sid):
        fingerprint = _digest([INDEXER_VERSION, archive, stamp, sid])
        receipt = self.cache.get(key) or {}
        meta = receipt.get('metadata') or {}
        if (receipt.get('fingerprint') == fingerprint and
                (meta.get('reason') in STABLE_REASONS or time.time() - receipt.get('checked_at', 0) < 300)):
            return meta
        expensive = bool(stamp and archive['adapter'] == 'codex' and archive['state'] == 'available')
        if expensive:
            size = archive.get('logical_bytes') or stamp[0]
            if self.limit is not None and self.reads and (
                    self.reads >= self.limit or self.bytes + size > PASS_BYTES or time.monotonic() >= self.deadline):
                return None
            # Always permit one complete source, even if it exceeds the pass byte target.
            self.reads += 1
            self.bytes += size
        meta = _archive_metadata(archive, self.data_dir, self.cfg.cas_root, self.dbname, sid)
        value = {'fingerprint': fingerprint, 'metadata': meta, 'checked_at': time.time()}
        self.cache[key] = value
        if self.apply and expensive:
            with self.cfg.connect(self.dbname, role_kind='writer') as conn:
                conn.execute('INSERT INTO em_history.candidate_meta(key,value) VALUES (%s,%s) '
                             'ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value',
                             (key, json.dumps(value, ensure_ascii=False)))
                conn.commit()
        return meta


def index_history_workspaces(cfg, dbname, *, apply=False, data_dir=None, block_ids=None, force=False,
                             max_source_reads=None):
    data_dir = Path(data_dir or os.environ.get('EVOLVMEM_DATA_DIR') or '~/.claude/evolvmem').expanduser().resolve()
    with cfg.connect(dbname, role_kind='reader') as conn:
        blocks, archives = _load_inputs(conn, block_ids)
        old = dict(conn.execute("SELECT key,value FROM em_history.candidate_meta WHERE key LIKE 'workspace_projection:v1:block:%%'").fetchall())
    stats = Counter(total=len(blocks), written=0, unchanged=0, verified=0, unknown=0, raced=0,
                    retained_verified=0, deferred=0)
    reasons = Counter()
    if max_source_reads is None and apply and block_ids is None and not force:
        max_source_reads = PASS_SOURCE_LIMIT
    sources = _SourceMetadata(cfg, dbname, data_dir, apply, force, max_source_reads)
    for bid, b in blocks.items():
        receipt = _evidence(b, archives, data_dir, cfg.cas_root, dbname)
        fp = _fingerprint(b, receipt)
        try:
            previous = json.loads(old.get(BLOCK_PREFIX + bid, '{}'))
        except ValueError:
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        unavailable = {'archive_unavailable', 'missing_archive_key', 'archive_unreadable', 'workspace_temp_space_low', 'metadata_byte_budget'}
        transient = unavailable | {'missing_archive',
            'archive_verification_failed','archive_hash_mismatch','archive_manifest_mismatch','archive_storage_mismatch'}
        indexed_at = previous.get('indexed_at', 0)
        if not isinstance(indexed_at, (int, float)):
            indexed_at = 0
        retry_due = previous.get('reason') in transient and time.time() - indexed_at >= 300
        if not force and not retry_due and (previous.get('fingerprint') == fp
                                          or _previous_fingerprint_matches(previous, b, receipt, data_dir)):
            stats['unchanged'] += 1
            stats['verified' if previous.get('reason') == 'verified' else 'unknown'] += 1
            reasons[previous.get('reason') or 'workspace_unknown'] += 1
            continue
        paths = {}
        errors = []
        evidence = []
        threads = set()
        deferred = False
        keys = sources.keys(b)
        devices = {b['device_id']} if b['device_id'] else set()
        for adapter, cwd, sha, source_path in b['recovery']:
            p = normalize_workspace_path(cwd)
            if p and adapter == b['adapter']:
                paths[workspace_key(p)] = p
                evidence.append({'kind': 'recovery_cwd', 'source_sha256': sha})
        for aid in b['archive_ids']:
            a = archives.get(aid)
            if not a:
                errors.append('missing_archive')
                continue
            if a['adapter'] != b['adapter']:
                errors.append('adapter_mismatch')
                continue
            meta = sources.get(keys[aid], a, receipt[aid][1], b['session_id'])
            if meta is None:
                deferred = True
                break
            nids = meta.get('native_ids') or []
            if b['session_id'] and nids and nids != [b['session_id']]:
                errors.append('session_mismatch')
                continue
            if b['device_id'] and a['device_id'] and b['device_id'] != a['device_id']:
                errors.append('device_mismatch')
                continue
            if a['device_id']:
                devices.add(a['device_id'])
            if meta.get('native_session_id') and meta['reason'] in ('verified', 'workspace_unknown', 'mixed_workspace', 'subagent_session'):
                threads.add((meta['native_session_id'], meta['thread_kind'], meta['parent_session_id'], meta['fork_parent_ordinal_exclusive']))
            if meta['reason'] not in ('verified','unsupported_adapter','workspace_unknown'):
                errors.append(meta['reason'])
            p = meta.get('workspace_path')
            if p:
                paths[workspace_key(p)] = p
            evidence.append({'kind': 'native_metadata', 'archive_id': aid, 'payload_sha256': a['sha256'], 'reason': meta['reason']})
        if deferred:
            stats['deferred'] += 1
            continue
        if len(threads) > 1 or len(devices) > 1:
            errors.insert(0, 'conflicting_thread_metadata')
        reason = errors[0] if errors else 'mixed_workspace' if len(paths) > 1 else 'verified' if paths else 'workspace_unknown'
        if errors and set(errors).issubset(unavailable) and _same_verified_sources(previous, b, archives):
            stats['retained_verified'] += 1
            stats['unknown'] += 1
            reasons[reason] += 1
            continue
        path = next(iter(paths.values())) if reason == 'verified' else ''
        result = {'version': 1, 'workspace_path': path, 'reason': reason, 'fingerprint': fp, 'source_evidence': evidence,
            'block_sha256': b['block_sha256'], 'source_archive_ids': b['source_ids_raw'], 'indexed_at': time.time()}
        if len(threads) == 1 and reason in ('verified', 'workspace_unknown', 'mixed_workspace', 'subagent_session'):
            sid, kind, parent, ordinal = next(iter(threads))
            result.update(native_session_id=sid, native_device_id=next(iter(devices), ''), thread_kind=kind,
                          parent_session_id=parent, fork_parent_ordinal_exclusive=ordinal)
        stats['verified' if path else 'unknown'] += 1
        reasons[reason] += 1
        if apply:
            with cfg.connect(dbname, role_kind='writer') as conn:
                latest, latest_archives = _load_inputs(conn, [bid])
                if bid not in latest or _fingerprint(
                        latest[bid], _evidence(latest[bid], latest_archives, data_dir, cfg.cas_root, dbname)) != fp:
                    stats['raced'] += 1
                    continue
                with conn.cursor() as cur:
                    projection = [(BLOCK_PREFIX + bid, json.dumps(result, ensure_ascii=False, sort_keys=True)),
                                  (FOLDER_PREFIX + bid, workspace_key(path) if path else '')]
                    if result.get('thread_kind') == 'subagent':
                        projection.append((AGENT_PREFIX + bid, b['block_sha256'] + ':' + b['source_ids_raw']))
                    else:
                        cur.execute('DELETE FROM em_history.candidate_meta WHERE key=%s', (AGENT_PREFIX + bid,))
                    cur.executemany('INSERT INTO em_history.candidate_meta(key,value) VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value',
                                    projection)
                conn.commit()
            stats['written'] += 1
    return {**stats, 'source_reads': sources.reads, 'source_input_bytes': sources.bytes, 'reasons': dict(reasons)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--owner', required=True, help='Configured history owner; never infer from a hostname')
    parser.add_argument('--apply', action='store_true', help='Write only workspace projection metadata')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--block-id', action='append', help='Limit the check to this block (repeatable)')
    args = parser.parse_args()
    cfg = load_pg_history_config()
    out = index_history_workspaces(cfg, cfg.resolve_user_history_db(args.owner), apply=args.apply, force=args.force,
                                   data_dir=args.data_dir, block_ids=args.block_id)
    print(json.dumps({'owner': args.owner, 'applied': args.apply, **out}, sort_keys=True))


if __name__ == '__main__':
    main()
