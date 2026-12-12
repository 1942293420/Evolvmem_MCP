"""Personal habit candidates from independently attributable user corrections."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata

from evolvmem.experience_v2 import habit_signals
from evolvmem.experience_v2.pipeline import events

log = logging.getLogger(__name__)
# Keep the subject, conditions and direction. Only equivalent correction
# introductions and replacement connectors can disappear from the comparison.
_INTRO = re.compile(
    r"^(?:不对|搞错了|弄错了|我(?:已经)?说过(?:了)?|我(?:之前)?提醒过(?:你)?|请纠正|wrong|actually|as I said)\s*[,，。！!：:、\s]+\s*",
    re.I,
)
_NEGATIVE = re.compile(
    r"^(?:请|你)?(?:别再|不要再|不能再|不要|不能)(?=.{3})|^(?:please )?(?:do not|don't|stop)\s+", re.I
)
_ACTION = re.compile(
    r"(?:用|要|先|再|给|把|查|核对|上传|下载|保存|输出|导出|生成|测试|运行|提交|分开|保留|合并|写|记录|分配|同步|关闭|打开|列出|展示|列明|只|按|算|"
    r"\b(?:use|check|verify|run|keep|save|export|write|test|show|send|list|close|open)\b)",
    re.I,
)
_TRIGGER_DESIGN = re.compile(
    r"(看(看)?(能不能|能否|可不可以|是否)|试试(能否|能不能)).{0,150}(触发词|关键词|关键字|类似.{0,100}(这种|这类|这样的|这些)(词|说法|短语|句式|指令))"
)
_EXCLUDED = re.compile(
    r"[<>\x00-\x1f？?「」“”\"『』]|示例|举例|例子|假设|比如|例如|原话|引用|以下是|(?:别|不要|不用|禁止)(?:再)?(?:记录|保存|记住)(?:为|这个|这条|习惯|经验|偏好)|这次先|仅限本次|只限本次|"
    r"仅这一次|密码\s*[=:：]|密钥\s*[=:：]|(?:password|bearer|api[_ -]?key|token|secret)\s*[:= ]|https?://|"
    r"(?:sk-|ghp_|AKIA)[A-Za-z0-9_-]{12,}|\x60{3}|~~~|^\s*(?:[#>]|[-*]\s)",
    re.I,
)
# Capture both directions explicitly: changing CSV to Excel is different from changing Excel to CSV.
_FMT = r"(?:csv|xlsx|excel|pdf|json|tsv)"
_SUBJECT = r"[\w \-]{0,32}(?:报表|报告|清单|明细|文件)"
_FORMAT_CHANGES = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        rf"(?:请|你)?(?:不要再?|别再?|不能再?)\s*(?:用|使用)\s*(?P<old>{_FMT})\s*,\s*(?:请)?(?:改用|换成|要用|改为使用)\s*(?P<new>{_FMT})\s*(?:导出|输出|交付)\s*(?P<subject>{_SUBJECT})",
        rf"(?P<subject>{_SUBJECT})\s*,?\s*(?:不要再?|别再?|不能再?)\s*(?:导出(?:成|为)?|用|使用)\s*(?P<old>{_FMT})\s*,\s*(?:请)?(?:改成|改为|改用|换成|要用)\s*(?P<new>{_FMT})",
        rf"(?P<subject>{_SUBJECT})\s*(?:要|请)?(?:导出|输出)(?:成|为)?\s*(?P<new>{_FMT})\s*,\s*(?:不要再?|别再?|不能再?)\s*(?:用|使用)\s*(?P<old>{_FMT})",
    )
)
_UNKNOWN_PROJECTS = {"", "unknown", "unbound", "(unknown)", "__unbound__"}


def rule_from_message(message, *, previous=""):
    if not isinstance(message, str):
        return None
    quote = message.strip()
    if not 5 <= len(quote) <= 220 or _EXCLUDED.search(quote) or _TRIGGER_DESIGN.search(quote):
        return None
    text = unicodedata.normalize("NFKC", quote).strip()
    if habit_signals.TRANSIENT.search(text) or _EXCLUDED.search(text):
        return None
    text = habit_signals.durable_clause(text)
    if not text:
        return None
    intro = _INTRO.match(text)
    rule = (text[intro.end() :] if intro else text).strip().rstrip("。.!！").strip()
    if re.search(r"(?:吗|呢|是不是|可不可以|能不能|要不要|是否)$", rule) or re.match(
        r"^(?:是不是|可不可以|能不能|要不要|是否)", rule
    ):
        return None
    alias = habit_signals.decision_alias(rule, previous)
    if alias:
        return alias
    for pattern in _FORMAT_CHANGES:
        match = pattern.fullmatch(rule)
        if match:
            subject = match["subject"].strip()
            old, new = (match[k].lower().replace("excel", "xlsx") for k in ("old", "new"))
            return json.dumps(["export_format", subject, old, new], ensure_ascii=False), rule
    durable = habit_signals.DURABLE.match(rule) or habit_signals.SUFFIX.search(rule)
    if not intro and not _NEGATIVE.match(text) and not durable:
        return None
    if durable and not intro:
        rule = habit_signals.SUFFIX.sub("", re.sub(r"^(?:请|你)?(?:以后|今后)[, ]*", "", rule)).strip()
    if len(rule) < 4 or not _ACTION.search(rule):
        return None
    key = re.sub(r"^(?:请|你)?(?:别再|不要再|不能再|别|不要|不能)", "不要", rule)
    key = re.sub(r"([,，])\s*(?:改用|要用|换成|改为使用)", r"\1用", key)
    key = re.sub(r"(?i)^do not\b", "don't", key)
    key = re.sub(r"(?i)\b(?:excel|xlsx)\b", "xlsx", key)
    # Preserve whitespace between words, file names, flags, numbers and punctuation.
    key = re.sub(r"\s+", " ", key).strip()
    key = re.sub(r"\s*([,，])\s*", ",", key)
    return key, rule


def _user_message(record, adapter):
    row = record.raw_event or {}
    if row.get("isMeta") or row.get("isSidechain") or row.get("isCompactSummary"):
        return ""
    payload = row.get("payload") or {}
    typ = row.get("type")
    if adapter == "antigravity" and row:
        if typ != "USER_INPUT" or row.get("source") != "USER_EXPLICIT":
            return ""
        from evolvmem.antigravity_transcript import clean_user_request
        return clean_user_request(row.get("content"))
    if typ in ("event_msg", "response_item") and adapter == "codex":
        if not isinstance(payload, dict):
            return ""
        if typ == "event_msg" and payload.get("type") == "user_message":
            text = payload.get("message")
            return events._user_input(text) if isinstance(text, str) else ""
        if payload.get("type") != "message" or payload.get("role") != "user":
            return ""
        parts = payload.get("content")
        if isinstance(parts, str):
            return events._user_input(parts)
        if isinstance(parts, list):
            return events._user_input("\n".join(
                p.get("text", "")
                for p in parts
                if isinstance(p, dict)
                and p.get("type") == "input_text"
                and isinstance(p.get("text"), str)
            ))
    if adapter == "claude" and isinstance(row.get("message"), dict):
        msg = row["message"]
        if msg.get("role") != "user" or row.get("parent_tool_use_id") or row.get("toolUseResult"):
            return ""
        parts = msg.get("content", "")
        if isinstance(parts, list):
            return "\n".join(
                p["text"]
                for p in parts
                if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
            )
        return parts if isinstance(parts, str) else ""
    if adapter == "dsh" and typ == "user/message":
        messages = events._extract_from_dsh([row])
        return messages[0]["text"] if messages else ""
    if adapter == "kimi" and typ:
        parsed = events._extract_from_kimi([row])
        if parsed:
            return parsed[0].get("text", "") if parsed[0].get("role") == "user" else ""
    if record.role == "user":
        return record.content
    return ""


def _is_inherited(session):
    for record in session.records:
        raw = record.raw_event or {}
        if raw.get("isSidechain") or raw.get("forkedFrom") or raw.get("isFork"):
            return True
        if raw.get("type") == "antigravity_session":
            from evolvmem.antigravity_transcript import workspace_details
            if workspace_details([raw])["subagent"]:
                return True
        if raw.get("type") == "session_meta":
            meta = raw.get("payload") or {}
            source = meta.get("source")
            if (
                meta.get("forked_from_id")
                or meta.get("forked_from_session_id")
                or meta.get("parent_session_id")
                or (isinstance(source, dict) and ("subagent" in source or "thread_spawn" in source))
                or (isinstance(source, str) and "subagent" in source.lower())
            ):
                return True
    return False


def _session_id(summary):
    if summary.logical_session_id:
        return summary.logical_session_id
    external = (summary.external_session_id or summary.session_id or "").strip()
    # The capture ledger uses hash(device, conversation):hash(snapshot).
    if re.fullmatch("[0-9a-f]{64}:[0-9a-f]{64}", external):
        return external.split(":", 1)[0]
    return external


def _group_id(owner, project, key):
    encoded = json.dumps([owner, project, key], ensure_ascii=False, separators=(",", ":")).encode()
    return "habit-" + hashlib.sha256(encoded).hexdigest()


def _record(conn, owner, project, group, sid, source, track, idx, rule, quote, links):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (group,))
    added = conn.execute(
        """INSERT INTO habit_observations
        (owner_id,project,group_uid,session_id,source_ref,source_track,event_index,rule_text,user_quote)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING 1""",
        (owner, project, group, sid, source, track, idx, rule, quote),
    ).fetchone()
    if any(links) and conn.execute("SELECT to_regclass('habit_observation_links')").fetchone()[0]:
        # Progressive uploads can include a later response. Join on the original
        # correction itself, never on the conversation id alone.
        conn.execute(
            """INSERT INTO habit_observation_links AS old
                (owner_id,project,group_uid,session_id,source_ref,event_index,before_event,after_event,confirmation_event)
            SELECT owner_id,project,group_uid,session_id,%s,event_index,%s,%s,%s FROM habit_observations
            WHERE owner_id=%s AND project=%s AND group_uid=%s AND session_id=%s AND event_index=%s AND user_quote=%s
            ON CONFLICT (owner_id,project,group_uid,session_id) DO UPDATE SET
                source_ref=excluded.source_ref, before_event=excluded.before_event, after_event=excluded.after_event,
                confirmation_event=excluded.confirmation_event
            WHERE (old.confirmation_event IS NULL AND excluded.confirmation_event IS NOT NULL)
               OR (old.after_event IS NULL AND excluded.after_event IS NOT NULL)""",
            (source,*links,owner,project,group,sid,idx,quote),
        )
    if added:
        _refresh_candidate(conn, owner, project, group, sid, track)


def _withdraw(conn, owner, project, group, sid, source, track, idx, withdrawal_event):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (group,))
    if conn.execute(
        """INSERT INTO habit_withdrawals
            (owner_id,project,group_uid,session_id,source_ref,correction_event,withdrawal_event)
        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING 1""",
        (owner,project,group,sid,source,idx,withdrawal_event),
    ).fetchone():
        _refresh_candidate(conn, owner, project, group, sid, track)


def _refresh_candidate(conn, owner, project, group, sid, track):
    examples = conn.execute(
        """SELECT source_ref,event_index,session_id,rule_text FROM habit_correction_evidence
        WHERE owner_id=%s AND group_uid=%s ORDER BY recorded_at,session_id LIMIT 8""",
        (owner, group),
    ).fetchall()
    if len(examples) < 2:
        # Invalidate only an undecided inference, not an accepted or rejected
        # rule. Preserve provenance so independent evidence can reopen it.
        conn.execute(
            """UPDATE experience_proposals SET state='quarantined', updated_at=now(),
               payload_json=payload_json || '{"evidence_withdrawn":true}'::jsonb
            WHERE uid=%s AND owner_id=%s AND state='review' AND kind='habit'
              AND payload_json->>'formation'='repeated_correction'""", (group,owner))
        return
    rule = examples[0][3]
    evidence = json.dumps(
        [
            dict(source=ref, event=event, session_id=session_id, library="personal")
            for ref, event, session_id, _ in examples
        ],
        ensure_ascii=False,
    )
    conn.execute(
        """INSERT INTO experience_proposals AS p
        (uid,owner_id,op,category,kind,problem,solution,reusable_experience,scope,payload_json,
         evidence_json,source_kind,source_track,agent_client,model,actor_id,session_id,request_id,state)
        VALUES (%s,%s,'add','系统环境经验','habit',%s,%s,%s,%s::jsonb,
                '{"formation":"repeated_correction"}',%s::jsonb,'pipeline',%s,'habit-observer','',%s,%s,%s,'review')
        ON CONFLICT (uid) DO UPDATE SET evidence_json=excluded.evidence_json,updated_at=now(),
            state='review', payload_json=p.payload_json-'evidence_withdrawn'
            WHERE p.owner_id=excluded.owner_id AND p.payload_json->>'formation'='repeated_correction'
              AND ((p.state='review' AND p.evidence_json IS DISTINCT FROM excluded.evidence_json)
                OR (p.state='quarantined' AND p.payload_json->>'evidence_withdrawn'='true'))""",
        (
            group,
            owner,
            "在项目「" + project + "」中反复纠正同一做法",
            rule,
            rule,
            json.dumps({"project": project}),
            evidence,
            track,
            owner,
            sid,
            group,
        ),
    )


def _scan_version(summary):
    return "dialogue-v2:" + str(summary.created_at)


def scan_session(conn, owner, session, track):
    """Called only with personally owned, visible sessions. Never writes a note."""
    s = session.summary
    project = (s.project or "").strip()
    sid = _session_id(s)
    if (
        not owner
        or not session.records
        or s.library != "personal"
        or (s.history_owner_id is not None and s.history_owner_id != owner)
        or not sid
        or project.lower() in _UNKNOWN_PROJECTS
        or track not in ("live", "backfill")
    ):
        return
    observed = {}
    withdrawn = {}
    previous = None
    if not _is_inherited(session):
        for turn, before, after, confirm in habit_signals.exchanges(session.records, s.adapter, _user_message):
            match = rule_from_message(turn.text, previous=before.text if before else "")
            if previous and habit_signals.withdraws_previous(turn.text, previous[0], match[0] if match else ""):
                _, old_group, old_index = previous
                observed.pop(old_group, None)
                withdrawn[old_group] = (old_index, turn.index)
            previous = None
            if match:
                key, rule = match
                links = (before.index if before else None, after.index if after else None, confirm)
                group = _group_id(owner, project, key)
                observed.setdefault(group, (turn.index, rule, turn.text, links))
                previous = key, group, turn.index
    for group in sorted(observed.keys() | withdrawn.keys()):
        if group in withdrawn:
            _withdraw(conn, owner, project, group, sid, s.source_ref, track, *withdrawn[group])
        else:
            _record(conn, owner, project, group, sid, s.source_ref, track, *observed[group])
    if s.source_ref.startswith("archive:"):
        conn.execute(
            """INSERT INTO habit_scanned_archives(owner_id,source_ref,source_version) VALUES (%s,%s,%s)
            ON CONFLICT(owner_id,source_ref) DO UPDATE SET source_version=excluded.source_version
            WHERE habit_scanned_archives.source_version<>excluded.source_version""",
            (owner, s.source_ref, _scan_version(s)),
        )


def scan_live(conn, owner, reader, summaries, limit, *, read_budget=None):
    """Inspect a bounded batch independently of model transport, budget or circuit state."""
    if not summaries:
        return dict(scanned=0, errors=0)
    # The live reader orders newest first. Consider only the latest snapshot of each chat.
    latest = {}
    for summary in summaries:
        latest.setdefault((summary.adapter, _session_id(summary)), summary)
    summaries = list(latest.values())
    refs = [s.source_ref for s in summaries]
    done = dict(
        conn.execute(
            """SELECT source_ref,source_version FROM habit_scanned_archives
        WHERE owner_id=%s AND source_ref=ANY(%s)""",
            (owner, refs),
        ).fetchall()
    )
    from .pipeline.live_sources import MAX_TICK_BYTES, NORMAL_SOURCE_BYTES, exceeds_size
    read_budget = read_budget if read_budget is not None else {'bytes':0}
    scanned = errors = large = 0
    for s in summaries:
        if scanned + errors >= limit:
            break
        if (
            not s.source_ref.startswith("archive:")
            or s.library != "personal"
            or (s.history_owner_id is not None and s.history_owner_id != owner)
            or (s.project or "").strip().lower() in _UNKNOWN_PROJECTS
            or not (s.external_session_id or s.session_id)
            or done.get(s.source_ref) == _scan_version(s)
        ):
            continue
        if exceeds_size(s, require_size=getattr(reader, 'requires_known_archive_size', False)):
            large += 1
            continue
        size = s.source_bytes or 0
        if ((size > NORMAL_SOURCE_BYTES and read_budget['bytes']) or
                (size <= NORMAL_SOURCE_BYTES and read_budget['bytes'] + size > MAX_TICK_BYTES)):
            read_budget['exhausted'] = True
            break
        read_budget['bytes'] += size
        try:
            with conn.transaction():
                recovered = getattr(s, "habit_scope_recovered", False)
                session = reader.get_habit_session(s) if recovered else reader.get_session(s.source_ref)
                if recovered and session is None:
                    # Visibility or project may have changed since the page was listed.
                    continue
                if session and session.records:
                    # Already-open private archives can fill gaps without a
                    # second read. Keep this separate from real-time receipts.
                    if (not recovered and session.native_records and session.summary.history_owner_id==owner
                            and session.summary.source_ref == s.source_ref):
                        from .backfill import pitfall_observations
                        pitfall_observations.scan_session(conn,owner,session)
                    scan_session(conn, owner, session, "live")
                    scanned += 1
                else:
                    errors += 1
                    log.warning("Personal habit check awaiting records for source %s", s.source_ref)
        except Exception:
            log.exception("Personal habit check failed for source %s", s.source_ref)
            errors += 1
        if size > NORMAL_SOURCE_BYTES:
            read_budget['exhausted'] = True
            break
    result = dict(scanned=scanned, errors=errors)
    if large:
        result['deferred_size'] = large
    return result


def scan_recent(conn, owner, reader, since, limit):
    """Page over real chats, skipping snapshots previously checked by a successful tick."""
    list_sessions = getattr(reader, "list_habit_sessions", reader.list_sessions)
    limit = max(1, min(int(limit), 100))
    page_size = max(50, limit * 2)
    scanned = errors = offset = large = 0
    read_budget = {'bytes':0}
    while scanned + errors < limit:
        page = list_sessions(since=since, limit=page_size, offset=offset)
        if not page:
            break
        result = scan_live(conn, owner, reader, page, limit - scanned - errors, read_budget=read_budget)
        scanned += result["scanned"]
        errors += result["errors"]
        large += result.get("deferred_size",0)
        if len(page) < page_size or read_budget.get('exhausted'):
            break
        offset += len(page)
    result = {"scanned": scanned, "errors": errors}
    if large:
        result['deferred_size'] = large
    return result


def dashboard(conn, owner, private):
    active = conn.execute(
        """SELECT n.id,n.reusable_experience,n.scope->>'project',n.origin,
        p.payload_json->>'formation',n.problem,n.solution FROM experience_notes n
        LEFT JOIN experience_proposals p ON n.proposal_uid=p.uid AND n.owner_id=p.owner_id
        WHERE n.owner_id=%s AND n.kind='habit' AND n.status='active' AND n.deleted_at IS NULL
        ORDER BY n.updated_at DESC,n.id""",
        (owner,),
    ).fetchall()
    result = {
        "active": [
            dict(
                id=uid,
                rule=rule,
                project=project,
                problem=problem,
                solution=solution,
                origin="explicit"
                if origin == "manual"
                else "confirmed_inference"
                if formation == "repeated_correction"
                else "historical",
            )
            for uid, rule, project, origin, formation, problem, solution in active
        ],
        "pending": [],
    }
    if not private:
        return result
    confirmed = {h["id"]: h for h in result["active"] if h["origin"] == "confirmed_inference"}
    if confirmed:
        for note_id, sid, ref, idx, quote in conn.execute(
            """SELECT n.id,h.session_id,h.source_ref,h.event_index,h.user_quote
            FROM experience_notes n JOIN experience_proposals p ON p.uid=n.proposal_uid AND p.owner_id=n.owner_id
            CROSS JOIN LATERAL jsonb_array_elements(p.evidence_json) WITH ORDINALITY AS item(ptr,position)
            JOIN habit_correction_evidence h ON h.group_uid=p.uid AND h.owner_id=p.owner_id
                AND h.session_id=item.ptr->>'session_id' AND h.source_ref=item.ptr->>'source'
            WHERE n.owner_id=%s AND n.id=ANY(%s) ORDER BY n.id,item.position""",
            (owner, list(confirmed)),
        ).fetchall():
            confirmed[note_id].setdefault("evidence", []).append(
                dict(session_id=sid, source=ref, event=idx, quote=quote)
            )
    result["single_rules"] = conn.execute(
        """SELECT count(*) FROM (SELECT group_uid FROM habit_correction_evidence
        WHERE owner_id=%s GROUP BY group_uid HAVING count(*)=1) singles""",
        (owner,),
    ).fetchone()[0]
    result["rejected"] = []
    records = conn.execute(
        """SELECT p.uid,p.reusable_experience,p.scope->>'project',p.state,
             (SELECT count(*) FROM habit_correction_evidence h WHERE h.owner_id=p.owner_id AND h.group_uid=p.uid),
             COALESCE(r.note,''),r.user_reason
        FROM experience_proposals p LEFT JOIN review_decisions r ON r.proposal_uid=p.uid AND r.owner_id=p.owner_id
        WHERE p.owner_id=%s AND p.kind='habit' AND p.payload_json->>'formation'='repeated_correction'
          AND ((p.state='review' AND r.review_id IS NULL) OR r.user_verdict='reject')
        ORDER BY p.created_at DESC,p.uid""",
        (owner,),
    ).fetchall()
    keys = [r[0] for r in records]
    examples = {}
    if keys:
        for group, sid, ref, idx, quote in conn.execute(
            """SELECT group_uid,session_id,source_ref,event_index,user_quote
            FROM (SELECT h.*,row_number() OVER (PARTITION BY group_uid ORDER BY recorded_at,session_id) AS position
                FROM habit_correction_evidence h WHERE owner_id=%s AND group_uid=ANY(%s)) observed
            WHERE position<=8 ORDER BY group_uid,position""",
            (owner, keys),
        ).fetchall():
            examples.setdefault(group, []).append(
                dict(session_id=sid, source=ref, event=idx, quote=quote)
            )
    for uid, rule, project, state, count, note, reason in records:
        result["pending" if state == "review" else "rejected"].append(
            dict(
                uid=uid,
                rule=rule,
                project=project,
                count=count,
                evidence=examples.get(uid, []),
                note=note,
                reason=reason,
            )
        )
    _add_event_links(conn, owner, [*confirmed.values(), *result["pending"], *result["rejected"]])
    return result


def _add_event_links(conn, owner, items):
    lookup = {
        (item["project"], ev["session_id"], ev["event"]): ev
        for item in items for ev in item.get("evidence", [])
    }
    if not lookup or not conn.execute("SELECT to_regclass('habit_observation_links')").fetchone()[0]:
        return
    for project, sid, event, ref, before, after, confirmation in conn.execute(
        """SELECT project,session_id,event_index,source_ref,before_event,after_event,confirmation_event
        FROM habit_observation_links WHERE owner_id=%s AND session_id=ANY(%s)""",
        (owner, list({k[1] for k in lookup})),
    ).fetchall():
        ev = lookup.get((project, sid, event))
        if ev is not None:
            ev["context"] = {k:v for k,v in dict(source=ref, before=before, after=after,
                                                 confirmation=confirmation).items() if v is not None}
