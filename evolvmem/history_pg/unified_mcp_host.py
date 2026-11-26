"""PG-only unified MCP host compatible with lan_server.make_http_server."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any
import uuid

import psycopg.errors

from evolvmem import manual_experience_mcp, manual_experiences
from evolvmem.experience_v2.delivery import ACK_SPEC, LIST_SPEC, TransportReceipts, confirm, list_deliveries
from evolvmem.experience_v2.pg_experience_store import open_experience_conn
from evolvmem.experience_v2 import mcp_tools as exp_v2_mcp
from evolvmem.experience_v2.control.agent_identity import resolve_mcp_client_info
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.experience_v2.pg_experience_store import (
    PgExperienceStore,
    PgExperienceUnavailableError,
    load_pg_experience_settings,
)
from evolvmem.experience_v2.pipeline.pg_history_reader import PgHistoryEvidenceVerifier, PgHistoryReader
from evolvmem.experience_v2.writer import ExperienceWriteError
from evolvmem.history_pg.candidate_reader import PgHistoryCandidateReader
from evolvmem.history_pg import history_mcp
from evolvmem.history_pg.capture_store import PgCaptureStore
from evolvmem.history_pg.capture_v3 import title_sync_spec, upload_spec
from evolvmem.history_pg.config import (
    HistoryPgBusyError,
    PgHistoryConfig,
    PgHistoryPool,
    PoolLimits,
    load_pg_history_config,
)
from evolvmem.history_pg.continuity_store import PgContinuityStore
from evolvmem.lan_sharing import LanError
from evolvmem.library_foundation import FoundationError, RequestIdentity
from evolvmem.library_host import PROTOCOLS

_EXP_V2_TOOLS = tuple(exp_v2_mcp.EXPERIENCE_V2_MCP_SPECS.keys())
_MANUAL_EXP_TOOLS = tuple(manual_experience_mcp.MANUAL_EXPERIENCE_SPECS.keys())
_TOOL_NAMES = (
    "memory_status", "context_session_start", "context_project_recall", "context_search", "context_read", "context_status",
    "continuity_begin", "continuity_find", "continuity_resume", "continuity_checkpoint", "continuity_list",
    "experience_delivery_list", "experience_delivery_confirm", "experience_recall", "session_archive_upload", "session_archive_status", "session_archive_assign", "session_archive_retry", "session_archive_title_sync",
    "history_projects", "history_search", "history_block",
    *_EXP_V2_TOOLS, *_MANUAL_EXP_TOOLS,
)


def _uuid_for(prefix: str, val: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"evolvmem:{prefix}:{val}"))


def _build_pg_cfg(raw: dict[str, Any]) -> PgHistoryConfig:
    lim_raw = dict(raw.get("pool_limits") or {})
    limits = PoolLimits(
        max_connections=int(lim_raw.get("max_connections", 24)),
        acquire_timeout_s=float(lim_raw.get("acquire_timeout_s", 2.5)),
        statement_timeout_ms=int(lim_raw.get("statement_timeout_ms", 3000)),
        lock_timeout_ms=int(lim_raw.get("lock_timeout_ms", 500)),
    )
    return PgHistoryConfig(
        pool_limits=limits,
        host=str(raw.get("host", "127.0.0.1")),
        port=int(raw.get("port", 55434)),
        admin_user=str(raw.get("admin_user", "postgres")),
        admin_password=str(raw.get("admin_password", "")),
        control_db=str(raw.get("control_db", "evolvmem_control")),
        history_migration_db=str(raw.get("history_migration_db", "evolvmem_history_migration")),
        shared_public_db=str(raw.get("shared_public_db", "evolvmem_shared_public")),
        user_history_dbs=dict(raw["user_history_dbs"]) if "user_history_dbs" in raw and raw["user_history_dbs"] is not None else {},
        device_dbs=dict(raw.get("device_dbs") or {}),
        cas_root=Path(raw.get("cas_root", "~/.local/share/evolvmem-pg-cas")).expanduser(),
        allow_loopback_disable_ssl=bool(raw.get("allow_loopback_disable_ssl", True)),
        control_coordinator_password=str(raw.get("control_coordinator_password", raw.get("admin_password", ""))),
        history_owner_role=str(raw.get("history_owner_role", "evolvmem_history_owner")),
        history_writer_role=str(raw.get("history_writer_role", "evolvmem_history_writer")),
        history_writer_password=str(raw.get("history_writer_password", "")),
        history_reader_role=str(raw.get("history_reader_role", "evolvmem_history_reader")),
        history_reader_password=str(raw.get("history_reader_password", "")),
        container_name=str(raw.get("container_name", "")),
        allow_prod=bool(raw.get("allow_prod", False)),
    )


class UnifiedMcpHost:
    """Stateless-HTTP PG MCP adapter with live em_control enforcement and deadlines."""

    deadline_guard = None  # Managed per-request inside serve_rpc

    def __init__(
        self,
        pg_config: PgHistoryConfig,
        control_config: PgControlConfig,
        *,
        owner_id: str = "",
        tokens: dict[str, dict[str, str]] | None = None,
        request_timeout_seconds: float = 3.0,
        pool: PgHistoryPool | None = None,
        allow_sleep_probe: bool = False,
        experience_config_path: Path | str | None = None,
        data_dir: Path | str | None = None,
        config_path: Path | str | None = None,
        pg_config_path: Path | str | None = None,
        activity_path: Path | str | None = None,
    ) -> None:
        self.pg_config = pg_config
        self.experience_config_path = str(experience_config_path) if experience_config_path else ""
        self.data_dir = str(Path(data_dir).expanduser()) if data_dir else ""
        if not (owner_id or "").strip():
            raise ValueError("missing_owner_id")
        self.control_store = PgConsoleStore(control_config)
        self.owner_id = owner_id.strip()
        self.tokens = dict(tokens or {})
        self.request_timeout_seconds = max(0.1, float(request_timeout_seconds))
        self.pool = pool or PgHistoryPool(pg_config)
        self.capture = PgCaptureStore(pg_config, pool=self.pool, data_dir=self.data_dir or None)
        self.continuity = PgContinuityStore(pg_config, pool=self.pool)
        self.allow_sleep_probe = bool(allow_sleep_probe or os.environ.get("EVOLVMEM_ALLOW_STAGE5_PROBES") == "1")
        receipt_root = Path(self.data_dir) if self.data_dir else pg_config.cas_root
        self.delivery = TransportReceipts(receipt_root / "mcp-delivery-receipts", self._exp_settings)
        self._lock = threading.Lock()
        self._principal_to_user: dict[str, str] = {}
        self._cred_meta: dict[str, dict[str, str]] = {}
        self._config_path = Path(config_path).expanduser() if config_path else None
        self._pg_config_path = Path(pg_config_path).expanduser() if pg_config_path else None
        self._config_sig: tuple[int, int] | None = self._file_sig(self._config_path)
        self._pg_config_sig: tuple[int, int] | None = self._file_sig(self._pg_config_path)
        self._last_reload_check: float = 0.0
        env_act = str(os.environ.get("EVOLVMEM_MCP_ACTIVITY_FILE") or "").strip()
        if activity_path is not None:
            self._activity_path: Path | None = Path(activity_path).expanduser()
        elif env_act:
            self._activity_path = Path(env_act).expanduser()
        elif self._config_path is not None:
            self._activity_path = self._config_path.parent / "mcp-client-activity.json"
        else:
            self._activity_path = None
        self._activity_lock = threading.Lock()
        self._activity_users: dict[str, dict[str, Any]] = self._load_activity_file(self._activity_path)
        self._activity_dirty = False
        self._activity_event = threading.Event()
        self._activity_stop = threading.Event()
        self._activity_thread: threading.Thread | None = None
        if self._activity_path is not None:
            t = threading.Thread(target=self._activity_flush_loop, name="evolvmem-mcp-activity", daemon=True)
            t.start()
            self._activity_thread = t

    @staticmethod
    def _load_activity_file(path: Path | None) -> dict[str, dict[str, Any]]:
        if path is None or not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        if not isinstance(raw, dict) or not isinstance(raw.get("users"), dict):
            return {}
        return {
            str(uid).strip().lower(): dict(meta)
            for uid, meta in raw["users"].items()
            if str(uid).strip() and isinstance(meta, dict)
        }

    def _flush_activity_now(self) -> None:
        if self._activity_path is None:
            return
        with self._activity_lock:
            if not self._activity_dirty:
                return
            snapshot = {
                "version": 1,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "users": deepcopy(self._activity_users),
            }
            self._activity_dirty = False
        tmp = self._activity_path.parent / f".{self._activity_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            self._activity_path.parent.mkdir(parents=True, exist_ok=True)
            raw = (json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, raw)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.chmod(str(tmp), 0o600)
            os.replace(str(tmp), str(self._activity_path))
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            with self._activity_lock:
                self._activity_dirty = True

    def _activity_flush_loop(self) -> None:
        while not self._activity_stop.is_set():
            triggered = self._activity_event.wait(timeout=2.0)
            self._activity_event.clear()
            if triggered and not self._activity_stop.is_set():
                time.sleep(0.5)
            self._flush_activity_now()

    def close(self) -> None:
        """Stop the background telemetry flusher and persist pending activity."""
        self._activity_stop.set()
        self._activity_event.set()
        if self._activity_thread is not None and self._activity_thread.is_alive():
            self._activity_thread.join(timeout=1.5)
        self._flush_activity_now()

    def record_activity(
        self,
        identity: RequestIdentity,
        *,
        event: str,
        tool: str = "",
        client_name: str = "",
        client_ip: str = "",
    ) -> None:
        """Non-blocking client connection telemetry (stores zero secrets)."""
        try:
            with self._lock:
                meta = dict(self._cred_meta.get(identity.credential_id) or {})
                fallback_uid = self._principal_to_user.get(identity.principal_id, "")
            uid = str(meta.get("user_id") or fallback_uid or "").strip().lower()
            if not uid:
                return
            dev_id = str(meta.get("device_id") or "default").strip() or "default"
            tok_id = str(meta.get("token_id") or "").strip()[:12]
            now = datetime.now(timezone.utc).isoformat()
            ev = str(event or "mcp").strip()[:80]
            tl = str(tool or "").strip()[:80]
            cn = str(client_name or "").strip()[:80]
            ip = str(client_ip or "").strip()[:64]
            with self._activity_lock:
                u = self._activity_users.get(uid)
                if not isinstance(u, dict):
                    u = {
                        "first_seen_at": now,
                        "request_count": 0,
                        "mcp_request_count": 0,
                        "zip_download_count": 0,
                        "devices": {},
                    }
                    self._activity_users[uid] = u
                if not u.get("first_seen_at"):
                    u["first_seen_at"] = now
                u["last_seen_at"] = now
                u["last_event"] = ev
                if tl:
                    u["last_tool"] = tl
                if cn:
                    u["last_client"] = cn
                u["last_device_id"] = dev_id
                if tok_id:
                    u["last_token_id"] = tok_id
                if ip:
                    u["last_ip"] = ip
                u["request_count"] = int(u.get("request_count") or 0) + 1
                if ev == "zip_download":
                    u["zip_downloaded_at"] = now
                    u["zip_download_count"] = int(u.get("zip_download_count") or 0) + 1
                else:
                    u["last_mcp_at"] = now
                    u["mcp_request_count"] = int(u.get("mcp_request_count") or 0) + 1
                devs = u.get("devices")
                if not isinstance(devs, dict):
                    devs = {}
                    u["devices"] = devs
                d = devs.get(dev_id)
                if not isinstance(d, dict):
                    d = {
                        "first_seen_at": now,
                        "request_count": 0,
                        "mcp_request_count": 0,
                    }
                    devs[dev_id] = d
                if tok_id:
                    d["token_id"] = tok_id
                d["last_seen_at"] = now
                d["last_event"] = ev
                if tl:
                    d["last_tool"] = tl
                if cn:
                    d["last_client"] = cn
                if ip:
                    d["last_ip"] = ip
                d["request_count"] = int(d.get("request_count") or 0) + 1
                if ev == "zip_download":
                    d["zip_downloaded_at"] = now
                else:
                    d["mcp_request_count"] = int(d.get("mcp_request_count") or 0) + 1
                self._activity_dirty = True
                self._activity_event.set()
        except Exception:
            pass

    @staticmethod
    def _file_sig(path: Path | None) -> tuple[int, int] | None:
        if path is None:
            return None
        try:
            st = path.stat()
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    def _maybe_reload_configs(self, *, force: bool = False) -> None:
        cfg_path = getattr(self, "_config_path", None)
        pg_cfg_path = getattr(self, "_pg_config_path", None)
        if cfg_path is None and pg_cfg_path is None:
            return
        now_m = time.monotonic()
        if not force and (now_m - self._last_reload_check) < 0.5:
            return
        with self._lock:
            now_m = time.monotonic()
            if not force and (now_m - self._last_reload_check) < 0.5:
                return
            self._last_reload_check = now_m
            if self._config_path is not None:
                sig = self._file_sig(self._config_path)
                if sig is not None and sig != self._config_sig:
                    try:
                        raw = json.loads(self._config_path.read_text(encoding="utf-8"))
                        if isinstance(raw, dict) and isinstance(raw.get("tokens"), dict):
                            self.tokens = dict(raw["tokens"])
                            self._config_sig = sig
                    except (OSError, ValueError, TypeError):
                        pass
            if self._pg_config_path is not None:
                psig = self._file_sig(self._pg_config_path)
                if psig is not None and psig != self._pg_config_sig:
                    try:
                        raw_pg = json.loads(self._pg_config_path.read_text(encoding="utf-8"))
                        if isinstance(raw_pg, dict):
                            if isinstance(raw_pg.get("user_history_dbs"), dict):
                                new_user_dbs = {str(k): str(v) for k, v in raw_pg["user_history_dbs"].items() if k and v}
                                self.pg_config.user_history_dbs.update(new_user_dbs)
                                for stale_k in list(self.pg_config.user_history_dbs.keys()):
                                    if stale_k not in new_user_dbs:
                                        self.pg_config.user_history_dbs.pop(stale_k, None)
                            if isinstance(raw_pg.get("device_dbs"), dict):
                                new_dev_dbs = {str(k): str(v) for k, v in raw_pg["device_dbs"].items() if k and v}
                                self.pg_config.device_dbs.update(new_dev_dbs)
                                for stale_k in list(self.pg_config.device_dbs.keys()):
                                    if stale_k not in new_dev_dbs:
                                        self.pg_config.device_dbs.pop(stale_k, None)
                            self._pg_config_sig = psig
                    except (OSError, ValueError, TypeError):
                        pass

    def authenticate(self, token: str, *, deadline=None) -> RequestIdentity | None:
        if not token:
            return None
        self._maybe_reload_configs(force=False)
        tok_sha = hashlib.sha256(token.encode("utf-8")).hexdigest()
        entry = self.tokens.get(tok_sha)
        if not entry:
            self._maybe_reload_configs(force=True)
            entry = self.tokens.get(tok_sha)
        if not entry:
            return None
        user_id = str(entry.get("user_id") or "")
        dev_label = str(entry.get("device_id") or "default")
        try:
            if deadline is not None:
                rows = self._control_rows(
                    """SELECT user_id,principal_id,enabled FROM em_control.console_get_users(%s)
                       WHERE user_id=%s AND enabled""", (self.owner_id, user_id), deadline)
                user_row = rows[0] if len(rows) == 1 else None
            else:
                user_row = self.control_store.get_user_source(self.owner_id, user_id)
        except TimeoutError:
            raise
        except Exception:
            raise FoundationError("catalog_unavailable") from None
        if user_row is None or not user_row.get("enabled"):
            return None
        principal_id = str(user_row["principal_id"])
        cred_id = _uuid_for("cred", tok_sha)
        with self._lock:
            self._principal_to_user[principal_id] = user_id
            cred_meta = getattr(self, "_cred_meta", None)
            if cred_meta is None:
                cred_meta = {}
                self._cred_meta = cred_meta
            cred_meta[cred_id] = {
                "user_id": user_id,
                "device_id": dev_label,
                "token_id": tok_sha[:12],
            }
        return RequestIdentity(
            principal_id=principal_id,
            credential_id=cred_id,
            device_id=_uuid_for("dev", dev_label),
            credential_epoch=1,
        )

    def _control_rows(self, sql, params, deadline):
        from evolvmem.experience_v2.deadline_pg import open_experience_deadline
        from evolvmem.experience_v2.pg_experience_store import PgExperienceSettings
        settings = PgExperienceSettings(control_config=self.control_store.config)
        with open_experience_deadline(settings, role="reader", deadline=deadline) as conn:
            cur = conn.execute(sql, params)
            columns = [d.name for d in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    def _experience_owners(self, user_id, deadline):
        try:
            rows = self._control_rows(
                """SELECT u.user_id
                   FROM em_control.console_get_users(%s) u
                   WHERE u.enabled AND (u.user_id=%s OR EXISTS (
                     SELECT 1 FROM em_control.console_get_grants(%s) g
                     WHERE g.viewer_id=%s AND g.owner_id=u.user_id AND g.experience_read))""",
                (self.owner_id, user_id, self.owner_id, user_id), deadline)
            owners = sorted({row["user_id"] for row in rows if row.get("user_id")})
            return (owners if user_id in owners else [user_id], "")
        except TimeoutError:
            return [user_id], "acl_deadline_exceeded_self_only"
        except Exception:
            return [user_id], "acl_unavailable_self_only"

    def _pitfall_workspace_project(self, user_id, workspace_key, deadline):
        from evolvmem.experience_v2.deadline_pg import connect_with_deadline
        until = min(deadline - .25, time.monotonic() + .2)
        try:
            cfg = self.pg_config
            cfg.validate_non_prod_target()
            dsn = cfg.dsn_for_role(cfg.resolve_user_history_db(user_id), role_kind="reader")
            with connect_with_deadline(dsn, deadline=until) as conn:
                rows = conn.execute("""WITH bindings AS (
                    SELECT project FROM em_runtime.context_project_workspace_bindings
                    WHERE workspace_fingerprint=%s AND state='active'
                    UNION
                    SELECT f.project FROM em_runtime.continuity_focus f
                    JOIN em_runtime.continuity_workstreams w ON w.id=f.workstream_id AND w.project=f.project
                    WHERE f.workspace_fingerprint=%s AND w.workspace_fingerprint=f.workspace_fingerprint AND w.status='open')
                    SELECT project FROM bindings b WHERE btrim(b.project) <> '' AND NOT EXISTS (
                    SELECT 1 FROM em_history.management_trash t WHERE t.kind='project'
                    AND COALESCE(NULLIF(t.project,''),t.key)=b.project) LIMIT 2""", (workspace_key,workspace_key)).fetchall()
            return rows[0][0] if len(rows) == 1 else ""
        except (TimeoutError, psycopg.Error, ValueError):
            return ""

    def _resolve_user_id(self, identity: RequestIdentity, *, deadline=None) -> str:
        if deadline is not None:
            try:
                rows = self._control_rows(
                    """SELECT user_id FROM em_control.console_get_users(%s)
                       WHERE principal_id=%s AND enabled""", (self.owner_id, identity.principal_id), deadline)
            except TimeoutError:
                raise
            except Exception:
                raise FoundationError("catalog_unavailable") from None
            if len(rows) != 1:
                raise FoundationError("unauthorized")
            return str(rows[0]["user_id"])
        with self._lock:
            uid = self._principal_to_user.get(identity.principal_id)
        if uid is None:
            for row in self.control_store.list_users(self.owner_id):
                if row["principal_id"] == identity.principal_id:
                    uid = row["id"]
                    with self._lock:
                        self._principal_to_user[identity.principal_id] = uid
                    break
        if uid is None or not self.control_store.user_enabled(self.owner_id, uid):
            raise FoundationError("unauthorized")
        return uid

    def _tool_specs(self) -> list[dict[str, Any]]:
        specs: list[dict[str, Any]] = []
        for name in _TOOL_NAMES:
            if name == "experience_recall":
                specs.append(deepcopy(exp_v2_mcp.EXPERIENCE_RECALL_SPEC))
            elif name == "experience_delivery_list":
                specs.append(deepcopy(LIST_SPEC))
            elif name == "experience_delivery_confirm":
                specs.append(deepcopy(ACK_SPEC))
            elif name in history_mcp.SPECS:
                specs.append(deepcopy(history_mcp.SPECS[name]))
            elif name in exp_v2_mcp.EXPERIENCE_V2_MCP_SPECS:
                specs.append(deepcopy(exp_v2_mcp.EXPERIENCE_V2_MCP_SPECS[name]))
            elif name in manual_experience_mcp.MANUAL_EXPERIENCE_SPECS:
                specs.append(deepcopy(manual_experience_mcp.MANUAL_EXPERIENCE_SPECS[name]))
            elif name == "session_archive_upload":
                specs.append(upload_spec())
            elif name == "session_archive_title_sync":
                specs.append(title_sync_spec())
            elif name == "continuity_checkpoint":
                specs.append({
                    "name": name,
                    "description": (
                        "Save or update workstream checkpoint under revision CAS. Pass workstream_id and "
                        "expected_checkpoint_revision (or expected_revision) from continuity_begin/resume to prevent parallel overwrites."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "workstream_id": {"type": "string"},
                            "action": {"type": "string"},
                            "project": {"type": "string"},
                            "project_hint": {"type": "string"},
                            "workspace_path": {"type": "string"},
                            "device_id": {"type": "string"},
                            "summary": {"type": "string"},
                            "objective": {"type": "string"},
                            "next_step": {"type": "string"},
                            "next_action": {"type": "string"},
                            "expected_checkpoint_revision": {"type": "integer", "minimum": 0},
                            "expected_revision": {"type": "integer", "minimum": 0},
                            "expected_state_version": {"type": "integer", "minimum": 0},
                            "expected_focus_revision": {"type": "integer", "minimum": 0},
                            "make_focus": {"type": "boolean"},
                            "adopted_experiences": {"type": "array", "items": {"type": "string"}},
                            "request_id": {"type": "string"},
                        },
                        "additionalProperties": True,
                    },
                    "annotations": {"readOnlyHint": False},
                })
            elif name == "continuity_find":
                specs.append({
                    "name": name,
                    "description": (
                        "Read-only keyword search over continuity workstreams, project names, Chinese aliases, "
                        "and checkpoint contents. Never switches focus."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "project": {"type": "string"},
                            "project_hint": {"type": "string"},
                            "workspace_path": {"type": "string"},
                            "status": {"type": "string"},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                        },
                        "additionalProperties": True,
                    },
                    "annotations": {"readOnlyHint": True},
                })
            else:
                specs.append({
                    "name": name,
                    "description": f"PG-backed EvolvMem tool: {name}",
                    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": True},
                    "annotations": {"readOnlyHint": name in (
                        "memory_status", "context_session_start", "context_project_recall", "context_search",
                        "context_read", "context_status", "continuity_resume", "continuity_find", "continuity_list",
                        "experience_recall", "session_archive_status", "history_projects", "history_search", "history_block",
                    )},
                })
        return specs

    def _exp_settings(self):
        env_override = dict(os.environ)
        if self.experience_config_path and not env_override.get("EVOLVMEM_EXPERIENCE_PG_CONFIG"):
            env_override["EVOLVMEM_EXPERIENCE_PG_CONFIG"] = self.experience_config_path
        return load_pg_experience_settings(env_override)

    def _handle_tool(self, user_id: str, identity: RequestIdentity, name: str, args: dict[str, Any], timeout_ms: int, *, deadline=None) -> dict[str, Any]:
        if name == "experience_delivery_list":
            with open_experience_conn(self._exp_settings(), role="reader") as conn:
                return list_deliveries(conn, user_id, args)
        if name == "experience_delivery_confirm":
            with open_experience_conn(self._exp_settings(), role="coordinator") as conn:
                return confirm(conn, user_id, args)
        if name in history_mcp.SPECS:
            history_mcp.validate(name, args)
        if name == "memory_status" and self.allow_sleep_probe and isinstance(args.get("_sleep_seconds"), (int, float)):
            sec = float(args["_sleep_seconds"])
            with self.pool.connection(self.pg_config.resolve_user_history_db(user_id), role_kind="reader", statement_timeout_ms=timeout_ms) as conn:
                conn.execute("SELECT pg_sleep(%s)", (sec,))
        if name in ("session_archive_upload", "session_archive_status", "session_archive_assign", "session_archive_retry", "session_archive_title_sync"):
            if name == "session_archive_upload" and args.get("archive_format") == "evm3":
                device = str(args.get("device_id") or "").strip()
                if identity.device_id not in (device, _uuid_for("dev", device)):
                    raise LanError("archive_device_mismatch")
            fn = {
                "session_archive_upload": self.capture.upload,
                "session_archive_status": self.capture.status,
                "session_archive_assign": self.capture.assign,
                "session_archive_retry": self.capture.retry,
                "session_archive_title_sync": self.capture.sync_titles,
            }[name]
            return fn(user_id, args, statement_timeout_ms=timeout_ms)
        if name == "experience_recall":
            try:
                exp_settings = self._exp_settings()
            except PgExperienceUnavailableError as exc:
                if str(exc) == "pg_experience_unconfigured":
                    return {"results": [], "cases": [], "methods": [], "count": 0, "llm_calls": 0}
                raise LanError("pg_experience_unavailable") from exc
            attr = resolve_mcp_client_info(None, actor=user_id, default_client="unified-mcp")
            until = deadline if deadline is not None else time.monotonic() + min(timeout_ms, 1800)/1000
            owners, acl_reason = self._experience_owners(user_id, until)
            if args.get("surface") == "instant-trigger" and not args.get("project") and args.get("workspace_key"):
                args = {**args, "project":self._pitfall_workspace_project(user_id, args["workspace_key"], until)}
            res = exp_v2_mcp.call_pg_experience_recall(args, owner_id=user_id, attribution=attr,
                settings=exp_settings, deadline=until, authorized_owner_ids=owners)
            if acl_reason and isinstance(res, dict):
                res.setdefault("diagnostics", {})["authorization"] = acl_reason
            if isinstance(res, dict) and res.get("error"):
                raise LanError(str(res["error"]))
            items = list(res.get("results") or [])
            return {**res, "count": len(items), "llm_calls": 0}
        if name in _EXP_V2_TOOLS:
            req_args = dict(args)
            if name in ("experience_changes_since", "experience_feedback_report"):
                req_args.pop("request_id", None)
            if name == "experience_propose":
                req_id = req_args.get("request_id")
                if not isinstance(req_id, str) or len(req_id) < 8 or len(req_id) > 128:
                    raise LanError("invalid_request_id")
                tok_sha = hashlib.sha256(req_id.encode("utf-8")).hexdigest()
                if tok_sha in self.tokens:
                    raise LanError("invalid_request_id")
            attr = resolve_mcp_client_info(None, actor=user_id, default_client="unified-mcp")
            gate_hook = None
            if name == "experience_propose":
                verifier = PgHistoryEvidenceVerifier(PgHistoryReader(self.pg_config, user_id=user_id, data_dir=self.data_dir or None))
                def _pg_gate(conn, uid):
                    l0 = exp_v2_mcp.run_l0_gate(conn, uid, evidence_verifier=verifier, require_evidence=True)
                    if l0["verdict"] != "pass":
                        return l0
                    conn.execute("UPDATE experience_proposals SET state = 'review', updated_at = now() WHERE uid = %s", (uid,))
                    return l0
                gate_hook = _pg_gate
            try:
                exp_settings = self._exp_settings()
                return exp_v2_mcp.call_experience_v2_tool(
                    name, req_args, owner_id=user_id, actor_id=user_id, attribution=attr,
                    gate_hook=gate_hook, settings=exp_settings,
                )
            except PgExperienceUnavailableError as exc:
                raise LanError("pg_experience_unavailable") from exc
            except manual_experience_mcp.ManualMcpError as exc:
                raise LanError(str(exc)) from exc
        if name in _MANUAL_EXP_TOOLS:
            req_args = dict(args)
            space = req_args.pop("space", "personal")
            if space == "public":
                raise LanError("public_write_forbidden")
            if space != "personal":
                raise LanError("invalid_space")
            if name not in ("manual_experience_save", "manual_experience_update"):
                req_args.pop("request_id", None)
            spec = manual_experience_mcp.MANUAL_EXPERIENCE_SPECS[name]["inputSchema"]
            if set(req_args) - set(spec["properties"]) or set(spec.get("required", [])) - set(req_args):
                raise LanError("invalid_arguments")
            if "category" in req_args and req_args["category"] not in manual_experiences.CATEGORIES:
                raise LanError("invalid_arguments")
            try:
                settings = self._exp_settings()
                store = PgExperienceStore(settings)
                src = {"user_id": user_id}
                if name in ("manual_experience_save", "manual_experience_update"):
                    request_id = req_args.get("request_id")
                    if (not isinstance(request_id, str) or not 8 <= len(request_id) <= 128
                            or hashlib.sha256(request_id.encode()).hexdigest() in self.tokens):
                        raise LanError("invalid_request_id")
                    from evolvmem.experience_v2.pg_experience_store import PG_NOTE_ID
                    action = "update" if name == "manual_experience_update" else "create"
                    body = manual_experiences._write_params_with({**req_args, "action": action}, PG_NOTE_ID)
                    _, out = store.write(src, user_id, body, req_args, validate_new=manual_experience_mcp._validate_save_text)
                    return out
                cat, qry, pg_num, pg_sz, del_flag = manual_experiences._read_params({**req_args, "page_size": 10})
                res = store.read(src, {**req_args, "page_size": 10}, category=cat, query=qry, page=pg_num, page_size=pg_sz, deleted=del_flag)
                for row in res["rows"]:
                    trunc = []
                    for field, lim in (("problem", 300), ("solution", 600), ("reusable_experience", 600)):
                        if len(row[field]) > lim:
                            row[field] = row[field][:lim - 1] + "…"
                            trunc.append(field)
                    if trunc:
                        row["truncated_fields"] = trunc
                return {"ok": True, "rows": res["rows"], "total": res["total"]}
            except PgExperienceUnavailableError as exc:
                raise LanError("pg_experience_unavailable") from exc
            except ExperienceWriteError as exc:
                raise LanError(exc.code) from exc
            except (manual_experience_mcp.ManualMcpError, manual_experiences.ManualExperienceError) as exc:
                raise LanError(getattr(exc, "code", str(exc))) from exc
        if name in ("history_projects", "history_search", "history_block"):
            with PgHistoryCandidateReader(
                self.pg_config,
                dbname=self.pg_config.resolve_user_history_db(user_id),
                user_id=user_id,
            ) as reader:
                if name == "history_projects":
                    return {"projects": reader.projects()}
                if name == "history_search":
                    return {"items": history_mcp.search(reader, args)}
                return {"turns": reader.block_turn_page(**args)}
        return self.continuity.dispatch(user_id, name, args, statement_timeout_ms=timeout_ms)

    def serve_rpc(self, identity: RequestIdentity, request: dict[str, Any], *, publish, session_id=None, client_hint=None, deadline=None) -> None:
        method = request.get("method")
        req_id = request.get("id")
        if method and str(method).startswith("notifications/"):
            publish(None)
            return
        if method == "initialize":
            params = request.get("params") or {}
            requested = str(params.get("protocolVersion") or "").strip()
            proto = requested if requested in PROTOCOLS else PROTOCOLS[0]
            publish({
                "jsonrpc": "2.0", "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "evolvmem-pg-unified", "version": "0.1"},
                    "instructions": "PG-backed unified EvolvMem MCP service.",
                },
            })
            return
        if method == "ping":
            publish({"jsonrpc": "2.0", "id": req_id, "result": {}})
            return
        if method == "tools/list":
            publish({"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._tool_specs()}})
            return
        if method != "tools/call":
            publish({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "method_not_found"}})
            return

        params = request.get("params") or {}
        tool_name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if tool_name not in _TOOL_NAMES or not isinstance(args, dict):
            payload = {"error": "unknown_tool", "authenticated_user": identity.principal_id}
            publish({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": True}})
            return

        timeout_s = float(args.get("_timeout_seconds") or self.request_timeout_seconds) if self.allow_sleep_probe else self.request_timeout_seconds
        if tool_name == "experience_recall":
            requested_ms = args.get("timeout_ms", 1800)
            if not exp_v2_mcp.valid_experience_recall_args(args):
                publish({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps({"error": "invalid_arguments"})}], "isError": True}})
                return
            timeout_s = min(timeout_s, 1.8, requested_ms/1000)
        timeout_ms = max(1, int(timeout_s * 1000))
        t0 = time.monotonic()
        until = min(t0 + timeout_s, deadline) if deadline is not None else t0 + timeout_s
        timeout_ms = max(1, int((until-t0)*1000))
        try:
            if tool_name == "experience_recall":
                user_id = self._resolve_user_id(identity, deadline=until)
                res = self._handle_tool(user_id, identity, tool_name, args, timeout_ms, deadline=until)
            else:
                user_id = self._resolve_user_id(identity)
                res = self._handle_tool(user_id, identity, tool_name, args, timeout_ms)
            if (tool_name == "experience_recall" and time.monotonic() >= until
                    or time.monotonic() - t0 > timeout_s + 0.25):
                raise TimeoutError("request_deadline_exceeded")
            out = dict(res)
            out["authenticated_user"] = identity.principal_id
            reply = {
                "jsonrpc": "2.0", "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "isError": False},
            }
            if tool_name == "experience_recall" and args.get("mode") != "hook" and out.get("results"):
                receipt = self.delivery.prepare(user_id, args["session_id"], out["results"])
                try:
                    if time.monotonic() >= until:
                        raise TimeoutError("request_deadline_exceeded")
                    publish(reply)
                except BaseException:
                    receipt.unlink(missing_ok=True)
                    raise
                self.delivery.sent(receipt)
            else:
                publish(reply)
        except (LanError, FoundationError) as exc:
            code = exc.code if isinstance(exc, FoundationError) else str(exc)
            err = {"error": code, "authenticated_user": identity.principal_id}
            publish({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(err)}], "isError": True}})
        except ValueError:
            err = {"error": "invalid_arguments", "authenticated_user": identity.principal_id}
            publish({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(err)}], "isError": True}})
        except HistoryPgBusyError:
            err = {"error": "pg_busy", "authenticated_user": identity.principal_id}
            publish({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(err)}], "isError": True}})
        except (psycopg.errors.QueryCanceled, TimeoutError):
            err = {"error": "request_timeout", "authenticated_user": identity.principal_id}
            publish({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(err)}], "isError": True}})


def main() -> int:
    from evolvmem import lan_server
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=19378)
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    raw = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if raw.get("pg_config_path"):
        os.environ.setdefault("EVOLVMEM_HISTORY_PG_CONFIG", str(raw["pg_config_path"]))
    if raw.get("experience_config_path"):
        os.environ.setdefault("EVOLVMEM_EXPERIENCE_PG_CONFIG", str(raw["experience_config_path"]))
    if raw.get("data_dir"):
        os.environ.setdefault("EVOLVMEM_DATA_DIR", str(raw["data_dir"]))
    if raw.get("owner_id"):
        os.environ.setdefault("EVOLVMEM_CONSOLE_OWNER_ID", str(raw["owner_id"]).strip())
    pg_cfg = load_pg_history_config(Path(raw["pg_config_path"])) if raw.get("pg_config_path") else _build_pg_cfg(raw["pg_config"])
    ctrl_cfg = PgControlConfig.from_file(Path(raw["control_config_path"]))
    host = UnifiedMcpHost(
        pg_cfg, ctrl_cfg,
        owner_id=str(raw.get("owner_id") or "").strip(),
        tokens=raw.get("tokens") or {},
        request_timeout_seconds=float(raw.get("request_timeout_seconds", 3.0)),
        allow_sleep_probe=bool(raw.get("allow_sleep_probe", False)),
        experience_config_path=raw.get("experience_config_path"),
        data_dir=raw.get("data_dir"),
        config_path=Path(args.config),
        pg_config_path=Path(raw["pg_config_path"]) if raw.get("pg_config_path") else None,
    )
    server = lan_server.make_http_server(None, host=args.host, port=args.port, library_host=host, allow_legacy=False)
    from evolvmem.experience_v2.outcome_worker import start_worker
    stop = start_worker(host._exp_settings, host.capture) if host.experience_config_path or os.getenv('EVOLVMEM_EXPERIENCE_PG_CONFIG') else None
    try:
        server.serve_forever()
    finally:
        if stop is not None:
            stop.set()
        host.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
