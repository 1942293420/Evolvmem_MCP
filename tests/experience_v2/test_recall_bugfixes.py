"""Unit tests for EvolvMem recall, query-variant refresh, and context search/recall fixes."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import sys
import types

import pytest

from evolvmem.experience_v2 import hybrid_search as hs
from evolvmem.experience_v2.embedding_client import EmbeddingProjection, note_content_sha256
from evolvmem.experience_v2.writer import ExperienceWriter, Op, TicketIssuer


def _import_continuity_store(monkeypatch):
    if sys.platform == "win32" and "fcntl" not in sys.modules:
        monkeypatch.setitem(sys.modules, "fcntl", types.ModuleType("fcntl"))
    from evolvmem.history_pg import continuity_store
    return continuity_store


def _make_note_row(
    note_id: str,
    *,
    owner_id: str = "alice",
    category: str = "前端经验",
    problem: str = "旧问题",
    solution: str = "旧方案",
    reusable_experience: str = "旧规则",
    revision: int = 1,
    deleted_at=None,
    status: str = "active",
) -> tuple:
    now = datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)
    return (
        note_id, owner_id, category, problem, solution, reusable_experience,
        "manual", None, "", {}, [], 1, 5, False, status,
        1.0, 1.0, 0.5, None, 0, None, None, None,
        owner_id, "", "", "", revision, deleted_at, now, now,
        "contract-1024", "0" * 64, now,
    )


class _FakeWriterConn:
    def __init__(self, initial_row=None):
        self.row = initial_row
        self.queries: list[str] = []

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=None):
        self.queries.append(sql)
        cur = types.SimpleNamespace(fetchone=lambda: None)
        norm = " ".join(sql.split())
        if "FROM experience_requests" in norm:
            return cur
        if "FROM experience_embedding_policy" in norm:
            return types.SimpleNamespace(fetchone=lambda: (False, "contract-1024", "legacy-768"))
        if "FROM experience_notes WHERE owner_id = %s AND id = %s FOR UPDATE" in norm:
            return types.SimpleNamespace(fetchone=lambda: self.row)
        if norm.startswith("INSERT INTO experience_notes"):
            (
                nid, owner_id, category, problem, solution, reusable,
                origin, kind, misbelief, _scope, _ev, _imp, _pinned, status,
                _vf, _vu, _vec, _puid, actor, _dev, _agent, _model,
                rev, del_at, c_at, u_at, _rvec, r_contract, r_sha, r_upd,
            ) = params
            self.row = (
                nid, owner_id, category, problem, solution, reusable,
                origin, kind, misbelief, {}, [], 1, 5, False, status,
                1.0, 1.0, 0.5, None, 0, None, None, None,
                actor, "", "", "", rev, del_at, c_at, u_at,
                r_contract, r_sha, r_upd,
            )
            return cur
        if norm.startswith("UPDATE experience_notes SET category = %s"):
            cat, prob, sol, reusable, _changed, now, *rest = params
            row = list(self.row)
            row[2], row[3], row[4], row[5] = cat, prob, sol, reusable
            row[27] = int(row[27]) + 1
            row[30] = now
            self.row = tuple(row)
            return cur
        if norm.startswith("UPDATE experience_notes SET deleted_at = %s"):
            del_at, now, *_ = params
            row = list(self.row)
            row[27] = int(row[27]) + 1
            row[28] = del_at
            row[30] = now
            self.row = tuple(row)
            return cur
        if "FROM experience_notes WHERE owner_id = %s AND id = %s" in norm:
            return types.SimpleNamespace(fetchone=lambda: self.row)
        if norm.startswith("INSERT INTO experience_events"):
            return types.SimpleNamespace(fetchone=lambda: (1,))
        return cur


class _FakeEnvEmbeddingClient:
    retrieval_contract_id = "contract-1024"
    legacy_contract_id = "legacy-768"

    def encode_note(self, note, *, deadline=None):
        return EmbeddingProjection(
            legacy_embedding=[1.0] + [0.0] * 767,
            retrieval_embedding=[1.0] + [0.0] * 1023,
            contract_id=self.retrieval_contract_id,
            content_sha256=note_content_sha256(note),
        )

    def encode_query(self, text, *, deadline=None):
        return [1.0] + [0.0] * 1023


@pytest.mark.parametrize("action", ["create", "update", "reembed", "restore"])
def test_writer_refreshes_query_variants_from_env_when_client_is_none(monkeypatch, action):
    secret = b"test-secret-key-01"
    issuer = TicketIssuer(secret)
    ticket = issuer.issue(proposal_uid="manual:p1", decision_id="user:d1", lane="user_fast")
    fake_client = _FakeEnvEmbeddingClient()

    monkeypatch.setenv("EVOLVMEM_EXPERIENCE_EMBEDDING_CONFIG", "C:/fake/embedding.json")
    monkeypatch.setattr(
        "evolvmem.experience_v2.embedding_client.EmbeddingClient.from_environment",
        classmethod(lambda cls: fake_client),
    )

    calls: list[tuple[str, object]] = []

    def _fake_refresh(conn, note, *, embedding_client=None):
        calls.append((note["id"], embedding_client))
        return 4

    monkeypatch.setattr("evolvmem.experience_v2.query_expansion.maybe_refresh_note_variants", _fake_refresh)

    note_id = "manual-" + "a" * 32
    initial = None
    if action != "create":
        initial = _make_note_row(
            note_id,
            deleted_at=datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc) if action == "restore" else None,
        )
    conn = _FakeWriterConn(initial_row=initial)
    writer = ExperienceWriter(secret)

    kwargs = dict(
        action=action,
        owner_id="alice",
        actor_id="alice",
        request_id=f"req-{action}-01",
        note_id=None if action == "create" else note_id,
        category="前端经验",
        problem="旧问题",
        solution="旧方案",
        reusable_experience="旧规则",
        expected_revision=1 if action != "create" else None,
    )
    if action == "reembed":
        kwargs["expected_content_sha256"] = note_content_sha256({
            "category": "前端经验",
            "problem": "旧问题",
            "solution": "旧方案",
            "reusable_experience": "旧规则",
        })
    res = writer.apply(conn, ticket, Op(**kwargs))
    assert res["ok"] is True
    assert len(calls) == 1
    assert calls[0][1] is fake_client


def test_writer_variant_refresh_failure_logs_warning_without_blocking(monkeypatch, caplog):
    secret = b"test-secret-key-02"
    issuer = TicketIssuer(secret)
    ticket = issuer.issue(proposal_uid="manual:p2", decision_id="user:d2", lane="user_fast")
    fake_client = _FakeEnvEmbeddingClient()

    monkeypatch.setenv("EVOLVMEM_EXPERIENCE_EMBEDDING_CONFIG", "C:/fake/embedding.json")
    monkeypatch.setattr(
        "evolvmem.experience_v2.embedding_client.EmbeddingClient.from_environment",
        classmethod(lambda cls: fake_client),
    )

    def _boom(conn, note, *, embedding_client=None):
        raise RuntimeError("variant_db_error")

    monkeypatch.setattr("evolvmem.experience_v2.query_expansion.maybe_refresh_note_variants", _boom)

    conn = _FakeWriterConn()
    writer = ExperienceWriter(secret)
    with caplog.at_level(logging.WARNING, logger="evolvmem.experience_v2.writer"):
        res = writer.apply(
            conn,
            ticket,
            Op(
                action="create",
                owner_id="alice",
                actor_id="alice",
                request_id="req-create-warn-01",
                category="前端经验",
                problem="测试问题",
                solution="测试办法",
                reusable_experience="测试规则",
            ),
        )
    assert res["ok"] is True
    assert any("query_variant_refresh_failed" in rec.message and "RuntimeError" in rec.message for rec in caplog.records)


def test_hybrid_search_stopwords_and_keyword_gates():
    for generic in ("修复", "继续", "确认", "优化", "整理", "汇总"):
        assert hs._terms(generic) == []

    # Strict hook mode disables 1-term phrase bypass on short prompt.
    _, _, q_short_hook, p_short_hook = hs._keyword(
        "部署", ["部署"], min_keyword_score=0.55, min_keyword_matches=3
    )
    assert q_short_hook.startswith("(FALSE OR ")
    assert "%部署%" not in p_short_hook

    # Long Chinese natural sentence gets a calibrated long-query OR branch.
    long_q = "无头模式看不见浏览器窗口以为脚本没运行"
    terms = hs._terms(long_q)
    assert len(terms) >= 10

    _, _, q_long_full, p_long_full = hs._keyword(
        long_q, terms, min_keyword_score=0.45, min_keyword_matches=2
    )
    assert q_long_full.count(" OR ") == 2
    assert p_long_full[-4] == 5
    assert p_long_full[-1] == pytest.approx(0.30, abs=1e-6)

    _, _, q_long_hook, p_long_hook = hs._keyword(
        long_q, terms, min_keyword_score=0.55, min_keyword_matches=3
    )
    assert q_long_hook.count(" OR ") == 2
    assert p_long_hook[-4] == 6
    assert p_long_hook[-1] == pytest.approx(0.40, abs=1e-6)


def test_format_project_summary_extracts_clean_purpose(monkeypatch):
    cs = _import_continuity_store(monkeypatch)
    long_purpose = "EvolvMem 是个人与团队的长期记忆系统：" + ("采集与归档多渠道会话，" * 20)
    raw = json.dumps(
        {
            "headline": "进化记忆系统（evolvmem） · active",
            "purpose": long_purpose,
            "purpose_source": "manual_override",
        },
        ensure_ascii=False,
    )
    formatted = cs._format_project_summary(raw, max_len=160)
    assert formatted.startswith("EvolvMem 是个人与团队的长期记忆系统：")
    assert len(formatted) <= 160
    assert formatted.endswith("…")
    assert "purpose_source" not in formatted
    assert "{" not in formatted

    headline_only = json.dumps({"headline": "标题摘要", "purpose_source": "auto"}, ensure_ascii=False)
    assert cs._format_project_summary(headline_only, max_len=160) == "标题摘要"
    assert cs._format_project_summary("  普通文本\n多行摘要  ", max_len=160) == "普通文本 多行摘要"
    assert cs._format_project_summary('{"broken": ', max_len=160) == '{"broken":'


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    @contextmanager
    def connection(self, dbname, role_kind="reader", statement_timeout_ms=None):
        yield self._conn


class _FakeConfig:
    def resolve_user_history_db(self, user_id: str) -> str:
        return f"hist_{user_id}"


def test_context_project_recall_filters_stopwords_and_formats_json(monkeypatch):
    cs = _import_continuity_store(monkeypatch)

    project_rows = [
        {
            "project": "evolvmem",
            "display_name": "进化记忆系统",
            "summary": json.dumps(
                {
                    "headline": "进化记忆系统（evolvmem） · active",
                    "purpose": "EvolvMem 是个人与团队的长期记忆系统，用于多端采集、整理与召回。",
                    "purpose_source": "secret_json_key_should_not_match",
                },
                ensure_ascii=False,
            ),
        },
        {
            "project": "empty_proj",
            "display_name": "空摘要项目",
            "summary": "",
        },
    ]

    class _Conn:
        row_factory = None

        def execute(self, sql, params=None):
            if "FROM em_history.projects" in sql:
                return types.SimpleNamespace(fetchall=lambda: list(project_rows))
            if "FROM em_runtime.context_project_aliases" in sql:
                return types.SimpleNamespace(fetchall=lambda: [])
            return types.SimpleNamespace(fetchall=lambda: [])

    store = cs.PgContinuityStore(_FakeConfig(), pool=_FakePool(_Conn()))

    # Generic action stopwords do not spam unrelated projects.
    res_stop = store.context_project_recall("jiangli", {"query": "修复"})
    assert res_stop == {"block": "", "matched_projects": []}

    # Raw JSON keys do not match.
    res_key = store.context_project_recall("jiangli", {"query": "purpose_source"})
    assert res_key == {"block": "", "matched_projects": []}

    # Direct project match produces clean formatted summary without raw JSON.
    res_proj = store.context_project_recall("jiangli", {"query": "evolvmem"})
    assert res_proj["matched_projects"] == ["evolvmem"]
    assert "purpose_source" not in res_proj["block"]
    assert "{" not in res_proj["block"]
    assert "evolvmem: 进化记忆系统 - EvolvMem 是个人与团队的长期记忆系统" in res_proj["block"]

    # 3+ char phrase in purpose matches; 2-char incidental summary substring does not.
    res_purpose = store.context_project_recall("jiangli", {"query": "记忆系统"})
    assert res_purpose["matched_projects"] == ["evolvmem"]
    assert store.context_project_recall("jiangli", {"query": "采集"})["matched_projects"] == []

    # 2-char partial project name still works.
    assert store.context_project_recall("jiangli", {"query": "ev"})["matched_projects"] == ["evolvmem"]

    # Empty summary does not emit trailing " - ".
    res_empty = store.context_project_recall("jiangli", {"query": "empty_proj"})
    assert res_empty["block"] == "empty_proj: 空摘要项目"


def test_context_search_supports_single_and_multi_token_queries(monkeypatch):
    cs = _import_continuity_store(monkeypatch)
    executed: list[tuple[str, tuple]] = []
    fake_rows: list[dict] = []

    class _Conn:
        row_factory = None

        def execute(self, sql, params=None):
            executed.append((sql, tuple(params or ())))
            return types.SimpleNamespace(fetchall=lambda: list(fake_rows))

    store = cs.PgContinuityStore(_FakeConfig(), pool=_FakePool(_Conn()))
    monkeypatch.setattr(store, "_resolve_canonical_project", lambda conn, project="": (project, [project] if project else []))

    # Single-token preserves existing simple ILIKE SQL and score=1.0.
    fake_rows = [{"id": 10, "project": "evolvmem", "content_type": "session_backfill", "snippet": "evolvmem hit"}]
    single = store.context_search("jiangli", {"query": "evolvmem", "project": "evolvmem"})
    assert single["count"] == 1
    assert single["results"][0]["score"] == 1.0
    assert "WITH scored AS" not in executed[-1][0]

    # Multi-token (3 tokens) builds CTE with min_hits=2 and normalized scores.
    fake_rows = [
        {"id": 21, "project": "evolvmem", "content_type": "checkpoint", "snippet": "召回 漏斗 归档 全中", "matched_count": 3},
        {"id": 22, "project": "evolvmem", "content_type": "checkpoint", "snippet": "召回 漏斗 两项", "matched_count": 2},
    ]
    multi = store.context_search("jiangli", {"query": "召回 漏斗 归档", "project": "evolvmem", "top_k": 5})
    sql, params = executed[-1]
    assert "WITH scored AS" in sql
    assert "matched_count >= %s" in sql
    assert "ORDER BY matched_count DESC, updated_at DESC" in sql
    assert params == (
        "%召回%", "%漏斗%", "%归档%",
        "evolvmem", ["evolvmem"],
        "%召回%", "%漏斗%", "%归档%",
        2, 5,
    )
    assert [r["score"] for r in multi["results"]] == [1.0, 0.6667]

    # Escapes LIKE wildcards and sets min_hits=1 for 2 tokens.
    fake_rows = []
    store.context_search("jiangli", {"query": "100% test_case"})
    _, esc_params = executed[-1]
    assert esc_params[:2] == ("%100\\%%", "%test\\_case%")
    assert esc_params[-2] == 1
