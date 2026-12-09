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
    '你是经验提炼器。先问：删掉交办和回执，下次同场景还能从原文学到什么？\n'
    '【值得记】内部口径、编码归属、分摊规则、系统状态与切换条件、核对规程、用户纠偏与偏好；保留具体值与范围，skip_reason 填空。\n'
    '【不值得记（一律跳过）】：\n'
    '- tool_fumble：调工具手滑（apply_patch行不匹配、os error 206、引号/heredoc/python -c/BOM/三元语法错、路径参数拼错、StartLine写反、非git跑git、Linux脚本跑Windows）；\n'
    '- harness_noise：客户端自身机制（output.txt截断落盘、background task、manage_task DONE、Plan mode、PowerShell InitializeDefaultDrives噪音）；\n'
    '- hollow_or_unknown：根因被截断/“无法确认”、仅剩“某class/某字段/两个指定接口”空壳占位词，或目录树/某天磁盘快照；\n'
    '- task_log：仅派活/回执/单次统计（含固定口径则只提炼口径）；common_knowledge：通用编程/运维常识（含找默认目录加PATH、换venv、查information_schema、DNS失败重试、Select-String/Get-Command常规用法）；one_off_bug：已修局部笔误。\n'
    '【防剧透与完整句】：problem只写「场景+表象」(<=120字，勿剧透根因结论解法)；reusable_experience写完整闭环句(<=160字，勿以分号或省略号结尾)，禁仅写“适用前提：…”。\n'
    '仅输出单个JSON，保留填完整，跳过填skip_reason（类型:原因）其余留空：\n'
    f'{{"skip_reason":"","category":"{"|".join(CATEGORIES)}",'
    '"problem":"<=120字场景表象(勿剧透根因结论解法)","solution":"<=300字真实根因与具体做法",'
    '"reusable_experience":"<=160字完整闭环规则","kind":"env_fact|pitfall|procedure|preference|decision",'
    '"misbelief":"<=160字当时误以为何，无则留空","scope":{}}。scope只写有依据条件，报错签名由程序核实。'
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


def _has_balanced_delimiters(text: str) -> bool:
    for left, right in (('(', ')'), ('（', '）'), ('[', ']'), ('【', '】')):
        if text.count(left) != text.count(right):
            return False
    return True


def _clean_line(text: Any, limit: int, *, preserve_truncation_marker: bool = False) -> str:
    single = _WS_RE.sub(' ', str(text or '')).strip()
    if len(single) <= limit:
        return single
    cut = single[:limit]
    floor = max(1, int(limit * 0.55))
    # Prefer complete sentence terminators; if snapping to a semicolon, close it
    # cleanly with '。' instead of leaving a dangling trailing semicolon.
    for sep in ('。', '！', '？'):
        pos = cut.rfind(sep)
        if pos >= floor:
            cand = cut[: pos + 1].rstrip()
            if _has_balanced_delimiters(cand):
                return cand
    for sep in ('；', ';'):
        pos = cut.rfind(sep)
        if pos >= floor:
            cand = cut[:pos].rstrip(' ，,;；') + '。'
            if len(cand) <= limit and _has_balanced_delimiters(cand):
                return cand
    if preserve_truncation_marker:
        body = cut[: max(1, limit - 1)].rstrip(' ，,;；。. ')
        return f'{body}…'
    for sep in ('，', ',', ' '):
        pos = cut.rfind(sep)
        if pos >= max(1, int(limit * 0.65)):
            return cut[:pos].rstrip(' ，,;；。. ')
    if cut[-1].isascii() and cut[-1].isalnum() and len(single) > limit and single[limit].isascii() and single[limit].isalnum():
        trimmed = re.sub(r'[A-Za-z0-9_]+$', '', cut).rstrip(' ，,;；.-_')
        if len(trimmed) >= max(1, int(limit * 0.65)):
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
    solution = _clean_line(obj.get('solution'), L0_LIMITS['solution'], preserve_truncation_marker=True)
    reusable = _clean_line(obj.get('reusable_experience'), L0_LIMITS['reusable_experience'], preserve_truncation_marker=True)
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
        return ExtractionResult(
            moment_id=moment.moment_id,
            skipped=True,
            skip_reason=f'invalid_category:{category[:32]}',
            payload={},
            tokens_used=llm_res.total_tokens,
            call_id=llm_res.call_id,
        )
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
