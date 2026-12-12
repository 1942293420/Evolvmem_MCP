"""Authentication, client activity buffering, config hot-reload, and MCP tool specs for UnifiedMcpHost."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import time
from typing import Any
import uuid

from evolvmem import manual_experience_mcp
from evolvmem.experience_v2.delivery import ACK_SPEC, LIST_SPEC
from evolvmem.experience_v2.control.pg_console_store import PgControlConfig
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings
from evolvmem.history_pg import history_mcp
from evolvmem.history_pg.capture_v3 import title_sync_spec, upload_spec
from evolvmem.history_pg.config import PgHistoryConfig, PoolLimits, load_pg_history_config
from evolvmem.library_foundation import FoundationError, RequestIdentity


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


class _UnifiedMcpSupportMixin:
    """Provides client activity tracking, token reload, auth, and MCP spec generation."""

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

    def client_identity_meta(self, identity: RequestIdentity | None) -> tuple[str, str, str]:
        """Return (user_id, device_id, principal_id) for an authenticated RequestIdentity."""
        if identity is None or not isinstance(identity, RequestIdentity):
            return ("", "", "")
        with self._lock:
            meta = dict(getattr(self, "_cred_meta", {}).get(identity.credential_id) or {})
            fallback_uid = getattr(self, "_principal_to_user", {}).get(identity.principal_id, "")
        uid = str(meta.get("user_id") or fallback_uid or "").strip()
        dev = str(meta.get("device_id") or "").strip()
        return (uid, dev, str(identity.principal_id or "").strip())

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

    def _tool_specs(self) -> list[dict[str, Any]]:
        from evolvmem.history_pg.unified_mcp_host import _TOOL_NAMES, exp_v2_mcp
        specs: list[dict[str, Any]] = []
        for name in _TOOL_NAMES:
            if name == "experience_recall":
                specs.append(deepcopy(exp_v2_mcp.EXPERIENCE_RECALL_SPEC))
            elif name == "experience_get":
                specs.append(deepcopy(exp_v2_mcp.EXPERIENCE_GET_SPEC))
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
            elif name in ("continuity_begin", "continuity_resume"):
                writing = name == "continuity_begin"
                props = {key: {"type": "string"} for key in
                         ("device_id", "workspace_path", "project", "session_id")}
                if writing:
                    props.update({key: {"type": "string"} for key in
                                  ("summary", "objective", "next_step", "request_id")})
                    props["make_focus"] = {"type": "boolean"}
                else:
                    props.update({"workstream_id": {"type": "string"}, "query": {"type": "string"}})
                specs.append({
                    "name": name,
                    "description": (
                        "Begin a task. Pass the actual session_id to isolate parallel tasks, plus a unique request_id. "
                        "Resume existing work explicitly by ID instead of beginning an unrelated task."
                        if writing else
                        "Read formal progress by workstream_id or query. For ambiguous results choose a candidate first. "
                        "A snapshot is a chat reference, not verified progress. Check workspace_mismatch before acting."
                    ),
                    "inputSchema": {"type": "object", "properties": props, "additionalProperties": True,
                                    "required": ["request_id"] if writing else []},
                    "annotations": {"readOnlyHint": not writing},
                })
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
                            "session_id": {"type": "string"},
                            "completed_steps": {"type": "array", "items": {"type": "string"}},
                            "blockers": {"type": "array", "items": {"type": "string"}},
                            "evidence_refs": {"type": "array", "items": {"type": "string"}},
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
