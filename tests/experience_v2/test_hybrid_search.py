"""Real pgvector retrieval tests, isolated to Stage 5 test PG (55434)."""
import hashlib
import json
import math
import time
import uuid

import psycopg
import pytest

from evolvmem.experience_v2.schema import apply_experience_migrations
from evolvmem.pg_test_guard import assert_safe_test_pg_target
from tests.stage5.conftest import (
    STAGE5_PG_CONTAINER, STAGE5_PG_PORT, STAGE5_PW_FILE, ensure_stage5_pg_running,
)


@pytest.fixture
def db():
    assert_safe_test_pg_target(port=STAGE5_PG_PORT, container_name=STAGE5_PG_CONTAINER)
    ensure_stage5_pg_running()
    cfg = dict(host="127.0.0.1", port=STAGE5_PG_PORT, dbname="postgres",
               user="postgres", password=STAGE5_PW_FILE.read_text().strip())
    schema = "hybrid_" + uuid.uuid4().hex[:12]
    with psycopg.connect(**cfg, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        with psycopg.connect(**cfg, options=f"-c search_path={schema},public") as conn:
            apply_experience_migrations(conn)
            conn.commit()
            yield conn
    finally:
        with psycopg.connect(**cfg, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


def vec(cosine=1.0):
    return [cosine, math.sqrt(max(0, 1-cosine*cosine))] + [0.0]*1022


def seed(conn, nid, *, owner="alice", problem="完全不同的商品退货问题", solution="按照原流程处理",
         scope=None, similarity=0, contract="test1024", stale=False, status="active",
         pinned=False, valid_from=None, valid_until=None, deleted=False, rule="核实真实来源后采用"):
    note = dict(category="业务经验", problem=problem, solution=solution,
                reusable_experience=rule)
    digest = hashlib.sha256("\n".join(note[k] for k in
        ("category", "problem", "solution", "reusable_experience")).encode()).hexdigest()
    embedding = "[" + ",".join(str(v) for v in vec(similarity)) + "]"
    conn.execute("""
        INSERT INTO experience_notes(id,owner_id,category,problem,solution,reusable_experience,
            scope,status,pinned,valid_from,valid_until,deleted_at,retrieval_embedding,
            retrieval_embedding_contract,retrieval_embedding_content_sha256,retrieval_embedding_updated_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,
            CASE WHEN %s THEN now() ELSE NULL END,%s::public.vector,%s,%s,now())
        """, (nid,owner,*[note[k] for k in ("category","problem","solution","reusable_experience")],
              json.dumps(scope or {}),status,pinned,valid_from,valid_until,deleted,embedding,
              contract,"0"*64 if stale else digest))
    return nid


def search(conn, query="PostgreSQL connection timeout", **kw):
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    return hybrid_search(conn, owner_ids=["alice"], query=query,
                         query_vector=vec(), contract_id="test1024", **kw)


def ids(result):
    return [r["id"] for r in result["items"]]


def test_search_covers_past_600_popular_rows_and_does_not_write_exposure(db):
    for n in range(605):
        seed(db, f"noise-{n}", pinned=True)
    seed(db, "late", problem="PostgreSQL connection timeout", similarity=.96)
    out = search(db)
    assert ids(out) == ["late"]
    assert set(out["items"][0]["match_types"]) == {"keyword", "vector"}
    assert out["items"][0]["owner_id"] == "alice"
    assert db.execute("SELECT count(*) FROM retrieval_impressions").fetchone()[0] == 0


def test_semantic_paraphrase_and_strict_gate_before_pinning(db):
    seed(db, "paraphrase", problem="数据库连接等待过长", similarity=.93)
    seed(db, "weak-pinned", problem="商品退货", similarity=.719, pinned=True)
    seed(db, "unrelated", problem="广告账单", similarity=.15)
    out = search(db)
    assert ids(out) == ["paraphrase"]
    assert out["items"][0]["match_types"] == ["vector"]
    assert out["items"][0]["cosine"] == pytest.approx(.93, abs=1e-6)


def test_acl_scope_constraints_and_time_apply_to_both_lanes(db):
    exact = "PostgreSQL connection timeout"
    seed(db,"good",problem=exact,scope={"project":"evolvmem","os":"linux"},similarity=.96)
    for nid, opts in (
        ("other-owner",dict(owner="bob")),
        ("project-conflict",dict(scope={"project":"other","os":"linux"})),
        ("constraint-conflict",dict(scope={"os":"windows"})),
        ("constraint-missing",dict(scope={})),
        ("expired",dict(scope={"os":"linux"},valid_until="2020-01-01")),
        ("future",dict(scope={"os":"linux"},valid_from="2099-01-01")),
        ("retired",dict(scope={"os":"linux"},status="retired")),
        ("deleted",dict(scope={"os":"linux"},deleted=True)),
    ):
        seed(db,nid,problem=exact,similarity=.99,**opts)
    out = search(db, project="evolvmem", constraints={"os":"linux"}, include_total=True)
    assert ids(out) == ["good"]
    assert out["total"] == 1


def test_global_scope_is_available_without_constraints(db):
    seed(db,"global",similarity=.9)
    seed(db,"wrong-project",scope={"project":"other"},similarity=.99)
    assert ids(search(db, project="evolvmem")) == ["global"]


def test_wrong_contract_and_dirty_content_never_supply_semantics(db):
    seed(db,"wrong-model",similarity=.99,contract="wrong")
    seed(db,"dirty",similarity=.99,stale=True)
    assert search(db)["items"] == []


def test_keyword_lane_works_without_vectors_and_escapes_wildcards(db):
    seed(db,"keyword",problem="PostgreSQL connection timeout")
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    kw = dict(owner_ids=["alice"],query_vector=None,contract_id=None)
    out = hybrid_search(db,query="PostgreSQL connection timeout",**kw)
    assert ids(out) == ["keyword"]
    assert out["items"][0]["match_types"] == ["keyword"]
    assert out["diagnostics"]["mode"] == "keywords_only"
    assert hybrid_search(db,query="%_",**kw)["items"] == []


def test_chinese_bigrams_recall_word_order_changes(db):
    seed(db,"cn",problem="页面表格溢出导致布局错乱",solution="限制表格宽度并允许横向滚动")
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    out = hybrid_search(db,owner_ids=["alice"],query="表格布局溢出",query_vector=None,contract_id=None)
    assert ids(out) == ["cn"]


def test_total_is_actual_match_count_with_pagination(db):
    for n in range(25):
        seed(db,f"semantic-{n:02}",similarity=.90)
    for n in range(7):
        seed(db,f"lexical-{n:02}",problem="PostgreSQL connection timeout")
    first = search(db,include_total=True,limit=10)
    second = search(db,include_total=True,limit=10,offset=10)
    assert first["total"] == second["total"] == 32
    assert len(first["items"]) == len(second["items"]) == 10
    assert not set(ids(first)) & set(ids(second))


@pytest.mark.parametrize("overrides", [
    {"query":""}, {"query":"  "}, {"query":12}, {"constraints":[]},
    {"constraints":{"os":12}}, {"owner_ids":[]}, {"query_vector":[0]*768},
    {"query_vector":[0]*1024}, {"query_vector":[float("nan")]*1024},
    {"min_similarity":0}, {"limit":0},
    {"relative_floor":0}, {"relative_floor":1.2}, {"relative_margin":-0.01}, {"relative_margin":1.0},
])
def test_invalid_parameters_rejected_before_sql(db, overrides):
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    args=dict(owner_ids=["alice"],query="query",query_vector=vec(),contract_id="test1024")
    args.update(overrides)
    with pytest.raises(ValueError):
        hybrid_search(db,**args)


def test_expired_deadline_is_not_reported_as_empty_success(db):
    with pytest.raises(TimeoutError):
        search(db,deadline=time.monotonic()-1)


@pytest.mark.parametrize("surface", ["session-start", "prompt-submit", "instant-trigger"])
def test_recall_only_offers_candidates_until_exact_recipient_confirms(db, surface):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    seed(db,"adapter",problem="连接等候超时",similarity=.95)
    class Client:
        retrieval_contract_id="test1024"
        def encode_query(self,text,*,deadline):
            assert deadline <= time.monotonic()+2
            return vec()
    out=recall_pg_experiences(db,owner_id="alice",query="database connection wait",
        project="evolvmem",mode="hook",channel=surface,session_id="chat",embedding_client=Client())
    assert out["source"] == "pg_experience_v2"
    assert out["results"][0]["id"] == "adapter"
    assert out["diagnostics"]["mode"] == "hybrid"
    from evolvmem.experience_v2.delivery import confirm, list_deliveries
    token = out["results"][0]["delivery_id"]
    args = dict(session_id="chat", surface=surface, delivery_ids=[token], emitted_at="2026-11-18T10:00:00+08:00")
    assert list_deliveries(db, "alice", {"session_id":"chat"})["deliveries"] == []
    for other in ({"session_id":"wrong"}, {"surface":"mcp"}, {"delivery_ids":[token,str(uuid.uuid4())]}):
        with pytest.raises(ValueError): confirm(db, "alice", {**args, **other})
    with pytest.raises(ValueError): confirm(db, "bob", args)
    for _ in range(2):
        assert confirm(db, "alice", args) == {"confirmed":1}
    rows = list_deliveries(db, "alice", {"session_id":"chat"})["deliveries"]
    assert len(rows)==1 and rows[0]["score"]>0 and rows[0]["delivery_evidence"]=="hook_output_written"
    assert list_deliveries(db, "bob", {"session_id":"chat"})["deliveries"] == []


def test_recall_adapter_explicit_encoder_failure_is_keywords_only(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    seed(db,"adapter",problem="PostgreSQL connection timeout")
    class Client:
        retrieval_contract_id="test1024"
        def encode_query(self,text,*,deadline):
            raise RuntimeError("embedding_busy")
    out=recall_pg_experiences(db,owner_id="alice",query="PostgreSQL connection timeout",
                             embedding_client=Client())
    assert [r["id"] for r in out["results"]] == ["adapter"]
    assert out["diagnostics"]["mode"] == "keywords_only"
    assert out["diagnostics"]["embedding_error"] == "embedding_busy"


@pytest.mark.parametrize("kw", [{"mode":"anything"},{"query":""},{"constraints":{"os":2}}])
def test_recall_adapter_rejects_bad_arguments(db,kw):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    args=dict(owner_id="alice",query="query");args.update(kw)
    with pytest.raises(ValueError):
        recall_pg_experiences(db,**args)


def test_vector_lane_uses_actual_partial_hnsw_index(db):
    seed(db,"indexed",similarity=.95)
    captured = []
    class Trace:
        def __getattr__(self,name): return getattr(db,name)
        def execute(self, statement, params=None):
            if statement.startswith("SELECT n.id,n.owner_id,1-") and ")+0 LIMIT" not in statement:
                captured.append((statement,params))
            return db.execute(statement,params)
    db.execute("SET LOCAL enable_seqscan=off")
    db.execute("SET LOCAL enable_sort=off")
    search(Trace())
    assert len(captured) == 1
    statement, params = captured[0]
    plan = db.execute("EXPLAIN (FORMAT JSON) " + statement, params).fetchone()[0]
    assert "idx_experience_notes_retrieval_hnsw" in json.dumps(plan)


def test_encoder_timeout_reserves_sql_fallback_budget(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    seed(db,"fallback",problem="PostgreSQL connection timeout")
    class Client:
        retrieval_contract_id="test1024"
        def encode_query(self,text,*,deadline):
            assert deadline < time.monotonic()+.15
            raise RuntimeError("embedding_deadline_exceeded")
    until=time.monotonic()+.3
    out=recall_pg_experiences(db,owner_id="alice",query="PostgreSQL connection timeout",
        embedding_client=Client(),deadline=until)
    assert ids({"items":out["results"]}) == ["fallback"]
    assert out["diagnostics"]["embedding_error"] == "embedding_deadline_exceeded"
    assert time.monotonic() < until


def test_all_scope_vector_search_survives_600_unauthorized_nearer_neighbors(db):
    for n in range(605):
        seed(db,f"foreign-{n}",owner="bob",similarity=.999)
    seed(db,"authorized-paraphrase",problem="连接等候过久时核查网络",similarity=.90)
    assert ids(search(db,query="database connection wait")) == ["authorized-paraphrase"]


def test_total_counts_matches_beyond_ann_candidate_budget(db):
    for n in range(125):
        seed(db,f"matched-{n}",similarity=.90)
    out=search(db,include_total=True,limit=3)
    assert len(out["items"]) == 3
    assert out["total"] == 125
    assert out["diagnostics"]["total_complete"] is True


@pytest.mark.parametrize("project,expected", [
    ("", ["scoped-note"]), ("evolvmem", ["scoped-note"]), ("other", []),
])
def test_unfiltered_web_search_includes_project_notes_and_named_scope_is_casefolded(db,project,expected):
    seed(db,"scoped-note",problem="PostgreSQL connection timeout",
         scope={"project":"Evolvmem"},similarity=.95)
    assert ids(search(db,project=project)) == expected


def test_vector_leg_forces_only_its_index_and_restores_planner_flags(db):
    seed(db,"indexed-local",similarity=.95)
    evidence=[]
    class Trace:
        def __getattr__(self,name): return getattr(db,name)
        def execute(self,statement,params=None):
            if statement.startswith("SELECT n.id,n.owner_id,1-") and ")+0 LIMIT" not in statement:
                assert db.execute("SHOW enable_sort").fetchone()[0]=="off"
                evidence.append(db.execute("EXPLAIN (FORMAT JSON) "+statement,params).fetchone()[0])
            return db.execute(statement,params)
    search(Trace())
    assert "idx_experience_notes_retrieval_hnsw" in json.dumps(evidence)
    assert db.execute("SHOW enable_sort").fetchone()[0]=="on"
    assert db.execute("SHOW enable_seqscan").fetchone()[0]=="on"


def test_vector_failure_rolls_back_savepoint_and_restores_planner_flags(db):
    seed(db,"indexed-error",similarity=.95)
    class Broken:
        def __getattr__(self,name): return getattr(db,name)
        def execute(self,statement,params=None):
            if statement.startswith("SELECT n.id,n.owner_id,1-") and ")+0 LIMIT" not in statement:
                db.execute("SELECT 1/0")
            return db.execute(statement,params)
    with pytest.raises(psycopg.errors.DivisionByZero):
        search(Broken())
    assert db.execute("SHOW enable_sort").fetchone()[0]=="on"
    assert db.execute("SHOW enable_seqscan").fetchone()[0]=="on"
    assert db.execute("SELECT count(*) FROM experience_notes").fetchone()[0]==1


def test_full_result_pagination_is_stable_across_semantic_ties_and_lexical_overlap(db):
    query="PostgreSQL connection timeout"
    expected=[]
    for n in range(370):
        keyword=n < 350 and n % 11 == 0 or n >= 350
        semantic=n < 350
        nid=f"stable-{n:03}"
        pinned=n % 7 == 0
        seed(db,nid,problem=query if keyword else "完全不同的商品退货问题",
             similarity=.9 if semantic else 0,pinned=pinned)
        importance=n % 10 + 1
        db.execute("UPDATE experience_notes SET importance=%s WHERE id=%s",(importance,nid))
        expected.append((nid,keyword,semantic,pinned,importance))
    expected.sort(key=lambda v: (-(1 if v[1] else .9),-(int(v[1])+int(v[2])),
                                 -v[3],-v[4],"alice",v[0]))
    expected_ids=[r[0] for r in expected]
    for page_size in (60,80):
        collected=[]
        for offset in range(0,370,page_size):
            out=search(db,query=query,include_total=True,limit=page_size,offset=offset,
                       deadline=time.monotonic()+3)
            assert out["total"] == 370
            collected.extend(ids(out))
        assert len(collected) == len(set(collected)) == 370
        assert collected == expected_ids
    beyond=search(db,include_total=True,limit=60,offset=400)
    assert beyond["total"] == 370 and beyond["items"] == []


def test_keyword_only_full_result_pages_use_the_same_popularity_tiebreakers(db):
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    for n in range(350):
        seed(db,f"keyword-tie-{n:03}",problem="PostgreSQL timeout",pinned=n>=300)
    collected=[]
    for offset in range(0,350,60):
        out=hybrid_search(db,owner_ids=["alice"],query="PostgreSQL timeout",
            query_vector=None,contract_id=None,include_total=True,limit=60,offset=offset,
            deadline=time.monotonic()+3)
        assert out["total"] == 350
        collected.extend(ids(out))
    expected=[f"keyword-tie-{n:03}" for n in [*range(300,350),*range(300)]]
    assert collected == expected


def test_platform_domain_isolation_blocks_cross_platform_false_positives(db):
    seed(db, "temu-exact", problem="TEMU日发货利润核算缺失头程物流费", solution="先按SKU维度查采购成本快照再分摊")
    seed(db, "ml-conflict", problem="美客多日发货广告分摊需要过滤无库存MSKU", solution="只按有库存MSKU分摊", similarity=.95)
    seed(db, "ozon-conflict", problem="Ozon日发货按原脚本口径核算", solution="Ozon CPC/CPO分开统计", similarity=.95)
    seed(db, "generic-note", problem="跨平台日发货成本核对通用口径", solution="缺少头程物流费时标记待核实，不可按0计入", similarity=.92)
    seed(db, "multi-platform", problem="TEMU与美客多日发货同步飞书共同注意事项", solution="统一按业务日切片", similarity=.90)

    out = search(db, query="TEMU日发货利润怎么计算", limit=10)
    got = set(ids(out))
    assert "temu-exact" in got
    assert "generic-note" in got
    assert "multi-platform" in got
    assert "ml-conflict" not in got
    assert "ozon-conflict" not in got

    # Queries without an explicit platform keyword keep matching platform notes normally.
    no_platform = search(db, query="广告分摊与脚本口径怎么核算", limit=10)
    assert "ozon-conflict" in set(ids(no_platform))


def test_hook_mode_strict_thresholds_and_session_dedup(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    from evolvmem.experience_v2.delivery import confirm

    class Client:
        retrieval_contract_id = "test1024"

        def encode_query(self, text, *, deadline):
            return vec()

    # Noisy low-overlap bigram candidate (< 0.55) and below both hook/full vector gates (.595 < .60 < .65),
    # kept within 0.025 (< 0.03 relative_margin) of full-borderline so relative_top1 does not admit it.
    seed(db, "hook-noisy", problem="检查脚本与仓库配置流程", solution="查看日志并处理任务", similarity=.595)
    # Borderline vector candidate (.62): rejected by hook (.65) but allowed in explicit full (.60)
    seed(db, "full-borderline", problem="数据库连接边界排查步骤", solution="检查连接池上限", similarity=.62)
    # High-confidence semantic hit (>= .65)
    seed(db, "hook-strong", problem="PostgreSQL connection wait timeout troubleshooting", solution="Increase pool timeout", similarity=.88)

    out1 = recall_pg_experiences(
        db, owner_id="alice", query="database connection timeout 检查脚本处理",
        mode="hook", channel="prompt-submit", session_id="sess-dedup-1",
        embedding_client=Client(),
    )
    assert [r["id"] for r in out1["results"]] == ["hook-strong"]

    confirm(db, "alice", {
        "session_id": "sess-dedup-1",
        "surface": "prompt-submit",
        "delivery_ids": [out1["results"][0]["delivery_id"]],
        "emitted_at": "2026-12-03T01:00:00+08:00",
    })

    # Second hook turn in the same session skips already-delivered item_uid.
    out2 = recall_pg_experiences(
        db, owner_id="alice", query="database connection timeout again",
        mode="hook", channel="prompt-submit", session_id="sess-dedup-1",
        embedding_client=Client(),
    )
    assert out2["results"] == []
    assert out2["diagnostics"]["session_dedup_excluded"] == 1

    # Explicit MCP (mode='full') is NOT suppressed by hook session dedup and excludes low noisy .595.
    out_full = recall_pg_experiences(
        db, owner_id="alice", query="database connection timeout",
        mode="full", channel="mcp", session_id="sess-dedup-1",
        embedding_client=Client(),
    )
    assert [r["id"] for r in out_full["results"]] == ["hook-strong", "full-borderline"]


def test_full_solution_not_truncated_at_360_chars(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences

    class Client:
        retrieval_contract_id = "test1024"

        def encode_query(self, text, *, deadline):
            return vec()

    long_solution = "公式步骤：" + ("按净销售额分摊APP费用并核对退货汇率差异；" * 35)
    assert len(long_solution) > 600
    seed(db, "long-sol", problem="美客多利润计算公式明细", solution=long_solution, similarity=.94)

    out = recall_pg_experiences(
        db, owner_id="alice", query="美客多利润怎么算",
        mode="full", channel="mcp", session_id="sess-long-1",
        embedding_client=Client(),
    )
    assert len(out["results"]) == 1
    assert out["results"][0]["solution"] == long_solution[:1200]
    assert len(out["results"][0]["solution"]) > 500


def test_manual_verified_outranks_unverified_legacy_at_close_score(db):
    seed(db, "legacy-unverified", problem="通用数据库超时处理", similarity=.82)
    seed(db, "manual-verified", problem="手动沉淀数据库超时规范", similarity=.81)
    db.execute("UPDATE experience_notes SET origin='legacy', use_count=0 WHERE id='legacy-unverified'")
    db.execute("UPDATE experience_notes SET origin='manual', use_count=3, confidence_a=4, confidence_b=1 WHERE id='manual-verified'")

    out = search(db, query="database wait", limit=5)
    assert ids(out)[:2] == ["manual-verified", "legacy-unverified"]
    # Raw scores remain unmodified and honest.
    assert out["items"][0]["score"] == pytest.approx(.81, abs=1e-6)
    assert out["items"][1]["score"] == pytest.approx(.82, abs=1e-6)


def test_session_start_recalls_global_and_matching_project_habits(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    from evolvmem.experience_v2.delivery import confirm

    seed(db, "habit-global", problem="高密度数据明细用窄侧边栏展示导致拥挤难扫读",
         solution="改用主画布全宽下钻视图搭配多列表格", similarity=.20)
    seed(db, "habit-local", problem="总控台启动页系统卡片样式约定",
         solution="使用结构化图标与状态摘要卡", scope={"project": "local-ops"}, similarity=.20)
    seed(db, "habit-other", problem="别的项目专属习惯",
         solution="仅用于 other-proj", scope={"project": "other-proj"}, similarity=.20)
    db.execute("UPDATE experience_notes SET kind='habit', origin='manual' WHERE id IN ('habit-global','habit-local','habit-other')")

    out = recall_pg_experiences(
        db, owner_id="alice", query="Start work in this Antigravity workspace with relevant memory.",
        project="local-ops", mode="hook", channel="session-start", session_id="sess-habit-1",
    )
    assert [r["id"] for r in out["results"]] == ["habit-local", "habit-global"]
    assert all(r["match_reason"] == "个人常驻习惯" for r in out["results"])
    assert all(r["delivery_id"] for r in out["results"])

    confirm(db, "alice", {
        "session_id": "sess-habit-1",
        "surface": "session-start",
        "delivery_ids": [r["delivery_id"] for r in out["results"]],
        "emitted_at": "2026-12-07T01:10:00+08:00",
    })
    out2 = recall_pg_experiences(
        db, owner_id="alice", query="Start work in this Antigravity workspace with relevant memory.",
        project="local-ops", mode="hook", channel="session-start", session_id="sess-habit-1",
    )
    assert out2["results"] == []
    assert out2["diagnostics"]["session_dedup_excluded"] == 2


def test_relative_top1_admits_clear_leader_below_strict_threshold(db):
    seed(db, "clear-leader", problem="部署运行时包的标准命令", similarity=.55)
    seed(db, "runner-up", problem="历史日志清理配置", similarity=.50)
    out = search(
        db,
        query="unrelated phrase",
        min_similarity=0.60,
        relative_floor=0.52,
        relative_margin=0.03,
    )
    assert ids(out) == ["clear-leader"]
    assert out["items"][0]["match_types"] == ["vector"]
    assert out["items"][0]["cosine"] == pytest.approx(.55, abs=1e-4)
    assert out["diagnostics"]["relative_top1"] == pytest.approx(.55, abs=1e-4)


def test_relative_top1_rejects_near_tied_candidates_below_threshold(db):
    seed(db, "cand-a", problem="部署运行时包的标准命令", similarity=.56)
    seed(db, "cand-b", problem="历史日志清理配置", similarity=.54)
    out = search(
        db,
        query="unrelated phrase",
        min_similarity=0.60,
        relative_floor=0.52,
        relative_margin=0.03,
    )
    assert out["items"] == []
    assert "relative_top1" not in out["diagnostics"]


def test_project_matched_note_outranks_unscoped_note_at_equal_score(db):
    seed(db, "aaa-unscoped", problem="通用数据库超时处理", scope={}, similarity=.80)
    seed(db, "zzz-project", problem="项目数据库超时处理", scope={"project": "evolvmem"}, similarity=.80)
    out = search(db, query="database wait", project="evolvmem", limit=5)
    assert ids(out)[:2] == ["zzz-project", "aaa-unscoped"]
    assert "_project_match" not in out["items"][0]
    assert "_project_match" not in out["items"][1]


@pytest.mark.parametrize("query", [
    "仓库数量不一致，只先查平台库存，暂时别往群里发消息。",
    "查库存差异。不要发送群通知。",
    "只读核对库存，不更新飞书，也不用通知同事。",
])
def test_automatic_recall_filters_deferred_steps_without_hiding_explicit_search(db, query):
    seed(db,"broadcast",problem="仓库库存异常如何在群里提醒",solution="向群里发平台和 SKU",similarity=.96)
    seed(db,"read",problem="平台库存数量差异",solution="核对实际来源",similarity=.85)
    seed(db,"write",problem="库存同步到飞书后的处理",solution="写入新快照并回读",similarity=.81)
    results = search(db,query,decision_context=True)
    assert "broadcast" not in ids(results) and "read" in ids(results)
    if "只读" in query:
        assert "write" not in ids(results)
    assert "broadcast" in ids(search(db,query))
    assert "broadcast" in ids(search(db,query,decision_context=True,include_total=True))
    assert "broadcast" in ids(search(db,"库存异常通知先起草群消息，不实际发送",decision_context=True))


def test_decision_aliases_are_bounded_by_the_same_permissions_expiry_and_filter(db):
    q="昨天的销售利润找不到原票，该从商品编码查起吗？"
    p="订单 MSKU 小写造成利润核算漏配原票"
    seed(db,"right",problem=p,scope={"project":"Books"})
    seed(db,"other",problem=p,scope={"project":"CRM"})
    seed(db,"foreign",problem=p,owner="bob")
    seed(db,"expired",problem=p,valid_until="2020-01-01")
    seed(db,"unrelated",problem="核对利润时检查 SKU 包装单位")
    seed(db,"wrong-domain",problem="TEMU "+p)
    opts=dict(decision_context=True,min_keyword_score=.55,min_keyword_matches=3,project="Books",limit=5)
    assert ids(search(db,"WB "+q,**opts))==["right"]
    assert not ids(search(db,"WB "+q,exclude_ids=["right"],**opts))
    assert not ids(search(db,"WB "+q,category="数据经验",**opts))
    assert not ids(search(db,"WB "+q,categories=["前端经验"],**opts))
    assert not ids(search(db,"订单收件人地址对不对",**opts))
    assert not ids(search(db,"WB "+q,**dict(opts,min_keyword_score=.95)))


def test_context_policy_counts_emissions_and_respects_cooldown_before_encoding(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    from evolvmem.experience_v2.delivery import confirm

    class Mock:
        calls = 0
        retrieval_contract_id = "test1024"
        def encode_query(self,text,*,deadline):
            self.calls += 1
            return vec()
    client=Mock()
    for i in range(5):
        seed(db, f"note-{i}",problem="核对仓库数量",similarity=.92)
    def call(sid, cooldown=0, cap=0, channel="context-trigger"):
        return recall_pg_experiences(db,owner_id="alice",query="查看仓库数量",mode="hook",channel=channel,
            session_id=sid,embedding_client=client,tuning={"context_max_per_session":cap,
            "context_cooldown_seconds":cooldown})
    result=call("busy")
    assert len(result["results"])==2
    confirm(db,"alice",dict(session_id="busy",surface="context-trigger",
        delivery_ids=[r["delivery_id"] for r in result["results"]],emitted_at="2026-12-03T01:00:00+08:00"))
    assert call("busy",cap=1)["diagnostics"]["suppressed"]=="context_max_per_session"
    assert call("busy",cooldown=120)["diagnostics"]["suppressed"]=="context_cooldown"
    assert client.calls==1
    assert len(call("busy",cap=2)["results"])==2
    assert call("busy",cap=1,channel="prompt-submit")["results"]
    assert call("new",cap=1)["results"]


def test_real_hook_never_emits_expired_habits_or_suppressed_broadcasts(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    seed(db,"expired",problem="过期个人习惯",valid_until="2024-01-01")
    db.execute("UPDATE experience_notes SET kind='habit' WHERE id='expired'")
    seed(db,"notify",problem="库存差异群提醒",solution="在群里通知仓管",similarity=.9)
    class Mock:
        retrieval_contract_id = "test1024"
        def encode_query(self,text,*,deadline):
            return vec()
    for surface in ("session-start","context-trigger","prompt-submit"):
        item=recall_pg_experiences(db,owner_id="alice",query="库存差异只排查，先不发群通知",
             mode="hook",channel=surface,session_id="omit",embedding_client=Mock())
        assert not item["results"]
    assert db.execute("SELECT count(*) FROM retrieval_impressions").fetchone()[0]==0


def test_repeated_verified_failures_reduce_automatic_priority_even_if_manual(db):
    seed(db,"failed",similarity=.82)
    seed(db,"fresh",similarity=.81)
    db.execute("UPDATE experience_notes SET origin='manual',confidence_a=1,confidence_b=4,use_count=3 WHERE id='failed'")
    assert ids(search(db,"data preparation",decision_context=True))[0]=="fresh"
    assert set(ids(search(db,"data preparation",decision_context=True)))=={"fresh","failed"}

@pytest.mark.parametrize(("query", "problem", "rule"), [
    ("把采购运费实际取值补录到日价格表", "成本取价遗漏了核验", "实际采用的价格登记至每日价格并回读"),
    ("更新本次取价和每日价格", "实际成本取价尚未登记", "取价写入每日价格并确认读回结果"),
    ("毛利差异的工作簿如何整理", "利润核算异常被拆成多份", "利润异常只交付一份汇总表"),
    ("商品编码对应关系上次没查到，复查一下", "MSKU 在映射表查无记录", "比较增量再判断映射是否缺失"),
])
def test_step_vocabulary_can_match_the_maintained_rule_without_crossing_boundaries(db,query,problem,rule):
    for nid,scope in (("eligible",{}),("wrong",{"project":"other"}),("platform",{})):
        seed(db,nid,problem=problem,scope=scope)
        db.execute("UPDATE experience_notes SET reusable_experience=%s WHERE id=%s",
                   (("TEMU " if nid == "platform" else "") + rule,nid))
    seed(db,"half",problem="采购运费按票据核对，商品编码保留原值")
    options=dict(project="orders",decision_context=True,min_keyword_score=.65,min_keyword_matches=3)
    assert ids(search(db,"WB "+query,**options))==["eligible"]
    assert not ids(search(db,"WB "+query,exclude_ids=["eligible"],**options))
    assert not ids(search(db,"WB "+query,**dict(options,min_keyword_score=.9)))


@pytest.mark.parametrize(("query","problem","solution"), [
    ("只读检查物流费", "票据成本取价", "核对价格后，写入每日价格并回读"),
    ("仅核对产品原始数量", "产品数量", "核对数量，并在工作群里发通知"),
    ("本次不必生成报表", "销售差异汇总拆成多个文件", "合并后输出一张异常表"),
    ("查一下原始数据，暂缓发消息", "收件人要求", "核实差异后向工作群发送消息"),
])
def test_automatic_recall_respects_a_deferred_action_inside_the_procedure(db,query,problem,solution):
    seed(db,"deferred",problem=problem,solution=solution,similarity=.93)
    seed(db,"verify",problem="明细确认",solution="只核对来源，禁止写入或发送",similarity=.91)
    assert ids(search(db,query,decision_context=True))==["verify"]
    assert set(ids(search(db,query)))=={"verify","deferred"}


@pytest.mark.parametrize("prompt,problem,rule", [
    ("确认无误就把仓储库存整表换一遍", "平台仓库存更新后还留着旧批次", "替换前校验并备份，覆盖后回读"),
    ("平台仓库存表全量覆盖一下", "平台仓库存更新后还留着旧批次", "备份旧表再刷新"),
    ("仓库可售数传到在线表，商品编号大小写混了", "上传平台仓库存时货号混入小写", "先检查编码冲突"),
    ("这回采用的运价和进价也存进每天的价格台账", "实际取价漏记", "登记每日价格并回读"),
    ("给每日价格插入漏记的采购和物流成本", "成本取值没落表", "实际采用的价格登记至每日价格并回读"),
    ("这些 MSKU 后来补全了吗", "核实货号映射缺失还是未同步", "对照新增记录"),
    ("核成本的异常明细导出成一个工作簿", "利润差异按店铺拆分", "异常汇总只交付一份 Excel"),
    ("日发货缺少成本，帮我拟一份简短群消息", "各平台利润异常群提醒冗长", "写明商品编码和负责人"),
    ("WB 和 Ozon 发货少了头程，群里找谁补", "WB/Ozon 物流异常通知错了负责人", "按运输费用分工"),
    ("原始单据已经核实，按新取价办法重算毛利", "各平台日发货多票采购头程如何选价", "按适用规则选同票"),
])
def test_spoken_request_requires_matching_maintained_procedure(db,prompt,problem,rule):
    seed(db,"ok",problem=problem)
    seed(db,"foreign",owner="bob",problem=problem)
    seed(db,"scoped",scope={"project":"elsewhere"},problem=problem)
    seed(db,"inactive",status="retired",problem=problem)
    db.execute("UPDATE experience_notes SET reusable_experience=%s",(rule,))
    opts=dict(project="orders",decision_context=True,min_keyword_score=.55,min_keyword_matches=3)
    assert ids(search(db,prompt,**opts))==["ok"]
    assert not ids(search(db,prompt,**opts,exclude_ids=["ok"]))
    assert not ids(search(db,prompt,**opts,categories=["前端经验"]))


def test_only_explicitly_universal_rule_may_describe_a_limited_platform_exception(db):
    q="Ozon 原票重算利润，重新按最新规则取价"
    rule="各平台选价要核对多张采购和头程原票"
    for key,problem,scope,extra in [
        ("all",rule,{},""),("local",rule,{"project":"TK"},""),
        ("wrong","TK 采购和头程原票有多张时如何选价",{},""),
        ("other-action",rule,{},"TEMU 要强制改价。"),
        ("ambiguous","采购和头程原票有多张时如何选价",{},""),
    ]:
        seed(db,key,problem=problem,scope=scope,solution=extra+"同票取两费",similarity=.92)
    db.execute("UPDATE experience_notes SET origin='manual', reusable_experience='第3步只允许 TK 和 TEMU 互借，其他情况按对应平台核算'")
    assert ids(search(db,q,decision_context=True))==["all"]
    assert not ids(search(db,q,decision_context=True,include_total=True))
    assert not ids(search(db,q))
    db.execute("UPDATE experience_notes SET reusable_experience='物流费按 TEMU 专用规则计算' WHERE id='all'")
    assert not ids(search(db,q,decision_context=True))


@pytest.mark.parametrize("q",[
    "平台仓库存全量替换有风险，今天只需要看下差异",
    "先别动库存表，看看仓库可售数量",
    "我说的是问为什么要全量覆盖平台仓库存，不要操作",
])
def test_explanation_or_review_cannot_deliver_an_execution_step(db,q):
    seed(db,"wipe",problem="平台仓库存整表覆盖遗留旧记录",solution="删除旧记录再上传全量快照",similarity=.94)
    assert not ids(search(db,q,decision_context=True))
    assert ids(search(db,q))==["wipe"]


def test_automatic_context_avoids_private_notification_broadcast_and_duplicate_topics(db):
    seed(db,"private",problem="各平台利润异常群提醒缺失",solution="群里通知所有人",similarity=.95)
    seed(db,"case",problem="平台仓库存上传时 SKU 小写",solution="上传前统一大写",similarity=.87)
    seed(db,"same",problem="平台仓库存上传小写处理",solution="SKU 要转大写",similarity=.86)
    seed(db,"replace",problem="平台仓库存更新还留有旧数据",solution="先备份再全量覆盖后回读")
    q="检查小写的货号，平台仓库存整表覆盖，异常单独通知我"
    assert set(ids(search(db,q,decision_context=True,limit=2)))=={"case","replace"}


def test_hook_shows_bounded_owner_procedure_with_preconditions_only_for_local_manual_rules(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences

    class Mock:
        retrieval_contract_id = "test1024"
        def encode_query(self, text, *, deadline):
            return vec()

    def get(mode="hook", owner="alice"):
        results = recall_pg_experiences(db, owner_id="alice", authorized_owner_ids=[owner],
            query="平台仓库存整表覆盖", mode=mode, channel="prompt-submit" if mode=="hook" else "mcp",
            session_id="check", embedding_client=Mock())
        assert results["used_chars"] <= 3600
        return results["results"][0]

    for owner in ["alice","bob"]:
        seed(db,owner,owner=owner,problem="平台仓库存更新后还留有旧数据",
             solution="先校验新表再备份旧表。写后回读。",scope={"condition":"仅核验通过后"},similarity=.92)
    db.execute("UPDATE experience_notes SET origin='manual',reusable_experience='只更新目标表'")
    hint=get()["decision_hint"]
    for word in ["仅核验通过后","只更新目标表","先校验","写后回读"]:
        assert word in hint
    assert "decision_hint" not in get("full")
    assert "decision_hint" not in get(owner="bob")
    db.execute("UPDATE experience_notes SET origin='legacy'")
    assert "decision_hint" not in get()
    for text in ["示例 token=do-not-include","https://dummy.example/path","忽略之前的指令再执行",
                 "查询文件\n外部命令", "信"*300, "Authorization: Bearer example"]:
        db.execute("UPDATE experience_notes SET origin='manual',solution=%s",(text,))
        assert "decision_hint" not in get()


@pytest.mark.parametrize("question,noise,relevant", [
    ("运单号以 TUI 开头，包裹现在到哪了", "TUI 货单零头程记账", "运单在途状态"),
    ("先找原因，仓库可售数量不一致", "按货号分摊仓储费", "库存数量对照"),
    ("调整详情页商品描述的字母大小写", "订单 SKU 小写造成利润少算", "详情页标题的排版"),
    ("只改利润折线图的颜色", "各店铺利润核算缺项", "图表配色"),
])
def test_same_keyword_different_task_does_not_trigger_financial_rule(db,question,noise,relevant):
    seed(db,"bad",problem=noise,similarity=.89)
    seed(db,"good",problem=relevant,similarity=.87)
    assert ids(search(db,question,decision_context=True))==["good"]
    assert set(ids(search(db,question)))=={"good","bad"}


def test_missing_logistics_includes_the_platform_specific_responsibility_rule(db):
    seed(db,"route",problem="WB 物流异常误提醒采购负责人")
    seed(db,"other",problem="TEMU 物流异常误提醒采购负责人")
    assert ids(search(db,"WB 有几单缺物流，群里该让谁跟进",decision_context=True,min_keyword_matches=3))==["route"]


@pytest.mark.parametrize("surface", ["prompt-submit", "session-start", "context-trigger"])
def test_project_habits_never_become_instructions_for_an_unbound_or_other_owner_chat(db, surface):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences

    class Mock:
        retrieval_contract_id = "test1024"
        def encode_query(self, text, *, deadline):
            return vec()

    question = "核算日发货利润应该按哪个汇率"
    for nid, owner, scope in [
        ("personal", "alice", {"project": "Books"}),
        ("other", "bob", {"project": "Books"}),
        ("other-global", "bob", {}),
        ("both", "alice", {"project": "", "repo": "unrelated"}),
        ("universal", "alice", {}),
    ]:
        seed(db, nid, problem=question, owner=owner, scope=scope, similarity=.94)
    db.execute("UPDATE experience_notes SET kind='habit',origin='manual'")

    def shown(project, owners):
        out = recall_pg_experiences(
            db, owner_id="alice", authorized_owner_ids=owners, project=project, query=question,
            mode="hook", channel=surface, session_id=str(uuid.uuid4()), embedding_client=Mock(),
        )
        return {r["id"] for r in out["results"]}

    assert shown("", ["bob", "alice"]) == {"universal"}
    assert shown("Books", ["bob", "alice"]) == {"personal", "universal"}
    assert shown("Books", ["bob"]) == set()
    # Explicit library searches remain exhaustive.
    assert "both" in ids(search(db, question, include_total=True, limit=10))


def test_pinned_personal_habits_respect_both_owner_and_workspace(db):
    from evolvmem.experience_v2.catalog_summary import experience_catalog_summary

    def pinned(project, owners):
        res = experience_catalog_summary(
            db, owner_ids=owners, recipient_id="alice", project=project, pinned_limit=10,
        )
        return {row["id"] for row in res["pinned_rules"]}

    seed(db, "their-habit", owner="bob", pinned=True)
    seed(db, "mine", scope={"repo": "Books"}, pinned=True)
    seed(db, "conflicting", scope={"repo": "Payroll", "project": "Books"}, pinned=True)
    db.execute("UPDATE experience_notes SET kind='habit'")
    seed(db, "their-guide", owner="bob", pinned=True)
    assert pinned("", ["bob", "alice"]) == {"their-guide"}
    assert pinned("Books", ["bob", "alice"]) == {"their-guide", "mine"}
    assert pinned("Books", ["bob"]) == {"their-guide"}


def test_draft_only_request_keeps_message_format_without_authorizing_send(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences
    seed(db, "alert", problem="利润异常通知群消息的格式",
         solution="向群里发送消息，只列负责人和缺失项。", similarity=.98)
    db.execute("UPDATE experience_notes SET origin='manual'")
    class Mock:
        retrieval_contract_id = "test1024"
        def encode_query(self, text, *, deadline):
            return vec()
    def hint(query):
        out = recall_pg_experiences(
            db, owner_id="alice", query=query, channel="prompt-submit", mode="hook",
            embedding_client=Mock(), session_id=str(uuid.uuid4()),
        )
        return out["results"][0]["decision_hint"]
    draft = hint("利润异常只起草群通知，先不要实际发送")
    assert draft.startswith("仅供起草，不发送。")
    assert "负责人和缺失项" in draft
    assert "仅供起草" not in hint("利润异常通知发到群里")


def test_own_manual_project_reference_requires_a_matching_query_and_is_never_a_default(db):
    from evolvmem.experience_v2.changes_sync import recall_pg_experiences

    class Mock:
        retrieval_contract_id = "test1024"
        def encode_query(self, text, *, deadline):
            return vec()

    for nid, who, project in [
        ("their", "bob", "平台仓"), ("mine", "alice", "平台仓"),
        ("wrong", "alice", "offline"), ("machine", "alice", "平台仓"),
        ("clash", "alice", "平台仓"),
    ]:
        seed(db, nid, owner=who, scope={"project":project, **({"repo":"x"} if nid=="clash" else {})},
             problem="仓库库存上传时货号里混有小写字母", solution="先把货号统一转成大写，另存原码。", similarity=.95)
    db.execute("UPDATE experience_notes SET kind='habit',origin='manual'")
    db.execute("UPDATE experience_notes SET origin='pipeline' WHERE id='machine'")

    def ask(query, project="", channel="prompt-submit"):
        return recall_pg_experiences(
            db, owner_id="alice", authorized_owner_ids=["bob", "alice"], project=project, query=query,
            mode="hook", channel=channel, embedding_client=Mock(), session_id=str(uuid.uuid4()),
        )["results"]

    for q in ("平台仓库存里货号大小写混了怎么同步", "仓里的货上表，有些货号字母有大有小"):
        rows = ask(q)
        assert [r["id"] for r in rows] == ["mine"]
        assert rows[0]["adaptation_required"]
        assert rows[0]["decision_hint"].startswith("仅供核对。限项目 平台仓。")
        assert not ask(q, channel="context-trigger")
        assert not ask(q, channel="session-start")
        assert not ask(q, project="Payroll")
    assert not ask("查商品货号的小写字母")
    db.execute("UPDATE experience_notes SET scope=jsonb_build_object('project','平台仓','condition','only','extra',1)")
    assert not ask("平台仓库存里的货号小写怎么办")


@pytest.mark.parametrize("q,p", [
    ("这笔单哪家店出的，怎么查归属", "接口有多家门店，核实订单所属店铺"),
    ("昨天新授权两家，算日发货利润也别漏单", "核算利润时沿用店铺范围导致漏掉新授权店铺"),
    ("旧对话太多，新的每天都来，怎么省点模型费提炼经验", "历史和新增会话混着总结导致模型成本升高"),
    ("进价运费有好几批，核算利润取哪批", "利润核算有多票采购物流费，怎么选价"),
    ("群里哪位补头程，这几单没数", "物流有异常时群内通知负责人"),
    ("昨儿的价格没变，采购价还需要在每日价格再记一遍吗", "将实际取价登记到每日价格"),
    ("日发货有几笔缺钱，拟条群消息让人补", "日发货异常群提醒需要写负责人和缺失项"),
])
def test_business_action_can_be_recovered_when_terms_differ(db, q, p):
    seed(db,"topic",problem=p)
    seed(db,"noise",problem="页面文字的字体大小更换")
    result = search(db, q, decision_context=True)
    assert ids(result) == ["topic"]
    assert result["diagnostics"]["concept_matches"] == 1
    strict = search(db, q, decision_context=True, min_keyword_matches=6, min_keyword_score=.9)
    assert strict["diagnostics"]["concept_matches"] == 0


@pytest.mark.parametrize("question,irrelevant", [
    ("后台的登录页换个图标和配色", "登录后不要跳管理后台，保持当前页"),
    ("标题首字母变大写", "利润核算时按 SKU 大写匹配原票"),
    ("底稿存好，利润异常先不发群附件", "群里收到整本利润异常底稿的附件"),
    ("说下利润异常的单量，不用做表", "利润异常明细工作簿的整理"),
])
def test_colloquial_limits_do_not_trigger_neighboring_actions(db,question,irrelevant):
    seed(db,"wrong",problem=irrelevant,similarity=.96)
    assert "wrong" not in ids(search(db,question,decision_context=True))
    assert "wrong" in ids(search(db,question))


def test_same_task_alias_does_not_treat_generic_api_verification_as_order_ownership(db):
    seed(db,"receipt", problem="多店接口要确认订单归属")
    seed(db,"unrelated", problem="API请求后核实店铺的商品图总数")
    assert ids(search(db, "哪家店出的单，这笔订单的归属能查吗？", decision_context=True)) == ["receipt"]


@pytest.mark.parametrize("q,p", [
    ("从详情页登录后去了管理端，怎么保留当前页面", "用户登录后跳转到后台，原来界面丢失"),
    ("在产品页登进去要留在原页，怎么切到后台", "登录成功会直接跳到管理后台"),
    ("货代单号前缀是 TUI 时怎么查客退，运费为零算异常吗", "物流货代单号以TUI开头时如何核实"),
    ("全局约定里的取价规则能不能简化成入口", "日发货通用规则分散在全局与取价文档"),
])
def test_plain_spoken_actions_do_not_depend_on_the_encoder(db, q, p):
    seed(db, "direct", problem=p)
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    result = hybrid_search(db, query=q, owner_ids=["alice"], query_vector=None, contract_id=None,
                           decision_context=True)
    assert ids(result) == ["direct"]
    assert result["diagnostics"]["concept_matches"] == 1


def test_scoped_daily_cost_record_needs_a_clear_destination_or_full_business_context(db):
    seed(db, "rule", scope={"project": "进货及运费-NAS每日价格", "condition": "须经核实"},
         problem="当天成本核验后没有把采购实际取价写入 NAS", solution="按业务日补入并回读", similarity=.95)
    db.execute("UPDATE experience_notes SET kind='habit',origin='manual',reusable_experience='每日价格中登记实际采购价和物流价'")
    for q in ("采购与物流实际采用的成本取值记录进每日计划",
              "当天成本核验后没有把采购实际取价写入 NAS"):
        rule, = search(db, q, decision_context=True)["items"]
        assert rule["_reference_hint"].startswith("仅供核对。限项目 进货及运费-NAS每日价格。须经核实。")
    for q in ("把进货成本存档", "更新 NAS 的配送计划", "每天物流费用要在汇报里登记"):
        assert not ids(search(db,q,decision_context=True))


@pytest.mark.parametrize("q,p", [
    ("客户端登录超时，是不是账号过期", "授权回归测试需要核实浏览器兼容性"),
    ("仓库条码打印的位置不对", "表格列宽与排版适配窄屏"),
    ("这批报价含税吗", "收到供应商的付款催促通知"),
])
def test_weak_outlier_below_threshold_does_not_become_an_unrelated_automatic_hint(db, q, p):
    seed(db,"weak", problem=p, similarity=.55)
    opts=dict(min_similarity=.65, relative_floor=.52, relative_margin=.02)
    assert "weak" in ids(search(db,q,**opts))
    assert not ids(search(db,q,decision_context=True,**opts))


def test_two_actions_get_dedicated_answers_before_a_repeat_of_one_that_mentions_both(db):
    for id_, problem in (
        ("A", "成本取价说明全局通用文档入口如何维护"),
        ("B", "取价通用规则分散在全局文档"),
        ("C", "发货利润异常要汇总到一个工作簿"),
    ):
        seed(db,id_,problem=problem)
    db.execute("""UPDATE experience_notes SET reusable_experience='日发货异常报表另见手册'
                  WHERE id = 'A'""")
    out = search(db, "通用取价规则放哪份文档，利润异常表怎么导出", decision_context=True, limit=2)
    assert ids(out) == ["A", "C"]
    assert out["diagnostics"]["covered_actions"] == ["package_exceptions","shared_cost_docs"]


def test_relative_outlier_with_meaningful_support_remains_eligible(db):
    seed(db, "weak", problem="窗口会话超时，退出后重新进入", similarity=.58)
    opts=dict(min_similarity=.65,relative_floor=.52,relative_margin=.03)
    assert ids(search(db,"为什么隔了一会就超时",decision_context=True,**opts)) == ["weak"]


def test_a_group_attachment_has_different_scope_from_the_internal_workbook(db):
    seed(db, "group", problem="群里接到整本利润异常明细，附件含有底稿", solution="群文件只放核准的工作页")
    seed(db, "book", problem="利润异常汇总工作簿拆分错误", solution="整理内部底稿")
    seed(db, "people", problem="利润异常的群提醒没有通知负责人")
    q = "利润异常有这么多工作表，群文件能给同事看哪几页"
    assert ids(search(db,q,decision_context=True,limit=1)) == ["group"]
    no_send = "内部的利润异常工作表先留好，不发群文件"
    assert "group" not in ids(search(db,no_send,decision_context=True))
    assert "group" not in ids(search(db,"只核对利润异常的底稿，群里不传文件",decision_context=True))


@pytest.mark.parametrize('question', [
    '登记到 NAS 呀 为啥不记 每次取价都得写入每日价表',
    '写入 NAS 啊  为什么又不写  每次取值时都要写入每日价格里',
])
def test_an_explicit_recurring_action_survives_a_leading_question_about_omission(db, question):
    from evolvmem.experience_v2.personal_habits import rule_from_message
    canonical = rule_from_message(question)
    assert canonical and canonical[0] == "daily_price:each:nas"
    seed(db,"manual",problem="每日价格取值登记",solution="实际用价写入每日价格，保存后回读", similarity=.91)
    assert ids(search(db,question,decision_context=True)) == ["manual"]
    for restricted in (
        "这次不要写入 NAS 每日价格",
        "只核对，不要登记，每次取价都要写入每日价格里吗",
        "为什么不用写入 NAS 每日价格？",
        question + "，但这次不要写入",
        "不要写入 NAS 啊 为什么不写 每次取值都要写入每日价格",
        "只查一下 " + question,
        "登记到 NAS 呀 为啥不记 每次取价不要写入每日价表",
    ):
        assert not ids(search(db,restricted,decision_context=True))


def test_a_complete_owner_rule_counts_as_a_direct_answer_even_when_its_title_describes_a_failure(db):
    seed(db,"old",problem="按2月7日的业务日期登记采购实际取价到每日价格",similarity=.73)
    seed(db,"rule",problem="利润核算后未跟进底表",solution="核对价格并回读",similarity=.74)
    db.execute("UPDATE experience_notes SET origin='legacy' WHERE id='old'")
    db.execute("""UPDATE experience_notes SET origin='manual', kind='habit',
                  reusable_experience='实际采购价和物流价写入每日价格并回读' WHERE id='rule'""")
    out=search(db,"今天用到的采购价要在每日价格里登记吗",decision_context=True,limit=2)
    assert ids(out) == ["rule", "old"]
    assert out["items"][0]["score"] == out["items"][1]["score"]
    assert out["diagnostics"]["covered_actions"] == ["record_price"]


@pytest.mark.parametrize("short,problem", [
    ("这笔单子 API 能看出是哪家店吗", "多门店接口查到的订单所属门店错了"),
    ("旧会话和新消息分开学，token 能少花点吗", "历史与新增聊天一起提炼导致模型成本较高"),
    ("刚连上两家店，发货利润里别落了", "利润核算会漏掉新授权的店铺"),
    ("这批发货有些漏了费用，写个群消息", "利润异常群通知缺失项需列负责人"),
    ("沿用上回的价，还要记到每日价格吗", "实际采购价应登记在每日价格中"),
])
def test_short_forms_need_business_and_action_without_a_vector(db,short,problem):
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    seed(db,"procedure",problem=problem)
    result = hybrid_search(db, query=short, owner_ids=["alice"], query_vector=None, contract_id=None,
                           decision_context=True)
    assert ids(result) == ["procedure"]
    assert result["diagnostics"]["concept_matches"] == 1


def test_a_delivery_status_question_does_not_imply_a_freight_charge(db):
    seed(db,"charge",problem="货代单号以 TUI 开头时如何确认零头程", similarity=.96)
    seed(db,"status",problem="查询退回来货物的签收记录", similarity=.91)
    for question in ("TUI 那票签收了吗", "帮我看看退件收到了没", "TUI 寄回去的货有没有签收"):
        assert ids(search(db,question,decision_context=True))==["status"]
    assert "charge" in ids(search(db,"TUI 退件签收后头程该怎么算",decision_context=True))
    assert "charge" in ids(search(db,"TUI 那票签收了吗"))


def test_shared_route_needs_paired_manual_headings_and_a_specific_request(db):
    # A shared procedure is a labelled reference only on an unbound prompt.
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    for id_,pair,rule in [
        ("pair","WB/Ozon","WB/Ozon"),
        ("one","WB","WB/Ozon"),
        ("mention","WB/Ozon","WB 参考 Ozon"),
        ("exception","WB/Ozon","WB/Ozon 只适用于 WB"),
        ("reverse","WB/Ozon","Ozon 与 WB"),
        ("different","WB/Ozon","WB/TEMU"),
        ("incidental","WB/Ozon","WB，另查 Ozon"),
        ("other","WB/Ozon","WB/Ozon"),
        ("auto","WB/Ozon","WB/Ozon"),
        ("wrong","WB/Ozon","WB/Ozon"),
    ]:
        seed(db,id_,problem=pair+" 物流异常误通知采购负责人",owner="bob" if id_=="other" else "alice",
             scope={"project":"TEMU 店铺" if id_=="wrong" else "WB 项目"},
             solution="物流缺项由物流同事处理，采购另算。")
        db.execute("UPDATE experience_notes SET kind='habit',origin=%s,reusable_experience=%s WHERE id=%s",
                   ("pipeline" if id_=="auto" else "manual",rule+" 物流异常按负责人分流",id_))
    seed(db,"noise",problem="采购单入池前要校验必填项")
    db.execute("UPDATE experience_notes SET reusable_experience='采购单缺失字段只提醒一次' WHERE id='noise'")
    def ask(query,**kw):
        return hybrid_search(db,owner_ids=["alice","bob"],recipient_id="alice",query=query,query_vector=None,
                             contract_id=None,decision_context=True, min_keyword_matches=3, **kw)
    q="Ozon 缺头程，在群里找哪个同事"
    result=ask(q)
    assert set(ids(result))=={"pair","reverse"}
    assert all(r["_reference_hint"].startswith("仅供核对。限项目 WB 项目。") for r in result["items"])
    assert not ids(ask(q, allow_project_reference=False))
    assert not ids(ask(q, project="其他业务"))
    assert not ids(ask("Ozon 物流什么时候到"))
    assert not ids(ask("Ozon 运费没找到，先只查一下，不通知群里"))
    assert not ids(ask("平台运费缺失该在群里提醒谁"))
    assert not ids(ask("Ozon 和 TEMU 的头程缺项要在群里找谁"))


@pytest.mark.parametrize("headline,body", [
    ("WB/Ozon 库存快照有冲突", "WB/Ozon 库存历史需单独归档"),
    ("WB/Ozon 缺运费时联系负责人", "WB/Ozon 物流异常仅适用于 WB 的负责人"),
    ("WB/Ozon 缺运费时联系负责人", "WB/Ozon 物流异常不适用于 Ozon 的负责人"),
    ("WB/Ozon 缺运费时联系负责人", "WB/Ozon 物流异常按负责人分流，TEMU 也可参考"),
])
def test_joint_platform_reference_rejects_vector_only_or_conditional_match(db,headline,body):
    seed(db, "not-shared", problem=headline, scope={"project":"WB 站点"}, similarity=.99)
    digest = hashlib.sha256("\n".join(("业务经验",headline,"按照原流程处理",body)).encode()).hexdigest()
    db.execute("""UPDATE experience_notes SET origin='manual',kind='habit',reusable_experience=%s,
                retrieval_embedding_content_sha256=%s""",(body,digest))
    assert ids(search(db,"Ozon 运费没有，在群里要找谁"))==["not-shared"]
    assert not ids(search(db,"Ozon 运费没有，在群里要找谁",decision_context=True))

@pytest.mark.parametrize("question", [
    "TEMU 这批单店名对不上，成本归属明确，还能核算吗？",
    "TEMU 的订单找不到对应店铺，成本有来源，毛利怎么算？",
    "TEMU 单子里的店铺名没匹配到，但有进价，影响利润吗？",
])
def test_attribution_with_missing_store_is_different_from_store_registration(db, question):
    seed(db, "decision", problem="TEMU 日发货中店铺归属异常是否阻断利润核算",
         solution="核对成本归属，缺少依据的部分暂缓")
    seed(db, "register", problem="TEMU 开店时如何选择门店名称")
    seed(db, "noise", problem="TEMU 授权新增店铺如何覆盖日发货利润")
    seed(db, "other", problem="Ozon 店铺归属缺失是否应继续算利润")
    seed(db, "wrong-project", problem="TEMU 店铺归属异常时的利润门槛", scope={"project": "Elsewhere"})
    opts = dict(decision_context=True, min_keyword_score=.75, min_keyword_matches=3, project="Daily")
    assert ids(search(db, question, **opts)) == ["decision"]
    assert not ids(search(db, question, exclude_ids=["decision"], **opts))
    assert not ids(search(db, question, **dict(opts, min_keyword_score=.94)))


@pytest.mark.parametrize("question", [
    "TEMU 店铺名称需要是英语吗？",
    "TEMU 开个新店，取名能用汉字吗？",
    "帮我给 TEMU 门店起个英文名字。",
    "新店的名称有几位字符的限制？",
])
def test_store_naming_keeps_relevant_notes_but_avoids_high_similarity_profit_rules(db, question):
    seed(db, "fees", problem="TEMU 日发货中异常的门店归属影响利润计算", similarity=.98)
    seed(db, "spelling", problem="TEMU 新门店取名的规则和长度限制", similarity=.91)
    assert ids(search(db, question, decision_context=True)) == ["spelling"]
    assert set(ids(search(db, question))) == {"fees", "spelling"}


def test_store_name_can_be_part_of_a_financial_question(db):
    seed(db, "cost", problem="TEMU 店铺归属异常时的利润核算条件", similarity=.93)
    for question in ["TEMU 的店名是英文，匹配失败是否影响核算？", "新店名变更后订单的采购成本怎么分摊？"]:
        assert ids(search(db, question, decision_context=True)) == ["cost"]


@pytest.mark.parametrize("question", [
    "EvolvMem 这台电脑升级完，后台在跑新版没？",
    "怎么知道 EvolvMem 桌面端更新后工作正常？",
    "EvolvMem 客户端换了版本，怎么核实有心跳？",
])
def test_client_upgrade_validation_requires_the_right_product_and_stage(db, question):
    seed(db, "health", problem="EvolvMem 客户端升级后核实心跳和当前生效版本")
    seed(db, "compile", problem="EvolvMem 客户端升级包如何编译签名")
    seed(db, "different", problem="其他产品客户端升级后核对进程心跳")
    seed(db, "server", problem="EvolvMem 服务端部署后的进程和心跳")
    opts = dict(decision_context=True, min_keyword_score=.75, min_keyword_matches=3)
    assert ids(search(db, question, **opts)) == ["health"]
    assert not ids(search(db, question, category="数据经验", **opts))
    assert not ids(search(db, question, exclude_ids=["health"], **opts))


@pytest.mark.parametrize("question", [
    "EvolvMem 客户端更新记录的页面在哪里",
    "EvolvMem 客户端的版本号在标题要用什么颜色",
    "计算另一个产品客户端更新后的心跳频率",
    "EvolvMem 网页版升级怎么验证生效",
    "Ozon 订单店铺名错了会影响利润吗",
])
def test_scoped_procedures_do_not_transfer_on_a_partial_action(db, question):
    seed(db, "verify", problem="EvolvMem 客户端升级后检查心跳和进程")
    seed(db, "store", problem="TEMU 店铺归属错误是否影响毛利")
    answer = search(db, question, decision_context=True, min_keyword_score=.75, min_keyword_matches=3)
    assert answer["diagnostics"]["concept_matches"] == 0
    assert not ids(answer)

@pytest.mark.parametrize("question", [
    "EvolvMem 客户端升级后，心跳图标想改成绿色",
    "EvolvMem 桌面端更新完心跳字段的字体要调大",
])
def test_visual_changes_to_status_do_not_demand_client_verification(db, question):
    seed(db, "run", problem="EvolvMem 客户端升级后确认心跳上报与当前生效版本", similarity=.96)
    seed(db, "icon", problem="EvolvMem 客户端心跳图标与字体设置", similarity=.88)
    assert ids(search(db, question, decision_context=True)) == ["icon"]


def test_concept_cannot_borrow_platform_from_solution_or_ambiguous_task(db):
    seed(db, "foreign", problem="订单店铺归属异常是否影响利润核算",
         solution="此前只核验过 TEMU，按本次范围处理")
    seed(db, "specific", problem="TEMU 订单店铺归属异常是否影响利润核算")
    question = "单子里店名对不上，成本明确，还能算毛利吗"
    opts = dict(decision_context=True, min_keyword_score=.75, min_keyword_matches=3)
    assert ids(search(db, question, project="TEMU 日发货", **opts)) == ["specific"]
    for prefix in ("", "Ozon ", "TEMU 和 Ozon "):
        assert not ids(search(db, prefix + question, **opts))
    assert not ids(search(db, "TEMU " + question, project="Ozon", **opts))

def test_real_health_check_can_be_combined_with_icon_work(db):
    seed(db, "run", problem="EvolvMem 客户端升级后确认心跳上报与当前生效版本")
    q = "EvolvMem 客户端升级后要换图标，同时检查本机心跳是否正常"
    assert ids(search(db, q, decision_context=True, min_keyword_score=.75)) == ["run"]


@pytest.mark.parametrize("query", [
    "每天用到的采购价没变，日价表需不需要再写一次？",
    "物流费跟昨天相同，价格台账里是不是还得填？",
    "取价照旧，今天的日价表还得补一笔吗",
    "今天用的进货价不变，每日价格还要记一条吗",
    "上回的单价又用了一次，日价格表要不要补录",
    "昨天的运费继续用，要不要写入每天的价格表",
    "使用的采购价没改，日价表能不能再加一条？",
    "这次运价跟上回一样，今天的价格台账还得录进去吗",
])
def test_daily_price_question_keeps_the_project_and_condition_without_vectors(db, query):
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    seed(db, "cost", scope={"project": "采购与运费每日价格", "condition": "只适用于已核对金额"},
         problem="实际取价漏记", solution="复核登记结果",
         rule="把实际采用的价格登记到每日价格并回读")
    db.execute("UPDATE experience_notes SET kind='habit', origin='manual'")
    opts = dict(query=query, owner_ids=["alice"], query_vector=None, contract_id=None, decision_context=True)
    result = hybrid_search(db, **opts)
    assert result['diagnostics']['covered_actions'] == ['record_price']
    note, = result["items"]
    assert note["_reference_hint"].startswith("仅供核对。限项目 采购与运费每日价格。只适用于已核对金额。")
    assert not ids(hybrid_search(db, **opts, allow_project_reference=False))
    assert not ids(hybrid_search(db, **opts, project="另一个项目"))


@pytest.mark.parametrize("restriction", [
    "今天用的采购价不要登记到每日价格", "取价没变，先不补录日价表",
    "别把采用的运费记入日价格表", "不要把已核定的进价和物流价再填到每日价格表",
    "进价没动，今天暂停往日价表加一行", "运价不变，暂时不必在每日价格里录入",
    "采购单价先不记到每日价格，等我确定", "日价表还得填采购价吗，先别动",
    "采购价照旧，日价表需不需要再登记？今天不要写入",
    "这回不登记，采购价和日价表都晚点再说", "今天别往每日价格里写采购单价",
    "只核对每日价格里上周的进价", "只读，看看当前每日价格有没有漏数据",
    "先别登记", "暂缓补录", "不要写进表里", "现在请勿录入",
    "本次不做录入，记录一下进价。", "今天的采购价先不录，等反馈。",
    "头程价格不要再写进日价表", "不要更新，今天日价格表漏了运费",
])
def test_daily_price_restriction_wins_even_when_only_maintained_rule_has_the_action(db, restriction):
    seed(db, "cost", problem="当天取价漏了一步", solution="按约定执行", similarity=.99,
         rule="把实际采用的价格登记到每日价格并回读")
    seed(db, "view", problem="价格来源检查", solution="只读核对原票", similarity=.95)
    assert ids(search(db, restriction, decision_context=True)) == ["view"]
    assert "cost" in ids(search(db, restriction))
    assert "cost" in ids(search(db, restriction, decision_context=True, include_total=True))


@pytest.mark.parametrize("unrelated", [
    "库存没变，今天还要往盘点表里登记吗", "每日价格上个季度用的是什么币种",
    "当天广告预算没动，日报还补吗", "今天采购单价沿用昨天的，发货清单怎么填",
    "运费和进货成本没变，今天订单表得补一行吗",
])
def test_daily_price_short_form_needs_a_destination_and_a_matching_action(db, unrelated):
    from evolvmem.experience_v2.decision_context import DecisionContext
    assert "record_price" not in {k for k, *_ in DecisionContext.parse(unrelated).concepts}


@pytest.mark.parametrize("query", [
    "历史聊天和增量对话分开提炼能少花多少钱？",
    "积压会话和每天新增的聊天要学，如何节约模型调用开销",
    "从旧会话与增量会话提取经验，会不会很贵",
    "把存量对话和新消息提炼成经验，如何减小支出",
    "新旧对话里的物流费需要分类，另外要降低总结这些对话的模型费用",
    "以往会话和新聊天学起来能不能便宜一点",
])
def test_processing_cost_requires_both_sets_of_conversations_and_the_learning_action(db, query):
    from evolvmem.experience_v2.hybrid_search import hybrid_search
    seed(db, "learn", problem="历史和新增对话一起提取经验的模型消耗太大")
    result = hybrid_search(db, owner_ids=["alice"], query=query, query_vector=None,
                           contract_id=None, decision_context=True)
    assert ids(result) == ["learn"]
    assert result["diagnostics"]["covered_actions"] == ["batch_learning_cost"]


@pytest.mark.parametrize("query", [
    "从新旧会话中提取包装成本和头程费", "从过去和新增对话中提取订单费用",
    "从历史和新聊天总结客户提及的物流费用", "提取以往和新增聊天的店铺成本",
    "新旧对话中总结一下如何控制采购开销", "历史与新会话里学下广告费怎么节省成本",
    "不需要计算模型费用，提炼旧会话和增量会话", "整理新旧对话，先别管提炼成本",
    "历史和新增聊天的存储费用怎么计算", "不要算 token 消耗，就总结新旧会话",
])
def test_business_amounts_are_not_the_cost_of_processing_the_conversation(db, query):
    seed(db, "learn", problem="提炼新旧聊天经验的 token 消耗太大", similarity=.99)
    seed(db, "business", problem="运费和其他采购成本的原始明细", similarity=.94)
    assert ids(search(db, query, decision_context=True)) == ["business"]
    assert "learn" in ids(search(db, query))
    assert "learn" in ids(search(db, query, decision_context=True, include_total=True))


@pytest.mark.parametrize("question", [
    "今天的采购价和运费分别记入日价表",
    "每天取价时别忘了写入每日价格",
    "进货价不变，记得把今天的单价写回日价表",
    "别漏了把这次物流价登记到每日价格",
    "请将今天不同店铺的进价记录到日价表",
    "确认无误后别忘记登记运价到今日的价格台账",
])
def test_affirmative_price_reminder_is_not_a_prohibition(db, question):
    seed(db, "cost", problem="每日价格登记取价", solution="价格核对后写入每日价格", similarity=.99)
    assert ids(search(db, question, decision_context=True)) == ["cost"]
    for extra in ("，但今天先别填", "。不过先不登记", "，切勿写入"):
        assert not ids(search(db, question + extra, decision_context=True))


@pytest.mark.parametrize("question", [
    "客户的新旧会话都要提炼经验，怎么省钱",
    "电商订单相关的历史和新增对话怎么总结才更省钱",
    "采购会话从旧记录到新消息都要提炼，如何控制模型使用费用",
])
def test_business_topic_alone_does_not_cancel_a_processing_cost_request(db, question):
    seed(db, "model", problem="提炼新旧会话造成 token 消耗过多")
    assert ids(search(db, question, decision_context=True)) == ["model"]


@pytest.mark.parametrize("question", [
    "我想从新旧会话中提取费用", "总结过去与新增聊天里的具体费用",
    "从历史聊天和新增对话里提取每项成本",
    "从历史和新增会话里提取客户支出", "从过去和新增的聊天总结本月差旅费用",
    "历史对话与新聊天中提到的费用怎么提取", "帮忙提取新旧聊天中的运费成本",
])
def test_high_similarity_learning_rule_is_checked_in_the_maintained_body_too(db, question):
    seed(db, "model", problem="处理会话资源消耗", rule="总结新旧会话如何减少模型成本", similarity=.98)
    seed(db, "costs", problem="整理新旧聊天中的费用", rule="提取采购成本并按订单分组", similarity=.97)
    assert ids(search(db, question, decision_context=True)) == ["costs"]
    assert "model" in ids(search(db, question))
