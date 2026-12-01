"""Unit tests for client-reported session titles across PG and SQLite capture paths."""
from __future__ import annotations

import json
import unittest

from evolvmem.history_pg.capture_store import PgCaptureStore
from evolvmem.history_pg.capture_v3 import title_sync_spec, upload_spec
from evolvmem.history_pg.session_titles import (
    CLIENT_TITLE_META_PREFIX,
    history_session_title,
    load_client_session_title,
    normalize_client_session_title,
    save_client_session_title,
)
from evolvmem.history_pg import unified_mcp_host
from evolvmem.lan_capture import CAPTURE_TOOLS, capture_specs
from evolvmem.lan_sharing import LanError
from evolvmem.library_foundation.routing import TOOL_ACTIONS


class _FakeResult:
    def __init__(self, rows=None, rowcount=0):
        self._rows = list(rows or [])
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self):
        self.meta: dict[str, str] = {}
        self.blocks: dict[str, dict] = {}
        self.excluded_sids: set[str] = set()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql: str, params=()):
        q = " ".join(sql.split())
        if q.startswith("SELECT value FROM em_history.candidate_meta WHERE key = %s"):
            key = params[0]
            return _FakeResult([(self.meta[key],)] if key in self.meta else [])
        if q.startswith("INSERT INTO em_history.candidate_meta"):
            self.meta[params[0]] = params[1]
            return _FakeResult(rowcount=1)
        if q.startswith("UPDATE em_history.blocks SET title = %s"):
            clean, live_bid, sid, dev, _, _, _ = params
            changed = 0
            for bid, blk in self.blocks.items():
                if blk["kind"] == "split_segment" or bid.startswith("split-"):
                    continue
                if bid != live_bid and blk["native_session_id"] != sid:
                    continue
                if dev and blk["native_device_id"] not in ("", dev) and blk["device_id"] not in ("", dev):
                    continue
                if blk["title"] != clean:
                    blk["title"] = clean
                    changed += 1
            return _FakeResult(rowcount=changed)
        if q.startswith("SELECT DISTINCT session_id FROM em_runtime.lan_session_uploads"):
            sids = set(params[0])
            return _FakeResult([(s,) for s in sorted(sids & self.excluded_sids)])
        raise AssertionError(f"Unexpected SQL: {q}")


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    def connection(self, dbname, role_kind="writer", statement_timeout_ms=None):
        return self._conn


class _FakeCfg:
    cas_root = "."

    def resolve_user_history_db(self, user_id):
        return f"evolvmem_history_{user_id}"


class TestClientSessionTitles(unittest.TestCase):
    def test_normalize_and_history_session_title_preference(self):
        self.assertEqual(normalize_client_session_title("  msku-->sku \n\t "), "msku-->sku")
        self.assertEqual(normalize_client_session_title("品类共性"), "品类共性")
        self.assertEqual(normalize_client_session_title("Guardian review"), "")
        self.assertEqual(normalize_client_session_title("   "), "")
        self.assertEqual(len(normalize_client_session_title("a" * 300)), 160)

        msgs = [{"role": "user", "content": "根据表二进行表一的映射填写"}]
        self.assertEqual(history_session_title(msgs, client_title="msku-->sku"), "msku-->sku")
        self.assertEqual(history_session_title(msgs, client_title=""), "根据表二进行表一的映射填写")
        self.assertEqual(history_session_title(msgs, client_title="Guardian review"), "根据表二进行表一的映射填写")

    def test_save_and_load_propagates_to_blocks_and_protects_splits(self):
        conn = _FakeConn()
        conn.blocks["live-sess-1"] = {
            "kind": "live_session",
            "native_session_id": "sess-1",
            "native_device_id": "dev-1",
            "device_id": "dev-1",
            "title": "根据表二进行表一的映射填写",
        }
        conn.blocks["split-sess-1-a"] = {
            "kind": "split_segment",
            "native_session_id": "sess-1",
            "native_device_id": "dev-1",
            "device_id": "dev-1",
            "title": "手动拆分标题",
        }
        conn.blocks["live-sess-1-other-dev"] = {
            "kind": "live_session",
            "native_session_id": "sess-1",
            "native_device_id": "dev-2",
            "device_id": "dev-2",
            "title": "其他设备同名会话",
        }

        res = save_client_session_title(
            conn,
            session_id="sess-1",
            title="msku-->sku",
            device_id="dev-1",
            updated_at="2026-11-26T09:00:00Z",
        )
        self.assertTrue(res["saved"])
        self.assertEqual(res["updated_blocks"], 1)
        self.assertEqual(load_client_session_title(conn, "sess-1"), "msku-->sku")
        self.assertEqual(conn.blocks["live-sess-1"]["title"], "msku-->sku")
        self.assertEqual(conn.blocks["split-sess-1-a"]["title"], "手动拆分标题")
        self.assertEqual(conn.blocks["live-sess-1-other-dev"]["title"], "其他设备同名会话")

        # Older updated_at must not revert a newer rename
        stale = save_client_session_title(
            conn,
            session_id="sess-1",
            title="旧标题",
            device_id="dev-1",
            updated_at="2026-11-26T08:00:00Z",
        )
        self.assertFalse(stale["saved"])
        self.assertTrue(stale.get("stale"))
        self.assertEqual(conn.blocks["live-sess-1"]["title"], "msku-->sku")

        # Newer rename succeeds
        renamed = save_client_session_title(
            conn,
            session_id="sess-1",
            title="品类共性",
            device_id="dev-1",
            updated_at="2026-11-26T09:05:00Z",
        )
        self.assertTrue(renamed["saved"])
        self.assertEqual(conn.blocks["live-sess-1"]["title"], "品类共性")
        meta = json.loads(conn.meta[f"{CLIENT_TITLE_META_PREFIX}sess-1"])
        self.assertEqual(meta["title"], "品类共性")

    def test_capture_store_sync_titles_and_specs(self):
        conn = _FakeConn()
        conn.blocks["live-s1"] = {
            "kind": "live_session",
            "native_session_id": "s1",
            "native_device_id": "win-1",
            "device_id": "win-1",
            "title": "第一句话",
        }
        conn.excluded_sids.add("s-subagent")

        store = object.__new__(PgCaptureStore)
        store.config = _FakeCfg()
        store.pool = _FakePool(conn)

        out = store.sync_titles(
            "jiangli",
            {
                "device_id": "win-1",
                "titles": [
                    {"session_id": "s1", "title": "商品参数字段", "updated_at": "2026-11-26T10:00:00Z"},
                    {"session_id": "s-subagent", "title": "不应写入", "updated_at": "2026-11-26T10:00:00Z"},
                    {"session_id": "s-guard", "title": "Guardian review"},
                ],
            },
        )
        self.assertEqual(out, {"ok": True, "received": 3, "saved": 1, "updated_blocks": 1})
        self.assertEqual(conn.blocks["live-s1"]["title"], "商品参数字段")
        self.assertEqual(load_client_session_title(conn, "s-subagent"), "")

        with self.assertRaises(LanError):
            store.sync_titles("jiangli", {"device_id": "", "titles": [{"session_id": "s1", "title": "ok"}]})
        with self.assertRaises(LanError):
            store.sync_titles("jiangli", {"device_id": "win-1", "titles": []})

    def test_specs_and_tool_registration(self):
        specs = capture_specs()
        self.assertIn("session_title", specs["session_archive_upload"]["inputSchema"]["properties"])
        self.assertNotIn("session_title", specs["session_archive_upload"]["inputSchema"]["required"])
        self.assertIn("session_archive_title_sync", CAPTURE_TOOLS)
        self.assertIn("session_archive_title_sync", specs)
        self.assertEqual(TOOL_ACTIONS["session_archive_title_sync"], "write")
        self.assertIn("session_archive_title_sync", unified_mcp_host._TOOL_NAMES)
        self.assertIn("session_title", upload_spec()["inputSchema"]["properties"])
        self.assertNotIn("request_id", title_sync_spec()["inputSchema"]["required"])


if __name__ == "__main__":
    unittest.main()
