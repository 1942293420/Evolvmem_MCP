"""Task 3.6: L2 Value Gate cascade (flash counterfactual test -> strong model blind check)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Literal
import uuid

from evolvmem.experience_v2.llm_meter import BudgetConfig, estimate_tokens, metered_llm

STATIC_PROMPT_MAX_TOKENS = 600
BLIND_INPUT_MAX_TOKENS = 300
_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*\Z', re.IGNORECASE)

L2_PREDICT_SYSTEM_PROMPT = (
    '你是资深工程师，正在参加盲测验证。下面只提供触发范围与问题现象，'
    '请直接给出你推断的核心根因与标准解决办法，要求简洁准确（<=160字），不要提问。'
)

L2_JUDGE_SYSTEM_PROMPT = (
    '你是严格盲测评审员，执行「正向污染审查 + 去路径化对比参考答案与模型盲测答案的一致性判定」。\n'
    '- verdict 填 "reject"（拦截不入库）仅限四类：\n'
    '  0) weak_evidence：参考自身不完备（含“根因未暴露/无法确认/逐项排查/尚未实施”、含“某class/某字段/指定接口”空壳占位词、或仅目录树/一次性磁盘快照）；'
    '业务/数据/preference/decision 给出明确内部口径/映射优先级/边界即为完备，禁按修Bug标准误判；\n'
    '  1) one_off_bug：调工具语法手滑（引号/heredoc/python -c/BOM/三元语法错、路径参数拼错、行号写反、非git跑git、Linux脚本跑Windows），夹带本机路径/文件名也必须 reject；\n'
    '  2) common_knowledge：剥离本机路径/默认安装目录/收尾核验后仍属通用编程或运维常识（如找不到命令就查常见目录加PATH或换venv、DNS/SSH偶发失败先重试、ssh-keygen清指纹、查information_schema核对表列、PowerShell Select-String/Get-Command常规行为、凭据安全不绕过），或AI客户端机制（output.txt/background task/Plan mode/InitializeDefaultDrives）；禁把常规运维动作当私有口径放行；\n'
    '  3) common_knowledge：去路径化后盲测未靠剧透即独立猜中参考的核心具体机制（忽略路径/行号/sha256）。\n'
    '- verdict 填 "pass"（放行入库）：具备具体实证根因、内部业务/数据口径或特定工具/CLI/运行时私有行为（如跨帧eof重建、allow_tenant_fallback=False、精简runtime缺_sqlite3、SIGTERM跳过钩子），且盲测未命中该具体机制或与口径冲突。\n'
    'verdict必须与detail严格一致。仅输出单个 JSON：{"verdict":"reject或pass","reason_code":"common_knowledge|weak_evidence|one_off_bug|task_log","confidence":0.0~1.0,"detail":"<=120字"}。'
)

_DETAIL_PASS_SIGNALS_RE = re.compile(
    r'(?:盲测.{0,22}(?:未命中|未猜中|没命中|没猜中|未复现|与参考.{0,8}冲突)|'
    r'与参考(?:口径)?冲突|口径冲突|属(?:于)?(?:具体)?(?:内部|业务|私有)(?:决策)?口径|'
    r'(?:故|应|予以)放行)'
)
_DETAIL_REJECT_SIGNALS_RE = re.compile(
    r'(?:盲测.{0,14}(?:已独立命中|独立命中|独立猜中|已命中|直接命中|命中参考核心|猜中核心)|'
    r'属(?:于)?通用.{0,12}常识|常规运维常识|通用(?:编程|系统|网络|运维|SQL|编码|跨平台|路径排查)常识|'
    r'不完备|根因未暴露|根因未确认|空壳占位|工具(?:调用)?手滑|单次(?:操作)?失误|'
    r'(?:故|应|予以)(?:拦截|驳回))'
)


def _detect_judge_contradiction(consistent: bool, reason_code: str, detail: str) -> str | None:
    """Detect self-contradictory Judge JSON where verdict disagrees with detail reasoning."""
    text = str(detail or '').strip()
    if not text:
        return None
    has_pass_signal = bool(_DETAIL_PASS_SIGNALS_RE.search(text))
    has_reject_signal = bool(_DETAIL_REJECT_SIGNALS_RE.search(text))
    if consistent:
        # Only check common_knowledge rejections; weak_evidence/one_off_bug/task_log
        # legitimately reject hollow references even when blind prediction missed.
        if reason_code == 'common_knowledge' and has_pass_signal and not has_reject_signal:
            return 'detail_contradicts_reject'
    else:
        if has_reject_signal and not has_pass_signal:
            return 'detail_contradicts_pass'
    return None


@dataclass(frozen=True, slots=True)
class L2ValueOutcome:
    layer: Literal['L2a', 'L2b']
    verdict: Literal['pass', 'reject']
    reason_code: str | None
    confidence: float
    judge_model: str
    detail: str
    flash_prediction: str
    strong_prediction: str
    calls_used: int
    tokens_used: int
    decisions: tuple[dict[str, Any], ...]


def _clip_tokens(text: str, max_tokens: int) -> str:
    cur = str(text or '').strip()
    while estimate_tokens(cur) > max_tokens and len(cur) > 32:
        cur = cur[: int(len(cur) * 0.8)]
    return cur


def _build_blind_problem_prompt(problem: str, scope: dict[str, Any] | None) -> str:
    """Build blind R5 prompt containing ONLY scope + problem (never solution/misbelief), <=300 tokens."""
    scope_txt = json.dumps(scope or {}, ensure_ascii=False, sort_keys=True)
    if estimate_tokens(scope_txt) > 120:
        scope_txt = _clip_tokens(scope_txt, 100)
    raw = f'触发范围: {scope_txt}\n问题现象: {problem.strip()}'
    return _clip_tokens(raw, BLIND_INPUT_MAX_TOKENS)


def _parse_judge_json(raw_text: str) -> tuple[bool, float, str]:
    cleaned = _FENCE_RE.sub('', raw_text or '').strip()
    obj: dict[str, Any] = {}
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            obj = parsed
    except ValueError:
        s, e = cleaned.find('{'), cleaned.rfind('}')
        if s != -1 and e > s:
            try:
                parsed = json.loads(cleaned[s : e + 1])
                if isinstance(parsed, dict):
                    obj = parsed
            except ValueError:
                pass
    raw_v = str(obj.get('verdict') or '').strip().lower()
    if raw_v in ('reject', 'block', 'drop'):
        consistent = True
    elif raw_v in ('pass', 'keep', 'accept'):
        consistent = False
    else:
        raw_c = obj.get('consistent', False)
        if isinstance(raw_c, bool):
            consistent = raw_c
        elif isinstance(raw_c, str):
            consistent = raw_c.strip().lower() in ('true', '1', 'yes')
        else:
            consistent = bool(raw_c)
    try:
        conf = max(0.0, min(1.0, float(obj.get('confidence', 0.5))))
    except (TypeError, ValueError):
        conf = 0.5
    detail = str(obj.get('detail') or '')[:200]
    return consistent, conf, detail


def _parse_judge_reason(raw_text: str) -> str:
    cleaned = _FENCE_RE.sub('', raw_text or '').strip()
    obj: dict[str, Any] = {}
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            obj = parsed
    except ValueError:
        s, e = cleaned.find('{'), cleaned.rfind('}')
        if s != -1 and e > s:
            try:
                parsed = json.loads(cleaned[s : e + 1])
                if isinstance(parsed, dict):
                    obj = parsed
            except ValueError:
                pass
    rc = str(obj.get('reason_code') or '').strip()
    return rc if rc in ('weak_evidence', 'task_log', 'common_knowledge', 'one_off_bug') else 'common_knowledge'


def _run_single_tier(
    conn,
    *,
    stage_prefix: Literal['l2a', 'l2b'],
    model: str,
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]],
    blind_prompt: str,
    solution: str,
    track: Literal['live', 'backfill'],
    session_id: str | None,
    owner_id: str | None,
    proposal_uid: str | None,
    is_shadow: bool,
    budget: BudgetConfig | None,
    category: str = '',
    kind: str = '',
    reusable_experience: str = '',
) -> tuple[str, bool, float, str, int, str]:
    pred_res = metered_llm(
        track=track,
        stage=f'{stage_prefix}_predict',
        model=model,
        messages=[
            {'role': 'system', 'content': L2_PREDICT_SYSTEM_PROMPT},
            {'role': 'user', 'content': blind_prompt},
        ],
        session_id=session_id,
        max_output_tokens=320,
        conn=conn,
        owner_id=owner_id,
        proposal_uid=proposal_uid,
        is_shadow=is_shadow,
        budget=budget,
        transport=transport,
    )
    meta_prefix = f'分类/类型: {category or "未指定"}/{kind or "未指定"}\n' if (category or kind) else ''
    reus_line = f'\n参考可复用规则: {reusable_experience.strip()}' if reusable_experience and reusable_experience.strip() else ''
    judge_user = _clip_tokens(
        f'{meta_prefix}{blind_prompt}\n参考解法: {solution.strip()}{reus_line}\n模型盲测答案: {pred_res.text.strip()}',
        780,
    )
    judge_res = metered_llm(
        track=track,
        stage=f'{stage_prefix}_judge',
        model=model,
        messages=[
            {'role': 'system', 'content': L2_JUDGE_SYSTEM_PROMPT},
            {'role': 'user', 'content': judge_user},
        ],
        session_id=session_id,
        max_output_tokens=240,
        conn=conn,
        owner_id=owner_id,
        proposal_uid=proposal_uid,
        is_shadow=is_shadow,
        budget=budget,
        transport=transport,
    )
    consistent, conf, detail = _parse_judge_json(judge_res.text)
    reason = _parse_judge_reason(judge_res.text)
    return pred_res.text.strip(), consistent, conf, detail, (pred_res.total_tokens + judge_res.total_tokens), reason


def assess_value_cascade(
    conn,
    *,
    problem: str,
    solution: str,
    scope: dict[str, Any] | None = None,
    flash_model: str,
    strong_model: str,
    flash_transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]],
    strong_transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    track: Literal['live', 'backfill'] = 'live',
    session_id: str | None = None,
    owner_id: str | None = None,
    proposal_uid: str | None = None,
    is_shadow: bool = False,
    budget: BudgetConfig | None = None,
    category: str = '',
    kind: str = '',
    reusable_experience: str = '',
) -> L2ValueOutcome:
    """Cascade counterfactual value test: L2a (flash) -> L2b (strong model only on L2a miss)."""
    if estimate_tokens(L2_PREDICT_SYSTEM_PROMPT) > STATIC_PROMPT_MAX_TOKENS or estimate_tokens(L2_JUDGE_SYSTEM_PROMPT) > STATIC_PROMPT_MAX_TOKENS:
        raise ValueError('static_prompt_exceeds_600_tokens')

    blind_prompt = _build_blind_problem_prompt(problem, scope)
    flash_pred, flash_hit, flash_conf, flash_detail, flash_toks, flash_reason = _run_single_tier(
        conn,
        stage_prefix='l2a',
        model=flash_model,
        transport=flash_transport,
        blind_prompt=blind_prompt,
        solution=solution,
        track=track,
        session_id=session_id,
        owner_id=owner_id,
        proposal_uid=proposal_uid,
        is_shadow=is_shadow,
        budget=budget,
        category=category,
        kind=kind,
        reusable_experience=reusable_experience,
    )
    l2a_contradiction = _detect_judge_contradiction(flash_hit, flash_reason, flash_detail)
    l2a_escalated = False
    if flash_hit and l2a_contradiction == 'detail_contradicts_reject':
        # Never let a self-contradictory L2a flash verdict silently kill a proposal;
        # escalate to the L2b strong model for an independent second check.
        flash_hit = False
        l2a_escalated = True

    if flash_hit:
        f_reason = flash_reason or 'common_knowledge'
        default_det = {
            'weak_evidence': '缺少完整根因与已验证解法',
            'one_off_bug': '属于工具手滑或单次操作失误',
            'task_log': '属于一次性任务过程记录',
        }.get(f_reason, 'flash 盲测直接命中，判为通用常识')
        dec_l2a = {
            'layer': 'L2a',
            'verdict': 'reject',
            'reason_code': f_reason,
            'confidence': flash_conf,
            'judge_model': flash_model,
            'detail': (flash_detail or default_det)[:200],
            'meta': {'blind_prompt': blind_prompt, 'model_prediction': flash_pred, 'tokens_used': flash_toks},
        }
        return L2ValueOutcome(
            layer='L2a',
            verdict='reject',
            reason_code=f_reason,
            confidence=flash_conf,
            judge_model=flash_model,
            detail=dec_l2a['detail'],
            flash_prediction=flash_pred,
            strong_prediction='',
            calls_used=2,
            tokens_used=flash_toks,
            decisions=(dec_l2a,),
        )

    l2a_meta: dict[str, Any] = {'blind_prompt': blind_prompt, 'model_prediction': flash_pred, 'tokens_used': flash_toks}
    if l2a_escalated:
        l2a_meta['contradiction_reconciled'] = 'l2a_reject_escalated_to_l2b'
    elif l2a_contradiction == 'detail_contradicts_pass':
        l2a_meta['contradiction_noted'] = 'l2a_detail_contradicts_pass'
    dec_l2a_pass = {
        'layer': 'L2a',
        'verdict': 'pass',
        'reason_code': None,
        'confidence': flash_conf,
        'judge_model': flash_model,
        'detail': (
            f'[L2a理由与结论冲突，移交强模型复核] {flash_detail}' if l2a_escalated
            else (flash_detail or 'flash 盲测未命中，移交强模型复核')
        )[:200],
        'meta': l2a_meta,
    }
    strong_pred, strong_hit, strong_conf, strong_detail, strong_toks, strong_reason = _run_single_tier(
        conn,
        stage_prefix='l2b',
        model=strong_model,
        transport=strong_transport or flash_transport,
        blind_prompt=blind_prompt,
        solution=solution,
        track=track,
        session_id=session_id,
        owner_id=owner_id,
        proposal_uid=proposal_uid,
        is_shadow=is_shadow,
        budget=budget,
        category=category,
        kind=kind,
        reusable_experience=reusable_experience,
    )
    l2b_contradiction = _detect_judge_contradiction(strong_hit, strong_reason, strong_detail)
    l2b_reconciled: str | None = None
    if strong_hit and l2b_contradiction == 'detail_contradicts_reject':
        strong_hit = False
        l2b_reconciled = 'l2b_detail_contradicts_reject'
    elif (not strong_hit) and l2b_contradiction == 'detail_contradicts_pass':
        strong_hit = True
        strong_reason = strong_reason or 'common_knowledge'
        l2b_reconciled = 'l2b_detail_contradicts_pass'

    if strong_hit:
        s_reason = strong_reason or 'common_knowledge'
        default_det = {
            'weak_evidence': '缺少完整根因与已验证解法',
            'one_off_bug': '属于工具手滑或单次操作失误',
            'task_log': '属于一次性任务过程记录',
        }.get(s_reason, '强模型盲测命中，模型本身可推导出解法')
        l2b_meta: dict[str, Any] = {
            'blind_prompt': blind_prompt, 'model_prediction': strong_pred,
            'flash_prediction': flash_pred, 'tokens_used': strong_toks,
        }
        if l2b_reconciled:
            l2b_meta['contradiction_reconciled'] = l2b_reconciled
        dec_l2b = {
            'layer': 'L2b',
            'verdict': 'reject',
            'reason_code': s_reason,
            'confidence': strong_conf,
            'judge_model': strong_model,
            'detail': (strong_detail or default_det)[:200],
            'meta': l2b_meta,
        }
        return L2ValueOutcome(
            layer='L2b',
            verdict='reject',
            reason_code=s_reason,
            confidence=strong_conf,
            judge_model=strong_model,
            detail=dec_l2b['detail'],
            flash_prediction=flash_pred,
            strong_prediction=strong_pred,
            calls_used=4,
            tokens_used=flash_toks + strong_toks,
            decisions=(dec_l2a_pass, dec_l2b),
        )

    l2b_pass_meta: dict[str, Any] = {
        'blind_prompt': blind_prompt, 'model_prediction': strong_pred,
        'flash_prediction': flash_pred, 'tokens_used': strong_toks,
    }
    if l2b_reconciled:
        l2b_pass_meta['contradiction_reconciled'] = l2b_reconciled
    dec_l2b_pass = {
        'layer': 'L2b',
        'verdict': 'pass',
        'reason_code': None,
        'confidence': strong_conf,
        'judge_model': strong_model,
        'detail': (strong_detail or '强模型盲测未命中，确认为高价值私有/经验知识')[:200],
        'meta': l2b_pass_meta,
    }
    return L2ValueOutcome(
        layer='L2b',
        verdict='pass',
        reason_code=None,
        confidence=strong_conf,
        judge_model=strong_model,
        detail=dec_l2b_pass['detail'],
        flash_prediction=flash_pred,
        strong_prediction=strong_pred,
        calls_used=4,
        tokens_used=flash_toks + strong_toks,
        decisions=(dec_l2a_pass, dec_l2b_pass),
    )


def run_l2_value_gate(
    conn,
    proposal_uid: str,
    *,
    flash_model: str,
    strong_model: str,
    flash_transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]],
    strong_transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    gate_mode: str | dict[str, str] = 'review',
    budget: BudgetConfig | None = None,
) -> dict[str, Any]:
    """Run L2a->L2b value gate on an existing proposal and record proposal_decisions."""
    row = conn.execute(
        """
        SELECT owner_id, category, COALESCE(kind, ''), problem, solution, reusable_experience, scope, session_id, source_track
        FROM experience_proposals
        WHERE uid = %s
        FOR UPDATE
        """,
        (proposal_uid,),
    ).fetchone()
    if row is None:
        raise ValueError(f'proposal_not_found: {proposal_uid}')

    owner_id, category, kind, problem, solution, reusable, scope_raw, session_id, track = row
    scope = json.loads(scope_raw) if isinstance(scope_raw, str) else (scope_raw or {})
    outcome = assess_value_cascade(
        conn,
        problem=problem,
        solution=solution,
        scope=scope,
        flash_model=flash_model,
        strong_model=strong_model,
        flash_transport=flash_transport,
        strong_transport=strong_transport,
        track=track,
        session_id=session_id,
        owner_id=owner_id,
        proposal_uid=proposal_uid,
        is_shadow=False,
        budget=budget,
        category=category or '',
        kind=kind or '',
        reusable_experience=reusable or '',
    )

    last_decision_id = ''
    with conn.transaction():
        for dec in outcome.decisions:
            last_decision_id = f"dec-{dec['layer'].lower()}-{uuid.uuid4().hex[:18]}"
            conn.execute(
                """
                INSERT INTO proposal_decisions(
                    decision_id, proposal_uid, layer, verdict, reason_code, confidence, judge_model, detail, meta_json
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    last_decision_id,
                    proposal_uid,
                    dec['layer'],
                    dec['verdict'],
                    dec['reason_code'],
                    dec['confidence'],
                    dec['judge_model'],
                    dec['detail'][:200],
                    json.dumps(dec.get('meta') or {}, ensure_ascii=False),
                ),
            )
        new_state = 'rejected' if outcome.verdict == 'reject' else 'review'
        conn.execute(
            'UPDATE experience_proposals SET state = %s, updated_at = now() WHERE uid = %s',
            (new_state, proposal_uid),
        )

    return {
        'decision_id': last_decision_id,
        'layer': outcome.layer,
        'verdict': outcome.verdict,
        'reason_code': outcome.reason_code,
        'confidence': outcome.confidence,
        'judge_model': outcome.judge_model,
        'detail': outcome.detail,
        'calls_used': outcome.calls_used,
        'tokens_used': outcome.tokens_used,
    }
