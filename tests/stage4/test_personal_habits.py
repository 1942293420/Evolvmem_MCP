"""Two distinct, attributable corrections and explicit human authority for personal habits."""

from evolvmem.experience_v2 import personal_habits as habits
from evolvmem.experience_v2.gate.review_inbox import ReviewInboxService
from evolvmem.experience_v2.pipeline.history_reader import (
    HistoryRawRecord,
    HistorySession,
    HistorySessionSummary,
)

RULE = "先核对原表再计算利润"
A, B = "不对，" + RULE, "我说过，" + RULE


def chat(sid, messages, *, project="demo", ref=None, meta=None):
    summary = HistorySessionSummary(
        sid, "codex", "codex-jsonl", project, ref or "archive:" + sid, "personal", sid, "2026-11-18"
    )
    records = [HistoryRawRecord(1, "metadata", "", {"type": "session_meta", "payload": meta or {}})]
    for role, msg in messages:
        records.append(
            HistoryRawRecord(
                len(records) + 1,
                role,
                msg,
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": role,
                        "content": [{"type": "input_text", "text": msg}],
                    },
                },
            )
        )
    return HistorySession(summary, tuple(records))


def scan(conn, session, owner="alice", track="live"):
    return habits.scan_session(conn, owner, session, track)


def test_distinct_sessions_confirmation_origin_and_evidence(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    first = chat("1", [("user", A), ("user", B), ("assistant", B)])
    scan(conn, first)
    scan(conn, first)
    scan(conn, chat("1", [("user", A)], ref="archive:11"), track="backfill")
    assert habits.dashboard(conn, "alice", True)["single_rules"] == 1
    assert habits.dashboard(conn, "alice", True)["pending"] == []
    scan(conn, chat("2", [("user", B)]))
    scan(conn, chat("3", [("user", B)]))
    view = habits.dashboard(conn, "alice", True)
    assert len(view["pending"]) == 1 and view["active"] == []
    pending = view["pending"][0]
    assert pending["rule"] == RULE and pending["count"] == 3
    assert {(x["session_id"], x["event"], x["quote"]) for x in pending["evidence"]} == {
        ("1", 2, A),
        ("2", 2, B),
        ("3", 2, B),
    }
    shared = habits.dashboard(conn, "alice", False)
    assert not shared["pending"] and "single_rules" not in shared and "rejected" not in shared
    svc = ReviewInboxService(ticket_secret="isolated-habit")
    assert [x["uid"] for x in svc.list_inbox(conn, owner_id="alice")["items"]] == [pending["uid"]]
    svc.decide(
        conn, owner_id="alice", reviewer_id="alice", proposal_uid=pending["uid"], user_verdict="accept"
    )
    view = habits.dashboard(conn, "alice", True)
    assert not view["pending"] and view["active"][0]["origin"] == "confirmed_inference"
    assert len(view["active"][0]["evidence"]) == 3
    assert view["active"][0]["rule"] == RULE and view["active"][0]["project"] == "demo"
    assert habits.dashboard(conn, "alice", False)["active"][0].get("evidence") is None


def test_snapshot_digest_is_never_a_second_conversation(pg_s4_migrated):
    from dataclasses import replace

    conn = pg_s4_migrated[0]
    for n in range(2):
        sample = chat("digest" + str(n), [("user", A)])
        # Live PG and imported capture rows can use a different external ID on each upload.
        ext = "a" * 64 + ":" + str(n) * 64
        scan(
            conn,
            replace(
                sample,
                summary=replace(
                    sample.summary,
                    session_id=ext,
                    external_session_id=ext,
                    logical_session_id="original-chat",
                ),
            ),
        )
        scan(
            conn,
            replace(
                sample,
                summary=replace(
                    sample.summary, project="legacy", session_id=ext, external_session_id=ext
                ),
            ),
        )
    source = chat("foreign", [("user", A)])
    scan(conn, replace(source, summary=replace(source.summary, history_owner_id="bob")))
    view = habits.dashboard(conn, "alice", True)
    assert view["single_rules"] == 2 and not view["pending"]


def test_simultaneous_independent_sessions_create_one_candidate(pg_s4_migrated):
    from concurrent.futures import ThreadPoolExecutor
    import psycopg

    conn, schema, dsn = pg_s4_migrated
    conn.commit()

    def send(sid):
        with psycopg.connect(dsn, options=f"-c search_path={schema},public") as other:
            scan(other, chat(sid, [("user", A)]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(send, ["parallel-one", "parallel-two"]))
    pending = habits.dashboard(conn, "alice", True)["pending"]
    assert len(pending) == 1 and pending[0]["count"] == 2


def test_scope_direction_and_human_content_boundaries(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    scan(conn, chat("1", [("user", A)]))
    scan(
        conn,
        chat(
            "2",
            [
                ("assistant", B),
                ("user", "例如：" + A),
                ("user", "> " + B),
                ("user", "不对，先计算利润再核对原表"),
                ("user", "不对，" + RULE + "吗？"),
                ("user", "# AGENTS.md\n" + B),
            ],
        ),
    )
    scan(conn, chat("3", [("user", B)], project="different"))
    scan(conn, chat("4", [("user", B)]), owner="bob")
    scan(conn, chat("5", [("user", B)], meta={"source": {"subagent": {"thread_spawn": {}}}}))
    scan(conn, chat("6", [("user", B)], meta={"forked_from_id": "1"}))
    for owner in ("alice", "bob"):
        assert not habits.dashboard(conn, owner, True)["pending"]
    assert (
        habits.rule_from_message("不要用 CSV，改用 Excel 导出报表")[0]
        == habits.rule_from_message("别再用 CSV，要用 Excel 导出报表")[0]
    )
    assert (
        habits.rule_from_message("不要用 CSV，改用 Excel 导出报表")[0]
        == habits.rule_from_message("报表别导出成 CSV，请改成 XLSX")[0]
    )
    assert (
        habits.rule_from_message("不要用 CSV，改用 Excel 导出报表")[0]
        != habits.rule_from_message("Ozon 运费报表别导出成 CSV，请改成 XLSX")[0]
    )
    assert (
        habits.rule_from_message("不要用 CSV，改用 Excel 导出报表")[0]
        != habits.rule_from_message("不要用 Excel，改用 CSV 导出报表")[0]
    )


def test_rejected_candidate_is_not_resubmitted_and_manual_save_is_distinct(pg_s4_migrated):
    from evolvmem.experience_v2.writer import ExperienceWriter, Op, TicketIssuer

    conn = pg_s4_migrated[0]
    for sid, msg in [("1", A), ("2", B)]:
        scan(conn, chat(sid, [("user", msg)]))
    uid = habits.dashboard(conn, "alice", True)["pending"][0]["uid"]
    ReviewInboxService(ticket_secret="isolated-habit").decide(
        conn,
        owner_id="alice",
        reviewer_id="alice",
        proposal_uid=uid,
        user_verdict="reject",
        user_reason="other",
        note="这只适用于这两次",
    )
    scan(conn, chat("7", [("user", B)]))
    op = Op(
        action="create",
        owner_id="alice",
        actor_id="alice",
        request_id="explicit-habit-case",
        category="业务经验",
        problem="核对顺序",
        solution=RULE,
        reusable_experience=RULE,
        origin="manual",
        kind="habit",
    )
    ticket = TicketIssuer("isolated-habit", gate_id="manual").issue(
        proposal_uid="manual:direct", decision_id="human", lane="user_fast"
    )
    ExperienceWriter("isolated-habit").apply(conn, ticket, op)
    view = habits.dashboard(conn, "alice", True)
    assert not view["pending"] and len(view["rejected"]) == 1
    assert len(view["active"]) == 1 and view["active"][0]["origin"] == "explicit"
    assert conn.execute("SELECT count(*) FROM llm_calls").fetchone()[0] == 0


def test_live_worker_handles_new_archive_versions_and_model_failure(pg_s4_migrated, monkeypatch):
    from evolvmem.product_policy import ProductPolicy
    from evolvmem.experience_v2.pipeline import live_worker
    from evolvmem.experience_v2.pipeline.history_reader import InMemoryHistoryReader

    conn = pg_s4_migrated[0]
    a = chat("1", [("user", A)])
    b = chat("2", [("user", B)])
    repo = InMemoryHistoryReader([a, b])

    def offline(*args, **kwargs):
        raise RuntimeError("simulated unavailable extraction")

    monkeypatch.setattr(live_worker.PipelineScheduler, "process_session_if_ready", offline)
    args = dict(
        history_reader=repo,
        owner_id="alice",
        since="2026-11-01",
        limit=1,
        policy=ProductPolicy(experience_pipeline_enabled=True, ai_processing_enabled=False),
    )
    assert live_worker.run_live_pipeline_tick(conn, **args)["habit_scan"] == {"scanned": 1, "errors": 0}
    assert not habits.dashboard(conn, "alice", True)["pending"]
    assert live_worker.run_live_pipeline_tick(conn, **args)["habit_scan"] == {"scanned": 1, "errors": 0}
    assert len(habits.dashboard(conn, "alice", True)["pending"]) == 1
    assert live_worker.run_live_pipeline_tick(conn, **args)["habit_scan"] == {"scanned": 0, "errors": 0}
    assert conn.execute("SELECT count(*) FROM llm_calls").fetchone()[0] == 0


def test_discussing_trigger_words_does_not_count_even_for_older_observations(pg_s4_migrated):
    conn = pg_s4_migrated[0]
    text = "不能这样做，然后更新 Hook 看能不能把类似记住、写入项目、你以后这种词当作保存入口"
    assert habits.rule_from_message(text) is None
    assert habits.rule_from_message("不对，先看能不能连上数据库再运行测试") is not None
    conn.execute(
        """INSERT INTO habit_observations
        (owner_id,project,group_uid,session_id,source_ref,source_track,event_index,rule_text,user_quote)
        VALUES ('alice','demo','habit-old','old-session','archive:9','live',2,%s,%s)""",
        (text, text),
    )
    scan(conn, chat("next", [("user", text)]))
    view = habits.dashboard(conn, "alice", True)
    assert not view["pending"] and view["single_rules"] == 0
    assert (
        conn.execute("SELECT count(*) FROM habit_observations WHERE owner_id='alice'").fetchone()[0] == 1
    )


def test_actual_worker_commits_habit_evidence_before_later_job_failure(pg_s4_migrated, monkeypatch):
    import pytest
    from evolvmem.product_policy import ProductPolicy
    from evolvmem.experience_v2.pg_experience_store import PgExperienceSettings
    from evolvmem.experience_v2.pipeline import live_worker
    from evolvmem.experience_v2.pipeline.history_reader import InMemoryHistoryReader

    conn, schema, dsn = pg_s4_migrated
    conn.commit()
    repo = InMemoryHistoryReader([chat("1", [("user", A)]), chat("2", [("user", B)])])
    monkeypatch.setattr(live_worker, "open_history_reader", lambda *a, **kw: repo)
    monkeypatch.setattr(
        live_worker,
        "load_policy",
        lambda: ProductPolicy(experience_pipeline_enabled=True, ai_processing_enabled=False),
    )
    monkeypatch.setattr(
        live_worker,
        "load_pg_experience_settings",
        lambda: PgExperienceSettings(dsn=dsn, schema=schema, ticket_secret=b"habits"),
    )
    monkeypatch.setenv("EVOLVMEM_CONSOLE_OWNER_ID", "alice")

    def fail(*a, **kw):
        assert kw["completed_habit_scan"] == {"scanned": 2, "errors": 0}
        raise TimeoutError("later extraction timed out")

    monkeypatch.setattr(live_worker, "run_live_pipeline_tick", fail)
    with pytest.raises(TimeoutError):
        live_worker.main(["--since", "2026-11-01"])
    assert len(habits.dashboard(conn, "alice", True)["pending"]) == 1
    assert live_worker.main(["--since", "2026-11-01", "--habits-only"]) == 0


def test_explicit_mcp_contract_and_receipt_share_the_existing_writer(pg_s4_migrated):
    import pytest
    from evolvmem import manual_experience_mcp as mcp, manual_experiences as manual
    from evolvmem.experience_v2.pg_experience_store import (
        PgExperienceStore,
        PgExperienceSettings,
        PG_NOTE_ID,
    )

    conn, schema, dsn = pg_s4_migrated
    conn.commit()
    body = dict(
        request_id="explicit-mcp-habit",
        category="业务经验",
        problem="核算前要核对来源",
        solution=RULE,
        reusable_experience=RULE,
        explicit_habit=True,
        habit_project="demo",
    )
    assert (
        "explicit_habit"
        in mcp.MANUAL_EXPERIENCE_SPECS["manual_experience_save"]["inputSchema"]["properties"]
    )
    assert (
        "explicit_habit"
        not in mcp.MANUAL_EXPERIENCE_SPECS["manual_experience_update"]["inputSchema"]["properties"]
    )
    with pytest.raises(manual.ManualExperienceError):
        manual._write_params_with(dict(body, action="create", explicit_habit="false"), PG_NOTE_ID)
    valid = manual._write_params_with(dict(body, action="create"), PG_NOTE_ID)
    store = PgExperienceStore(PgExperienceSettings(dsn=dsn, schema=schema, ticket_secret=b"habits"))

    def send():
        return store.write(
            {"user_id": "alice"}, "alice", valid, body, validate_new=mcp._validate_save_text
        )

    status, res = send()
    assert (
        status == 201
        and res["experience"]["kind"] == "habit"
        and res["experience"]["scope"] == {"project": "demo"}
    )
    assert send()[1]["replayed"]
    assert habits.dashboard(conn, "alice", True)["active"][0]["origin"] == "explicit"
    assert not habits.dashboard(conn, "bob", True)["active"]
