"""Self-service employee registration requests and one-click admin onboarding."""
from __future__ import annotations

import logging
import os
import threading
from typing import Any

from evolvmem.client_alerts import (
    DEFAULT_FEISHU_AUTH_PATH,
    _load_feishu_app_credentials,
    _send_feishu_dm,
)
from evolvmem.web_v2.api_team_access import (
    ensure_user_history_db,
    issue_mcp_token,
    load_feishu_directory,
    observe_feishu_directory_member,
    resolve_principal_ids,
    resolve_team_paths,
    suggest_account_id,
    validate_colleague_user_id,
    validate_open_id,
)
from evolvmem.web_v2.common import V2ApiError

_LOG = logging.getLogger("evolvmem.registration_requests")


def _clean_note(raw: Any, *, field_error: str = "invalid_reason", max_len: int = 300) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > max_len or any((ord(c) < 32 and c != "\n") or ord(c) == 127 for c in text):
        raise V2ApiError(field_error, 400, f"内容长度不能超过 {max_len} 字，且不能包含控制字符")
    return text


def _directory_member_profile(open_id: str, fallback_name: str, *, env: dict[str, Any] | None = None) -> dict[str, str]:
    fs_dir = load_feishu_directory(env=env)
    hit = None
    if fs_dir.get("available"):
        hit = next((m for m in (fs_dir.get("members") or []) if m.get("open_id") == open_id), None)
    clean_fallback = str(fallback_name or "").strip()[:100] or "飞书用户"
    if hit is None:
        return {
            "name": clean_fallback,
            "en_name": "",
            "employee_id": "",
            "department": "",
        }
    return {
        "name": str(hit.get("name") or clean_fallback).strip()[:100] or clean_fallback,
        "en_name": str(hit.get("en_name") or "").strip(),
        "employee_id": str(hit.get("employee_id") or "").strip(),
        "department": str(hit.get("department_label") or "").strip()[:128],
    }


def _taken_user_ids(console: Any, existing_users: list[dict[str, Any]] | None = None) -> set[str]:
    users = existing_users
    if users is None:
        users = console._pg_store.list_users(console._expected_owner_id)
    return {
        str(u.get("id") or "").strip().lower()
        for u in (users or [])
        if isinstance(u, dict) and u.get("id")
    }


def _sanitize_for_applicant(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "status": str(row.get("status") or "pending"),
        "display_name": str(row.get("display_name") or ""),
        "requested_user_id": str(row.get("requested_user_id") or ""),
        "reason": str(row.get("reason") or ""),
        "department": str(row.get("department") or ""),
        "approved_user_id": str(row.get("approved_user_id") or ""),
        "review_note": str(row.get("review_note") or ""),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "reviewed_at": str(row.get("reviewed_at") or ""),
    }


def _notify_feishu_dm_async(
    target_open_id: str,
    text: str,
    *,
    env: dict[str, Any] | None = None,
    to_owner: bool = False,
) -> None:
    src_env = os.environ if env is None else env
    if str(src_env.get("EVOLVMEM_DISABLE_REG_NOTIFY") or "").strip() == "1":
        return
    auth_path = str(
        src_env.get("EVOLVMEM_FEISHU_AUTH_PATH")
        or (os.path.join(str(src_env.get("EVOLVMEM_DATA_DIR") or ""), "web_auth.json") if src_env.get("EVOLVMEM_DATA_DIR") else "")
        or DEFAULT_FEISHU_AUTH_PATH
    ).strip()
    app_id, app_secret, owner_open_id = _load_feishu_app_credentials(auth_path)
    recipient = owner_open_id if to_owner else str(target_open_id or "").strip()
    if not (app_id and app_secret and recipient):
        return

    def _worker() -> None:
        try:
            _send_feishu_dm(recipient, text, app_id=app_id, app_secret=app_secret)
        except Exception as exc:
            _LOG.warning("Feishu registration DM notification failed: %s", exc)

    threading.Thread(target=_worker, daemon=True, name="evolvmem-reg-notify").start()


def read_applicant_registration_state(
    console: Any,
    open_id: str,
    display_name: str,
    *,
    env: dict[str, Any] | None = None,
) -> dict[str, Any]:
    oid = validate_open_id(open_id)
    store = getattr(console, "_pg_store", None)
    if store is None or not hasattr(store, "get_registration_request"):
        return {"eligible": False, "suggested_user_id": "", "department": "", "request": None}

    req = store.get_registration_request(console._expected_owner_id, oid)
    taken = _taken_user_ids(console)
    profile = _directory_member_profile(oid, display_name, env=env)
    suggested = suggest_account_id(
        profile["name"],
        profile["en_name"],
        profile["employee_id"],
        taken,
    )
    return {
        "eligible": True,
        "suggested_user_id": suggested,
        "department": profile["department"],
        "request": _sanitize_for_applicant(req),
    }


def submit_applicant_registration_request(
    console: Any,
    open_id: str,
    display_name: str,
    body: dict[str, Any],
    *,
    env: dict[str, Any] | None = None,
    notify: bool = True,
) -> dict[str, Any]:
    oid = validate_open_id(open_id)
    if not oid:
        raise V2ApiError("invalid_open_id", 400)
    store = getattr(console, "_pg_store", None)
    if store is None or not hasattr(store, "submit_registration_request"):
        raise V2ApiError("registration_unavailable", 503)

    profile = _directory_member_profile(oid, display_name, env=env)
    taken = _taken_user_ids(console)
    suggested = suggest_account_id(
        profile["name"],
        profile["en_name"],
        profile["employee_id"],
        taken,
    )
    raw_uid = str(body.get("requested_user_id") or body.get("user_id") or "").strip().lower()
    if raw_uid:
        req_uid = validate_colleague_user_id(raw_uid)
        if req_uid in taken:
            raise V2ApiError("user_id_already_exists", 409, f"账号 ID {req_uid} 已被占用，请更换一个")
    else:
        req_uid = suggested
    reason = _clean_note(body.get("reason") or "", field_error="invalid_reason", max_len=300)

    row = store.submit_registration_request(
        console._expected_owner_id,
        oid,
        profile["name"],
        requested_user_id=req_uid,
        reason=reason,
        department=profile["department"],
    )
    if notify:
        paths = resolve_team_paths(env)
        dept_part = f"（{profile['department']}）" if profile["department"] else ""
        reason_part = f"\n申请说明：{reason}" if reason else ""
        msg = (
            f"[EvolvMem 新成员注册申请]\n"
            f"申请人：{profile['name']}{dept_part}\n"
            f"期望账号 ID：{req_uid}{reason_part}\n"
            f"请前往「权限与底座 → 成员与跨库授权」一键审批：\n"
            f"{paths['web_url']}/#control"
        )
        _notify_feishu_dm_async("", msg, env=env, to_owner=True)

    return {
        "ok": True,
        "registration": {
            "eligible": True,
            "suggested_user_id": suggested,
            "department": profile["department"],
            "request": _sanitize_for_applicant(row),
        },
    }


def list_admin_registration_requests(
    console: Any,
    *,
    env: dict[str, Any] | None = None,
    existing_users: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    store = getattr(console, "_pg_store", None)
    if store is None or not hasattr(store, "list_registration_requests"):
        return {"pending_count": 0, "items": []}
    rows = store.list_registration_requests(console._expected_owner_id)
    taken = _taken_user_ids(console, existing_users=existing_users)
    items: list[dict[str, Any]] = []
    for r in rows:
        req_uid = str(r.get("requested_user_id") or "").strip().lower()
        conflict = bool(req_uid and req_uid in taken)
        if req_uid and not conflict:
            sug = req_uid
        else:
            profile = _directory_member_profile(r["open_id"], r["display_name"], env=env)
            sug = suggest_account_id(profile["name"], profile["en_name"], profile["employee_id"], taken)
        items.append({
            **r,
            "suggested_user_id": sug,
            "id_conflict": conflict,
        })
    pending_count = sum(1 for item in items if item.get("status") == "pending")
    return {"pending_count": pending_count, "items": items}


def approve_registration_request(
    console: Any,
    session: Any,
    actor: dict[str, Any],
    owner_id: str,
    body: dict[str, Any],
    *,
    env: dict[str, Any] | None = None,
    notify: bool = True,
) -> dict[str, Any]:
    if not actor.get("is_admin"):
        raise V2ApiError("admin_required", 403)
    store = getattr(console, "_pg_store", None)
    if store is None or not hasattr(store, "get_registration_request"):
        raise V2ApiError("registration_unavailable", 503)

    open_id = validate_open_id(body.get("open_id"))
    if not open_id:
        raise V2ApiError("invalid_open_id", 400)
    req = store.get_registration_request(console._expected_owner_id, open_id)
    if req is None:
        raise V2ApiError("registration_request_not_found", 404)
    if req.get("status") != "pending":
        raise V2ApiError("registration_request_already_resolved", 409)

    st_u, _, u_res = console.dispatch("GET", "/users", {}, session)
    if st_u != 200 or not isinstance(u_res, dict):
        raise V2ApiError("control_users_unavailable", 500)
    existing_users = [u for u in (u_res.get("users") or []) if isinstance(u, dict)]
    taken = _taken_user_ids(console, existing_users=existing_users)

    if any(str(u.get("open_id") or "") == open_id for u in existing_users):
        raise V2ApiError("open_id_already_bound", 409, "该飞书身份已绑定 EvolvMem 账号")

    profile = _directory_member_profile(open_id, req.get("display_name") or "", env=env)
    display_name = str(body.get("display_name") or req.get("display_name") or profile["name"]).strip()[:64]
    raw_uid = str(body.get("user_id") or body.get("id") or req.get("requested_user_id") or "").strip().lower()
    if raw_uid:
        uid = validate_colleague_user_id(raw_uid)
    else:
        uid = suggest_account_id(display_name, profile["en_name"], profile["employee_id"], taken)
    if uid in taken:
        raise V2ApiError("user_id_already_exists", 409, f"账号 ID {uid} 已存在，请修改后重试")

    observe_feishu_directory_member(console, open_id, display_name)
    st_c, _, c_res = console.dispatch(
        "POST",
        "/users",
        {"id": uid, "display_name": display_name, "enabled": True, "open_id": open_id},
        session,
    )
    if st_c not in (200, 201) or not isinstance(c_res, dict) or not c_res.get("ok"):
        err = (c_res or {}).get("error") if isinstance(c_res, dict) else "create_user_failed"
        raise V2ApiError(str(err or "create_user_failed"), int(st_c) if st_c >= 400 else 400)
    user_obj = c_res.get("user") or {"id": uid, "display_name": display_name, "enabled": True, "open_id": open_id}

    db_res = ensure_user_history_db(uid, env=env)

    tok_res = None
    if bool(body.get("issue_mcp_token")):
        device_id = str(body.get("device_id") or "").strip()
        label = str(body.get("device_label") or body.get("label") or "").strip()
        tok_res = issue_mcp_token(uid, device_id=device_id, label=label, replace_device=True, env=env)

    grant_admin_read = body.get("grant_admin_read", True)
    grant_exp = bool(body.get("grant_experience_read"))
    grant_hist = bool(body.get("grant_history_read"))
    grant_obj: dict[str, Any] | None = None
    admin_grant_obj: dict[str, Any] | None = None
    if uid != owner_id and (grant_admin_read or grant_exp or grant_hist):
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
            if st_sg == 200 and isinstance(sg_res, dict) and sg_res.get("ok"):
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
            if st_ag == 200 and isinstance(ag_res, dict) and ag_res.get("ok"):
                admin_grant_obj = ag_res

    review_note = _clean_note(body.get("review_note") or "", field_error="invalid_review_note", max_len=300)
    resolved = store.resolve_registration_request(
        console._expected_owner_id,
        str(actor.get("id") or owner_id),
        open_id,
        decision="approved",
        approved_user_id=uid,
        review_note=review_note,
    )

    paths = resolve_team_paths(env)
    pids = resolve_principal_ids(console=console, existing_users=[user_obj])
    if uid in pids and isinstance(user_obj, dict):
        user_obj = {**user_obj, "principal_id": pids[uid]}

    if notify:
        msg = (
            f"你的 EvolvMem 注册申请已通过！\n"
            f"账号 ID：{uid}\n"
            f"已为你创建独立历史库，现在可以直接打开或刷新进入：\n"
            f"{paths['web_url']}/"
        )
        _notify_feishu_dm_async(open_id, msg, env=env, to_owner=False)

    return {
        "ok": True,
        "request": resolved,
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


def reject_registration_request(
    console: Any,
    actor: dict[str, Any],
    body: dict[str, Any],
) -> dict[str, Any]:
    if not actor.get("is_admin"):
        raise V2ApiError("admin_required", 403)
    store = getattr(console, "_pg_store", None)
    if store is None or not hasattr(store, "resolve_registration_request"):
        raise V2ApiError("registration_unavailable", 503)
    open_id = validate_open_id(body.get("open_id"))
    if not open_id:
        raise V2ApiError("invalid_open_id", 400)
    review_note = _clean_note(body.get("review_note") or "", field_error="invalid_review_note", max_len=300)
    resolved = store.resolve_registration_request(
        console._expected_owner_id,
        str(actor.get("id") or ""),
        open_id,
        decision="rejected",
        approved_user_id="",
        review_note=review_note,
    )
    return {"ok": True, "request": resolved}
