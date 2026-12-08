"""TDD tests for Stage 3 Task 3.7: L3 6-relation reconciliation, challenger probation & misbelief."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from evolvmem.experience_v2.control.agent_identity import AgentAttribution
from evolvmem.experience_v2.control.reputation_policy import TrustedChannel
from evolvmem.experience_v2.gate.propose import ProposalService
from evolvmem.experience_v2.gate.rules import L0_LIMITS
from evolvmem.experience_v2.llm_meter import estimate_tokens, scan_unmetered_llm_calls
from evolvmem.experience_v2.pipeline.history_reader import scan_direct_sqlite_in_pipeline
from evolvmem.experience_v2.writer import (
    ExperienceWriter,
    Op,
    TicketIssuer,
    scan_unauthorized_experience_notes_writes,
)


def _seed_incumbent(conn, issuer: TicketIssuer, writer: ExperienceWriter, *, req_id: str, problem: str, solution: str, reusable: str, importance: int = 5, pinned: bool = False) -> str:
    svc = ProposalService()
    attr = AgentAttribution(actor="owner-37", agent_id="seed", client="codex", model="seed-model")
    prop = svc.propose(
        conn,
        owner_id="owner-37",
        actor_id="owner-37",
        channel=TrustedChannel.WEB_HUMAN,
        attribution=attr,
        body={
            "op": "add",
            "request_id": f"seed-inc-{req_id}",
            "category": "系统环境经验",
            "kind": "env_fact",
            "problem": problem,
            "solution": solution,
            "reusable_experience": reusable,
            "evidence": [{"library": "dev", "source": "archive:1", "event": 1}],
            "importance": importance,
            "pinned": pinned,
        },
        source_kind="pipeline",
    )
    dec_id = f"dec-seed-{req_id}"
    with conn.transaction():
        conn.execute(
            "INSERT INTO proposal_decisions(decision_id, proposal_uid, layer, verdict, confidence, judge_model, detail) VALUES (%s, %s, 'L0', 'pass', 1.0, 'seed', 'ok')",
            (dec_id, prop["uid"]),
        )
        res = writer.apply(
            conn,
            issuer.issue(proposal_uid=prop["uid"], decision_id=dec_id, lane="gated"),
            Op(
                action="create",
                owner_id="owner-37",
                actor_id="owner-37",
                request_id=f"note-{req_id}",
                category="系统环境经验",
                problem=problem,
                solution=solution,
                reusable_experience=reusable,
                origin="pipeline",
                kind="env_fact",
                evidence=[{"library": "dev", "source": "archive:1", "event": 1}],
                importance=importance,
                pinned=pinned,
            ),
        )
    return res["experience"]["id"]


def _propose_candidate(conn, *, req_id: str, problem: str, solution: str, reusable: str, model: str = "deepseek-v4-flash", scope: dict | None = None, importance: int | None = None) -> str:
    svc = ProposalService()
    attr = AgentAttribution(actor="owner-37", agent_id="pipe", client="codex", model=model)
    body = {
        "op": "add",
        "request_id": f"cand-req-{req_id}",
        "category": "系统环境经验",
        "kind": "env_fact",
        "problem": problem,
        "solution": solution,
        "reusable_experience": reusable,
        "scope": scope or {},
        "evidence": [{"library": "dev", "source": "archive:2", "event": 1}],
        "source_track": "live",
        "session_id": f"sess-{req_id}",
    }
    if importance is not None:
        body["importance"] = importance
    channel = TrustedChannel.WEB_HUMAN if (importance is not None and importance >= 8) else TrustedChannel.CLI_HOOK
    prop = svc.propose(
        conn,
        owner_id="owner-37",
        actor_id="owner-37",
        channel=channel,
        attribution=attr,
        body=body,
        source_kind="pipeline",
    )
    return prop["uid"]


def test_self_judging_forbidden_and_prompt_limit(pg_s3_migrated) -> None:
    from evolvmem.experience_v2.gate.reconcile import (
        L3_SYSTEM_PROMPT,
        RELATIONS,
        SelfJudgingForbiddenError,
        run_l3_reconcile_gate,
    )

    conn, *_ = pg_s3_migrated
    assert set(RELATIONS) == {"duplicate", "refines", "scope_split", "outdated", "refuted", "contested"}
    assert estimate_tokens(L3_SYSTEM_PROMPT) <= 600

    secret = b"test-secret-37"
    issuer = TicketIssuer(secret, gate_id="L3_reconcile")
    writer = ExperienceWriter(secret)
    _seed_incumbent(conn, issuer, writer, req_id="sj", problem="PG连接池超时设置问题", solution="保持 idle_timeout 低于服务端阈值", reusable="连接池超时应小于服务端空闲断开时间")
    uid = _propose_candidate(conn, req_id="cand-sj", model="mimo-v2.6-flash", problem="PG连接池空闲断连报错", solution="连接超时需设置短于网关空闲超时时间", reusable="客户端空闲阈值须短于网关断开窗口")

    with pytest.raises(SelfJudgingForbiddenError):
        run_l3_reconcile_gate(
            conn,
            uid,
            judge_model="mimo-v2.6-flash",
            judge_transport=lambda m, msgs, k: {"text": "{}"},
            writer=writer,
            ticket_issuer=issuer,
            gate_mode="auto",
        )


def test_all_six_relations_and_refuted_misbelief_without_physical_delete(pg_s3_migrated) -> None:
    from evolvmem.experience_v2.gate.reconcile import run_l3_reconcile_gate

    conn, *_ = pg_s3_migrated
    secret = b"test-secret-37"
    issuer = TicketIssuer(secret, gate_id="L3_reconcile")
    writer = ExperienceWriter(secret)

    scenarios = [
        ("duplicate", {}),
        ("refines", {}),
        ("scope_split", {"incumbent_scope": {"os": "Linux"}, "challenger_scope": {"os": "Windows"}}),
        ("outdated", {}),
        (
            "refuted",
            {
                "misbelief_problem": "误把页面采集失败当成HTTP通道故障",
                "misbelief_solution": "排查先看标签页后台挂起而非立即切换HTTP通道",
                "misbelief_reusable": "看到通道异常先排宿主挂起，勿轻易判定传输失败",
                "misbelief_text": "此前误以为是HTTP provider损坏，实际为标签页后台节流",
            },
        ),
        ("contested", {}),
    ]

    for rel, extra in scenarios:
        inc_id = _seed_incumbent(
            conn,
            issuer,
            writer,
            req_id=f"inc-{rel}",
            problem=f"{rel} 场景初始问题说明",
            solution=f"{rel} 场景初始标准方案说明",
            reusable=f"{rel} 场景初始可复用经验说明",
            importance=5,
            pinned=False,
        )
        prop_uid = _propose_candidate(
            conn,
            req_id=f"prop-{rel}",
            problem=f"{rel} 场景新发现触发条件",
            solution=f"{rel} 场景更新后验证结论与做法",
            reusable=f"{rel} 场景更新后可复用工程原则",
            model="deepseek-v4-flash",
            scope={"os": "Windows"},
        )
        count_before = conn.execute("SELECT COUNT(*) FROM experience_notes").fetchone()[0]

        def transport(m, msgs, k, _rel=rel, _inc=inc_id, _extra=extra):
            payload = {"relation": _rel, "target_note_id": _inc, "confidence": 0.9, "reason": f"判定为 {_rel}"}
            payload.update(_extra)
            return {"text": json.dumps(payload, ensure_ascii=False), "input_tokens": 120, "output_tokens": 45}

        out = run_l3_reconcile_gate(
            conn,
            prop_uid,
            judge_model="mimo-v2.6-flash",
            judge_transport=transport,
            writer=writer,
            ticket_issuer=issuer,
            gate_mode="auto",
        )
        assert out["relation"] == rel
        count_after = conn.execute("SELECT COUNT(*) FROM experience_notes").fetchone()[0]
        assert count_after >= count_before  # zero physical delete

        rel_row = conn.execute(
            "SELECT relation, to_uid FROM experience_relations WHERE owner_id = 'owner-37' AND proposal_uid = %s ORDER BY relation_id DESC LIMIT 1",
            (prop_uid,),
        ).fetchone()
        assert rel_row == (rel, inc_id)

        inc_row = conn.execute("SELECT status, deleted_at, scope FROM experience_notes WHERE id = %s", (inc_id,)).fetchone()
        assert inc_row[1] is None  # never physically soft/hard deleted in outdated/refuted
        if rel in ("outdated", "refuted"):
            assert inc_row[0] == "retired"
        elif rel == "contested":
            assert inc_row[0] == "contested"
        elif rel == "scope_split":
            assert inc_row[2].get("os") == "Linux"

        if rel == "refuted":
            mis_prop = conn.execute(
                "SELECT kind, problem, solution, reusable_experience, misbelief FROM experience_proposals WHERE request_id = %s",
                (f"l3-misbelief:{prop_uid}",),
            ).fetchone()
            assert mis_prop is not None
            assert mis_prop[0] == "pitfall"
            assert 0 < len(mis_prop[1]) <= L0_LIMITS["problem"]
            assert 0 < len(mis_prop[2]) <= L0_LIMITS["solution"]
            assert 0 < len(mis_prop[3]) <= L0_LIMITS["reusable_experience"]
            assert 0 < len(mis_prop[4]) <= L0_LIMITS["misbelief"]


def test_challenger_probation_promote_and_auto_rollback_and_guards(pg_s3_migrated) -> None:
    from evolvmem.experience_v2.gate.reconcile import record_challenger_outcome, run_l3_reconcile_gate

    conn, *_ = pg_s3_migrated
    secret = b"test-secret-37"
    issuer = TicketIssuer(secret, gate_id="L3_reconcile")
    writer = ExperienceWriter(secret)

    # 1) High-importance incumbent -> challenger probation -> 2 successes promote it
    inc_prom = _seed_incumbent(conn, issuer, writer, req_id="prom", problem="高权重规则1问题", solution="高权重旧方案1", reusable="高权重旧经验1", importance=9)
    uid_prom = _propose_candidate(conn, req_id="cand-prom", problem="高权重替换新问题1", solution="高权重新验证方案1", reusable="高权重新验证经验1")
    out1 = run_l3_reconcile_gate(
        conn,
        uid_prom,
        judge_model="mimo-v2.6-flash",
        judge_transport=lambda m, msgs, k: {"text": json.dumps({"relation": "outdated", "target_note_id": inc_prom, "confidence": 0.9, "reason": "版本演进"}), "input_tokens": 100, "output_tokens": 30},
        writer=writer,
        ticket_issuer=issuer,
        gate_mode="auto",
        required_successes=2,
    )
    ch_id_1 = out1["new_note_id"]
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (ch_id_1,)).fetchone()[0] == "challenger"
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (inc_prom,)).fetchone()[0] == "active"

    r1 = record_challenger_outcome(conn, owner_id="owner-37", challenger_note_id=ch_id_1, succeeded=True, writer=writer, ticket_issuer=issuer)
    assert r1["trial_status"] == "trial"
    r2 = record_challenger_outcome(conn, owner_id="owner-37", challenger_note_id=ch_id_1, succeeded=True, writer=writer, ticket_issuer=issuer)
    assert r2["trial_status"] == "promoted"
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (ch_id_1,)).fetchone()[0] == "active"
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (inc_prom,)).fetchone()[0] == "retired"

    # 2) Pinned incumbent -> challenger probation -> 1 failure auto-rolls back
    inc_rb = _seed_incumbent(conn, issuer, writer, req_id="rb", problem="Pinned核心约束问题", solution="Pinned旧做法", reusable="Pinned旧原则", pinned=True)
    uid_rb = _propose_candidate(conn, req_id="cand-rb", problem="Pinned替代尝试问题", solution="Pinned替代做法", reusable="Pinned替代原则")
    out2 = run_l3_reconcile_gate(
        conn,
        uid_rb,
        judge_model="mimo-v2.6-flash",
        judge_transport=lambda m, msgs, k: {"text": json.dumps({"relation": "outdated", "target_note_id": inc_rb, "confidence": 0.9, "reason": "尝试替换"}), "input_tokens": 100, "output_tokens": 30},
        writer=writer,
        ticket_issuer=issuer,
        gate_mode="auto",
        required_successes=2,
    )
    ch_id_2 = out2["new_note_id"]
    rb_res = record_challenger_outcome(conn, owner_id="owner-37", challenger_note_id=ch_id_2, succeeded=False, writer=writer, ticket_issuer=issuer)
    assert rb_res["trial_status"] == "rolled_back"
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (ch_id_2,)).fetchone()[0] == "retired"
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (inc_rb,)).fetchone()[0] == "active"

    assert scan_unauthorized_experience_notes_writes(Path(".")) == []
    assert scan_unmetered_llm_calls(Path("evolvmem/experience_v2")) == []
    assert scan_direct_sqlite_in_pipeline(Path("evolvmem/experience_v2/pipeline")) == []


def test_l3_allows_none_novel_without_forcing_unrelated_link(pg_s3_migrated) -> None:
    from evolvmem.experience_v2.gate.reconcile import assess_l3_shadow, run_l3_reconcile_gate

    conn, *_ = pg_s3_migrated
    secret = b"test-secret-37"
    issuer = TicketIssuer(secret, gate_id="L3_reconcile")
    writer = ExperienceWriter(secret)
    _seed_incumbent(
        conn, issuer, writer, req_id="unrelated",
        problem="旧桌面控件需用快捷键打开", solution="按 ctrl+comma 打开设置面板",
        reusable="优先快捷键触发桌面菜单",
    )

    shadow_out = assess_l3_shadow(
        conn,
        owner_id="owner-37",
        proposer_model="deepseek-v4-flash",
        judge_model="mimo-v2.6-flash",
        judge_transport=lambda m, msgs, k: {
            "text": json.dumps({"relation": "none", "target_note_id": "", "confidence": 0.92, "reason": "完全独立的新主题"}),
            "input_tokens": 90,
            "output_tokens": 25,
        },
        problem="在线多维表需先锁定 revision",
        solution="取数前先比对 table revision diff 再计算",
        reusable_experience="在线协作表取数须校验 revision 增量",
        category="系统环境经验",
    )
    assert shadow_out["relation"] is None
    assert shadow_out["target_note_id"] is None
    assert shadow_out["incumbent"] is None

    prop_uid = _propose_candidate(
        conn, req_id="cand-novel",
        problem="在线多维表需先锁定 revision",
        solution="取数前先比对 table revision diff 再计算",
        reusable="在线协作表取数须校验 revision 增量",
    )
    rel_count_before = conn.execute("SELECT COUNT(*) FROM experience_relations").fetchone()[0]
    gate_out = run_l3_reconcile_gate(
        conn, prop_uid, judge_model="mimo-v2.6-flash",
        judge_transport=lambda m, msgs, k: {
            "text": json.dumps({"relation": "none", "target_note_id": "", "confidence": 0.91, "reason": "独立新经验"}),
            "input_tokens": 85,
            "output_tokens": 22,
        },
        writer=writer, ticket_issuer=issuer, gate_mode="auto",
    )
    assert gate_out["verdict"] == "pass"
    assert gate_out["relation"] is None
    assert gate_out["new_note_id"] is not None
    assert conn.execute("SELECT COUNT(*) FROM experience_relations").fetchone()[0] == rel_count_before


def test_l3_auto_admit_confidence_floor_and_protected_proposal(pg_s3_migrated, monkeypatch) -> None:
    from evolvmem.experience_v2.gate.reconcile import run_l3_reconcile_gate

    monkeypatch.delenv("EVOLVMEM_CATEGORY_GATES_ENABLED", raising=False)
    monkeypatch.delenv("EVOLVMEM_AUTO_ADMIT_MIN_CONFIDENCE", raising=False)

    conn, *_ = pg_s3_migrated
    secret = b"test-secret-37"
    issuer = TicketIssuer(secret, gate_id="L3_reconcile")
    writer = ExperienceWriter(secret)
    _seed_incumbent(
        conn, issuer, writer, req_id="floor-inc",
        problem="旧配置项路径约定", solution="读取 ~/.config/app.json", reusable="先核对配置文件路径",
    )

    def _judge(conf: float):
        return lambda m, msgs, k: {
            "text": json.dumps({"relation": "none", "target_note_id": "", "confidence": conf, "reason": f"conf={conf}"}),
            "input_tokens": 80, "output_tokens": 20,
        }

    # 1) 0.85 < default 0.90 -> held in review with low_confidence, no note created
    uid_low = _propose_candidate(
        conn, req_id="floor-low",
        problem="部署时环境变量未加载导致启动失败",
        solution="检查 systemd drop-in 中 Environment 行并执行 daemon-reload",
        reusable="修改 systemd 环境变量后必须 daemon-reload 再重启",
    )
    out_low = run_l3_reconcile_gate(
        conn, uid_low, judge_model="mimo-v2.6-flash", judge_transport=_judge(0.85),
        writer=writer, ticket_issuer=issuer, gate_mode="auto",
    )
    assert out_low["new_note_id"] is None
    assert conn.execute("SELECT state FROM experience_proposals WHERE uid = %s", (uid_low,)).fetchone()[0] == "review"
    meta_low = conn.execute(
        "SELECT meta_json FROM proposal_decisions WHERE decision_id = %s", (out_low["decision_id"],)
    ).fetchone()[0]
    assert meta_low["held_for_auto_review"] == "low_confidence"

    # 2) 0.95 >= default 0.90 -> accepted and note created
    uid_high = _propose_candidate(
        conn, req_id="floor-high",
        problem="Windows 下 PowerShell 管道传 UTF-8 脚本带 BOM 导致 bash 报错",
        solution="先将脚本文本 base64 编码后通过 ssh 解码执行",
        reusable="跨 Windows/Linux 传远程脚本一律用 base64 避免 BOM 和引号转义",
    )
    out_high = run_l3_reconcile_gate(
        conn, uid_high, judge_model="mimo-v2.6-flash", judge_transport=_judge(0.95),
        writer=writer, ticket_issuer=issuer, gate_mode="auto",
    )
    assert out_high["new_note_id"] is not None
    assert conn.execute("SELECT state FROM experience_proposals WHERE uid = %s", (uid_high,)).fetchone()[0] == "accepted"

    # 3) EVOLVMEM_AUTO_ADMIT_MIN_CONFIDENCE=0.8 lets 0.85 auto-admit
    monkeypatch.setenv("EVOLVMEM_AUTO_ADMIT_MIN_CONFIDENCE", "0.8")
    uid_env = _propose_candidate(
        conn, req_id="floor-env",
        problem="日志轮转后进程仍写已删除句柄导致磁盘占满",
        solution="使用 copytruncate 或通知进程 reopen 日志文件",
        reusable="配置 logrotate 时确认服务是否支持 reload，否则用 copytruncate",
    )
    out_env = run_l3_reconcile_gate(
        conn, uid_env, judge_model="mimo-v2.6-flash", judge_transport=_judge(0.85),
        writer=writer, ticket_issuer=issuer, gate_mode="auto",
    )
    assert out_env["new_note_id"] is not None
    assert conn.execute("SELECT state FROM experience_proposals WHERE uid = %s", (uid_env,)).fetchone()[0] == "accepted"

    # 4) Protected proposal (importance=9) with 0.95 is still held for review
    monkeypatch.delenv("EVOLVMEM_AUTO_ADMIT_MIN_CONFIDENCE", raising=False)
    uid_prot = _propose_candidate(
        conn, req_id="floor-prot",
        problem="核心生产数据库迁移前必须双备份并做只读演练",
        solution="先在独立库完成迁移校验并留存快照后再切换流量",
        reusable="生产数据库变更必须先留快照并在独立库演练通过",
        importance=9,
    )
    out_prot = run_l3_reconcile_gate(
        conn, uid_prot, judge_model="mimo-v2.6-flash", judge_transport=_judge(0.95),
        writer=writer, ticket_issuer=issuer, gate_mode="auto",
    )
    assert out_prot["new_note_id"] is None
    assert conn.execute("SELECT state FROM experience_proposals WHERE uid = %s", (uid_prot,)).fetchone()[0] == "review"
    meta_prot = conn.execute(
        "SELECT meta_json FROM proposal_decisions WHERE decision_id = %s", (out_prot["decision_id"],)
    ).fetchone()[0]
    assert meta_prot["held_for_auto_review"] == "protected"
