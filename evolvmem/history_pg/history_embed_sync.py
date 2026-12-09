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


def _encode_text(
    client: EmbeddingClient,
    text: str,
    *,
    deadline: float,
    timeout_s: float = 2.5,
) -> list[float] | None:
    cleaned = " ".join(str(text or "").split()).strip()[:2000]
    if not cleaned:
        return None
    for attempt in range(3):
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            return None
        try:
            return client.encode_legacy_document(cleaned, deadline=time.monotonic() + min(timeout_s, rem))
        except Exception as exc:
            low = str(exc).lower()
            if attempt < 2 and any(k in low for k in ("busy", "not_ready", "503", "timeout", "unavailable")):
                time.sleep(min(0.4 * (attempt + 1), max(0.05, deadline - time.monotonic() - 0.1)))
                continue
            raise
    return None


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
    """Backfill NULL 768d embeddings for em_history.projects, blocks, and messages.

    Computes all vectors outside DB write transactions so live MCP archive/block
    upserts never hit row-lock contention while the resident embedder runs.
    """
    client = embedding_client or EmbeddingClient.from_environment()
    if client is None:
        return {"ok": False, "skipped": "embedding_unconfigured", "projects": 0, "blocks": 0, "messages": 0}

    pg_pool = pool or PgHistoryPool(cfg)
    dbname = cfg.resolve_user_history_db(user_id)
    deadline = time.monotonic() + max(2.0, float(max_seconds))
    counts = {"ok": True, "user_id": user_id, "projects": 0, "blocks": 0, "messages": 0, "errors": 0}

    proj_rows: list[tuple[Any, ...]] = []
    blk_rows: list[tuple[Any, ...]] = []
    msg_rows: list[tuple[Any, ...]] = []
    with pg_pool.connection(dbname, role_kind="reader") as rconn:
        if projects_limit > 0:
            proj_rows = rconn.execute(
                "SELECT project, COALESCE(display_name,''), COALESCE(summary,'') "
                "FROM em_history.projects WHERE embedding IS NULL ORDER BY last_at DESC NULLS LAST, project LIMIT %s",
                (int(projects_limit),),
            ).fetchall()
        if blocks_limit > 0:
            blk_rows = rconn.execute(
                "SELECT b.block_id, COALESCE(b.title,''), COALESCE(b.projects,''), "
                "COALESCE((SELECT string_agg(m.content, ' ') FROM ("
                "  SELECT content FROM em_history.messages m WHERE m.block_id = b.block_id ORDER BY ordinal LIMIT 3"
                ") m), '') "
                "FROM em_history.blocks b WHERE b.embedding IS NULL "
                "ORDER BY b.observed_last_at DESC NULLS LAST, b.block_id LIMIT %s",
                (int(blocks_limit),),
            ).fetchall()
        if messages_limit > 0:
            msg_rows = rconn.execute(
                "SELECT m.block_id, m.ordinal, m.content "
                "FROM em_history.messages m "
                "JOIN em_history.blocks b ON b.block_id = m.block_id "
                "WHERE m.embedding IS NULL AND length(btrim(m.content)) > 0 "
                "ORDER BY b.observed_last_at DESC NULLS LAST, "
                "CASE WHEN m.role = 'user' THEN 0 ELSE 1 END, m.block_id, m.ordinal LIMIT %s",
                (int(messages_limit),),
            ).fetchall()

    proj_updates: list[tuple[str, str]] = []
    for proj, dname, summary in proj_rows:
        if time.monotonic() >= deadline:
            break
        try:
            vec = _encode_text(client, f"{proj} {dname} {summary[:600]}", deadline=deadline)
            if vec is not None:
                proj_updates.append((_vec_lit(vec), proj))
        except Exception:
            counts["errors"] += 1
            break

    blk_updates: list[tuple[str, str]] = []
    for bid, title, projs, excerpt in blk_rows:
        if time.monotonic() >= deadline:
            break
        text = f"{title} {projs} {excerpt[:600]}".strip() or str(bid)
        try:
            vec = _encode_text(client, text, deadline=deadline)
            if vec is not None:
                blk_updates.append((_vec_lit(vec), bid))
        except Exception:
            counts["errors"] += 1
            break

    msg_updates: list[tuple[str, str, int]] = []
    for bid, ordinal, content in msg_rows:
        if time.monotonic() >= deadline:
            break
        try:
            vec = _encode_text(client, str(content)[:1600], deadline=deadline)
            if vec is not None:
                msg_updates.append((_vec_lit(vec), bid, ordinal))
        except Exception:
            counts["errors"] += 1
            break

    if proj_updates or blk_updates or msg_updates:
        with pg_pool.connection(dbname, role_kind="writer") as wconn:
            if proj_updates:
                with wconn.transaction():
                    with wconn.cursor() as cur:
                        cur.executemany(
                            "UPDATE em_history.projects SET embedding = %s::vector WHERE project = %s AND embedding IS NULL",
                            proj_updates,
                        )
                counts["projects"] = len(proj_updates)
            if blk_updates:
                with wconn.transaction():
                    with wconn.cursor() as cur:
                        cur.executemany(
                            "UPDATE em_history.blocks SET embedding = %s::vector WHERE block_id = %s AND embedding IS NULL",
                            blk_updates,
                        )
                counts["blocks"] = len(blk_updates)
            if msg_updates:
                with wconn.transaction():
                    with wconn.cursor() as cur:
                        cur.executemany(
                            "UPDATE em_history.messages SET embedding = %s::vector WHERE block_id = %s AND ordinal = %s AND embedding IS NULL",
                            msg_updates,
                        )
                counts["messages"] = len(msg_updates)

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
