"""Zero-dependency Windows Codex client ZIP builder shared by Web Console and LAN MCP."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse
import zipfile

_WINDOWS_BUNDLE_FILES = (
    "install-evolvmem.ps1",
    "evolvmem-codex.ps1",
    "decode-transcript.py",
    "evolvmem-sync.cs",
    "AGENTS.evolvmem.md",
)

_WINDOWS_AUTO_UPDATE_FILES = (
    "evolvmem-codex.ps1",
    "pitfall_hook.py",
    "decode-transcript.py",
)


def _extract_host(origin: str) -> str:
    s = str(origin or "").strip()
    if not s:
        return ""
    parsed = urlparse(s if "://" in s else f"http://{s}")
    return str(parsed.hostname or "").strip()


def resolve_client_bundle_info(env: dict[str, Any] | None = None) -> dict[str, Any]:
    src_env = os.environ if env is None else env
    sso_origin = str(src_env.get("EVOLVMEM_COMPANY_SSO_PUBLIC_ORIGIN") or "").strip().rstrip("/")
    lan_host = _extract_host(str(src_env.get("EVOLVMEM_LAN_PUBLIC_HOST") or sso_origin)) or "192.168.1.135"
    mcp_port = int(str(src_env.get("EVOLVMEM_LAN_MCP_PORT") or "9378").strip() or "9378")
    web_port = int(str(src_env.get("EVOLVMEM_WEB_PORT") or "9377").strip() or "9377")

    mcp_url = str(src_env.get("EVOLVMEM_LAN_MCP_PUBLIC_URL") or f"http://{lan_host}:{mcp_port}/mcp").strip()
    client_zip_url = str(
        src_env.get("EVOLVMEM_LAN_CLIENT_ZIP_URL")
        or (
            re.sub(r"/mcp/?$", "/client/windows.zip", mcp_url)
            if re.search(r"/mcp/?$", mcp_url)
            else f"{mcp_url.rstrip('/')}/client/windows.zip"
        )
    ).strip()
    web_url = str(src_env.get("EVOLVMEM_WEB_PUBLIC_URL") or f"http://{lan_host}:{web_port}").strip().rstrip("/")

    pkg_root = Path(__file__).resolve().parent
    repo_root = pkg_root.parent
    win_dir_candidates = [
        str(src_env.get("EVOLVMEM_WINDOWS_CLIENT_DIR") or "").strip(),
        str(repo_root / "scripts" / "windows"),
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
        str(pkg_root / "pitfall_hook.py"),
        "/home/jiangli/.worktrees/evolvmem-evolution/evolvmem/pitfall_hook.py",
    ]
    pitfall_path: Path | None = None
    for cand in pitfall_candidates:
        p = Path(cand).expanduser()
        if p.is_file():
            pitfall_path = p
            break

    return {
        "mcp_url": mcp_url,
        "client_zip_url": client_zip_url,
        "web_url": web_url,
        "sso_origin": sso_origin or f"http://{lan_host}",
        "windows_dir": win_dir,
        "pitfall_path": pitfall_path,
    }


def build_windows_client_zip(*, env: dict[str, Any] | None = None) -> bytes:
    """Build an in-memory Windows Codex client installer ZIP (zero secrets embedded)."""
    info = resolve_client_bundle_info(env)
    win_dir: Path | None = info.get("windows_dir")
    if win_dir is None or not win_dir.is_dir():
        raise FileNotFoundError("windows_client_bundle_unavailable")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in _WINDOWS_BUNDLE_FILES:
            fp = win_dir / fname
            if fp.is_file():
                zf.write(fp, arcname=f"evolvmem-windows-client/scripts/windows/{fname}")
        pitfall_path: Path | None = info.get("pitfall_path")
        if pitfall_path is not None and pitfall_path.is_file():
            zf.write(pitfall_path, arcname="evolvmem-windows-client/scripts/windows/pitfall_hook.py")

        readme_text = (
            "EvolvMem Windows Codex 客户端接入说明\r\n"
            "========================================\r\n\r\n"
            f"局域网 MCP 地址：{info['mcp_url']}\r\n"
            f"安装包下载地址：{info['client_zip_url']} （需携带 Authorization: Bearer <EVOLVMEM_TOKEN>）\r\n"
            f"Web 控制台入口：{info['sso_origin']} （或 {info['web_url']}）\r\n\r\n"
            "安装步骤（在解压后的 evolvmem-windows-client 目录打开 PowerShell）：\r\n\r\n"
            "1. 将管理员发给你的专属 Token 写入本机用户环境变量：\r\n"
            "   $s = Read-Host '粘贴你的 EvolvMem Token' -AsSecureString\r\n"
            "   $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)\r\n"
            "   try { [Environment]::SetEnvironmentVariable('EVOLVMEM_TOKEN', [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b), 'User') } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }\r\n\r\n"
            "2. 关闭并重开 PowerShell，然后执行一键安装与自检（把 <你的principal_id> 换成管理员接入指引中给出的 ExpectedUser）：\r\n"
            f"   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\\scripts\\windows\\install-evolvmem.ps1 -Url '{info['mcp_url']}' -ExpectedUser '<你的principal_id>' -RunSelfTest\r\n\r\n"
            "3. 重启 Codex 桌面版/CLI 即可生效。\r\n"
        )
        zf.writestr("evolvmem-windows-client/README-接入说明.txt", readme_text.encode("utf-8"))

    return buf.getvalue()


def build_windows_client_manifest(*, env: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return SHA-256 manifest of auto-updatable Windows client runtime files."""
    info = resolve_client_bundle_info(env)
    win_dir: Path | None = info.get("windows_dir")
    if win_dir is None or not win_dir.is_dir():
        raise FileNotFoundError("windows_client_bundle_unavailable")

    sources: dict[str, Path | None] = {
        "evolvmem-codex.ps1": win_dir / "evolvmem-codex.ps1",
        "decode-transcript.py": win_dir / "decode-transcript.py",
        "pitfall_hook.py": info.get("pitfall_path"),
    }
    files: dict[str, dict[str, Any]] = {}
    for fname in _WINDOWS_AUTO_UPDATE_FILES:
        fp = sources.get(fname)
        if fp is None or not fp.is_file():
            continue
        raw = fp.read_bytes()
        files[fname] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "zip_entry": f"evolvmem-windows-client/scripts/windows/{fname}",
        }
    if "evolvmem-codex.ps1" not in files:
        raise FileNotFoundError("windows_client_bundle_unavailable")
    bundle_sha = hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": 1,
        "bundle_sha256": bundle_sha,
        "zip_path": "/client/windows.zip",
        "files": files,
    }
