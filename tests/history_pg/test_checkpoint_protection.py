"""Real PG/CAS regressions for resumable tasks vs. uploaded transcript snapshots."""
import hashlib
import json
import uuid

import psycopg
import pytest

from evolvmem.history_pg.continuity_backfill_pg import run_continuity_backfill
from evolvmem.lan_sharing import LanError
from tests.history_pg.test_continuity_cas_and_find import pg_continuity


ARGS = dict(project="example", workspace_path="/tmp/example", device_id="local")


def begin(store, title, **kw):
    return store.continuity_begin("owner", {**ARGS, "summary": title,
        "request_id": str(uuid.uuid4()), **kw})


def archive(store, dsn, tmp_path, sid, question, order=1):
    store.config.cas_root = tmp_path
    data = (json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": ARGS["workspace_path"],
        "timestamp": "2026-11-15T00:00:00Z"}}) + "\n" + json.dumps({"type": "event_msg",
        "payload": {"type": "user_message", "message": question}}) + "\n").encode()
    sha = hashlib.sha256(data).hexdigest()
    path = tmp_path / (sha + ".jsonl")
    path.write_bytes(data)
    path.chmod(0o600)
    with psycopg.connect(dsn) as conn:
        aid = conn.execute("""INSERT INTO em_runtime.session_archives
            (project,adapter,external_session_id,payload_path,payload_sha256,created_at,device_id)
            VALUES ('example','codex',%s,%s,%s,'2026-11-15','local') RETURNING id""",
            (sid + "-" + sha, str(path), sha)).fetchone()[0]
        conn.execute("""INSERT INTO em_runtime.lan_session_uploads
            (device_id,session_id,sha256,project,received_at,archive_id,source_order)
            VALUES ('local',%s,%s,'example',extract(epoch from now()),%s,%s)""", (sid, sha, aid, order))
    result = run_continuity_backfill(store.config, "owner", pool=store.pool)
    assert result["processed"] == 1 and not result["errors"], result
    with psycopg.connect(dsn) as conn:
        return conn.execute("""SELECT backfill_result::jsonb FROM em_runtime.lan_session_uploads
            WHERE archive_id=%s AND backfill_status='completed'""", (aid,)).fetchone()[0]


def test_backfill_does_not_advance_formal_cas_or_steal_focus(pg_continuity, tmp_path):
    store, dsn = pg_continuity
    first = begin(store, "已完成全系统自查", session_id="one", next_step="验证恢复")
    a = archive(store, dsn, tmp_path, "one", "还有哪些问题")
    b = archive(store, dsn, tmp_path, "two", "检查同步")
    assert a["workstream_id"] != b["workstream_id"]
    got = store.continuity_resume("owner", ARGS)
    assert got["workstream_id"] == first["workstream_id"]
    assert got["checkpoint_revision"] == got["focus_revision"] == 1
    assert "验证恢复" in got["checkpoint"]["l1"]
    assert store.context_session_start("owner", dict(ARGS, disclosure="l0"))["selected_ids"] == [first["context_id"]]
    assert store.continuity_find("owner", {"query": "全系统自查"})["count"] == 1
    with psycopg.connect(dsn) as conn:
        conn.execute("UPDATE em_runtime.lan_session_uploads SET backfill_status='pending' WHERE session_id='one'")
    run_continuity_backfill(store.config, "owner", pool=store.pool)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT applied_revision FROM em_runtime.lan_session_backfills WHERE session_id='one'").fetchone() == (1,)
    store.continuity_checkpoint("owner", dict(ARGS, workstream_id=first["workstream_id"],
        expected_revision=1, summary="完成验证", request_id=str(uuid.uuid4())))


def test_recover_previously_displaced_checkpoint_without_mutation(pg_continuity, tmp_path):
    store, dsn = pg_continuity
    task = begin(store, "已完成全系统自查", next_step="验证恢复")
    chat = archive(store, dsn, tmp_path, "two", "检查远端同步")
    # Replay a legacy version 564 -> 565 switch of the current pointer.
    with psycopg.connect(dsn) as conn:
        conn.execute("""UPDATE em_runtime.continuity_workstreams SET current_context_id=%s,
            checkpoint_revision=565,state_version=565 WHERE id=%s""", (chat["context_id"], task["workstream_id"]))
    got = store.continuity_resume("owner", ARGS)
    assert "验证恢复" in got["checkpoint"]["l1"]
    assert got["checkpoint_revision"] == 565 and got["checkpoint_source"] == "recovered"
    assert got["snapshot_context_id"] == chat["context_id"]
    assert "自查" in store.context_session_start("owner", dict(ARGS, disclosure="l0"))["block"]
    assert store.continuity_find("owner", {"query":"全系统自查"})["count"] == 1
    assert "自查" in begin(store, "重复启动")["checkpoint"]["l1"]
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT current_context_id FROM em_runtime.continuity_workstreams WHERE id=%s",
                            (task["workstream_id"],)).fetchone() == (chat["context_id"],)


def test_legacy_snapshot_chain_recovery_preserves_compare_and_swap(pg_continuity, tmp_path):
    store, dsn = pg_continuity
    task = begin(store, "完成全系统自查", next_step="核验报告")
    args = dict(ARGS, workstream_id=task["workstream_id"], device_id="desktop")
    with psycopg.connect(dsn) as conn:
        conn.execute("""UPDATE em_runtime.continuity_workstreams SET checkpoint_revision=564,
            state_version=564 WHERE id=%s""", (task["workstream_id"],))
    assert store.continuity_resume("owner", args)["checkpoint_revision"] == 564

    # Older writers promoted transcripts to the current pointer. The restored
    # text is older than the counter and must not reset it for the next writer.
    for revision in (565, 570):
        chat = archive(store, dsn, tmp_path, "legacy", f"归档版本 {revision}", order=revision)
        with psycopg.connect(dsn) as conn:
            conn.execute("""UPDATE em_runtime.continuity_workstreams SET current_context_id=%s,
                checkpoint_revision=%s,state_version=%s WHERE id=%s""",
                (chat["context_id"], revision, revision, task["workstream_id"]))
        restored = store.continuity_resume("owner", args)
        assert restored["checkpoint_revision"] == revision
        assert restored["snapshot_context_id"] == chat["context_id"]
        assert "核验报告" in restored["checkpoint"]["l1"]
        by_intent = store.continuity_resume("owner", dict(ARGS, query="继续自查", device_id="new"))
        assert by_intent["workstream_id"] == task["workstream_id"]
        assert "核验报告" in by_intent["checkpoint"]["l1"]

    for stale in (564, 565):
        with pytest.raises(LanError, match="revision_conflict"):
            store.continuity_checkpoint("owner", dict(args, request_id=str(uuid.uuid4()),
                expected_checkpoint_revision=stale, summary="旧客户端写入"))
    after = store.continuity_resume("owner", args)
    assert after["checkpoint_revision"] == 570 and "核验报告" in after["checkpoint"]["l1"]
    updated = store.continuity_checkpoint("owner", dict(args, request_id=str(uuid.uuid4()),
        expected_checkpoint_revision=570, summary="报告已核验", next_step="复核结论"))
    assert updated["checkpoint_revision"] == 571
    assert "复核结论" in store.continuity_resume("owner", args)["checkpoint"]["l1"]


def test_parallel_work_in_one_folder_does_not_guess_or_reset_progress(pg_continuity):
    store, _ = pg_continuity
    a = begin(store, "核对账单", session_id="aa", next_step="回读金额", completed_steps=["校验发票"])
    b = begin(store, "优化搜索", session_id="bb")
    assert a["workstream_id"] != b["workstream_id"]
    assert begin(store, "重放", session_id="aa")["workstream_id"] == a["workstream_id"]
    assert store.continuity_resume("owner", dict(ARGS, session_id="bb"))["workstream_id"] == b["workstream_id"]
    other = dict(ARGS, device_id="elsewhere")
    ambiguous = store.continuity_resume("owner", other)
    assert not ambiguous["found"] and len(ambiguous["candidates"]) == 2
    assert store.context_session_start("owner", dict(other, disclosure="l0"))["continuation_code"] == "ambiguous"
    assert not store.continuity_resume("owner", dict(other, project="wrong", workstream_id=b["workstream_id"]))["found"]
    selected = store.continuity_resume("owner", dict(other, workstream_id=a["workstream_id"]))
    assert "回读金额" in selected["checkpoint"]["l1"]
    assert selected["staleness"] == "workspace_mismatch"
    with pytest.raises(LanError, match="ambiguous_workstream"):
        store.continuity_checkpoint("owner", dict(ARGS, summary="无任务编号", request_id=str(uuid.uuid4())))
    store.continuity_checkpoint("owner", dict(ARGS, action="pause", workstream_id=a["workstream_id"],
                                              expected_revision=1, request_id=str(uuid.uuid4())))
    result = store.continuity_resume("owner", dict(ARGS, workstream_id=a["workstream_id"]))
    assert "回读金额" in result["checkpoint"]["l1"] and "校验发票" in result["checkpoint"]["l2"]
    store.continuity_checkpoint("owner", dict(ARGS, action="complete", workstream_id=b["workstream_id"],
                                              expected_revision=1, request_id=str(uuid.uuid4())))
    assert store.continuity_resume("owner", other)["workstream_id"] == a["workstream_id"]


def test_search_before_limiting_recent_workstreams(pg_continuity):
    store, dsn = pg_continuity
    old = begin(store, "复核跨端凭证")
    with psycopg.connect(dsn) as conn:
        conn.execute("""INSERT INTO em_runtime.continuity_workstreams
            (id,project,workspace_fingerprint,current_context_id,checkpoint_revision,state_version,status,created_at,updated_at)
            SELECT 'other-'||n,'other','another',-n,1,1,'open','2099-01-01','2099-01-02'
            FROM generate_series(1,220) n""")
    found = store.continuity_find("owner", {"query":"复核跨端凭证","project":"example"})
    assert found["count"] == 1 and found["candidates"][0]["workstream_id"] == old["workstream_id"]



def test_resuming_by_intent_and_explicit_id_obeys_project_and_trash(pg_continuity):
    store, dsn = pg_continuity
    valid = begin(store, "完成全系统自查", session_id="old", next_step="核验报告")
    begin(store, "Checkpoint saved", session_id="other")
    by_project = store.continuity_find("owner", {"query":"example"})
    assert by_project["candidates"][0]["workstream_id"] == valid["workstream_id"]
    found = store.continuity_resume("owner", dict(ARGS, query="继续自查", device_id="new"))
    assert found["found"] and found["workstream_id"] == valid["workstream_id"]
    assert not store.continuity_resume("owner", dict(ARGS, query="继续维修台灯"))["found"]
    with psycopg.connect(dsn) as conn:
        conn.execute("INSERT INTO em_history.management_trash(kind,project,key) VALUES ('project','example','example')")
    assert not store.continuity_list("owner", ARGS)["workstreams"]
    assert not store.continuity_resume("owner", dict(ARGS, workstream_id=valid["workstream_id"]))["found"]
    assert store.continuity_find("owner", {"query":"全系统自查"})["count"] == 0


def test_session_selects_own_snapshot_without_tagging_it_verified(pg_continuity, tmp_path):
    store, dsn = pg_continuity
    a = archive(store, dsn, tmp_path, "one", "开始独立话题")
    archive(store, dsn, tmp_path, "two", "只有第二个会话")
    assert not store.continuity_resume("owner", ARGS)["found"]
    own = store.context_session_start("owner", dict(ARGS, session_id="one", disclosure="l0"))
    assert own["workstream_id"] == a["workstream_id"] and "未核验" in own["block"]
    assert own["continuation_code"] == "snapshot_only"
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM em_runtime.continuity_focus").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM em_runtime.context_items WHERE source_state='verified'").fetchone()[0] == 0


def test_blank_update_never_replaces_verified_result_or_revives_completed_task(pg_continuity):
    store, _ = pg_continuity
    a = begin(store, "已验证同步", next_step="检查延迟")
    common = dict(ARGS, workstream_id=a["workstream_id"])
    store.continuity_checkpoint("owner", dict(common, summary="  ", action="update",
                               changes=["修改清单"], request_id=str(uuid.uuid4())))
    assert "已验证同步" in store.continuity_resume("owner", common)["checkpoint"]["l1"]
    store.continuity_checkpoint("owner", dict(common, action="complete", request_id=str(uuid.uuid4())))
    assert not store.continuity_resume("owner", ARGS)["found"]
    with pytest.raises(LanError, match="invalid_transition"):
        store.continuity_checkpoint("owner", dict(common, action="resume", request_id=str(uuid.uuid4())))



def test_replaying_an_older_snapshot_is_monotone_and_cannot_steal_promoted_progress(pg_continuity, tmp_path):
    store, dsn = pg_continuity
    a = archive(store, dsn, tmp_path, "one", "第一步", 1)
    b = archive(store, dsn, tmp_path, "one", "第二步", 2)
    assert a["workstream_id"] == b["workstream_id"]
    with psycopg.connect(dsn) as c:
        c.execute("UPDATE em_runtime.lan_session_uploads SET backfill_status='pending' WHERE source_order=1")
    run_continuity_backfill(store.config, "owner", pool=store.pool)
    got = store.continuity_resume("owner", ARGS)
    assert "第二步" in got["checkpoint"]["l1"] and got["checkpoint_revision"] == 2
    checkpoint = store.continuity_checkpoint("owner", dict(ARGS, workstream_id=b["workstream_id"],
        summary="已经确认", expected_revision=2, request_id=str(uuid.uuid4())))
    archive(store, dsn, tmp_path, "one", "新提问", 3)
    again = store.continuity_resume("owner", ARGS)
    assert "已经确认" in again["checkpoint"]["l1"] and again["checkpoint_revision"] == checkpoint["checkpoint_revision"]


def test_explicit_cross_client_session_can_switch_without_destroying_previous_focus(pg_continuity):
    store, _ = pg_continuity
    other = dict(ARGS, device_id="other", workspace_path="/tmp/another")
    first = begin(store, "第一项", session_id="a")
    second = begin(store, "第二项", **other, session_id="b")
    store.continuity_checkpoint("owner", dict(other, workstream_id=first["workstream_id"],
        action="switch_focus", request_id=str(uuid.uuid4())))
    assert store.continuity_resume("owner", other)["workstream_id"] == first["workstream_id"]
    assert store.continuity_resume("owner", dict(other, session_id="b"))["workstream_id"] == second["workstream_id"]
    assert store.continuity_resume("owner", ARGS)["workstream_id"] == first["workstream_id"]


def test_exact_session_beats_other_local_work_and_invalid_layers(pg_continuity):
    store, dsn = pg_continuity
    a = begin(store, "完成报告", session_id="moving")
    b = begin(store, "本地无关的任务", session_id="unrelated", device_id="desktop")
    with psycopg.connect(dsn) as conn:
        conn.execute("UPDATE em_runtime.context_layers SET content='bad legacy text' WHERE item_id=%s AND layer='l2'",
                     (b["context_id"],))
    moving = dict(ARGS, device_id="desktop", session_id="moving")
    assert store.continuity_resume("owner", moving)["workstream_id"] == a["workstream_id"]
    brief = store.context_session_start("owner", dict(moving, disclosure="l0"))
    assert brief["workstream_id"] == a["workstream_id"]
    assert brief["continuation_code"] == "workspace_mismatch"
    assert "本地无关" not in brief["block"]


def test_snapshot_from_different_session_cannot_choose_unrelated_formal_task(pg_continuity, tmp_path):
    store, dsn = pg_continuity
    formal = begin(store, "独立正式任务", session_id="task")
    snap = archive(store, dsn, tmp_path, "another", "其他主题")
    got = store.context_session_start("owner", dict(ARGS, session_id="another", disclosure="l0"))
    assert got["workstream_id"] != formal["workstream_id"]
    assert got["workstream_id"] == snap["workstream_id"] and got["continuation_code"] == "snapshot_only"
    # Resuming the formal session is independent of this read.
    assert store.continuity_resume("owner", ARGS)["workstream_id"] == formal["workstream_id"]
