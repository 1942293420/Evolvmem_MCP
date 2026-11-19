"""Stage 2 Task 2.8: Web Review Inbox, live/backfill track isolation & shadow mode."""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any
import uuid

from evolvmem.experience_v2.gate import category_policy, review_edit, review_guidance, review_deduplication as groups
from evolvmem.experience_v2.gate.review_deduplication import group_rows, group_size_expr, representative_filter
from evolvmem.experience_v2.gate.rules import REASON_CODES
from evolvmem.experience_v2.writer import (
    CATEGORIES,
    ExperienceWriteError,
    ExperienceWriter,
    Op,
    TicketIssuer,
)

VALID_TRACKS = ('live', 'backfill')
VALID_USER_VERDICTS = ('accept', 'edit_accept', 'reject', 'rescue')
ADMITTING_VERDICTS = ('accept', 'edit_accept', 'rescue')
_SOURCE_KIND_TO_ORIGIN = {
    'user': 'manual',
    'agent': 'agent',
    'pipeline': 'pipeline',
    'legacy': 'legacy',
}


class ReviewInboxError(ValueError):
    """Domain validation or authorization error for Review Inbox operations."""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat(timespec='seconds')
    return str(val)


def _build_evidence_preview(evidence_json: Any) -> list[dict[str, str]]:
    items = evidence_json if isinstance(evidence_json, list) else []
    preview: list[dict[str, str]] = []
    for entry in items[:8]:
        if not isinstance(entry, dict):
            continue
        ref = str(entry.get('ref') or entry.get('source') or entry.get('session_id') or '').strip()
        lib = str(entry.get('library') or '').strip()
        if lib:
            ref = f'{lib}:{ref}' if ref and not ref.startswith(f'{lib}:') else (ref or lib)
        ev_id = entry.get('event')
        if ev_id is not None:
            ev_tag = f'#{ev_id}'
            if ref and ev_tag not in ref:
                ref = f'{ref}{ev_tag}'
            elif not ref:
                ref = f'event:{ev_id}'
        kind = str(entry.get('kind') or ('history' if entry.get('source') else 'session'))
        quote = str(entry.get('quote') or entry.get('snippet') or entry.get('detail') or '')[:400]
        preview.append({'kind': kind, 'ref': ref, 'quote': quote})
    return preview


def _latest_gate_decision(conn, proposal_uid: str) -> tuple[str | None, float | None, str | None]:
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


_HAS_REVIEW = """EXISTS (SELECT 1 FROM review_decisions r
    WHERE r.proposal_uid = p.uid AND r.owner_id = p.owner_id)"""


def _actionable_filter() -> str:
    return f"""p.state = 'review' AND p.source_kind <> 'legacy'
        AND NOT {_HAS_REVIEW} AND ({representative_filter('p')})"""


def review_counts_by_track(conn, owner_id: str) -> dict[str, int]:
    counts = {'live': 0, 'backfill': 0}
    rows = conn.execute(
        f"""SELECT p.source_track, COUNT(*) FROM experience_proposals p
            WHERE p.owner_id = %s AND {_actionable_filter()}
            GROUP BY p.source_track""",
        (owner_id,),
    ).fetchall()
    counts.update({track: int(total) for track, total in rows if track in counts})
    return counts


def list_review_sources(conn, *, owner_id: str, uid: str, after: str = '', limit: int = 20) -> dict[str, Any]:
    """Return evidence for every eligible member of a visible card, including the representative."""
    page_size = max(1, min(limit, 50))
    rows = conn.execute(
        f"""SELECT m.uid, m.source_track, m.category, m.session_id, m.evidence_json
            FROM experience_proposals p
            LEFT JOIN LATERAL (
                SELECT other.uid, other.source_track, other.category, other.session_id, other.evidence_json
                {group_rows('p')} AND other.uid > %s ORDER BY other.uid LIMIT %s
            ) m ON TRUE
            WHERE p.owner_id=%s AND p.uid=%s AND {_actionable_filter()}
            ORDER BY m.uid""",
        (after, page_size + 1, owner_id, uid),
    ).fetchall()
    if not rows:
        raise ReviewInboxError('proposal_not_found', 404)
    items = [
        {'uid': row[0], 'source_track': row[1], 'category': row[2], 'session_id': row[3] or '',
         'evidence': _build_evidence_preview(row[4]), 'evidence_count': len(row[4] or [])}
        for row in rows[:page_size] if row[0] is not None
    ]
    return {'ok': True, 'items': items, 'next_cursor': items[-1]['uid'] if len(rows) > page_size else None}


class ReviewInboxService:
    """Owner-isolated review queue separated by source_track with optional shadow masking."""

    def __init__(self, *, ticket_secret: bytes | str, shadow_mode: bool = True):
        self._secret = ticket_secret
        self._issuer = TicketIssuer(ticket_secret, gate_id='L4_review')
        self._writer = ExperienceWriter(ticket_secret)
        self.shadow_mode = bool(shadow_mode)

    def list_inbox(
        self,
        conn,
        *,
        owner_id: str,
        source_track: str = 'live',
        include_decided: bool = False,
        reviewed_only: bool = False,
        limit: int = 50,
        after: str = '',
    ) -> dict[str, Any]:
        if not owner_id:
            raise ReviewInboxError('owner_required', 400)
        if source_track not in VALID_TRACKS:
            raise ReviewInboxError('invalid_source_track', 400)
        safe_limit = max(1, min(int(limit), 200))
        conditions = ['p.owner_id = %s', 'p.source_track = %s']
        args: list[Any] = [owner_id, source_track]
        source = 'experience_proposals p'
        sort_time = 'p.created_at'
        if reviewed_only:
            source += """ JOIN LATERAL (SELECT r.created_at FROM review_decisions r
                WHERE r.owner_id=p.owner_id AND r.proposal_uid=p.uid
                ORDER BY r.created_at DESC LIMIT 1) latest_review ON TRUE"""
            sort_time = 'latest_review.created_at'
        elif not include_decided:
            conditions.append(_actionable_filter())
        if after:
            boundary = conn.execute(
                f'SELECT {sort_time} FROM {source} WHERE p.owner_id=%s AND p.source_track=%s AND p.uid=%s',
                (owner_id, source_track, after),
            ).fetchone()
            if not boundary:
                raise ReviewInboxError('invalid_inbox_cursor', 400)
            conditions.append(f'({sort_time} < %s OR ({sort_time} = %s AND p.uid > %s))')
            args.extend((boundary[0], boundary[0], after))
        rows = conn.execute(
            f"""
            SELECT p.uid, p.op, p.target_uid, p.category, p.kind,
                   p.problem, p.solution, p.reusable_experience, p.misbelief,
                   p.scope, p.evidence_json, p.source_kind, p.source_track,
                   p.agent_client, p.model, p.state, p.importance, p.created_at,
                   {group_size_expr('p') if not include_decided and not reviewed_only else "1"} AS group_size
            FROM {source}
            WHERE {' AND '.join(conditions)}
            ORDER BY {sort_time} DESC, p.uid ASC
            LIMIT %s
            """,
            (*args, safe_limit + 1),
        ).fetchall()

        next_cursor = rows[safe_limit - 1][0] if len(rows) > safe_limit else None
        items: list[dict[str, Any]] = []
        for row in rows[:safe_limit]:
            uid = row[0]
            gate_verdict, gate_conf, gate_reason = (
                (None, None, None) if self.shadow_mode else _latest_gate_decision(conn, uid)
            )
            items.append({
                'uid': uid,
                'op': row[1],
                'target_uid': row[2],
                'category': row[3],
                'kind': row[4],
                'problem': row[5],
                'solution': row[6],
                'reusable_experience': row[7],
                'misbelief': row[8],
                'scope': row[9] or {},
                'evidence_preview': _build_evidence_preview(row[10]),
                'source_kind': row[11],
                'source_track': row[12],
                'agent_client': row[13],
                'model': row[14],
                'state': row[15],
                'importance': int(row[16]),
                'group_size': int(row[18]),
                'created_at': _iso(row[17]),
                'gate_verdict': gate_verdict,
                'gate_confidence': gate_conf,
                'gate_reason': gate_reason,
            })

        return {
            'ok': True,
            'source_track': source_track,
            'shadow_mode': self.shadow_mode,
            'counts': review_counts_by_track(conn, owner_id),
            'next_cursor': next_cursor,
            'reason_codes': [{'code': code, 'label': label} for code, label in REASON_CODES.items()],
            'items': items,
        }

    def _validate_decision_inputs(
        self,
        user_verdict: str,
        user_reason: str | None,
        edited_payload: dict[str, Any] | None,
    ) -> None:
        if user_verdict not in VALID_USER_VERDICTS:
            raise ReviewInboxError('invalid_user_verdict', 400)
        if user_verdict == 'reject':
            if not user_reason:
                raise ReviewInboxError('reason_required', 400)
            if user_reason not in REASON_CODES:
                raise ReviewInboxError('invalid_reason_code', 400)
        elif user_reason and user_reason not in REASON_CODES:
            raise ReviewInboxError('invalid_reason_code', 400)
        if edited_payload is not None and not isinstance(edited_payload, dict):
            raise ReviewInboxError('invalid_edited_payload', 400)

    def _apply_one(
        self,
        conn,
        *,
        owner_id: str,
        reviewer_id: str,
        proposal_uid: str,
        user_verdict: str,
        user_reason: str | None = None,
        note: str = '',
        edited_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._validate_decision_inputs(user_verdict, user_reason, edited_payload)
        try:
            edit_check = review_edit.prepare(conn,owner_id,proposal_uid,edited_payload) if user_verdict=='edit_accept' else None
        except review_edit.review_equivalence.VerificationUnavailable:
            raise ReviewInboxError('review_edit_verification_unavailable',503) from None
        mark, effective_key = groups.prepare_review(conn, owner_id, proposal_uid, edited_payload,
            additional_keys=edit_check.keys() if edit_check else (), edited_source_key=edit_check.final_key if edit_check else None)
        row = conn.execute(
            """
            SELECT uid, op, target_uid, category, kind, problem, solution, reusable_experience,
                   misbelief, scope, evidence_json, source_kind, source_track,
                   agent_client, model, device_id, session_id, state, importance
            FROM experience_proposals
            WHERE uid = %s AND owner_id = %s
            FOR UPDATE
            """,
            (proposal_uid, owner_id),
        ).fetchone()
        if not row:
            raise ReviewInboxError('proposal_not_found', 404)

        existing = conn.execute(
            'SELECT review_id FROM review_decisions WHERE proposal_uid = %s AND owner_id = %s LIMIT 1',
            (proposal_uid, owner_id),
        ).fetchone()
        if mark and not mark[2] and user_verdict!='rescue':
            hidden = conn.execute(f"""SELECT 1 FROM experience_proposals p JOIN experience_review_members m
                ON m.proposal_uid=p.uid AND m.owner_id=p.owner_id WHERE p.owner_id=%s AND p.uid=%s
                AND m.historical_anchor IS NOT NULL AND NOT ({groups.representative_filter()})""",
                (owner_id,proposal_uid)).fetchone()
            if hidden:
                raise ReviewInboxError('review_group_representative_required',409)
        if mark and mark[2] and user_verdict != 'rescue':
            raise ReviewInboxError('proposal_already_reviewed',409)
        if existing or row[17] not in ('pending', 'review', 'rejected', 'quarantined'):
            raise ReviewInboxError('proposal_already_reviewed', 409)

        (
            _uid, prop_op, target_uid, category, kind, problem, solution, reusable_experience,
            misbelief, scope, evidence_json, source_kind, source_track,
            agent_client, model, device_id, session_id, _state, importance,
        ) = row

        refs = review_guidance.for_proposal(conn, owner_id, proposal_uid, freeze=True)
        group_ok = bool((mark and not mark[2] or not mark and effective_key) and _state in ('review','pending')
                        and not any(r.get('needs_check') for r in refs))
        if group_ok:
            group_ok = conn.execute(f"SELECT {groups._eligible('p')} FROM experience_proposals p WHERE uid=%s",
                                    (proposal_uid,)).fetchone()[0]
        edit_peer = None
        edit_receipts = []
        writer = self._writer
        if edit_check:
            if not group_ok or not review_edit.current_source(conn,owner_id,proposal_uid,edited_payload,effective_key,edit_check):
                raise ReviewInboxError('review_edit_changed',409)
            if edit_check.projection is not None:
                writer = ExperienceWriter(self._secret,embedding_client=edit_check.projection)
            if edit_check.proposal:
                edit_peer = review_edit.lock_proposal(conn,owner_id,edit_check)
                if not edit_peer:
                    raise ReviewInboxError('review_edit_changed',409)
        gate_verdict, gate_conf, gate_reason = _latest_gate_decision(conn, proposal_uid)
        review_id = f'rev-{uuid.uuid4().hex[:16]}'
        decision_id: str | None = None
        applied_note: dict[str, Any] | None = None

        merge = None
        if not mark and gate_verdict == 'merge' and user_verdict == 'accept' and not edited_payload and prop_op == 'add':
            merge = conn.execute("""SELECT target_note_id,layer FROM proposal_decisions
                WHERE proposal_uid=%s AND verdict='merge' AND target_note_id IS NOT NULL
                AND meta_json->>'held_for_category_review'='true'
                ORDER BY created_at DESC, decision_id DESC LIMIT 1""", (proposal_uid,)).fetchone()

        if (mark or edit_check) and user_verdict in ADMITTING_VERDICTS and prop_op == 'add' and not merge:
            edits = edited_payload or {}
            fields = tuple(str(edits.get(k,v)).strip() for k,v in (
                ('problem',problem), ('solution',solution), ('reusable_experience',reusable_experience)))
            if edits.get('category',category) not in CATEGORIES or not all(fields):
                raise ReviewInboxError('invalid_edited_payload',400)
            match = groups.matching_notes(conn, owner_id, effective_key, fields,for_write=True)
            if not match and mark:
                proof = conn.execute('SELECT group_proof FROM experience_review_members WHERE owner_id=%s AND proposal_uid=%s',
                                     (owner_id,proposal_uid)).fetchone()[0]
                match = groups.certified_note(conn,owner_id,proof,(*fields,scope,kind,misbelief),for_write=True)
            if not match and edit_check and edit_check.note:
                final_fields = groups.edited_fields((problem,solution,reusable_experience,scope,kind,misbelief,category,source_kind),edits)
                match = groups.certified_note(conn,owner_id,edit_check.note,final_fields,for_write=True)
                if not match:
                    raise ReviewInboxError('review_edit_changed',409)
                edit_receipts.append(edit_check.note)
            match_layer='L1'
            if not match and gate_verdict=='merge' and user_verdict=='accept' and not edited_payload:
                prior = conn.execute("""SELECT target_note_id,meta_json->>'review_target_key' FROM proposal_decisions
                    WHERE proposal_uid=%s AND layer='L3' AND verdict='merge'
                    AND (meta_json->>'held_for_category_review'='true' OR meta_json->>'held_for_rule_review'='true')
                    AND meta_json ? 'review_target_key'
                    ORDER BY created_at DESC LIMIT 1""",(proposal_uid,)).fetchone()
                if prior:
                    confirmed = dict(target_kind='note',representative=prior[0],key=prior[1],
                                     challenger_key=groups.rule_key(*fields,scope,kind,misbelief),similarity=1.0)
                    match = groups.certified_note(conn,owner_id,confirmed,(*fields,scope,kind,misbelief),for_write=True)
                    match_layer='L3'
            if match:
                attributes = conn.execute('SELECT category,importance FROM experience_notes WHERE id=%s AND owner_id=%s',
                                          (match[0],owner_id)).fetchone()
                if (('category' in edits and edits['category']!=attributes[0])
                        or ('importance' in edits and int(edits['importance'])!=attributes[1])):
                    raise ReviewInboxError('equivalent_note_edit_conflict',409)
                # The user is deciding this protected target here. Only evidence can be merged.
                merge = (match[0], match_layer)
        if user_verdict in ADMITTING_VERDICTS:
            clean_target = str(target_uid).strip() if target_uid else ''
            if prop_op in ('update', 'retire') and not clean_target:
                raise ReviewInboxError('missing_target_uid', 400)

            origin = _SOURCE_KIND_TO_ORIGIN.get(source_kind, 'agent')
            if merge:
                if mark or edit_check:
                    evidence_json = groups.fresh_evidence(conn,owner_id,merge[0],evidence_json,mark[1] if mark else '')
                write_op = Op(action='merge_evidence', note_id=merge[0], owner_id=owner_id, actor_id=reviewer_id,
                              request_id=f'review:{review_id}', origin=origin, evidence=evidence_json or [],
                              agent_client=agent_client or '', model=model or '')
            elif prop_op == 'retire':
                write_op = Op(
                    action='retire',
                    note_id=clean_target,
                    owner_id=owner_id,
                    actor_id=reviewer_id,
                    request_id=f'review:{review_id}',
                    origin=origin,
                    source_device_id=device_id or '',
                    agent_client=agent_client or '',
                    model=model or '',
                )
            else:
                edits = edited_payload or {}
                final_cat = str(edits.get('category') or category)
                if final_cat not in CATEGORIES:
                    raise ReviewInboxError('invalid_category', 400)
                final_problem = str(edits.get('problem') if 'problem' in edits else problem).strip()
                final_solution = str(edits.get('solution') if 'solution' in edits else solution).strip()
                final_reusable = str(
                    edits.get('reusable_experience') if 'reusable_experience' in edits else reusable_experience
                ).strip()
                if not (final_problem and final_solution and final_reusable):
                    raise ReviewInboxError('empty_experience_fields', 400)
                final_importance = max(1, min(10, int(edits.get('importance') if 'importance' in edits else importance)))
                if source_kind == 'agent' or (final_cat, final_problem, final_solution, final_reusable) != (
                        category, problem, solution, reusable_experience):
                    from evolvmem.experience_v2.pitfall_trigger import without_signature
                    scope = without_signature(scope)
                write_op = Op(
                    action=('update' if prop_op == 'update' else 'create'),
                    note_id=(clean_target if prop_op == 'update' else None),
                    owner_id=owner_id,
                    actor_id=reviewer_id,
                    request_id=f'review:{review_id}',
                    category=final_cat,
                    problem=final_problem,
                    solution=final_solution,
                    reusable_experience=final_reusable,
                    origin=origin,
                    kind=kind,
                    misbelief=misbelief or '',
                    scope=scope if isinstance(scope, dict) else {},
                    evidence=evidence_json if isinstance(evidence_json, list) else [],
                    importance=final_importance,
                    source_device_id=device_id or '',
                    agent_client=agent_client or '',
                    model=model or '',
                )

            decision_id = f'dec-{uuid.uuid4().hex[:16]}'
            conn.execute(
                """
                INSERT INTO proposal_decisions (
                    decision_id, proposal_uid, layer, verdict, reason_code,
                    confidence, judge_model, detail
                ) VALUES (%s, %s, 'L4', 'pass', %s, 1.0, 'human_review', %s)
                """,
                (decision_id, proposal_uid, user_reason, f'user_verdict={user_verdict}'),
            )
            ticket = self._issuer.issue(
                proposal_uid=proposal_uid,
                decision_id=decision_id,
                lane='gated',
            )
            try:
                if (mark or edit_check) and merge:
                    applied_note = groups.write_merge(conn,self._writer,ticket,write_op)
                else:
                    applied_note = writer.apply(conn, ticket, write_op)['experience']
            except ExperienceWriteError as exc:
                raise ReviewInboxError(exc.code, exc.status) from None
            new_state = 'merged' if merge else 'accepted'
            if merge:
                conn.execute('UPDATE experience_proposals SET merged_into_uid=%s WHERE uid=%s', (merge[0], proposal_uid))
                if merge[1] == 'L1':
                    conn.execute("""INSERT INTO experience_relations(owner_id,from_uid,to_uid,relation,proposal_uid)
                        VALUES (%s,%s,%s,'duplicate',%s)""", (owner_id, proposal_uid, merge[0], proposal_uid))
        else:
            new_state = 'rejected'

        conn.execute(
            """
            INSERT INTO review_decisions (
                review_id, owner_id, reviewer_id, proposal_uid, category, source_track,
                gate_verdict, gate_confidence, gate_reason,
                user_verdict, user_reason, note, edited_payload, decision_id, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, clock_timestamp())
            """,
            (
                review_id, owner_id, reviewer_id, proposal_uid, category, source_track,
                gate_verdict, gate_conf, gate_reason,
                user_verdict, user_reason, (note or '')[:1000],
                json.dumps(edited_payload, ensure_ascii=False) if edited_payload is not None else None,
                decision_id,
            ),
        )
        conn.execute(
            'UPDATE experience_proposals SET state = %s, updated_at = now() WHERE uid = %s',
            (new_state, proposal_uid),
        )
        if mark:
            note_id = applied_note['id'] if applied_note else None
            if mark[2] and user_verdict=='rescue':
                conn.execute("""UPDATE experience_review_members SET closed_with=%s,note_id=%s
                    WHERE owner_id=%s AND proposal_uid=%s""",(proposal_uid,note_id,owner_id,proposal_uid))
            else:
                groups.finish(conn,owner_id,proposal_uid,proposal_uid,note_id)
        if group_ok:
            groups.close_equivalents(conn,owner_id,reviewer_id,proposal_uid,effective_key,
                                     applied_note['id'] if applied_note else None,
                                     review_id,self._issuer,self._writer,historical=not mark and not edit_check,
                                     direct_only=bool(edit_check and not mark))
        if edit_peer:
            groups.close_equivalents(conn,owner_id,reviewer_id,proposal_uid,edit_check.proposal['key'],
                applied_note['id'],review_id,self._issuer,self._writer,direct_only=True)
            closed = groups.member(conn,owner_id,edit_peer)
            if closed and closed[2]==proposal_uid:
                edit_receipts.append(edit_check.proposal)
        review_edit.record_receipts(conn,decision_id,edit_receipts)
        if category_policy.uses_calibration(conn, owner_id):
            category_policy.evaluate_group(conn, owner_id, source_track, category)
        return {
            'ok': True,
            'review_id': review_id,
            'proposal_uid': proposal_uid,
            'state': new_state,
            'note': applied_note,
            'gate_agreement': (
                None if gate_verdict not in ('pass', 'merge', 'reject')
                else (
                    (gate_verdict in ('pass', 'merge') and user_verdict in ADMITTING_VERDICTS)
                    or (gate_verdict == 'reject' and user_verdict == 'reject')
                )
            ),
        }

    def decide(
        self,
        conn,
        *,
        owner_id: str,
        reviewer_id: str,
        proposal_uid: str,
        user_verdict: str,
        user_reason: str | None = None,
        note: str = '',
        edited_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result = self._apply_one(
            conn,
            owner_id=owner_id,
            reviewer_id=reviewer_id,
            proposal_uid=proposal_uid,
            user_verdict=user_verdict,
            user_reason=user_reason,
            note=note,
            edited_payload=edited_payload,
        )
        conn.commit()
        return result

    def batch_decide(
        self,
        conn,
        *,
        owner_id: str,
        reviewer_id: str,
        proposal_uids: list[str],
        user_verdict: str,
        user_reason: str | None = None,
        note: str = '',
    ) -> dict[str, Any]:
        if not isinstance(proposal_uids, list) or not proposal_uids or len(proposal_uids) > 100:
            raise ReviewInboxError('invalid_proposal_uids', 400)
        if user_verdict == 'edit_accept':
            raise ReviewInboxError('batch_edit_not_supported', 400)
        groups.lock_keys(conn,owner_id,[r[0] for r in conn.execute(
            '''SELECT rule_key FROM experience_review_members WHERE owner_id=%s
               AND (proposal_uid=ANY(%s) OR historical_anchor=ANY(%s))''',
            (owner_id, proposal_uids, proposal_uids)).fetchall()])
        if category_policy.uses_calibration(conn, owner_id):
            ordered = conn.execute("""SELECT uid FROM experience_proposals WHERE owner_id=%s AND uid=ANY(%s)
                ORDER BY source_track, category, uid FOR UPDATE""", (owner_id, proposal_uids)).fetchall()
            if len(ordered) != len(proposal_uids):
                raise ReviewInboxError('invalid_or_missing_proposal', 409)
            ordered_uids = [r[0] for r in ordered]
        else:
            # Unregistered pre-cutover cards also need a consistent row-lock order.
            conn.execute("""SELECT uid FROM experience_proposals WHERE owner_id=%s AND uid=ANY(%s)
                ORDER BY uid FOR UPDATE""", (owner_id, proposal_uids)).fetchall()
            ordered_uids = proposal_uids
        results = []
        decided = set()
        for uid in ordered_uids:
            mark = groups.member(conn,owner_id,uid)
            if mark and mark[2] in decided:
                row = conn.execute('SELECT state FROM experience_proposals WHERE uid=%s',(uid,)).fetchone()
                results.append(dict(ok=True,proposal_uid=uid,state=row[0],grouped_with=mark[2]))
                continue
            results.append(self._apply_one(
                conn,
                owner_id=owner_id,
                reviewer_id=reviewer_id,
                proposal_uid=str(uid),
                user_verdict=user_verdict,
                user_reason=user_reason,
                note=note,
            ))
            decided.add(uid)
        by_uid = {r['proposal_uid']: r for r in results}
        results = [by_uid[uid] for uid in proposal_uids]
        conn.commit()
        return {'ok': True, 'processed': len(results), 'results': results}
