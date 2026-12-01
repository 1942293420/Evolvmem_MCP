"""Admin-only colleague onboarding, isolated PG DB provisioning, LAN MCP token & client bundle API."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from typing import Any
from urllib.parse import quote, urlparse
import zipfile

from psycopg import sql

from evolvmem.history_pg.config import load_pg_history_config
from evolvmem.history_pg.schema import HISTORY_SQL_FILES, SQL_DIR, _grant_business_db_privileges
from evolvmem.web_v2.common import V2ApiError

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows local syntax/test fallback
    fcntl = None  # type: ignore[assignment]

_USER_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_DEVICE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{2,64}$")
_OPEN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,128}$")
_TOKEN_ID_RE = re.compile(r"^[0-9a-f]{12,64}$")
_RESERVED_USER_IDS = frozenset({
    "postgres", "template0", "template1", "admin", "root", "system",
    "public", "shared", "control", "migration", "default", "anonymous", "guest",
})

_WINDOWS_BUNDLE_FILES = (
    "install-evolvmem.ps1",
    "evolvmem-codex.ps1",
    "decode-transcript.py",
    "evolvmem-sync.cs",
    "AGENTS.evolvmem.md",
)

_CONFIG_THREAD_LOCK = threading.Lock()
_DDL_TIMEOUTS = {"statement_timeout_ms": 60000, "lock_timeout_ms": 30000}


def observe_feishu_directory_member(
    console: Any,
    open_id: str,
    feishu_name: str,
) -> None:
    """Register a directory-verified Feishu open_id in console_pending before binding.

    `em_control.console_upsert_user` (and SQLite legacy) require newly bound open_ids
    to exist in `console_pending` and immediately delete the pending row once bound.
    Only invoke AFTER verifying caller is admin and open_id is an active employee in
    the authoritative local-ops Feishu directory.
    """
    oid = validate_open_id(open_id)
    if not oid:
        return
    clean_name = str(feishu_name or "").strip()[:64] or oid
    if hasattr(console, "observe_login"):
        console.observe_login(oid, clean_name)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_colleague_user_id(raw: Any) -> str:
    uid = str(raw or "").strip().lower()
    if not uid or not _USER_ID_RE.fullmatch(uid) or uid in _RESERVED_USER_IDS:
        raise V2ApiError("invalid_user_id", 400, "账号 ID 需为 2~32 位小写字母/数字/下划线/连字符，且以字母开头")
    return uid


def validate_device_id(raw: Any, fallback_user: str) -> str:
    did = str(raw or "").strip() or f"lan-{fallback_user}"
    if not _DEVICE_ID_RE.fullmatch(did):
        raise V2ApiError("invalid_device_id", 400, "设备标识需为 2~64 位字母、数字、点、下划线或连字符")
    return did


def validate_open_id(raw: Any) -> str:
    oid = str(raw or "").strip()
    if not oid:
        return ""
    if not _OPEN_ID_RE.fullmatch(oid):
        raise V2ApiError("invalid_open_id", 400, "飞书 open_id 格式不合法")
    return oid


def _extract_host_from_origin(origin: str) -> str:
    s = str(origin or "").strip()
    if not s:
        return ""
    parsed = urlparse(s if "://" in s else f"http://{s}")
    return str(parsed.hostname or "").strip()


def resolve_team_paths(env: dict[str, Any] | None = None) -> dict[str, Any]:
    src_env = os.environ if env is None else env
    hist_path = Path(
        str(src_env.get("EVOLVMEM_HISTORY_PG_CONFIG") or "/home/jiangli/.config/evolvmem-pg/history.json")
    ).expanduser()
    mcp_path = Path(
        str(src_env.get("EVOLVMEM_LAN_MCP_CONFIG") or "/home/jiangli/.config/evolvmem-pg/unified-mcp.json")
    ).expanduser()

    sso_enabled = str(src_env.get("EVOLVMEM_COMPANY_SSO") or "").strip().lower() in ("1", "true", "yes")
    sso_origin = str(src_env.get("EVOLVMEM_COMPANY_SSO_PUBLIC_ORIGIN") or "").strip().rstrip("/")
    lan_host = _extract_host_from_origin(str(src_env.get("EVOLVMEM_LAN_PUBLIC_HOST") or sso_origin)) or "192.168.1.135"
    mcp_port = int(str(src_env.get("EVOLVMEM_LAN_MCP_PORT") or "9378").strip() or "9378")
    web_port = int(str(src_env.get("EVOLVMEM_WEB_PORT") or "9377").strip() or "9377")

    mcp_url = str(src_env.get("EVOLVMEM_LAN_MCP_PUBLIC_URL") or f"http://{lan_host}:{mcp_port}/mcp").strip()
    client_zip_url = str(
        src_env.get("EVOLVMEM_LAN_CLIENT_ZIP_URL")
        or (re.sub(r"/mcp/?$", "/client/windows.zip", mcp_url) if re.search(r"/mcp/?$", mcp_url) else f"{mcp_url.rstrip('/')}/client/windows.zip")
    ).strip()
    web_url = str(src_env.get("EVOLVMEM_WEB_PUBLIC_URL") or f"http://{lan_host}:{web_port}").strip().rstrip("/")

    win_dir_candidates = [
        str(src_env.get("EVOLVMEM_WINDOWS_CLIENT_DIR") or "").strip(),
        str(Path(__file__).resolve().parent.parent.parent / "scripts" / "windows"),
        "/home/jiangli/.worktrees/evolvmem-evolution/scripts/windows",
    ]
    win_dir: Path | None = None
    for cand in win_dir_candidates:
        if cand:
            p = Path(cand).expanduser()
            if p.is_dir() and (p / "install-evolvmem.ps1").is_file():
                win_dir = p
                break

    pitfall_candidates = [
        str(Path(__file__).resolve().parent.parent / "pitfall_hook.py"),
        "/home/jiangli/.worktrees/evolvmem-evolution/evolvmem/pitfall_hook.py",
    ]
    pitfall_path: Path | None = None
    for cand in pitfall_candidates:
        p = Path(cand).expanduser()
        if p.is_file():
            pitfall_path = p
            break

    feishu_dir_db = Path(
        str(src_env.get("EVOLVMEM_FEISHU_DIRECTORY_DB") or "/home/jiangli/.local/share/local-ops-monitor/auth.db")
    ).expanduser()
    exp_cfg_path = Path(
        str(src_env.get("EVOLVMEM_EXPERIENCE_PG_CONFIG") or "/home/jiangli/.config/evolvmem-pg/experience-v2.json")
    ).expanduser()
    activity_path = Path(
        str(src_env.get("EVOLVMEM_MCP_ACTIVITY_FILE") or (mcp_path.parent / "mcp-client-activity.json"))
    ).expanduser()

    return {
        "history_cfg_path": hist_path,
        "mcp_cfg_path": mcp_path,
        "experience_cfg_path": exp_cfg_path,
        "activity_path": activity_path,
        "feishu_directory_db": feishu_dir_db,
        "mcp_url": mcp_url,
        "client_zip_url": client_zip_url,
        "mcp_host": _extract_host_from_origin(mcp_url) or lan_host,
        "web_url": web_url,
        "sso_origin": sso_origin or f"http://{lan_host}",
        "sso_enabled": sso_enabled,
        "windows_dir": win_dir,
        "pitfall_path": pitfall_path,
    }


@contextmanager
def _config_file_lock(path: Path):
    lock_path = path.parent / (path.name + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with _CONFIG_THREAD_LOCK:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _atomic_write_json_0600(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.write(fd, raw)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(str(tmp), 0o600)
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _slug_latin_tokens(text: str) -> str:
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9]*", str(text or ""))
    if not tokens:
        return ""
    slug = "_".join(t.lower() for t in tokens[:3])
    slug = re.sub(r"_+", "_", slug).strip("_-")
    return slug[:24]


def suggest_account_id(
    name: str,
    en_name: str = "",
    employee_id: str = "",
    taken_ids: set[str] | None = None,
) -> str:
    """Derive a clean lowercase EvolvMem account ID from Feishu name / en_name / employee_id."""
    taken = {str(x).strip().lower() for x in (taken_ids or set()) if str(x).strip()}
    base = _slug_latin_tokens(en_name)
    if len(base) < 2:
        base = _slug_latin_tokens(name)
    emp_clean = re.sub(r"[^a-z0-9]+", "", str(employee_id or "").lower())
    if len(base) < 2:
        base = f"u_{emp_clean[:12]}" if emp_clean else "u_member"
    if not base[0].isalpha():
        base = f"u_{base}"
    base = base[:24]
    if base in _RESERVED_USER_IDS or not _USER_ID_RE.fullmatch(base):
        base = f"u_{base}"[:24]

    if base not in taken:
        return base
    if emp_clean:
        cand = f"{base[:24]}_{emp_clean[:4]}"[:32]
        if cand not in taken and cand not in _RESERVED_USER_IDS and _USER_ID_RE.fullmatch(cand):
            return cand
    for idx in range(2, 100):
        cand = f"{base[:26]}_{idx}"[:32]
        if cand not in taken and cand not in _RESERVED_USER_IDS:
            return cand
    return f"u_{secrets.token_hex(4)}"


def load_feishu_directory(
    *,
    env: dict[str, Any] | None = None,
    existing_users: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read-only snapshot of active company employees from the local-ops Feishu directory DB."""
    paths = resolve_team_paths(env)
    db_path: Path = paths["feishu_directory_db"]
    empty: dict[str, Any] = {
        "available": False,
        "synced_at": "",
        "sync_status": "unavailable",
        "member_count": 0,
        "departments": [],
        "members": [],
    }
    if not db_path.is_file():
        return empty

    bound_by_oid: dict[str, str] = {}
    taken_ids: set[str] = set()
    for u in (existing_users or []):
        if not isinstance(u, dict):
            continue
        uid = str(u.get("id") or "").strip().lower()
        if uid:
            taken_ids.add(uid)
        oid = str(u.get("open_id") or "").strip()
        if oid and uid:
            bound_by_oid[oid] = uid

    conn = None
    try:
        uri = f"file:{quote(str(db_path))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        sync_row = conn.execute(
            "SELECT revision, status, last_success, error FROM org_sync WHERE id = 1"
        ).fetchone()
        synced_at = ""
        sync_status = ""
        if sync_row is not None:
            sync_status = str(sync_row["status"] or "")
            ls = sync_row["last_success"]
            if isinstance(ls, (int, float)) and ls > 0:
                synced_at = datetime.fromtimestamp(float(ls), tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")

        dept_map = {
            str(r["id"]): str(r["name"] or "").strip()
            for r in conn.execute("SELECT id, name FROM org_departments").fetchall()
            if str(r["id"] or "").strip()
        }

        rows = conn.execute(
            """
            SELECT m.open_id, m.employee_id, m.name, m.en_name,
                   GROUP_CONCAT(ms.department_id, ',') AS dept_ids
            FROM org_members m
            LEFT JOIN org_memberships ms ON ms.open_id = m.open_id
            WHERE m.present = 1 AND m.active = 1
            GROUP BY m.open_id
            ORDER BY m.name COLLATE NOCASE
            """
        ).fetchall()

        all_depts: set[str] = set()
        members: list[dict[str, Any]] = []
        used_suggestions = set(taken_ids)
        for r in rows:
            oid = str(r["open_id"] or "").strip()
            name = str(r["name"] or "").strip()
            en_name = str(r["en_name"] or "").strip()
            emp_id = str(r["employee_id"] or "").strip()
            if not oid or not name:
                continue
            raw_dids = [d.strip() for d in str(r["dept_ids"] or "").split(",") if d.strip()]
            dnames = sorted({dept_map[d] for d in raw_dids if d in dept_map and dept_map[d]})
            for dn in dnames:
                all_depts.add(dn)
            bound_uid = bound_by_oid.get(oid, "")
            if bound_uid:
                sug = bound_uid
            else:
                sug = suggest_account_id(name, en_name, emp_id, used_suggestions)
                used_suggestions.add(sug)
            members.append({
                "open_id": oid,
                "name": name,
                "en_name": en_name,
                "employee_id": emp_id,
                "departments": dnames,
                "department_label": " / ".join(dnames),
                "suggested_id": sug,
                "bound_user_id": bound_uid,
            })

        return {
            "available": True,
            "synced_at": synced_at,
            "sync_status": sync_status,
            "member_count": len(members),
            "departments": sorted(all_depts),
            "members": members,
        }
    except sqlite3.Error:
        return empty
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def resolve_principal_ids(
    *,
    console: Any = None,
    existing_users: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Return {user_id: principal_id} for PG MCP X-EvolvMem-Expected-User header matching."""
    out: dict[str, str] = {}
    if console is not None and getattr(console, "pg_mode", False):
        pg_store = getattr(console, "_pg_store", None)
        expected_owner = getattr(console, "_expected_owner_id", None)
        if pg_store is not None:
            try:
                for row in pg_store.list_users(expected_owner):
                    uid = str(row.get("id") or "").strip().lower()
                    pid = str(row.get("principal_id") or "").strip()
                    if uid and pid:
                        out[uid] = pid
            except Exception:
                pass
    for u in (existing_users or []):
        if not isinstance(u, dict):
            continue
        uid = str(u.get("id") or "").strip().lower()
        pid = str(u.get("principal_id") or "").strip()
        if uid and pid and uid not in out:
            out[uid] = pid
    return out


def _normalize_ts_iso(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, datetime):
        dt = val.astimezone(timezone.utc) if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    if isinstance(val, (int, float)):
        if val <= 0:
            return ""
        try:
            return datetime.fromtimestamp(float(val), tz=timezone.utc).isoformat()
        except (OSError, OverflowError, ValueError):
            return ""
    s = str(val).strip()
    if not s:
        return ""
    try:
        iso_s = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso_s)
        dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except ValueError:
        return s


def _parse_iso_dt(val: Any) -> datetime | None:
    s = _normalize_ts_iso(val)
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _max_iso(*vals: Any) -> str:
    best_dt: datetime | None = None
    best_iso = ""
    for v in vals:
        norm = _normalize_ts_iso(v)
        if not norm:
            continue
        dt = _parse_iso_dt(norm)
        if dt is not None:
            if best_dt is None or dt > best_dt:
                best_dt = dt
                best_iso = norm
        elif not best_iso:
            best_iso = norm
    return best_iso


def collect_member_connection_status(
    *,
    existing_users: list[dict[str, Any]] | None = None,
    history_dbs: dict[str, str] | None = None,
    credentials: list[dict[str, Any]] | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Collect read-only per-member connection, MCP telemetry, history DB, experience, and SSO login status."""
    paths = resolve_team_paths(env)
    hdbs = dict(history_dbs or {})
    users_list = [u for u in (existing_users or []) if isinstance(u, dict)]

    # Source A: MCP client telemetry file
    mcp_users: dict[str, dict[str, Any]] = {}
    act_path: Path = paths["activity_path"]
    if act_path.is_file():
        try:
            act_raw = _read_json_dict(act_path)
            raw_u = act_raw.get("users")
            if isinstance(raw_u, dict):
                mcp_users = {
                    str(k).strip().lower(): dict(v)
                    for k, v in raw_u.items()
                    if str(k).strip() and isinstance(v, dict)
                }
        except Exception:
            mcp_users = {}

    # Load PG config if available
    pg_cfg = None
    hist_cfg_path: Path = paths["history_cfg_path"]
    if hist_cfg_path.is_file():
        try:
            pg_cfg = load_pg_history_config(hist_cfg_path)
        except Exception:
            pg_cfg = None

    # Source B: Per-user PG History DBs
    db_sizes: dict[str, int] = {}
    existing_db_names: set[str] = set()
    db_stats: dict[str, dict[str, Any]] = {}
    if pg_cfg is not None and hdbs:
        unique_dbs = sorted({str(v).strip() for v in hdbs.values() if str(v).strip()})
        if unique_dbs:
            try:
                with pg_cfg.connect("postgres", role_kind="admin", autocommit=True, statement_timeout_ms=1500, lock_timeout_ms=400) as conn:
                    for datname, sz in conn.execute(
                        "SELECT datname, pg_database_size(datname) FROM pg_database WHERE datname = ANY(%s)",
                        (unique_dbs,),
                    ).fetchall():
                        existing_db_names.add(str(datname))
                        db_stats_size = int(sz or 0)
                        db_sizes[str(datname)] = db_stats_size
            except Exception:
                pass
            for db_name in existing_db_names:
                try:
                    with pg_cfg.connect(db_name, role_kind="reader", autocommit=True, statement_timeout_ms=1500, lock_timeout_ms=400) as conn:
                        r = conn.execute(
                            """
                            SELECT
                              (SELECT count(*) FROM em_history.blocks) AS block_count,
                              (SELECT max(observed_last_at) FROM em_history.blocks) AS last_block_at,
                              (SELECT count(*) FROM em_runtime.session_archives) AS archive_count,
                              (SELECT max(created_at) FROM em_runtime.session_archives) AS last_archive_at,
                              (SELECT count(*) FROM em_runtime.lan_session_uploads) AS upload_count,
                              (SELECT max(received_at) FROM em_runtime.lan_session_uploads) AS last_upload_at,
                              (SELECT count(*) FROM em_runtime.context_items) AS context_count,
                              (SELECT max(updated_at) FROM em_runtime.context_items) AS last_context_at,
                              (SELECT max(updated_at) FROM em_runtime.continuity_workstreams) AS last_ws_at,
                              (SELECT count(*) FROM em_runtime.lan_write_requests) AS write_req_count,
                              (SELECT max(created_at) FROM em_runtime.lan_write_requests) AS last_write_at
                            """
                        ).fetchone()
                    if r is not None:
                        db_stats[db_name] = {
                            "exists": True,
                            "size_bytes": db_sizes.get(db_name, 0),
                            "block_count": int(r[0] or 0),
                            "archive_count": int(r[2] or 0),
                            "upload_count": int(r[4] or 0),
                            "context_count": int(r[6] or 0),
                            "write_req_count": int(r[9] or 0),
                            "last_sync_at": _max_iso(r[1], r[3], r[5], r[7], r[8], r[10]),
                        }
                except Exception:
                    db_stats[db_name] = {
                        "exists": True,
                        "size_bytes": db_sizes.get(db_name, 0),
                        "block_count": 0,
                        "archive_count": 0,
                        "upload_count": 0,
                        "context_count": 0,
                        "write_req_count": 0,
                        "last_sync_at": "",
                    }

    # Source C: Shared Experience DB
    exp_notes_by_owner: dict[str, tuple[int, str]] = {}
    exp_imp_by_owner: dict[str, tuple[int, str]] = {}
    exp_cfg_path: Path = paths["experience_cfg_path"]
    if pg_cfg is not None and exp_cfg_path.is_file():
        try:
            exp_db = str(_read_json_dict(exp_cfg_path).get("database") or "evolvmem_experience").strip()
            with pg_cfg.connect(exp_db, role_kind="admin", autocommit=True, statement_timeout_ms=1500, lock_timeout_ms=400) as conn:
                for oid_r, cnt, ts in conn.execute(
                    "SELECT owner_id, count(*) FILTER (WHERE deleted_at IS NULL), max(updated_at) FROM experience_notes GROUP BY owner_id"
                ).fetchall():
                    if oid_r:
                        exp_notes_by_owner[str(oid_r).strip().lower()] = (int(cnt or 0), _normalize_ts_iso(ts))
                for oid_r, cnt, ts in conn.execute(
                    "SELECT owner_id, count(*), max(created_at) FROM retrieval_impressions GROUP BY owner_id"
                ).fetchall():
                    if oid_r:
                        exp_imp_by_owner[str(oid_r).strip().lower()] = (int(cnt or 0), _normalize_ts_iso(ts))
        except Exception:
            pass

    # Source D: Control DB web_sessions & user creation timestamps
    web_login_by_oid: dict[str, str] = {}
    user_created_by_uid: dict[str, datetime] = {}
    if pg_cfg is not None:
        try:
            with pg_cfg.connect(pg_cfg.control_db, role_kind="admin", autocommit=True, statement_timeout_ms=1000, lock_timeout_ms=300) as conn:
                for oid_r, ts in conn.execute(
                    "SELECT open_id, max(created_at) FROM em_control.web_sessions WHERE open_id IS NOT NULL GROUP BY open_id"
                ).fetchall():
                    if oid_r:
                        web_login_by_oid[str(oid_r).strip()] = _normalize_ts_iso(ts)
                for uid_r, c_at in conn.execute(
                    "SELECT user_id, created_at FROM em_control.console_users"
                ).fetchall():
                    dt = _parse_iso_dt(c_at)
                    if uid_r and dt is not None:
                        user_created_by_uid[str(uid_r).strip().lower()] = dt
        except Exception:
            pass

    all_uids: list[str] = []
    seen_uids: set[str] = set()
    user_by_uid: dict[str, dict[str, Any]] = {}
    for u in users_list:
        uid = str(u.get("id") or u.get("user_id") or "").strip().lower()
        if uid and uid not in seen_uids:
            seen_uids.add(uid)
            all_uids.append(uid)
            user_by_uid[uid] = u
    for k in hdbs.keys():
        uid = str(k).strip().lower()
        if uid and uid not in seen_uids:
            seen_uids.add(uid)
            all_uids.append(uid)
    for c in (credentials or []):
        uid = str(c.get("user_id") or "").strip().lower()
        if uid and uid not in seen_uids:
            seen_uids.add(uid)
            all_uids.append(uid)

    out: dict[str, dict[str, Any]] = {}
    for uid in all_uids:
        u_obj = user_by_uid.get(uid) or {}
        open_id = str(u_obj.get("open_id") or "").strip()
        raw_mcp = dict(mcp_users.get(uid) or {})
        u_created = user_created_by_uid.get(uid)
        if raw_mcp and u_created is not None:
            last_seen_dt = _parse_iso_dt(raw_mcp.get("last_seen_at"))
            if last_seen_dt is not None and last_seen_dt < u_created:
                raw_mcp = {}

        devs_sanitized: dict[str, dict[str, Any]] = {}
        raw_devs = raw_mcp.get("devices")
        if isinstance(raw_devs, dict):
            for dev_k, dev_v in raw_devs.items():
                if not isinstance(dev_v, dict):
                    continue
                devs_sanitized[str(dev_k)] = {
                    "token_id": str(dev_v.get("token_id") or "")[:12],
                    "first_seen_at": _normalize_ts_iso(dev_v.get("first_seen_at")),
                    "last_seen_at": _normalize_ts_iso(dev_v.get("last_seen_at")),
                    "last_event": str(dev_v.get("last_event") or ""),
                    "last_tool": str(dev_v.get("last_tool") or ""),
                    "last_client": str(dev_v.get("last_client") or ""),
                    "last_ip": str(dev_v.get("last_ip") or ""),
                    "request_count": int(dev_v.get("request_count") or 0),
                    "mcp_request_count": int(dev_v.get("mcp_request_count") or 0),
                    "zip_downloaded_at": _normalize_ts_iso(dev_v.get("zip_downloaded_at")),
                }

        mcp_info = {
            "first_seen_at": _normalize_ts_iso(raw_mcp.get("first_seen_at")),
            "last_seen_at": _normalize_ts_iso(raw_mcp.get("last_seen_at")),
            "last_mcp_at": _normalize_ts_iso(raw_mcp.get("last_mcp_at")),
            "zip_downloaded_at": _normalize_ts_iso(raw_mcp.get("zip_downloaded_at")),
            "last_event": str(raw_mcp.get("last_event") or ""),
            "last_tool": str(raw_mcp.get("last_tool") or ""),
            "last_client": str(raw_mcp.get("last_client") or ""),
            "last_device_id": str(raw_mcp.get("last_device_id") or ""),
            "last_token_id": str(raw_mcp.get("last_token_id") or "")[:12],
            "last_ip": str(raw_mcp.get("last_ip") or ""),
            "request_count": int(raw_mcp.get("request_count") or 0),
            "mcp_request_count": int(raw_mcp.get("mcp_request_count") or 0),
            "zip_download_count": int(raw_mcp.get("zip_download_count") or 0),
            "devices": devs_sanitized,
        }

        db_name = str(hdbs.get(uid) or "").strip()
        if db_name:
            st = db_stats.get(db_name)
            if st is not None:
                hdb_info = {"db_name": db_name, **st}
            else:
                hdb_info = {
                    "db_name": db_name,
                    "exists": False if pg_cfg is not None else None,
                    "size_bytes": 0,
                    "block_count": 0,
                    "archive_count": 0,
                    "upload_count": 0,
                    "context_count": 0,
                    "write_req_count": 0,
                    "last_sync_at": "",
                }
        else:
            hdb_info = {
                "db_name": "",
                "exists": False,
                "size_bytes": 0,
                "block_count": 0,
                "archive_count": 0,
                "upload_count": 0,
                "context_count": 0,
                "write_req_count": 0,
                "last_sync_at": "",
            }

        notes_cnt, notes_ts = exp_notes_by_owner.get(uid, (0, ""))
        imp_cnt, imp_ts = exp_imp_by_owner.get(uid, (0, ""))
        exp_info = {
            "active_notes": notes_cnt,
            "impression_count": imp_cnt,
            "last_activity_at": _max_iso(notes_ts, imp_ts),
        }
        web_login_at = web_login_by_oid.get(open_id, "") if open_id else ""

        has_mcp_activity = (mcp_info["mcp_request_count"] > 0) or bool(mcp_info["last_mcp_at"])
        has_db_activity = (
            hdb_info["block_count"] > 0
            or hdb_info["archive_count"] > 0
            or hdb_info["upload_count"] > 0
            or hdb_info["context_count"] > 0
            or hdb_info["write_req_count"] > 0
            or exp_info["active_notes"] > 0
            or exp_info["impression_count"] > 0
        )
        has_zip_only = bool(mcp_info["zip_downloaded_at"]) and not has_mcp_activity and not has_db_activity
        if has_mcp_activity or has_db_activity:
            state = "connected"
        elif has_zip_only:
            state = "downloaded"
        elif web_login_at:
            state = "web_only"
        else:
            state = "never"

        last_active_at = _max_iso(
            mcp_info["last_seen_at"],
            hdb_info["last_sync_at"],
            exp_info["last_activity_at"],
            web_login_at,
        )
        out[uid] = {
            "state": state,
            "last_active_at": last_active_at,
            "mcp": mcp_info,
            "history_db": hdb_info,
            "experience": exp_info,
            "web_login_at": web_login_at,
        }
    return out


def get_team_access_snapshot(
    *,
    env: dict[str, Any] | None = None,
    existing_users: list[dict[str, Any]] | None = None,
    console: Any = None,
) -> dict[str, Any]:
    """Admin-only read snapshot of LAN endpoints, history DB mappings, hashed tokens, and Feishu directory."""
    paths = resolve_team_paths(env)
    hist_raw = _read_json_dict(paths["history_cfg_path"])
    mcp_raw = _read_json_dict(paths["mcp_cfg_path"])

    user_dbs_raw = hist_raw.get("user_history_dbs")
    history_dbs = (
        {str(k): str(v) for k, v in user_dbs_raw.items() if str(k).strip() and str(v).strip()}
        if isinstance(user_dbs_raw, dict)
        else {}
    )

    tokens_raw = mcp_raw.get("tokens")
    credentials: list[dict[str, Any]] = []
    if isinstance(tokens_raw, dict):
        for tok_sha, meta in tokens_raw.items():
            if not isinstance(meta, dict):
                continue
            sha_s = str(tok_sha or "").strip().lower()
            if len(sha_s) < 12:
                continue
            credentials.append({
                "token_id": sha_s[:12],
                "user_id": str(meta.get("user_id") or "").strip(),
                "device_id": str(meta.get("device_id") or "default").strip(),
                "label": str(meta.get("label") or "").strip(),
                "created_at": str(meta.get("created_at") or "").strip(),
            })
    credentials.sort(key=lambda c: (c["user_id"], c["created_at"], c["device_id"]))

    member_status = collect_member_connection_status(
        existing_users=existing_users,
        history_dbs=history_dbs,
        credentials=credentials,
        env=env,
    )

    return {
        "mcp_url": paths["mcp_url"],
        "client_zip_url": paths["client_zip_url"],
        "mcp_host": paths["mcp_host"],
        "web_url": paths["web_url"],
        "sso_origin": paths["sso_origin"],
        "sso_enabled": bool(paths["sso_enabled"]),
        "windows_bundle_available": bool(paths["windows_dir"]),
        "mcp_config_ready": paths["mcp_cfg_path"].is_file(),
        "history_dbs": history_dbs,
        "principal_ids": resolve_principal_ids(console=console, existing_users=existing_users),
        "credentials": credentials,
        "member_status": member_status,
        "feishu_directory": load_feishu_directory(env=env, existing_users=existing_users),
    }


def ensure_user_history_db(
    user_id: str,
    *,
    history_cfg_path: Path | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Idempotently create an isolated per-user PG history DB and register it in history.json."""
    uid = validate_colleague_user_id(user_id)
    cfg_path = history_cfg_path or resolve_team_paths(env)["history_cfg_path"]
    if not cfg_path.is_file():
        raise V2ApiError("history_pg_config_missing", 500, str(cfg_path))

    with _config_file_lock(cfg_path):
        raw = _read_json_dict(cfg_path)
        user_dbs = dict(raw.get("user_history_dbs") or {})
        existing_db = str(user_dbs.get(uid) or "").strip()
        db_name = existing_db or f"evolvmem_history_{uid.replace('-', '_')}"
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,62}", db_name):
            raise V2ApiError("invalid_db_name", 400, db_name)

        pg_cfg = load_pg_history_config(cfg_path)
        created_db = False
        with pg_cfg.connect("postgres", role_kind="admin", autocommit=True, **_DDL_TIMEOUTS) as conn:
            exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)).fetchone()
            if not exists:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
                created_db = True

        with pg_cfg.connect(db_name, role_kind="admin", autocommit=True, **_DDL_TIMEOUTS) as conn:
            for fname in HISTORY_SQL_FILES:
                conn.execute((SQL_DIR / fname).read_text(encoding="utf-8"))
            _grant_business_db_privileges(conn, pg_cfg, db_name)

        registered_mapping = False
        if user_dbs.get(uid) != db_name:
            user_dbs[uid] = db_name
            raw["user_history_dbs"] = user_dbs
            _atomic_write_json_0600(cfg_path, raw)
            registered_mapping = True

    return {
        "ok": True,
        "user_id": uid,
        "db_name": db_name,
        "created_db": created_db,
        "registered_mapping": registered_mapping,
    }


def issue_mcp_token(
    user_id: str,
    *,
    device_id: str = "",
    label: str = "",
    replace_device: bool = True,
    mcp_cfg_path: Path | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mint a cryptographically random Bearer token, store ONLY its SHA-256 hash in unified-mcp.json."""
    uid = validate_colleague_user_id(user_id)
    dev_id = validate_device_id(device_id, uid)
    clean_label = str(label or "").strip()[:64]
    cfg_path = mcp_cfg_path or resolve_team_paths(env)["mcp_cfg_path"]
    if not cfg_path.is_file():
        raise V2ApiError("mcp_config_missing", 500, str(cfg_path))

    raw_token = secrets.token_urlsafe(32)
    tok_sha = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now = _utc_now()

    with _config_file_lock(cfg_path):
        raw = _read_json_dict(cfg_path)
        tokens = dict(raw.get("tokens") or {})
        replaced_count = 0
        if replace_device:
            to_drop = [
                k for k, v in tokens.items()
                if isinstance(v, dict)
                and str(v.get("user_id") or "").strip().lower() == uid
                and str(v.get("device_id") or "").strip().lower() == dev_id.lower()
            ]
            for k in to_drop:
                tokens.pop(k, None)
                replaced_count += 1
        entry: dict[str, Any] = {
            "user_id": uid,
            "device_id": dev_id,
            "created_at": now,
        }
        if clean_label:
            entry["label"] = clean_label
        tokens[tok_sha] = entry
        raw["tokens"] = tokens
        _atomic_write_json_0600(cfg_path, raw)

    return {
        "ok": True,
        "raw_token": raw_token,
        "token_id": tok_sha[:12],
        "user_id": uid,
        "device_id": dev_id,
        "label": clean_label,
        "created_at": now,
        "replaced_count": replaced_count,
    }


def revoke_mcp_token(
    token_id: str,
    *,
    actor_user_id: str = "",
    force: bool = False,
    mcp_cfg_path: Path | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Revoke an issued LAN MCP token by its 12-hex SHA-256 prefix."""
    tid = str(token_id or "").strip().lower()
    if not _TOKEN_ID_RE.fullmatch(tid):
        raise V2ApiError("invalid_token_id", 400)
    cfg_path = mcp_cfg_path or resolve_team_paths(env)["mcp_cfg_path"]
    if not cfg_path.is_file():
        raise V2ApiError("mcp_config_missing", 500, str(cfg_path))

    with _config_file_lock(cfg_path):
        raw = _read_json_dict(cfg_path)
        tokens = dict(raw.get("tokens") or {})
        matches = [k for k in tokens.keys() if str(k).lower().startswith(tid)]
        if not matches:
            raise V2ApiError("token_not_found", 404)
        if len(matches) > 1:
            raise V2ApiError("ambiguous_token_id", 409)
        target_sha = matches[0]
        entry = tokens.get(target_sha) or {}
        target_uid = str(entry.get("user_id") or "").strip().lower()
        target_dev = str(entry.get("device_id") or "").strip()

        if actor_user_id and target_uid == actor_user_id.strip().lower() and not force:
            remaining_for_actor = sum(
                1 for k, v in tokens.items()
                if k != target_sha and isinstance(v, dict) and str(v.get("user_id") or "").strip().lower() == target_uid
            )
            if remaining_for_actor == 0:
                raise V2ApiError("cannot_revoke_last_admin_token", 400, "不能吊销管理员自己最后一枚有效凭据，请先签发新设备凭据")

        tokens.pop(target_sha, None)
        raw["tokens"] = tokens
        _atomic_write_json_0600(cfg_path, raw)

    return {
        "ok": True,
        "revoked_token_id": target_sha[:12],
        "user_id": target_uid,
        "device_id": target_dev,
    }


def provision_colleague(
    console: Any,
    session: Any,
    actor: dict[str, Any],
    owner_id: str,
    body: dict[str, Any],
    *,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One-shot colleague onboarding: register user + isolated PG DB + MCP token + optional read grants."""
    if not actor.get("is_admin"):
        raise V2ApiError("admin_required", 403)

    # 1. Read existing users + Feishu directory snapshot
    st_u, _, u_res = console.dispatch("GET", "/users", {}, session)
    if st_u != 200 or not isinstance(u_res, dict):
        raise V2ApiError("control_users_unavailable", 500)
    existing_users = [u for u in (u_res.get("users") or []) if isinstance(u, dict)]
    taken_ids = {str(u.get("id") or "").strip().lower() for u in existing_users if u.get("id")}

    open_id = validate_open_id(body.get("open_id"))
    fs_dir = load_feishu_directory(env=env, existing_users=existing_users)
    fs_member: dict[str, Any] | None = None
    if fs_dir.get("available"):
        by_oid = {m["open_id"]: m for m in (fs_dir.get("members") or [])}
        if open_id:
            fs_member = by_oid.get(open_id)
            if fs_member is None:
                raise V2ApiError("feishu_member_not_found", 400, "所选飞书成员不在当前在职通讯录中，请重新选择")
        elif not bool(body.get("allow_manual_without_feishu")):
            raise V2ApiError("feishu_member_required", 400, "请先从飞书通讯录选择要开通的同事")

    raw_uid = str(body.get("id") or body.get("user_id") or "").strip().lower()
    if not raw_uid and fs_member is not None:
        raw_uid = suggest_account_id(
            fs_member["name"],
            fs_member.get("en_name") or "",
            fs_member.get("employee_id") or "",
            taken_ids,
        )
    uid = validate_colleague_user_id(raw_uid)
    if fs_member is not None:
        dname = str(fs_member["name"]).strip()[:64] or uid
    else:
        dname = str(body.get("display_name") or uid).strip()[:64] or uid

    if open_id:
        conflict = next(
            (u for u in existing_users if str(u.get("open_id") or "") == open_id and str(u.get("id") or "").lower() != uid),
            None,
        )
        if conflict is not None:
            raise V2ApiError(
                "open_id_already_bound",
                409,
                f"该飞书成员已绑定账号 {conflict.get('id')}，无需重复开通",
            )

    device_id = validate_device_id(body.get("device_id"), uid)
    device_label = str(body.get("device_label") or body.get("label") or "").strip()[:64]
    grant_exp = bool(body.get("grant_experience_read"))
    grant_hist = bool(body.get("grant_history_read"))
    grant_admin_read = bool(body.get("grant_admin_read"))

    existing_user = next((u for u in existing_users if str(u.get("id") or "").lower() == uid), None)
    created_user = False
    if existing_user is None:
        if open_id and fs_member is not None:
            observe_feishu_directory_member(console, open_id, dname)
        create_payload: dict[str, Any] = {"id": uid, "display_name": dname, "enabled": True}
        if open_id:
            create_payload["open_id"] = open_id
        st_c, _, c_res = console.dispatch("POST", "/users", create_payload, session)
        if st_c not in (200, 201) or not isinstance(c_res, dict) or not c_res.get("ok"):
            err = (c_res or {}).get("error") if isinstance(c_res, dict) else "create_user_failed"
            raise V2ApiError(str(err or "create_user_failed"), int(st_c) if st_c >= 400 else 400)
        user_obj = c_res.get("user") or {"id": uid, "display_name": dname, "enabled": True}
        created_user = True
    else:
        user_obj = existing_user
        binding_new_open_id = bool(open_id and open_id != (existing_user.get("open_id") or ""))
        need_update = (
            (dname and dname != existing_user.get("display_name"))
            or binding_new_open_id
            or (not existing_user.get("enabled") and not existing_user.get("is_admin"))
        )
        if need_update and not existing_user.get("is_admin"):
            if binding_new_open_id and fs_member is not None:
                observe_feishu_directory_member(console, open_id, dname)
            upd_payload: dict[str, Any] = {
                "display_name": dname or existing_user.get("display_name") or uid,
                "enabled": True,
                "revision": int(existing_user.get("revision") or 0),
            }
            if open_id:
                upd_payload["open_id"] = open_id
            elif existing_user.get("open_id"):
                upd_payload["open_id"] = existing_user["open_id"]
            st_up, _, up_res = console.dispatch("POST", f"/users/{uid}", upd_payload, session)
            if st_up != 200 or not isinstance(up_res, dict) or not up_res.get("ok"):
                err = (up_res or {}).get("error") if isinstance(up_res, dict) else "update_user_failed"
                raise V2ApiError(str(err or "update_user_failed"), int(st_up) if st_up >= 400 else 400)
            user_obj = up_res.get("user") or user_obj

    # 2. Provision isolated PG history database + register in history.json
    db_res = ensure_user_history_db(uid, env=env)

    # 3. Mint dedicated LAN MCP token (stored as SHA-256 only)
    tok_res = issue_mcp_token(uid, device_id=device_id, label=device_label, replace_device=True, env=env)

    # 4. Optional cross-library read grants (colleague <-> owner)
    grant_obj: dict[str, Any] | None = None
    admin_grant_obj: dict[str, Any] | None = None
    if uid != owner_id and (grant_exp or grant_hist or grant_admin_read):
        st_g, _, g_res = console.dispatch("GET", "/grants", {}, session)
        grants_list = (g_res.get("grants") or g_res.get("rows") or []) if (st_g == 200 and isinstance(g_res, dict)) else []
        if grant_exp or grant_hist:
            existing_g = next(
                (g for g in grants_list if str(g.get("viewer_id") or "").lower() == uid and str(g.get("owner_id") or "").lower() == owner_id.lower()),
                None,
            )
            rev = int(existing_g.get("revision") or 0) if existing_g else 0
            st_sg, _, sg_res = console.dispatch(
                "POST",
                "/grants",
                {
                    "viewer_id": uid,
                    "owner_id": owner_id,
                    "history_read": grant_hist,
                    "experience_read": grant_exp,
                    "revision": rev,
                },
                session,
            )
            if st_sg != 200 or not isinstance(sg_res, dict) or not sg_res.get("ok"):
                err = (sg_res or {}).get("error") if isinstance(sg_res, dict) else "grant_update_failed"
                raise V2ApiError(str(err or "grant_update_failed"), int(st_sg) if st_sg >= 400 else 400)
            grant_obj = sg_res
        if grant_admin_read:
            existing_ag = next(
                (g for g in grants_list if str(g.get("viewer_id") or "").lower() == owner_id.lower() and str(g.get("owner_id") or "").lower() == uid),
                None,
            )
            ag_rev = int(existing_ag.get("revision") or 0) if existing_ag else 0
            st_ag, _, ag_res = console.dispatch(
                "POST",
                "/grants",
                {
                    "viewer_id": owner_id,
                    "owner_id": uid,
                    "history_read": True,
                    "experience_read": True,
                    "revision": ag_rev,
                },
                session,
            )
            if st_ag != 200 or not isinstance(ag_res, dict) or not ag_res.get("ok"):
                err = (ag_res or {}).get("error") if isinstance(ag_res, dict) else "grant_update_failed"
                raise V2ApiError(str(err or "grant_update_failed"), int(st_ag) if st_ag >= 400 else 400)
            admin_grant_obj = ag_res

    paths = resolve_team_paths(env)
    pids = resolve_principal_ids(console=console, existing_users=[user_obj])
    if uid in pids and isinstance(user_obj, dict):
        user_obj = {**user_obj, "principal_id": pids[uid]}
    return {
        "ok": True,
        "created_user": created_user,
        "user": user_obj,
        "db": db_res,
        "token": tok_res,
        "grant": grant_obj,
        "admin_grant": admin_grant_obj,
        "endpoints": {
            "mcp_url": paths["mcp_url"],
            "client_zip_url": paths["client_zip_url"],
            "mcp_host": paths["mcp_host"],
            "web_url": paths["web_url"],
            "sso_origin": paths["sso_origin"],
            "sso_enabled": bool(paths["sso_enabled"]),
        },
    }


def cleanup_colleague_resources(
    console: Any,
    session: Any,
    actor: dict[str, Any],
    owner_id: str,
    body: dict[str, Any],
    *,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Admin-only safe cleanup/deletion of colleague MCP tokens, per-user PG history DB, experience rows, and account."""
    if not actor.get("is_admin"):
        raise V2ApiError("admin_required", 403)

    uid = validate_colleague_user_id(body.get("user_id") or body.get("id"))
    delete_account = bool(body.get("delete_account"))
    revoke_tokens = bool(body.get("revoke_tokens")) or delete_account
    drop_history_db = bool(body.get("drop_history_db")) or delete_account
    delete_experience_data = bool(body.get("delete_experience_data")) or delete_account
    confirm_uid = str(body.get("confirm_user_id") or "").strip().lower()

    if not (revoke_tokens or drop_history_db or delete_experience_data or delete_account):
        raise V2ApiError("no_cleanup_action_selected", 400, "请至少勾选一项要清理或删除的内容")

    actor_id = str(actor.get("id") or owner_id or "").strip().lower()
    if uid == str(owner_id or "").strip().lower() or uid == actor_id:
        raise V2ApiError("cannot_delete_admin_account", 403, "不能删除或清理系统管理员账号")

    st_u, _, u_res = console.dispatch("GET", "/users", {}, session)
    if st_u != 200 or not isinstance(u_res, dict):
        raise V2ApiError("control_users_unavailable", 500)
    existing_users = [u for u in (u_res.get("users") or []) if isinstance(u, dict)]
    target_user = next((u for u in existing_users if str(u.get("id") or "").strip().lower() == uid), None)
    if target_user is not None and target_user.get("is_admin"):
        raise V2ApiError("cannot_delete_admin_account", 403, "不能删除或清理系统管理员账号")
    if delete_account and target_user is None:
        raise V2ApiError("user_not_found", 404, f"账号 {uid} 不存在")
    if (drop_history_db or delete_account or delete_experience_data) and confirm_uid != uid:
        raise V2ApiError("confirm_user_id_mismatch", 400, f"请输入确认账号 ID：{uid}")

    paths = resolve_team_paths(env)
    mcp_cfg_path: Path = paths["mcp_cfg_path"]
    hist_cfg_path: Path = paths["history_cfg_path"]
    exp_cfg_path: Path = paths["experience_cfg_path"]

    revoked_token_ids: list[str] = []
    dropped_db = ""
    db_existed = False
    experience_rows_deleted = 0

    # A. Revoke all LAN MCP tokens for uid
    if revoke_tokens and mcp_cfg_path.is_file():
        with _config_file_lock(mcp_cfg_path):
            raw = _read_json_dict(mcp_cfg_path)
            tokens = dict(raw.get("tokens") or {})
            kept: dict[str, Any] = {}
            for tok_sha, meta in tokens.items():
                if isinstance(meta, dict) and str(meta.get("user_id") or "").strip().lower() == uid:
                    sha_s = str(tok_sha or "").strip().lower()
                    if sha_s:
                        revoked_token_ids.append(sha_s[:12])
                else:
                    kept[tok_sha] = meta
            if revoked_token_ids:
                raw["tokens"] = kept
                _atomic_write_json_0600(mcp_cfg_path, raw)

    pg_cfg = load_pg_history_config(hist_cfg_path) if hist_cfg_path.is_file() else None

    # B. Drop per-user PG History DB & unregister history.json
    if drop_history_db and hist_cfg_path.is_file():
        with _config_file_lock(hist_cfg_path):
            raw_h = _read_json_dict(hist_cfg_path)
            user_dbs = dict(raw_h.get("user_history_dbs") or {})
            db_name = str(user_dbs.get(uid) or "").strip()
            if db_name:
                assert pg_cfg is not None
                protected_dbs = {
                    "postgres",
                    "template0",
                    "template1",
                    pg_cfg.control_db,
                    pg_cfg.history_migration_db,
                    pg_cfg.shared_public_db,
                    "evolvmem_experience",
                    *pg_cfg.device_dbs.values(),
                    *(str(v).strip() for k, v in user_dbs.items() if str(k).strip().lower() != uid and str(v).strip()),
                }
                if db_name in protected_dbs or not re.fullmatch(r"evolvmem_history_[a-z][a-z0-9_]{1,45}", db_name):
                    raise V2ApiError("protected_database_forbidden", 403, f"受保护数据库禁止删除：{db_name}")
                user_dbs.pop(uid, None)
                for k_orig in [k for k in user_dbs.keys() if str(k).strip().lower() == uid]:
                    user_dbs.pop(k_orig, None)
                raw_h["user_history_dbs"] = user_dbs
                _atomic_write_json_0600(hist_cfg_path, raw_h)

                with pg_cfg.connect("postgres", role_kind="admin", autocommit=True, **_DDL_TIMEOUTS) as conn:
                    exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)).fetchone()
                    db_existed = bool(exists)
                    if exists:
                        conn.execute(
                            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                            (db_name,),
                        )
                        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
                    dropped_db = db_name

    # C. Clean shared evolvmem_experience rows for uid
    if delete_experience_data and exp_cfg_path.is_file() and pg_cfg is not None:
        exp_db = str(_read_json_dict(exp_cfg_path).get("database") or "evolvmem_experience").strip()
        with pg_cfg.connect(exp_db, role_kind="admin", autocommit=False, **_DDL_TIMEOUTS) as conn:
            has_sp_items = bool(
                conn.execute(
                    "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='shadow_pilot_items'"
                ).fetchone()
            )
            has_sp_runs = bool(
                conn.execute(
                    "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='shadow_pilot_runs'"
                ).fetchone()
            )
            if has_sp_items and has_sp_runs:
                cur = conn.execute(
                    "DELETE FROM public.shadow_pilot_items WHERE run_id IN (SELECT run_id FROM public.shadow_pilot_runs WHERE owner_id = %s)",
                    (uid,),
                )
                experience_rows_deleted += max(0, int(cur.rowcount or 0))

            existing_owner_tables = {
                str(r[0])
                for r in conn.execute(
                    """
                    SELECT DISTINCT c.table_name
                    FROM information_schema.columns c
                    JOIN information_schema.tables t
                      ON t.table_schema = c.table_schema AND t.table_name = c.table_name
                    WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' AND c.column_name = 'owner_id'
                    ORDER BY c.table_name
                    """
                ).fetchall()
            }
            ordered_children = [
                "category_gate_events",
                "experience_owner_gate_changes",
                "experience_pitfall_bindings",
                "experience_review_members",
                "proposal_decisions",
                "review_decisions",
            ]
            done_tables: set[str] = set()
            for tbl in ordered_children + sorted(existing_owner_tables - set(ordered_children)):
                if tbl not in existing_owner_tables or tbl in done_tables:
                    continue
                done_tables.add(tbl)
                cur = conn.execute(
                    sql.SQL("DELETE FROM {}.{} WHERE owner_id = %s").format(
                        sql.Identifier("public"), sql.Identifier(tbl)
                    ),
                    (uid,),
                )
                experience_rows_deleted += max(0, int(cur.rowcount or 0))
            conn.commit()

    # D. Delete control-plane account records and/or record audit
    if pg_cfg is not None:
        with pg_cfg.connect(pg_cfg.control_db, role_kind="admin", autocommit=False, **_DDL_TIMEOUTS) as conn:
            meta_row = conn.execute(
                "SELECT value FROM em_control.console_meta WHERE key = 'owner_id'"
            ).fetchone()
            if meta_row and str(meta_row[0] or "").strip().lower() == uid:
                raise V2ApiError("cannot_delete_admin_account", 403, "不能删除或清理系统管理员账号")

            before_info = {
                "user_id": uid,
                "had_account": bool(target_user),
                "display_name": (target_user or {}).get("display_name") or "",
            }
            if delete_account:
                u_row = conn.execute(
                    """
                    SELECT user_id, principal_id, is_admin, open_id, display_name
                    FROM em_control.console_users
                    WHERE user_id = %s
                    FOR UPDATE
                    """,
                    (uid,),
                ).fetchone()
                if u_row is None:
                    raise V2ApiError("user_not_found", 404, f"账号 {uid} 不存在")
                if bool(u_row[2]):
                    raise V2ApiError("cannot_delete_admin_account", 403, "不能删除或清理系统管理员账号")
                pid = u_row[1]
                target_open_id = u_row[3]
                owned_libs = [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT library_id FROM em_control.libraries WHERE owner_principal_id = %s",
                        (pid,),
                    ).fetchall()
                ]
                owned_devs = [
                    str(r[0])
                    for r in conn.execute(
                        "SELECT device_id FROM em_control.devices WHERE principal_id = %s",
                        (pid,),
                    ).fetchall()
                ]

                if target_open_id:
                    conn.execute("DELETE FROM em_control.web_sessions WHERE open_id = %s", (target_open_id,))
                conn.execute("DELETE FROM em_control.console_grants WHERE viewer_id = %s OR owner_id = %s", (uid, uid))
                conn.execute("DELETE FROM em_control.console_library_sources WHERE user_id = %s", (uid,))
                conn.execute("DELETE FROM em_control.console_users WHERE user_id = %s", (uid,))

                acl_op_ids = [
                    str(r[0])
                    for r in conn.execute(
                        """
                        SELECT operation_id FROM em_control.acl_operations
                        WHERE actor_principal_id = %s OR target_principal_id = %s
                           OR library_id = ANY(%s::uuid[]) OR actor_device_id = ANY(%s::uuid[])
                        """,
                        (pid, pid, owned_libs, owned_devs),
                    ).fetchall()
                ]
                if acl_op_ids:
                    conn.execute("DELETE FROM em_control.acl_projection_plans WHERE operation_id = ANY(%s::uuid[])", (acl_op_ids,))
                    conn.execute("DELETE FROM em_control.acl_projection_receipts WHERE operation_id = ANY(%s::uuid[])", (acl_op_ids,))
                    conn.execute("DELETE FROM em_control.acl_operations WHERE operation_id = ANY(%s::uuid[])", (acl_op_ids,))

                auth_op_ids = [
                    str(r[0])
                    for r in conn.execute(
                        """
                        SELECT operation_id FROM em_control.authority_operations
                        WHERE actor_principal_id = %s OR library_id = ANY(%s::uuid[]) OR actor_device_id = ANY(%s::uuid[])
                        """,
                        (pid, owned_libs, owned_devs),
                    ).fetchall()
                ]
                if auth_op_ids:
                    conn.execute("DELETE FROM em_control.authority_outbox WHERE operation_id = ANY(%s::uuid[])", (auth_op_ids,))
                    conn.execute("DELETE FROM em_control.authority_plans WHERE operation_id = ANY(%s::uuid[])", (auth_op_ids,))
                    conn.execute("DELETE FROM em_control.authority_receipts WHERE operation_id = ANY(%s::uuid[])", (auth_op_ids,))
                    conn.execute("DELETE FROM em_control.authority_operations WHERE operation_id = ANY(%s::uuid[])", (auth_op_ids,))

                conn.execute(
                    """
                    DELETE FROM em_control.library_project_acl
                    WHERE principal_id = %s OR granted_by = %s OR library_id = ANY(%s::uuid[])
                    """,
                    (pid, pid, owned_libs),
                )
                if owned_libs:
                    conn.execute("DELETE FROM em_control.library_projects WHERE library_id = ANY(%s::uuid[])", (owned_libs,))
                conn.execute(
                    """
                    DELETE FROM em_control.library_acl
                    WHERE principal_id = %s OR granted_by = %s OR library_id = ANY(%s::uuid[])
                    """,
                    (pid, pid, owned_libs),
                )
                if owned_libs:
                    conn.execute("DELETE FROM em_control.library_routes WHERE library_id = ANY(%s::uuid[])", (owned_libs,))
                    conn.execute("DELETE FROM em_control.migration_runs WHERE library_id = ANY(%s::uuid[])", (owned_libs,))

                conn.execute(
                    """
                    DELETE FROM em_control.device_project_acl
                    WHERE principal_id = %s OR device_id = ANY(%s::uuid[]) OR library_id = ANY(%s::uuid[])
                    """,
                    (pid, owned_devs, owned_libs),
                )
                conn.execute(
                    "DELETE FROM em_control.device_project_policies WHERE principal_id = %s OR device_id = ANY(%s::uuid[])",
                    (pid, owned_devs),
                )
                if owned_libs:
                    conn.execute("DELETE FROM em_control.libraries WHERE library_id = ANY(%s::uuid[])", (owned_libs,))
                conn.execute(
                    "DELETE FROM em_control.credentials WHERE principal_id = %s OR device_id = ANY(%s::uuid[])",
                    (pid, owned_devs),
                )
                conn.execute(
                    "DELETE FROM em_control.external_devices WHERE principal_id = %s OR device_id = ANY(%s::uuid[])",
                    (pid, owned_devs),
                )
                conn.execute("DELETE FROM em_control.devices WHERE principal_id = %s", (pid,))
                conn.execute("DELETE FROM em_control.principals WHERE principal_id = %s", (pid,))

            after_info = {
                "revoked_token_ids": revoked_token_ids,
                "dropped_db": dropped_db,
                "db_existed": db_existed,
                "experience_rows_deleted": experience_rows_deleted,
                "account_deleted": delete_account,
            }
            conn.execute(
                """
                INSERT INTO em_control.console_audit(actor_id, action, target_id, before_json, after_json, outcome)
                VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s)
                """,
                (
                    actor_id or str(owner_id or ""),
                    "account.delete" if delete_account else "account.cleanup",
                    uid,
                    json.dumps(before_info, ensure_ascii=False),
                    json.dumps(after_info, ensure_ascii=False),
                    "allowed",
                ),
            )
            conn.commit()

    return {
        "ok": True,
        "user_id": uid,
        "revoked_token_ids": revoked_token_ids,
        "dropped_db": dropped_db,
        "db_existed": db_existed,
        "experience_rows_deleted": experience_rows_deleted,
        "account_deleted": delete_account,
    }


def build_windows_client_zip(*, env: dict[str, Any] | None = None) -> bytes:
    """Build an in-memory Windows Codex client installer ZIP (zero secrets embedded)."""
    from evolvmem.windows_client_bundle import build_windows_client_zip as _build_zip
    try:
        return _build_zip(env=env)
    except FileNotFoundError:
        raise V2ApiError("windows_client_bundle_unavailable", 404) from None
