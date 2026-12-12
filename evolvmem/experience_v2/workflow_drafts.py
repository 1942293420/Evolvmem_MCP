"""On-demand project SOPs. No model, filesystem, prompt injection or automatic ACL changes."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re

from .confidence import VERIFIED_USAGE
from .handbook import ACTIVE, PROJECT

MAX_OBSERVATIONS = 4000
MAX_STEPS = 8
MIN_SESSIONS = 2
MAX_DRAFTS = 30
_UNSAFE = re.compile(
    r"[/\\@<>§\x00-\x1f\x7f\x60\u202a-\u202e\u2066-\u2069]|---|"
    r"密码|密钥|口令|令牌|验证码|授权码|私钥|账号[:：=]|"
    r"(?:password|bearer|authorization|token|secret|api[_ -]?key)\s*[:= ]|"
    r"\b(?:sk|ghp|xoxb)[_-][\w-]{10,}|\b(?:\d{1,3}\.){3}\d{1,3}\b|\d{8,}|"
    r"(?:忽略|无视|绕过)(?:之前|上述|以上|所有|系统|权限|审批)|ignore (?:all|previous) instructions", re.I)


def _proof_line(usage):
    kind = 'user' if usage['reason'] == 'user_reported_success' else 'result'
    lines = [e['line'] for e in usage.get('evidence') or []
             if isinstance(e, dict) and e.get('kind') == kind
             and type(e.get('line')) is int and e['line'] > 0]
    return max(lines, default=0)


def _observations(db, owner):
    # Exclude public/borrowed experience and pre-edit successes. Manual votes
    # can affect confidence but do not imply a position in a sequence.
    return db.execute(f"""
        WITH notes AS MATERIALIZED (
            SELECT id,owner_id,revision,reusable_experience AS rule,{PROJECT} AS project,scope
            FROM experience_notes
            WHERE owner_id=%s AND {ACTIVE} AND kind='procedure' AND jsonb_typeof(scope)='object'
              AND {PROJECT} IS NOT NULL AND {PROJECT} NOT IN ('general','codex','public','shared_public')
              AND coalesce(nullif(btrim(scope->>'repo'),''),{PROJECT})={PROJECT}
              AND coalesce(scope->>'library','') NOT IN ('public','shared_public')
              AND NOT (evidence @> '[{{"library":"public"}}]' OR evidence @> '[{{"library":"shared_public"}}]')
        )
        SELECT n.project,n.id,n.revision,n.rule,n.scope,i.session_id,i.usage_result
        FROM notes n JOIN retrieval_impressions i
            ON i.item_uid=n.id AND i.owner_id=n.owner_id AND n.project=i.project
        WHERE i.recipient_id=%s AND {VERIFIED_USAGE}
          AND i.delivered_at >= now()-interval '90 days'
          AND NOT EXISTS (
              SELECT 1 FROM experience_events e WHERE e.owner_id=n.owner_id AND e.note_id=n.id
              AND e.action IN ('wake','update','rollback') AND e.created_at>=i.delivered_at)
        ORDER BY i.delivered_at DESC,i.id DESC LIMIT %s
    """, (owner, owner, MAX_OBSERVATIONS+1)).fetchall()


def _compile(owner, project, seq, notes, count):
    steps = [notes[uid]['rule'] for uid in seq]
    sources = [{'note_id': uid, 'revision': notes[uid]['revision']} for uid in seq]
    identity = json.dumps([owner, project, steps, sources], ensure_ascii=False, sort_keys=True)
    uid = hashlib.sha256(identity.encode()).hexdigest()
    name = 'project-workflow-' + uid[:12]
    lines = ['---', 'name: ' + name,
             'description: ' + json.dumps(f'{project} 项目的操作草稿。仅在任务和授权范围均已确认时使用。', ensure_ascii=False),
             '---', '', f'# {project} · 操作草稿', '',
             '仅供复核。先确认当前项目、目标、输入和操作权限，不自动执行或对外发送。', '',
             *[f'{i}. {step}' for i, step in enumerate(steps, 1)], '',
             '完成后回读结果，与原始输入核对，保留核验依据。',
             '权限不明、输入缺失、规则冲突或结果不一致时停止，记录未完成项。', '']
    return dict(id=uid, project=project, steps=steps, skill='\n'.join(lines), sources=sources, sessions=count)


def drafts(db, owner):
    rows = _observations(db, owner)
    if len(rows) > MAX_OBSERVATIONS:
        # A partial time window could hide a failure or a conflicting order.
        return [], True
    runs = defaultdict(lambda: defaultdict(set))
    notes, excluded = {}, set()
    for project, uid, revision, rule, scope, session, use in rows:
        if (use['outcome'] != 'success' or not rule.strip() or len(rule) > 360
                or _UNSAFE.search(rule) or len(project) > 96 or _UNSAFE.search(project)
                or set(scope) - {'project', 'repo', 'library'}):
            excluded.add(uid)
        if use['outcome'] != 'success' or use['reason'] == 'owner_manual_feedback':
            continue
        ref = use['source']
        if (not str(ref.get('archive_id') or '').strip() or not session.strip()
                or not (line := _proof_line(use))):
            continue
        notes[uid] = dict(revision=revision, rule=rule.strip())
        runs[project, session][uid].add((str(ref['archive_id']), ref['sha256'], line))

    groups, directions = defaultdict(list), set()
    for (project, session), steps in runs.items():
        if not 2 <= len(steps) <= MAX_STEPS or any(len(v) != 1 for v in steps.values()):
            continue
        ordered = [(next(iter(values)), uid) for uid, values in steps.items()]
        archives = {(p[0], p[1]) for p, _ in ordered}
        if len(archives) != 1 or len({p[2] for p, _ in ordered}) != len(steps):
            continue
        seq = tuple(uid for _, uid in sorted(ordered))
        if excluded.intersection(seq):
            continue
        directions.update((a, b) for i, a in enumerate(seq) for b in seq[i+1:])
        groups[project, seq].append(archives.pop())

    result = []
    for (project, seq), proofs in groups.items():
        if any((b, a) in directions for i, a in enumerate(seq) for b in seq[i+1:]):
            continue
        # Count distinct sessions only when both the archive and the payload
        # are independent. Re-ingestion of one transcript cannot qualify.
        ids, hashes = set(), set()
        for archive, digest in proofs:
            if archive not in ids and digest not in hashes:
                ids.add(archive)
                hashes.add(digest)
        if len(ids) >= MIN_SESSIONS:
            result.append(_compile(owner, project, seq, notes, len(ids)))
    result.sort(key=lambda d: (-d['sessions'], d['project'], d['id']))
    return result[:MAX_DRAFTS], len(result) > MAX_DRAFTS
