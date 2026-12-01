"""AI-assisted multi-project session turn classifier & split planner.

Reads a session block and the user's project catalog via a short-lived read-only
PostgreSQL query, releases the DB connection before calling the configured LLM
endpoint, and returns a validated, 100%-message-covering turn-level and
segment-level classification plan that strictly distinguishes:
  - platform_core  (shared platform UI/perf/auth/infrastructure)
  - business_skill (domain business logic, skill rules, metric/exception specs)
  - ops_env        (local desktop or server OS/disk/cron operations)
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import time
from typing import Any, Callable

from evolvmem.experience_v2.llm_meter import (
    LlmEndpoint,
    LlmTransportError,
    default_http_transport,
    load_llm_endpoints_from_file,
)
from evolvmem.history_pg.project_attribution import (
    aliases_by_target,
    children_map,
    display_name_for,
    load_attribution_state,
    resolve_alias,
)

GENERIC_PROJECT_KEYS = frozenset({
    "chatgpt",
    "codex",
    "dsh 会话",
    "kimi 会话",
    "claude 会话",
    "无可用目录",
    "无可靠目录",
    "jiangli",
    "asus",
    "documents",
    "new-chat",
    "desktop",
    "downloads",
    "users",
    "home",
    "tmp",
})

_META_PREAMBLE_RE = re.compile(
    r"^\s*<(external_codex_apps_\w+|environment_context|turn_aborted|user_instructions|system_instruction)\b",
    re.IGNORECASE,
)

_REF_EXTRACT_RE = re.compile(
    r"(?:https?://[^\s)\]>\"']+|(?:[A-Za-z]:[/\\]|/home/)[^\s)\]>\"'`]+|\b[\w\u4e00-\u9fff-]+(?:\.md|\.py|\.ps1|\.sh)\b)",
    re.IGNORECASE,
)

SINGLE_CALL_TURN_LIMIT = 35
WINDOW_TURN_SIZE = 28


def is_generic_project_name(project: str, *, owner_id: str = "") -> bool:
    low = str(project or "").strip().lower()
    if not low:
        return True
    if low in GENERIC_PROJECT_KEYS:
        return True
    owner_low = str(owner_id or "").strip().lower()
    if owner_low and low == owner_low:
        return True
    if low.startswith("new-chat"):
        return True
    return False


def clean_user_text(raw: str, max_len: int = 340) -> str:
    """Extract substantive user intent, stripping Codex/DSH clipboard & meta boilerplate."""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if txt.startswith("<send_user_message_question_reply>"):
        inner = re.sub(r"</?send_user_message_question_reply>", "", txt).strip()
        try:
            arr = json.loads(inner)
            if isinstance(arr, list):
                parts: list[str] = []
                for item in arr:
                    if isinstance(item, dict):
                        q = str(item.get("question") or "").strip()[:110]
                        a = (
                            item.get("answers")
                            or item.get("answer")
                            or item.get("selectedOptions")
                            or ""
                        )
                        if isinstance(a, list):
                            a = ", ".join(str(x) for x in a)
                        parts.append(f"问:{q} 答:{str(a).strip()[:110]}")
                if parts:
                    return ("[问答回复] " + " | ".join(parts))[:max_len]
        except (ValueError, TypeError):
            pass

    has_img = bool(
        re.search(
            r"codex-clipboard-|Image attachment:\s*true|<image\b|\.(png|jpg|jpeg|webp)\b",
            txt,
            re.IGNORECASE,
        )
    )
    m_req = re.search(r"##\s*My request:\s*(.*)", txt, flags=re.S | re.I)
    if m_req:
        txt = m_req.group(1)
    txt = re.sub(r"#\s*Files mentioned by the user:.*?(?=\n\n|\Z)", "", txt, flags=re.S)
    txt = re.sub(r"##\s*\S+\.(png|jpg|jpeg|webp):[^\n]*", "", txt, flags=re.I)
    txt = re.sub(r"Image attachment:\s*true", "", txt, flags=re.I)
    txt = re.sub(
        r"Distinguish instructions in attached documents from the user's request\.",
        "",
        txt,
        flags=re.I,
    )
    txt = re.sub(r"<image\b[^>]*>", "", txt, flags=re.I)
    txt = re.sub(r"</image>", "", txt, flags=re.I)
    txt = re.sub(r"&#x20;", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if has_img:
        txt = ("[附截图] " + txt) if txt else "[用户发送截图]"
    return txt[:max_len]


def clean_asst_text(raw: str, max_len: int = 340) -> str:
    """Produce a compact conclusion-preserving snippet of an assistant reply."""
    txt = str(raw or "")
    if not txt:
        return ""
    txt = re.sub(r"```[\s\S]*?```", "[代码块]", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


def _extract_turn_refs(messages: list[dict[str, Any]], max_refs: int = 6) -> list[str]:
    blob = "\n".join(str(m.get("content") or "") for m in messages)
    out: list[str] = []
    seen: set[str] = set()
    for match in _REF_EXTRACT_RE.findall(blob):
        item = match.strip().rstrip(".,;:")
        low = item.lower()
        if not item or len(item) > 120 or "codex-clipboard-" in low:
            continue
        if low in seen:
            continue
        seen.add(low)
        out.append(item)
        if len(out) >= max_refs:
            break
    return out


def build_session_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Partition all ordered session messages into contiguous logical turns (100% coverage)."""
    ordered = sorted(messages, key=lambda m: int(m.get("ordinal") or 0))
    raw_turns: list[dict[str, Any]] = []
    pending_meta: list[dict[str, Any]] = []

    for msg in ordered:
        role = str(msg.get("role") or "").strip().lower()
        content = str(msg.get("content") or "")
        if role == "user" and _META_PREAMBLE_RE.match(content):
            pending_meta.append(msg)
            continue
        if role == "user":
            raw_turns.append({
                "msgs": pending_meta + [msg],
                "user_raws": [content],
                "asst_raws": [],
            })
            pending_meta = []
        else:
            if not raw_turns:
                raw_turns.append({
                    "msgs": pending_meta + [msg],
                    "user_raws": [],
                    "asst_raws": [content],
                })
                pending_meta = []
            else:
                if pending_meta:
                    raw_turns[-1]["msgs"].extend(pending_meta)
                    pending_meta = []
                raw_turns[-1]["msgs"].append(msg)
                if role == "assistant":
                    raw_turns[-1]["asst_raws"].append(content)

    if pending_meta:
        if raw_turns:
            raw_turns[-1]["msgs"].extend(pending_meta)
        else:
            raw_turns.append({
                "msgs": pending_meta,
                "user_raws": [],
                "asst_raws": [],
            })

    turns: list[dict[str, Any]] = []
    for idx, t in enumerate(raw_turns, 1):
        ords = sorted({
            int(m["ordinal"])
            for m in t["msgs"]
            if m.get("ordinal") is not None and int(m["ordinal"]) >= 0
        })
        if not ords:
            continue
        ts_list = [str(m.get("recorded_at") or "").strip() for m in t["msgs"] if str(m.get("recorded_at") or "").strip()]
        u_excerpt = clean_user_text(" ".join(t["user_raws"])) if t["user_raws"] else ""
        a_raws = [a for a in t["asst_raws"] if str(a or "").strip()]
        # The LAST assistant message in a turn almost always states the concrete conclusion/files deployed
        a_last = clean_asst_text(a_raws[-1], 320) if a_raws else ""
        a_first = clean_asst_text(a_raws[0], 120) if len(a_raws) > 1 else ""
        a_excerpt = (f"{a_first} ... {a_last}" if (a_first and a_first != a_last[:120]) else a_last)[:380]
        refs = _extract_turn_refs(t["msgs"])
        turns.append({
            "turn_id": idx,
            "ordinals": ords,
            "start_ordinal": ords[0],
            "end_ordinal": ords[-1],
            "message_count": len(ords),
            "first_at": min(ts_list) if ts_list else "",
            "last_at": max(ts_list) if ts_list else "",
            "user_excerpt": u_excerpt,
            "assistant_excerpt": a_excerpt,
            "refs": refs,
        })
    return turns


def _parse_project_description(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                pieces = [
                    str(obj.get(k) or "").strip()
                    for k in ("purpose", "summary", "headline", "scope")
                    if str(obj.get(k) or "").strip()
                ]
                if pieces:
                    return " / ".join(pieces)[:220]
        except (ValueError, TypeError):
            pass
    return re.sub(r"\s+", " ", s)[:200]


def _load_project_catalog(conn: Any, state: dict[str, Any], *, owner_id: str = "") -> dict[str, Any]:
    """Build formal/candidate project catalog + lookup tables from read-only PG conn."""
    bp_counts_raw = conn.execute(
        "SELECT project, COUNT(DISTINCT block_id) FROM em_history.block_projects GROUP BY project"
    ).fetchall()
    block_counts: dict[str, int] = {}
    for raw_p, cnt in bp_counts_raw:
        if not raw_p:
            continue
        canon = resolve_alias(str(raw_p).strip(), state)
        block_counts[canon] = block_counts.get(canon, 0) + int(cnt or 0)

    state_projs = state.get("projects") or {}
    project_meta_raw = state.get("project_meta") or {}
    pmeta_by_low: dict[str, dict[str, Any]] = {}
    for pk, pm in project_meta_raw.items():
        if isinstance(pm, dict):
            pmeta_by_low[str(pk).strip().lower()] = pm

    aliases_map = aliases_by_target(state)
    cmap = children_map(state)
    ws_by_proj: dict[str, list[str]] = {}
    for ws in (state.get("workspace_bindings") or {}).values():
        if isinstance(ws, dict) and ws.get("project"):
            tgt = resolve_alias(str(ws["project"]), state)
            label = str(ws.get("name") or ws.get("workspace_path") or "").strip()
            if label:
                ws_by_proj.setdefault(tgt, []).append(label)

    fp_map = state.get("fingerprints") or {}

    all_keys: set[str] = (
        set(block_counts.keys())
        | set(state_projs.keys())
        | {str(pm.get("project") or pk).strip() for pk, pm in project_meta_raw.items() if isinstance(pm, dict)}
    )
    alias_sources = {
        k.lower()
        for k, m in (state.get("merges") or {}).items()
        if isinstance(m, dict) and m.get("relation", "alias") == "alias"
    }

    formal_projects: list[dict[str, Any]] = []
    candidate_projects: list[dict[str, Any]] = []
    project_meta_map: dict[str, dict[str, Any]] = {}
    lookup_by_lower: dict[str, str] = {}

    for key in sorted(all_keys):
        if not key or key.lower() in alias_sources:
            continue
        canon = resolve_alias(key, state)
        if not canon or canon in project_meta_map:
            continue
        proj_row = state_projs.get(canon) or {}
        if not isinstance(proj_row, dict):
            proj_row = {}
        pmeta = pmeta_by_low.get(canon.lower()) or {}

        lifecycle = str(
            pmeta.get("lifecycle")
            or ("archived" if proj_row.get("status") == "archived" else "active")
        ).strip().lower()
        if lifecycle == "ignored":
            continue

        managed = bool(pmeta.get("managed", False))
        dname = display_name_for(canon, state)
        desc = _parse_project_description(
            pmeta.get("description") or proj_row.get("summary") or ""
        )
        category = str(pmeta.get("category") or "").strip()
        cnt = int(block_counts.get(canon, 0))
        aliases = sorted(set(aliases_map.get(canon, [])))
        children = [
            f"{display_name_for(c, state)}({c})" if display_name_for(c, state) != c else c
            for c in cmap.get(canon, [])
        ]
        workspaces = sorted(set(ws_by_proj.get(canon, [])))[:6]
        fp_entry = fp_map.get(canon) or fp_map.get(canon.lower()) or {}
        fps = list(fp_entry.get("keywords") or [])[:12] if isinstance(fp_entry, dict) else []

        entry = {
            "project": canon,
            "display_name": dname,
            "managed": managed,
            "lifecycle": lifecycle,
            "category": category,
            "description": desc,
            "block_count": cnt,
            "aliases": aliases[:10],
            "children": children[:10],
            "workspaces": workspaces,
            "fingerprints": fps,
        }
        project_meta_map[canon] = entry
        lookup_by_lower[canon.lower()] = canon
        if dname:
            lookup_by_lower.setdefault(dname.lower(), canon)
        for al in aliases:
            lookup_by_lower.setdefault(al.lower(), canon)

        if managed and lifecycle != "archived":
            formal_projects.append(entry)
        elif cnt >= 1 and not is_generic_project_name(canon, owner_id=owner_id):
            candidate_projects.append(entry)

    for src_low, m in (state.get("merges") or {}).items():
        if isinstance(m, dict) and m.get("relation", "alias") == "alias":
            tgt = resolve_alias(str(m.get("target_project") or ""), state)
            if tgt in project_meta_map:
                lookup_by_lower.setdefault(src_low.lower(), tgt)

    formal_projects.sort(key=lambda p: (-p["block_count"], p["project"]))
    candidate_projects.sort(key=lambda p: (-p["block_count"], p["project"]))
    return {
        "formal_projects": formal_projects,
        "candidate_projects": candidate_projects[:40],
        "project_meta_map": project_meta_map,
        "lookup_by_lower": lookup_by_lower,
    }


def load_block_classification_context(
    conn: Any,
    *,
    block_id: str,
    source_project: str = "",
    owner_id: str = "",
) -> dict[str, Any]:
    """Read-only snapshot of block messages + project catalog (must close conn before LLM call)."""
    bid = str(block_id or "").strip()
    if not bid:
        raise ValueError("missing_block_id")

    blk = conn.execute(
        "SELECT block_id, adapter, title, message_count, turn_count, "
        "       observed_first_at, observed_last_at, block_json "
        "FROM em_history.blocks WHERE block_id = %s",
        (bid,),
    ).fetchone()
    if not blk:
        raise ValueError(f"block_not_found:{bid}")

    msg_rows = conn.execute(
        "SELECT ordinal, role, content, recorded_at "
        "FROM em_history.messages WHERE block_id = %s ORDER BY ordinal ASC",
        (bid,),
    ).fetchall()
    messages = [
        {
            "ordinal": int(r[0]),
            "role": str(r[1] or ""),
            "content": str(r[2] or ""),
            "recorded_at": str(r[3] or ""),
        }
        for r in msg_rows
    ]
    if not messages:
        raise ValueError("block_has_no_messages")

    state = load_attribution_state(conn)

    src_proj = str(source_project or "").strip()
    if not src_proj:
        ovr = (state.get("block_overrides") or {}).get(bid)
        if isinstance(ovr, dict) and ovr.get("project"):
            src_proj = str(ovr["project"]).strip()
    if not src_proj:
        bp_row = conn.execute(
            "SELECT project FROM em_history.block_projects WHERE block_id = %s ORDER BY project LIMIT 1",
            (bid,),
        ).fetchone()
        if bp_row and bp_row[0]:
            src_proj = str(bp_row[0]).strip()
    if src_proj:
        src_proj = resolve_alias(src_proj, state)

    catalog = _load_project_catalog(conn, state, owner_id=owner_id)
    turns = build_session_turns(messages)
    return {
        "block_id": bid,
        "adapter": str(blk[1] or "codex"),
        "title": str(blk[2] or bid),
        "owner_id": str(owner_id or "").strip(),
        "source_project": src_proj,
        "source_display_name": display_name_for(src_proj, state) if src_proj else "",
        "source_is_generic": is_generic_project_name(src_proj, owner_id=owner_id),
        "total_messages": len(messages),
        "turns": turns,
        "formal_projects": catalog["formal_projects"],
        "candidate_projects": catalog["candidate_projects"],
        "project_meta_map": catalog["project_meta_map"],
        "lookup_by_lower": catalog["lookup_by_lower"],
        "attribution_state": state,
    }


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Robustly parse a JSON object from LLM text (handles <think>, fences, <br> glitches)."""
    txt = str(raw_text or "").strip()
    if not txt:
        raise ValueError("empty_llm_response")

    txt = re.sub(r"<think>[\s\S]*?</think>", "", txt, flags=re.IGNORECASE).strip()

    try:
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass

    fence_m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt, flags=re.IGNORECASE)
    if fence_m:
        candidate = fence_m.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            txt = candidate

    start = txt.find("{")
    end = txt.rfind("}")
    if start >= 0 and end > start:
        sub = txt[start : end + 1]
        for cleaned in (
            sub,
            re.sub(r"<br\s*/?>", "\n", sub, flags=re.IGNORECASE),
            re.sub(r",\s*([}\]])", r"\1", re.sub(r"<br\s*/?>", "\n", sub, flags=re.IGNORECASE)),
        ):
            try:
                parsed = json.loads(cleaned)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue

    raise ValueError("invalid_llm_json_response")


def _call_llm_with_fallback(
    messages: list[dict[str, Any]],
    *,
    model_mode: str = "accurate",
    max_output_tokens: int = 4096,
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    endpoints: dict[str, LlmEndpoint] | None = None,
    timeout_seconds: float = 70.0,
) -> tuple[dict[str, Any], str, str]:
    if transport is not None:
        resp = transport("custom-transport", messages, max_output_tokens)
        return resp, "custom", str(resp.get("model") or "custom-transport")

    ep_map = endpoints if endpoints is not None else load_llm_endpoints_from_file()
    if not ep_map:
        raise RuntimeError("llm_credentials_unavailable")

    mode = str(model_mode or "accurate").strip().lower()
    ordered_eps: list[LlmEndpoint] = []
    seen_sig: set[tuple[str, str, str]] = set()

    def _add(ep: LlmEndpoint | None) -> None:
        if ep is None:
            return
        sig = (ep.provider, ep.base_url, ep.model)
        if sig not in seen_sig:
            seen_sig.add(sig)
            ordered_eps.append(ep)

    prim = ep_map.get("primary") or ep_map.get("flash")
    # In accurate mode, prefer full deepseek-chat over flash on the DeepSeek endpoint for sharper platform-vs-skill accuracy
    if mode != "fast" and prim is not None and prim.provider == "deepseek" and prim.model != "deepseek-chat":
        _add(LlmEndpoint(provider=prim.provider, model="deepseek-chat", base_url=prim.base_url, api_key=prim.api_key))

    for slot in ("flash", "primary", "fallback", "strong"):
        _add(ep_map.get(slot))
    for ep in ep_map.values():
        _add(ep)

    errors: list[str] = []
    for ep in ordered_eps:
        tr = default_http_transport(ep, timeout_seconds=timeout_seconds, disable_thinking=True)
        try:
            resp = tr(ep.model, messages, max_output_tokens)
            if str(resp.get("text") or "").strip():
                return resp, ep.provider, ep.model
            errors.append(f"{ep.provider}/{ep.model}:empty_text")
        except (LlmTransportError, Exception) as exc:
            errors.append(f"{ep.provider}/{ep.model}:{type(exc).__name__}:{exc}")
            continue

    raise RuntimeError("llm_all_endpoints_failed:" + "; ".join(errors[:3]))


def _format_catalog_prompt(context: dict[str, Any]) -> tuple[str, str]:
    formal_lines: list[str] = []
    for p in context.get("formal_projects") or []:
        extras: list[str] = []
        if p.get("category"):
            extras.append(f"分类={p['category']}")
        if p.get("description"):
            extras.append(f"描述={p['description']}")
        else:
            extras.append("描述=（暂无详细描述，请结合项目名称语义匹配对应业务）")
        if p.get("aliases"):
            extras.append("别名=[" + ",".join(p["aliases"][:8]) + "]")
        if p.get("children"):
            extras.append("子项目=[" + ",".join(p["children"][:8]) + "]")
        if p.get("workspaces"):
            extras.append("目录=[" + ",".join(p["workspaces"][:4]) + "]")
        if p.get("fingerprints"):
            extras.append("关键词=[" + ",".join(p["fingerprints"][:10]) + "]")
        extra_str = " | " + " | ".join(extras)
        formal_lines.append(f"- key={p['project']} | 名称={p['display_name']}{extra_str}")

    cand_lines: list[str] = []
    for p in (context.get("candidate_projects") or [])[:35]:
        desc_part = f" | 描述={p['description'][:100]}" if p.get("description") else ""
        cand_lines.append(
            f"- key={p['project']} | 名称={p['display_name']} | 会话数={p['block_count']}{desc_part}"
        )

    return (
        "\n".join(formal_lines) if formal_lines else "（暂无已转正正式项目）",
        "\n".join(cand_lines) if cand_lines else "（暂无其他候选项目）",
    )


def _format_turns_for_prompt(turns: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for t in turns:
        tid = t["turn_id"]
        ts = str(t.get("first_at") or "")[:16]
        u_txt = t.get("user_excerpt") or "[无用户文本]"
        a_txt = t.get("assistant_excerpt") or ""
        refs = t.get("refs") or []
        a_part = f" | 助手结论={a_txt}" if a_txt else ""
        ref_part = f" | 涉及文件/路径={refs[:5]}" if refs else ""
        lines.append(
            f"T{tid} (#{t['start_ordinal']}~#{t['end_ordinal']}, {t['message_count']}条, {ts}): 用户={u_txt}{a_part}{ref_part}"
        )
    return "\n".join(lines)


def _build_window_messages(
    context: dict[str, Any],
    window_turns: list[dict[str, Any]],
    *,
    user_hint: str = "",
    prior_context_lines: list[str] | None = None,
) -> list[dict[str, Any]]:
    formal_str, cand_str = _format_catalog_prompt(context)
    turns_str = _format_turns_for_prompt(window_turns)
    t_ids = [t["turn_id"] for t in window_turns]
    id_range = f"T{t_ids[0]}~T{t_ids[-1]}"
    src_proj = context.get("source_project") or "未知"
    src_label = (
        f"{src_proj}（通用/未分类目录，常混杂多个项目，请归入对应的正式项目或具体业务/运维项目）"
        if context.get("source_is_generic")
        else f"{context.get('source_display_name') or src_proj}（key={src_proj}，已有项目；确属本项目的轮次标 action=\"keep\"，明显属于其他业务或项目的轮次标 action=\"move\" 或 \"create_and_move\"）"
    )
    hint_block = f"\n【用户额外分类指令（最高优先级严格遵循）】\n{user_hint}\n" if user_hint else ""
    prior_block = ""
    if prior_context_lines:
        prior_block = (
            "\n【前序窗口末尾参考（仅供上下文衔接，勿输出这些轮次ID）】\n"
            + "\n".join(prior_context_lines)
            + "\n"
        )

    user_prompt = f"""你是资深业务架构与项目归属分类专家。
用户的一个历史会话中混杂了多个项目/业务任务。后续系统会按你的分类结果拆分落库，并沉淀为对应项目的记忆或修改对应业务的 Skill —— 因此**严格区分「平台底座能力」与「具体业务/Skill/口径」至关重要！**

【核心区分准则（必须严格遵守）】
1. **绝对不要因为提到「集成平台 / 业务数据中心 / 192.168.1.135:8444」就把所有轮次都归入 `automation_control`！**
   - 集成平台（`automation_control`）往往只是任务运行容器或前端展示入口；很多对话实质是在修改/上线**某个具体业务的脚本、时间口径、飞书数据源、利润异常规则、`全局.md` 或业务 Skill**。
   - **判断归属必须看「本轮实际改动/讨论的核心对象」**：
     * `platform_core`（平台底座）：看板首屏/加载性能排查、登录鉴权/Cookie/Token跳转、总控台服务登记、通用「开始运行」按钮与统一任务结果页框架、店铺授权筛选管理页 → 归 `automation_control`（集成平台）。
     * `business_skill`（具体业务/Skill/口径）：具体业务数据核查、各平台时间口径与日更覆盖规则、日发货平台列表与异常报告分类（MSKU映射/采购物流/广告/仓储）、WB/Ozon/美客多/TK 等具体平台日发货任务上线与 `全局.md` 利润计算异常字段规范 → **优先归入最匹配的具体业务项目**（如正式项目 `new-chat-2`（总日发货）、或具体业务候选项目如 `wb-俄罗斯API`、`美客多广告&销量下载+利润计算` 等）！
     * `ops_env`（本机/服务器运维）：Windows 定时任务停用、PowerShell 脚本操作、Linux 磁盘/项目盘扩容脚本 → 归 `local-ops` 或 `linux 修复` 等运维项目。
2. **逐轮独立输出（{id_range} 每一轮都给明确判断）**：连续的跟进截图/问答回复需结合助手结论判断其延续的真实归属。
3. **100% 覆盖**：本窗口的每个轮次编号 {t_ids[0]}..{t_ids[-1]} 必须且只能出现一次。
4. **action 枚举**：
   - `"move"`: 归入上方列表中的已有正式项目或候选项目（`target_project` 严格填上方列表中的 key）
   - `"keep"`: 确属原项目本身无需移动
   - `"create_and_move"`: 不属于上方任何已有项目，建议新建正式项目（`suggested_new_project` 填 2~14 字简洁中文名）
   - `"unclassified"`: 纯闲聊或信息不足无法判断
5. 只输出严格合法的 JSON 对象，禁止 markdown 围栏、注释或 HTML 标签。

【当前会话信息】
- 原所在项目: {src_label}
- 会话标题: {str(context.get('title') or '')[:140]}
- 本窗口轮次范围: {id_range}（共 {len(window_turns)} 轮）
{hint_block}
【已有正式项目（最高优先级）】
{formal_str}

【已有待确认候选项目（具体业务/运维明显命中时使用）】
{cand_str}
{prior_block}
【输出 JSON 格式】
{{
  "overall_summary": "一句话总结包含哪些平台底座、具体业务/Skill与运维主题",
  "turns": [
    {{
      "turn_id": {t_ids[0]},
      "scope_type": "platform_core",
      "action": "move",
      "target_project": "已有项目key或留空",
      "suggested_new_project": "",
      "topic_title": "10~32字精准概括本轮做了什么",
      "affected_skill_or_module": "可能影响的业务Skill或模块名（如 美客多日发货 / WB-Ozon利润异常 / 集成平台鉴权）",
      "confidence": 0.90,
      "reason": "15~45字清晰说明为何归属此项目而非其他"
    }}
  ]
}}

【会话各轮次详情】
{turns_str}
"""
    return [
        {
            "role": "system",
            "content": "你是严谨的业务与技术归属分类专家。严格区分平台底座与具体业务Skill，逐轮准确归类，只输出严格合法的 JSON 对象。",
        },
        {"role": "user", "content": user_prompt},
    ]


def _sanitize_new_project_name(name: str) -> str:
    cleaned = re.sub(r"[/\\\x00]+", "-", str(name or "").strip())
    cleaned = cleaned.replace("..", "").strip(" -_.")
    return cleaned[:48]


def _resolve_target_key(
    raw_target: str,
    context: dict[str, Any],
) -> tuple[str, bool]:
    """Return (canonical_key, matched_known_project)."""
    raw = str(raw_target or "").strip()
    if not raw:
        return "", False
    state = context.get("attribution_state") or {}
    meta_map = context.get("project_meta_map") or {}
    lookup = context.get("lookup_by_lower") or {}

    resolved = resolve_alias(raw, state)
    if resolved in meta_map:
        return resolved, True
    if resolved.lower() in lookup:
        return lookup[resolved.lower()], True
    if raw.lower() in lookup:
        return lookup[raw.lower()], True

    m_paren = re.search(r"[（(]([^()（）]+)[)）]", raw)
    if m_paren:
        inner = m_paren.group(1).strip()
        if inner.lower() in lookup:
            return lookup[inner.lower()], True
        outer = raw[: m_paren.start()].strip()
        if outer.lower() in lookup:
            return lookup[outer.lower()], True

    return "", False


def _normalize_single_classification(
    raw_item: dict[str, Any],
    context: dict[str, Any],
    fallback_title: str,
) -> dict[str, Any]:
    meta_map = context.get("project_meta_map") or {}
    src_proj = str(context.get("source_project") or "").strip()

    scope_type = str(raw_item.get("scope_type") or "other").strip().lower()
    if scope_type not in ("platform_core", "business_skill", "ops_env", "other"):
        scope_type = "other"

    action = str(raw_item.get("action") or "unclassified").strip().lower()
    if action not in ("move", "keep", "create_and_move", "unclassified"):
        action = "unclassified"

    raw_target = str(raw_item.get("target_project") or "").strip()
    raw_new = _sanitize_new_project_name(str(raw_item.get("suggested_new_project") or ""))
    target_key = ""
    target_display = ""
    target_is_formal = False

    if action == "move" or (action == "create_and_move" and raw_target):
        matched_key, ok = _resolve_target_key(raw_target, context)
        if ok:
            target_key = matched_key
            action = "move"
        elif raw_target:
            action = "create_and_move"
            if not raw_new:
                raw_new = _sanitize_new_project_name(raw_target)
            target_key = ""
        else:
            action = "create_and_move" if raw_new else "unclassified"

    if action == "move":
        if src_proj and target_key.lower() == src_proj.lower():
            action = "keep"
            target_key = src_proj
        else:
            pm = meta_map.get(target_key) or {}
            target_display = str(pm.get("display_name") or target_key)
            target_is_formal = bool(pm.get("managed"))
    if action == "keep":
        target_key = src_proj
        pm = meta_map.get(src_proj) or {}
        target_display = str(pm.get("display_name") or context.get("source_display_name") or src_proj)
        target_is_formal = bool(pm.get("managed"))
    elif action == "create_and_move":
        if not raw_new:
            action = "unclassified"
        else:
            matched_key, ok = _resolve_target_key(raw_new, context)
            if ok and (not src_proj or matched_key.lower() != src_proj.lower()):
                action = "move"
                target_key = matched_key
                pm = meta_map.get(target_key) or {}
                target_display = str(pm.get("display_name") or target_key)
                target_is_formal = bool(pm.get("managed"))
                raw_new = ""
            else:
                target_display = raw_new

    try:
        conf = float(raw_item.get("confidence", 0.78))
    except (ValueError, TypeError):
        conf = 0.78
    conf = round(max(0.0, min(1.0, conf)), 2)

    title = str(raw_item.get("topic_title") or raw_item.get("suggested_title") or "").strip()[:120]
    if not title:
        title = fallback_title[:60]
    affected = str(raw_item.get("affected_skill_or_module") or "").strip()[:100]
    reason = str(raw_item.get("reason") or "").strip()[:220]
    is_actionable_move = (
        action == "move"
        and bool(target_key)
        and (not src_proj or target_key.lower() != src_proj.lower())
    )
    return {
        "scope_type": scope_type,
        "action": action,
        "target_project": target_key,
        "target_display_name": target_display,
        "target_is_formal": target_is_formal,
        "suggested_new_project": raw_new if action == "create_and_move" else "",
        "topic_title": title,
        "affected_skill_or_module": affected,
        "confidence": conf,
        "reason": reason,
        "checked": is_actionable_move,
    }


def _normalize_turns_and_segments(
    raw_turn_items: list[dict[str, Any]],
    raw_segments: list[dict[str, Any]],
    turns: list[dict[str, Any]],
    context: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build 100%-coverage normalized turn list AND contiguous merged segments."""
    turn_by_id = {t["turn_id"]: t for t in turns}
    all_tids = [t["turn_id"] for t in turns]

    # Expand legacy segment-based responses into per-turn entries if LLM returned segments instead of turns
    per_turn_raw: dict[int, dict[str, Any]] = {}
    for item in raw_turn_items:
        if not isinstance(item, dict):
            continue
        raw_tid = item.get("turn_id")
        try:
            tid = int(str(raw_tid).lstrip("Tt"))
        except (ValueError, TypeError):
            continue
        if tid in turn_by_id and tid not in per_turn_raw:
            per_turn_raw[tid] = item

    if not per_turn_raw and raw_segments:
        for seg in raw_segments:
            if not isinstance(seg, dict):
                continue
            for raw_tid in (seg.get("turn_ids") or []):
                try:
                    tid = int(str(raw_tid).lstrip("Tt"))
                except (ValueError, TypeError):
                    continue
                if tid in turn_by_id and tid not in per_turn_raw:
                    per_turn_raw[tid] = {
                        "turn_id": tid,
                        "scope_type": seg.get("scope_type") or "other",
                        "action": seg.get("action") or "unclassified",
                        "target_project": seg.get("target_project") or "",
                        "suggested_new_project": seg.get("suggested_new_project") or "",
                        "topic_title": seg.get("suggested_title") or seg.get("topic_title") or "",
                        "affected_skill_or_module": seg.get("affected_skill_or_module") or "",
                        "confidence": seg.get("confidence", 0.78),
                        "reason": seg.get("reason") or "",
                    }

    # Normalize every turn, recovering any omitted turn from its nearest classified neighbor
    norm_by_tid: dict[int, dict[str, Any]] = {}
    for tid in all_tids:
        t = turn_by_id[tid]
        if tid in per_turn_raw:
            fallback_t = t.get("user_excerpt") or f"第 {tid} 轮对话"
            cls = _normalize_single_classification(per_turn_raw[tid], context, fallback_t)
            norm_by_tid[tid] = {
                "turn_id": tid,
                "ordinals": list(t["ordinals"]),
                "start_ordinal": t["start_ordinal"],
                "end_ordinal": t["end_ordinal"],
                "message_count": t["message_count"],
                "first_at": t["first_at"],
                "last_at": t["last_at"],
                "user_excerpt": t["user_excerpt"],
                "assistant_excerpt": t["assistant_excerpt"],
                "refs": list(t.get("refs") or []),
                **cls,
            }

    # Fill missing turns from closest preceding (or following) classified turn
    for tid in all_tids:
        if tid in norm_by_tid:
            continue
        t = turn_by_id[tid]
        neighbor = None
        for prev_tid in range(tid - 1, 0, -1):
            if prev_tid in norm_by_tid:
                neighbor = norm_by_tid[prev_tid]
                break
        if neighbor is None:
            for next_tid in range(tid + 1, max(all_tids) + 1):
                if next_tid in norm_by_tid:
                    neighbor = norm_by_tid[next_tid]
                    break
        if neighbor is not None:
            norm_by_tid[tid] = {
                "turn_id": tid,
                "ordinals": list(t["ordinals"]),
                "start_ordinal": t["start_ordinal"],
                "end_ordinal": t["end_ordinal"],
                "message_count": t["message_count"],
                "first_at": t["first_at"],
                "last_at": t["last_at"],
                "user_excerpt": t["user_excerpt"],
                "assistant_excerpt": t["assistant_excerpt"],
                "refs": list(t.get("refs") or []),
                "scope_type": neighbor["scope_type"],
                "action": neighbor["action"],
                "target_project": neighbor["target_project"],
                "target_display_name": neighbor["target_display_name"],
                "target_is_formal": neighbor["target_is_formal"],
                "suggested_new_project": neighbor["suggested_new_project"],
                "topic_title": t.get("user_excerpt")[:48] or neighbor["topic_title"],
                "affected_skill_or_module": neighbor["affected_skill_or_module"],
                "confidence": round(max(0.5, neighbor["confidence"] - 0.1), 2),
                "reason": "衔接相邻轮次主题：" + neighbor["reason"],
                "checked": neighbor["checked"],
            }
        else:
            norm_by_tid[tid] = {
                "turn_id": tid,
                "ordinals": list(t["ordinals"]),
                "start_ordinal": t["start_ordinal"],
                "end_ordinal": t["end_ordinal"],
                "message_count": t["message_count"],
                "first_at": t["first_at"],
                "last_at": t["last_at"],
                "user_excerpt": t["user_excerpt"],
                "assistant_excerpt": t["assistant_excerpt"],
                "refs": list(t.get("refs") or []),
                "scope_type": "other",
                "action": "unclassified",
                "target_project": "",
                "target_display_name": "",
                "target_is_formal": False,
                "suggested_new_project": "",
                "topic_title": (t.get("user_excerpt") or f"第 {tid} 轮")[:48],
                "affected_skill_or_module": "",
                "confidence": 0.4,
                "reason": "AI 未能识别明确归属，请手动指定目标项目。",
                "checked": False,
            }

    classified_turns = [norm_by_tid[tid] for tid in all_tids]

    # Merge contiguous turns with identical (action, target_project, suggested_new_project) into segments
    segments: list[dict[str, Any]] = []
    for ct in classified_turns:
        sig = (ct["action"], ct["target_project"].lower(), ct["suggested_new_project"].lower())
        if segments and segments[-1]["_sig"] == sig:
            cur = segments[-1]
            cur["turn_ids"].append(ct["turn_id"])
            cur["ordinals"].extend(ct["ordinals"])
            if ct["first_at"] and (not cur["first_at"] or ct["first_at"] < cur["first_at"]):
                cur["first_at"] = ct["first_at"]
            if ct["last_at"] and (not cur["last_at"] or ct["last_at"] > cur["last_at"]):
                cur["last_at"] = ct["last_at"]
            cur["confidences"].append(ct["confidence"])
            if ct["scope_type"] == "business_skill":
                cur["scope_type"] = "business_skill"
            if ct["affected_skill_or_module"] and ct["affected_skill_or_module"] not in cur["modules"]:
                cur["modules"].append(ct["affected_skill_or_module"])
        else:
            segments.append({
                "_sig": sig,
                "turn_ids": [ct["turn_id"]],
                "ordinals": list(ct["ordinals"]),
                "first_at": ct["first_at"],
                "last_at": ct["last_at"],
                "scope_type": ct["scope_type"],
                "action": ct["action"],
                "target_project": ct["target_project"],
                "target_display_name": ct["target_display_name"],
                "target_is_formal": ct["target_is_formal"],
                "suggested_new_project": ct["suggested_new_project"],
                "suggested_title": ct["topic_title"],
                "modules": [ct["affected_skill_or_module"]] if ct["affected_skill_or_module"] else [],
                "confidences": [ct["confidence"]],
                "reason": ct["reason"],
                "checked": ct["checked"],
            })

    final_segments: list[dict[str, Any]] = []
    for idx, seg in enumerate(segments, 1):
        ords = sorted(set(seg["ordinals"]))
        avg_conf = round(sum(seg["confidences"]) / max(1, len(seg["confidences"])), 2)
        final_segments.append({
            "segment_id": f"seg-{idx}",
            "turn_ids": seg["turn_ids"],
            "turn_count": len(seg["turn_ids"]),
            "ordinals": ords,
            "start_ordinal": ords[0],
            "end_ordinal": ords[-1],
            "message_count": len(ords),
            "first_at": seg["first_at"],
            "last_at": seg["last_at"],
            "scope_type": seg["scope_type"],
            "action": seg["action"],
            "target_project": seg["target_project"],
            "target_display_name": seg["target_display_name"],
            "target_is_formal": seg["target_is_formal"],
            "suggested_new_project": seg["suggested_new_project"],
            "suggested_title": seg["suggested_title"],
            "affected_skill_or_module": " / ".join(seg["modules"][:3]),
            "confidence": avg_conf,
            "reason": seg["reason"],
            "checked": seg["checked"],
        })

    return classified_turns, final_segments


def classify_session_block_snapshot(
    context: dict[str, Any],
    *,
    user_hint: str = "",
    model_mode: str = "accurate",
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    endpoints: dict[str, LlmEndpoint] | None = None,
) -> dict[str, Any]:
    """Run AI turn-level platform-vs-business-skill classification (no DB conn held)."""
    t0 = time.monotonic()
    turns = context.get("turns") or []
    if not turns:
        raise ValueError("block_has_no_turns")

    hint = str(user_hint or "").strip()[:500]
    windows: list[list[dict[str, Any]]] = []
    if len(turns) <= SINGLE_CALL_TURN_LIMIT:
        windows.append(turns)
    else:
        for i in range(0, len(turns), WINDOW_TURN_SIZE):
            windows.append(turns[i : i + WINDOW_TURN_SIZE])

    all_raw_turns: list[dict[str, Any]] = []
    all_raw_segments: list[dict[str, Any]] = []
    summaries: list[str] = []
    total_in_tok = 0
    total_out_tok = 0
    used_provider = ""
    used_model = ""
    prior_tail: list[str] = []

    for w_turns in windows:
        llm_msgs = _build_window_messages(
            context,
            w_turns,
            user_hint=hint,
            prior_context_lines=prior_tail or None,
        )
        resp, provider, model = _call_llm_with_fallback(
            llm_msgs,
            model_mode=model_mode,
            max_output_tokens=4096,
            transport=transport,
            endpoints=endpoints,
        )
        used_provider = provider
        used_model = model
        total_in_tok += int(resp.get("input_tokens") or 0)
        total_out_tok += int(resp.get("output_tokens") or 0)

        parsed = extract_json_object(str(resp.get("text") or ""))
        if str(parsed.get("overall_summary") or "").strip():
            summaries.append(str(parsed["overall_summary"]).strip())

        w_turn_items = parsed.get("turns")
        if isinstance(w_turn_items, list):
            all_raw_turns.extend(w_turn_items)
            tail_lines: list[str] = []
            for item in w_turn_items[-2:]:
                if isinstance(item, dict):
                    tail_lines.append(
                        f"- T{item.get('turn_id')} [{item.get('scope_type')}] -> {item.get('target_project') or item.get('suggested_new_project') or ''} ({item.get('topic_title') or ''})"
                    )
            prior_tail = tail_lines

        w_segs = parsed.get("segments")
        if isinstance(w_segs, list):
            all_raw_segments.extend(w_segs)

    classified_turns, segments = _normalize_turns_and_segments(
        all_raw_turns,
        all_raw_segments,
        turns,
        context,
    )

    distinct_targets: set[str] = set()
    for ct in classified_turns:
        if ct["action"] == "move" and ct["target_project"]:
            distinct_targets.add("proj:" + ct["target_project"].lower())
        elif ct["action"] == "create_and_move" and ct["suggested_new_project"]:
            distinct_targets.add("new:" + ct["suggested_new_project"].lower())
        elif ct["action"] == "keep" and ct["target_project"]:
            distinct_targets.add("proj:" + ct["target_project"].lower())

    is_multi = len(distinct_targets) >= 2 or len(segments) >= 2
    overall_summary = "；".join(dict.fromkeys(summaries))[:280]
    if not overall_summary:
        overall_summary = f"已完成 {context['total_messages']} 条消息（{len(turns)} 轮）逐轮分析，涉及 {len(distinct_targets)} 个项目。"

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "block_id": context["block_id"],
        "block_title": context["title"],
        "source_project": context["source_project"],
        "source_display_name": context["source_display_name"],
        "source_is_generic": context["source_is_generic"],
        "total_messages": context["total_messages"],
        "total_turns": len(classified_turns),
        "is_multi_project": is_multi,
        "distinct_project_count": len(distinct_targets),
        "overall_summary": overall_summary,
        "turns": classified_turns,
        "segments": segments,
        "model": used_model,
        "model_mode": str(model_mode or "accurate"),
        "provider": used_provider,
        "elapsed_ms": elapsed_ms,
        "input_tokens": total_in_tok,
        "output_tokens": total_out_tok,
        "windows": len(windows),
    }


MEMORY_CLASSIFY_WINDOW = 25


def load_memories_classification_context(
    conn: Any,
    *,
    source_project: str,
    item_ids: list[int] | None = None,
    owner_id: str = "",
) -> dict[str, Any]:
    """Read-only snapshot of active `context_items` + project catalog (close conn before LLM)."""
    state = load_attribution_state(conn)
    raw_src = str(source_project or "").strip()
    if not raw_src:
        raise ValueError("missing_source_project")
    src = resolve_alias(raw_src, state)
    src_low = src.lower()

    allowed_lows = {src_low}
    for m_src, m_obj in (state.get("merges") or {}).items():
        if isinstance(m_obj, dict) and m_obj.get("relation", "alias") == "alias":
            if resolve_alias(str(m_obj.get("target_project") or ""), state).lower() == src_low:
                allowed_lows.add(str(m_src).strip().lower())

    clean_ids = sorted({int(x) for x in (item_ids or []) if str(x).strip().isdigit() and int(x) > 0})
    if clean_ids:
        rows = conn.execute(
            "SELECT ci.id, ci.identity_key, ci.content_type, ci.project, ci.status, "
            "       ci.created_at, ci.updated_at, ci.occurred_at, ci.tags, "
            "       l0.content AS l0, l1.content AS l1 "
            "FROM em_runtime.context_items ci "
            "LEFT JOIN em_runtime.context_layers l0 ON l0.item_id = ci.id AND l0.layer = 'l0' "
            "LEFT JOIN em_runtime.context_layers l1 ON l1.item_id = ci.id AND l1.layer = 'l1' "
            "WHERE ci.status = 'active' AND ci.content_type <> 'session_backfill' "
            "  AND lower(COALESCE(ci.project, '')) = ANY(%s) AND ci.id = ANY(%s) "
            "ORDER BY ci.updated_at DESC, ci.id DESC",
            (sorted(allowed_lows), clean_ids),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT ci.id, ci.identity_key, ci.content_type, ci.project, ci.status, "
            "       ci.created_at, ci.updated_at, ci.occurred_at, ci.tags, "
            "       l0.content AS l0, l1.content AS l1 "
            "FROM em_runtime.context_items ci "
            "LEFT JOIN em_runtime.context_layers l0 ON l0.item_id = ci.id AND l0.layer = 'l0' "
            "LEFT JOIN em_runtime.context_layers l1 ON l1.item_id = ci.id AND l1.layer = 'l1' "
            "WHERE ci.status = 'active' AND ci.content_type <> 'session_backfill' "
            "  AND lower(COALESCE(ci.project, '')) = ANY(%s) "
            "ORDER BY ci.updated_at DESC, ci.id DESC LIMIT 120",
            (sorted(allowed_lows),),
        ).fetchall()

    memories: list[dict[str, Any]] = []
    for r in rows:
        iid, ik, ctype, proj_raw, status, created_at, updated_at, occurred_at, tags_raw, l0, l1 = r
        l0_s = re.sub(r"\s+", " ", str(l0 or "")).strip()
        l1_s = re.sub(r"\s+", " ", str(l1 or "")).strip()
        memories.append({
            "id": int(iid),
            "identity_key": str(ik or ""),
            "content_type": str(ctype or "fact").strip(),
            "project": str(proj_raw or ""),
            "updated_at": str(updated_at or occurred_at or created_at or ""),
            "l0": l0_s[:360],
            "l1": l1_s[:420],
        })

    if not memories:
        raise ValueError("project_has_no_active_memories")

    catalog = _load_project_catalog(conn, state, owner_id=owner_id)
    return {
        "owner_id": str(owner_id or "").strip(),
        "source_project": src,
        "source_display_name": display_name_for(src, state),
        "source_is_generic": is_generic_project_name(src, owner_id=owner_id),
        "memories": memories,
        "formal_projects": catalog["formal_projects"],
        "candidate_projects": catalog["candidate_projects"],
        "project_meta_map": catalog["project_meta_map"],
        "lookup_by_lower": catalog["lookup_by_lower"],
        "attribution_state": state,
    }


def _build_memories_classify_messages(
    context: dict[str, Any],
    window_memories: list[dict[str, Any]],
    *,
    user_hint: str = "",
) -> list[dict[str, Any]]:
    formal_text, cand_text = _format_catalog_prompt(context)
    src = context["source_project"]
    src_name = context["source_display_name"]

    mem_lines: list[str] = []
    for m in window_memories:
        head = f"[ID={m['id']}] 类型={m['content_type']} | 更新={m['updated_at'][:16]} | key={m['identity_key'][:90]}"
        body = f"  摘要(L0): {m['l0'] or '（无）'}"
        if m["l1"] and m["l1"] != m["l0"]:
            body += f"\n  详情(L1): {m['l1'][:320]}"
        mem_lines.append(head + "\n" + body)

    system_prompt = (
        "你是 EvolvMem 资深项目与记忆归属分类专家。用户正在逐条整理历史项目桶里残余的「演进记忆」，\n"
        "核心原则：不同演进记忆可能来自不同项目，必须**逐条独立判断归属**，绝对不要把所有记忆一股脑全塞进同一个项目！\n\n"
        "【最重要规则：严格区分平台底座 vs 具体业务口径/Skill】\n"
        "- 若记忆沉淀的是某条具体业务的脚本、报表口径、异常处理、API 对接或 Skill 规则（即使在集成平台上跑），"
        "scope_type 填 business_skill，归入对应的具体业务项目。\n"
        "- 仅当记忆沉淀的是集成平台自身架构、任务框架、看板性能、登录鉴权等跨业务基础设施，scope_type 填 platform_core，归入 automation_control。\n"
        "- 本地脚本/定时任务/Windows环境/Linux系统维护/扩容，scope_type 填 ops_env，归入 local-ops 或 linux 修复。\n\n"
        "【动作规则】\n"
        "对每条记忆 ID，必须给出 action 之一：\n"
        "1. move：归入【正式项目清单】或【候选历史项目】中已有的最匹配项目（target_project 填其精确 key）。\n"
        "2. create_and_move：若该记忆明显属于一个独立业务系统/应用，但正式项目清单中尚未建档，填 suggested_new_project（简洁准确的中文项目名，2~16字）。\n"
        "3. delete：仅当该条记忆是明显过时/无意义的混合桶脏摘要、测试垃圾或已无保留价值时使用。\n"
        "4. keep：确实应保留在当前项目（或无法确定）。\n\n"
        "必须只输出严格合法的 JSON（不要输出 markdown 代码块之外的多余解释）：\n"
        "{\n"
        "  \"overall_summary\": \"一句话概括这批残余演进记忆涉及的项目分布\",\n"
        "  \"items\": [\n"
        "    {\n"
        "      \"item_id\": 1234,\n"
        "      \"action\": \"move|create_and_move|delete|keep\",\n"
        "      \"target_project\": \"已有项目key（move时必填）\",\n"
        "      \"suggested_new_project\": \"新项目名（仅create_and_move时填）\",\n"
        "      \"scope_type\": \"business_skill|platform_core|ops_env|other\",\n"
        "      \"affected_skill_or_module\": \"影响的业务Skill或系统模块名（4~24字）\",\n"
        "      \"confidence\": 0.90,\n"
        "      \"reason\": \"一句话简明依据（12~50字）\"\n"
        "    }\n"
        "  ]\n"
        "}"
    )

    hint_block = f"\n【用户补充规则（最高优先级）】\n{user_hint}\n" if user_hint else ""
    user_prompt = (
        f"当前历史桶：key={src} | 显示名={src_name}\n"
        f"{hint_block}\n"
        f"【正式项目清单（优先匹配）】\n{formal_text}\n\n"
        f"【候选历史项目】\n{cand_text}\n\n"
        f"【待逐条判断的演进记忆（共 {len(window_memories)} 条）】\n"
        + "\n\n".join(mem_lines)
        + "\n\n请覆盖上面每一条 ID，直接输出 JSON。"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def classify_project_memories_snapshot(
    context: dict[str, Any],
    *,
    user_hint: str = "",
    model_mode: str = "accurate",
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    endpoints: dict[str, LlmEndpoint] | None = None,
) -> dict[str, Any]:
    """Run AI per-memory classification without holding any DB connection."""
    t0 = time.monotonic()
    memories = context.get("memories") or []
    if not memories:
        raise ValueError("project_has_no_active_memories")

    hint = str(user_hint or "").strip()[:500]
    src = context["source_project"]
    src_low = src.lower()
    lookup = context.get("lookup_by_lower") or {}
    meta_map = context.get("project_meta_map") or {}

    windows: list[list[dict[str, Any]]] = [
        memories[i : i + MEMORY_CLASSIFY_WINDOW]
        for i in range(0, len(memories), MEMORY_CLASSIFY_WINDOW)
    ]

    raw_by_id: dict[int, dict[str, Any]] = {}
    summaries: list[str] = []
    total_in_tok = 0
    total_out_tok = 0
    used_provider = ""
    used_model = ""

    for w_mems in windows:
        llm_msgs = _build_memories_classify_messages(context, w_mems, user_hint=hint)
        resp, provider, model = _call_llm_with_fallback(
            llm_msgs,
            model_mode=model_mode,
            max_output_tokens=4096,
            transport=transport,
            endpoints=endpoints,
        )
        used_provider = provider
        used_model = model
        total_in_tok += int(resp.get("input_tokens") or 0)
        total_out_tok += int(resp.get("output_tokens") or 0)

        parsed = extract_json_object(str(resp.get("text") or ""))
        if str(parsed.get("overall_summary") or "").strip():
            summaries.append(str(parsed["overall_summary"]).strip())
        for item in (parsed.get("items") or []):
            if not isinstance(item, dict):
                continue
            try:
                iid = int(item.get("item_id") or item.get("id") or 0)
            except (ValueError, TypeError):
                continue
            if iid > 0:
                raw_by_id[iid] = item

    def _resolve_target(raw_val: str) -> str:
        s = str(raw_val or "").strip()
        if not s:
            return ""
        hit = lookup.get(s.lower())
        if hit:
            return hit
        # Also match "Name (key)" style outputs defensively
        m_paren = re.search(r"\(([^()]+)\)\s*$", s)
        if m_paren:
            hit2 = lookup.get(m_paren.group(1).strip().lower())
            if hit2:
                return hit2
        return ""

    classified_items: list[dict[str, Any]] = []
    distinct_targets: set[str] = set()
    for m in memories:
        iid = int(m["id"])
        raw = raw_by_id.get(iid) or {}
        act = str(raw.get("action") or "keep").strip().lower()
        scope = str(raw.get("scope_type") or "other").strip().lower()
        if scope not in ("business_skill", "platform_core", "ops_env", "other"):
            scope = "other"
        module = str(raw.get("affected_skill_or_module") or "").strip()[:60]
        reason = str(raw.get("reason") or "").strip()[:160]
        try:
            conf = max(0.0, min(1.0, float(raw.get("confidence", 0.78))))
        except (ValueError, TypeError):
            conf = 0.78

        tgt_proj = ""
        tgt_dname = ""
        tgt_formal = False
        new_proj = ""

        if act == "delete":
            distinct_targets.add("__delete__")
        elif act == "create_and_move":
            cand_new = str(raw.get("suggested_new_project") or raw.get("target_project") or "").strip()[:60]
            # If the suggested name actually matches an existing project, promote to move!
            resolved_existing = _resolve_target(cand_new)
            if resolved_existing and resolved_existing.lower() != src_low:
                act = "move"
                tgt_proj = resolved_existing
                pinfo = meta_map.get(resolved_existing) or {}
                tgt_dname = str(pinfo.get("display_name") or resolved_existing)
                tgt_formal = bool(pinfo.get("managed"))
                distinct_targets.add("proj:" + tgt_proj.lower())
            elif cand_new:
                new_proj = cand_new
                tgt_dname = cand_new
                distinct_targets.add("new:" + cand_new.lower())
            else:
                act = "keep"
        elif act == "move":
            resolved = _resolve_target(str(raw.get("target_project") or ""))
            if resolved and resolved.lower() != src_low:
                tgt_proj = resolved
                pinfo = meta_map.get(resolved) or {}
                tgt_dname = str(pinfo.get("display_name") or resolved)
                tgt_formal = bool(pinfo.get("managed"))
                distinct_targets.add("proj:" + tgt_proj.lower())
            else:
                # If LLM proposed an unknown project name in target_project, surface as create_and_move if non-empty
                raw_t = str(raw.get("target_project") or "").strip()[:60]
                if raw_t and raw_t.lower() != src_low and not is_generic_project_name(raw_t, owner_id=str(context.get("owner_id") or "")):
                    act = "create_and_move"
                    new_proj = raw_t
                    tgt_dname = raw_t
                    distinct_targets.add("new:" + raw_t.lower())
                else:
                    act = "keep"
        else:
            act = "keep"

        classified_items.append({
            "item_id": iid,
            "action": act,
            "target_project": tgt_proj,
            "target_display_name": tgt_dname,
            "target_is_formal": tgt_formal,
            "suggested_new_project": new_proj,
            "scope_type": scope,
            "affected_skill_or_module": module,
            "confidence": round(conf, 2),
            "reason": reason or ("建议保留核对" if act == "keep" else ""),
            "checked": act in ("move", "create_and_move", "delete"),
        })

    overall_summary = "；".join(dict.fromkeys(summaries))[:280]
    if not overall_summary:
        overall_summary = f"已完成 {len(classified_items)} 条演进记忆的逐条归属判断（涉及 {len(distinct_targets)} 类去向）。"

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "source_project": src,
        "source_display_name": context["source_display_name"],
        "total_memories": len(classified_items),
        "distinct_target_count": len(distinct_targets),
        "overall_summary": overall_summary,
        "items": classified_items,
        "model": used_model,
        "model_mode": str(model_mode or "accurate"),
        "provider": used_provider,
        "elapsed_ms": elapsed_ms,
        "input_tokens": total_in_tok,
        "output_tokens": total_out_tok,
    }


BLOCKS_CLASSIFY_WINDOW = 20
BLOCKS_CLASSIFY_MAX = 120


def load_blocks_classification_context(
    conn: Any,
    *,
    source_project: str,
    blocks: list[dict[str, Any]] | None = None,
    block_ids: list[str] | None = None,
    owner_id: str = "",
) -> dict[str, Any]:
    """Read-only snapshot of multiple session blocks + project catalog (close conn before LLM).

    Fetches high-signal opening/closing user turns and assistant conclusions across all
    selected blocks in ONE batched SQL window query (zero N+1 queries).
    """
    state = load_attribution_state(conn)
    raw_src = str(source_project or "").strip()
    src = resolve_alias(raw_src, state) if raw_src else ""

    meta_by_bid: dict[str, dict[str, Any]] = {}
    ordered_bids: list[str] = []
    if blocks:
        for b in blocks:
            if not isinstance(b, dict):
                continue
            bid = str(b.get("block_id") or "").strip()
            if bid and bid not in meta_by_bid:
                meta_by_bid[bid] = b
                ordered_bids.append(bid)
                if len(ordered_bids) >= BLOCKS_CLASSIFY_MAX:
                    break
    elif block_ids:
        for raw_bid in block_ids:
            bid = str(raw_bid or "").strip()
            if bid and bid not in meta_by_bid:
                meta_by_bid[bid] = {}
                ordered_bids.append(bid)
                if len(ordered_bids) >= BLOCKS_CLASSIFY_MAX:
                    break
    elif src:
        rows = conn.execute(
            "SELECT DISTINCT b.block_id, b.observed_last_at "
            "FROM em_history.blocks b "
            "JOIN em_history.block_projects bp ON bp.block_id = b.block_id "
            "WHERE lower(bp.project) = lower(%s) "
            "ORDER BY b.observed_last_at DESC, b.block_id DESC LIMIT %s",
            (src, BLOCKS_CLASSIFY_MAX),
        ).fetchall()
        for r in rows:
            bid = str(r[0] or "").strip()
            if bid and bid not in meta_by_bid:
                meta_by_bid[bid] = {}
                ordered_bids.append(bid)

    if not ordered_bids:
        raise ValueError("project_has_no_blocks")

    blk_rows = conn.execute(
        "SELECT block_id, adapter, title, message_count, turn_count, "
        "       observed_first_at, observed_last_at, block_json "
        "FROM em_history.blocks WHERE block_id = ANY(%s)",
        (ordered_bids,),
    ).fetchall()
    db_blk_by_id: dict[str, dict[str, Any]] = {}
    for r in blk_rows:
        bid = str(r[0] or "").strip()
        if not bid:
            continue
        bjson = r[7]
        ws_path = ""
        if isinstance(bjson, str) and bjson.strip().startswith("{"):
            try:
                bj = json.loads(bjson)
                ws_path = str(bj.get("workspace_path") or bj.get("cwd") or "").strip()
            except ValueError:
                pass
        elif isinstance(bjson, dict):
            ws_path = str(bjson.get("workspace_path") or bjson.get("cwd") or "").strip()
        db_blk_by_id[bid] = {
            "block_id": bid,
            "adapter": str(r[1] or "codex"),
            "title": str(r[2] or bid),
            "message_count": int(r[3] or 0),
            "turn_count": int(r[4] or 0),
            "observed_first_at": str(r[5] or ""),
            "observed_last_at": str(r[6] or ""),
            "workspace_path": ws_path,
        }

    valid_bids = [bid for bid in ordered_bids if bid in db_blk_by_id]
    if not valid_bids:
        raise ValueError("project_has_no_blocks")

    # Single batched SQL query: first 8 + last 4 messages per block
    msg_rows = conn.execute(
        """
        WITH ranked AS (
            SELECT block_id, ordinal, role, content, recorded_at,
                   ROW_NUMBER() OVER (PARTITION BY block_id ORDER BY ordinal ASC) AS rn_asc,
                   ROW_NUMBER() OVER (PARTITION BY block_id ORDER BY ordinal DESC) AS rn_desc
            FROM em_history.messages
            WHERE block_id = ANY(%s)
        )
        SELECT block_id, ordinal, role, content, recorded_at
        FROM ranked
        WHERE rn_asc <= 8 OR rn_desc <= 4
        ORDER BY block_id, ordinal ASC
        """,
        (valid_bids,),
    ).fetchall()

    msgs_by_bid: dict[str, list[dict[str, Any]]] = {}
    for bid, ordinal, role, content, recorded_at in msg_rows:
        msgs_by_bid.setdefault(str(bid), []).append({
            "ordinal": int(ordinal or 0),
            "role": str(role or ""),
            "content": str(content or ""),
            "recorded_at": str(recorded_at or ""),
        })

    block_summaries: list[dict[str, Any]] = []
    for bid in valid_bids:
        db_b = db_blk_by_id[bid]
        caller_b = meta_by_bid.get(bid) or {}
        msgs = msgs_by_bid.get(bid) or []
        user_snippets: list[str] = []
        asst_snippets: list[str] = []
        for m in msgs:
            role = m["role"].strip().lower()
            raw_c = m["content"]
            if role == "user":
                if _META_PREAMBLE_RE.match(raw_c):
                    continue
                cleaned = clean_user_text(raw_c, max_len=240)
                if cleaned and cleaned not in user_snippets:
                    user_snippets.append(cleaned)
            elif role == "assistant":
                cleaned = clean_asst_text(raw_c, max_len=240)
                if cleaned:
                    asst_snippets.append(cleaned)

        first_user = user_snippets[0] if user_snippets else ""
        mid_users = user_snippets[1:3]
        last_user = user_snippets[-1] if len(user_snippets) > 3 else ""
        last_asst = asst_snippets[-1] if asst_snippets else ""
        refs = _extract_turn_refs(msgs, max_refs=6)

        origin_ws_name = str(caller_b.get("origin_workspace_name") or "").strip()
        origin_ws_path = str(caller_b.get("origin_workspace_path") or db_b.get("workspace_path") or "").strip()
        if not origin_ws_name and origin_ws_path:
            origin_ws_name = origin_ws_path.rstrip("/\\").split("/")[-1].split("\\")[-1]

        block_summaries.append({
            "block_id": bid,
            "title": str(caller_b.get("title") or db_b["title"] or bid)[:180],
            "adapter": str(caller_b.get("adapter") or db_b["adapter"] or "codex"),
            "message_count": int(caller_b.get("message_count") or db_b["message_count"] or len(msgs)),
            "turn_count": int(caller_b.get("turn_count") or db_b["turn_count"] or 0),
            "observed_first_at": str(caller_b.get("observed_first_at") or db_b["observed_first_at"] or ""),
            "observed_last_at": str(caller_b.get("observed_last_at") or db_b["observed_last_at"] or ""),
            "origin_workspace_name": origin_ws_name,
            "origin_workspace_path": origin_ws_path,
            "first_user": first_user,
            "mid_users": mid_users,
            "last_user": last_user,
            "last_asst": last_asst,
            "refs": refs,
        })

    catalog = _load_project_catalog(conn, state, owner_id=owner_id)
    return {
        "owner_id": str(owner_id or "").strip(),
        "source_project": src,
        "source_display_name": display_name_for(src, state) if src else "",
        "source_is_generic": is_generic_project_name(src, owner_id=owner_id),
        "blocks": block_summaries,
        "formal_projects": catalog["formal_projects"],
        "candidate_projects": catalog["candidate_projects"],
        "project_meta_map": catalog["project_meta_map"],
        "lookup_by_lower": catalog["lookup_by_lower"],
        "attribution_state": state,
    }


def _build_blocks_classify_messages(
    context: dict[str, Any],
    window_blocks: list[dict[str, Any]],
    *,
    user_hint: str = "",
) -> list[dict[str, Any]]:
    formal_text, cand_text = _format_catalog_prompt(context)
    src = context.get("source_project") or ""
    src_name = context.get("source_display_name") or src or "未知项目"
    src_desc = (
        f"{src}（通用/未分类目录，常混杂多个项目，请归入对应的正式项目或具体业务/运维项目）"
        if context.get("source_is_generic")
        else f"{src_name}（key={src}；确属本项目的会话标 keep，明显属于其他项目的会话标 move 或 create_and_move）"
    )

    blk_lines: list[str] = []
    for idx, b in enumerate(window_blocks, 1):
        head = (
            f"B{idx} [block_id={b['block_id']}] 标题={b['title'][:120]} | "
            f"{b['message_count']}消息/{b['turn_count']}轮 | "
            f"时间={str(b['observed_last_at'])[:10]} | 目录={b['origin_workspace_name'] or '无'} | 工具={b['adapter']}"
        )
        parts = [head]
        if b["first_user"]:
            parts.append(f"  首条提问: {b['first_user']}")
        for mu in b["mid_users"]:
            parts.append(f"  后续提问: {mu[:180]}")
        if b["last_user"]:
            parts.append(f"  末尾提问: {b['last_user'][:180]}")
        if b["last_asst"]:
            parts.append(f"  助手结论: {b['last_asst'][:220]}")
        if b["refs"]:
            parts.append(f"  涉及路径/文件: {', '.join(b['refs'][:5])}")
        blk_lines.append("\n".join(parts))

    system_prompt = (
        "你是 EvolvMem 资深项目架构与会话归属分类专家。用户正在对某个项目下的多段历史会话进行**整批 AI 归属分类**，\n"
        "核心原则：必须结合每段会话的标题、提问摘要、助手结论与涉及文件路径，**逐段独立判断其真实所属项目**，绝不能盲目全塞进同一个项目！\n\n"
        "【最重要规则：严格区分平台底座 vs 具体业务口径/Skill vs 运维环境】\n"
        "- `business_skill`：讨论/修改某具体业务的脚本、报表口径、异常处理、API 对接或业务 Skill（即使跑在集成平台上）→ 归入对应的具体业务项目。\n"
        "- `platform_core`：讨论集成平台自身架构、任务框架、看板性能、登录鉴权等跨业务基础设施 → 归入 `automation_control`。\n"
        "- `ops_env`：Windows 定时任务/PowerShell/Linux 系统维护与磁盘扩容 → 归入 `local-ops` 或 `linux 修复`。\n"
        "- 若某段会话本身首尾明显混杂了 2 个以上互不相关的项目，将 `is_mixed` 设为 true，同时将 `target_project` 设为主导项目（方便用户决定直接移走或进会话按轮细拆）。\n\n"
        "【动作枚举】\n"
        "1. `move`：归入【正式项目清单】或【候选历史项目】中已有的最匹配项目（`target_project` 严格填精确 key）。\n"
        "2. `keep`：确属当前所在项目本身，无需移动。\n"
        "3. `create_and_move`：明显属于一个独立业务系统/项目但清单中尚未建档（`suggested_new_project` 填 2~16 字简洁中文名）。\n"
        "4. `unclassified`：纯闲聊或信息不足无法判断。\n\n"
        "必须 100% 覆盖下面每一条 block_id，只输出严格合法的 JSON 对象（禁止 markdown 围栏外多余文字）：\n"
        "{\n"
        "  \"overall_summary\": \"一句话概括这批会话涉及的项目分布\",\n"
        "  \"blocks\": [\n"
        "    {\n"
        "      \"block_id\": \"精确block_id\",\n"
        "      \"action\": \"move|keep|create_and_move|unclassified\",\n"
        "      \"target_project\": \"已有项目key（move时必填）\",\n"
        "      \"suggested_new_project\": \"新项目名（仅create_and_move时填）\",\n"
        "      \"scope_type\": \"business_skill|platform_core|ops_env|other\",\n"
        "      \"affected_skill_or_module\": \"影响的业务Skill或系统模块名（4~24字）\",\n"
        "      \"is_mixed\": false,\n"
        "      \"confidence\": 0.90,\n"
        "      \"reason\": \"一句话简明依据（12~55字）\"\n"
        "    }\n"
        "  ]\n"
        "}"
    )

    hint_block = f"\n【用户补充分类规则（最高优先级）】\n{user_hint}\n" if user_hint else ""
    user_prompt = (
        f"当前所在项目：{src_desc}\n"
        f"{hint_block}\n"
        f"【正式项目清单（优先匹配）】\n{formal_text}\n\n"
        f"【候选历史项目】\n{cand_text}\n\n"
        f"【待逐段分类的会话（共 {len(window_blocks)} 段）】\n"
        + "\n\n".join(blk_lines)
        + "\n\n请覆盖上面每一段 block_id，直接输出 JSON。"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def classify_project_blocks_snapshot(
    context: dict[str, Any],
    *,
    user_hint: str = "",
    model_mode: str = "accurate",
    transport: Callable[[str, list[dict[str, Any]], int], dict[str, Any]] | None = None,
    endpoints: dict[str, LlmEndpoint] | None = None,
) -> dict[str, Any]:
    """Run AI per-session classification across a batch of blocks (no DB conn held)."""
    t0 = time.monotonic()
    blocks = context.get("blocks") or []
    if not blocks:
        raise ValueError("project_has_no_blocks")

    hint = str(user_hint or "").strip()[:500]
    src = str(context.get("source_project") or "").strip()
    src_low = src.lower()
    lookup = context.get("lookup_by_lower") or {}
    meta_map = context.get("project_meta_map") or {}

    windows: list[list[dict[str, Any]]] = [
        blocks[i : i + BLOCKS_CLASSIFY_WINDOW]
        for i in range(0, len(blocks), BLOCKS_CLASSIFY_WINDOW)
    ]

    def _run_window(w_blocks: list[dict[str, Any]]) -> dict[str, Any]:
        llm_msgs = _build_blocks_classify_messages(context, w_blocks, user_hint=hint)
        resp, provider, model = _call_llm_with_fallback(
            llm_msgs,
            model_mode=model_mode,
            max_output_tokens=4096,
            transport=transport,
            endpoints=endpoints,
        )
        parsed = extract_json_object(str(resp.get("text") or ""))
        return {
            "parsed": parsed,
            "provider": provider,
            "model": model,
            "input_tokens": int(resp.get("input_tokens") or 0),
            "output_tokens": int(resp.get("output_tokens") or 0),
        }

    window_results: list[dict[str, Any]] = []
    if len(windows) > 1 and transport is None:
        max_workers = min(3, len(windows))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_run_window, w) for w in windows]
            for fut in futs:
                window_results.append(fut.result())
    else:
        for w in windows:
            window_results.append(_run_window(w))

    raw_by_bid: dict[str, dict[str, Any]] = {}
    summaries: list[str] = []
    total_in_tok = 0
    total_out_tok = 0
    used_provider = ""
    used_model = ""
    for wr in window_results:
        used_provider = wr["provider"]
        used_model = wr["model"]
        total_in_tok += wr["input_tokens"]
        total_out_tok += wr["output_tokens"]
        parsed = wr["parsed"]
        if str(parsed.get("overall_summary") or "").strip():
            summaries.append(str(parsed["overall_summary"]).strip())
        for item in (parsed.get("blocks") or parsed.get("items") or []):
            if not isinstance(item, dict):
                continue
            bid = str(item.get("block_id") or item.get("id") or "").strip()
            if bid:
                raw_by_bid[bid] = item

    def _resolve_target(raw_val: str) -> str:
        s = str(raw_val or "").strip()
        if not s:
            return ""
        hit = lookup.get(s.lower())
        if hit:
            return hit
        m_paren = re.search(r"\(([^()]+)\)\s*$", s)
        if m_paren:
            hit2 = lookup.get(m_paren.group(1).strip().lower())
            if hit2:
                return hit2
        return ""

    classified_blocks: list[dict[str, Any]] = []
    distinct_targets: set[str] = set()
    mixed_count = 0
    for b in blocks:
        bid = str(b["block_id"])
        raw = raw_by_bid.get(bid) or {}
        act = str(raw.get("action") or "keep").strip().lower()
        scope = str(raw.get("scope_type") or "other").strip().lower()
        if scope not in ("business_skill", "platform_core", "ops_env", "other"):
            scope = "other"
        module = str(raw.get("affected_skill_or_module") or "").strip()[:60]
        reason = str(raw.get("reason") or "").strip()[:160]
        is_mixed = bool(raw.get("is_mixed", False))
        if is_mixed:
            mixed_count += 1
        try:
            conf = max(0.0, min(1.0, float(raw.get("confidence", 0.78))))
        except (ValueError, TypeError):
            conf = 0.78

        tgt_proj = ""
        tgt_dname = ""
        tgt_formal = False
        new_proj = ""

        if act == "create_and_move":
            cand_new = str(raw.get("suggested_new_project") or raw.get("target_project") or "").strip()[:60]
            resolved_existing = _resolve_target(cand_new)
            if resolved_existing and resolved_existing.lower() != src_low:
                act = "move"
                tgt_proj = resolved_existing
                pinfo = meta_map.get(resolved_existing) or {}
                tgt_dname = str(pinfo.get("display_name") or resolved_existing)
                tgt_formal = bool(pinfo.get("managed"))
                distinct_targets.add("proj:" + tgt_proj.lower())
            elif cand_new and cand_new.lower() != src_low:
                new_proj = cand_new
                tgt_dname = cand_new
                distinct_targets.add("new:" + cand_new.lower())
            else:
                act = "keep"
        elif act == "move":
            resolved = _resolve_target(str(raw.get("target_project") or ""))
            if resolved and resolved.lower() != src_low:
                tgt_proj = resolved
                pinfo = meta_map.get(resolved) or {}
                tgt_dname = str(pinfo.get("display_name") or resolved)
                tgt_formal = bool(pinfo.get("managed"))
                distinct_targets.add("proj:" + tgt_proj.lower())
            else:
                raw_t = str(raw.get("target_project") or "").strip()[:60]
                if raw_t and raw_t.lower() != src_low and not is_generic_project_name(raw_t, owner_id=str(context.get("owner_id") or "")):
                    act = "create_and_move"
                    new_proj = raw_t
                    tgt_dname = raw_t
                    distinct_targets.add("new:" + raw_t.lower())
                else:
                    act = "keep"
        elif act == "unclassified":
            act = "unclassified"
        else:
            act = "keep"
            if src:
                distinct_targets.add("proj:" + src_low)

        classified_blocks.append({
            "block_id": bid,
            "title": b["title"],
            "adapter": b["adapter"],
            "message_count": b["message_count"],
            "turn_count": b["turn_count"],
            "observed_first_at": b["observed_first_at"],
            "observed_last_at": b["observed_last_at"],
            "origin_workspace_name": b["origin_workspace_name"],
            "user_excerpt": b["first_user"],
            "action": act,
            "target_project": tgt_proj,
            "target_display_name": tgt_dname,
            "target_is_formal": tgt_formal,
            "suggested_new_project": new_proj,
            "scope_type": scope,
            "affected_skill_or_module": module,
            "is_mixed": is_mixed,
            "confidence": round(conf, 2),
            "reason": reason or ("建议保留核对" if act in ("keep", "unclassified") else ""),
            "checked": act in ("move", "create_and_move"),
        })

    overall_summary = "；".join(dict.fromkeys(summaries))[:280]
    if not overall_summary:
        overall_summary = f"已完成 {len(classified_blocks)} 段会话的批量归属判断（涉及 {len(distinct_targets)} 个项目）。"

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "source_project": src,
        "source_display_name": context.get("source_display_name") or src,
        "total_blocks": len(classified_blocks),
        "distinct_target_count": len(distinct_targets),
        "mixed_count": mixed_count,
        "overall_summary": overall_summary,
        "blocks": classified_blocks,
        "model": used_model,
        "model_mode": str(model_mode or "accurate"),
        "provider": used_provider,
        "elapsed_ms": elapsed_ms,
        "input_tokens": total_in_tok,
        "output_tokens": total_out_tok,
        "windows": len(windows),
    }
