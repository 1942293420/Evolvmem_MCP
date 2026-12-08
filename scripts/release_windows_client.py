"""Offline Ed25519 signing and atomic remote publishing CLI for Windows & multi-platform clients."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tarfile
from typing import Any, Sequence
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

CLIENT_FILES = (
    ("evolvmem-codex.ps1", "scripts/windows/evolvmem-codex.ps1"),
    ("pitfall_hook.py", "evolvmem/pitfall_hook.py"),
    ("decode-transcript.py", "scripts/windows/decode-transcript.py"),
    ("evolvmem-sync.cs", "scripts/windows/evolvmem-sync.cs"),
    ("AGENTS.evolvmem.md", "scripts/windows/AGENTS.evolvmem.md"),
    ("install-evolvmem.ps1", "scripts/windows/install-evolvmem.ps1"),
)
_PLATFORMS = (
    ("windows-amd64", "zip", ("evolvmem-bootstrap.exe", "evolvmem-agent.exe", "evolvmem-tray.exe")),
    ("linux-amd64", "tar.gz", ("evolvmem-bootstrap", "evolvmem-agent")),
    ("darwin-arm64", "tar.gz", ("evolvmem-bootstrap", "evolvmem-agent")),
    ("darwin-amd64", "tar.gz", ("evolvmem-bootstrap", "evolvmem-agent")),
)
_VER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def cmd_keygen(out_dir: Path) -> dict[str, str]:
    out_dir = Path(out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    priv_path = out_dir / "evolvmem-client-ed25519.key"
    pub_path = out_dir / "evolvmem-client-ed25519.pub.json"
    if priv_path.exists():
        priv = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
    else:
        priv = Ed25519PrivateKey.generate()
        priv_bytes = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        fd = os.open(str(priv_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(priv_bytes)
    raw_pub = priv.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    pub_b64 = base64.b64encode(raw_pub).decode("ascii")
    key_id = hashlib.sha256(raw_pub).hexdigest()[:16]
    pub_doc = {"key_id": key_id, "algorithm": "ed25519", "public_key_b64": pub_b64}
    pub_path.write_text(json.dumps(pub_doc, indent=2) + "\n", encoding="utf-8")
    return pub_doc


def _build_readme(*, version: str, mcp_url: str, tls_url: str, zip_url: str, sso_origin: str, web_url: str) -> str:
    return (
        f"EvolvMem Windows 客户端安装包（版本 {version}）\r\n"
        "========================================\r\n\r\n"
        f"局域网 MCP 地址（HTTPS 优先）：{tls_url}\r\n"
        f"局域网 MCP 兼容地址（HTTP）：{mcp_url}\r\n"
        f"安装包下载地址：{zip_url} （需携带 Authorization: Bearer <EVOLVMEM_TOKEN>）\r\n"
        f"Web 控制台入口：{sso_origin} （或 {web_url}）\r\n\r\n"
        "一、Antigravity / Go 客户端一键安装（推荐，在解压后的 evolvmem-windows-client 目录打开 PowerShell）：\r\n\r\n"
        "1. 交互读入管理员发给你的专属 Token 到 $t（不留明文历史），一键写入配置、Credential Manager、后台守护与 Antigravity 插件并自检：\r\n"
        "   $t | .\\agent\\evolvmem-agent.exe install --url '" + mcp_url + "' --expected-user '<你的principal_id>' --token-stdin\r\n"
        "2. 安装输出 ok=true 后，完全退出并重新打开 Antigravity 即可生效。\r\n"
        "3. 如需卸载清理（移除自启、Antigravity 插件、Codex hooks、Credential Manager 凭据与本地安装目录）：\r\n"
        "   %LOCALAPPDATA%\\EvolvMem\\Codex\\evolvmem-bootstrap.exe uninstall --purge\r\n\r\n"
        "二、旧版 Codex PS1 方式：\r\n\r\n"
        "1. 将管理员发给你的专属 Token 写入本机用户环境变量 EVOLVMEM_TOKEN\r\n"
        "2. 执行一键安装与自检：\r\n"
        f"   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\\scripts\\windows\\install-evolvmem.ps1 -Url '{mcp_url}' -ExpectedUser '<你的principal_id>' -RunSelfTest\r\n"
    )


def _assert_windows_gui_subsystem(path: Path, raw: bytes) -> None:
    if len(raw) < 0x40 or raw[:2] != b"MZ":
        return
    pe_off = struct.unpack_from("<I", raw, 0x3C)[0]
    if pe_off + 24 + 70 > len(raw) or raw[pe_off : pe_off + 4] != b"PE\x00\x00":
        return
    subsystem = struct.unpack_from("<H", raw, pe_off + 24 + 68)[0]
    if subsystem != 2:
        raise ValueError(f"tray_not_windows_gui_subsystem:{path.name}:{subsystem}")


def _pack_platform_archive(bin_dir: Path, fmt: str, bin_names: tuple[str, ...]) -> bytes | None:
    files = []
    for name in bin_names:
        p = bin_dir / name
        if p.is_file():
            raw = p.read_bytes()
            if name == "evolvmem-tray.exe":
                _assert_windows_gui_subsystem(p, raw)
            files.append((name, raw))
    if not any(n.startswith("evolvmem-agent") for n, _ in files) or not any(n.startswith("evolvmem-bootstrap") for n, _ in files):
        return None
    buf = io.BytesIO()
    if fmt == "zip":
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, raw in files:
                zf.writestr(name, raw)
    else:
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, raw in files:
                ti = tarfile.TarInfo(name=name)
                ti.size = len(raw)
                ti.mode = 0o755
                tf.addfile(ti, io.BytesIO(raw))
    return buf.getvalue()


def cmd_sign(
    *,
    source_dir: Path,
    version: str,
    key_path: Path,
    out_dir: Path,
    git_commit: str = "",
    agent_bin_dir: Path | None = None,
    mcp_url: str = "http://192.168.1.135:9378/mcp",
    tls_url: str = "https://192.168.1.135:9443/mcp",
    sso_origin: str = "http://192.168.1.135",
    web_url: str = "http://192.168.1.135:9377",
) -> dict[str, Any]:
    if not _VER_RE.fullmatch(version):
        raise ValueError(f"invalid_version:{version}")
    src_root = Path(source_dir).expanduser().resolve()
    out_root = Path(out_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    ps1_bytes = (src_root / "scripts/windows/evolvmem-codex.ps1").read_bytes()
    bad_idx = next((i for i, b in enumerate(ps1_bytes) if b > 127), None)
    if bad_idx is not None:
        raise ValueError(f"ps1_not_pure_ascii_at_byte:{bad_idx}")

    files_meta: dict[str, dict[str, Any]] = {}
    agent_files_meta: dict[str, dict[str, Any]] = {}
    platforms_meta: dict[str, dict[str, Any]] = {}

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, rel in CLIENT_FILES:
            fp = src_root / rel
            if not fp.is_file():
                raise FileNotFoundError(f"missing_client_file:{fp}")
            raw = fp.read_bytes()
            arc = f"evolvmem-windows-client/scripts/windows/{name}"
            zf.writestr(arc, raw)
            files_meta[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "zip_entry": arc}

        if agent_bin_dir is not None:
            abin = Path(agent_bin_dir).expanduser().resolve()
            win_bin_dir = abin / "windows-amd64"
            for bname in ("evolvmem-bootstrap.exe", "evolvmem-agent.exe", "evolvmem-tray.exe"):
                bp = win_bin_dir / bname
                if bp.is_file():
                    raw_b = bp.read_bytes()
                    if bname == "evolvmem-tray.exe":
                        _assert_windows_gui_subsystem(bp, raw_b)
                    arc_b = f"evolvmem-windows-client/agent/{bname}"
                    zf.writestr(arc_b, raw_b)
                    agent_files_meta[bname] = {"sha256": hashlib.sha256(raw_b).hexdigest(), "bytes": len(raw_b), "zip_entry": arc_b}
            for plat, fmt, bnames in _PLATFORMS:
                packed = _pack_platform_archive(abin / plat, fmt, bnames)
                if packed is not None:
                    fname = f"agent-{plat}.{fmt}"
                    (out_root / fname).write_bytes(packed)
                    platforms_meta[plat] = {
                        "artifact_path": f"/agent/releases/{version}/{fname}",
                        "sha256": hashlib.sha256(packed).hexdigest(),
                        "bytes": len(packed),
                        "format": fmt,
                    }

        zip_url = re.sub(r"/mcp/?$", "/client/windows.zip", mcp_url) if re.search(r"/mcp/?$", mcp_url) else f"{mcp_url.rstrip('/')}/client/windows.zip"
        readme = _build_readme(version=version, mcp_url=mcp_url, tls_url=tls_url, zip_url=zip_url, sso_origin=sso_origin, web_url=web_url)
        zf.writestr("evolvmem-windows-client/README-接入说明.txt", readme.encode("utf-8"))

    zip_bytes = buf.getvalue()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()
    bundle_sha = hashlib.sha256(json.dumps(files_meta, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    if not git_commit and (src_root / ".git").exists():
        git_commit = subprocess.check_output(["git", "-C", str(src_root), "rev-parse", "--short=8", "HEAD"], text=True).strip()

    priv = serialization.load_pem_private_key(Path(key_path).expanduser().read_bytes(), password=None)
    if not isinstance(priv, Ed25519PrivateKey):
        raise TypeError("expected_ed25519_private_key")
    raw_pub = priv.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    key_id = hashlib.sha256(raw_pub).hexdigest()[:16]

    signed_payload: dict[str, Any] = {
        "schema_version": 1,
        "version": version,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git_commit,
        "zip_sha256": zip_sha,
        "zip_bytes": len(zip_bytes),
        "bundle_sha256": bundle_sha,
        "files": files_meta,
    }
    if agent_files_meta:
        signed_payload["agent_files"] = agent_files_meta
    if platforms_meta:
        signed_payload["platforms"] = platforms_meta
    payload_bytes = json.dumps(signed_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig_bytes = priv.sign(payload_bytes)
    manifest_doc = {
        "schema_version": 1,
        "version": version,
        "created_utc": signed_payload["created_utc"],
        "git_commit": git_commit,
        "signature_alg": "ed25519",
        "public_key_id": key_id,
        "signed_payload_b64": base64.b64encode(payload_bytes).decode("ascii"),
        "signature_b64": base64.b64encode(sig_bytes).decode("ascii"),
    }
    (out_root / "windows.zip").write_bytes(zip_bytes)
    (out_root / "release-manifest.json").write_text(json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "version": version, "key_id": key_id, "zip_sha256": zip_sha,
        "zip_bytes": len(zip_bytes), "platforms": sorted(platforms_meta.keys()), "out_dir": str(out_root),
    }


def _write_immutable_if_new(path: Path, raw: bytes) -> None:
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() == hashlib.sha256(raw).hexdigest():
            return
        raise FileExistsError(f"immutable_artifact_conflict:{path}")
    path.write_bytes(raw)
    os.chmod(path, 0o444)


def cmd_publish(
    *,
    signed_dir: Path,
    channel: str,
    rollout: int = 100,
    halted: bool = False,
    rollback_to: str = "",
    agent_migration: bool | None = None,
    local_base: Path | None = None,
    remote_host: str = "",
    remote_base: str = "/home/jiangli/.local/share/evolvmem-client-releases",
) -> dict[str, Any]:
    sdir = Path(signed_dir).expanduser().resolve()
    man_bytes = (sdir / "release-manifest.json").read_bytes()
    zip_bytes = (sdir / "windows.zip").read_bytes()
    doc = json.loads(man_bytes.decode("utf-8"))
    version = str(doc["version"])
    if not _VER_RE.fullmatch(version):
        raise ValueError(f"invalid_version:{version}")

    extra_artifacts: dict[str, bytes] = {}
    for p in sorted(sdir.iterdir()):
        if p.is_file() and (p.name.startswith("agent-") and (p.name.endswith(".zip") or p.name.endswith(".tar.gz"))):
            extra_artifacts[p.name] = p.read_bytes()

    if local_base is not None:
        repo_parent = str(Path(__file__).resolve().parent.parent)
        if repo_parent not in sys.path:
            sys.path.insert(0, repo_parent)
        from evolvmem.client_release import update_channel, verify_release_manifest
        verify_release_manifest(doc, zip_bytes)
        rbase = Path(local_base).expanduser().resolve()
        vdir = rbase / "releases" / version
        vdir.mkdir(parents=True, exist_ok=True)
        _write_immutable_if_new(vdir / "windows.zip", zip_bytes)
        _write_immutable_if_new(vdir / "release-manifest.json", man_bytes)
        for aname, araw in extra_artifacts.items():
            plat = aname[len("agent-"):].replace(".tar.gz", "").replace(".zip", "")
            verify_release_manifest(doc, artifact_key=plat, artifact_bytes=araw)
            _write_immutable_if_new(vdir / aname, araw)
        ch = update_channel(
            rbase, channel=channel, version=version, rollout_percent=rollout,
            halted=halted, rollback_to=rollback_to, agent_migration_enabled=agent_migration,
        )
        return {"target": str(vdir), "channel": channel, "channel_state": ch}

    if not remote_host:
        raise ValueError("either --local-base or --remote-host is required")
    pkg_b64 = base64.b64encode(
        json.dumps(
            {
                "version": version,
                "remote_base": remote_base,
                "channel": channel,
                "rollout": int(rollout),
                "halted": bool(halted),
                "rollback_to": rollback_to,
                "agent_migration": agent_migration,
                "manifest_b64": base64.b64encode(man_bytes).decode("ascii"),
                "zip_b64": base64.b64encode(zip_bytes).decode("ascii"),
                "artifacts": {k: base64.b64encode(v).decode("ascii") for k, v in extra_artifacts.items()},
            },
            separators=(",", ":"),
        ).encode("utf-8")
    ).decode("ascii")
    res = subprocess.run(
        [
            "ssh", "-o", "BatchMode=yes", remote_host,
            "cd /home/jiangli/.worktrees/evolvmem-evolution && .venv/bin/python -c 'from scripts.release_windows_client import _remote_apply_publish; _remote_apply_publish()'",
        ],
        input=pkg_b64 + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(res.stdout.strip().splitlines()[-1])


def _remote_apply_publish() -> None:
    repo_parent = str(Path(__file__).resolve().parent.parent)
    if repo_parent not in sys.path:
        sys.path.insert(0, repo_parent)
    from evolvmem.client_release import update_channel, verify_release_manifest

    d = json.loads(base64.b64decode(sys.stdin.read().strip()).decode("utf-8"))
    man = base64.b64decode(d["manifest_b64"])
    zb = base64.b64decode(d["zip_b64"])
    doc = json.loads(man.decode("utf-8"))
    verify_release_manifest(doc, zb)
    rb = Path(d["remote_base"]).expanduser().resolve()
    vd = rb / "releases" / d["version"]
    vd.mkdir(parents=True, exist_ok=True)
    _write_immutable_if_new(vd / "windows.zip", zb)
    _write_immutable_if_new(vd / "release-manifest.json", man)
    for an, ab64 in (d.get("artifacts") or {}).items():
        ar = base64.b64decode(ab64)
        plat = an[len("agent-"):].replace(".tar.gz", "").replace(".zip", "")
        verify_release_manifest(doc, artifact_key=plat, artifact_bytes=ar)
        _write_immutable_if_new(vd / an, ar)
    st = update_channel(
        rb,
        channel=d["channel"],
        version=d["version"],
        rollout_percent=d["rollout"],
        halted=d["halted"],
        rollback_to=d["rollback_to"],
        agent_migration_enabled=d.get("agent_migration"),
    )
    print(json.dumps({"version": d["version"], "channel": d["channel"], "channel_state": st}))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Offline sign and publish EvolvMem multi-platform client releases.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    kg = sub.add_parser("keygen")
    kg.add_argument("--out-dir", type=Path, required=True)
    sg = sub.add_parser("sign")
    sg.add_argument("--source-dir", type=Path, required=True)
    sg.add_argument("--version", required=True)
    sg.add_argument("--key", type=Path, required=True)
    sg.add_argument("--out-dir", type=Path, required=True)
    sg.add_argument("--git-commit", default="")
    sg.add_argument("--agent-bin-dir", type=Path, default=None)
    sg.add_argument("--mcp-url", default="http://192.168.1.135:9378/mcp")
    sg.add_argument("--tls-url", default="https://192.168.1.135:9443/mcp")
    sg.add_argument("--sso-origin", default="http://192.168.1.135")
    sg.add_argument("--web-url", default="http://192.168.1.135:9377")
    pb = sub.add_parser("publish")
    pb.add_argument("--signed-dir", type=Path, required=True)
    pb.add_argument("--channel", choices=("canary", "early", "stable"), required=True)
    pb.add_argument("--rollout", type=int, default=100)
    pb.add_argument("--halted", action="store_true")
    pb.add_argument("--rollback-to", default="")
    pb.add_argument("--enable-agent-migration", action="store_true")
    pb.add_argument("--local-base", type=Path, default=None)
    pb.add_argument("--remote-host", default="")
    pb.add_argument("--remote-base", default="/home/jiangli/.local/share/evolvmem-client-releases")
    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "keygen":
        out = cmd_keygen(args.out_dir)
    elif args.cmd == "sign":
        out = cmd_sign(
            source_dir=args.source_dir, version=args.version, key_path=args.key, out_dir=args.out_dir,
            git_commit=args.git_commit, agent_bin_dir=args.agent_bin_dir, mcp_url=args.mcp_url,
            tls_url=args.tls_url, sso_origin=args.sso_origin, web_url=args.web_url,
        )
    else:
        out = cmd_publish(
            signed_dir=args.signed_dir, channel=args.channel, rollout=args.rollout, halted=args.halted,
            rollback_to=args.rollback_to, agent_migration=True if args.enable_agent_migration else None,
            local_base=args.local_base, remote_host=args.remote_host, remote_base=args.remote_base,
        )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
