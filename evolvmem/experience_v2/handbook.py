"""Deterministic personal project handbook compiler and confirmed publication journal."""
from __future__ import annotations

import difflib
import json
import os
import re
import sys

from .handbook_files import (
    FILENAMES, MAX_FILE_BYTES, HandbookError, digest, project_directory, read_file,
    replace_file, valid_directory,
)

START = '<!-- EVOLVMEM:MANAGED:START -->'
END = '<!-- EVOLVMEM:MANAGED:END -->'
TOKEN_LIMIT = 1500
MIN_SUCCESSFUL_SESSIONS = 2
PROJECT = "coalesce(nullif(btrim(scope->>'project'),''),nullif(btrim(scope->>'repo'),''))"
ACTIVE = """status='active' AND deleted_at IS NULL
    AND (valid_from IS NULL OR valid_from<=now()) AND (valid_until IS NULL OR valid_until>now())"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def configured_targets():
    try:
        rows = json.loads(os.environ.get('EVOLVMEM_HANDBOOK_TARGETS', '[]'))
        if not isinstance(rows, list):
            raise ValueError
        targets = {}
        for row in rows:
            owner, project, directory = (row[k] for k in ('owner_id', 'project', 'directory'))
            if (not all(isinstance(v, str) and v and v == v.strip() for v in (owner, project))
                    or not valid_directory(directory) or directory in targets.values()
                    or (owner, project) in targets):
                raise ValueError
            targets[owner, project] = directory
        return targets
    except (ValueError, KeyError, TypeError):
        raise HandbookError('handbook_invalid_configuration', 503) from None


def targets_for(db, owner):
    try:
        targets = configured_targets()
    except HandbookError as exc:
        return {'projects': [], 'error': exc.code}
    projects = {p: d for (o, p), d in targets.items() if o == owner and sys.platform == 'linux'}
    scopes = db.execute(f"""SELECT {PROJECT},count(*) FROM experience_notes
        WHERE owner_id=%s AND {ACTIVE} GROUP BY 1""", (owner,)).fetchall()
    return {'projects': [{'project': p, 'directory': d} for p, d in sorted(projects.items())],
            'filenames': list(FILENAMES),
            'unconfigured_projects': sum(1 for p, _ in scopes if p and p not in projects),
            'unscoped_notes': sum(n for p, n in scopes if not p)}


def eligible_sources(db, owner, project):
    from .confidence import VERIFIED_USAGE

    rows = db.execute(f"""
        WITH notes AS MATERIALIZED (
            SELECT id,owner_id,kind,origin,reusable_experience,scope,revision,pinned,importance,proposal_uid
            FROM experience_notes WHERE owner_id=%s AND {ACTIVE}
              AND {PROJECT}=%s AND jsonb_typeof(scope)='object'
              AND (nullif(btrim(scope->>'repo'),'') IS NULL OR btrim(scope->>'repo')=%s)
              AND coalesce(scope->>'library','') NOT IN ('public','shared_public')
              AND NOT (evidence @> '[{{"library":"public"}}]' OR evidence @> '[{{"library":"shared_public"}}]')
        ), votes AS (
            SELECT DISTINCT ON (i.item_uid,i.session_id) i.item_uid,i.id,i.session_id,
                i.usage_result->>'outcome' AS outcome,i.usage_result->'source'->>'archive_id' AS archive_id
            FROM retrieval_impressions i JOIN notes n ON i.item_uid=n.id AND i.owner_id=n.owner_id
            WHERE i.recipient_id=%s AND i.project=%s AND {VERIFIED_USAGE}
              AND n.kind IS DISTINCT FROM 'habit' AND NOT EXISTS (
                SELECT 1 FROM experience_events e WHERE e.owner_id=n.owner_id AND e.note_id=n.id
                  AND e.action IN ('wake','update','rollback') AND e.created_at>=i.delivered_at)
            ORDER BY i.item_uid,i.session_id,i.delivered_at DESC,i.id DESC
        ), verified AS (
            SELECT item_uid,count(*) FILTER (WHERE outcome='success') AS successes,
                count(*) FILTER (WHERE outcome='failure') AS failures,
                (array_agg(jsonb_build_object('impression_id',id,'archive_id',archive_id)
                    ORDER BY id DESC) FILTER (WHERE outcome='success'))[1:2] AS proof
            FROM votes GROUP BY item_uid
        ), ranked AS (
            SELECT n.id,n.kind,n.origin,n.reusable_experience,n.scope,n.revision,v.successes,
                v.failures,v.proof,n.proposal_uid,
                row_number() OVER (PARTITION BY coalesce(n.kind='habit',false)
                    ORDER BY n.pinned DESC,v.successes DESC NULLS LAST,n.importance DESC,n.id) AS rank
            FROM notes n LEFT JOIN verified v ON v.item_uid=n.id
            WHERE (n.kind='habit' AND (n.origin='manual' OR EXISTS (
                SELECT 1 FROM review_decisions r WHERE r.owner_id=n.owner_id AND r.reviewer_id=n.owner_id
                  AND r.proposal_uid=n.proposal_uid AND r.user_verdict IN ('accept','edit_accept','rescue'))))
               OR (v.successes >= %s AND v.successes>v.failures)
        )
        SELECT id,kind,origin,reusable_experience,scope,revision,successes,failures,proof,proposal_uid
        FROM ranked ORDER BY rank,CASE WHEN kind='habit' THEN 0 ELSE 1 END,id
        """, (owner, project, project, owner, project, MIN_SUCCESSFUL_SESSIONS)).fetchall()
    return [
        {'id': uid, 'kind': 'habit' if kind == 'habit' else 'experience',
         'basis': ('explicit' if origin == 'manual' else 'confirmed') if kind == 'habit' else 'verified_usage',
         'rule': rule, 'scope': scope, 'revision': revision, 'successes': successes or 0,
         'failures': failures or 0, 'proof': proof or [], 'proposal_uid': proposal}
        for uid, kind, origin, rule, scope, revision, successes, failures, proof, proposal in rows
    ]


def _region(text):
    if START not in text and END not in text:
        return None
    pattern = r'(?m)^' + re.escape(START) + r'\r?\n[\s\S]*?^' + re.escape(END) + r'(\r?\n|\Z)'
    match = re.search(pattern, text)
    if text.count(START) != 1 or text.count(END) != 1 or not match:
        raise HandbookError('handbook_ambiguous_markers', 409)
    return match


def _diff(name, before, after, existed):
    lines = difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile='a/' + name if existed else '/dev/null', tofile='b/' + name, n=2)
    return ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n' for line in lines)


def _preview_id(owner, project, directory, filename, generation, before, after, included):
    return digest(_json([owner, project, directory, filename, generation, before, after, included]).encode('utf-8'))


def compile_draft(file_state, sources, *, owner, project, directory, filename, prior_revision):
    try:
        before = (file_state.data or b'').decode('utf-8')
    except UnicodeDecodeError:
        raise HandbookError('handbook_encoding', 409) from None
    if '\0' in before:
        raise HandbookError('handbook_encoding', 409)
    bom = '\ufeff' if before.startswith('\ufeff') else ''
    text = before[len(bom):]
    region = _region(text)
    first_newline = re.search(r'\r?\n', region.group() if region else text)
    nl = first_newline.group() if first_newline else '\n'
    last_nl = region.group(1) if region else nl
    body = START + nl
    ending = END + last_nl
    included, omitted = [], {'budget': 0, 'invalid_rule': 0}
    for source in sources:
        rule = ' '.join(source['rule'].split())
        conditions = {k: v for k, v in source['scope'].items() if k not in ('project', 'repo')}
        label = '个人习惯' if source['kind'] == 'habit' else '经验'
        line = '- ' + label + ('（适用条件 ' + _json(conditions) + '）' if conditions else '') + ' · ' + rule + nl
        if not rule or START in line or END in line:
            omitted['invalid_rule'] += 1
            continue
        # Each nonempty token of a byte-level tokenizer consumes at least one byte.
        # Include both markers, CR/LF and formatting. Never cut a rule in half.
        if len((body + line + ending).encode('utf-8')) > TOKEN_LIMIT:
            omitted['budget'] += 1
            continue
        body += line
        included.append(source)
    managed = body + ending if included else ''
    if not managed:
        # Missing, ineligible or oversized sources must never erase a previous publication.
        after = before
    elif region:
        after = bom + text[:region.start()] + managed + text[region.end():]
    else:
        after = before + (nl if text and not text.endswith('\n') else '') + managed
    data = after.encode('utf-8')
    if len(data) > MAX_FILE_BYTES:
        raise HandbookError('handbook_file_too_large', 409)
    upper = len(managed.encode('utf-8'))
    if upper > TOKEN_LIMIT:
        raise HandbookError('handbook_budget_exceeded', 409)
    after_hash = digest(data)
    preview_id = _preview_id(owner, project, directory, filename, prior_revision, file_state.sha256,
                             after_hash, included)
    return {'owner_id': owner, 'project': project, 'directory': directory, 'filename': filename,
            'preview_id': preview_id, 'before_sha256': file_state.sha256, 'after_sha256': after_hash,
            'managed': managed, 'sources': included, 'omitted': omitted,
            'preserved_previous': bool(region and not included),
            'token_upper_bound': upper, 'token_limit': TOKEN_LIMIT, 'changed': before != after,
            'diff': _diff(filename, before, after, file_state.data is not None)}, data


_KEY = 'owner_id=%s AND project=%s AND filename=%s'


def _receipt(db, key, *, status=None, preview_id=None):
    column, val = ('status', status) if status else ('preview_id', preview_id)
    row = db.execute(f"""SELECT revision,preview_id,directory,status,before_sha256,after_sha256,
                  octet_length(managed_text),jsonb_array_length(sources),published_at
        FROM handbook_publications WHERE {_KEY} AND {column}=%s ORDER BY revision DESC LIMIT 1""",
        (*key, val)).fetchone()
    if row:
        rev, uid, directory, state, before, after, upper, count, published = row
        return {'revision': rev, 'preview_id': uid, 'directory': directory, 'status': state,
                'before_sha256': before, 'after_sha256': after, 'token_upper_bound': upper,
                'source_count': count, 'published_at': published.isoformat() if published else None}
    return None


def _directory(key):
    owner, project, filename = key
    if not isinstance(project, str) or not project or filename not in FILENAMES:
        raise HandbookError('handbook_invalid_target')
    directory = configured_targets().get((owner, project))
    if directory is None:
        raise HandbookError('handbook_target_unavailable', 403)
    return directory


def _current_draft(db, key, directory, file_state):
    owner, project, filename = key
    last = _receipt(db, key, status='published')
    pending = _receipt(db, key, status='prepared')
    preview, data = compile_draft(file_state, eligible_sources(db, owner, project),
        owner=owner, project=project, directory=directory, filename=filename,
        prior_revision=(pending or last or {}).get('revision', 0))
    if pending and pending['directory'] == directory and pending['before_sha256'] == file_state.sha256:
        original = _preview_id(owner, project, directory, filename, pending['revision'] - 1,
                               file_state.sha256, preview['after_sha256'], preview['sources'])
        if original == pending['preview_id']:
            preview['preview_id'] = original
    if last:
        last['file_matches'] = last['directory'] == directory and last['after_sha256'] == file_state.sha256
    preview['last_publication'] = last
    # If a process stopped after rename, a second explicit confirmation can finish the receipt only.
    preview['awaiting_receipt'] = pending if (pending and pending['directory'] == directory
        and pending['after_sha256'] == file_state.sha256) else None
    return preview, data


def preview(db, owner, project, filename):
    key = (owner, project, filename)
    directory = _directory(key)
    with project_directory(directory) as fd:
        draft, _ = _current_draft(db, key, directory, read_file(fd, filename))
        return draft


def publish(db, owner, project, filename, requested, confirmed):
    if confirmed is not True:
        raise HandbookError('handbook_confirmation_required')
    if not isinstance(requested, str) or not re.fullmatch(r'[0-9a-f]{64}', requested):
        raise HandbookError('handbook_preview_required')
    key = (owner, project, filename)
    directory = _directory(key)
    with project_directory(directory, exclusive=True) as fd:
        file_state = read_file(fd, filename)
        existing = _receipt(db, key, preview_id=requested)
        if existing and (existing['directory'] != directory or existing['status'] == 'superseded'):
            raise HandbookError('handbook_stale_preview', 409)
        if existing and existing['status'] == 'published':
            return {**existing, 'replayed': True, 'file_matches': file_state.sha256 == existing['after_sha256']}

        already_written = existing and existing['after_sha256'] == file_state.sha256
        if not already_written:
            draft, data = _current_draft(db, key, directory, file_state)
            if draft['awaiting_receipt'] or draft['preview_id'] != requested:
                raise HandbookError('handbook_stale_preview', 409)
            if not draft['changed']:
                raise HandbookError('handbook_no_changes', 409)
            if not existing:
                db.execute(f"""UPDATE handbook_publications SET status='superseded'
                    WHERE {_KEY} AND status='prepared'""", key)
                next_revision = db.execute(f"""SELECT coalesce(max(revision),0)+1
                    FROM handbook_publications WHERE {_KEY}""", key).fetchone()[0]
                db.execute("""INSERT INTO handbook_publications(owner_id,project,filename,revision,preview_id,
                    directory,before_sha256,after_sha256,managed_text,sources,status)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,'prepared')""",
                    (*key, next_revision, requested, directory, file_state.sha256, draft['after_sha256'],
                     draft['managed'], _json(draft['sources'])))
                db.commit()
            # An intent may be retried after an interruption. Recheck live sources and the
            # target inside the file lock, keeping the selected note revisions stable through rename.
            if draft['sources']:
                db.execute("""SELECT id FROM experience_notes WHERE owner_id=%s AND id=ANY(%s)
                    ORDER BY id FOR SHARE""", (owner, [src['id'] for src in draft['sources']])).fetchall()
            checked, data = _current_draft(db, key, directory, read_file(fd, filename))
            if checked['preview_id'] != requested:
                raise HandbookError('handbook_stale_preview', 409)
            replace_file(fd, filename, file_state, data)
        else:
            # A previous attempt might have stopped between rename and directory fsync.
            os.fsync(fd)
        db.execute(f"""UPDATE handbook_publications SET status='published',published_at=clock_timestamp()
            WHERE {_KEY} AND preview_id=%s AND status='prepared'""", (*key, requested))
        receipt = _receipt(db, key, preview_id=requested)
        db.commit()  # Hold the directory lock until the read-back receipt becomes durable.
        return {**receipt, 'replayed': bool(already_written), 'file_matches': True}
