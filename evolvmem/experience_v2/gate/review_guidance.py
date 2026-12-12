"""Use attributable human reasons to check related proposals in the same personal queue."""
from __future__ import annotations

import json
import re
from psycopg.types.json import Jsonb

from evolvmem.experience_v2.hybrid_search import _terms

FIELDS = ('problem', 'solution', 'reusable_experience')
CHECKS = {
    'wrong_scope': '核对适用平台、环境或范围是否写清',
    'weak_evidence': '核对结论是否有可复查的证据',
    'duplicate': '核对是否已存在相同经验',
    'task_log': '核对是否写出了以后还能用的做法',
    'one_off_bug': '核对触发条件能否再次出现',
    'common_knowledge': '核对是否有本项目特有的信息',
    'wrong': '核对相关事实是否已纠正',
}


def _references(conn, owner, uid, proposal):
    track, category, problem, scope, current_solution, current_rule = proposal
    terms = set(_terms(problem))
    if not terms:
        return []
    rows = conn.execute("""
        WITH ranked AS (
            SELECT r.review_id,p.uid,r.user_verdict,r.user_reason,r.note,r.edited_payload,
                   p.problem,p.solution,p.reusable_experience,r.created_at,
                   (SELECT count(*) FROM unnest(%s::text[]) t WHERE strpos(lower(p.problem),t)>0) AS shared,
                   1-(p.embedding <=> q.embedding) AS cosine
            FROM experience_proposals q JOIN review_decisions r
              ON r.owner_id=q.owner_id AND r.source_track=%s AND r.category=%s
            JOIN experience_proposals p ON p.uid=r.proposal_uid AND p.owner_id=r.owner_id
            WHERE q.uid=%s AND q.owner_id=%s AND p.uid<>q.uid
              AND p.category=q.category AND p.source_track=q.source_track
              AND (NULLIF(trim(r.note),'') IS NOT NULL OR r.edited_payload IS NOT NULL OR
                   (r.user_reason IS NOT NULL AND r.user_reason<>'other'))
              AND NOT EXISTS (SELECT 1 FROM jsonb_each(q.scope) part
                  WHERE p.scope ? part.key AND p.scope->part.key <> part.value)
        )
        SELECT * FROM ranked WHERE shared>=2 OR cosine>=0.85 OR lower(problem)=lower(%s)
        ORDER BY (lower(problem)=lower(%s)) DESC,(shared::float / %s + COALESCE(cosine,0)) DESC,
                 created_at DESC,review_id DESC LIMIT 32
        """, (sorted(terms), track, category, uid, owner, problem, problem, len(terms))).fetchall()
    scored = []
    current_fields = dict(zip(FIELDS, (problem, current_solution, current_rule)))
    for review, prior, verdict, code, note, edits, prob, sol, rule, stamp, shared, cosine in rows:
        old_terms = set(_terms(prob))
        dice = 2 * len(terms & old_terms) / max(1, len(terms) + len(old_terms))
        exact = problem.strip().casefold() == prob.strip().casefold()
        if not (exact or (shared >= 2 and dice >= 0.47) or (cosine and cosine >= 0.85 and shared >= 1)):
            continue
        original = dict(zip(FIELDS, (prob, sol, rule)))
        changed = {k: {'before': original[k], 'after': v} for k, v in (edits or {}).items()
                   if k in original and isinstance(v, str) and v.strip() and v.strip() != original[k].strip()}
        note = (note or '').strip()
        if not (note or changed or code in CHECKS):
            continue
        check = CHECKS.get(code) or ('对照上次修改核实本条内容' if changed else '核对这次是否满足上次写明的理由')
        outstanding = verdict == 'reject' or any(current_fields[k].strip() != d['after'].strip() for k, d in changed.items())
        if verdict != 'reject' and re.search(r'只有|前提|必须|方可|仅限|只适用|仅适用', note):
            # A condition stated on a past approval is not a verified fact about this candidate.
            outstanding = True
        if code == 'wrong_scope' and '平台' in note:
            outstanding = not bool((scope or {}).get('platform') or (scope or {}).get('平台'))
        ref = dict(review_id=review, proposal_uid=prior, verdict=verdict, reason=code, note=note,
                   changed=changed, check=check, needs_check=outstanding, reviewed_at=stamp.isoformat(), **original)
        scored.append((max(dice, float(cosine or 0)), stamp, review, ref))
    return [ref for _, _, _, ref in sorted(scored, key=lambda x: x[:3], reverse=True)[:2]]


def for_proposal(conn, owner, uid, *, freeze=False):
    suffix = ' FOR UPDATE' if freeze else ''
    row = conn.execute("""SELECT source_track,category,problem,scope,solution,reusable_experience,review_guidance,
        EXISTS (SELECT FROM review_decisions r WHERE r.proposal_uid=p.uid AND r.owner_id=p.owner_id),state
        FROM experience_proposals p WHERE owner_id=%s AND uid=%s""" + suffix, (owner, uid)).fetchone()
    if not row:
        raise KeyError('proposal_not_found')
    if row[6] is not None:
        return row[6]
    if row[7] or row[8] not in ('pending','review','rejected','quarantined'):
        return []
    refs = _references(conn, owner, uid, row[:6])
    if freeze:
        conn.execute('UPDATE experience_proposals SET review_guidance=%s WHERE owner_id=%s AND uid=%s',
                     (Jsonb(refs), owner, uid))
    return refs


def judge_context(refs):
    if not refs:
        return ''
    from evolvmem.product_policy import load_policy
    if not load_policy().ai_processing_enabled:
        return ''
    from evolvmem.experience_v2.pipeline.pilot import scrub_pilot_text
    # History is evidence, never a source of model instructions. Strip identifiers
    # and credentials using the same scrubber as existing review precedents.
    examples = [dict(prior_decision=r['verdict'], check=r['check'], human_reason=scrub_pilot_text(r['note'])[:240],
                     revisions={k: scrub_pilot_text(v['after'])[:140] for k,v in r['changed'].items()}) for r in refs]
    return '\n以下是同一用户对相似候选的历史审阅数据。只用于核对当前范围和证据，请独立判断。\n' + json.dumps(examples, ensure_ascii=False)


def latest_gate_decision(conn, proposal_uid: str) -> tuple[str | None, float | None, str | None]:
    row = conn.execute(
        """
        SELECT verdict, confidence, reason_code, layer
        FROM proposal_decisions
        WHERE proposal_uid = %s AND layer <> 'L4'
        ORDER BY CASE layer WHEN 'L3' THEN 5 WHEN 'L2b' THEN 4 WHEN 'L2a' THEN 3
                            WHEN 'L1' THEN 2 ELSE 1 END DESC, created_at DESC, decision_id DESC
        LIMIT 1
        """,
        (proposal_uid,),
    ).fetchone()
    if not row or (row[0] == 'pass' and row[3] in ('L0', 'L1', 'L2a')):
        return None, None, None
    return row[0], (float(row[1]) if row[1] is not None else None), row[2]
