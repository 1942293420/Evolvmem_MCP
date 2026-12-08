"""Shared Feishu tenant-token and direct-message helpers."""
from __future__ import annotations

import json
from pathlib import Path
import urllib.error
import urllib.request

DEFAULT_FEISHU_AUTH_PATH = "/home/jiangli/.claude/evolvmem/web_auth.json"


def _load_feishu_app_credentials(auth_config_path: str | Path) -> tuple[str, str, str]:
    p = Path(str(auth_config_path or "").strip()).expanduser()
    if not str(p) or not p.is_file():
        return "", "", ""
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", "", ""
    if not isinstance(raw, dict):
        return "", "", ""
    return (
        str(raw.get("app_id") or "").strip(),
        str(raw.get("app_secret") or "").strip(),
        str(raw.get("owner_open_id") or "").strip(),
    )


def _fetch_feishu_tenant_token(app_id: str, app_secret: str) -> str:
    body = json.dumps({"app_id": app_id, "app_secret": app_secret}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        if resp.status >= 400:
            raise RuntimeError(f"feishu_token_http_{resp.status}")
    payload = json.loads(raw)
    if int(payload.get("code", -1)) != 0 or not payload.get("tenant_access_token"):
        raise RuntimeError(f"feishu_token_error_{payload.get('code')}:{payload.get('msg', '')}")
    return str(payload["tenant_access_token"])


def _send_feishu_dm(open_id: str, text: str, *, app_id: str, app_secret: str) -> None:
    token = _fetch_feishu_tenant_token(app_id, app_secret)
    body = json.dumps(
        {
            "receive_id": open_id,
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id",
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if resp.status >= 400:
                raise RuntimeError(f"feishu_dm_http_{resp.status}")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_body)
            raise RuntimeError(f"feishu_dm_error_{err_json.get('code', exc.code)}:{err_json.get('msg', '')}") from exc
        except ValueError as verr:
            raise RuntimeError(f"feishu_dm_http_{exc.code}:{err_body[:200]}") from verr
    payload = json.loads(raw)
    if int(payload.get("code", -1)) != 0:
        raise RuntimeError(f"feishu_dm_error_{payload.get('code')}:{payload.get('msg', '')}")
