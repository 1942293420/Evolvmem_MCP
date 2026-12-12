from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import uuid

from psycopg import sql
import pytest

from evolvmem.archive_storage import ArchiveStorage
from evolvmem.config import Config
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.experience_v2.pipeline.history_reader import open_history_reader
from evolvmem.experience_v2.pipeline.pg_history_reader import PgHistoryEvidenceVerifier, PgHistoryReader
from evolvmem.experience_v2.schema import apply_experience_migrations
from evolvmem.history_pg.candidate_reader import PgHistoryCandidateReader
from evolvmem.history_pg.config import PgHistoryConfig
from evolvmem.history_pg.continuity_backfill_pg import main as backfill_main
from evolvmem.history_pg.continuity_store import PgContinuityStore
from evolvmem.history_pg.history_web_pg import _reader_from_env, handle_pg_history_view
from evolvmem.history_pg.schema import apply_history_schemas, ensure_databases_exist
from evolvmem.lan_sharing import LanError
from evolvmem.product_policy import ProductPolicy
from scripts.verify_pg_cutover_manifest import run_verification
from tests.stage5.conftest import STAGE5_PG_CONTAINER, STAGE5_PG_PORT, STAGE5_PW_FILE


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _rpc(port: int, token: str, expected_user: str, method: str, params: dict | None = None) -> tuple[int, dict]:
    body = json.dumps({"jsonrpc": "2.0", "id": "5b", "method": method, "params": params or {}}).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", "/mcp", body=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "MCP-Protocol-Version": "2025-11-25",
            "X-EvolvMem-Expected-User": expected_user,
        })
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def _base_pg_cfg(tmp_path: Path) -> PgHistoryConfig:
    pw = STAGE5_PW_FILE.read_text(encoding="utf-8").strip()
    cas_dir = tmp_path / "cas"
    cas_dir.mkdir(parents=True, exist_ok=True)
    cfg = PgHistoryConfig(
        host="127.0.0.1", port=STAGE5_PG_PORT, admin_user="postgres", admin_password=pw,
        control_coordinator_password=pw,
        user_history_dbs={"jiangli": "evolvmem_history_migration"},
        allow_loopback_disable_ssl=True, container_name=STAGE5_PG_CONTAINER, cas_root=cas_dir,
    )
    ensure_databases_exist(cfg, include_control=True)
    apply_history_schemas(cfg, include_control=True)
    return cfg


def test_history_web_pg_403_json_and_env_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _base_pg_cfg(tmp_path)
    st, ctype, body = handle_pg_history_view("GET", "/history/projects", {}, owner_verified=False, pg_config=cfg)
    assert st == 403 and ctype == "application/json" and isinstance(body, str)
    assert json.loads(body) == {"ok": False, "error": "forbidden"}

    monkeypatch.setenv("EVOLVMEM_HISTORY_CANDIDATE_NAMESPACE", "personal")
    monkeypatch.setenv("EVOLVMEM_CONSOLE_OWNER_ID", "jiangli")
    monkeypatch.delenv("EVOLVMEM_HISTORY_PG_DB", raising=False)
    with _reader_from_env(None, cfg) as reader:
        assert reader._dbname == cfg.history_migration_db


def test_candidate_hybrid_search_excludes_project_block_trash_and_bad_max_chars(tmp_path: Path) -> None:
    cfg = _base_pg_cfg(tmp_path)
    bid = f"blk-5b-{uuid.uuid4().hex[:8]}"
    proj = f"proj-5b-{uuid.uuid4().hex[:8]}"
    token_q = f"unique5btoken{uuid.uuid4().hex[:6]}"
    with cfg.connect(cfg.history_migration_db) as conn:
        conn.execute(
            "INSERT INTO em_history.blocks(block_id, title, projects) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (bid, f"{token_q} title", json.dumps([proj])),
        )
        conn.execute("INSERT INTO em_history.projects(project) VALUES (%s) ON CONFLICT DO NOTHING", (proj,))
        conn.execute("INSERT INTO em_history.block_projects(block_id, project) VALUES (%s, %s) ON CONFLICT DO NOTHING", (bid, proj))
        conn.execute(
            "INSERT INTO em_history.management_trash(kind, project, key, title, deleted_at) VALUES ('project_block', %s, %s, 'unlinked', 'now') ON CONFLICT DO NOTHING",
            (proj, bid),
        )
        conn.commit()
    try:
        with PgHistoryCandidateReader(cfg, user_id="jiangli") as reader:
            assert reader.hybrid_search(token_q, project=proj) == []
    finally:
        with cfg.connect(cfg.history_migration_db) as conn:
            conn.execute("DELETE FROM em_history.management_trash WHERE kind='project_block' AND project=%s AND key=%s", (proj, bid))
            conn.execute("DELETE FROM em_history.block_projects WHERE block_id=%s", (bid,))
            conn.execute("DELETE FROM em_history.projects WHERE project=%s", (proj,))
            conn.execute("DELETE FROM em_history.blocks WHERE block_id=%s", (bid,))
            conn.commit()

    store = PgContinuityStore(cfg)
    with pytest.raises(LanError, match="invalid_arguments"):
        store.context_session_start("jiangli", {"max_chars": "not-an-int"})


def test_pg_history_reader_decrypts_evom_archive_v2(tmp_path: Path) -> None:
    cfg = _base_pg_cfg(tmp_path)
    dd = tmp_path / "data_dir"
    dd.mkdir(parents=True)
    key = secrets.token_bytes(32)
    (dd / "archive.key").write_bytes(key)
    storage = ArchiveStorage(Config(data_dir=dd, apply_environment=False), key)
    transcript = "\n".join([
        json.dumps({"role": "user", "content": "Check encrypted archive decryption in Stage 5B."}),
        json.dumps({"role": "assistant", "content": "ArchiveStorage unpacked line 2 cleanly."}),
    ])
    envelope = json.dumps({"source_format": "codex-jsonl", "transcript": transcript})
    blob_bytes, manifest = storage.pack(envelope)
    rel_path = "session_archives/enc_test_5b.blob"
    blob_file = dd / rel_path
    blob_file.parent.mkdir(parents=True, exist_ok=True)
    blob_file.write_bytes(blob_bytes)

    with cfg.connect(cfg.history_migration_db) as conn:
        row = conn.execute(
            "INSERT INTO em_runtime.session_archives(project, adapter, external_session_id, payload_path, payload_sha256, state, expires_at, created_at) "
            "VALUES ('proj-enc-5b', 'codex', %s, %s, %s, 'available', '', '2026-11-15T00:00:00Z') RETURNING id",
            (f"ext-5b-{uuid.uuid4().hex[:8]}", rel_path, manifest["sha256"]),
        ).fetchone()
        aid = int(row[0])
        conn.commit()
    try:
        policy = ProductPolicy(
            console_enabled=True, legacy_web_enabled=False, ai_processing_enabled=False,
            experience_v2_enabled=True, experience_gate_mode="review",
            experience_pipeline_enabled=True, experience_backfill_enabled=True, history_pg_enabled=True,
        )
        reader = open_history_reader(dd, policy=policy, pg_config=cfg)
        assert isinstance(reader, PgHistoryReader)
        sess = reader.get_session(f"archive:{aid}")
        assert sess is not None and sess.summary.has_raw_bytes is True and len(sess.records) == 2
        assert "ArchiveStorage unpacked" in sess.records[1].content
        verifier = PgHistoryEvidenceVerifier(reader)
        ok, reason = verifier.verify_all([{"source_ref": f"archive:{aid}", "line_no": 2}])
        assert ok is True and reason == "ok"
    finally:
        with cfg.connect(cfg.history_migration_db) as conn:
            conn.execute("DELETE FROM em_runtime.session_archives WHERE id=%s", (aid,))
            conn.commit()


def test_unified_mcp_host_experience_manual_and_cli_backfill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _base_pg_cfg(tmp_path)
    pw = cfg.admin_password
    exp_db = f"evolvmem_exp_test5b_{uuid.uuid4().hex[:6]}"
    with cfg.connect("postgres", autocommit=True, statement_timeout_ms=60000, lock_timeout_ms=30000) as pconn:
        pconn.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(cfg.control_coordinator_role), sql.Literal(pw)))
        pconn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(exp_db)))
    try:
        with cfg.connect(exp_db, autocommit=True, statement_timeout_ms=60000, lock_timeout_ms=30000) as econn:
            econn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            apply_experience_migrations(econn)

        pw_file = tmp_path / "coord.pw"
        pw_file.write_text(pw, encoding="utf-8")
        pw_file.chmod(0o600)
        tsec_file = tmp_path / "ticket.sec"
        tsec_file.write_text(secrets.token_hex(32), encoding="utf-8")
        tsec_file.chmod(0o600)

        ctrl_file = tmp_path / "control.json"
        ctrl_file.write_text(json.dumps({
            "host": "127.0.0.1", "port": STAGE5_PG_PORT, "database": cfg.control_db,
            "coordinator_role": cfg.control_coordinator_role, "coordinator_password_ref": "coord",
            "allow_loopback_disable_ssl": True, "secret_files": {"coord": str(pw_file)},
        }), encoding="utf-8")
        exp_file = tmp_path / "experience.json"
        exp_file.write_text(json.dumps({
            "host": "127.0.0.1", "port": STAGE5_PG_PORT, "database": exp_db,
            "coordinator_role": "postgres", "coordinator_password_ref": "coord",
            "reader_role": "postgres", "reader_password_ref": "coord",
            "allow_loopback_disable_ssl": True,
            "secret_files": {"coord": str(pw_file), "experience_ticket": str(tsec_file)},
        }), encoding="utf-8")
        hist_file = tmp_path / "history.json"
        hist_file.write_text(json.dumps({
            "host": "127.0.0.1", "port": STAGE5_PG_PORT, "admin_user": "postgres", "admin_password_ref": "coord",
            "coordinator_password_ref": "coord", "reader_password_ref": "coord",
            "history_writer_password_ref": "coord", "history_reader_password_ref": "coord",
            "user_history_dbs": {"jiangli": cfg.history_migration_db},
            "cas_root": str(cfg.cas_root), "allow_loopback_disable_ssl": True,
            "secret_files": {"coord": str(pw_file)},
        }), encoding="utf-8")

        store = PgConsoleStore(PgControlConfig.from_file(ctrl_file))
        if not store.registry_ready("jiangli"):
            store.bootstrap("jiangli", f"oid-{uuid.uuid4().hex}", "Owner", str(tmp_path / "dd"), {"EVOLVMEM_HISTORY_PG_DB": cfg.history_migration_db})
        owner_principal = store.get_user_source("jiangli", "jiangli")["principal_id"]

        pol_file = tmp_path / "policy.json"
        pol_file.write_text(json.dumps({
            "console_enabled": True, "legacy_web_enabled": False, "ai_processing_enabled": False,
            "experience_v2_enabled": True, "experience_gate_mode": "review",
            "experience_pipeline_enabled": True, "experience_backfill_enabled": True, "history_pg_enabled": True,
        }), encoding="utf-8")

        tok = f"tok-5b-{uuid.uuid4().hex}"
        host_cfg = tmp_path / "unified.json"
        host_cfg.write_text(json.dumps({
            "owner_id": "jiangli",
            "pg_config_path": str(hist_file),
            "control_config_path": str(ctrl_file),
            "experience_config_path": str(exp_file),
            "data_dir": str(tmp_path / "dd"),
            "tokens": {hashlib.sha256(tok.encode("utf-8")).hexdigest(): {"user_id": "jiangli", "device_id": "dev-5b"}},
        }), encoding="utf-8")

        port = _free_port()
        env = dict(os.environ, EVOLVMEM_PRODUCT_POLICY_FILE=str(pol_file))
        env.pop("EVOLVMEM_EXPERIENCE_PG_CONFIG", None)
        proc = subprocess.Popen(
            [sys.executable, "-m", "evolvmem.history_pg.unified_mcp_host", "--host", "127.0.0.1", "--port", str(port), "--config", str(host_cfg)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        try:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                try:
                    if _rpc(port, tok, owner_principal, "ping")[0] == 200:
                        break
                except Exception:
                    time.sleep(0.2)
            assert proc.poll() is None, proc.stderr.read()
            _, rlist = _rpc(port, tok, owner_principal, "tools/list")
            names = {t["name"] for t in rlist["result"]["tools"]}
            assert {"experience_recall", "experience_propose", "experience_changes_since", "manual_experience_save", "manual_experience_search"} <= names

            st_save, res_save = _rpc(port, tok, owner_principal, "tools/call", {
                "name": "manual_experience_save",
                "arguments": {
                    "category": "系统环境经验",
                    "problem": "Stage 5B PG host save check",
                    "solution": "Route manual experience via PgExperienceStore cleanly",
                    "reusable_experience": "Wire PG specs inside UnifiedMcpHost",
                    "request_id": f"req5b-{uuid.uuid4().hex[:12]}",
                },
            })
            assert st_save == 200 and not res_save["result"]["isError"], res_save
            st_srch, res_srch = _rpc(port, tok, owner_principal, "tools/call", {
                "name": "manual_experience_search",
                "arguments": {"q": "UnifiedMcpHost"},
            })
            assert st_srch == 200 and not res_srch["result"]["isError"]
            assert json.loads(res_srch["result"]["content"][0]["text"])["total"] >= 1
            st_missing, res_missing = _rpc(port, tok, owner_principal, "tools/call", {
                "name": "experience_recall",
                "arguments": {"query": "UnifiedMcpHost"},
            })
            assert st_missing == 200 and res_missing["result"]["isError"]
            assert json.loads(res_missing["result"]["content"][0]["text"])["error"] == "invalid_arguments"
            st_rec, res_rec = _rpc(port, tok, owner_principal, "tools/call", {
                "name": "experience_recall",
                "arguments": {"query": "UnifiedMcpHost", "session_id": f"stage5b-chat-{uuid.uuid4().hex}"},
            })
            assert st_rec == 200 and not res_rec["result"]["isError"]
        finally:
            proc.terminate()
            proc.wait(timeout=10)

        # CLI continuity_backfill_pg policy off -> no-op; policy on -> log file written
        pol_off = tmp_path / "pol_off.json"
        pol_off.write_text(json.dumps({
            "console_enabled": True, "legacy_web_enabled": False, "ai_processing_enabled": False,
            "experience_v2_enabled": True, "experience_gate_mode": "review",
            "experience_pipeline_enabled": True, "experience_backfill_enabled": True, "history_pg_enabled": False,
        }), encoding="utf-8")
        log_f = tmp_path / "logs" / "backfill.log"
        monkeypatch.setenv("EVOLVMEM_PRODUCT_POLICY_FILE", str(pol_off))
        assert backfill_main(["--pg-config", str(hist_file), "--user-id", "jiangli", "--limit", "5", "--log-file", str(log_f)]) == 0
        assert not log_f.exists()

        monkeypatch.setenv("EVOLVMEM_PRODUCT_POLICY_FILE", str(pol_file))
        assert backfill_main(["--pg-config", str(hist_file), "--user-id", "jiangli", "--limit", "5", "--log-file", str(log_f)]) == 0
        assert log_f.is_file() and json.loads(log_f.read_text(encoding="utf-8").splitlines()[-1])["ok"] is True

        # Cutover manifest verifier (--mode cutover)
        man_p, rec_p = tmp_path / "man.json", tmp_path / "rec.json"
        man_p.write_text(json.dumps({"total_tables": 5, "classified_tables": 5, "unclassified_tables": []}), encoding="utf-8")
        rec_p.write_text(json.dumps({"ok": True, "unexplained_diff_count": 0, "content_digests_match": True, "counts": {"blocks_pg": 10, "blocks_embedded": 10, "projects_pg": 2, "projects_embedded": 2}}), encoding="utf-8")
        assert run_verification(manifest_path=man_p, reconciliation_path=rec_p, mode="cutover")["ok"] is True
        rec_p.write_text(json.dumps({"ok": True, "unexplained_diff_count": 0, "content_digests_match": True, "counts": {"blocks_pg": 10, "blocks_embedded": 9, "projects_pg": 2, "projects_embedded": 2}}), encoding="utf-8")
        assert run_verification(manifest_path=man_p, reconciliation_path=rec_p, mode="cutover")["ok"] is False
    finally:
        with cfg.connect("postgres", autocommit=True, statement_timeout_ms=60000, lock_timeout_ms=30000) as pconn:
            pconn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(exp_db)))


def test_lan_stdio_mcp_route_and_changes_since_request_id_strip(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from evolvmem import lan_server
    from evolvmem.history_pg.unified_mcp_host import UnifiedMcpHost

    pw_f = tmp_path / "pw"
    pw_f.write_text("dummy", encoding="utf-8")
    pw_f.chmod(0o600)
    ctrl_cfg = PgControlConfig.from_dict({
        "host": "127.0.0.1", "port": 55434, "database": "evolvmem_control",
        "coordinator_role": "c", "coordinator_password_ref": "c",
        "reader_role": "r", "reader_password_ref": "r",
        "secret_files": {"c": str(pw_f), "r": str(pw_f)},
        "allow_loopback_disable_ssl": True,
    })
    tok = "tok-stdio-5b-test"
    tok_sha = hashlib.sha256(tok.encode("utf-8")).hexdigest()
    host = UnifiedMcpHost(PgHistoryConfig(), ctrl_cfg, owner_id="owner1", tokens={tok_sha: {"user_id": "owner1", "device_id": "dev1"}})
    host.control_store = SimpleNamespace(
        get_user_source=lambda owner, uid: {"id": "owner1", "principal_id": "11111111-1111-1111-1111-111111111111", "enabled": True} if uid == "owner1" else None,
        user_enabled=lambda owner, uid: uid == "owner1",
    )
    host._exp_settings = lambda: object()

    seen_calls = []
    def _fake_v2(name, req_args, **kwargs):
        seen_calls.append((name, dict(req_args)))
        assert name == "experience_changes_since"
        assert "request_id" not in req_args
        return {"changes": [], "next_seq": 0}

    monkeypatch.setattr("evolvmem.history_pg.unified_mcp_host.exp_v2_mcp.call_experience_v2_tool", _fake_v2)

    server = lan_server.make_http_server(None, host="127.0.0.1", port=0, library_host=host, allow_legacy=False)
    thr = threading.Thread(target=server.serve_forever, daemon=True)
    thr.start()
    try:
        tok_file = tmp_path / "tok_file"
        tok_file.write_text(tok, encoding="utf-8")
        tok_file.chmod(0o600)

        for route in ("/mcp", "/library/mcp"):
            client_cfg = tmp_path / f"client_{route.strip('/').replace('/', '_')}.json"
            client_cfg.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}{route}", "token_file": str(tok_file)}), encoding="utf-8")
            data_dir = tmp_path / f"data_{route.strip('/').replace('/', '_')}"
            data_dir.mkdir()
            (data_dir / "config.json").write_text(json.dumps({"lan_mcp_client_config": str(client_cfg)}), encoding="utf-8")
            reqs = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "experience_changes_since", "arguments": {"since_seq": 0}}},
            ]
            proc = subprocess.run(
                [sys.executable, "-c", "from evolvmem import mcp_server; mcp_server.main()"],
                input="\n".join(json.dumps(r) for r in reqs) + "\n",
                text=True, capture_output=True, timeout=15, env={**os.environ, "EVOLVMEM_DATA_DIR": str(data_dir)},
            )
            assert proc.returncode == 0, proc.stderr
            resps = [json.loads(line) for line in proc.stdout.splitlines()]
            assert [r["id"] for r in resps] == [1, 2, 3], resps
            assert "experience_changes_since" in {t["name"] for t in resps[1]["result"]["tools"]}
            assert not resps[2]["result"].get("isError"), resps[2]

        assert len(seen_calls) == 2

        bad_cfg = tmp_path / "client_evil.json"
        bad_cfg.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}/evil", "token_file": str(tok_file)}), encoding="utf-8")
        bad_dir = tmp_path / "data_evil"
        bad_dir.mkdir()
        (bad_dir / "config.json").write_text(json.dumps({"lan_mcp_client_config": str(bad_cfg)}), encoding="utf-8")
        proc_bad = subprocess.run(
            [sys.executable, "-c", "from evolvmem import mcp_server; mcp_server.main()"],
            input=json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}}) + "\n",
            text=True, capture_output=True, timeout=15, env={**os.environ, "EVOLVMEM_DATA_DIR": str(bad_dir)},
        )
        assert proc_bad.returncode == 0, proc_bad.stderr
        assert tok not in proc_bad.stdout and tok not in proc_bad.stderr
        assert json.loads(proc_bad.stdout.strip())["error"]["message"] == "LAN MCP unavailable"
    finally:
        server.shutdown()
        server.server_close()


def test_pg_candidate_reader_relative_attachment_and_traversal_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cas_root = tmp_path / "cas"
    att_root = cas_root / "attachments"
    sec_dir = cas_root / ".secrets"
    override_root = tmp_path / "override_att"
    sec_dir.mkdir(parents=True)
    leak_file = sec_dir / "leak.bin"
    leak_file.write_bytes(b"top-secret")
    leak_sha = hashlib.sha256(b"top-secret").hexdigest()

    raw_png = b"\x89PNG\r\n\x1a\nfake-png-5b"
    png_sha = hashlib.sha256(raw_png).hexdigest()
    rel_sub = Path("bc") / f"{png_sha}.png"
    (att_root / rel_sub).parent.mkdir(parents=True)
    (att_root / rel_sub).write_bytes(raw_png)

    alt_bytes = b"override-png-5b"
    alt_sha = hashlib.sha256(alt_bytes).hexdigest()
    alt_rel = Path("ab") / f"{alt_sha}.png"
    (override_root / alt_rel).parent.mkdir(parents=True)
    (override_root / alt_rel).write_bytes(alt_bytes)

    sym_sha = hashlib.sha256(b"sym-5b").hexdigest()
    sym_rel = Path("ff") / f"{sym_sha}.bin"
    (att_root / sym_rel).parent.mkdir(parents=True)
    (att_root / sym_rel).symlink_to(leak_file)

    tamper_sha = hashlib.sha256(b"original").hexdigest()
    tamper_rel = Path("de") / f"{tamper_sha}.bin"
    (att_root / tamper_rel).parent.mkdir(parents=True)
    (att_root / tamper_rel).write_bytes(b"tampered")

    records: dict[str, tuple[tuple[Any, ...], list[tuple[Any, ...]]]] = {
        png_sha: (
            (png_sha, "image/png", len(raw_png), str(rel_sub).replace("\\", "/"), 1, 10, 10),
            [("blk-vis", json.dumps([{"sha256": png_sha}]), True)],
        ),
        alt_sha: (
            (alt_sha, "image/png", len(alt_bytes), str(alt_rel).replace("\\", "/"), 1, 10, 10),
            [("blk-vis", json.dumps([{"sha256": alt_sha}]), True)],
        ),
        leak_sha: (
            (leak_sha, "application/octet-stream", 10, "../.secrets/leak.bin", 1, None, None),
            [("blk-vis", json.dumps([{"sha256": leak_sha}]), True)],
        ),
        sym_sha: (
            (sym_sha, "application/octet-stream", 10, str(sym_rel).replace("\\", "/"), 1, None, None),
            [("blk-vis", json.dumps([{"sha256": sym_sha}]), True)],
        ),
        tamper_sha: (
            (tamper_sha, "application/octet-stream", 8, str(tamper_rel).replace("\\", "/"), 1, None, None),
            [("blk-vis", json.dumps([{"sha256": tamper_sha}]), True)],
        ),
    }

    class _DummyConn:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None
        def execute(self, sql_str, params=()):
            sha = params[0].strip("%") if "LIKE" in sql_str else params[0]
            rec = records.get(sha)
            class _Cur:
                def __init__(self, r):
                    self._r = r
                def fetchone(self):
                    return self._r
                def fetchall(self):
                    return self._r or []
            if "FROM em_history.attachments" in sql_str:
                return _Cur(rec[0] if rec else None)
            return _Cur(rec[1] if rec else [])

    cfg = PgHistoryConfig(cas_root=cas_root, user_history_dbs={"owner1": "db_owner1"})
    monkeypatch.setattr(PgHistoryConfig, "connect", lambda self, dbname, role_kind="reader": _DummyConn())
    base_env = {"EVOLVMEM_CONSOLE_OWNER_ID": "owner1", "EVOLVMEM_HISTORY_CANDIDATE_NAMESPACE": "personal"}

    st1, c1, b1 = handle_pg_history_view("GET", f"/history/attachment/{png_sha}", {}, owner_verified=True, environ=base_env, pg_config=cfg)
    assert (st1, c1, b1) == (200, "image/png", raw_png)

    st2, c2, b2 = handle_pg_history_view(
        "GET", f"/history/attachment/{alt_sha}", {}, owner_verified=True,
        environ={**base_env, "EVOLVMEM_HISTORY_ATTACHMENTS_DIR": str(override_root)}, pg_config=cfg,
    )
    assert (st2, c2, b2) == (200, "image/png", alt_bytes)

    assert handle_pg_history_view("GET", f"/history/attachment/{leak_sha}", {}, owner_verified=True, environ=base_env, pg_config=cfg)[0] == 404
    assert handle_pg_history_view("GET", f"/history/attachment/{sym_sha}", {}, owner_verified=True, environ=base_env, pg_config=cfg)[0] == 404

    records[png_sha] = (records[png_sha][0], [("blk-del", json.dumps([{"sha256": png_sha}]), False)])
    assert handle_pg_history_view("GET", f"/history/attachment/{png_sha}", {}, owner_verified=True, environ=base_env, pg_config=cfg)[0] == 404
    records[png_sha] = (records[png_sha][0], [])
    assert handle_pg_history_view("GET", f"/history/attachment/{png_sha}", {}, owner_verified=True, environ=base_env, pg_config=cfg)[0] == 404

    st6, _, b6 = handle_pg_history_view("GET", f"/history/attachment/{tamper_sha}", {}, owner_verified=True, environ=base_env, pg_config=cfg)
    assert st6 == 409 and json.loads(b6)["error"] == "attachment_conflict"
def test_pg_capture_store_migrated_encrypted_archive_and_traversal_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evolvmem.history_pg.capture_store import PgCaptureStore
    from evolvmem.history_pg.unified_mcp_host import UnifiedMcpHost

    monkeypatch.setenv("EVOLVMEM_DATA_DIR", str(tmp_path / "unused_env"))
    cas_root = tmp_path / "cas"
    data_dir = tmp_path / "data"
    arch_dir = data_dir / "session_archives"
    arch_dir.mkdir(parents=True)
    key = os.urandom(32)
    (data_dir / "archive.key").write_bytes(key)
    transcript = '{"type":"session_meta","payload":{"id":"s-mig"}}\n{"type":"event_msg","payload":{"text":"迁移测试"}}\n'
    blob, _ = ArchiveStorage(Config(data_dir=data_dir, apply_environment=False), key).pack(
        json.dumps({"transcript": transcript}, ensure_ascii=False)
    )
    rel_arch = "session_archives/migrated.bin"
    (data_dir / rel_arch).write_bytes(blob)
    plain_abs = cas_root / "ab" / "cd" / "plain.jsonl"
    plain_abs.parent.mkdir(parents=True)
    plain_abs.write_bytes(transcript.encode("utf-8"))

    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"secret")
    sym_rel = arch_dir / "sym.bin"
    sym_rel.symlink_to(outside)

    class _DummyPool:
        pass

    cfg = PgHistoryConfig(cas_root=cas_root, user_history_dbs={"owner1": "db_owner1"})
    cap = PgCaptureStore(cfg, pool=_DummyPool(), data_dir=data_dir)
    assert cap._read_existing_archive(rel_arch) == transcript.encode("utf-8")
    assert cap._read_existing_archive(str(plain_abs)) == transcript.encode("utf-8")
    for bad in ("", "../outside.bin", "session_archives/../outside.bin", "session_archives/sym.bin", str(outside)):
        with pytest.raises(LanError, match="archive_payload_unavailable"):
            cap._read_existing_archive(bad)

    pw_f = tmp_path / "p.pw"
    pw_f.write_text("x", encoding="utf-8")
    ctrl_cfg = PgControlConfig.from_dict({"host": "127.0.0.1", "port": 55432, "database": "d", "coordinator_role": "c", "coordinator_password_ref": "k", "secret_files": {"k": str(pw_f)}, "allow_loopback_disable_ssl": True})
    host = UnifiedMcpHost(cfg, ctrl_cfg, owner_id="owner1", pool=_DummyPool(), data_dir=data_dir)
    assert host.capture.data_dir == data_dir


def test_pg_capture_upload_recapture_same_request_id(tmp_path: Path) -> None:
    from evolvmem.history_pg.capture_store import PgCaptureStore

    cfg = _base_pg_cfg(tmp_path)
    store = PgCaptureStore(cfg)
    dev_id, sess_id = f"dev-rc-{uuid.uuid4().hex[:6]}", f"sess-rc-{uuid.uuid4().hex[:6]}"
    raw_a = ('{"type":"session_meta","payload":{"id":"' + sess_id + '"}}\n{"type":"event_msg","payload":{"text":"vA"}}\n').encode("utf-8")
    raw_b = ('{"type":"session_meta","payload":{"id":"' + sess_id + '"}}\n{"type":"event_msg","payload":{"text":"vB"}}\n').encode("utf-8")
    sha_a, sha_b = hashlib.sha256(raw_a).hexdigest(), hashlib.sha256(raw_b).hexdigest()
    req_a, req_b = f"archive-{uuid.uuid4().hex[:8]}-a-0", f"archive-{uuid.uuid4().hex[:8]}-b-0"
    r1 = store.upload("jiangli", {
        "device_id": dev_id, "session_id": sess_id, "project": "", "sha256": sha_a,
        "total_bytes": len(raw_a), "offset": 0, "content_b64": base64.b64encode(raw_a).decode(),
        "extract": False, "request_id": req_a, "source_order": 100, "current_sha256": sha_a,
    })
    assert r1["status"] == "archived" and r1["current"] is True
    r2 = store.upload("jiangli", {
        "device_id": dev_id, "session_id": sess_id, "project": "", "sha256": sha_b,
        "total_bytes": len(raw_b), "offset": 0, "content_b64": base64.b64encode(raw_b).decode(),
        "extract": False, "request_id": req_b, "source_order": 200, "current_sha256": sha_b,
    })
    assert r2["status"] == "archived" and r2["current"] is True
    r3 = store.upload("jiangli", {
        "device_id": dev_id, "session_id": sess_id, "project": "", "sha256": sha_a,
        "total_bytes": len(raw_a), "offset": 0, "content_b64": base64.b64encode(raw_a).decode(),
        "extract": False, "request_id": req_a, "source_order": 300, "current_sha256": sha_a,
    })
    assert r3["status"] == "archived" and r3["current"] is True and r3["source_order"] == 300 and r3["archive_id"] == r1["archive_id"]
    # Request identity is checked before monotone upload ordering. Exercise both gates.
    stale = {
        "device_id": dev_id, "session_id": sess_id, "project": "", "sha256": sha_a,
        "total_bytes": len(raw_a), "offset": 0, "content_b64": base64.b64encode(raw_a).decode(),
        "extract": False, "request_id": req_a, "source_order": 250, "current_sha256": sha_a,
    }
    with pytest.raises(LanError, match="request_id_conflict"):
        store.upload("jiangli", stale)
    with pytest.raises(LanError, match="upload_metadata_conflict"):
        store.upload("jiangli", {**stale, "request_id": f"fresh-{uuid.uuid4().hex}"})


def test_pg_capture_status_exact_sha256_lookup(tmp_path: Path) -> None:
    from evolvmem.history_pg.capture_store import PgCaptureStore

    cfg = _base_pg_cfg(tmp_path)
    store = PgCaptureStore(cfg)
    dev_id, sess_id = f"dev-st-{uuid.uuid4().hex[:6]}", f"sess-st-{uuid.uuid4().hex[:6]}"
    raw_a = ('{"type":"session_meta","payload":{"id":"' + sess_id + '"}}\n{"type":"event_msg","payload":{"text":"vA"}}\n').encode("utf-8")
    raw_b = ('{"type":"session_meta","payload":{"id":"' + sess_id + '"}}\n{"type":"event_msg","payload":{"text":"vB"}}\n').encode("utf-8")
    sha_a, sha_b = hashlib.sha256(raw_a).hexdigest(), hashlib.sha256(raw_b).hexdigest()

    r1 = store.upload("jiangli", {
        "device_id": dev_id, "session_id": sess_id, "project": "wb-proj", "sha256": sha_a,
        "total_bytes": len(raw_a), "offset": 0, "content_b64": base64.b64encode(raw_a).decode(),
        "extract": False, "request_id": f"st-{uuid.uuid4().hex[:8]}-a", "source_order": 100, "current_sha256": sha_a,
    })
    assert r1["status"] == "archived" and r1["current"] is True
    r2 = store.upload("jiangli", {
        "device_id": dev_id, "session_id": sess_id, "project": "wb-proj", "sha256": sha_b,
        "total_bytes": len(raw_b), "offset": 0, "content_b64": base64.b64encode(raw_b).decode(),
        "extract": False, "request_id": f"st-{uuid.uuid4().hex[:8]}-b", "source_order": 200, "current_sha256": sha_b,
    })
    assert r2["status"] == "archived" and r2["current"] is True

    # Exact sha256 lookup verifies older archived snapshots even after head promoted elsewhere.
    hist_a = store.status("jiangli", {"device_id": dev_id, "session_id": sess_id, "sha256": sha_a})
    assert hist_a["status"] == "archived" and hist_a["source_sha256"] == sha_a and hist_a["archive_id"] == r1["archive_id"]
    assert hist_a["payload_state"] == "available" and hist_a["current"] is False
    miss = store.status("jiangli", {"device_id": dev_id, "session_id": sess_id, "sha256": "0" * 64})
    assert miss["status"] == "not_found"
    with pytest.raises(LanError, match="invalid_transcript_hash"):
        store.status("jiangli", {"device_id": dev_id, "session_id": sess_id, "sha256": "not-a-sha"})
