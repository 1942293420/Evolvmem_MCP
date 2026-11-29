"""Status-only client fleet health watchdog and Feishu alert dispatcher (DM or webhook)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Callable
import urllib.error
import urllib.request

from evolvmem.client_fleet import get_effective_policy, get_fleet_snapshot
from evolvmem.client_release import list_releases_snapshot
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.web_v2.api_client_fleet import _registered_credentials

DEFAULT_ALERT_STATE_PATH = Path.home() / ".local/share/evolvmem-client-releases/alert-state.json"
DEFAULT_FEISHU_AUTH_PATH = "/home/jiangli/.claude/evolvmem/web_auth.json"


def _default_sender(webhook_url: str, card: dict[str, Any]) -> None:
    data = json.dumps(card, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"feishu_webhook_http_{resp.status}")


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


def _build_feishu_message(title: str, lines: list[str]) -> dict[str, Any]:
    return {
        "msg_type": "text",
        "content": {"text": title + "\n" + "\n".join(lines)},
    }


def _resolve_alert_config(
    feats: dict[str, Any],
    *,
    webhook_url: str = "",
    dm_open_id: str = "",
    auth_config_path: str = "",
    min_unhealthy_seconds: int | None = None,
    cooldown_seconds: int = 3600,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    src_env = os.environ if env is None else env
    target_url = str(
        webhook_url
        or feats.get("feishu_alert_webhook_url")
        or src_env.get("EVOLVMEM_FEISHU_ALERT_WEBHOOK_URL")
        or ""
    ).strip()
    target_open_id = str(
        dm_open_id
        or feats.get("feishu_alert_open_id")
        or src_env.get("EVOLVMEM_FEISHU_ALERT_OPEN_ID")
        or ""
    ).strip()
    cfg_auth_path = str(
        auth_config_path
        or feats.get("feishu_alert_auth_config")
        or src_env.get("EVOLVMEM_FEISHU_AUTH_CONFIG")
        or DEFAULT_FEISHU_AUTH_PATH
    ).strip()
    app_id, app_secret, owner_open_id = _load_feishu_app_credentials(cfg_auth_path)

    raw_mode = str(feats.get("feishu_alert_mode") or src_env.get("EVOLVMEM_FEISHU_ALERT_MODE") or "").strip().lower()
    if raw_mode in ("dm", "webhook"):
        mode = raw_mode
    elif target_open_id and not target_url:
        mode = "dm"
    else:
        mode = "webhook"

    if mode == "dm" and not target_open_id:
        target_open_id = owner_open_id

    enabled = bool(feats.get("feishu_alerts_enabled", bool(webhook_url or dm_open_id)))
    raw_min = (
        min_unhealthy_seconds
        if min_unhealthy_seconds is not None
        else (feats.get("feishu_alert_min_unhealthy_seconds") or src_env.get("EVOLVMEM_FEISHU_MIN_UNHEALTHY_SECONDS") or 0)
    )
    raw_cd = feats.get("feishu_alert_cooldown_seconds") or src_env.get("EVOLVMEM_FEISHU_COOLDOWN_SECONDS") or cooldown_seconds
    return {
        "enabled": enabled,
        "mode": mode,
        "webhook_url": target_url,
        "open_id": target_open_id,
        "app_id": app_id,
        "app_secret": app_secret,
        "min_unhealthy_seconds": max(0, int(raw_min)),
        "cooldown_seconds": max(1, int(raw_cd)),
    }


def evaluate_fleet_alerts(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    release_snapshot: dict[str, Any] | None = None,
    registered_credentials: list[dict[str, Any]] | None = None,
    state_path: Path = DEFAULT_ALERT_STATE_PATH,
    webhook_url: str = "",
    dm_open_id: str = "",
    auth_config_path: str = "",
    min_unhealthy_seconds: int | None = None,
    cooldown_seconds: int = 3600,
    now: datetime | None = None,
    sender: Callable[[str, dict[str, Any]], None] = _default_sender,
    dm_sender: Callable[[str, str], None] | None = None,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check fleet health and dispatch deduplicated status-only Feishu alerts on failures/recoveries."""
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    store = config_or_store if isinstance(config_or_store, PgConsoleStore) else PgConsoleStore(config_or_store)
    pol = get_effective_policy(store, user_id="", device_id="")
    feats = pol.get("features") or {}
    cfg = _resolve_alert_config(
        feats,
        webhook_url=webhook_url,
        dm_open_id=dm_open_id,
        auth_config_path=auth_config_path,
        min_unhealthy_seconds=min_unhealthy_seconds,
        cooldown_seconds=cooldown_seconds,
        env=env,
    )
    enabled = cfg["enabled"]
    mode = cfg["mode"]
    target_url = cfg["webhook_url"]
    target_open_id = cfg["open_id"]
    app_id = cfg["app_id"]
    app_secret = cfg["app_secret"]
    min_unhealthy = cfg["min_unhealthy_seconds"]
    cooldown = cfg["cooldown_seconds"]

    state: dict[str, Any] = {"devices": {}}
    if Path(state_path).is_file():
        try:
            loaded = json.loads(Path(state_path).read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("devices"), dict):
                state = loaded
        except (OSError, ValueError):
            pass

    if mode == "dm":
        has_creds = dm_sender is not None or bool(app_id and app_secret)
        if not enabled or not target_open_id or not has_creds:
            return {"ok": True, "enabled": False, "mode": mode, "sent": 0, "skipped_reason": "disabled_or_no_target"}
    else:
        if not enabled or not target_url:
            return {"ok": True, "enabled": False, "mode": mode, "sent": 0, "skipped_reason": "disabled_or_no_webhook"}

    def _dispatch(msg: dict[str, Any]) -> None:
        if mode == "dm":
            text = str((msg.get("content") or {}).get("text") or "")
            if dm_sender is not None:
                dm_sender(target_open_id, text)
            else:
                _send_feishu_dm(target_open_id, text, app_id=app_id, app_secret=app_secret)
        else:
            sender(target_url, msg)

    rel_snap = release_snapshot if release_snapshot is not None else list_releases_snapshot(env)
    creds = registered_credentials if registered_credentials is not None else _registered_credentials(env)
    fleet = get_fleet_snapshot(store, release_snapshot=rel_snap, registered_credentials=creds, now=now_dt)

    sent_events: list[dict[str, Any]] = []
    dev_states: dict[str, Any] = state.setdefault("devices", {})
    for d in fleet.get("devices") or []:
        dev_id = str(d.get("device_id") or "")
        health = str(d.get("health") or "")
        if not dev_id or health == "never_seen":
            continue
        prev = dict(dev_states.get(dev_id) or {})
        last_alert_ts = float(prev.get("last_alert_ts") or 0.0)
        now_ts = now_dt.timestamp()

        if health == "offline_or_error":
            unhealthy_since = float(prev.get("unhealthy_since_ts") or 0.0)
            if unhealthy_since <= 0.0:
                unhealthy_since = now_ts
            prev["unhealthy_since_ts"] = unhealthy_since
            unhealthy_dur = max(0.0, now_ts - unhealthy_since)
            if unhealthy_dur >= min_unhealthy and (not bool(prev.get("alerted")) or (now_ts - last_alert_ts) >= cooldown):
                errs = ", ".join(d.get("error_codes") or []) or "无明确错误码"
                lines = [
                    f"设备：{dev_id}",
                    f"版本：{d.get('version') or '未知'}（通道 {d.get('channel') or 'stable'}）",
                    f"最后心跳：{d.get('last_heartbeat_at') or '无'}",
                    f"Hooks 状态：{d.get('hooks_status') or 'unknown'} | 待传失败：{d.get('pending_failed_versions', 0)}",
                    f"错误码：{errs}",
                ]
                if min_unhealthy > 0:
                    lines.insert(2, f"持续异常：{int(unhealthy_dur // 60)} 分钟")
                msg = _build_feishu_message(
                    f"🔴 EvolvMem 客户端异常告警：{d.get('user_id') or dev_id}",
                    lines,
                )
                _dispatch(msg)
                prev.update(last_health=health, last_alert_ts=now_ts, alerted=True)
                sent_events.append({"device_id": dev_id, "kind": "offline_or_error"})
            else:
                prev["last_health"] = health
        elif health == "healthy":
            prev["unhealthy_since_ts"] = 0.0
            if bool(prev.get("alerted")):
                msg = _build_feishu_message(
                    f"🟢 EvolvMem 客户端已恢复正常：{d.get('user_id') or dev_id}",
                    [
                        f"设备：{dev_id}",
                        f"版本：{d.get('version') or '未知'}",
                        f"最后心跳：{d.get('last_heartbeat_at') or '刚刚'}",
                    ],
                )
                _dispatch(msg)
                prev.update(last_health=health, alerted=False, recovered_ts=now_ts)
                sent_events.append({"device_id": dev_id, "kind": "recovered"})
            else:
                prev["last_health"] = health
        else:
            prev["unhealthy_since_ts"] = 0.0
            prev["last_health"] = health
        dev_states[dev_id] = prev

    Path(state_path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(state_path).with_name(f".{Path(state_path).name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)
    return {"ok": True, "enabled": True, "mode": mode, "sent": len(sent_events), "events": sent_events}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="EvolvMem client fleet watchdog alerting")
    ap.add_argument("--control-config", default=os.environ.get("EVOLVMEM_CONSOLE_PG_CONFIG") or "/home/jiangli/.config/evolvmem-pg/control.json")
    ap.add_argument("--state-path", type=Path, default=DEFAULT_ALERT_STATE_PATH)
    ap.add_argument("--send-test", action="store_true", help="Send a single test Feishu DM/webhook alert and exit")
    args = ap.parse_args(argv)
    store = PgConsoleStore(PgControlConfig.from_file(args.control_config))
    if args.send_test:
        pol = get_effective_policy(store, user_id="", device_id="")
        cfg = _resolve_alert_config(pol.get("features") or {})
        text = "✅ EvolvMem 客户端异常私聊告警已启用\n规则：客户端持续异常 ≥ 30 分钟时自动私聊通知，恢复正常后自动补发恢复通知。"
        if cfg["mode"] == "dm":
            if not cfg["open_id"] or not (cfg["app_id"] and cfg["app_secret"]):
                raise RuntimeError("missing_dm_open_id_or_app_credentials")
            _send_feishu_dm(cfg["open_id"], text, app_id=cfg["app_id"], app_secret=cfg["app_secret"])
            print(json.dumps({"ok": True, "mode": "dm", "sent_test": True, "open_id": cfg["open_id"]}, ensure_ascii=False))
            return 0
        if not cfg["webhook_url"]:
            raise RuntimeError("missing_webhook_url")
        _default_sender(cfg["webhook_url"], {"msg_type": "text", "content": {"text": text}})
        print(json.dumps({"ok": True, "mode": "webhook", "sent_test": True}, ensure_ascii=False))
        return 0
    res = evaluate_fleet_alerts(store, state_path=args.state_path)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
