"""Status-only client fleet health watchdog and Feishu webhook alert dispatcher."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Callable
import urllib.request

from evolvmem.client_fleet import get_effective_policy, get_fleet_snapshot
from evolvmem.client_release import list_releases_snapshot
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.web_v2.api_client_fleet import _registered_credentials

DEFAULT_ALERT_STATE_PATH = Path.home() / ".local/share/evolvmem-client-releases/alert-state.json"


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


def _build_feishu_message(title: str, lines: list[str]) -> dict[str, Any]:
    return {
        "msg_type": "text",
        "content": {"text": title + "\n" + "\n".join(lines)},
    }


def evaluate_fleet_alerts(
    config_or_store: PgConsoleStore | PgControlConfig,
    *,
    release_snapshot: dict[str, Any] | None = None,
    registered_credentials: list[dict[str, Any]] | None = None,
    state_path: Path = DEFAULT_ALERT_STATE_PATH,
    webhook_url: str = "",
    cooldown_seconds: int = 3600,
    now: datetime | None = None,
    sender: Callable[[str, dict[str, Any]], None] = _default_sender,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check fleet health and dispatch deduplicated status-only Feishu alerts on failures/recoveries."""
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    store = config_or_store if isinstance(config_or_store, PgConsoleStore) else PgConsoleStore(config_or_store)
    pol = get_effective_policy(store, user_id="", device_id="")
    feats = pol.get("features") or {}
    enabled = bool(feats.get("feishu_alerts_enabled", bool(webhook_url)))
    src_env = os.environ if env is None else env
    target_url = str(webhook_url or feats.get("feishu_alert_webhook_url") or src_env.get("EVOLVMEM_FEISHU_ALERT_WEBHOOK_URL") or "").strip()

    state: dict[str, Any] = {"devices": {}}
    if Path(state_path).is_file():
        try:
            loaded = json.loads(Path(state_path).read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("devices"), dict):
                state = loaded
        except (OSError, ValueError):
            pass

    if not enabled or not target_url:
        return {"ok": True, "enabled": False, "sent": 0, "skipped_reason": "disabled_or_no_webhook"}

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
        prev_health = str(prev.get("last_health") or "")
        last_alert_ts = float(prev.get("last_alert_ts") or 0.0)
        now_ts = now_dt.timestamp()

        if health == "offline_or_error" and (prev_health != "offline_or_error" or (now_ts - last_alert_ts) >= cooldown_seconds):
            errs = ", ".join(d.get("error_codes") or []) or "无明确错误码"
            msg = _build_feishu_message(
                f"🔴 EvolvMem 客户端异常告警：{d.get('user_id') or dev_id}",
                [
                    f"设备：{dev_id}",
                    f"版本：{d.get('version') or '未知'}（通道 {d.get('channel') or 'stable'}）",
                    f"最后心跳：{d.get('last_heartbeat_at') or '无'}",
                    f"Hooks 状态：{d.get('hooks_status') or 'unknown'} | 待传失败：{d.get('pending_failed_versions', 0)}",
                    f"错误码：{errs}",
                ],
            )
            sender(target_url, msg)
            prev.update(last_health=health, last_alert_ts=now_ts, alerted=True)
            sent_events.append({"device_id": dev_id, "kind": "offline_or_error"})
        elif health == "healthy" and bool(prev.get("alerted")):
            msg = _build_feishu_message(
                f"🟢 EvolvMem 客户端已恢复正常：{d.get('user_id') or dev_id}",
                [
                    f"设备：{dev_id}",
                    f"版本：{d.get('version') or '未知'}",
                    f"最后心跳：{d.get('last_heartbeat_at') or '刚刚'}",
                ],
            )
            sender(target_url, msg)
            prev.update(last_health=health, alerted=False, recovered_ts=now_ts)
            sent_events.append({"device_id": dev_id, "kind": "recovered"})
        else:
            prev["last_health"] = health
        dev_states[dev_id] = prev

    Path(state_path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(state_path).with_name(f".{Path(state_path).name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)
    return {"ok": True, "enabled": True, "sent": len(sent_events), "events": sent_events}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="EvolvMem client fleet watchdog alerting")
    ap.add_argument("--control-config", default=os.environ.get("EVOLVMEM_CONSOLE_PG_CONFIG") or "/home/jiangli/.config/evolvmem-pg/control.json")
    ap.add_argument("--state-path", type=Path, default=DEFAULT_ALERT_STATE_PATH)
    args = ap.parse_args(argv)
    store = PgConsoleStore(PgControlConfig.from_file(args.control_config))
    res = evaluate_fleet_alerts(store, state_path=args.state_path)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
