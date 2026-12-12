"""The official live and backfill proposal paths bind only their own proved failures."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from evolvmem.experience_v2.pipeline.events import parse_session_events
from evolvmem.experience_v2.pipeline.history_reader import HistoryRawRecord, HistorySession, HistorySessionSummary
from evolvmem.experience_v2.pipeline.moments import detect_key_moments
from evolvmem.experience_v2.pipeline import scheduler
from evolvmem.pitfall_hook import error_signature, event_key


STAMP = "2026-11-18T08:19:00Z"
ERROR = "ModuleNotFoundError: No module named 'tomlkit'"
OTHER = "ENOSPC on device"


def codex_result(call, output, rc):
    return [
        {"type":"event_msg", "timestamp":STAMP, "payload":{"type":"exec_command_end", "call_id":call,
         "exit_code":rc, "aggregated_output":output}},
        {"type":"response_item", "payload":{"type":"function_call_output", "call_id":call,
         "output":f"Process exited with code {rc}\n{output}"}},
    ]


def session(adapter, rows, owner="alice", project="Reports", sid="chat"):
    summary = HistorySessionSummary("snapshot", adapter, adapter+"-jsonl", project, "archive:7",
        "personal", "snapshot", STAMP, logical_session_id=sid, history_owner_id=owner)
    records = tuple(HistoryRawRecord(i, "unknown", "", row) for i, row in enumerate(rows,1))
    return HistorySession(summary, records, b"native", native_records=True)


def codex_session(extra=(), **kwargs):
    rows = [{"type":"session_meta","payload":{"id":"chat","platform":"linux"}}]
    rows += codex_result("before","ok",0) + codex_result("failed",ERROR,1) + list(extra) + codex_result("fixed","ok",0)
    return session("codex", rows, **kwargs)


def run_proposal(monkeypatch, history, *, track="live", kind="pitfall", scope=None, moment=None, evidence=None):
    moments = [moment] if moment is not None else detect_key_moments(parse_session_events(history))
    assert moments
    m = moments[0]
    p = {"category":"系统环境经验","kind":kind,"problem":"部署时依赖加载失败","solution":"根据依赖锁安装缺项",
         "reusable_experience":"使用锁定的依赖版本","scope":scope or {},
         "evidence":evidence if evidence is not None else
             [{"library":"personal","source":"archive:7","event":history.records[m.event_range[0]].event_index}]}
    monkeypatch.setattr(scheduler, "extract_session_moments", lambda *args, **kw:
        [SimpleNamespace(skipped=False, tokens_used=0, payload=p, moment_id=m.moment_id)])
    seen = []
    def propose(_conn, **kwargs):
        seen.append(kwargs["body"])
        return {"uid":"proof", "state":"accepted", "replayed":True}
    worker = object.__new__(scheduler.PipelineScheduler)
    worker.owner_id, worker.track, worker.budget = "alice", track, None
    worker.flash_model, worker.flash_transport = "", None
    worker._proposer = SimpleNamespace(propose=propose)
    assert worker._run_live_moments(None, session=history, segment_hash="abcdefgh", moments=[m],
        valid_indices=[r.event_index for r in history.records]) == (1,0)
    return seen[0]


@pytest.mark.parametrize("track", ["live","backfill"])
def test_real_proposal_uses_only_same_native_call_and_archive_coordinates(monkeypatch,track):
    history = codex_session()
    p = run_proposal(monkeypatch,history,track=track,scope={"error_signature":error_signature(OTHER),"os":"linux"})
    assert p["scope"]["error_signature"] == error_signature(ERROR)
    assert p["scope"]["project"] == "Reports"
    assert p["scope"]["os"] == "linux"
    assert p["source_track"] == track
    ev = next(e for e in p["evidence"] if e.get("kind") == "native_tool_failure")
    assert ev["session_id"] == "chat" and ev["event_key"] == event_key("codex","failed")
    assert ev["event"] == ev["line_no"] == 5 and ev["source"] == "archive:7"
    assert ev["signature"] == error_signature(ERROR)
    assert ERROR not in str(ev)


@pytest.mark.parametrize("reason", ["ambiguous","false_stdout","foreign","project","fork","wrong_sid",
                                    "unverified_constraint","conflicting_project","not_error_moment","procedure"])
def test_unproven_or_unrelated_candidates_discard_model_signature(monkeypatch, reason):
    extra = codex_result("second",OTHER,2) if reason == "ambiguous" else []
    history = codex_session(extra, owner="bob" if reason=="foreign" else "alice",
        project="unbound" if reason=="project" else "Reports",sid="other" if reason=="wrong_sid" else "chat")
    if reason == "false_stdout":
        # Keep the textual tool output, strip every native failure status.
        for rec in history.records:
            if rec.raw_event.get("payload",{}).get("type")=="exec_command_end":
                rec.raw_event["payload"]["exit_code"]=0
    if reason == "fork":
        history.records[0].raw_event["payload"]["parent_session_id"]="parent"
    m = detect_key_moments(parse_session_events(history))[0]
    if reason == "not_error_moment":
        m=replace(m,kind="user_correction")
    scope={"error_signature":error_signature(OTHER)}
    if reason == "unverified_constraint": scope["os"]="windows"
    if reason == "conflicting_project": scope["repo"]="other"
    p=run_proposal(monkeypatch,history,moment=m,kind="procedure" if reason=="procedure" else "pitfall", scope=scope)
    assert "error_signature" not in p["scope"]
    assert all(e.get("kind")!="native_tool_failure" for e in p["evidence"])


def test_claude_parallel_results_do_not_assign_a_neighbouring_failure(monkeypatch):
    def row(*parts):
        return {"type":"user","sessionId":"chat","timestamp":STAMP,"message":{"role":"user","content":list(parts)}}
    def result(call,failed,output):
        return {"type":"tool_result","tool_use_id":call,"is_error":failed,"content":output}
    ok=result("ok",False,"exit_code=0"); failed=result("bad",True,ERROR)
    history=session("claude",[row(ok),row(failed),row(ok)])
    candidate=run_proposal(monkeypatch,history)
    assert candidate["scope"]["error_signature"]==error_signature(ERROR)
    assert candidate["evidence"][0]["line_no"]==2
    ambiguous=session("claude",[row(ok),row(failed,result("other",True,OTHER)),row(ok)])
    assert "error_signature" not in run_proposal(monkeypatch,ambiguous)["scope"]
    # A successful help command prints a diagnostic example. The old detector
    # may anchor its moment to that first result even though a sibling really failed.
    mixed=session("claude", [row(ok),row(result("help",False,ERROR),result("disk",True,OTHER)),row(ok)])
    m=detect_key_moments(parse_session_events(mixed))[0]
    assert "ModuleNotFoundError" in m.title
    assert "error_signature" not in run_proposal(monkeypatch,mixed,moment=m)["scope"]


def test_native_evidence_keeps_the_recovery_and_other_original_locators(monkeypatch):
    from evolvmem.experience_v2.pipeline.extract import _resolve_verified_evidence
    history = codex_session()
    m = detect_key_moments(parse_session_events(history))[0]
    evidence = _resolve_verified_evidence(m,library="personal",valid_record_indices=list(range(1,8)),
                                          native_positions=True)
    assert [e["event"] for e in evidence] == [5,7]
    extra = {"library":"personal","source":"archive:7","event":3,"line_no":3}
    p = run_proposal(monkeypatch,history,evidence=[*evidence,extra,extra])
    assert [e["event"] for e in p["evidence"]] == [5,7,3]
    assert p["evidence"][0]["kind"]=="native_tool_failure"
    assert all("signature" not in e for e in p["evidence"][1:])
    assert "error_signature" not in run_proposal(monkeypatch,history,evidence=[extra])["scope"]


def test_scope_split_cannot_move_or_invent_signature():
    from evolvmem.experience_v2.pitfall_trigger import reconciled_scope
    sig = error_signature(ERROR)
    original = {"project":"Reports","error_signature":sig,"constraints":{"os":"linux"}}
    new = {"project":"Billing","error_signature":error_signature(OTHER),"constraints":{"os":"windows","tool":"bash"}}
    assert reconciled_scope(original,new) == {**original,"constraints":{"os":"linux","tool":"bash"}}
    assert "error_signature" not in reconciled_scope({"project":"Reports"},new)


@pytest.mark.parametrize("status,is_error,expected", [
    ("failed", True, True), ("completed", False, False), ("failed", False, False), ("completed", True, False),
])
def test_codex_mcp_uses_native_status_and_its_own_result(monkeypatch,status,is_error,expected):
    end = {"type":"event_msg","timestamp":STAMP,"payload":{"type":"item_completed","item":{
        "type":"McpToolCall","id":"bad","status":status,"server":"test","tool":"diagnostic",
        "result":{"isError":is_error,"content":[{"type":"text","text":ERROR}]}}}}
    output = {"type":"response_item","payload":{"type":"function_call_output","call_id":"bad","output":ERROR}}
    history=session("codex",[{"type":"session_meta","payload":{"id":"chat"}},end,output,*codex_result("ok","ok",0)])
    p=run_proposal(monkeypatch,history,scope={"constraints":{"tool":"mcp"}})
    assert (p["scope"].get("error_signature")==error_signature(ERROR)) is expected


@pytest.fixture
def isolated_pg():
    from tests.experience_v2.test_hybrid_search import db
    yield from db.__wrapped__()


def test_review_writer_recall_and_edit_keep_proof_on_the_actual_note(isolated_pg,monkeypatch):
    import time
    from evolvmem.experience_v2.control.agent_identity import AgentAttribution
    from evolvmem.experience_v2.control.reputation_policy import TrustedChannel
    from evolvmem.experience_v2.gate.propose import ProposalService
    from evolvmem.experience_v2.gate.review_inbox import ReviewInboxService
    from evolvmem.experience_v2.pitfall_trigger import recall_pitfall
    from evolvmem.experience_v2.writer import TicketIssuer, ExperienceWriter, Op

    conn = isolated_pg
    proposed = run_proposal(monkeypatch,codex_session())
    secret = b"isolated-pitfall-proof"
    review = ReviewInboxService(ticket_secret=secret,shadow_mode=False)
    def save(req, body, edits=None):
        prop = ProposalService().propose(conn,owner_id="alice",actor_id="alice",channel=TrustedChannel.CLI_HOOK,
            attribution=AgentAttribution(actor="alice",agent_id="pipeline",client="codex",model="fixture"),
            body={**body,"request_id":req},source_kind="pipeline")
        return review.decide(conn,owner_id="alice",reviewer_id="alice",proposal_uid=prop["uid"],
                user_verdict="edit_accept" if edits else "accept",edited_payload=edits)["note"]
    def lookup(call,project="Reports"):
        return recall_pitfall(conn,owner_id="alice",authorized_owner_ids=["alice"],project=project,
            constraints={"os":"linux","client":"codex"},session_id="next-chat",agent_client="codex",model="",
            signature=error_signature(ERROR),event_key=event_key("codex",call),deadline=time.monotonic()+1.8)["results"]
    edited = save("proof-edited",proposed,{"solution":"处理另一类独立问题"})
    assert "error_signature" not in edited["scope"] and not lookup("edit")
    import json
    conn.execute("""INSERT INTO experience_notes(id,owner_id,category,kind,origin,problem,solution,reusable_experience,scope,evidence)
        VALUES('old-shape','alice','系统环境经验','pitfall','pipeline','旧记录','旧方案','旧规则',%s::jsonb,'{}'::jsonb)""",
        (json.dumps(proposed["scope"]),))
    assert not lookup("old-evidence")
    # Even recognizable model-written prose and an unrelated merged pointer cannot
    # activate the note without a native proof for this exact text and scope.
    save("proof-unbound",{**proposed,"session_id":"different-archive","problem":ERROR,"scope":{"project":"Reports"}})
    assert not lookup("unbound") and not lookup("wrong-project","Billing")
    note = save("proof-accepted",proposed)
    assert [r["id"] for r in lookup("original")]==[note["id"]]
    assert not lookup("different-project","Billing")
    issuer = TicketIssuer(secret,gate_id="manual_experiences")
    updater = ExperienceWriter(secret)
    revised = updater.apply(conn,issuer.issue(proposal_uid="manual:edit",decision_id="user_fast:edit",lane="user_fast"),
        Op(action="update",owner_id="alice",actor_id="alice",note_id=note["id"],request_id="proof-change",
           origin="manual",category=note["category"],problem=note["problem"],solution="改为另一种操作",
           reusable_experience=note["reusable_experience"],expected_revision=note["revision"]))
    assert "error_signature" not in revised["experience"]["scope"] and not lookup("changed")
    # A remote agent can quote a genuine-looking proof but cannot attest to history.
    agent = ProposalService().propose(conn,owner_id="alice",actor_id="alice",channel=TrustedChannel.CLI_HOOK,
        attribution=AgentAttribution(actor="alice",agent_id="ordinary",client="codex",model="fixture"),
        body={**proposed,"request_id":"proof-external","session_id":"agent","problem":ERROR},source_kind="agent")
    agent_note = review.decide(conn,owner_id="alice",reviewer_id="alice",proposal_uid=agent["uid"],user_verdict="accept")["note"]
    assert "error_signature" not in agent_note["scope"] and not lookup("external")


def test_antigravity_single_failed_step_carries_a_native_pointer_only(monkeypatch):
    from tests.experience_v2.test_pitfall_backfill_observations import native_ag
    rows=native_ag()
    rows[0]["id"]="chat"
    rows[2]["content"]=rows[2]["content"].replace("demo","tomlkit")
    h=session("antigravity",rows)
    m=SimpleNamespace(kind="external_surprise",session_id=h.summary.session_id,moment_id="err",event_range=(2,2),
        evidence_pointers=[dict(source_ref=h.summary.source_ref,session_id=h.summary.session_id,event_range=[2,2])])
    body=run_proposal(monkeypatch,h,moment=m,scope={"tool":"run_command"})
    assert body["scope"]["error_signature"]==error_signature(ERROR)
    assert body["evidence"][0]["event_key"]==event_key("antigravity","agy-step-11")
    assert "tomlkit" not in str(body["evidence"])
