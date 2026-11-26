"""Idempotent CLI to inspect and apply canonical project unification rules."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from evolvmem.history_pg.config import PgHistoryConfig, load_pg_history_config
from evolvmem.history_pg.project_attribution import (
    DEFAULT_GENERIC_NAMES,
    DEFAULT_GENERIC_PATHS,
    assign_blocks,
    bind_repo,
    bind_workspace,
    ensure_generic_workspaces,
    load_attribution_state,
    merge_project,
    rename_project,
    set_project_fingerprints,
)
from evolvmem.history_pg.project_views import UnifiedProjectHistoryReader

DEFAULT_PLAN = {
    "target_project": "automation_control",
    "display_name": "集成平台（automation_control）",
    "workspaces": [
        {
            "workspace_key": "workspace-f1df875a427f6f7f26de54775175014d",
            "workspace_path": "C:\\Users\\ASUS\\Documents\\ChatGPT\\集成平台任务",
        }
    ],
    "aliases": [
        "集成平台任务",
        "windows_executor",
        "automation-kimi-20260907",
        "集成平台",
    ],
    "children": [
        "shipment-query",
        "shipments_management",
        "pickup-code-query",
        "ziniao-store-monitor",
        "feishu-permission-approval",
    ],
    "fingerprints": [
        "automation_control",
        "automation-control-maintenance",
        "/srv/automation-control",
        "192.168.1.135:8444",
        "8444/task-definitions",
        "8444/business-center",
        "windows_executor",
        "windows_执行器",
        "集成平台",
        "集成化平台",
        "集成项目",
    ],
    "claim_blocks": [
        "incremental-8aa3931e60b13bad81ee61f00f1920bf",
        "incremental-33f8336e459c940c928bc33fe2ff496b",
        "incremental-bb8c6cd55d013765306c155dbbcd6b82",
    ],
    "repo_bindings": [
        {
            "root_commit": "435603939c8a47187fef5b3320a29d78505db901",
            "remote_hint": "http://automation-project-gateway:8081/automation-control.git | git@github.com:1942293420/Auto_control.git",
        },
        {
            "root_commit": "a238d8c5c24a8b0fceff8f4be73c9ee51b570d20",
            "remote_hint": "http://automation-project-gateway:8081/automation-control.git | git@github.com:1942293420/Auto_control.git",
        },
    ],
}


def run_unification(cfg: PgHistoryConfig, *, owner: str, apply: bool) -> dict[str, Any]:
    dbname = cfg.resolve_user_history_db(owner)
    plan_summary: dict[str, Any] = {
        "ok": True,
        "mode": "apply" if apply else "dry_run",
        "owner": owner,
        "dbname": dbname,
        "target_project": DEFAULT_PLAN["target_project"],
        "display_name": DEFAULT_PLAN["display_name"],
        "planned": {
            "generic_names": sorted(DEFAULT_GENERIC_NAMES - {""}),
            "generic_paths": list(DEFAULT_GENERIC_PATHS),
            "workspaces": DEFAULT_PLAN["workspaces"],
            "aliases": DEFAULT_PLAN["aliases"],
            "children": DEFAULT_PLAN["children"],
            "fingerprints": DEFAULT_PLAN["fingerprints"],
            "claim_blocks": DEFAULT_PLAN["claim_blocks"],
            "repo_bindings": DEFAULT_PLAN["repo_bindings"],
        },
    }
    if not apply:
        with cfg.connect(dbname, role_kind="reader") as conn:
            state = load_attribution_state(conn)
        plan_summary["existing_rules"] = {
            "workspace_bindings": list(state["workspace_bindings"].keys()),
            "merges": list(state["merges"].keys()),
            "project_meta": list(state["project_meta"].keys()),
        }
        return plan_summary

    with cfg.connect(dbname, role_kind="writer") as conn:
        ensure_generic_workspaces(conn)
        rename_project(
            conn,
            project=DEFAULT_PLAN["target_project"],
            display_name=DEFAULT_PLAN["display_name"],
        )
        for ws in DEFAULT_PLAN["workspaces"]:
            bind_workspace(
                conn,
                workspace_key_str=ws["workspace_key"],
                target_project=DEFAULT_PLAN["target_project"],
                workspace_path=ws["workspace_path"],
                source="cli_phase1",
            )
        for alias in DEFAULT_PLAN["aliases"]:
            merge_project(
                conn,
                source_project=alias,
                target_project=DEFAULT_PLAN["target_project"],
                relation="alias",
            )
        for child in DEFAULT_PLAN["children"]:
            merge_project(
                conn,
                source_project=child,
                target_project=DEFAULT_PLAN["target_project"],
                relation="child",
            )
        for rb in DEFAULT_PLAN["repo_bindings"]:
            bind_repo(
                conn,
                root_commit=rb["root_commit"],
                target_project=DEFAULT_PLAN["target_project"],
                remote_hint=rb.get("remote_hint") or "",
            )
        set_project_fingerprints(
            conn,
            project=DEFAULT_PLAN["target_project"],
            keywords=DEFAULT_PLAN["fingerprints"],
        )
        claim_ids = list(DEFAULT_PLAN["claim_blocks"])
        if claim_ids:
            existing = [
                str(r[0]) for r in conn.execute(
                    "SELECT block_id FROM em_history.blocks WHERE block_id = ANY(%s)",
                    (claim_ids,),
                ).fetchall()
            ]
            if existing:
                assign_blocks(
                    conn,
                    block_ids=existing,
                    target_project=DEFAULT_PLAN["target_project"],
                    reason="phase2_archive_c5_claim",
                )
        conn.commit()

    with UnifiedProjectHistoryReader(cfg, dbname=dbname, user_id=owner, include_children=False) as r:
        ov_direct = r.project_overview(DEFAULT_PLAN["target_project"])
    with UnifiedProjectHistoryReader(cfg, dbname=dbname, user_id=owner, include_children=True) as r:
        ov_with_children = r.project_overview(DEFAULT_PLAN["target_project"])

    plan_summary["applied_result"] = {
        "direct": {
            "block_count": len(ov_direct.get("blocks") or []),
            "memory_count": (ov_direct.get("project") or {}).get("memory_count"),
            "origin_folders": (ov_direct.get("project") or {}).get("origin_folders"),
            "first_at": (ov_direct.get("project") or {}).get("first_at"),
            "last_at": (ov_direct.get("project") or {}).get("last_at"),
        },
        "with_children": {
            "block_count": len(ov_with_children.get("blocks") or []),
            "memory_count": (ov_with_children.get("project") or {}).get("memory_count"),
            "origin_folders": (ov_with_children.get("project") or {}).get("origin_folders"),
            "first_at": (ov_with_children.get("project") or {}).get("first_at"),
            "last_at": (ov_with_children.get("project") or {}).get("last_at"),
        },
    }
    return plan_summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", default=os.environ.get("EVOLVMEM_CONSOLE_OWNER_ID", "jiangli"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True)
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    cfg = load_pg_history_config()
    out = run_unification(cfg, owner=args.owner, apply=bool(args.apply))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
