"""Task 2.7: L1 local embedding cosine deduplication and gated evidence merge."""
from __future__ import annotations

import json
import math
from typing import Any, Sequence
import uuid

from evolvmem.experience_v2.gate import category_policy, review_guidance, review_deduplication as groups
from evolvmem.experience_v2.writer import ExperienceWriter, Op, TicketIssuer

DEFAULT_DEDUPE_THRESHOLD = 0.88
EMBEDDING_DIM = 768


def normalize_vec768(raw: list[float] | tuple[float, ...]) -> list[float]:
    if not raw or len(raw) > EMBEDDING_DIM:
        raise ValueError(f'invalid_embedding_dim:{len(raw) if raw else 0}')
    vec = [float(x) for x in raw]
    if len(vec) < EMBEDDING_DIM:
        vec.extend([0.0] * (EMBEDDING_DIM - len(vec)))
    norm = math.sqrt(sum(v * v for v in vec))
    if not math.isfinite(norm) or norm <= 0.0:
        raise ValueError('zero_or_nonfinite_embedding')
    return [v / norm for v in vec]


def to_unit_vec768_literal(raw: list[float] | tuple[float, ...]) -> str:
    unit = normalize_vec768(raw)
    return '[' + ','.join(f'{v:.8g}' for v in unit) + ']'


def _encode_text(embedder: Any, text: str) -> list[float]:
    if hasattr(embedder, 'initialize'):
        embedder.initialize()
    if hasattr(embedder, 'encode_document'):
        return list(embedder.encode_document(text))
    if hasattr(embedder, 'encode'):
        return list(embedder.encode(text, 'document'))
    if hasattr(embedder, 'embed_texts'):
        return list(embedder.embed_texts([text])[0])
    raise TypeError('unsupported_embedder_interface')


def _resolve_gate_mode(gate_mode: str | dict[str, str], category: str) -> str:
    if isinstance(gate_mode, dict):
        return gate_mode.get(category, 'review')
    return gate_mode or 'review'


def run_l1_dedupe(
    conn,
    proposal_uid: str,
    *,
    embedder: Any,
    ticket_issuer: TicketIssuer,
    writer: ExperienceWriter,
    threshold: float = DEFAULT_DEDUPE_THRESHOLD,
    gate_mode: str | dict[str, str] = 'review',
    judge_model=None, judge_transport=None, budget=None, configured_judge=False, defer_source_link=False,
) -> dict[str, Any]:
    mark = conn.execute("""SELECT owner_id,rule_key,evidence_source FROM experience_review_members
        WHERE proposal_uid=%s""", (proposal_uid,)).fetchone()
    row = conn.execute(
        """
        SELECT owner_id, category, problem, solution, reusable_experience,
               evidence_json, actor_id, agent_client, model, source_kind, source_track, op, pinned, importance, kind,
               scope,misbelief,state,session_id
        FROM experience_proposals
        WHERE uid = %s
        FOR UPDATE
        """,
        (proposal_uid,),
    ).fetchone()
    if row is None:
        raise ValueError(f'proposal_not_found: {proposal_uid}')

    (owner_id, category, problem, solution, reusable,
     evidence_raw, actor_id, agent_client, model, source_kind, track, op, pinned, importance, kind,
     scope, misbelief, state, session_id) = row
    if mark and state not in ('pending','review'):
        return dict(layer='L1',verdict='review',decision_id=None,existing_state=state)
    if kind == 'habit' and source_kind != 'user':
        return {'layer': 'L1', 'verdict': 'review', 'decision_id': None, 'merged_into_uid': None}
    evidence = evidence_raw if not isinstance(evidence_raw, str) else json.loads(evidence_raw)
    doc_text = f'{problem}\n{solution}\n{reusable}'
    vec_literal = to_unit_vec768_literal(_encode_text(embedder, doc_text))

    match = None
    if not mark:
        match = conn.execute("""SELECT id,1-(embedding <=> %s::vector),pinned,importance
            FROM experience_notes WHERE owner_id=%s AND category=%s AND status='active'
            AND deleted_at IS NULL AND embedding IS NOT NULL
            ORDER BY embedding <=> %s::vector LIMIT 1""",(vec_literal,owner_id,category,vec_literal)).fetchone()

    related = {}
    used = 0
    certified_note = False
    same_ev_grouped = False
    if mark:
        near = conn.execute("""SELECT id,1-(embedding <=> %s::vector) AS similarity FROM experience_notes
            WHERE owner_id=%s AND status='active' AND deleted_at IS NULL AND embedding IS NOT NULL
            ORDER BY embedding <=> %s::vector LIMIT 5""", (vec_literal,owner_id,vec_literal)).fetchall()
        related = {'nearby_notes': [{'uid': n, 'similarity': round(float(s),6)} for n,s in near if s >= threshold],
                   'nearby_proposals': groups.similar(conn, owner_id, proposal_uid, vec_literal, threshold)}
        match = groups.matching_notes(conn, owner_id, mark[1], (problem,solution,reusable), vec_literal)
        same_ev_grouped = False
        if not match and mark[2]:
            same_ev = conn.execute(f"""SELECT p.uid, m.rule_key, (1 - (p.embedding <=> %s::vector)) AS sim
                FROM experience_proposals p JOIN experience_review_members m
                ON m.proposal_uid=p.uid AND m.owner_id=p.owner_id
                WHERE p.owner_id=%s AND p.uid<>%s AND m.evidence_source=%s
                  AND p.source_kind IN ('pipeline','agent') AND p.op='add'
                  AND NOT p.pinned AND p.importance<8 AND p.kind=%s
                  AND p.embedding IS NOT NULL AND (1 - (p.embedding <=> %s::vector)) >= %s
                  AND m.closed_with IS NULL AND m.historical_anchor IS NULL
                  AND m.rule_key=m.content_key AND {groups._eligible('p')}
                ORDER BY p.source_track<>'live', p.created_at, p.uid LIMIT 1""",
                (vec_literal, owner_id, proposal_uid, mark[2], kind, vec_literal, float(threshold))).fetchone()
            if same_ev and groups.try_key(conn, owner_id, same_ev[1]):
                ev_proof = {
                    'method': 'same_evidence_vector',
                    'key': same_ev[1],
                    'representative': same_ev[0],
                    'target_kind': 'proposal',
                    'similarity': round(float(same_ev[2]), 6),
                    'reason': '同会话同原始事件高相似自动归组',
                }
                conn.execute("""UPDATE experience_review_members SET rule_key=%s, group_proof=%s::jsonb,
                    historical_anchor=NULL WHERE proposal_uid=%s AND owner_id=%s AND closed_with IS NULL""",
                    (same_ev[1], json.dumps(ev_proof, ensure_ascii=False), proposal_uid, owner_id))
                related['equivalent_proposal'] = same_ev[0]
                same_ev_grouped = True
        if (not match and not same_ev_grouped and configured_judge and not judge_transport
                and (related['nearby_notes'] or related['nearby_proposals'])):
            from evolvmem.experience_v2.llm_meter import load_llm_endpoints_from_file, default_http_transport
            try:
                endpoint = load_llm_endpoints_from_file().get('strong')
            except (OSError,ValueError):
                endpoint = None
            if endpoint is not None:
                judge_model,judge_transport = endpoint.model,default_http_transport(endpoint)
        if not match and not same_ev_grouped and judge_transport:
            from evolvmem.experience_v2.gate.review_equivalence import certify
            proof = certify(conn,proposal_uid,owner_id,(problem,solution,reusable,scope,kind,misbelief),
                related['nearby_proposals'],track=track,session=session_id,proposer=model,
                model=judge_model,transport=judge_transport,budget=budget,notes=related['nearby_notes'],
                vector=vec_literal,threshold=threshold)
            if proof:
                used = proof['tokens']
            if proof and groups.try_key(conn,owner_id,proof['key']):
                if proof['target_kind'] == 'note':
                    current = groups.certified_note(conn,owner_id,proof,(problem,solution,reusable,scope,kind,misbelief))
                    if current:
                        match = current
                        certified_note = True
                        conn.execute("""UPDATE experience_review_members SET group_proof=%s::jsonb
                            WHERE proposal_uid=%s AND owner_id=%s""",(json.dumps(proof,ensure_ascii=False),proposal_uid,owner_id))
                else:
                    historical = proof['target_kind']=='historical'
                    anchor = conn.execute(f"""SELECT p.problem,p.solution,p.reusable_experience,p.scope,p.kind,p.misbelief
                        FROM experience_proposals p LEFT JOIN experience_review_members m
                        ON m.proposal_uid=p.uid AND m.owner_id=p.owner_id WHERE p.uid=%s AND p.owner_id=%s
                        AND ((%s AND m.proposal_uid IS NULL) OR (NOT %s AND m.rule_key=m.content_key
                            AND m.rule_key=%s AND m.closed_with IS NULL AND m.historical_anchor IS NULL))
                        AND {groups._eligible('p')}""",
                        (proof['representative'],owner_id,historical,historical,proof['key'])).fetchone()
                    if anchor and groups.rule_key(*anchor)==proof['key']:
                        conn.execute("""UPDATE experience_review_members SET rule_key=%s,group_proof=%s::jsonb,
                             historical_anchor=%s WHERE proposal_uid=%s AND owner_id=%s AND closed_with IS NULL""",
                             (proof['key'],json.dumps(proof,ensure_ascii=False),
                              proof['representative'] if historical else None,proposal_uid,owner_id))
                        related['equivalent_proposal'] = proof['representative']
    best_id = match[0] if match else None
    best_sim = float(match[1]) if match else 0.0
    nearest = near[0] if mark and near else (None,0.0)
    l1_meta = json.dumps({'cosine_similarity': round(float(nearest[1]) if mark else best_sim, 6),
                          'threshold': float(threshold),'nearest_note_id': nearest[0] if mark else best_id,
                          'matching_rule_note_id':best_id if mark else None, **related}, ensure_ascii=False)
    decision_id = 'dec-l1-' + uuid.uuid4().hex[:20]

    with conn.transaction():
        conn.execute(
            'UPDATE experience_proposals SET embedding = %s::vector, updated_at = now() WHERE uid = %s',
            (vec_literal, proposal_uid),
        )
        if best_id is not None and best_sim >= float(threshold):
            detail = (f'与正式经验 {best_id} 的规则、范围与条件一致' if mark else
                      f'与同类已有经验 {best_id} 余弦相似度 {best_sim:.3f} >= {threshold:.2f}，合并证据')
            conn.execute(
                """
                INSERT INTO proposal_decisions(
                    decision_id, proposal_uid, layer, verdict, reason_code,
                    confidence, judge_model, detail, target_note_id, meta_json
                ) VALUES (%s, %s, 'L1', 'merge', 'duplicate', %s, 'local-embedder', %s, %s, %s::jsonb)
                """,
                (decision_id, proposal_uid, best_sim, detail[:200], best_id, l1_meta),
            )
            target_key = (proof['key'] if certified_note else mark[1]) if mark else ''
            endorsed = groups.approved_note(conn,owner_id,proposal_uid,best_id,target_key) if mark else None
            if endorsed:
                receipt = json.dumps({'reviewed_source':{'revision':endorsed[0],'review_id':endorsed[1],
                                     'rule_key':target_key,'after_value_gate':defer_source_link}})
                conn.execute("""UPDATE proposal_decisions SET verdict='pass',meta_json=meta_json || %s::jsonb
                    WHERE decision_id=%s""",(receipt,decision_id))
                if not defer_source_link and groups.link_approved(conn,proposal_uid):
                    return dict(layer='L1',verdict='merge',decision_id=decision_id,target_note_id=best_id,
                                source_only=True,equivalence_tokens=used)
                if defer_source_link:
                    return dict(layer='L1',verdict='pass',decision_id=decision_id,target_note_id=best_id,
                                check_after_value_gate=True,equivalence_tokens=used)
                conn.execute("UPDATE proposal_decisions SET verdict='merge' WHERE decision_id=%s",(decision_id,))
            mode = category_policy.admission_mode(conn, owner_id, track, category, proposal_uid,
                                                  fixed_allows=_resolve_gate_mode(gate_mode, category) == 'auto')
            if mode is not None or mark:
                refs = review_guidance.for_proposal(conn, owner_id, proposal_uid, freeze=True)
                if (mark or mode == 'review' or any(r['needs_check'] for r in refs) or (mode == 'partial' and best_sim < 0.95) or op != 'add'
                        or pinned or importance >= 8 or match[2] or match[3] >= 8):
                    conn.execute("""UPDATE proposal_decisions SET meta_json=meta_json ||
                        '{"held_for_category_review":true}'::jsonb WHERE decision_id=%s""", (decision_id,))
                    conn.execute("UPDATE experience_proposals SET state='review',updated_at=now() WHERE uid=%s",
                                 (proposal_uid,))
                    return dict(decision_id=decision_id, layer='L1', verdict='merge', reason_code='duplicate',
                                confidence=best_sim, target_note_id=best_id, detail=detail[:200], held_for_review=True,
                                equivalence_tokens=used)
            ticket = ticket_issuer.issue(
                proposal_uid=proposal_uid,
                decision_id=decision_id,
                lane='gated',
            )
            additions = groups.fresh_evidence(conn, owner_id, best_id, evidence, mark[2]) if mark else evidence
            merge_op = Op(
                    action='merge_evidence', owner_id=owner_id, actor_id=actor_id,
                    request_id=f'l1-merge:{proposal_uid}', note_id=best_id, evidence=additions,
                    origin='pipeline' if source_kind == 'pipeline' else 'agent',
                    agent_client=agent_client, model=model)
            merged_note = groups.write_merge(conn, writer, ticket, merge_op) if mark else writer.apply(conn,ticket,merge_op)['experience']
            if mark:
                groups.finish(conn, owner_id, proposal_uid, proposal_uid, best_id)
            conn.execute(
                """
                UPDATE experience_proposals
                SET state = 'merged', merged_into_uid = %s, updated_at = now()
                WHERE uid = %s
                """,
                (best_id, proposal_uid),
            )
            conn.execute(
                """
                INSERT INTO experience_relations(
                    owner_id, from_uid, to_uid, relation, reason, evidence_ref, proposal_uid
                ) VALUES (%s, %s, %s, 'duplicate', %s, %s::jsonb, %s)
                """,
                (
                    owner_id, proposal_uid, best_id, detail[:200],
                    json.dumps(evidence, ensure_ascii=False), proposal_uid,
                ),
            )
            return {
                'decision_id': decision_id,
                'layer': 'L1',
                'verdict': 'merge',
                'reason_code': 'duplicate',
                'confidence': best_sim,
                'target_note_id': best_id,
                'detail': detail[:200],
                'occurrence_count': merged_note['occurrence_count'],
            }

        detail = ('已按同会话同原始事件高相似自动归入已有待审卡' if same_ev_grouped else
                  '已跨分类核对正式经验和待审候选，未确认相同规则' if mark else
                  f'L1 未命中同类别高相似经验 (max_sim={best_sim:.3f})')
        conn.execute(
            """
            INSERT INTO proposal_decisions(
                decision_id, proposal_uid, layer, verdict, reason_code,
                confidence, judge_model, detail, meta_json
            ) VALUES (%s, %s, 'L1', 'pass', NULL, %s, 'local-embedder', %s, %s::jsonb)
            """,
            (decision_id, proposal_uid, 1.0 - best_sim, detail[:200], l1_meta),
        )
        mode = _resolve_gate_mode(gate_mode, category)
        if mode in ('review', 'partial', 'auto'):
            conn.execute(
                "UPDATE experience_proposals SET state = 'review', updated_at = now() WHERE uid = %s",
                (proposal_uid,),
            )
        return {
            'decision_id': decision_id,
            'layer': 'L1',
            'verdict': 'pass',
            'reason_code': None,
            'confidence': 1.0 - best_sim,
            'equivalence_tokens': used,
            'target_note_id': None,
            'detail': detail[:200],
        }


def assess_l1_shadow(
    conn,
    *,
    owner_id: str,
    category: str,
    problem: str,
    solution: str,
    reusable_experience: str,
    embedder: Any,
    threshold: float = DEFAULT_DEDUPE_THRESHOLD,
    shadow_incumbents: Sequence[tuple[str, str, Sequence[float]]] = (),
) -> dict[str, Any]:
    """Read-only L1 local vector similarity check for shadow runs (0 LLM tokens)."""
    doc_text = f'{problem}\n{solution}\n{reusable_experience}'
    unit_vec = normalize_vec768(_encode_text(embedder, doc_text))
    vec_literal = '[' + ','.join(f'{v:.8g}' for v in unit_vec) + ']'
    match = conn.execute(
        """
        SELECT id, (1.0 - (embedding <=> %s::vector)) AS cosine_sim
        FROM experience_notes
        WHERE owner_id = %s
          AND category = %s
          AND status = 'active'
          AND deleted_at IS NULL
          AND embedding IS NOT NULL
        ORDER BY embedding <=> %s::vector ASC
        LIMIT 1
        """,
        (vec_literal, owner_id, category, vec_literal),
    ).fetchone()
    best_id = match[0] if match else None
    best_sim = float(match[1]) if (match and match[1] is not None) else 0.0
    for inc_id, inc_cat, inc_vec in shadow_incumbents:
        if inc_cat != category or len(inc_vec) != len(unit_vec):
            continue
        sim = float(sum(a * b for a, b in zip(unit_vec, inc_vec)))
        if sim > best_sim:
            best_sim = sim
            best_id = f'shadow:{inc_id}'
    if best_id is not None and best_sim >= float(threshold):
        return {
            'verdict': 'merge',
            'reason_code': 'duplicate',
            'target_note_id': best_id,
            'similarity': best_sim,
            'embedding': vec_literal,
            'unit_vec': unit_vec,
        }
    return {
        'verdict': 'pass',
        'reason_code': None,
        'target_note_id': None,
        'similarity': best_sim,
        'embedding': vec_literal,
        'unit_vec': unit_vec,
    }
