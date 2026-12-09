"""Incremental 768d semantic embedding sync for PG history tables via resident embedding service."""
from __future__ import annotations

import argparse
import json
import time
from typing import Any

from evolvmem.experience_v2.embedding_client import EmbeddingClient
from evolvmem.history_pg.config import PgHistoryConfig, PgHistoryPool, load_pg_history_config


def _vec_lit(vec: list[float]) -> str:
    return "[" + ",".join(format(float(v), ".7g") for v in vec) + "]"


def _encode_text(client: EmbeddingClient, text: str, *, timeout_s: float = 1.8) -> list[float] | None:
    cleaned = " ".join(str(text or "").split()).strip()[:2000]
    if not cleaned:
        return None
    return client.encode_legacy_document(cleaned, deadline=time.monotonic() + timeout_s)


def sync_history_embeddings(
    cfg: PgHistoryConfig,
    user_id: str,
    *,
    projects_limit: int = 32,
    blocks_limit: int = 64,
    messages_limit: int = 128,
    pool: PgHistoryPool | None = None,
    embedding_client: EmbeddingClient | None = None,
    max_seconds: float = 25.0,
) -> dict[str, Any]:
    """Backfill NULL 768d embeddings for em_history.projects, blocks, and messages."""
    client = embedding_client or EmbeddingClient.from_environment()
    if client is None:
        return {"ok": False, "skipped": "embedding_unconfigured", "projects": 0, "blocks": 0, "messages": 0}

    pg_pool = pool or PgHistoryPool(cfg)
    dbname = cfg.resolve_user_history_db(user_id)
    deadline = time.monotonic() + max(2.0, float(max_seconds))
    counts = {"ok": True, "user_id": user_id, "projects": 0, "blocks": 0, "messages": 0, "errors": 0}

    with pg_pool.connection(dbname, role_kind="writer") as conn:
        if projects_limit > 0 and time.monotonic() < deadline:
            proj_rows = conn.execute(
                "SELECT project, COALESCE(display_name,''), COALESCE(summary,'') "
                "FROM em_history.projects WHERE embedding IS NULL ORDER BY last_at DESC NULLS LAST, project LIMIT %s",
                (int(projects_limit),),
            ).fetchall()
            updates = []
            for proj, dname, summary in proj_rows:
                if time.monotonic() >= deadline:
                    break
                try:
                    vec = _encode_text(client, f"{proj} {dname} {summary[:600]}")
                    if vec is not None:
                        updates.append((_vec_lit(vec), proj))
                except Exception:
                    counts["errors"] += 1
                    break
            if updates:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany("UPDATE em_history.projects SET embedding = %s::vector WHERE project = %s", updates)
                counts["projects"] = len(updates)

        if blocks_limit > 0 and time.monotonic() < deadline:
            blk_rows = conn.execute(
                "SELECT b.block_id, COALESCE(b.title,''), COALESCE(b.projects,''), "
                "COALESCE((SELECT string_agg(m.content, ' ') FROM ("
                "  SELECT content FROM em_history.messages m WHERE m.block_id = b.block_id ORDER BY ordinal LIMIT 3"
                ") m), '') "
                "FROM em_history.blocks b WHERE b.embedding IS NULL "
                "ORDER BY b.observed_last_at DESC NULLS LAST, b.block_id LIMIT %s",
                (int(blocks_limit),),
            ).fetchall()
            updates = []
            for bid, title, projs, excerpt in blk_rows:
                if time.monotonic() >= deadline:
                    break
                text = f"{title} {projs} {excerpt[:600]}".strip() or str(bid)
                try:
                    vec = _encode_text(client, text)
                    if vec is not None:
                        updates.append((_vec_lit(vec), bid))
                except Exception:
                    counts["errors"] += 1
                    break
            if updates:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany("UPDATE em_history.blocks SET embedding = %s::vector WHERE block_id = %s", updates)
                counts["blocks"] = len(updates)

        if messages_limit > 0 and time.monotonic() < deadline:
            msg_rows = conn.execute(
                "SELECT m.block_id, m.ordinal, m.content "
                "FROM em_history.messages m "
                "JOIN em_history.blocks b ON b.block_id = m.block_id "
                "WHERE m.embedding IS NULL AND length(btrim(m.content)) > 0 "
                "ORDER BY b.observed_last_at DESC NULLS LAST, "
                "CASE WHEN m.role = 'user' THEN 0 ELSE 1 END, m.block_id, m.ordinal LIMIT %s",
                (int(messages_limit),),
            ).fetchall()
            updates = []
            for bid, ordinal, content in msg_rows:
                if time.monotonic() >= deadline:
                    break
                try:
                    vec = _encode_text(client, str(content)[:1600])
                    if vec is not None:
                        updates.append((_vec_lit(vec), bid, ordinal))
                except Exception:
                    counts["errors"] += 1
                    break
            if updates:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(
                            "UPDATE em_history.messages SET embedding = %s::vector WHERE block_id = %s AND ordinal = %s",
                            updates,
                        )
                counts["messages"] = len(updates)

    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Backfill missing 768d embeddings for em_history tables.")
    ap.add_argument("--pg-config", default="")
    ap.add_argument("--user", "--user-id", dest="user", default="jiangli")
    ap.add_argument("--projects", type=int, default=64)
    ap.add_argument("--blocks", type=int, default=200)
    ap.add_argument("--messages", type=int, default=400)
    ap.add_argument("--max-seconds", type=float, default=60.0)
    args = ap.parse_args(argv)
    cfg = load_pg_history_config(args.pg_config or None)
    out = sync_history_embeddings(
        cfg,
        args.user,
        projects_limit=args.projects,
        blocks_limit=args.blocks,
        messages_limit=args.messages,
        max_seconds=args.max_seconds,
    )
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
