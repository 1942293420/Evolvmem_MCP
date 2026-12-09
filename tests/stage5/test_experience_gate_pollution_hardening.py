"""Offline regression tests for experience_v2 pipeline & gate hardening (2026-12-09 blind audit)."""
from __future__ import annotations

import json
from pathlib import Path
import uuid

import psycopg
import pytest

from evolvmem.experience_v2.control.agent_identity import AgentAttribution
from evolvmem.experience_v2.control.reputation_policy import TrustedChannel
from evolvmem.experience_v2.gate.propose import ProposalService
from evolvmem.experience_v2.gate.rules import evaluate_l0_fields
from evolvmem.experience_v2.gate.value import (
    L2_JUDGE_SYSTEM_PROMPT,
    L2_PREDICT_SYSTEM_PROMPT,
    assess_value_cascade,
    run_l2_value_gate,
)
from evolvmem.experience_v2.llm_meter import estimate_tokens, scan_unmetered_llm_calls
from evolvmem.experience_v2.pipeline.events import parse_session_events
from evolvmem.experience_v2.pipeline.extract import (
    EXTRACT_SYSTEM_PROMPT,
    _clean_line,
    extract_moment,
)
from evolvmem.experience_v2.pipeline.history_reader import (
    HistoryRawRecord,
    HistorySession,
    HistorySessionSummary,
    InMemoryHistoryReader,
    scan_direct_sqlite_in_pipeline,
)
from evolvmem.experience_v2.pipeline.live_worker import configured_pipeline_models
from evolvmem.experience_v2.pipeline.moments import KeyMoment, _clip_tool_result, detect_key_moments
from evolvmem.experience_v2.schema import apply_experience_migrations
from evolvmem.experience_v2.writer import (
    ExperienceWriter,
    Op,
    TicketIssuer,
    scan_unauthorized_experience_notes_writes,
)
from tests.stage5.conftest import STAGE5_PG_PORT, STAGE5_PW_FILE


@pytest.fixture
def pg_hardening_migrated():
    pw = STAGE5_PW_FILE.read_text(encoding="utf-8").strip()
    dsn = f"host=127.0.0.1 port={STAGE5_PG_PORT} dbname=postgres user=postgres password={pw}"
    schema = f"s5hard_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        with psycopg.connect(dsn, options=f"-c search_path={schema},public") as conn:
            apply_experience_migrations(conn)
            yield conn, schema, dsn
    finally:
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def _session_from_rows(sid: str, rows: list[dict]) -> HistorySession:
    raw = ("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n").encode("utf-8")
    summary = HistorySessionSummary(
        session_id=sid,
        adapter="codex",
        source_format="codex-jsonl",
        project="demo-app",
        source_ref=f"archive:{sid}",
        library="regression",
        external_session_id=sid,
        created_at="2026-12-09T08:00:00Z",
        has_raw_bytes=True,
    )
    return HistorySession(summary=summary, records=(), raw_bytes=raw)


def test_moments_strips_harness_boilerplate_and_preserves_tail_traceback() -> None:
    noisy = (
        "InitializeDefaultDrives operation on the FileSystem provider failed.\n"
        "The tool's output was truncated due to being too long.\n"
        "You can find the full output in a file at file:///C:/Users/demo/.gemini/antigravity/brain/abc/.system_generated/steps/9/output.txt.\n"
        + ("DEBUG setup line\n" * 60)
        + "Traceback (most recent call last):\n"
        + "  File 'sync.py', line 88, in run\n"
        + "ValueError: OAuth refresh_token invalid_grant for site MLM"
    )
    clipped = _clip_tool_result(noisy, limit=640)
    assert "InitializeDefaultDrives" not in clipped
    assert ".system_generated/steps/" not in clipped
    assert "OAuth refresh_token invalid_grant for site MLM" in clipped


def test_moments_ignores_pure_harness_fumbles_without_code_edits() -> None:
    rows = [
        {"type": "session_meta", "payload": {"id": "fumble-only", "cwd": "/workspace/demo"}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "read_file", "arguments": json.dumps({"path": "a.py", "StartLine": 300, "EndLine": 200})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": json.dumps({"exit_code": 1, "stderr": "invalid line range: StartLine 300 is greater than EndLine 200"})}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c2", "name": "read_file", "arguments": json.dumps({"path": "a.py", "StartLine": 1, "EndLine": 200})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2", "output": json.dumps({"exit_code": 0, "stdout": "ok"})}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c3", "name": "exec_command", "arguments": json.dumps({"cmd": "git status"})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c3", "output": json.dumps({"exit_code": 1, "stderr": "fatal: not a git repository (or any of the parent directories): .git"})}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c4", "name": "exec_command", "arguments": json.dumps({"cmd": "Get-ChildItem -Name"})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c4", "output": json.dumps({"exit_code": 0, "stdout": "README.md"})}},
    ]
    parsed = parse_session_events(_session_from_rows("fumble-only", rows))
    moments = detect_key_moments(parsed)
    assert all(m.kind not in ("fail_to_success", "external_surprise") for m in moments)


def test_clean_line_marks_forced_overflow_instead_of_dangling_fragment() -> None:
    overlong = (
        "Windows 下跑 Playwright 浏览器脚本前先设 PLAYWRIGHT_MODULE 指向 "
        "C:\\demo\\.venv\\Lib\\site-packages\\playwright\\driver\\package\\index.js 与 "
        "CHROMIUM_EXECUTABLE 指向本机 Chrome 路径并执行 node --check 核验语法"
    )
    cleaned = _clean_line(overlong, 120, preserve_truncation_marker=True)
    assert len(cleaned) <= 120
    assert cleaned.endswith("…")

    v, rc, _ = evaluate_l0_fields({
        "category": "系统环境经验",
        "kind": "env_fact",
        "problem": "Windows 上运行 Playwright 脚本缺模块路径报错",
        "solution": "通过环境变量指定模块和浏览器路径后恢复正常。",
        "reusable_experience": cleaned,
    }, require_evidence=False)
    assert (v, rc) == ("reject", "weak_evidence")


@pytest.mark.parametrize(("desc", "payload", "expected"), [
    (
        "dangling_connector_tail",
        {
            "category": "系统环境经验", "kind": "env_fact",
            "problem": "Windows 下调用 CLI 找不到可执行文件",
            "solution": "使用完整绝对路径调用 .cmd 文件。",
            "reusable_experience": "Windows PowerShell 下调用 CLI 改用 C:\\demo\\node\\tool.cmd 完整路径加",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "dangling_cli_flag_tail",
        {
            "category": "系统环境经验", "kind": "procedure",
            "problem": "容器内执行迁移脚本失败",
            "solution": "经 ssh 后 docker exec 指定用户和工作目录执行。",
            "reusable_experience": "在该项目里跑 DB 迁移脚本，需经 ssh BatchMode 到主机再 docker exec -u colleague -w",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "unclosed_parenthesis_tail",
        {
            "category": "系统环境经验", "kind": "env_fact",
            "problem": "连接本地 MySQL 查询失败",
            "solution": "通过 read_default_file 指定配置文件连接。",
            "reusable_experience": "访问库时优先用 pymysql.connect(read_default_file='demo/.cnf', database='DEMO'",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "premise_only_without_rule",
        {
            "category": "系统环境经验", "kind": "pitfall",
            "problem": "浏览器扩展控制 Chrome 读取标签页报 fetch failed",
            "solution": "先重置 JS 内核再重新获取浏览器句柄并重建会话。",
            "reusable_experience": "适用前提：用扩展控制 Chrome 且 openTabs 报 fetch request failed",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "self_confessed_missing_root_cause",
        {
            "category": "系统环境经验", "kind": "pitfall",
            "problem": "运行脚本连续多次 exit=1 且 Traceback 被截断",
            "solution": "真实根因未在片段中暴露（Traceback 被截断），无法确认；连续失败时改为只读检查。",
            "reusable_experience": "同一命令连续失败超过 2 次时停止重试，改为只读检查缩小范围。",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "self_confessed_tool_fumble",
        {
            "category": "系统环境经验", "kind": "pitfall",
            "problem": "PowerShell 内嵌 Python 脚本前两次 exit=1 第三次成功",
            "solution": "说明前两次失败属工具调用手滑类问题，重试或换封装即可。",
            "reusable_experience": "PowerShell 内嵌脚本前次失败后次成功时先按封装转义重试。",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "hollow_placeholder_class_and_control",
        {
            "category": "前端经验", "kind": "decision",
            "problem": "用户列表页区分创始人行与普通行样式",
            "solution": "普通用户行禁用某class，仅创始人行使用该class；普通用户及某控件不得置为disabled。",
            "reusable_experience": "用户列表渲染时仅创始人行用专属class，普通用户保持非disabled。",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "hollow_placeholder_two_specified_apis",
        {
            "category": "前端经验", "kind": "procedure",
            "problem": "页面跳转前校验与刷新流程约定",
            "solution": "明确固定流程：跳转前必须同时调用两个指定接口并保持概览刷新。",
            "reusable_experience": "同一页面跳转前必须调用两个指定接口并保持弹窗打开。",
        },
        ("reject", "weak_evidence"),
    ),
    (
        "harness_noise_output_txt",
        {
            "category": "系统环境经验", "kind": "env_fact",
            "problem": "工具输出过长被截断如何取回完整内容",
            "solution": "工具输出落盘到 .system_generated/steps/12/output.txt，用 read_file 分段读取。",
            "reusable_experience": "输出截断时按提示路径分段读取 .system_generated/steps/<n>/output.txt。",
        },
        ("reject", "one_off_bug"),
    ),
    (
        "harness_noise_initialize_default_drives",
        {
            "category": "系统环境经验", "kind": "env_fact",
            "problem": "PowerShell 列目录出现 InitializeDefaultDrives 报错",
            "solution": "InitializeDefaultDrives 为非致命提供程序警告，忽略即可。",
            "reusable_experience": "PowerShell 出现 InitializeDefaultDrives 但 exit=0 时视为环境噪音。",
        },
        ("reject", "one_off_bug"),
    ),
    (
        "harness_noise_startline_endline",
        {
            "category": "系统环境经验", "kind": "pitfall",
            "problem": "并行读取文件时报 invalid line range",
            "solution": "读取文件时需保证 StartLine<=EndLine，避免行号写反。",
            "reusable_experience": "分段读文件必须确保 StartLine<=EndLine 且不超过总行数。",
        },
        ("reject", "one_off_bug"),
    ),
    (
        "valid_high_value_private_env_fact_ending_in_check",
        {
            "category": "系统环境经验", "kind": "pitfall",
            "problem": "服务端默认 SIGTERM 停服时后台整理租约未释放",
            "solution": "lan_runtime.close() 清理钩子仅在正常退出或 SIGINT 触发，SIGTERM 会跳过收尾；部署预检需显式校验租约与后台任务收敛并做状态核对",
            "reusable_experience": "服务清理仅绑 SIGINT 时，SIGTERM 停服会跳过收尾，部署预检必须单独核验租约已结束",
        },
        ("pass", None),
    ),
    (
        "valid_high_value_feishu_projection_limit",
        {
            "category": "系统环境经验", "kind": "pitfall",
            "problem": "执行器绑定飞书应用后无法获取应用名称，CLI 单独调用却正常",
            "solution": "官方接口返回约13.8万字符元数据被执行器3.3万字符上限截断致JSON解析失败；改为在CLI侧用--params投影仅输出app_name等三字段。",
            "reusable_experience": "调用返回大JSON的CLI遇执行器输出截断时，应在CLI侧用参数投影裁剪字段而非事后截断解析。",
        },
        ("pass", None),
    ),
])
def test_l0_blind_audit_regression_matrix(desc: str, payload: dict, expected: tuple[str, str | None]) -> None:
    verdict, reason, _detail = evaluate_l0_fields(payload, require_evidence=False)
    assert (verdict, reason) == expected, f"Case {desc} failed: got {(verdict, reason)}"


def test_prompts_within_600_tokens_and_invalid_category_skipped(pg_hardening_migrated) -> None:
    from evolvmem.experience_v2.gate.reconcile import L3_SYSTEM_PROMPT

    assert estimate_tokens(EXTRACT_SYSTEM_PROMPT) <= 600
    assert estimate_tokens(L2_PREDICT_SYSTEM_PROMPT) <= 600
    assert estimate_tokens(L2_JUDGE_SYSTEM_PROMPT) <= 600
    assert estimate_tokens(L3_SYSTEM_PROMPT) <= 600

    conn, *_ = pg_hardening_migrated
    moment = KeyMoment(
        moment_id="km_bad_cat",
        session_id="sess-cat",
        kind="fail_to_success",
        title="Bad category",
        event_range=(1, 2),
        snippet_text="user: test\ntool: err",
        snippet_tokens=10,
        evidence_pointers=({"session_id": "sess-cat", "source_ref": "archive:1", "event_range": [1, 2], "content_hash": "sha256:x"},),
        score=0.9,
    )
    res = extract_moment(
        conn,
        moment,
        model="deepseek-v4-flash",
        transport=lambda m, msgs, k: {
            "text": json.dumps({
                "skip_reason": "",
                "category": "未知杂项",
                "problem": "某接口返回异常",
                "solution": "修复了接口超时参数配置。",
                "reusable_experience": "配置接口时显式设定超时阈值。",
                "kind": "pitfall",
            }, ensure_ascii=False),
            "input_tokens": 50,
            "output_tokens": 40,
        },
        owner_id="owner-cat",
    )
    assert res.skipped is True
    assert res.skip_reason.startswith("invalid_category:")


def test_l2_propagates_one_off_bug_and_includes_reusable_in_judge_only(pg_hardening_migrated) -> None:
    conn, *_ = pg_hardening_migrated
    seen_blind: list[str] = []
    seen_judge: list[str] = []

    def mock_transport(model: str, messages: list[dict], max_output_tokens: int) -> dict:
        if "对比参考答案" in messages[0]["content"]:
            seen_judge.append(messages[1]["content"])
            return {
                "text": json.dumps({
                    "consistent": True,
                    "reason_code": "one_off_bug",
                    "confidence": 0.95,
                    "detail": "属于 PowerShell 三元运算符语法手滑，即使带路径也不应入库",
                }, ensure_ascii=False),
                "input_tokens": 90,
                "output_tokens": 30,
            }
        seen_blind.append(messages[1]["content"])
        return {"text": "改用 if/else 替代三元运算符", "input_tokens": 50, "output_tokens": 20}

    out = assess_value_cascade(
        conn,
        problem="PowerShell 探测 Python 路径脚本报 ParserError",
        solution="根因是 PowerShell 5.1 不支持 ? : 三元运算符，改为 if/else 即可。",
        reusable_experience="PowerShell 5.1 禁止使用 ? : 三元语法，改用 if/else。",
        scope={"os": "Windows"},
        flash_model="deepseek-v4-flash",
        strong_model="mimo-v2.6-flash",
        flash_transport=mock_transport,
        track="live",
        owner_id="owner-l2-fumble",
        proposal_uid="prop-l2-fumble",
        category="系统环境经验",
        kind="pitfall",
    )
    assert out.verdict == "reject"
    assert out.reason_code == "one_off_bug"
    assert "if/else" not in seen_blind[0]
    assert "参考可复用规则:" in seen_judge[0]


def test_l3_refines_holds_for_review_in_auto_mode_and_remediation_script_roundtrip(pg_hardening_migrated, monkeypatch) -> None:
    from evolvmem.experience_v2.gate.reconcile import run_l3_reconcile_gate
    from scripts.remediate_blind_audit_notes import apply_remediation_plan

    monkeypatch.delenv("EVOLVMEM_CATEGORY_GATES_ENABLED", raising=False)
    conn, *_ = pg_hardening_migrated
    secret = b"test-hardening-secret"
    issuer = TicketIssuer(secret, gate_id="test-hardening")
    writer = ExperienceWriter(secret)
    svc = ProposalService()

    def _seed(req: str, cat: str, prob: str, sol: str, reus: str) -> str:
        t = issuer.issue(proposal_uid=f"seed:{req}", decision_id=f"dec:{req}", lane="user_fast")
        return writer.apply(
            conn,
            t,
            Op(
                action="create", owner_id="owner-hard", actor_id="owner-hard", request_id=f"seed-{req}",
                category=cat, problem=prob, solution=sol, reusable_experience=reus,
                origin="manual", kind="pitfall", evidence=[{"library": "dev", "source": "archive:1"}],
            ),
        )["experience"]["id"]

    inc_id = _seed("inc", "系统环境经验", "Windows 调 lark-cli 报 SecurityError", "改用 lark-cli.cmd 调用。", "Windows 调用 lark-cli 统一用 lark-cli.cmd。")
    dup_id = _seed("dup", "系统环境经验", "PowerShell 直接调 lark-cli 退出码 1", "改用 & lark-cli.cmd 执行。", "PowerShell 调 lark-cli 加 .cmd 后缀。")
    junk_id = _seed("junk", "系统环境经验", "读取文件 StartLine 大于 EndLine 报错", "确保 StartLine<=EndLine。", "读文件必须 StartLine<=EndLine。")
    mis_id = _seed("mis", "系统环境经验", "WB 处置费扣款行数量为 0 的核算口径", "下载官方处置报告取 SKU 与数量。", "核查 WB 处置费必须以官方处置报告为准。")

    # L3 refines in auto mode should hold in review rather than spawning a duplicate active note
    attr = AgentAttribution(actor="owner-hard", agent_id="pipe", client="codex", model="deepseek-v4-flash")
    prop = svc.propose(
        conn,
        owner_id="owner-hard",
        actor_id="owner-hard",
        channel=TrustedChannel.CLI_HOOK,
        attribution=attr,
        body={
            "op": "add", "request_id": "cand-refines-hold", "category": "系统环境经验", "kind": "pitfall",
            "problem": "Windows 下 lark-cli 输出被更新提示污染",
            "solution": "用 lark-cli.cmd 并设 NO_UPDATE_NOTIFIER=1。",
            "reusable_experience": "Windows 调 lark-cli.cmd 前置 NO_UPDATE_NOTIFIER=1。",
            "evidence": [{"library": "dev", "source": "archive:2", "event": 1}],
            "source_track": "live", "session_id": "sess-ref",
        },
        source_kind="pipeline",
    )
    out = run_l3_reconcile_gate(
        conn,
        prop["uid"],
        judge_model="mimo-v2.6-flash",
        judge_transport=lambda m, msgs, k: {
            "text": json.dumps({"relation": "refines", "target_note_id": inc_id, "confidence": 0.95, "reason": "补充环境变量"}, ensure_ascii=False),
            "input_tokens": 90,
            "output_tokens": 30,
        },
        writer=writer,
        ticket_issuer=issuer,
        gate_mode="auto",
    )
    assert out["relation"] == "refines"
    assert out["new_note_id"] is None
    assert conn.execute("SELECT state FROM experience_proposals WHERE uid = %s", (prop["uid"],)).fetchone()[0] == "review"

    # Remediation script dry-run then apply
    manifest = [
        {"op": "retire", "note_id": junk_id, "reason": "tool_fumble"},
        {"op": "merge_retire", "note_id": dup_id, "into_note_id": inc_id, "reason": "dup_lark_cmd"},
        {"op": "reclassify", "note_id": mis_id, "category": "业务经验", "reason": "biz_rule"},
    ]
    dry = apply_remediation_plan(conn, owner_id="owner-hard", actions=manifest, writer=writer, ticket_issuer=issuer, apply=False)
    assert dry["mode"] == "dry_run" and dry["matched"] == 3
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (junk_id,)).fetchone()[0] == "active"

    applied = apply_remediation_plan(conn, owner_id="owner-hard", actions=manifest, writer=writer, ticket_issuer=issuer, apply=True, batch_tag="test-rem")
    assert applied["mode"] == "apply" and applied["by_op"] == {"retire": 1, "merge_retire": 1, "reclassify": 1}
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (junk_id,)).fetchone()[0] == "retired"
    assert conn.execute("SELECT status FROM experience_notes WHERE id = %s", (dup_id,)).fetchone()[0] == "retired"
    assert conn.execute("SELECT occurrence_count FROM experience_notes WHERE id = %s", (inc_id,)).fetchone()[0] == 2
    assert conn.execute("SELECT category FROM experience_notes WHERE id = %s", (mis_id,)).fetchone()[0] == "业务经验"

    assert scan_unauthorized_experience_notes_writes(Path(".")) == []
    assert scan_unmetered_llm_calls(Path("evolvmem/experience_v2")) == []
    assert scan_direct_sqlite_in_pipeline(Path("evolvmem/experience_v2/pipeline")) == []


def test_configured_pipeline_models_env_override_and_distinct_judge(monkeypatch) -> None:
    monkeypatch.delenv("EVOLVMEM_EXP_FLASH_MODEL", raising=False)
    monkeypatch.delenv("EVOLVMEM_EXP_STRONG_MODEL", raising=False)
    monkeypatch.delenv("EVOLVMEM_EXP_JUDGE_MODEL", raising=False)
    assert configured_pipeline_models() == ("deepseek-chat", "deepseek-chat", "deepseek-reasoner")

    monkeypatch.setenv("EVOLVMEM_EXP_FLASH_MODEL", "deepseek-chat")
    monkeypatch.setenv("EVOLVMEM_EXP_STRONG_MODEL", "deepseek-chat")
    monkeypatch.setenv("EVOLVMEM_EXP_JUDGE_MODEL", "deepseek-chat")
    # Guard prevents self-judging collision (proposer == judge)
    assert configured_pipeline_models() == ("deepseek-chat", "deepseek-chat", "deepseek-reasoner")

    monkeypatch.setenv("EVOLVMEM_EXP_FLASH_MODEL", "deepseek-v4-flash")
    monkeypatch.setenv("EVOLVMEM_EXP_STRONG_MODEL", "mimo-v2.6-flash")
    monkeypatch.setenv("EVOLVMEM_EXP_JUDGE_MODEL", "mimo-v2.6-flash")
    assert configured_pipeline_models() == ("deepseek-v4-flash", "mimo-v2.6-flash", "mimo-v2.6-flash")
