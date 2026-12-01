"""Owner-only effect counts. The two source tracks never lend each other observations."""
from __future__ import annotations

from datetime import timedelta

from .delivery import HOOK_SURFACES
from .gate.category_policy import TRACKS, owner_control


METER_MIGRATION = '016_effects_and_gate_control.sql'
DEFINITIONS = {
    'repeat_correction': (
        '重复纠正率', '%', '同一规则已有更早纠正会话的条数', '窗口内已记录的纠正会话与规则对数',
        'habit_correction_evidence', '按纠正入库时间归窗。同轨、同项目、同规则在一个会话只计一次，更早的记录可在窗口之前。'),
    'repeat_pitfall': (
        '重复踩坑率', '%', '相同错误签名已有更早出错会话的条数', '窗口内首次发生该错误的会话与签名对数',
        'experience_pitfall_events', '实时按服务端首次观测，回填按带时区的原生报错时间归窗。回填先观察到的同一报错随后收到实时回执时，归入实时并保留原时间。同轨、同项目、同签名在一个会话只计首次，包含未命中经验的错误。'),
    'injection_use': (
        '注入使用率', '%', '原文证据确认已采用的交付次数', '原文证据确认采用或未采用的交付次数',
        'retrieval_impressions → experience_notes → experience_proposals',
        '按实际交付时间归窗。只计本人收到的本人经验 Hook 注入，按经验来源提案归轨。待分析和证据不清的交付列为未知。'),
    'tokens_per_entry': (
        '单条入库成本', 'token/条', '本轨本人成本窗口内的模型输入与输出 token 总数', '同一窗口内经提案新建并直接生效的不同经验数',
        'llm_calls → 按本人和轨道汇总；experience_events → experience_proposals',
        '取最近 30 天与启用归属计量之后的交集，含未入库候选的模型开销。只汇总有本人归属、且输入和输出均有回执的调用。有本人用量缺口则显示未记录。历史无归属调用保留未知。'),
    'model_pass': (
        '模型通过率', '%', '有模型署名且已采纳的提案数', '有模型署名且已采纳或驳回的提案数',
        'experience_proposals', '按提案创建时间归窗，使用截至读取时的最终状态。按提案计数，合并、待审和隔离另计。'),
}


def measurement(numerator, denominator, *, observed=None, unit='%', incomplete=False):
    observed = denominator if observed is None else observed
    if incomplete or numerator is None:
        value, status = None, 'unrecorded'
    elif denominator == 0:
        value, status = None, 'insufficient'
    else:
        scale = 100 if unit == '%' else 1
        value, status = numerator * scale / denominator, 'measured'
    return dict(numerator=numerator, denominator=denominator, observed=observed, value=value, status=status)


def _recurrences(conn, owner, start, end, *, pitfall):
    # These identifiers are fixed by the two source schemas. No request value enters SQL text.
    table, key, stamp = (('experience_pitfall_events', 'signature', 'observed_at') if pitfall else
                         ('habit_correction_evidence', 'group_uid', 'recorded_at'))
    rows = conn.execute(f"""
        WITH sessions AS (
            SELECT source_track, project, {key}, session_id, min({stamp}) AS first_at
            FROM {table} WHERE owner_id=%s AND {stamp}<%s AND project<>'' AND session_id<>'' AND {key}<>''
            GROUP BY source_track,project,{key},session_id
        ), observations AS (
            SELECT source_track,first_at,min(first_at) OVER (PARTITION BY source_track,project,{key}) AS earliest
            FROM sessions
        )
        SELECT source_track,count(*) FILTER (WHERE earliest<first_at),count(*)
        FROM observations WHERE first_at>=%s GROUP BY source_track""", (owner, end, start)).fetchall()
    return {track: measurement(n, d) for track, n, d in rows}


def _injections(conn, owner, start, end):
    rows = conn.execute("""
        WITH delivered AS (
            SELECT p.source_track,CASE WHEN i.usage_result->'source'->>'sha256' ~ '^[a-f0-9]{64}$'
                AND NULLIF(i.usage_result->'source'->>'archive_id', '') IS NOT NULL
                AND (i.usage_result @? '$.evidence[*] ? (@.line.type() == "number" && @.line >= 1 && @.kind == "user")'
                    OR (i.usage_result->>'adoption'='used'
                        AND i.usage_result @? '$.evidence[*] ? (@.line.type() == "number" && @.line >= 1 && @.kind == "call")'
                        AND i.usage_result @? '$.evidence[*] ? (@.line.type() == "number" && @.line >= 1 && @.kind == "result")'))
                THEN i.usage_result->>'adoption' END AS adoption
            FROM retrieval_impressions i
            LEFT JOIN experience_notes n ON n.id=i.item_uid AND n.owner_id=i.owner_id
            LEFT JOIN experience_proposals p ON p.uid=n.proposal_uid AND p.owner_id=n.owner_id
            WHERE i.owner_id=%s AND i.recipient_id=%s AND i.delivery_state='delivered'
                AND i.delivery_id IS NOT NULL AND i.delivery_evidence='hook_output_written' AND i.channel=ANY(%s)
                AND i.delivered_at>=%s AND i.delivered_at<%s
        )
        SELECT source_track,count(*) FILTER (WHERE adoption='used'),
               count(*) FILTER (WHERE adoption IN ('used','not_used')),count(*)
        FROM delivered GROUP BY source_track""", (owner, owner, list(HOOK_SURFACES), start, end)).fetchall()
    return ({t: measurement(n, d, observed=total) for t, n, d, total in rows if t},
            sum(total for t, _, _, total in rows if t is None))


def _cost(conn, owner, start, end):
    receipt = conn.execute('SELECT applied_at FROM experience_schema_migrations WHERE version=%s',
                           (METER_MIGRATION,)).fetchone()
    if not receipt or receipt[0] is None:
        return {track: measurement(None,None,unit='token/条',incomplete=True) for track in TRACKS}, None
    since = max(start, receipt[0])
    rows = conn.execute("""
        WITH calls AS (
            SELECT track,count(*) AS calls,sum(input_tokens::bigint+output_tokens) FILTER (WHERE outcome='ok' AND usage_reported) AS tokens,
                   count(*) FILTER (WHERE outcome<>'ok' OR usage_reported IS DISTINCT FROM true) AS missing_usage
            FROM llm_calls WHERE owner_id=%(owner)s AND NOT is_shadow AND created_at >= %(since)s AND created_at < %(end)s
                AND outcome<>'budget_deferred'
            GROUP BY track
        ), admissions AS (
            SELECT p.source_track,count(DISTINCT e.note_id) AS entries
            FROM experience_events e JOIN experience_proposals p ON p.uid=e.proposal_uid AND p.owner_id=e.owner_id
            WHERE e.owner_id=%(owner)s AND e.action='create' AND e.after_json->>'status'='active'
                AND p.source_kind IN ('agent','pipeline') AND e.created_at >= %(since)s AND e.created_at < %(end)s
            GROUP BY p.source_track
        ), gaps AS (
            SELECT DISTINCT c.track FROM llm_calls c
            WHERE c.owner_id IS NULL AND NOT c.is_shadow AND c.created_at >= %(since)s AND c.created_at < %(end)s
            AND (EXISTS(SELECT 1 FROM experience_proposals p WHERE p.owner_id=%(owner)s AND p.source_track=c.track
                        AND p.uid=c.proposal_uid)
              OR EXISTS(SELECT 1 FROM pipeline_segment_runs s WHERE s.owner_id=%(owner)s AND s.track=c.track
                        AND s.session_id=c.session_id AND NOT s.is_shadow))
        )
        SELECT t.track,c.calls,c.tokens,coalesce(a.entries,0),g.track IS NOT NULL,coalesce(c.missing_usage,0)
        FROM (VALUES ('live'),('backfill')) t(track)
        LEFT JOIN calls c USING(track) LEFT JOIN admissions a ON a.source_track=t.track LEFT JOIN gaps g ON g.track=t.track
        """, {'owner':owner, 'since':since, 'end':end}).fetchall()
    result = {}
    for track, calls, tokens, entries, gap, missing_usage in rows:
        result[track] = measurement(int(tokens) if tokens is not None else None, entries,
                                    observed=calls or 0, unit='token/条', incomplete=gap or bool(missing_usage))
        result[track]['unattributed_calls_possible'] = gap
        result[track]['missing_usage_calls'] = missing_usage
    return result, since


def _model_pass(conn, owner, start, end):
    rows = conn.execute("""
        SELECT source_track,agent_client,model,count(*) FILTER (WHERE state='accepted'),
               count(*) FILTER (WHERE state IN ('accepted','rejected')),count(*)
        FROM experience_proposals WHERE owner_id=%s AND source_kind IN ('agent','pipeline')
            AND btrim(lower(model)) NOT IN ('','unknown') AND created_at >= %s AND created_at < %s
        GROUP BY source_track,agent_client,model ORDER BY source_track,agent_client,model
        """, (owner, start, end)).fetchall()
    totals = {t: [0, 0, 0] for t in TRACKS}
    models = []
    for track, client, model, n, d, observed in rows:
        models.append(dict(track=track, client=client, model=model, **measurement(n, d, observed=observed)))
        totals[track][0] += n
        totals[track][1] += d
        totals[track][2] += observed
    return {t: measurement(n,d,observed=o) for t,(n,d,o) in totals.items()}, models


def _pitfall_coverage(conn, owner):
    row = conn.execute("""WITH sources AS (
         SELECT source_ref FROM backfill_jobs WHERE owner_id=%s AND NOT is_shadow AND status IN ('completed','skipped_zero_moments')
         UNION SELECT source_ref FROM experience_pitfall_backfill_scans WHERE owner_id=%s)
         SELECT count(*) FILTER (WHERE s.status='checked'),count(*) FILTER (WHERE s.status='partial'),
                count(*) FILTER (WHERE s.status='unavailable'),count(*) FILTER (WHERE s.source_ref IS NULL),
                coalesce(sum(s.missing_time),0)
         FROM sources k LEFT JOIN experience_pitfall_backfill_scans s ON s.source_ref=k.source_ref AND s.owner_id=%s""",
         (owner,owner,owner)).fetchone()
    return dict(zip(('checked','partial','unavailable','unscanned','missing_time'),map(int,row)))


def dashboard(conn, owner):
    end = conn.execute('SELECT clock_timestamp()').fetchone()[0]
    start = end - timedelta(days=30)
    injections, untracked = _injections(conn, owner, start, end)
    cost, meter_start = _cost(conn, owner, start, end)
    passes, models = _model_pass(conn, owner, start, end)
    values = {'repeat_correction': _recurrences(conn, owner, start, end, pitfall=False),
              'repeat_pitfall': _recurrences(conn, owner, start, end, pitfall=True),
              'injection_use': injections, 'tokens_per_entry': cost, 'model_pass': passes}
    metrics = []
    for key, (label, unit, numerator, denominator, source, basis) in DEFINITIONS.items():
        metrics.append(dict(key=key, label=label, unit=unit, numerator_label=numerator,
                            denominator_label=denominator, source=source, basis=basis,
                            **{track: values[key].get(track, measurement(0, 0)) for track in TRACKS}))
    return {'window': {'start':start.isoformat(), 'end':end.isoformat(), 'days':30},
            'meter_start':meter_start.isoformat() if meter_start else None, 'metrics':metrics, 'models':models,
            'pitfall_backfill_coverage':_pitfall_coverage(conn, owner),
            'untracked_injections':untracked, 'gate_control':owner_control(conn, owner)}
