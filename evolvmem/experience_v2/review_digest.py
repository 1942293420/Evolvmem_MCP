"""Daily Feishu DM digest for proposals waiting in the review inbox."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
import os
from typing import Any, Sequence

from evolvmem.client_fleet import get_effective_policy
from evolvmem.experience_v2.control.pg_console_store import PgConsoleStore, PgControlConfig
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn
from evolvmem.experience_v2.pipeline.live_worker import resolve_owner_id
from evolvmem.experience_v2.pipeline.multi_owner import discover_enabled_owners
from evolvmem.feishu_dm import (
    DEFAULT_FEISHU_AUTH_PATH,
    _load_feishu_app_credentials,
    _send_feishu_dm,
)

HOLD_LABELS: dict[str, str] = {
    "low_confidence": "置信不足",
    "protected": "重要/置顶",
    "needs_check": "需复核",
    "invalid_judgment": "判定异常",
}


def collect(conn, owner_id: str) -> dict[str, Any]:
    """Read-only summary of proposals currently in state='review' for owner_id."""
    total, new_24h = conn.execute(
        """
        SELECT COUNT(*)::int,
               COUNT(*) FILTER (WHERE created_at > now() - interval '24 hours')::int
          FROM experience_proposals
         WHERE state = 'review' AND owner_id = %s
        """,
        (owner_id,),
    ).fetchone()

    cat_rows = conn.execute(
        """
        SELECT coalesce(category, ''), COUNT(*)::int
          FROM experience_proposals
         WHERE state = 'review' AND owner_id = %s
         GROUP BY 1
         ORDER BY 2 DESC, 1 ASC
        """,
        (owner_id,),
    ).fetchall()
    by_category = {str(cat): int(cnt) for cat, cnt in cat_rows}

    item_rows = conn.execute(
        """
        WITH latest_l3 AS (
            SELECT DISTINCT ON (proposal_uid)
                   proposal_uid,
                   confidence,
                   meta_json->>'held_for_auto_review' AS hold_reason
              FROM proposal_decisions
             WHERE layer = 'L3'
             ORDER BY proposal_uid, created_at DESC, decision_id DESC
        )
        SELECT p.uid,
               coalesce(p.category, ''),
               left(coalesce(p.problem, ''), 60),
               l3.confidence,
               l3.hold_reason
          FROM experience_proposals p
          LEFT JOIN latest_l3 l3 ON l3.proposal_uid = p.uid
         WHERE p.state = 'review' AND p.owner_id = %s
         ORDER BY p.created_at DESC, p.uid DESC
         LIMIT 10
        """,
        (owner_id,),
    ).fetchall()

    items: list[dict[str, Any]] = []
    for uid, category, problem, conf, hold_reason in item_rows:
        items.append({
            "uid": str(uid),
            "category": str(category or ""),
            "problem": str(problem or "").replace("\r", " ").replace("\n", " ").strip(),
            "confidence": float(conf) if conf is not None else None,
            "hold_reason": str(hold_reason).strip() if hold_reason else None,
        })

    return {
        "total": int(total or 0),
        "new_24h": int(new_24h or 0),
        "by_category": by_category,
        "items": items,
    }


def build_text(data: dict[str, Any], *, link: str | None, today: str) -> str:
    """Render a compact daily Feishu text digest from collected review data."""
    total = int(data.get("total") or 0)
    new_24h = int(data.get("new_24h") or 0)
    by_cat = data.get("by_category") or {}
    items = list(data.get("items") or [])[:10]

    cat_parts = [f"{cat or '未分类'} {cnt}" for cat, cnt in by_cat.items() if cnt]
    summary_line = f"待审 {total} 条（近 24 小时新增 {new_24h} 条）"
    if cat_parts:
        summary_line += "｜" + "、".join(cat_parts)

    lines = [
        f"📋 EvolvMem 待审经验日报（{today}）",
        summary_line,
    ]
    for idx, item in enumerate(items, start=1):
        cat = item.get("category") or "未分类"
        conf = item.get("confidence")
        conf_str = f"置信 {float(conf):.2f}" if conf is not None else "置信 --"
        hold_key = str(item.get("hold_reason") or "").strip()
        hold_label = HOLD_LABELS.get(hold_key, "待审")
        problem = str(item.get("problem") or "").replace("\r", " ").replace("\n", " ").strip()
        lines.append(f"{idx}. [{cat}｜{conf_str}｜{hold_label}] {problem}")

    if total > len(items) and items:
        lines.append(f"…另有 {total - len(items)} 条")

    target_link = (link or "").strip() or "控制台 → 审阅箱"
    lines.append(f"一键处理：{target_link}（可全选后批量通过/拒绝）")
    return "\n".join(lines)


def _resolve_dm_target() -> tuple[str, str, str]:
    auth_path = (os.environ.get("EVOLVMEM_FEISHU_AUTH_CONFIG") or DEFAULT_FEISHU_AUTH_PATH).strip()
    app_id, app_secret, owner_open_id = _load_feishu_app_credentials(auth_path)

    open_id = ""
    ctrl_cfg_path = (
        os.environ.get("EVOLVMEM_CONSOLE_PG_CONFIG") or "/home/jiangli/.config/evolvmem-pg/control.json"
    ).strip()
    if ctrl_cfg_path:
        try:
            store = PgConsoleStore(PgControlConfig.from_file(ctrl_cfg_path))
            feats = (get_effective_policy(store, user_id="", device_id="").get("features") or {})
            open_id = str(feats.get("feishu_alert_open_id") or "").strip()
        except Exception:
            open_id = ""
    if not open_id:
        open_id = str(os.environ.get("EVOLVMEM_FEISHU_ALERT_OPEN_ID") or "").strip()
    if not open_id:
        open_id = owner_open_id
    return open_id, app_id, app_secret


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Send daily Feishu DM summary for EvolvMem review inbox.")
    ap.add_argument("--dry-run", action="store_true", help="Print the digest text without sending")
    ap.add_argument("--force", action="store_true", help="Send even when total == 0")
    ap.add_argument("--owner-id", default=None, help="Optional single owner_id; defaults to all enabled owners")
    args = ap.parse_args(list(argv) if argv is not None else None)

    settings = load_pg_experience_settings()
    with open_experience_conn(settings, role="coordinator") as conn:
        targets = discover_enabled_owners(
            conn,
            explicit_owner_id=args.owner_id,
            fallback_owner_resolver=resolve_owner_id,
        )
        collected = [(target, collect(conn, target.owner_id)) for target in targets]

    origin = (os.environ.get("EVOLVMEM_COMPANY_SSO_PUBLIC_ORIGIN") or "").strip().rstrip("/")
    link = f"{origin}/#review-inbox" if origin else None
    today = datetime.now().strftime("%Y-%m-%d")
    primary_owner = (os.environ.get("EVOLVMEM_CONSOLE_OWNER_ID") or "").strip()

    if len(collected) == 1:
        target, data = collected[0]
        owner = target.owner_id
        if data["total"] == 0 and not args.force:
            print(json.dumps({"sent": False, "reason": "empty", "owner_id": owner, "total": 0}, ensure_ascii=False))
            return 0
        text = build_text(data, link=link, today=today)
        if args.dry_run:
            print(text)
            return 0
        default_open_id, app_id, app_secret = _resolve_dm_target()
        allow_fallback = (not primary_owner and not args.owner_id) or (primary_owner and owner == primary_owner)
        recipient_open_id = (target.open_id or "").strip() or (default_open_id if allow_fallback else "")
        if not recipient_open_id or not app_id or not app_secret:
            raise RuntimeError("missing_feishu_dm_target_or_credentials")
        _send_feishu_dm(recipient_open_id, text, app_id=app_id, app_secret=app_secret)
        print(json.dumps({
            "ok": True,
            "sent": True,
            "owner_id": owner,
            "total": data["total"],
            "new_24h": data["new_24h"],
        }, ensure_ascii=False))
        return 0

    if args.dry_run:
        printed = False
        for target, data in collected:
            if data["total"] == 0 and not args.force:
                continue
            printed = True
            print(f"[{target.owner_id}]")
            print(build_text(data, link=link, today=today))
        if not printed:
            print(json.dumps({"sent": False, "reason": "empty", "owners_total": len(collected)}, ensure_ascii=False))
        return 0

    to_send = [(target, data) for target, data in collected if data["total"] > 0 or args.force]
    results: list[dict[str, Any]] = []
    if not to_send:
        for target, data in collected:
            results.append({"owner_id": target.owner_id, "sent": False, "reason": "empty", "total": 0})
        print(json.dumps({
            "ok": True,
            "mode": "multi_owner",
            "owners_total": len(collected),
            "sent_count": 0,
            "results": results,
        }, ensure_ascii=False))
        return 0

    default_open_id, app_id, app_secret = _resolve_dm_target()
    if not app_id or not app_secret:
        raise RuntimeError("missing_feishu_dm_target_or_credentials")

    sent_count = 0
    for target, data in collected:
        owner = target.owner_id
        if data["total"] == 0 and not args.force:
            results.append({"owner_id": owner, "sent": False, "reason": "empty", "total": 0})
            continue
        allow_fallback = bool(primary_owner and owner == primary_owner)
        recipient_open_id = (target.open_id or "").strip() or (default_open_id if allow_fallback else "")
        if not recipient_open_id:
            results.append({"owner_id": owner, "sent": False, "reason": "missing_open_id", "total": data["total"]})
            continue
        text = build_text(data, link=link, today=today)
        try:
            _send_feishu_dm(recipient_open_id, text, app_id=app_id, app_secret=app_secret)
            sent_count += 1
            results.append({
                "owner_id": owner,
                "sent": True,
                "total": data["total"],
                "new_24h": data["new_24h"],
            })
        except Exception as exc:
            logging.exception("Review digest send failed for owner %s", owner)
            results.append({
                "owner_id": owner,
                "sent": False,
                "reason": "send_failed",
                "error": f"{type(exc).__name__}: {exc}",
                "total": data["total"],
            })

    print(json.dumps({
        "ok": True,
        "mode": "multi_owner",
        "owners_total": len(collected),
        "sent_count": sent_count,
        "results": results,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
