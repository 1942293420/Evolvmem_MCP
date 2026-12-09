"""Device-code enrollment store for headless EvolvMem client onboarding."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Callable

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows test runner fallback
    fcntl = None  # type: ignore[assignment]

TTL = 600
INTERVAL = 3
MAX_PENDING = 200
USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_DEVICE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{2,64}$")
_THREAD_LOCK = threading.Lock()


class EnrollmentError(ValueError):
    """Structured error raised by device enrollment operations."""

    def __init__(self, code: str, status: int = 400, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.status = int(status)
        self.detail = detail


def default_store_path(env: dict[str, Any] | None = None) -> Path:
    src = os.environ if env is None else env
    raw = str(src.get("EVOLVMEM_ENROLL_STORE") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config" / "evolvmem-pg" / "device-enrollments.json"


def _sanitize_text(raw: Any, limit: int, default: str = "") -> str:
    cleaned = "".join(ch for ch in str(raw or "") if ch.isprintable() and ch not in "\r\n\t")
    cleaned = cleaned.strip()[:limit]
    return cleaned or default


def normalize_user_code(raw: Any) -> str:
    clean = re.sub(r"[\s-]+", "", str(raw or "").strip().upper())
    if len(clean) != 8 or any(ch not in USER_CODE_ALPHABET for ch in clean):
        raise EnrollmentError("enroll_code_invalid", 400)
    return f"{clean[:4]}-{clean[4:]}"


def _hash_device_code(device_code: str) -> str:
    return hashlib.sha256(device_code.encode("utf-8")).hexdigest()


def _public_view(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "user_code": rec.get("user_code", ""),
        "device_id": rec.get("device_id", ""),
        "device_label": rec.get("device_label", ""),
        "platform": rec.get("platform", ""),
        "client_version": rec.get("client_version", ""),
        "peer_ip": rec.get("peer_ip", ""),
        "created_at": rec.get("created_at", 0.0),
        "expires_at": rec.get("expires_at", 0.0),
        "status": rec.get("status", "pending"),
    }


@contextmanager
def _store_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    lock_path = path.parent / (path.name + ".lock")
    with _THREAD_LOCK:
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


def _read_store(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": 1, "requests": {}}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("requests"), dict):
            return {"schema_version": 1, "requests": dict(doc["requests"])}
    except (OSError, ValueError):
        pass
    return {"schema_version": 1, "requests": {}}


def _write_store_atomic(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    data = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _prune_requests(requests: dict[str, Any], now: float) -> dict[str, Any]:
    cutoff = now - TTL
    return {
        k: v
        for k, v in requests.items()
        if isinstance(v, dict) and float(v.get("expires_at") or 0.0) >= cutoff
    }


def _find_by_user_code(requests: dict[str, Any], norm_code: str) -> tuple[str, dict[str, Any]] | tuple[None, None]:
    for key, rec in requests.items():
        if isinstance(rec, dict) and rec.get("user_code") == norm_code:
            return key, rec
    return None, None


def start_enrollment(
    store_path: Path,
    *,
    device_id: Any,
    device_label: Any = "",
    platform: Any = "",
    client_version: Any = "",
    peer_ip: Any = "",
    verify_origin: str = "http://192.168.1.135:9377",
    now: float | None = None,
) -> dict[str, Any]:
    did = str(device_id or "").strip()
    if not _DEVICE_ID_RE.fullmatch(did):
        raise EnrollmentError("invalid_device_id", 400)
    ts = time.time() if now is None else float(now)
    label = _sanitize_text(device_label, 64, did)
    plat = _sanitize_text(platform, 32, "unknown")
    ver = _sanitize_text(client_version, 64, "unknown")
    ip = _sanitize_text(peer_ip, 64, "")
    origin = str(verify_origin or "http://192.168.1.135:9377").strip().rstrip("/")

    with _store_lock(store_path):
        doc = _read_store(store_path)
        reqs = _prune_requests(doc["requests"], ts)
        pending_count = sum(
            1 for r in reqs.values()
            if r.get("status") == "pending" and float(r.get("expires_at") or 0.0) > ts
        )
        if pending_count >= MAX_PENDING:
            raise EnrollmentError("enroll_capacity", 503)

        used_codes = {str(r.get("user_code") or "") for r in reqs.values()}
        user_code = ""
        for _ in range(32):
            raw_chars = "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(8))
            cand = f"{raw_chars[:4]}-{raw_chars[4:]}"
            if cand not in used_codes:
                user_code = cand
                break
        if not user_code:
            raise EnrollmentError("enroll_capacity", 503)

        device_code = secrets.token_urlsafe(32)
        reqs[_hash_device_code(device_code)] = {
            "user_code": user_code,
            "device_id": did,
            "device_label": label,
            "platform": plat,
            "client_version": ver,
            "peer_ip": ip,
            "created_at": ts,
            "expires_at": ts + TTL,
            "status": "pending",
            "approved_by": "",
            "approved_at": 0.0,
            "user_id": "",
            "expected_user": "",
            "mcp_url": "",
            "token_id": "",
            "last_poll_at": 0.0,
        }
        doc["requests"] = reqs
        _write_store_atomic(store_path, doc)

    return {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": f"{origin}/v2/?enroll={user_code}",
        "expires_in": TTL,
        "interval": INTERVAL,
    }


def lookup(store_path: Path, user_code: Any, *, now: float | None = None) -> dict[str, Any]:
    norm = normalize_user_code(user_code)
    ts = time.time() if now is None else float(now)
    with _store_lock(store_path):
        doc = _read_store(store_path)
        _, rec = _find_by_user_code(doc["requests"], norm)
        if rec is None:
            raise EnrollmentError("enroll_code_not_found", 404)
        if rec.get("status") == "pending" and float(rec.get("expires_at") or 0.0) <= ts:
            raise EnrollmentError("enroll_code_expired", 410)
        return _public_view(rec)


def decide(
    store_path: Path,
    user_code: Any,
    *,
    approve: bool,
    approver_id: str,
    issue_token: Callable[[str, str], dict[str, Any]],
    expected_user: str,
    mcp_url: str,
    now: float | None = None,
) -> dict[str, Any]:
    norm = normalize_user_code(user_code)
    ts = time.time() if now is None else float(now)
    with _store_lock(store_path):
        doc = _read_store(store_path)
        key, rec = _find_by_user_code(doc["requests"], norm)
        if rec is None or key is None:
            raise EnrollmentError("enroll_code_not_found", 404)
        if rec.get("status") == "pending" and float(rec.get("expires_at") or 0.0) <= ts:
            raise EnrollmentError("enroll_code_expired", 410)
        if rec.get("status") != "pending":
            raise EnrollmentError("enroll_already_decided", 409)

        if not approve:
            rec["status"] = "denied"
            rec["approved_by"] = approver_id
            rec["approved_at"] = ts
        else:
            tok = issue_token(str(rec["device_id"]), str(rec.get("device_label") or ""))
            raw_tok = str(tok.get("raw_token") or "")
            if not raw_tok:
                raise EnrollmentError("token_issue_failed", 500)
            rec["status"] = "approved"
            rec["token"] = raw_tok
            rec["token_id"] = str(tok.get("token_id") or "")
            rec["user_id"] = str(tok.get("user_id") or approver_id)
            rec["expected_user"] = str(expected_user)
            rec["mcp_url"] = str(mcp_url)
            rec["approved_by"] = approver_id
            rec["approved_at"] = ts

        doc["requests"][key] = rec
        _write_store_atomic(store_path, doc)
        view = _public_view(rec)
        return {**view, "status": rec["status"]}


def poll(store_path: Path, device_code: str, *, now: float | None = None) -> dict[str, Any]:
    code = str(device_code or "").strip()
    if not code:
        return {"status": "invalid_device_code"}
    ts = time.time() if now is None else float(now)
    key = _hash_device_code(code)

    with _store_lock(store_path):
        doc = _read_store(store_path)
        rec = doc["requests"].get(key)
        if not isinstance(rec, dict):
            return {"status": "invalid_device_code"}
        status = str(rec.get("status") or "")
        expires_at = float(rec.get("expires_at") or 0.0)

        if status == "consumed":
            return {"status": "invalid_device_code"}
        if status == "denied":
            return {"status": "access_denied"}
        if expires_at <= ts:
            if "token" in rec:
                rec.pop("token", None)
                doc["requests"][key] = rec
                _write_store_atomic(store_path, doc)
            return {"status": "expired_token"}
        if status == "pending":
            last_poll = float(rec.get("last_poll_at") or 0.0)
            rec["last_poll_at"] = ts
            doc["requests"][key] = rec
            _write_store_atomic(store_path, doc)
            if last_poll > 0.0 and (ts - last_poll) < 1.0:
                return {"status": "slow_down"}
            return {"status": "authorization_pending"}
        if status == "approved":
            raw_tok = str(rec.get("token") or "")
            if not raw_tok:
                return {"status": "invalid_device_code"}
            result = {
                "status": "approved",
                "token": raw_tok,
                "expected_user": str(rec.get("expected_user") or ""),
                "mcp_url": str(rec.get("mcp_url") or ""),
                "user_id": str(rec.get("user_id") or ""),
                "device_id": str(rec.get("device_id") or ""),
            }
            rec["status"] = "consumed"
            rec.pop("token", None)
            doc["requests"][key] = rec
            _write_store_atomic(store_path, doc)
            return result
        return {"status": "invalid_device_code"}
