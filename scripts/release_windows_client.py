"""Offline Ed25519 signing and atomic remote publishing CLI for Windows client releases."""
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
import subprocess
import sys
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
        priv_path.write_bytes(priv_bytes)
        try:
            os.chmod(priv_path, 0o600)
        except OSError:
            pass
    pub = priv.public_key()
    raw_pub = pub.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    pub_pem = pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    key_id = hashlib.sha256(raw_pub).hexdigest()[:16]
    pub_doc = {
        "key_id": key_id,
        "public_key_b64": base64.b64encode(raw_pub).decode("ascii"),
        "public_key_pem": pub_pem,
    }
    pub_path.write_text(json.dumps(pub_doc, indent=2) + "\n", encoding="utf-8")
    return {"private_key": str(priv_path), "public_key": str(pub_path), **pub_doc}


def _build_readme(*, version: str, mcp_url: str, zip_url: str, sso_origin: str, web_url: str) -> str:
    return (
        f"EvolvMem Windows Codex 客户端安装包（版本 {version}）\r\n"
        "========================================\r\n\r\n"
        f"局域网 MCP 地址：{mcp_url}\r\n"
        f"安装包下载地址：{zip_url} （需携带 Authorization: Bearer <EVOLVMEM_TOKEN>）\r\n"
        f"Web 控制台入口：{sso_origin} （或 {web_url}）\r\n\r\n"
        "安装步骤（在解压后的 evolvmem-windows-client 目录打开 PowerShell）：\r\n\r\n"
        "1. 将管理员发给你的专属 Token 写入本机用户环境变量 EVOLVMEM_TOKEN\r\n"
        "2. 执行一键安装与自检：\r\n"
        f"   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\\scripts\\windows\\install-evolvmem.ps1 -Url '{mcp_url}' -ExpectedUser '<你的principal_id>' -RunSelfTest\r\n"
    )


def cmd_sign(
    *,
    source_dir: Path,
    version: str,
    key_path: Path,
    out_dir: Path,
    git_commit: str = "",
    mcp_url: str = "http://192.168.1.135:9378/mcp",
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
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, rel in CLIENT_FILES:
            fp = src_root / rel
            if not fp.is_file():
                raise FileNotFoundError(f"missing_client_file:{fp}")
            raw = fp.read_bytes()
            arc = f"evolvmem-windows-client/scripts/windows/{name}"
            zf.writestr(arc, raw)
            files_meta[name] = {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "zip_entry": arc,
            }
        zip_url = re.sub(r"/mcp/?$", "/client/windows.zip", mcp_url) if re.search(r"/mcp/?$", mcp_url) else f"{mcp_url.rstrip('/')}/client/windows.zip"
        readme = _build_readme(version=version, mcp_url=mcp_url, zip_url=zip_url, sso_origin=sso_origin, web_url=web_url)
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

    signed_payload = {
        "schema_version": 1,
        "version": version,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git_commit,
        "zip_sha256": zip_sha,
        "zip_bytes": len(zip_bytes),
        "bundle_sha256": bundle_sha,
        "files": files_meta,
    }
    payload_bytes = json.dumps(signed_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig_bytes = priv.sign(payload_bytes)
    priv.public_key().verify(sig_bytes, payload_bytes)

    manifest_doc = {
        **signed_payload,
        "signature_alg": "ed25519",
        "public_key_id": key_id,
        "signed_payload_b64": base64.b64encode(payload_bytes).decode("ascii"),
        "signature_b64": base64.b64encode(sig_bytes).decode("ascii"),
    }
    (out_root / "windows.zip").write_bytes(zip_bytes)
    (out_root / "release-manifest.json").write_text(json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"version": version, "key_id": key_id, "zip_sha256": zip_sha, "zip_bytes": len(zip_bytes), "out_dir": str(out_root)}


def cmd_publish(
    *,
    signed_dir: Path,
    channel: str,
    rollout: int = 100,
    halted: bool = False,
    rollback_to: str = "",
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

    if local_base is not None:
        repo_parent = str(Path(__file__).resolve().parent.parent)
        if repo_parent not in sys.path:
            sys.path.insert(0, repo_parent)
        from evolvmem.client_release import update_channel, verify_release_manifest
        verify_release_manifest(doc, zip_bytes)
        rbase = Path(local_base).expanduser().resolve()
        vdir = rbase / "releases" / version
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "windows.zip").write_bytes(zip_bytes)
        (vdir / "release-manifest.json").write_bytes(man_bytes)
        ch = update_channel(rbase, channel=channel, version=version, rollout_percent=rollout, halted=halted, rollback_to=rollback_to)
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
                "manifest_b64": base64.b64encode(man_bytes).decode("ascii"),
                "zip_b64": base64.b64encode(zip_bytes).decode("ascii"),
            },
            separators=(",", ":"),
        ).encode("utf-8")
    ).decode("ascii")
    remote_script = (
        "import base64, json, os; from pathlib import Path; "
        "from evolvmem.client_release import update_channel, verify_release_manifest; "
        "d = json.loads(base64.b64decode(input().strip()).decode('utf-8')); "
        "man = base64.b64decode(d['manifest_b64']); zb = base64.b64decode(d['zip_b64']); "
        "verify_release_manifest(json.loads(man.decode('utf-8')), zb); "
        "rb = Path(d['remote_base']).expanduser().resolve(); "
        "vd = rb / 'releases' / d['version']; vd.mkdir(parents=True, exist_ok=True); "
        "(vd / 'windows.zip').write_bytes(zb); os.chmod(vd / 'windows.zip', 0o444); "
        "(vd / 'release-manifest.json').write_bytes(man); os.chmod(vd / 'release-manifest.json', 0o444); "
        "st = update_channel(rb, channel=d['channel'], version=d['version'], rollout_percent=d['rollout'], halted=d['halted'], rollback_to=d['rollback_to']); "
        "print(json.dumps({'version': d['version'], 'channel': d['channel'], 'channel_state': st}))"
    )
    res = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", remote_host, f"cd /home/jiangli/.worktrees/evolvmem-evolution && .venv/bin/python -c {json.dumps(remote_script)}"],
        input=pkg_b64 + "\n",
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(res.stdout.strip().splitlines()[-1])


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Offline sign and publish EvolvMem Windows client releases.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    kg = sub.add_parser("keygen")
    kg.add_argument("--out-dir", type=Path, required=True)
    sg = sub.add_parser("sign")
    sg.add_argument("--source-dir", type=Path, required=True)
    sg.add_argument("--version", required=True)
    sg.add_argument("--key", type=Path, required=True)
    sg.add_argument("--out-dir", type=Path, required=True)
    sg.add_argument("--git-commit", default="")
    sg.add_argument("--mcp-url", default="http://192.168.1.135:9378/mcp")
    sg.add_argument("--sso-origin", default="http://192.168.1.135")
    sg.add_argument("--web-url", default="http://192.168.1.135:9377")
    pb = sub.add_parser("publish")
    pb.add_argument("--signed-dir", type=Path, required=True)
    pb.add_argument("--channel", choices=("canary", "early", "stable"), required=True)
    pb.add_argument("--rollout", type=int, default=100)
    pb.add_argument("--halted", action="store_true")
    pb.add_argument("--rollback-to", default="")
    pb.add_argument("--local-base", type=Path, default=None)
    pb.add_argument("--remote-host", default="")
    pb.add_argument("--remote-base", default="/home/jiangli/.local/share/evolvmem-client-releases")
    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "keygen":
        out = cmd_keygen(args.out_dir)
    elif args.cmd == "sign":
        out = cmd_sign(
            source_dir=args.source_dir, version=args.version, key_path=args.key, out_dir=args.out_dir,
            git_commit=args.git_commit, mcp_url=args.mcp_url, sso_origin=args.sso_origin, web_url=args.web_url,
        )
    else:
        out = cmd_publish(
            signed_dir=args.signed_dir, channel=args.channel, rollout=args.rollout, halted=args.halted,
            rollback_to=args.rollback_to, local_base=args.local_base, remote_host=args.remote_host, remote_base=args.remote_base,
        )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
