"""Ed25519-verified multi-platform client release repository and channel/rollout selector."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DEFAULT_CLIENT_RELEASES_DIR = Path.home() / ".local/share/evolvmem-client-releases"
TRUSTED_RELEASE_PUBLIC_KEYS: dict[str, str] = {
    "035f8e9c40288170": "rH/LJ4DfZzkEVq9XYofdhgWKfCYE+zkQs3k+ACfBsxg=",
    "4c91a6621c95b599": "eUwkjAiMOy9EEzS/fXvUql9QsjD2uRyZxWKHoujiaGc=",
}
_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ARTIFACT_NAME_RE = re.compile(r"^agent-(windows|linux|darwin)-(amd64|arm64)\.(zip|tar\.gz)$")
_CHANNELS = ("canary", "early", "stable")


class ClientReleaseError(RuntimeError):
    """Raised when a release signature, checksum, or channel config is invalid."""


def resolve_release_dir(env: dict[str, Any] | None = None) -> Path:
    src = os.environ if env is None else env
    raw = str(src.get("EVOLVMEM_CLIENT_RELEASES_DIR") or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_CLIENT_RELEASES_DIR


def _resolve_tls_url(env: dict[str, Any] | None = None) -> str:
    src = os.environ if env is None else env
    explicit = str(src.get("EVOLVMEM_LAN_TLS_URL") or "").strip()
    if explicit:
        return explicit
    port = str(src.get("EVOLVMEM_LAN_TLS_PORT") or "9443").strip() or "9443"
    return f"https://192.168.1.135:{port}/mcp"


def _trusted_keys(env: dict[str, Any] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    override = str(src.get("EVOLVMEM_CLIENT_TRUSTED_PUBKEYS_JSON") or "").strip()
    if override:
        raw = json.loads(override)
        if not isinstance(raw, dict) or not raw:
            raise ClientReleaseError("invalid_trusted_pubkeys_override")
        return {str(k): str(v) for k, v in raw.items() if k and v}
    return dict(TRUSTED_RELEASE_PUBLIC_KEYS)


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def verify_release_manifest(
    manifest_doc: dict[str, Any],
    zip_bytes: bytes | None = None,
    *,
    env: dict[str, Any] | None = None,
    artifact_key: str | None = None,
    artifact_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Verify Ed25519 signature over signed_payload_b64 and optional zip/platform artifact SHA-256."""
    if not isinstance(manifest_doc, dict):
        raise ClientReleaseError("invalid_manifest_object")
    if str(manifest_doc.get("signature_alg") or "").lower() != "ed25519":
        raise ClientReleaseError("unsupported_signature_alg")
    kid = str(manifest_doc.get("public_key_id") or "").strip()
    pub_b64 = _trusted_keys(env).get(kid)
    if not pub_b64:
        raise ClientReleaseError(f"untrusted_public_key_id:{kid}")

    try:
        payload_bytes = base64.b64decode(str(manifest_doc.get("signed_payload_b64") or ""), validate=True)
        sig_bytes = base64.b64decode(str(manifest_doc.get("signature_b64") or ""), validate=True)
        raw_pub = base64.b64decode(pub_b64, validate=True)
        Ed25519PublicKey.from_public_bytes(raw_pub).verify(sig_bytes, payload_bytes)
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise ClientReleaseError("invalid_release_signature") from exc

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClientReleaseError("invalid_signed_payload_json") from exc
    if not isinstance(payload, dict) or not _VERSION_RE.fullmatch(str(payload.get("version") or "")):
        raise ClientReleaseError("invalid_signed_payload_version")
    if not isinstance(payload.get("files"), dict) or "evolvmem-codex.ps1" not in payload["files"]:
        raise ClientReleaseError("invalid_signed_payload_files")

    if zip_bytes is not None:
        exp_sha = str(payload.get("zip_sha256") or "")
        exp_len = int(payload.get("zip_bytes") or -1)
        got_sha = hashlib.sha256(zip_bytes).hexdigest()
        if got_sha != exp_sha or len(zip_bytes) != exp_len:
            raise ClientReleaseError("zip_sha256_mismatch")

    if artifact_key is not None and artifact_bytes is not None:
        plats = payload.get("platforms") or {}
        meta = plats.get(artifact_key) if isinstance(plats, dict) else None
        if not isinstance(meta, dict):
            raise ClientReleaseError(f"missing_signed_platform:{artifact_key}")
        exp_sha = str(meta.get("sha256") or "")
        exp_len = int(meta.get("bytes") or -1)
        got_sha = hashlib.sha256(artifact_bytes).hexdigest()
        if got_sha != exp_sha or len(artifact_bytes) != exp_len:
            raise ClientReleaseError("artifact_sha256_mismatch")
    return payload


def load_channels(release_dir: Path) -> dict[str, Any]:
    path = Path(release_dir) / "channels.json"
    if not path.is_file():
        return {"schema_version": 1, "channels": {}}
    raw = json.loads(path.read_text(encoding="utf-8"))
    channels = raw.get("channels") if isinstance(raw, dict) else {}
    return {"schema_version": 1, "channels": dict(channels) if isinstance(channels, dict) else {}}


def update_channel(
    release_dir: Path,
    *,
    channel: str,
    version: str | None = None,
    rollout_percent: int | None = None,
    halted: bool | None = None,
    rollback_to: str | None = None,
    agent_migration_enabled: bool | None = None,
    min_agent_version: str | None = None,
) -> dict[str, Any]:
    """Update a release channel config atomically after verifying target releases exist and verify."""
    ch = str(channel or "").strip().lower()
    if ch not in _CHANNELS:
        raise ClientReleaseError("invalid_channel")
    rel_dir = Path(release_dir)
    doc = load_channels(rel_dir)
    cur = dict(doc["channels"].get(ch) or {
        "version": "",
        "rollout_percent": 100,
        "halted": False,
        "rollback_to": "",
        "agent_migration_enabled": False,
        "min_agent_version": "",
    })
    if version is not None:
        v = str(version).strip()
        if not _VERSION_RE.fullmatch(v):
            raise ClientReleaseError("invalid_version")
        _load_verified_version(rel_dir, v, check_zip=True)
        cur["version"] = v
    if rollout_percent is not None:
        cur["rollout_percent"] = max(0, min(100, int(rollout_percent)))
    if halted is not None:
        cur["halted"] = bool(halted)
    if rollback_to is not None:
        rb = str(rollback_to).strip()
        if rb:
            if not _VERSION_RE.fullmatch(rb):
                raise ClientReleaseError("invalid_rollback_version")
            _load_verified_version(rel_dir, rb, check_zip=True)
        cur["rollback_to"] = rb
    if agent_migration_enabled is not None:
        cur["agent_migration_enabled"] = bool(agent_migration_enabled)
    if min_agent_version is not None:
        cur["min_agent_version"] = str(min_agent_version).strip()[:64]
    cur["updated_at"] = datetime.now(timezone.utc).isoformat()
    doc["channels"][ch] = cur
    _atomic_write_json(rel_dir / "channels.json", doc)
    return cur


def _load_verified_version(
    release_dir: Path,
    version: str,
    *,
    check_zip: bool = True,
    env: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bytes | None]:
    if not _VERSION_RE.fullmatch(version):
        raise FileNotFoundError("signed_client_release_unavailable")
    ver_dir = Path(release_dir) / "releases" / version
    man_path = ver_dir / "release-manifest.json"
    zip_path = ver_dir / "windows.zip"
    if not man_path.is_file() or not zip_path.is_file():
        raise FileNotFoundError("signed_client_release_unavailable")
    doc = json.loads(man_path.read_text(encoding="utf-8"))
    zbytes = zip_path.read_bytes() if check_zip else None
    payload = verify_release_manifest(doc, zbytes, env=env)
    return doc, payload, zbytes


def _bucket_percent(device_or_user: str, version: str) -> int:
    digest = hashlib.sha256(f"{device_or_user}:{version}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


def _pick_target(
    release_dir: Path,
    *,
    user_id: str,
    device_id: str,
    channel: str,
    pinned_version: str,
) -> tuple[str, dict[str, Any]]:
    pin = str(pinned_version or "").strip()
    channels = load_channels(release_dir).get("channels") or {}
    ch_name = channel if channel in _CHANNELS else "stable"
    ch = dict(channels.get(ch_name) or channels.get("stable") or {})
    mig_enabled = bool(ch.get("agent_migration_enabled", False))
    min_agent_ver = str(ch.get("min_agent_version") or "")
    if pin:
        return pin, {
            "channel": ch_name, "pinned_version": pin, "halted": False, "rollback_to": "",
            "rollout_percent": 100, "rollout_eligible": True,
            "agent_migration_enabled": mig_enabled, "min_agent_version": min_agent_ver,
        }

    ver = str(ch.get("version") or "").strip()
    if not ver:
        raise FileNotFoundError("signed_client_release_unavailable")

    halted = bool(ch.get("halted", False))
    rollback_to = str(ch.get("rollback_to") or "").strip()
    pct = max(0, min(100, int(ch.get("rollout_percent", 100))))

    if halted:
        chosen = rollback_to or ver
        return chosen, {
            "channel": ch_name, "pinned_version": "", "halted": True, "rollback_to": rollback_to,
            "rollout_percent": pct, "rollout_eligible": bool(rollback_to),
            "agent_migration_enabled": False, "min_agent_version": min_agent_ver,
        }

    eligible = pct >= 100 or _bucket_percent(device_id or user_id or "anon", ver) < pct
    chosen = rollback_to if (not eligible and rollback_to) else ver
    return chosen, {
        "channel": ch_name, "pinned_version": "", "halted": False, "rollback_to": rollback_to,
        "rollout_percent": pct, "rollout_eligible": eligible,
        "agent_migration_enabled": mig_enabled and eligible, "min_agent_version": min_agent_ver,
    }


def resolve_client_manifest(
    *,
    user_id: str = "",
    device_id: str = "",
    channel: str = "stable",
    pinned_version: str = "",
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return signed client manifest compatible with PS1 and Go Agent/Bootstrap."""
    rel_dir = resolve_release_dir(env)
    if not rel_dir.is_dir():
        raise FileNotFoundError("signed_client_release_unavailable")
    target_ver, meta = _pick_target(
        rel_dir, user_id=user_id, device_id=device_id, channel=channel, pinned_version=pinned_version
    )
    try:
        doc, payload, _ = _load_verified_version(rel_dir, target_ver, check_zip=True, env=env)
    except ClientReleaseError as exc:
        raise FileNotFoundError("signed_client_release_unavailable") from exc

    platforms = payload.get("platforms") if isinstance(payload.get("platforms"), dict) else {}
    has_win_agent = isinstance(payload.get("agent_files"), dict) and "evolvmem-agent.exe" in payload["agent_files"]
    mig_enabled = bool(meta.get("agent_migration_enabled")) and has_win_agent
    return {
        "schema_version": 1,
        "version": str(payload["version"]),
        "channel": meta["channel"],
        "pinned_version": meta["pinned_version"],
        "halted": meta["halted"],
        "rollback_to": meta["rollback_to"],
        "rollout_percent": meta["rollout_percent"],
        "rollout_eligible": meta["rollout_eligible"],
        "tls_url": _resolve_tls_url(env),
        "bundle_sha256": str(payload.get("bundle_sha256") or ""),
        "zip_sha256": str(payload.get("zip_sha256") or ""),
        "zip_bytes": int(payload.get("zip_bytes") or 0),
        "zip_path": "/client/windows.zip",
        "release_zip_path": f"/agent/releases/{payload['version']}/windows.zip",
        "files": payload["files"],
        "agent_files": payload.get("agent_files") or {},
        "platforms": platforms,
        "agent_migration": {
            "enabled": mig_enabled,
            "min_version": meta.get("min_agent_version") or str(payload["version"]),
        },
        "signature_alg": doc["signature_alg"],
        "public_key_id": doc["public_key_id"],
        "signed_payload_b64": doc["signed_payload_b64"],
        "signature_b64": doc["signature_b64"],
    }


def read_verified_release_zip(
    version: str | None = None,
    *,
    user_id: str = "",
    device_id: str = "",
    channel: str = "stable",
    pinned_version: str = "",
    env: dict[str, Any] | None = None,
) -> tuple[str, bytes]:
    rel_dir = resolve_release_dir(env)
    if not rel_dir.is_dir():
        raise FileNotFoundError("signed_client_release_unavailable")
    if version:
        target_ver = str(version).strip()
    else:
        target_ver, _ = _pick_target(
            rel_dir, user_id=user_id, device_id=device_id, channel=channel, pinned_version=pinned_version
        )
    try:
        _doc, payload, zbytes = _load_verified_version(rel_dir, target_ver, check_zip=True, env=env)
    except ClientReleaseError as exc:
        raise FileNotFoundError("signed_client_release_unavailable") from exc
    assert zbytes is not None
    return str(payload["version"]), zbytes


def read_verified_platform_artifact(
    version: str,
    filename: str,
    *,
    env: dict[str, Any] | None = None,
) -> tuple[str, str, bytes]:
    """Read and Ed25519+SHA256 verify a cross-platform Go Agent archive (`agent-<os>-<arch>.(zip|tar.gz)`)."""
    rel_dir = resolve_release_dir(env)
    if not rel_dir.is_dir() or not _VERSION_RE.fullmatch(version):
        raise FileNotFoundError("signed_client_release_unavailable")
    m = _ARTIFACT_NAME_RE.fullmatch(filename)
    if not m:
        raise FileNotFoundError("signed_client_release_unavailable")
    plat_key = f"{m.group(1)}-{m.group(2)}"
    ctype = "application/zip" if m.group(3) == "zip" else "application/gzip"
    ver_dir = rel_dir / "releases" / version
    man_path = ver_dir / "release-manifest.json"
    art_path = ver_dir / filename
    if not man_path.is_file() or not art_path.is_file():
        raise FileNotFoundError("signed_client_release_unavailable")
    try:
        doc = json.loads(man_path.read_text(encoding="utf-8"))
        art_bytes = art_path.read_bytes()
        payload = verify_release_manifest(doc, env=env, artifact_key=plat_key, artifact_bytes=art_bytes)
    except (ClientReleaseError, ValueError, OSError) as exc:
        raise FileNotFoundError("signed_client_release_unavailable") from exc
    return str(payload["version"]), ctype, art_bytes


def list_releases_snapshot(env: dict[str, Any] | None = None) -> dict[str, Any]:
    rel_dir = resolve_release_dir(env)
    if not rel_dir.is_dir():
        return {"configured_dir": str(rel_dir), "available": False, "channels": {}, "versions": []}
    channels = load_channels(rel_dir).get("channels") or {}
    releases_root = rel_dir / "releases"
    versions: list[dict[str, Any]] = []
    if releases_root.is_dir():
        for entry in sorted(releases_root.iterdir(), reverse=True):
            if not entry.is_dir():
                continue
            item: dict[str, Any] = {
                "version": entry.name, "signature_ok": False, "created_utc": "",
                "git_commit": "", "zip_bytes": 0, "platforms": [],
            }
            try:
                _doc, payload, _ = _load_verified_version(rel_dir, entry.name, check_zip=True, env=env)
                item["signature_ok"] = True
                item["created_utc"] = str(payload.get("created_utc") or "")
                item["git_commit"] = str(payload.get("git_commit") or "")
                item["zip_bytes"] = int(payload.get("zip_bytes") or 0)
                plats = payload.get("platforms")
                if isinstance(plats, dict):
                    item["platforms"] = sorted(plats.keys())
            except (FileNotFoundError, ClientReleaseError, ValueError, OSError):
                item["signature_ok"] = False
            versions.append(item)
    versions.sort(
        key=lambda item: (
            tuple(int(n) for n in re.findall(r"\d+", str(item.get("version") or ""))),
            str(item.get("created_utc") or ""),
            str(item.get("version") or ""),
        ),
        reverse=True,
    )
    return {
        "configured_dir": str(rel_dir),
        "available": True,
        "channels": channels,
        "versions": versions,
    }
