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


def test_explicit_feedback_updates_use_count_without_a_verified_vote(db, monkeypatch):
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

    assert res["ok"] and res["usage_updated"] and not res["confidence_updated"]
    row = db.execute(
        "SELECT confidence_a, confidence_b, use_count, last_used_at IS NOT NULL FROM experience_notes WHERE id='exp-ozon-1'"
    ).fetchone()
    assert tuple(row) == (1.0, 1.0, 1, True)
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


def test_agent_reports_do_not_displace_archive_corrections_or_owner_feedback(db):
    from evolvmem.experience_v2 import confidence
    from tests.experience_v2.test_outcome_rules import AT as stamp, CMD, NOTE, row, command
    from psycopg.types.json import Jsonb
    seed(db,NOTE,solution=CMD)
    did=str(uuid4())
    db.execute("""INSERT INTO retrieval_impressions
        (owner_id,item_uid,session_id,channel,delivery_id,recipient_id,project,delivery_state,
        delivery_evidence,delivered_at,outcome_due,outcome_command_keys)
        VALUES ('alice',%s,'chat','prompt-submit',%s,'alice','demo','delivered','hook_output_written',%s,now(),%s)""",
        (NOTE,did,stamp,rules.command_keys(CMD)))
    def report():
        return mcp_tools._handle_feedback_report(db,settings=SimpleNamespace(ticket_secret=b"secret"),
            owner_id="alice",actor_id="alice",attribution=None,
            args=dict(session_id='chat',delivery_id=did,adoption='used',outcome='success'))
    def result():
        return db.execute("SELECT usage_result FROM retrieval_impressions WHERE delivery_id=%s",(did,)).fetchone()[0]
    report()
    assert confidence.posterior(db,"alice",NOTE)==(1,1,None)
    archive=[dict(type="session_meta",payload={"id":"chat"}),row(0,"task_started"),*command(4,1),row(7,"task_complete")]
    raw=b"".join((json.dumps(r)+"\n").encode() for r in archive)
    source=SimpleNamespace(head=lambda *_:(17,'device','codex-jsonl',hashlib.sha256(raw).hexdigest(),'ref'),read=lambda _:raw)
    assert worker.process_one(db,source)
    for _ in range(2):
        assert result()["outcome"]=="failure" and result()["agent_report"]["outcome"]=="success"
        assert confidence.posterior(db,"alice",NOTE)[:2]==(1,2)
        report()
    manual=dict(reason="owner_manual_feedback",adoption="not_used",outcome="unknown",evidence=[dict(kind='owner_manual')])
    db.execute("UPDATE retrieval_impressions SET usage_result=%s,outcome_check_status='manual_verified' WHERE delivery_id=%s",(Jsonb(manual),did))
    report()
    assert result()["adoption"]=="not_used" and result()["reason"]=="owner_manual_feedback"
    assert confidence.posterior(db,"alice",NOTE)==(1,1,None)


def test_tool_signatures_and_self_reports_alone_never_make_handbook_or_sleep(db):
    from evolvmem.experience_v2 import confidence, handbook
    from psycopg.types.json import Jsonb
    seed(db,"example",scope={"project":"demo"})
    for n, verdict in enumerate(("success","success","success","failure","failure","failure","failure","failure")):
        report=dict(adoption="used",outcome=verdict,reason="agent_explicit_report",evidence=[dict(kind="agent_report")])
        if n<3:
            report.update(reason='rule_signature_matched_succeeded',source=dict(archive_id=n+1,sha256='b'*64),
                          evidence=[dict(kind="call",line=1),dict(kind="result",line=2)])
        db.execute("""INSERT INTO retrieval_impressions
            (owner_id,item_uid,session_id,channel,delivery_id,recipient_id,project,delivery_state,delivered_at,usage_result)
            VALUES ('alice','example',%s,'prompt-submit',%s,'alice','demo','delivered',now(),%s)""",
            (str(n),uuid4(),Jsonb(report)))
    assert not handbook.eligible_sources(db,"alice","demo")
    confidence.refresh_note(db,b"secret","alice","example")
    assert db.execute("SELECT status,confidence_a,confidence_b,use_count FROM experience_notes WHERE id='example'").fetchone()==("active",1,1,8)


def test_ambiguous_or_solution_only_text_cannot_create_a_binding_or_instant_tip(db):
    for idx,kind in enumerate(("ambiguous","example","unproved","agent")):
        issue=f"ModuleNotFoundError: No module named 'missing{idx}'"
        sig=error_signature(issue)
        origin={"unproved":"pipeline","agent":"agent"}.get(kind,"manual")
        for j in range(2 if kind=="ambiguous" else 1):
            db.execute("""INSERT INTO experience_notes (id,owner_id,category,kind,origin,problem,solution,reusable_experience,scope)
                VALUES (%s,'alice','系统环境经验','pitfall',%s,%s,%s,'核实依赖后重试','{"project":"demo"}')""",
                (kind+str(j),origin,"处理其他问题" if kind=="example" else issue,
                 ("正文引用 "+issue) if kind=="example" else f"采用第{j}个方案"))
        found=recall_pitfall(db,owner_id="alice",authorized_owner_ids=["alice"],project="demo",constraints={},
                   session_id="s",agent_client="codex",model="",signature=sig,event_key=str(idx)*64,
                   deadline=time.monotonic()+1.8)
        assert not found["results"],kind
    assert auto_bind_pitfall_events(db,"alice")=={"checked":4,"bound":0}
    assert not db.execute("SELECT 1 FROM experience_pitfall_bindings").fetchone()
