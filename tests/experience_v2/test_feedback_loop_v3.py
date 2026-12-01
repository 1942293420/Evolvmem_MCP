from datetime import datetime, timezone
import hashlib
import json
import time
from types import SimpleNamespace
from uuid import uuid4

from tests.experience_v2.test_hybrid_search import db, seed
from evolvmem.experience_v2 import mcp_tools, outcome_rules as rules, outcome_worker as worker
from evolvmem.experience_v2.control.agent_identity import AgentAttribution
from evolvmem.experience_v2.pitfall_trigger import auto_bind_pitfall_events, recall_pitfall
from evolvmem.pitfall_hook import error_signature


AT = datetime(2026, 11, 20, 8, 0, 3, tzinfo=timezone.utc)


def _cmd_pair(sec, rc, cmd, cid="c1"):
    return [
        dict(
            timestamp=f"2026-11-20T08:00:{sec:02}Z",
            type="response_item",
            payload=dict(type="function_call", name="exec_command", call_id=cid, arguments=json.dumps({"cmd": cmd})),
        ),
        dict(
            timestamp=f"2026-11-20T08:00:{sec+1:02}Z",
            type="response_item",
            payload=dict(type="function_call_output", call_id=cid, output=f"Exit code: {rc}\nWall time: 0.1s\nOutput:\nok"),
        ),
    ]


def _turn(kind, sec):
    return dict(timestamp=f"2026-11-20T08:00:{sec:02}Z", type="event_msg", payload=dict(type=kind))


def test_tier2_signature_extraction_and_suppression():
    sigs = rules.extract_experience_signatures(
        "检查 EVOLVMEM_EXPERIENCE_PG_CONFIG 时连接 retrieval_impressions 超时",
        "使用 `docker exec evolvmem-pg-prod` 执行 `scripts/deploy_runtime_bundle.py --full-rescan`\n不要使用 `bad_legacy_tool`",
    )
    assert "sig:env:EVOLVMEM_EXPERIENCE_PG_CONFIG" in sigs
    assert "sig:ident:retrieval_impressions" in sigs
    assert "sig:cmd:docker exec" in sigs
    assert "sig:path:scripts/deploy_runtime_bundle.py" in sigs
    assert "sig:flag:--full-rescan" in sigs
    assert "sig:ident:bad_legacy_tool" not in sigs


def test_tier2_outcome_matching_and_sibling_isolation():
    sigs_a = tuple(rules.extract_experience_signatures("修复", "运行 `docker exec prod_box` 并检查 `--full-rescan`"))
    sigs_b = tuple(rules.extract_experience_signatures("修复", "运行 `systemctl --user` 并检查 `other_script_name`"))
    exp_a = rules.Exposure("tok-a", "note-a", AT, (), signatures=sigs_a)
    exp_b = rules.Exposure("tok-b", "note-b", AT, (), signatures=sigs_b)
    rows = [
        _turn("task_started", 0),
        *_cmd_pair(5, 0, "docker exec prod_box --full-rescan", "c1"),
        _turn("task_complete", 9),
    ]
    out = rules.attribute(rows, "codex-jsonl", [exp_a, exp_b])
    assert (out["tok-a"]["adoption"], out["tok-a"]["outcome"], out["tok-a"]["reason"]) == (
        "used", "success", "rule_signature_matched_succeeded"
    )
    assert out["tok-b"]["adoption"] == "unknown"


def test_explicit_feedback_report_promotes_updates_use_count_and_resists_worker(db, monkeypatch):
    seed(db, "exp-ozon-1", problem="Ozon结算口", solution="使用 `scripts/check_ozon.py`")
    did = str(uuid4())
    db.execute(
        """INSERT INTO retrieval_impressions
               (owner_id,item_uid,session_id,channel,delivery_id,recipient_id,project,delivery_state)
           VALUES ('alice','exp-ozon-1','chat-ozon','mcp',%s::uuid,'alice','ozon','offered')""",
        (did,),
    )
    settings = SimpleNamespace(ticket_secret=b"secret")
    from contextlib import contextmanager
    @contextmanager
    def _open_conn(_settings, role="coordinator"):
        yield db
    monkeypatch.setattr(mcp_tools, "open_experience_conn", _open_conn)
    monkeypatch.setattr(mcp_tools, "load_policy", lambda: SimpleNamespace(valid=True, experience_v2_enabled=True))
    res = mcp_tools.call_experience_v2_tool(
        "experience_feedback_report",
        {"session_id": "chat-ozon", "delivery_id": did, "adoption": "used", "outcome": "success", "note": "命中可用"},
        owner_id="alice",
        actor_id="alice",
        attribution=AgentAttribution(actor="alice", agent_id="codex-test", client="codex", model="test"),
        settings=settings,
    )

    assert res["ok"] and res["confidence_updated"]
    row = db.execute(
        "SELECT confidence_a, confidence_b, use_count, last_used_at IS NOT NULL FROM experience_notes WHERE id='exp-ozon-1'"
    ).fetchone()
    assert tuple(row) == (2.0, 1.0, 1, True)
    imp = db.execute(
        "SELECT delivery_state, outcome_check_status, usage_result->>'reason' FROM retrieval_impressions WHERE delivery_id=%s::uuid",
        (did,),
    ).fetchone()
    assert imp == ("delivered", "reported", "agent_explicit_report")

    # outcome_worker must ignore/preserve explicit reports even if due.
    db.execute("UPDATE retrieval_impressions SET outcome_due=now()-interval '1 minute' WHERE delivery_id=%s::uuid", (did,))
    src = SimpleNamespace(head=lambda *_: None)
    assert worker.process_one(db, src) is False
    imp2 = db.execute(
        "SELECT usage_result->>'reason', usage_result->>'outcome' FROM retrieval_impressions WHERE delivery_id=%s::uuid",
        (did,),
    ).fetchone()
    assert imp2 == ("agent_explicit_report", "success")


def test_auto_bind_pitfall_events_links_unbound_failures(db):
    msg = "ModuleNotFoundError: No module named 'tomlkit'"
    sig = error_signature(msg)
    db.execute(
        """INSERT INTO experience_notes
               (id,owner_id,category,kind,problem,solution,reusable_experience,scope,status)
           VALUES ('pit-1','alice','系统环境经验','pitfall',%s,'安装锁定版本 tomlkit','按锁安装',%s::jsonb,'active')""",
        (msg, json.dumps({"project": "evolvmem"})),
    )
    ekey = "e" * 64
    db.execute(
        """INSERT INTO experience_pitfall_events(owner_id,project,session_id,event_key,signature)
           VALUES ('alice','evolvmem','sess-1',%s,%s)""",
        (ekey, sig),
    )
    res = auto_bind_pitfall_events(db, "alice")
    assert res == {"checked": 1, "bound": 1}
    recalled = recall_pitfall(
        db, owner_id="alice", authorized_owner_ids=["alice"], project="evolvmem",
        constraints={}, session_id="sess-2", agent_client="codex", model="",
        signature=sig, event_key="f" * 64, deadline=time.monotonic() + 1.8,
    )
    assert [r["id"] for r in recalled["results"]] == ["pit-1"]
