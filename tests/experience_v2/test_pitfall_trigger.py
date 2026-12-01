"""Deterministic matching, eligibility, native idempotency and 6.1 confirmation."""
import json
import time

import pytest


def test_instant_surface_never_accepts_a_free_text_recall_or_a_fake_event_key():
    from evolvmem.experience_v2.mcp_tools import valid_experience_recall_args
    base = {"query": "ModuleNotFoundError: private work", "session_id": "chat-1",
            "surface": "instant-trigger", "mode": "hook"}
    assert not valid_experience_recall_args(base)
    assert not valid_experience_recall_args({**base, "event_key": "0"*64})
    assert valid_experience_recall_args({**base, "query": "p1-module-"+"a"*64, "event_key": "0"*64})
    assert not valid_experience_recall_args({**base, "surface": "prompt-submit", "event_key": "0"*64})


@pytest.mark.parametrize(("scope", "expected"), [
    ({}, True), ({"project": "payments", "repo": "PAYMENTS", "os": "Linux"}, True),
    ({"constraints": {"os": "Linux"}, "source_ref": "reviewed"}, True),
    ({"project": "other"}, False), ({"project": "payments", "repo": "other"}, False),
    ({"os": "windows"}, False), ({"version": "5"}, False),
    ({"constraints": {"os": "linux", "system": "web"}}, False),
    ({"constraints": ["linux"]}, False),
])
def test_scope_is_proven_from_this_event(scope, expected):
    from evolvmem.experience_v2.pitfall_trigger import scope_specificity
    assert (scope_specificity(scope, "Payments", {"os": "linux"}) is not None) == expected
    assert scope_specificity({"repo": "Payments"}, "", {}) is None


def test_replay_conflict_and_out_of_scope_notes_cannot_create_an_exposure():
    from evolvmem.experience_v2.mcp_tools import valid_experience_recall_args
    assert not valid_experience_recall_args({"query": "p1-code-"+"a"*64, "mode": "full",
                                              "event_key": "f"*64, "session_id": "s"})


@pytest.fixture
def isolated_pg():
    from tests.experience_v2.test_hybrid_search import db
    yield from db.__wrapped__()


def test_real_pg_one_offer_for_native_event_with_verified_delivery(isolated_pg):
    from evolvmem.pitfall_hook import error_signature
    from evolvmem.experience_v2.pitfall_trigger import recall_pitfall
    from evolvmem.experience_v2.delivery import confirm, list_deliveries
    conn = isolated_pg
    mechanism = "ModuleNotFoundError: No module named 'tomlkit'"
    def add(nid, *, owner="alice", scope=None, status="active", kind="pitfall",
            problem=mechanism, expiry=False, deleted=False, beta=1):
        conn.execute("""INSERT INTO experience_notes(id,owner_id,category,kind,problem,solution,
            reusable_experience,scope,status,valid_until,deleted_at,confidence_b)
            VALUES (%s,%s,'系统环境经验',%s,%s,'按项目锁文件安装','重试原命令',%s::jsonb,%s,
            CASE WHEN %s THEN now() - interval '1 hour' END, CASE WHEN %s THEN now() END,%s)""",
            (nid,owner,kind,problem,json.dumps(scope or {}),status,expiry,deleted,beta))
    add("global")
    add("scoped", scope={"project":"Payments","os":"Linux"})
    for nid,opts in [("wrong-os", {"scope":{"os":"windows"}}),
                     ("unknown-constraint", {"scope":{"db":"postgres"}}),
                     ("foreign", {"owner":"bob"}), ("wrong-project", {"scope":{"repo":"other"}}),
                     ("dormant", {"status":"dormant"}), ("weak-confidence", {"beta":5}),
                     ("expired", {"expiry":True}), ("deleted", {"deleted":True}),
                     ("procedure", {"kind":"procedure"}),
                     ("different-module", {"problem":mechanism.replace("tomlkit","numpy")})]:
        add(nid, **opts)
    common = dict(owner_id="alice", authorized_owner_ids=["alice"], project="Payments",
                  constraints={"os":"linux"}, session_id="chat-1", agent_client="codex", model="",
                  signature=error_signature(mechanism), event_key="a"*64)
    def run(**overrides):
        return recall_pitfall(conn, **{**common, **overrides}, deadline=time.monotonic()+1.8)
    hit = run()
    assert [r["id"] for r in hit["results"]] == ["scoped"] and hit["llm_calls"] == 0
    assert run()["results"] == []
    assert run(event_key="b"*64,signature=error_signature(mechanism.replace("tomlkit","unseen")))["results"] == []
    assert conn.execute("SELECT count(*) FROM experience_pitfall_events").fetchone() == (2,)
    assert conn.execute("SELECT count(*) FROM retrieval_impressions").fetchone() == (1,)
    rows = conn.execute("""SELECT e.event_key,e.delivery_id::text,i.delivery_state
        FROM experience_pitfall_events e LEFT JOIN retrieval_impressions i ON i.delivery_id=e.delivery_id
        ORDER BY e.event_key""").fetchall()
    assert rows == [("a"*64,hit["results"][0]["delivery_id"],"offered"), ("b"*64,None,None)]
    assert list_deliveries(conn, "alice", {"session_id":"chat-1"})["deliveries"] == []
    ack = dict(session_id="chat-1",surface="instant-trigger",
               delivery_ids=[hit["results"][0]["delivery_id"]],emitted_at="2026-11-19T00:00:00Z")
    with pytest.raises(ValueError):
        confirm(conn,"bob",ack)
    assert confirm(conn,"alice",ack) == confirm(conn,"alice",ack) == {"confirmed":1}
    assert len(list_deliveries(conn,"alice",{"session_id":"chat-1"})["deliveries"]) == 1
    conn.execute("UPDATE experience_notes SET status='dormant' WHERE id='scoped'")
    assert [r["id"] for r in run(event_key="c"*64)["results"]] == ["global"]
    conn.execute("""INSERT INTO experience_pitfall_events
        (owner_id,project,session_id,event_key,signature,source_track)
        VALUES ('alice','Payments','chat-1',%s,%s,'backfill')""", ("d"*64, common["signature"]))
    assert len(run(event_key="d"*64)["results"]) == 1
    assert run(event_key="d"*64)["results"] == []
    assert conn.execute("""SELECT source_track, delivery_id IS NOT NULL FROM experience_pitfall_events
                           WHERE event_key=%s""",("d"*64,)).fetchone() == ("live",True)
