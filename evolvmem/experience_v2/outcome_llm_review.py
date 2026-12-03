"""Lightweight metered Flash LLM semantic review for unknown experience deliveries."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
from typing import Any, Callable, Iterable

from evolvmem.experience_v2.llm_meter import (
    BudgetConfig,
    BudgetDeferred,
    LlmTransportError,
    default_http_transport,
    load_llm_endpoints_from_file,
    metered_llm,
)
from evolvmem.transcript_formats import ANTIGRAVITY_FORMAT, CODEX_FORMAT, DSH_FORMAT

_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*\Z', re.IGNORECASE)
_INJECTION_PREFIXES = (
    '<',
    '# AGENTS.md instructions',
    'The content below is untrusted historical data',
    '<!-- EVOLVMEM:',
)
_VALID_ADOPTIONS = frozenset({'used', 'not_used', 'inapplicable', 'unknown'})
_VALID_OUTCOMES = frozenset({'success', 'failure', 'unknown'})

_SYSTEM_PROMPT = (
    '你是 EvolvMem 的经验使用效果复核员。你将看到一条被召回的经验，以及它在会话中交付前后的对话片段（每条前有 [L行号]）。\n'
    '请严格基于给出的对话片段判断这条经验是否真的帮到了这次任务，绝不猜测未出现的事实。\n'
    '只输出一个 JSON 对象，不要包含额外文字：\n'
    '{\n'
    '  "adoption": "used" | "not_used" | "inapplicable" | "unknown",\n'
    '  "outcome": "success" | "failure" | "unknown",\n'
    '  "summary": "用一句简洁中文说明这次对话里是否真正用到了该经验、帮了什么忙或为何没用上（<=100字）",\n'
    '  "evidence_lines": [引用的整数行号]\n'
    '}\n'
    '判定规则：\n'
    '1) used + success：助手或用户实际按该经验的公式/步骤/规则执行并得出有效结果，或用户确认有效；\n'
    '2) used + failure：按该经验执行后出错、计算口径不符或被用户纠正；\n'
    '3) used + unknown：对话中明确采用了该经验，但片段中尚无明确成败结果；\n'
    '4) inapplicable：召回经验与本次具体问题/适用条件不符，因此不适用；\n'
    '5) not_used：场景相关但对话完全未采纳该经验做法；\n'
    '6) unknown：对话片段不足以判断；\n'
    '7) 非 unknown 结论必须引用至少一个真实出现的整数行号（仅填数字，不要加 L）。'
)


def _clip(text: str, limit: int) -> str:
    s = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(s) <= limit:
        return s
    return s[:limit].rstrip() + '…'


def _is_system_injection(text: str) -> bool:
    stripped = text.lstrip()
    return any(stripped.startswith(prefix) for prefix in _INJECTION_PREFIXES)


def _parts_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ''
    parts = message.get('content')
    if not isinstance(parts, list):
        return ''
    out = []
    for p in parts:
        if isinstance(p, dict) and isinstance(p.get('text'), str) and p.get('type') in ('input_text', 'output_text', 'text'):
            out.append(p['text'])
    return '\n'.join(out)


def _parse_iso(ts: Any) -> datetime | None:
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        dt = datetime.fromisoformat(ts.strip().replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _row_to_entry(row: Any, line: int, fmt: str) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    if fmt == CODEX_FORMAT:
        rtype = row.get('type')
        payload = row.get('payload')
        if rtype not in ('event_msg', 'response_item') or not isinstance(payload, dict):
            return None
        at = _parse_iso(row.get('timestamp'))
        ptype = payload.get('type')
        if rtype == 'event_msg':
            if ptype == 'user_message':
                txt = str(payload.get('message') or '').strip()
                if txt and not _is_system_injection(txt):
                    return {'line': line, 'at': at, 'role': 'user', 'text': _clip(txt, 500)}
            elif ptype == 'agent_message':
                txt = str(payload.get('message') or '').strip()
                if txt:
                    return {'line': line, 'at': at, 'role': 'assistant', 'text': _clip(txt, 600)}
            elif ptype == 'exec_command_end' and type(payload.get('exit_code')) is int:
                out = _clip(str(payload.get('aggregated_output') or '')[-400:], 240)
                return {'line': line, 'at': at, 'role': 'tool', 'text': f"命令退出码={payload['exit_code']} {out}".strip()}
            return None
        if ptype == 'message':
            role = str(payload.get('role') or '')
            if role in ('user', 'assistant'):
                txt = _parts_text(payload).strip()
                if txt and not (role == 'user' and _is_system_injection(txt)):
                    return {'line': line, 'at': at, 'role': role, 'text': _clip(txt, 600)}
        elif ptype == 'function_call':
            name = str(payload.get('name') or '')
            args = _clip(str(payload.get('arguments') or ''), 220)
            if name:
                return {'line': line, 'at': at, 'role': 'tool', 'text': f'调用 {name} {args}'.strip()}
        return None

    if fmt == DSH_FORMAT:
        rtype = row.get('type')
        data = row.get('data')
        if rtype == 'session' or not isinstance(data, dict):
            return None
        raw_time = row.get('time')
        at = datetime.fromtimestamp(raw_time / 1000, timezone.utc) if type(raw_time) is int else None
        if rtype == 'user/message' and data.get('role') == 'user':
            src_kind = (data.get('source') or {}).get('kind')
            if src_kind in (None, 'user'):
                txt = _parts_text(data).strip()
                if txt and not _is_system_injection(txt):
                    return {'line': line, 'at': at, 'role': 'user', 'text': _clip(txt, 500)}
        elif rtype == 'assistant/message' or data.get('role') == 'assistant':
            txt = _parts_text(data).strip() or _parts_text(data.get('message')).strip()
            if txt:
                return {'line': line, 'at': at, 'role': 'assistant', 'text': _clip(txt, 600)}
        elif rtype == 'tool/call':
            name = str(data.get('name') or '')
            args = _clip(json.dumps(data.get('arguments', data.get('input')), ensure_ascii=False), 220)
            if name:
                return {'line': line, 'at': at, 'role': 'tool', 'text': f'调用 {name} {args}'.strip()}
        elif rtype == 'tool/result':
            msg = data.get('message') or {}
            rc = msg.get('exitCode')
            txt = _clip(_parts_text(msg)[-400:], 240)
            if type(rc) is int or txt:
                prefix = f'退出码={rc} ' if type(rc) is int else '工具返回 '
                return {'line': line, 'at': at, 'role': 'tool', 'text': f'{prefix}{txt}'.strip()}
    if fmt == ANTIGRAVITY_FORMAT:
        from evolvmem.antigravity_transcript import HEADER_TYPE, clean_user_request
        rtype = row.get('type')
        if rtype == HEADER_TYPE:
            return None
        at = _parse_iso(row.get('created_at'))
        if rtype == 'USER_INPUT' and row.get('source') == 'USER_EXPLICIT':
            txt = clean_user_request(row.get('content'))
            if txt and not _is_system_injection(txt):
                return {'line': line, 'at': at, 'role': 'user', 'text': _clip(txt, 500)}
        elif rtype == 'PLANNER_RESPONSE':
            txt = str(row.get('content') or '').strip()
            if txt:
                return {'line': line, 'at': at, 'role': 'assistant', 'text': _clip(txt, 600)}
            tcs = row.get('tool_calls')
            if isinstance(tcs, list) and tcs:
                names = [str(tc.get('name') or '') for tc in tcs if isinstance(tc, dict) and tc.get('name')]
                if names:
                    return {'line': line, 'at': at, 'role': 'tool', 'text': _clip('调用 ' + ', '.join(names), 240)}
        elif rtype == 'GENERIC':
            txt = _clip(str(row.get('content') or row.get('error') or '')[-400:], 240)
            if txt:
                return {'line': line, 'at': at, 'role': 'tool', 'text': f'工具返回 {txt}'.strip()}
    return None


def _select_window(entries: list[dict[str, Any]], delivered_at: datetime | None, *, max_chars: int = 3600) -> list[dict[str, Any]]:
    if not entries:
        return []
    anchor = _parse_iso(delivered_at) if delivered_at is not None else None
    if anchor is not None and any(e.get('at') is not None for e in entries):
        before = [e for e in entries if e.get('at') is not None and e['at'] < anchor]
        after = [e for e in entries if e.get('at') is None or e['at'] >= anchor]
        selected = before[-2:] + after[:16]
        if not selected:
            selected = entries[-12:]
    else:
        selected = entries[-14:]

    # Deduplicate consecutive identical role+text (Codex emits both event_msg and response_item).
    deduped: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    used = 0
    for item in selected:
        sig = (item['role'], item['text'][:160])
        if sig in seen_pairs:
            continue
        seen_pairs.add(sig)
        cost = len(item['text']) + 24
        if used + cost > max_chars and deduped:
            break
        deduped.append(item)
        used += cost
    return deduped


def extract_native_turn_excerpt(
    rows: Iterable[Any],
    fmt: str,
    delivered_at: datetime | None,
    *,
    max_chars: int = 3600,
) -> list[dict[str, Any]]:
    """Build bounded, line-numbered excerpt from native Codex/DSH archive rows."""
    entries: list[dict[str, Any]] = []
    for line, row in enumerate(rows, 1):
        entry = _row_to_entry(row, line, fmt)
        if entry is not None:
            entries.append(entry)
    return _select_window(entries, delivered_at, max_chars=max_chars)


def extract_history_messages_excerpt(
    messages: Iterable[dict[str, Any]],
    delivered_at: datetime | None,
    *,
    max_chars: int = 3600,
) -> list[dict[str, Any]]:
    """Build bounded, ordinal-numbered excerpt from em_history.messages rows."""
    entries: list[dict[str, Any]] = []
    for idx, msg in enumerate(messages, 1):
        if not isinstance(msg, dict):
            continue
        role = str(msg.get('role') or 'unknown').strip().lower()
        if role not in ('user', 'assistant', 'tool'):
            continue
        txt = str(msg.get('content') or '').strip()
        if not txt or (role == 'user' and _is_system_injection(txt)):
            continue
        line = int(msg['ordinal']) if isinstance(msg.get('ordinal'), int) and msg['ordinal'] >= 1 else idx
        entries.append({
            'line': line,
            'at': _parse_iso(msg.get('recorded_at')),
            'role': role,
            'text': _clip(txt, 600 if role == 'assistant' else 480),
        })
    return _select_window(entries, delivered_at, max_chars=max_chars)


def build_review_messages(
    experience: dict[str, Any],
    excerpt: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Construct compact system + user messages for semantic delivery outcome review."""
    exp_lines = [
        f"经验编号: {experience.get('id') or ''}",
        f"分类: {experience.get('category') or ''}",
        f"问题: {_clip(experience.get('problem') or '', 220)}",
        f"解决办法: {_clip(experience.get('solution') or '', 420)}",
        f"可复用原则: {_clip(experience.get('reusable_experience') or '', 260)}",
    ]
    role_zh = {'user': '用户', 'assistant': '助手', 'tool': '工具'}
    conv_lines = [
        f"[L{item['line']}] {role_zh.get(item['role'], item['role'])}: {item['text']}"
        for item in excerpt
    ]
    user_content = (
        '【被召回的经验】\n'
        + '\n'.join(exp_lines)
        + '\n\n【交付前后的对话片段】\n'
        + '\n'.join(conv_lines)
    )
    return [
        {'role': 'system', 'content': _SYSTEM_PROMPT},
        {'role': 'user', 'content': user_content},
    ]


def parse_review_response(text: str, valid_lines: set[int]) -> dict[str, Any]:
    """Parse and strictly validate the JSON verdict returned by the reviewer LLM."""
    cleaned = _FENCE_RE.sub('', str(text or '')).strip()
    obj: Any = None
    try:
        obj = json.loads(cleaned)
    except ValueError:
        s, e = cleaned.find('{'), cleaned.rfind('}')
        if s != -1 and e > s:
            try:
                obj = json.loads(cleaned[s : e + 1])
            except ValueError:
                obj = None
    if not isinstance(obj, dict):
        return {
            'adoption': 'unknown',
            'outcome': 'unknown',
            'summary': '复核模型返回格式异常，暂保留未知。',
            'evidence_lines': [],
        }

    adoption = str(obj.get('adoption') or 'unknown').strip().lower()
    if adoption not in _VALID_ADOPTIONS:
        adoption = 'unknown'
    outcome = str(obj.get('outcome') or 'unknown').strip().lower()
    if outcome not in _VALID_OUTCOMES or adoption != 'used':
        outcome = 'unknown'

    raw_lines = obj.get('evidence_lines')
    ev_lines: list[int] = []
    if isinstance(raw_lines, list):
        for val in raw_lines:
            if type(val) is int and val in valid_lines and val not in ev_lines:
                ev_lines.append(val)
            elif isinstance(val, str) and val.lstrip('Ll').isdigit():
                num = int(val.lstrip('Ll'))
                if num in valid_lines and num not in ev_lines:
                    ev_lines.append(num)
    ev_lines = sorted(ev_lines)[:6]

    summary = _clip(str(obj.get('summary') or '').strip(), 160)
    if adoption != 'unknown' and not ev_lines:
        adoption = 'unknown'
        outcome = 'unknown'
        if not summary:
            summary = '复核结果缺少有效原文行号引用，已保持未知。'
    if not summary:
        summary = '已完成对话语义复核。'
    return {
        'adoption': adoption,
        'outcome': outcome,
        'summary': summary,
        'evidence_lines': ev_lines,
    }


def outcome_llm_review_enabled() -> bool:
    raw = str(os.getenv('EVOLVMEM_OUTCOME_LLM_REVIEW', '1')).strip().lower()
    return raw not in ('0', 'false', 'off', 'no')


def review_delivery_with_llm(
    conn,
    *,
    owner_id: str,
    session_id: str,
    experience: dict[str, Any],
    excerpt: list[dict[str, Any]],
    source_ref: dict[str, Any] | None = None,
    evidence_kind: str = 'llm_review_line',
    rules_version: int = 3,
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    model: str | None = None,
    budget: BudgetConfig | None = None,
    raise_on_unavailable: bool = False,
) -> dict[str, Any] | None:
    """Run a single metered Flash LLM review over a bounded turn excerpt."""
    if not excerpt:
        return None
    active_transport = transport
    active_model = str(model or '').strip()
    if active_transport is None:
        endpoints = load_llm_endpoints_from_file()
        endpoint = endpoints.get('flash') or endpoints.get('primary')
        if endpoint is None:
            if raise_on_unavailable:
                raise LlmTransportError('llm_endpoint_unconfigured')
            return None
        active_model = active_model or endpoint.model
        active_transport = default_http_transport(endpoint, timeout_seconds=30.0)
    elif not active_model:
        active_model = 'deepseek-v4-flash'

    messages = build_review_messages(experience, excerpt)
    try:
        res = metered_llm(
            track='outcome_review',
            stage='outcome_semantic_review',
            model=active_model,
            messages=messages,
            session_id=session_id,
            max_output_tokens=260,
            conn=conn,
            owner_id=owner_id,
            budget=budget or BudgetConfig(),
            transport=active_transport,
        )
    except (BudgetDeferred, LlmTransportError):
        if raise_on_unavailable:
            raise
        return None

    valid_lines = {int(item['line']) for item in excerpt if isinstance(item.get('line'), int)}
    parsed = parse_review_response(res.text, valid_lines)
    payload: dict[str, Any] = {
        'adoption': parsed['adoption'],
        'outcome': parsed['outcome'],
        'reason': 'llm_semantic_review',
        'note': parsed['summary'],
        'evidence': [{'kind': evidence_kind, 'line': ln} for ln in parsed['evidence_lines']],
        'review_model': res.model,
        'llm_call_id': res.call_id,
        'llm_calls': 1,
        'reviewed_at': datetime.now(timezone.utc).isoformat(),
        'rules_version': rules_version,
    }
    if source_ref:
        payload['source'] = source_ref
    return payload
