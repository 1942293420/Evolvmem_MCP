"""Hypothetical query-variant generation and HNSW/GIN backfill for paraphrase recall."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable

from evolvmem.experience_v2.embedding_client import EmbeddingClient, note_content_sha256
from evolvmem.experience_v2.llm_meter import BudgetConfig, default_http_transport, load_llm_endpoints_from_file, metered_llm
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn

_FENCE_RE = re.compile(r'^\s*```(?:json)?\s*|\s*```\s*\Z', re.IGNORECASE)
_QUERY_PROMPT = (
    '你是经验检索改写器。根据下面这条经验，生成4条“用户下次踩坑或咨询口语会怎么问”的简短搜索问法（每条12~48字）。\n'
    '要求：\n'
    '1) 用同义词、业务别名、常见表象、报错场景换说法，避免逐字照抄原文problem；\n'
    '2) 覆盖“怎么做/用哪个/口径是什么/为什么错/踩坑排查”等不同问法；\n'
    '3) 严格只输出一个 JSON 字符串数组，例如 ["问法1","问法2","问法3","问法4"]。'
)


def _clip(text: str, limit: int = 120) -> str:
    s = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(s) <= limit:
        return s
    return s[:limit].rstrip(' ，,;；。. ')


def _deterministic_variants(
    problem: str,
    solution: str,
    reusable_experience: str,
    category: str = '',
    scope: dict[str, Any] | None = None,
) -> list[str]:
    prob = _clip(problem, 96)
    sol = _clip(solution, 96)
    rule = _clip(reusable_experience, 96)
    scope_vals = [str(v).strip() for v in (scope or {}).values() if isinstance(v, str) and v.strip()]
    prefix = f"{' '.join(scope_vals[:2])} " if scope_vals else ''
    entities = re.findall(r'[A-Za-z0-9_.-]{3,32}', f'{problem} {solution} {reusable_experience}')
    ent_hint = ' '.join(dict.fromkeys(entities[:4]))
    raw = [
        _clip(f'{prefix}遇到{prob}怎么处理与排查'),
        _clip(f'{prefix}{rule} 适用前提和正确口径是什么'),
        _clip(f'{category or "经验"} {ent_hint}：{sol[:64]}'),
        _clip(f'{prob} 正确做法与注意事项'),
    ]
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        key = item.casefold()
        if item and key not in seen:
            seen.add(key)
            out.append(item)
    return out[:5] or [_clip(problem or reusable_experience or solution or '经验检索')]


def _parse_variants_json(text: str) -> list[str]:
    cleaned = _FENCE_RE.sub('', str(text or '')).strip()
    arr = None
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            arr = parsed
    except ValueError:
        s, e = cleaned.find('['), cleaned.rfind(']')
        if s != -1 and e > s:
            try:
                parsed = json.loads(cleaned[s : e + 1])
                if isinstance(parsed, list):
                    arr = parsed
            except ValueError:
                pass
    if not isinstance(arr, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for x in arr:
        if isinstance(x, str):
            val = _clip(x, 160)
            if val and val.casefold() not in seen:
                seen.add(val.casefold())
                out.append(val)
    return out[:5]


def generate_query_variants(
    problem: str,
    solution: str,
    reusable_experience: str,
    category: str = '',
    scope: dict[str, Any] | None = None,
    *,
    llm_fn: Callable[[list[dict[str, Any]]], str] | None = None,
) -> list[str]:
    """Generate 3-5 diverse retrieval queries via Flash LLM when provided, else deterministic fallback."""
    fallback = _deterministic_variants(problem, solution, reusable_experience, category, scope)
    if llm_fn is not None:
        scope_txt = json.dumps(scope or {}, ensure_ascii=False, sort_keys=True)[:300]
        user_msg = (
            f'分类: {category}\n范围: {scope_txt}\n'
            f'问题: {_clip(problem, 220)}\n解法: {_clip(solution, 360)}\n规则: {_clip(reusable_experience, 220)}'
        )
        try:
            raw_text = llm_fn([
                {'role': 'system', 'content': _QUERY_PROMPT},
                {'role': 'user', 'content': user_msg},
            ])
            parsed = _parse_variants_json(raw_text)
            if len(parsed) >= 3:
                return parsed[:5]
            merged = list(parsed)
            seen = {x.casefold() for x in merged}
            for item in fallback:
                if item.casefold() not in seen:
                    seen.add(item.casefold())
                    merged.append(item)
            return merged[:5]
        except Exception:
            pass
    return fallback


def _vec_literal(vec: list[float] | None) -> str | None:
    if vec is None:
        return None
    return '[' + ','.join(f'{float(v):.8g}' for v in vec) + ']'


def upsert_note_query_variants(
    conn,
    *,
    owner_id: str,
    note_id: str,
    category: str,
    problem: str,
    solution: str,
    reusable_experience: str,
    scope: dict[str, Any] | None = None,
    embedding_client: EmbeddingClient | None = None,
    llm_fn: Callable[[list[dict[str, Any]]], str] | None = None,
    force: bool = False,
) -> int:
    """Persist up to 5 query variants for note_id if stale or missing."""
    sha = note_content_sha256({
        'category': category,
        'problem': problem,
        'solution': solution,
        'reusable_experience': reusable_experience,
    })
    contract = getattr(embedding_client, 'retrieval_contract_id', None) if embedding_client is not None else None
    if not force:
        existing = conn.execute(
            """SELECT count(*), bool_and(content_sha256 = %s),
                      bool_and(%s::text IS NULL OR (embedding IS NOT NULL AND embedding_contract = %s))
               FROM experience_query_variants
               WHERE owner_id = %s AND note_id = %s""",
            (sha, contract, contract, owner_id, note_id),
        ).fetchone()
        if existing and int(existing[0] or 0) >= 3 and existing[1] and existing[2]:
            return 0

    variants = generate_query_variants(problem, solution, reusable_experience, category, scope, llm_fn=llm_fn)
    rows: list[tuple[str, str, int, str, str | None, str | None, str]] = []
    for idx, q in enumerate(variants[:5], 1):
        vec_lit = None
        if embedding_client is not None and hasattr(embedding_client, 'encode_query'):
            vec = embedding_client.encode_query(q, deadline=time.monotonic() + 2.0)
            vec_lit = _vec_literal(vec)
        rows.append((owner_id, note_id, idx, q, vec_lit, contract, sha))

    with conn.transaction():
        conn.execute('DELETE FROM experience_query_variants WHERE owner_id = %s AND note_id = %s', (owner_id, note_id))
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO experience_query_variants
                       (owner_id, note_id, variant_idx, query_text, embedding, embedding_contract, content_sha256)
                   VALUES (%s, %s, %s, %s, %s::public.vector, %s, %s)""",
                rows,
            )
    return len(rows)


def maybe_refresh_note_variants(conn, note: dict[str, Any], *, embedding_client=None) -> int:
    """Non-blocking variant sync on active experience writes; skips gracefully when table missing."""
    if not note or note.get('status') != 'active' or note.get('deleted_at') is not None:
        return 0
    if not conn.execute("SELECT to_regclass('experience_query_variants') IS NOT NULL").fetchone()[0]:
        return 0
    if embedding_client is None or not hasattr(embedding_client, 'encode_query'):
        return 0
    with conn.transaction():
        return upsert_note_query_variants(
            conn,
            owner_id=str(note['owner_id']),
            note_id=str(note['id']),
            category=str(note['category']),
            problem=str(note['problem']),
            solution=str(note['solution']),
            reusable_experience=str(note['reusable_experience']),
            scope=note.get('scope') if isinstance(note.get('scope'), dict) else {},
            embedding_client=embedding_client,
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Backfill pre-generated query variants for experience_notes.')
    ap.add_argument('--backfill', action='store_true')
    ap.add_argument('--owner', required=True)
    ap.add_argument('--use-llm', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args(argv)

    settings = load_pg_experience_settings()
    emb_client = EmbeddingClient.from_environment()
    endpoints = load_llm_endpoints_from_file() if args.use_llm else {}
    flash = endpoints.get('flash') or endpoints.get('primary')
    transport = default_http_transport(flash, timeout_seconds=20.0) if flash else None

    updated = skipped = errors = 0
    with open_experience_conn(settings, role='coordinator') as conn:
        notes = conn.execute(
            """SELECT id, category, problem, solution, reusable_experience, scope
               FROM experience_notes
               WHERE owner_id = %s AND status = 'active' AND deleted_at IS NULL
               ORDER BY importance DESC, updated_at DESC, id""",
            (args.owner,),
        ).fetchall()
        if args.limit > 0:
            notes = notes[: args.limit]
        for nid, cat, prob, sol, reusable, scope_raw in notes:
            scope = json.loads(scope_raw) if isinstance(scope_raw, str) else (scope_raw or {})
            if args.dry_run:
                variants = generate_query_variants(prob, sol, reusable, cat, scope)
                print(nid, '->', variants)
                updated += 1
                continue

            def _llm(msgs: list[dict[str, Any]]) -> str:
                assert flash is not None and transport is not None
                res = metered_llm(
                    track='query_expansion',
                    stage='query_expansion',
                    model=flash.model,
                    messages=msgs,
                    session_id=f'qv:{nid}',
                    max_output_tokens=220,
                    conn=conn,
                    owner_id=args.owner,
                    budget=BudgetConfig(),
                    transport=transport,
                )
                return res.text

            try:
                cnt = upsert_note_query_variants(
                    conn,
                    owner_id=args.owner,
                    note_id=nid,
                    category=cat,
                    problem=prob,
                    solution=sol,
                    reusable_experience=reusable,
                    scope=scope,
                    embedding_client=emb_client,
                    llm_fn=_llm if (flash and transport) else None,
                    force=args.force,
                )
                conn.commit()
                if cnt:
                    updated += 1
                else:
                    skipped += 1
            except Exception as exc:
                conn.rollback()
                errors += 1
                print(f'ERROR {nid}: {type(exc).__name__}: {exc}', file=sys.stderr)
    print(json.dumps({'owner': args.owner, 'updated': updated, 'skipped': skipped, 'errors': errors}, ensure_ascii=False))
    return 0 if errors == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
