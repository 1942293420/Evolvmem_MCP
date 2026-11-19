"""Metered experience extractor converting compressed KeyMoments to §5.3 JSON (Task 3.5)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Literal, Sequence

from evolvmem.experience_v2.gate.rules import L0_LIMITS
from evolvmem.experience_v2.llm_meter import BudgetConfig, estimate_tokens, metered_llm
from evolvmem.experience_v2.pipeline.history_reader import HistoryReader
from evolvmem.experience_v2.pipeline.moments import KeyMoment
from evolvmem.experience_v2.writer import CATEGORIES

STATIC_PROMPT_MAX_TOKENS = 600
MOMENT_INPUT_MAX_TOKENS = 3000
VALID_EXTRACT_KINDS = frozenset({'env_fact', 'pitfall', 'procedure', 'preference', 'decision'})
_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*\Z', re.IGNORECASE)
_WS_RE = re.compile(r'\s+')

EXTRACT_SYSTEM_PROMPT = (
    '你是经验提炼器。逐句阅读片段，先回答：删掉交办和完成回执，下次遇到同一场景还能从原文学到什么？\n'
    '【值得记】有明确依据的内部口径、编码归属、分摊规则、系统状态和切换条件、精确的检索或版本核对规程、用户纠偏与偏好。'
    '原文写明固定对应关系或约定下次沿用时，保留具体值和适用范围，skip_reason 填空字符串。\n'
    '【不值得记】：\n'
    '- tool_fumble：Agent调工具/写临时脚本的手滑与语法参数失误（apply_patch行不匹配或同路径Delete+Add、'
    '内联命令超长os error 206、引号/String.raw截断SyntaxError、直接JSON.parse报错文本、'
    '复合命令退出码与路径不一致、GUI自动化getAXState/坐标点击找开关）；\n'
    '- task_log：只有派活、完成回执或单次统计。例如“用户要求发周报，已发”可跳过。'
    '若同段还写“渠道P按签收日入账，以后沿用”，提炼此口径。\n'
    '- common_knowledge：通用编程/系统常识；\n'
    '- one_off_bug：已修局部行号笔误。\n'
    '【防剧透铁律】：problem只写「任务场景+受阻表象或待决策问题」（<=100字），勿剧透事后根因、用户纠正结论或具体解法！\n'
    '仅输出单个JSON。保留时按下列字段完整填写；跳过时skip_reason填类型:原因，其余字段留空。\n'
    f'{{"skip_reason":"","category":"{"|".join(CATEGORIES)}",'
    '"problem":"<=100字场景与表象(勿剧透根因结论解法)","solution":"<=200字真实根因与具体做法",'
    '"reusable_experience":"<=100字带适用前提的规则","kind":"env_fact|pitfall|procedure|preference|decision",'
    '"misbelief":"<=140字当时误以为何，无则留空","scope":{}}。scope只写有依据的适用条件，未知留空。报错签名由程序核实。'
)


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    moment_id: str
    skipped: bool
    skip_reason: str
    payload: dict[str, Any]
    tokens_used: int
    call_id: int | None = None


class HistoryReaderEvidenceVerifier:
    """HistoryReader-backed EvidenceVerifier compatible with L0 gate without SQLite coupling."""

    def __init__(self, reader: HistoryReader) -> None:
        self._reader = reader

    def verify_all(self, evidence: list[dict[str, Any]]) -> tuple[bool, str]:
        if not isinstance(evidence, list) or not evidence:
            return False, '缺少历史会话证据指针'
        for item in evidence:
            if not self._reader.verify_evidence_pointer(item):
                src = item.get('source') if isinstance(item, dict) else ''
                return False, f'历史证据指针不可核验: {str(src)[:64]}'
        return True, 'ok'


def _clean_line(text: Any, limit: int) -> str:
    single = _WS_RE.sub(' ', str(text or '')).strip()
    if len(single) <= limit:
        return single
    cut = single[:limit]
    floor = max(1, int(limit * 0.65))
    for sep in ('。', '；', '，', ';', ',', ' '):
        pos = cut.rfind(sep)
        if pos >= floor:
            return cut[:pos].rstrip(' ，,;；。. ')
    if cut[-1].isascii() and cut[-1].isalnum() and len(single) > limit and single[limit].isascii() and single[limit].isalnum():
        trimmed = re.sub(r'[A-Za-z0-9_]+$', '', cut).rstrip(' ，,;；.-_')
        if len(trimmed) >= floor:
            return trimmed
    return cut.rstrip(' ，,;；。. ')


def _clip_tokens(text: str, max_tokens: int) -> str:
    cur = text.strip()
    while estimate_tokens(cur) > max_tokens and len(cur) > 64:
        cur = cur[: int(len(cur) * 0.8)]
    return cur


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    stripped = _FENCE_RE.sub('', raw_text or '').strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        start = stripped.find('{')
        end = stripped.rfind('}')
        if start != -1 and end > start:
            try:
                obj = json.loads(stripped[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except ValueError:
                return None
    return None


def _resolve_verified_evidence(
    moment: KeyMoment,
    *,
    library: str,
    valid_record_indices: Sequence[int],
    native_positions: bool = False,
) -> list[dict[str, Any]]:
    src = moment.session_id
    pointer = moment.evidence_pointers[0] if moment.evidence_pointers else {}
    anchor = pointer.get("native_anchor_position")
    if native_positions or anchor is not None:
        positions = [moment.event_range[0] if anchor is None else anchor]
        if moment.kind == 'fail_to_success' and moment.event_range[1] != positions[0]:
            positions.append(moment.event_range[1])
        if not all(0 <= pos < len(valid_record_indices) for pos in positions):
            return []
        return [
            {'library': library or 'default', 'source': moment.evidence_pointers[0]['source_ref'],
             'event': valid_record_indices[pos], 'line_no': valid_record_indices[pos]}
            for pos in positions
        ] if moment.evidence_pointers else []
    ev_num = max(1, int(moment.event_range[0]) if moment.event_range else 1)
    if moment.evidence_pointers:
        ptr = moment.evidence_pointers[0]
        src = str(ptr.get('source_ref') or ptr.get('source') or src)
        raw_range = ptr.get('event_range')
        if isinstance(raw_range, (list, tuple)) and raw_range:
            ev_num = max(1, int(raw_range[0]) or 1)
    if valid_record_indices:
        ordered = sorted({int(i) for i in valid_record_indices if int(i) >= 1})
        if ordered and ev_num not in ordered:
            ev_num = min(ordered, key=lambda x: abs(x - ev_num))
    return [{'library': library or 'default', 'source': src, 'event': int(ev_num)}]


def extract_moment(
    conn,
    moment: KeyMoment,
    *,
    model: str,
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]],
    track: Literal['live', 'backfill'] = 'live',
    owner_id: str | None = None,
    library: str = 'default',
    valid_record_indices: Sequence[int] = (),
    native_positions: bool = False,
    is_shadow: bool = False,
    budget: BudgetConfig | None = None,
    max_output_tokens: int = 800,
) -> ExtractionResult:
    """Extract at most one structured experience (§5.3) from a bounded KeyMoment snippet."""
    if estimate_tokens(EXTRACT_SYSTEM_PROMPT) > STATIC_PROMPT_MAX_TOKENS:
        raise ValueError('static_prompt_exceeds_600_tokens')

    user_content = _clip_tokens(
        f'关键时刻类型: {moment.kind}\n标题: {moment.title}\n片段:\n{moment.snippet_text}',
        MOMENT_INPUT_MAX_TOKENS,
    )
    messages = [
        {'role': 'system', 'content': EXTRACT_SYSTEM_PROMPT},
        {'role': 'user', 'content': user_content},
    ]
    llm_res = metered_llm(
        track=track,
        stage='extract',
        model=model,
        messages=messages,
        session_id=moment.session_id,
        max_output_tokens=max_output_tokens,
        conn=conn,
        owner_id=owner_id,
        is_shadow=is_shadow,
        budget=budget,
        transport=transport,
    )
    obj = _parse_json_object(llm_res.text)
    if obj is None:
        return ExtractionResult(
            moment_id=moment.moment_id,
            skipped=True,
            skip_reason='invalid_json_output',
            payload={},
            tokens_used=llm_res.total_tokens,
            call_id=llm_res.call_id,
        )

    skip_reason = _clean_line(obj.get('skip_reason'), 160)
    problem = _clean_line(obj.get('problem'), L0_LIMITS['problem'])
    solution = _clean_line(obj.get('solution'), L0_LIMITS['solution'])
    reusable = _clean_line(obj.get('reusable_experience'), L0_LIMITS['reusable_experience'])
    if skip_reason or not (problem and solution and reusable):
        return ExtractionResult(
            moment_id=moment.moment_id,
            skipped=True,
            skip_reason=skip_reason or 'empty_core_fields',
            payload={},
            tokens_used=llm_res.total_tokens,
            call_id=llm_res.call_id,
        )

    category = str(obj.get('category') or '').strip()
    if category not in CATEGORIES:
        category = '系统环境经验'
    kind = str(obj.get('kind') or '').strip()
    if kind not in VALID_EXTRACT_KINDS:
        kind = 'pitfall'
    misbelief = _clean_line(obj.get('misbelief'), L0_LIMITS['misbelief'])
    scope = obj.get('scope') if isinstance(obj.get('scope'), dict) else {}
    evidence = _resolve_verified_evidence(moment, library=library, valid_record_indices=valid_record_indices,
                                          native_positions=native_positions)

    payload = {
        'category': category,
        'problem': problem,
        'solution': solution,
        'reusable_experience': reusable,
        'kind': kind,
        'misbelief': misbelief,
        'scope': scope,
        'evidence': evidence,
        'skip_reason': '',
    }
    return ExtractionResult(
        moment_id=moment.moment_id,
        skipped=False,
        skip_reason='',
        payload=payload,
        tokens_used=llm_res.total_tokens,
        call_id=llm_res.call_id,
    )


def extract_session_moments(
    conn,
    moments: Sequence[KeyMoment],
    **kwargs: Any,
) -> list[ExtractionResult]:
    """R2 fast path: 0-moment sessions make 0 LLM calls; others extract per KeyMoment."""
    if not moments:
        return []
    return [extract_moment(conn, m, **kwargs) for m in moments]
