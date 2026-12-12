"""Authorized SQL lexical/pgvector retrieval; never writes impressions or notes."""
from __future__ import annotations

import json
import math
import re
import time

from .decision_context import (CONCEPT_SCORE, DOMAIN_CONCEPTS, HABIT_SCOPE_SQL, DecisionContext,
                               decision_hint, matches_business_scope)

_FIELDS = (
    "id owner_id category problem solution reusable_experience origin kind misbelief "
    "scope evidence occurrence_count importance pinned status confidence_a confidence_b "
    "stability last_used_at use_count valid_from valid_until proposal_uid source_actor "
    "source_device_id source_agent source_model revision deleted_at created_at updated_at"
).split()
_LOW_SIGNAL = {"任务", "使用", "处理", "数据", "检查", "测试", "状态", "结果",
               "系统", "请求", "调用", "验证", "项目", "返回", "出现", "问题",
               "这个", "那个", "一下", "帮我", "我们", "现在", "如何", "怎么",
               "看看", "查看", "没有", "需要", "可以", "已经", "应该", "继续",
               "什么", "为什么", "是不是", "有没有", "直接", "然后", "以及",
               "如果", "时候", "进行", "通过", "或者", "因为", "所以", "这里",
               "那里", "自己", "全部", "其他", "一样", "知道", "觉得", "感觉",
               "刚才", "之前", "之后", "目前", "同时", "今天", "昨天", "明天",
               "修复", "修改", "更新", "优化", "调整", "确认", "提交", "好的",
               "收到", "试试", "开始", "执行", "完成", "保存", "删除", "新增",
               "添加", "排查", "分析", "整理", "汇总", "总结"}
_PLATFORM_PATTERNS = {
    "mercadolibre": "(美客多|mercadolibre|mercado\\s+libre|mercado\\s+pago|{wb_l}meli{wb_r})",
    "temu": "{wb_l}temu{wb_r}",
    "ozon": "{wb_l}ozon{wb_r}",
    "wildberries": "(wildberries|wb(?:日发货|店铺|报表|广告|库存)|{wb_l}wb{wb_r})",
    "tiktok": "(tiktok|tik\\s+tok|tk(?:日发货|店铺|广告|订单|脚本|利润)|{wb_l}tk\\d*{wb_r})",
    "amazon": "(亚马逊|amazon|{wb_l}amz{wb_r})",
    "evolvmem": "{wb_l}evolvmem{wb_r}",
}
_STATUSES = {"active", "challenger", "dormant", "contested", "retired", "all"}
_BLOB = "(n.problem || E'\\n' || n.solution || E'\\n' || n.reusable_experience || E'\\n' || COALESCE(n.misbelief,''))"
_SHA = ("encode(sha256(convert_to(n.category || E'\\n' || n.problem || E'\\n' || "
        "n.solution || E'\\n' || n.reusable_experience,'UTF8')),'hex')")


def _extract_platform_domains(text: str) -> set[str]:
    if not text:
        return set()
    found = set()
    for dom, pat in _PLATFORM_PATTERNS.items():
        rendered = pat.format(wb_l="(?:^|[^a-z0-9_])", wb_r="(?:[^a-z0-9_]|$)")
        if re.search(rendered, text, re.IGNORECASE):
            found.add(dom)
    return found


def _pg_platform_pattern(domain: str) -> str:
    return "(" + _PLATFORM_PATTERNS[domain].format(wb_l="(^|[^a-z0-9_])", wb_r="([^a-z0-9_]|$)") + ")"


def _rank_score(row: dict, *, automatic=False) -> float:
    base = float(row["score"])
    bonus = 0.0
    if row.get("_project_match"):
        bonus += 0.05
    if row.get("origin") == "manual":
        bonus += 0.03
    ca = float(row.get("confidence_a") or 1.0)
    cb = float(row.get("confidence_b") or 1.0)
    use_cnt = int(row.get("use_count") or 0)
    ratio = ca / max(1e-9, ca + cb)
    if automatic and cb >= 3 and ratio < .45:
        bonus -= .08
    elif use_cnt > 0 and ratio >= .6:
        stability = row.get("stability")
        if not automatic or stability is None or float(stability) >= .45:
            bonus += .02
    elif row.get("origin") == "legacy" and use_cnt == 0 and not row.get("pinned"):
        bonus -= 0.03
    return round(base + bonus, 6)


def _validate(owner_ids, query, query_vector, contract_id, constraints, status, limit,
              offset, deadline, min_similarity, project,
              min_keyword_score=0.35, min_keyword_matches=2,
              relative_floor=None, relative_margin=0.03):
    if (not isinstance(owner_ids, list) or not 1 <= len(owner_ids) <= 100
            or any(not isinstance(o, str) or not o.strip() or len(o) > 300 for o in owner_ids)):
        raise ValueError("invalid_authorized_owners")
    if (not isinstance(query, str) or not query.strip() or len(query) > 4000
            or any(ord(c) < 32 and c not in "\n\r\t" for c in query)):
        raise ValueError("invalid_recall_query")
    if (not isinstance(constraints, dict) or len(constraints) > 20
            or any(not isinstance(k, str) or not k or len(k) > 100
                   or not isinstance(v, str) or len(v) > 1000 for k, v in constraints.items())):
        raise ValueError("invalid_recall_constraints")
    if (not isinstance(project, str) or len(project) > 300 or status not in _STATUSES
            or type(limit) is not int or not 1 <= limit <= 200
            or type(offset) is not int or not 0 <= offset <= 5000):
        raise ValueError("invalid_recall_options")
    if type(min_similarity) not in (int, float) or not 0 < min_similarity <= 1:
        raise ValueError("invalid_semantic_threshold")
    if type(min_keyword_score) not in (int, float) or not 0 < min_keyword_score <= 1:
        raise ValueError("invalid_keyword_threshold")
    if type(min_keyword_matches) is not int or not 1 <= min_keyword_matches <= 10:
        raise ValueError("invalid_keyword_matches")
    if relative_floor is not None and (
        type(relative_floor) not in (int, float) or not math.isfinite(relative_floor)
        or not 0 < relative_floor <= 1
    ):
        raise ValueError("invalid_relative_threshold")
    if (type(relative_margin) not in (int, float) or not math.isfinite(relative_margin)
            or not 0 <= relative_margin < 1):
        raise ValueError("invalid_relative_threshold")
    if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
        raise ValueError("invalid_recall_deadline")
    if query_vector is not None:
        if (not isinstance(query_vector, (list, tuple)) or len(query_vector) != 1024
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in query_vector)
                or not any(v != 0 for v in query_vector)):
            raise ValueError("invalid_retrieval_vector")
        if not isinstance(contract_id, str) or not contract_id.strip() or len(contract_id) > 256:
            raise ValueError("invalid_retrieval_contract")


def _terms(query):
    terms = set()
    for word in re.findall(r"[a-z0-9_.-]{2,}|[一-鿿]+", query.lower()):
        if re.fullmatch("[一-鿿]+", word):
            terms.update(word[i:i+2] for i in range(len(word)-1))
        else:
            terms.add(word)
    return sorted(terms - _LOW_SIGNAL, key=lambda t: (-len(t), t))[:64]


def _like(value):
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _where(owner_ids, project, constraints, status, category, origin, kind,
           *, query: str = "", exclude_ids=None, enforce_domain_isolation: bool = True,
           categories=None, project_exact: str | None = None, allow_global_cost=False):
    clauses = ["n.owner_id = ANY(%s::text[])", "jsonb_typeof(n.scope)='object'",
               "n.scope @> %s::jsonb",
               "(n.valid_from IS NULL OR n.valid_from <= CURRENT_TIMESTAMP)",
               "(n.valid_until IS NULL OR n.valid_until > CURRENT_TIMESTAMP)"]
    params = [list(dict.fromkeys(owner_ids)),
              json.dumps(constraints, ensure_ascii=False, sort_keys=True)]
    if project_exact is not None:
        if not isinstance(project_exact, str) or len(project_exact) > 300:
            raise ValueError("invalid_recall_options")
        pe = project_exact.strip()
        if pe == "__empty__":
            clauses.append("COALESCE(NULLIF(btrim(n.scope->>'project'),''), NULLIF(btrim(n.scope->>'repo'),''), '') = ''")
        elif pe and pe != "all":
            clauses.append("lower(btrim(COALESCE(NULLIF(btrim(n.scope->>'project'),''), NULLIF(btrim(n.scope->>'repo'),''), ''))) = lower(btrim(%s))")
            params.append(pe)
    elif project.strip():
        for field in ("project", "repo"):
            clauses.append(f"lower(btrim(COALESCE(n.scope->>'{field}',''))) IN ('',lower(btrim(%s)))")
            params.append(project)
    if exclude_ids:
        cleaned_excluded = sorted({str(eid) for eid in exclude_ids if isinstance(eid, str) and eid})
        if cleaned_excluded:
            clauses.append("NOT (n.id = ANY(%s::text[]))")
            params.append(cleaned_excluded)
    if enforce_domain_isolation:
        query_domains = _extract_platform_domains(f"{query}\n{project}")
        if query_domains:
            other_domains = [d for d in sorted(_PLATFORM_PATTERNS) if d not in query_domains]
            if other_domains:
                q_pat = "|".join(_pg_platform_pattern(d) for d in sorted(query_domains))
                o_pat = "|".join(_pg_platform_pattern(d) for d in other_domains)
                scope_blob = f"({_BLOB} || E'\\n' || n.scope::text)"
                domain_clause = f"NOT (({scope_blob} ~* %s) AND NOT ({scope_blob} ~* %s))"
                params.extend([o_pat, q_pat])
                if allow_global_cost:
                    # A universal pricing rule can spell out an exception for
                    # another pair of platforms. Exclude only that exact clause
                    # from the domain check, never the problem, scope or steps.
                    exception = (r"(?:^|[。；，,;])\s*(?:第[0-9一二三四五六七八九十]+步)?只允许"
                                 r"\s*[a-z0-9]+\s*(?:和|与|、|/)\s*[a-z0-9]+\s*互借(?=[，,。；;]|$)")
                    domain_clause = (f"({domain_clause} OR (n.origin='manual' "
                        "AND n.scope='{}'::jsonb AND n.problem ~ '^(各平台|全平台|所有平台|跨平台通用)' "
                        "AND NOT ((n.problem || ' ' || n.solution || ' ' || coalesce(n.misbelief,'') || ' ' || "
                        "regexp_replace(n.reusable_experience,%s,' ','gi')) ~* %s)))")
                    params.extend([exception, o_pat])
                clauses.append(domain_clause)
    if status == "all":
        clauses.append("(n.deleted_at IS NULL OR n.status='retired')")
    elif status == "retired":
        clauses.append("n.status='retired'")
    else:
        clauses.extend(["n.deleted_at IS NULL", "n.status=%s"])
        params.append(status)
    for field, value in (("category", category), ("origin", origin), ("kind", kind)):
        if value is not None:
            if not isinstance(value, str) or len(value) > 100:
                raise ValueError("invalid_recall_filter")
            clauses.append(f"n.{field}=%s")
            params.append(value)
    if categories is not None:
        if not isinstance(categories, (list, tuple)) or any(not isinstance(c, str) or len(c) > 100 for c in categories):
            raise ValueError("invalid_recall_filter")
        cat_list = list(dict.fromkeys(c.strip() for c in categories if c.strip()))
        if not cat_list:
            clauses.append("FALSE")
        else:
            clauses.append("n.category = ANY(%s::text[])")
            params.append(cat_list)
    return " AND ".join(clauses), params


def _budget(conn, deadline):
    if deadline is None:
        return
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise TimeoutError("experience_recall_deadline_exceeded")
    conn.execute("SELECT set_config('statement_timeout',%s,true), set_config('lock_timeout',%s,true)",
                 (str(remaining), str(min(100, remaining))))


def _execute(conn, sql, params, deadline):
    _budget(conn, deadline)
    return conn.execute(sql, params)


def _keyword(query, terms, expr=_BLOB, *, min_keyword_score=0.35, min_keyword_matches=2):
    # Literal patterns stay parameters. Chinese uses overlapping bigrams, with a
    # quality gate before popularity can rank a candidate.
    patterns = [_like(term) for term in terms]
    matched = f"(SELECT count(*) FROM unnest(%s::text[]) t(pattern) WHERE {expr} ILIKE t.pattern ESCAPE '\\')"
    phrase = f"({expr} ILIKE %s ESCAPE '\\')"
    score = f"(CASE WHEN {phrase} THEN 1.0 ELSE {matched}::float / %s END)"
    score_params = [_like(query), patterns, max(1, len(terms))]
    if len(terms) >= 5 and min_keyword_matches >= 3:
        req_matches = min(min_keyword_matches, len(terms))
    else:
        req_matches = min(min(2, min_keyword_matches) if min_keyword_matches < 2 else 2, len(terms))
    allow_phrase = not (min_keyword_matches >= 3 and len(terms) < 2 and len(query.strip()) < 6)
    phrase_clause = phrase if allow_phrase else "FALSE"
    phrase_params = [_like(query)] if allow_phrase else []
    standard_gate = f"({matched} >= %s AND {matched}::float / %s >= %s)"
    quality_params = [*phrase_params, patterns, req_matches, patterns, max(1, len(terms)), float(min_keyword_score)]
    if len(terms) >= 10:
        long_req = max(5, min_keyword_matches + 3)
        long_ratio = max(0.25, float(min_keyword_score) - 0.15)
        quality = f"({phrase_clause} OR {standard_gate} OR ({matched} >= %s AND {matched}::float / %s >= %s))"
        quality_params.extend([patterns, long_req, patterns, max(1, len(terms)), long_ratio])
    else:
        quality = f"({phrase_clause} OR {standard_gate})"
    return score, score_params, quality, quality_params


def _vector_filter(contract_id):
    return ("n.retrieval_embedding IS NOT NULL AND n.retrieval_embedding_contract=%s "
            f"AND n.retrieval_embedding_content_sha256={_SHA}"), [contract_id]


def _dict_rows(cursor):
    names = [d.name for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]



def _cosine_expression(literal, vector_where, vector_params):
    if literal is None:
        return "NULL::float", []
    return (f"CASE WHEN {vector_where} THEN "
            "1-(n.retrieval_embedding <=> %s::public.vector) END"), [*vector_params, literal]


def _min_matches_required(n_terms: int, min_keyword_score: float, min_keyword_matches: int) -> int:
    """Collapse standard + long-query keyword gates into one exact integer match threshold."""
    n = max(1, int(n_terms))
    if n >= 5 and min_keyword_matches >= 3:
        req_matches = min(min_keyword_matches, n)
    else:
        req_matches = min(min(2, min_keyword_matches) if min_keyword_matches < 2 else 2, n)
    std_need = max(req_matches, math.ceil(float(min_keyword_score) * n - 1e-12))
    if n >= 10:
        long_req = max(5, min_keyword_matches + 3)
        long_ratio = max(0.25, float(min_keyword_score) - 0.15)
        long_need = max(long_req, math.ceil(long_ratio * n - 1e-12))
        return min(std_need, long_need)
    return std_need


def _keyword_compact(query, terms, expr=_BLOB, *, min_keyword_score=0.35, min_keyword_matches=2):
    """Equivalent to _keyword() using one match count threshold instead of 4x repeated unnest scans."""
    patterns = [_like(term) for term in terms]
    n_terms = max(1, len(terms))
    need = _min_matches_required(n_terms, min_keyword_score, min_keyword_matches)
    matched = f"(SELECT count(*) FROM unnest(%s::text[]) t(pattern) WHERE {expr} ILIKE t.pattern ESCAPE '\\')"
    phrase = f"({expr} ILIKE %s ESCAPE '\\')"
    score = f"(CASE WHEN {phrase} THEN 1.0 ELSE {matched}::float / %s END)"
    score_params = [_like(query), patterns, n_terms]
    allow_phrase = not (min_keyword_matches >= 3 and len(terms) < 2 and len(query.strip()) < 6)
    phrase_clause = phrase if allow_phrase else "FALSE"
    phrase_params = [_like(query)] if allow_phrase else []
    quality = f"({phrase_clause} OR {matched} >= %s)"
    quality_params = [*phrase_params, patterns, need]
    return score, score_params, quality, quality_params, patterns, need, allow_phrase


def _variant_sql_expressions(query, terms, literal, contract_id, has_variants,
                             *, min_keyword_score=0.35, min_keyword_matches=2,
                             sha_expr=_SHA):
    if not has_variants:
        return "0.0::float", [], "FALSE", [], "NULL::float", []
    if terms:
        v_score, v_sp, v_quality, v_qp, v_patterns, v_need, v_allow_phrase = _keyword_compact(
            query.strip(), terms, expr="v.query_text",
            min_keyword_score=min_keyword_score, min_keyword_matches=min_keyword_matches,
        )
        v_phrase = "(v.query_text ILIKE %s ESCAPE '\\')"
        v_n = max(1, len(terms))
        v_qual_cond = f"({v_phrase} OR kw.m >= %s)" if v_allow_phrase else "(kw.m >= %s)"
        v_qual_head = [_like(query.strip()), v_need] if v_allow_phrase else [v_need]
        v_kw_sql = (
            "COALESCE((SELECT MAX(CASE WHEN "
            f"{v_qual_cond} THEN (CASE WHEN {v_phrase} THEN 1.0 ELSE kw.m::float / %s END) ELSE 0.0 END) "
            "FROM experience_query_variants v "
            "CROSS JOIN LATERAL (SELECT count(*) AS m FROM unnest(%s::text[]) t(pattern) "
            "WHERE v.query_text ILIKE t.pattern ESCAPE '\\') kw "
            f"WHERE v.owner_id=n.owner_id AND v.note_id=n.id AND v.content_sha256={sha_expr}), 0.0)"
        )
        v_kw_params = [*v_qual_head, _like(query.strip()), v_n, v_patterns]
        v_qual_sql = (
            "EXISTS (SELECT 1 FROM experience_query_variants v "
            f"WHERE v.owner_id=n.owner_id AND v.note_id=n.id AND v.content_sha256={sha_expr} AND {v_quality})"
        )
        v_qual_params = list(v_qp)
    else:
        v_kw_sql, v_kw_params = "0.0::float", []
        v_qual_sql, v_qual_params = "FALSE", []
    if literal is not None:
        v_cos_sql = (
            "(SELECT MAX(1-(v.embedding <=> %s::public.vector)) "
            "FROM experience_query_variants v "
            f"WHERE v.owner_id=n.owner_id AND v.note_id=n.id AND v.embedding IS NOT NULL "
            f"AND v.embedding_contract=%s AND v.content_sha256={sha_expr})"
        )
        v_cos_params = [literal, contract_id]
    else:
        v_cos_sql, v_cos_params = "NULL::float", []
    return v_kw_sql, v_kw_params, v_qual_sql, v_qual_params, v_cos_sql, v_cos_params


def _complete_page(conn, *, where, params, keyword, vector, variant_exprs, min_similarity,
                   limit, offset, deadline):
    """Count and page the same complete match relation with a stable SQL order."""
    score, score_params, quality, quality_params = keyword
    cosine, cosine_params = vector
    v_kw_sql, v_kw_params, v_qual_sql, v_qual_params, v_cos_sql, v_cos_params = variant_exprs
    fields = ",".join(_FIELDS)
    order = "score DESC,cardinality(match_types) DESC,pinned DESC,importance DESC,owner_id,id"
    sql = f"""WITH raw AS NOT MATERIALIZED (
        SELECT {','.join('n.'+f for f in _FIELDS)},
               {score} AS note_keyword_score,{quality} AS note_kw_eligible,
               {v_kw_sql} AS var_keyword_score,{v_qual_sql} AS var_kw_eligible,
               {cosine} AS note_cosine,{v_cos_sql} AS var_cosine
        FROM experience_notes n WHERE {where}
    ), merged AS NOT MATERIALIZED (
        SELECT {fields},
               (note_kw_eligible OR var_kw_eligible) AS keyword_eligible,
               GREATEST(
                   CASE WHEN note_kw_eligible THEN note_keyword_score ELSE 0.0 END,
                   CASE WHEN var_kw_eligible THEN var_keyword_score ELSE 0.0 END
               ) AS raw_keyword_score,
               NULLIF(GREATEST(
                   COALESCE(CASE WHEN note_cosine BETWEEN %s AND 1.000001 THEN note_cosine END, -1.0),
                   COALESCE(CASE WHEN var_cosine BETWEEN %s AND 1.000001 THEN var_cosine END, -1.0)
               ), -1.0) AS cosine
        FROM raw
    ), eligible AS NOT MATERIALIZED (
        SELECT {fields},keyword_eligible,
               CASE WHEN keyword_eligible THEN raw_keyword_score ELSE 0.0 END AS keyword_score,
               cosine
        FROM merged
    ), matches AS MATERIALIZED (
        SELECT {fields},keyword_score,cosine,
               GREATEST(keyword_score,COALESCE(cosine,0.0)) AS score,
               array_remove(ARRAY[CASE WHEN keyword_eligible THEN 'keyword' END,
                   CASE WHEN cosine IS NOT NULL THEN 'vector' END]::text[],NULL) AS match_types
        FROM eligible WHERE keyword_eligible OR cosine IS NOT NULL
    ), page AS (
        SELECT * FROM matches ORDER BY {order} LIMIT %s OFFSET %s
    ), totals AS (SELECT count(*) AS total FROM matches)
    SELECT totals.total,page.* FROM totals LEFT JOIN page ON TRUE
    ORDER BY page.score DESC,cardinality(page.match_types) DESC,
             page.pinned DESC,page.importance DESC,page.owner_id,page.id"""
    rows = _dict_rows(_execute(conn, sql,
        [*score_params,*quality_params,*v_kw_params,*v_qual_params,*cosine_params,*v_cos_params,*params,
         min_similarity,min_similarity,limit,offset], deadline))
    total = int(rows[0]["total"])
    items = []
    for row in rows:
        row.pop("total")
        if row["id"] is not None:
            row["keyword_score"] = float(row["keyword_score"])
            items.append(row)
    _budget(conn, deadline)
    return {"items": items, "total": total}

def hybrid_search(conn, *, owner_ids: list[str], query: str, query_vector: list | None,
                  contract_id: str | None, project: str = "", constraints: dict | None = None,
                  status: str = "active", category: str | None = None, origin: str | None = None,
                  kind: str | None = None, limit: int = 3, offset: int = 0,
                  include_total: bool = False, deadline: float | None = None,
                  min_similarity: float = 0.72,
                  min_keyword_score: float = 0.35,
                  min_keyword_matches: int = 2,
                  exclude_ids: list[str] | tuple[str, ...] | set[str] | None = None,
                  enforce_domain_isolation: bool = True,
                  relative_floor: float | None = None,
                  relative_margin: float = 0.03,
                  categories: list[str] | tuple[str, ...] | None = None,
                  project_exact: str | None = None, decision_context: bool = False,
                  recipient_id: str | None = None, allow_project_reference: bool = True) -> dict:
    """Search all eligible notes and query variants in SQL, then fuse bounded relevant candidates."""
    constraints = {} if constraints is None else constraints
    _validate(owner_ids, query, query_vector, contract_id, constraints, status, limit,
              offset, deadline, min_similarity, project,
              min_keyword_score=min_keyword_score, min_keyword_matches=min_keyword_matches,
              relative_floor=relative_floor, relative_margin=relative_margin)
    automatic = decision_context and status == "active" and not include_total
    intent = DecisionContext.parse(query) if automatic else None
    allow_global_cost = bool(intent and any(name == "select_cost_source" for name, _, _ in intent.concepts))
    where, params = _where(owner_ids, project, constraints, status, category, origin, kind,
                           query=query, exclude_ids=exclude_ids,
                           enforce_domain_isolation=enforce_domain_isolation,
                           categories=categories, project_exact=project_exact, allow_global_cost=allow_global_cost)
    if automatic:
        recipient = recipient_id or (owner_ids[0] if len(owner_ids) == 1 else None)
        scope_sql = HABIT_SCOPE_SQL
        params.extend([recipient, project, project])
        if not project.strip() and allow_project_reference:
            scope_sql += " OR (n.owner_id=%s AND n.origin='manual' AND n.category='业务经验')"
            params.append(recipient)
        where += f" AND (n.kind IS DISTINCT FROM 'habit' OR ({scope_sql}))"
    terms = _terms(query)
    has_variants = bool(_execute(conn, "SELECT to_regclass('experience_query_variants') IS NOT NULL", [], deadline).fetchone()[0])
    diagnostics = {"mode": "hybrid" if query_vector is not None else "keywords_only",
                   "keyword_candidates": 0, "vector_candidates": 0,
                   "variant_keyword_candidates": 0, "variant_vector_candidates": 0,
                   "total_complete": bool(include_total)}
    if not terms and query_vector is None:
        _budget(conn, deadline)
        return {"items": [], "total": 0 if include_total else None, "diagnostics": diagnostics}
    q_clean = query.strip()
    if terms:
        score, score_params, quality, quality_params, kw_patterns, kw_need, allow_phrase = _keyword_compact(
            q_clean, terms, min_keyword_score=min_keyword_score, min_keyword_matches=min_keyword_matches,
        )
    else:
        score, score_params = "0.0::float", []
        quality, quality_params = "FALSE", []
        kw_patterns, kw_need, allow_phrase = [], 1, False
    budget = min(6000, max(80, (offset + limit) * 4))
    candidates = {}
    if terms:
        n_terms = max(1, len(terms))
        q_lower = q_clean.lower()
        terms_lower = [t.lower() for t in terms]
        note_phrase = "(%s <> '' AND strpos(nb.lb, %s) > 0)"
        note_gate = f"({note_phrase} OR kw.m >= %s)" if allow_phrase else "(kw.m >= %s)"
        note_gate_params = [q_lower, q_lower, kw_need] if allow_phrase else [kw_need]
        lexical = _execute(conn,
            f"WITH note_blobs AS MATERIALIZED (SELECT n.id,n.owner_id,lower({_BLOB}) AS lb FROM experience_notes n WHERE {where}) "
            f"SELECT nb.id,nb.owner_id,(CASE WHEN {note_phrase} THEN 1.0 ELSE kw.m::float / %s END) AS keyword_score "
            "FROM note_blobs nb "
            "CROSS JOIN LATERAL (SELECT count(*) AS m FROM unnest(%s::text[]) t(tok) WHERE strpos(nb.lb, t.tok) > 0) kw "
            f"WHERE {note_gate} ORDER BY keyword_score DESC,nb.id ASC LIMIT %s",
            [*params, q_lower, q_lower, n_terms, terms_lower, *note_gate_params, budget], deadline).fetchall()
        candidates = {(owner, nid): {"keyword_score": float(s), "cosine": None,
                                    "match_types": ["keyword"]} for nid, owner, s in lexical}
        diagnostics["keyword_candidates"] = len(lexical)
    if has_variants and terms:
        n_terms = max(1, len(terms))
        q_lower = q_clean.lower()
        terms_lower = [t.lower() for t in terms]
        v_phrase = "(%s <> '' AND strpos(mv.lq, %s) > 0)"
        v_gate = f"({v_phrase} OR kw.m >= %s)" if allow_phrase else "(kw.m >= %s)"
        v_gate_params = [q_lower, q_lower, kw_need] if allow_phrase else [kw_need]
        lex_var = _execute(conn,
            f"WITH filtered_notes AS MATERIALIZED (SELECT n.id,n.owner_id,{_SHA} AS expected_sha FROM experience_notes n WHERE {where}), "
            "matched_v AS MATERIALIZED ("
            "  SELECT fn.id,fn.owner_id,lower(v.query_text) AS lq "
            "  FROM filtered_notes fn "
            "  JOIN experience_query_variants v ON v.owner_id=fn.owner_id AND v.note_id=fn.id AND v.content_sha256=fn.expected_sha"
            ") "
            f"SELECT mv.id,mv.owner_id,MAX(CASE WHEN {v_phrase} THEN 1.0 ELSE kw.m::float / %s END) AS keyword_score "
            "FROM matched_v mv "
            "CROSS JOIN LATERAL (SELECT count(*) AS m FROM unnest(%s::text[]) t(tok) WHERE strpos(mv.lq, t.tok) > 0) kw "
            f"WHERE {v_gate} "
            "GROUP BY mv.id,mv.owner_id ORDER BY keyword_score DESC,mv.id ASC LIMIT %s",
            [*params, q_lower, q_lower, n_terms, terms_lower, *v_gate_params, budget], deadline).fetchall()
        diagnostics["variant_keyword_candidates"] = len(lex_var)
        for nid, owner, s in lex_var:
            item = candidates.setdefault((owner, nid), {"keyword_score": 0.0, "cosine": None, "match_types": []})
            item["keyword_score"] = max(item["keyword_score"], float(s))
            if "keyword" not in item["match_types"]:
                item["match_types"].append("keyword")

    literal = None
    relaxed_key = None
    vector_where, vector_params = _vector_filter(contract_id)
    if query_vector is not None:
        literal = "[" + ",".join(format(float(v), ".9g") for v in query_vector) + "]"
        _execute(conn, "SELECT set_config('hnsw.ef_search',%s,true),"
            "set_config('hnsw.iterative_scan','strict_order',true),"
            "set_config('hnsw.max_scan_tuples','20000',true),"
            "set_config('hnsw.scan_mem_multiplier','4',true)",
            ["1000"], deadline)
        with conn.transaction():
            flags = conn.execute("SELECT current_setting('enable_seqscan'),current_setting('enable_sort')").fetchone()
            _execute(conn, "SELECT set_config('enable_seqscan','off',true),set_config('enable_sort','off',true)", [], deadline)
            nearest = _execute(conn,
                "SELECT n.id,n.owner_id,1-(n.retrieval_embedding <=> %s::public.vector) AS cosine "
                f"FROM experience_notes n WHERE {where} AND {vector_where} "
                "ORDER BY n.retrieval_embedding <=> %s::public.vector LIMIT %s",
                [literal, *params, *vector_params, literal, budget], deadline).fetchall()
            nearest_var = []
            if has_variants:
                nearest_var = _execute(conn,
                    "SELECT v.note_id,v.owner_id,1-(v.embedding <=> %s::public.vector) AS cosine "
                    "FROM experience_query_variants v "
                    "JOIN experience_notes n ON n.id=v.note_id AND n.owner_id=v.owner_id "
                    f"WHERE {where} AND v.embedding IS NOT NULL AND v.embedding_contract=%s AND v.content_sha256={_SHA} "
                    "ORDER BY v.embedding <=> %s::public.vector LIMIT %s",
                    [literal, *params, contract_id, literal, min(6000, budget * 4)], deadline).fetchall()
            conn.execute("SELECT set_config('enable_seqscan',%s,true),set_config('enable_sort',%s,true)", flags)
        # With hnsw.iterative_scan='strict_order', rows arrive in strictly non-increasing cosine order.
        # If HNSW already crossed below min_similarity, an exact full scan cannot uncover any higher row.
        nearest_cos = [float(c) for _, _, c in nearest if c is not None and math.isfinite(c)]
        need_exact_note = (
            not include_total
            and sum(c >= min_similarity for c in nearest_cos) < offset + limit
            and (not nearest_cos or min(nearest_cos) >= min_similarity)
        )
        if need_exact_note:
            exact = _execute(conn,
                "SELECT n.id,n.owner_id,1-(n.retrieval_embedding <=> %s::public.vector) AS cosine "
                f"FROM experience_notes n WHERE {where} AND {vector_where} "
                "AND (1-(n.retrieval_embedding <=> %s::public.vector)) >= %s "
                "ORDER BY (n.retrieval_embedding <=> %s::public.vector)+0 LIMIT %s",
                [literal, *params, *vector_params, literal, min_similarity, literal, budget], deadline).fetchall()
            nearest = list({(o,i):(i,o,c) for i,o,c in [*nearest,*exact]}.values())
            diagnostics["vector_fallback"] = "filtered_exact_underfill"
        var_cos = [float(c) for _, _, c in nearest_var if c is not None and math.isfinite(c)]
        need_exact_var = (
            has_variants
            and not include_total
            and sum(c >= min_similarity for c in var_cos) < offset + limit
            and (not var_cos or min(var_cos) >= min_similarity)
        )
        if need_exact_var:
            exact_var = _execute(conn,
                f"WITH filtered_notes AS MATERIALIZED (SELECT n.id,n.owner_id,{_SHA} AS expected_sha FROM experience_notes n WHERE {where}) "
                "SELECT v.note_id,v.owner_id,1-(v.embedding <=> %s::public.vector) AS cosine "
                "FROM filtered_notes fn "
                "JOIN experience_query_variants v ON v.owner_id=fn.owner_id AND v.note_id=fn.id AND v.content_sha256=fn.expected_sha "
                "WHERE v.embedding IS NOT NULL AND v.embedding_contract=%s "
                "AND (1-(v.embedding <=> %s::public.vector)) >= %s "
                "ORDER BY (v.embedding <=> %s::public.vector)+0 LIMIT %s",
                [*params, literal, contract_id, literal, min_similarity, literal, min(6000, budget * 4)], deadline).fetchall()
            nearest_var = [*nearest_var, *exact_var]

        best_var_cos: dict[tuple[str, str], float] = {}
        for nid, owner, cosine in nearest_var:
            if cosine is None or not math.isfinite(cosine) or cosine < min_similarity:
                continue
            prev = best_var_cos.get((owner, nid))
            if prev is None or cosine > prev:
                best_var_cos[(owner, nid)] = float(cosine)
        diagnostics["variant_vector_candidates"] = len(best_var_cos)

        if relative_floor is not None and not include_total:
            per_note: dict[tuple[str, str], float] = {}
            for nid, owner, cosine in nearest:
                if cosine is None or not math.isfinite(cosine):
                    continue
                c = float(cosine)
                prev = per_note.get((owner, nid))
                if prev is None or c > prev:
                    per_note[(owner, nid)] = c
            for nid, owner, cosine in nearest_var:
                if cosine is None or not math.isfinite(cosine):
                    continue
                c = float(cosine)
                prev = per_note.get((owner, nid))
                if prev is None or c > prev:
                    per_note[(owner, nid)] = c
            for (owner, nid), vcos in best_var_cos.items():
                prev = per_note.get((owner, nid))
                if prev is None or vcos > prev:
                    per_note[(owner, nid)] = vcos
            if per_note:
                ranked_vec = sorted(per_note.items(), key=lambda kv: (-kv[1], kv[0]))
                top_key, top_cos = ranked_vec[0]
                second_cos = ranked_vec[1][1] if len(ranked_vec) > 1 else None
                if (top_cos < min_similarity and top_cos >= relative_floor
                        and (second_cos is None or top_cos - second_cos >= relative_margin)):
                    relaxed_key = top_key
                    item = candidates.setdefault(relaxed_key,
                        {"keyword_score": 0.0, "cosine": None, "match_types": []})
                    item["cosine"] = max(item["cosine"] or 0.0, top_cos)
                    if "vector" not in item["match_types"]:
                        item["match_types"].append("vector")
                    diagnostics["relative_top1"] = round(top_cos, 4)

        for nid, owner, cosine in nearest:
            if cosine is None or not math.isfinite(cosine) or cosine < min_similarity:
                continue
            item = candidates.setdefault((owner, nid),
                {"keyword_score": 0.0, "cosine": None, "match_types": []})
            item["cosine"] = max(item["cosine"] or 0.0, float(cosine))
            if "vector" not in item["match_types"]:
                item["match_types"].append("vector")
            diagnostics["vector_candidates"] += 1
        for (owner, nid), vcos in best_var_cos.items():
            item = candidates.setdefault((owner, nid),
                {"keyword_score": 0.0, "cosine": None, "match_types": []})
            item["cosine"] = max(item["cosine"] or 0.0, vcos)
            if "vector" not in item["match_types"]:
                item["match_types"].append("vector")

    variant_exprs = _variant_sql_expressions(
        query, terms, literal, contract_id, has_variants,
        min_keyword_score=min_keyword_score, min_keyword_matches=min_keyword_matches,
    )
    if include_total:
        complete = _complete_page(conn, where=where, params=params,
            keyword=(score,score_params,quality,quality_params),
            vector=_cosine_expression(literal,vector_where,vector_params),
            variant_exprs=variant_exprs,
            min_similarity=min_similarity,limit=limit,offset=offset,deadline=deadline)
        diagnostics["pagination"] = "stable_exact_sql"
        return {**complete, "diagnostics": diagnostics}
    total = None
    aliases, primary, procedures = {}, {}, {}
    if intent:
        diagnostics.update(concept_matches=0, stage_filtered=0)
        for name, patterns, include_rule in intent.concepts:
            if min_keyword_score > CONCEPT_SCORE or len(patterns) < min_keyword_matches:
                continue
            if name in DOMAIN_CONCEPTS:
                # A shared word like "store" or "client" must not introduce
                # another platform's rule. Require the same explicit domain
                # in the note title, even if the solution mentions it in passing.
                domains = _extract_platform_domains(f"{query}\n{project}")
                if len(domains) != 1:
                    continue
                patterns = (*patterns, _pg_platform_pattern(next(iter(domains))))
                include_rule = False
            field = "(n.problem || ' ' || n.reusable_experience)" if include_rule else "n.problem"
            matches = _execute(conn,
                "SELECT n.owner_id,n.id,n.problem ~* ALL(%s::text[]) AS direct, "
                "(n.origin='manual' AND n.owner_id=%s AND n.reusable_experience ~* ALL(%s::text[])) AS maintained "
                f"FROM experience_notes n WHERE {where} AND {field} ~* ALL(%s::text[]) "
                "ORDER BY direct DESC,maintained DESC,n.importance DESC,n.id,n.owner_id LIMIT %s",
                [list(patterns), recipient, list(patterns), *params, list(patterns), min(24, budget)], deadline).fetchall()
            for owner, nid, direct, maintained in matches:
                key = (owner, nid)
                aliases.setdefault(key, set()).add(name)
                if direct:
                    primary.setdefault(key, set()).add(name)
                elif maintained:
                    procedures.setdefault(key, set()).add(name)
                candidates.setdefault(key, {})
        diagnostics["concept_matches"] = len(aliases)
    if not candidates:
        return {"items": [], "total": total, "diagnostics": diagnostics}
    cosine_sql, cosine_params = _cosine_expression(literal,vector_where,vector_params)
    v_kw_sql, v_kw_params, v_qual_sql, v_qual_params, v_cos_sql, v_cos_params = variant_exprs
    rows = _dict_rows(_execute(conn,
        f"SELECT {','.join('n.'+f for f in _FIELDS)},{score} AS keyword_score,"
        f"{quality} AS keyword_eligible,{v_kw_sql} AS var_keyword_score,{v_qual_sql} AS var_kw_eligible,"
        f"{cosine_sql} AS cosine,{v_cos_sql} AS var_cosine "
        f"FROM experience_notes n WHERE {where} AND n.id=ANY(%s::text[])",
        [*score_params, *quality_params, *v_kw_params, *v_qual_params, *cosine_params, *v_cos_params, *params,
         sorted({nid for _, nid in candidates})], deadline))
    fused = []
    for row in rows:
        key = (row["owner_id"], row["id"])
        if key not in candidates:
            continue
        if intent and not intent.allows(row):
            diagnostics["stage_filtered"] += 1
            continue
        note_kw_ok = bool(row.pop("keyword_eligible"))
        var_kw_ok = bool(row.pop("var_kw_eligible"))
        note_kw = float(row["keyword_score"]) if note_kw_ok else 0.0
        var_kw = float(row.pop("var_keyword_score") or 0.0) if var_kw_ok else 0.0
        note_cos = row["cosine"]
        var_cos = row.pop("var_cosine")
        thr = relative_floor if (relaxed_key is not None and key == relaxed_key) else min_similarity
        valid_cos = [float(c) for c in (note_cos, var_cos) if c is not None and math.isfinite(c) and c >= thr]
        best_cos = max(valid_cos) if valid_cos else None
        if (automatic and key == relaxed_key and best_cos is not None and best_cos < min_similarity
                and key not in aliases and not (note_kw_ok or var_kw_ok)):
            # A lone weak neighbour can be a clear leader in an unrelated
            # corpus. Require a concrete shared term for this fallback only.
            topic = _terms(row["problem"] + " " + row["reusable_experience"])
            if set(terms).isdisjoint(topic):
                diagnostics["stage_filtered"] += 1
                continue

        matched = []
        if note_kw_ok or var_kw_ok or key in aliases:
            matched.append("keyword")
            row["keyword_score"] = max(note_kw, var_kw, CONCEPT_SCORE if key in aliases else 0.0)
        else:
            row["keyword_score"] = 0.0
        if best_cos is not None:
            matched.append("vector")
            row["cosine"] = best_cos
        else:
            row["cosine"] = None
        if not matched:
            continue
        scope = row.get("scope")
        if isinstance(scope, str):
            try:
                scope = json.loads(scope)
            except Exception:
                scope = {}
        if not isinstance(scope, dict):
            scope = {}
        proj_norm = project.strip().lower()
        note_proj = str(scope.get("project") or scope.get("repo") or "").strip().lower()
        if automatic and not proj_norm and row.get("kind") == "habit":
            labels = {str(scope.get(k) or "").strip().lower() for k in ("project", "repo")} - {""}
            if labels:
                if len(labels) != 1 or not allow_project_reference:
                    continue
                label, = labels
                if not matches_business_scope(
                        label, query, intent, _extract_platform_domains, row, matched_actions=aliases.get(key, ())):
                    continue
                hint = decision_hint(row, recipient, query, reference=True)
                if not hint:
                    continue
                row["_reference_hint"] = hint
        row["_project_match"] = bool(proj_norm) and note_proj == proj_norm
        row["match_types"] = matched
        row["score"] = max(row["keyword_score"], row["cosine"] or 0)
        fused.append(row)
    fused.sort(key=lambda r: (-_rank_score(r, automatic=bool(intent)), -r["score"], -len(r["match_types"]), -bool(r["pinned"]),
                              -r["importance"], r["owner_id"], r["id"]))
    if aliases:
        # Use the existing top-k budget for different requested steps before
        # repeating one. A clear exact match keeps its normal priority.
        # A cross-reference in one procedure should not displace the
        # dedicated answer to another part of the question. Compute after
        # filtering so an unavailable note cannot suppress a valid fallback.
        # An owner's full maintained rule may answer the task directly
        # even if its title only describes the incident that motivated it.
        for key, topics in procedures.items():
            primary.setdefault(key, topics)
        dedicated = {name for row in fused
                     for name in primary.get((row["owner_id"], row["id"]), ())}

        def actions(row):
            key = (row["owner_id"], row["id"])
            return primary.get(key, set()) | (aliases.get(key, set()) - dedicated)

        covered = set()
        for pos in range(min(len(fused), limit + offset)):
            def priority(row):
                return _rank_score(row, automatic=True) + (.11 if actions(row) - covered else 0)
            best = max(range(pos, len(fused)), key=lambda i: priority(fused[i]))
            if best != pos:
                fused.insert(pos, fused.pop(best))
            covered.update(actions(fused[pos]))
            if len(covered) == len(intent.concepts):
                break
        diagnostics["covered_actions"] = sorted(covered)
    for r in fused:
        r.pop("_project_match", None)
    _budget(conn, deadline)
    return {"items": fused[offset:offset + limit], "total": total, "diagnostics": diagnostics}
