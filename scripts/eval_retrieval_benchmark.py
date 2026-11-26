"""Fixed benchmark evaluator measuring Recall@1, Recall@3, Recall@5, MRR, and Ozon subset."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from evolvmem.experience_v2.embedding_client import EmbeddingClient
from evolvmem.experience_v2.hybrid_search import hybrid_search
from evolvmem.experience_v2.pg_experience_store import load_pg_experience_settings, open_experience_conn


def evaluate(
    conn,
    cases: list[dict],
    *,
    owner_id: str,
    embedding_client: EmbeddingClient | None,
    limit: int = 5,
    min_similarity: float = 0.72,
) -> dict:
    r1 = r3 = r5 = oz_total = oz_r3 = oz_r5 = 0
    mrr = 0.0
    misses: list[dict] = []
    contract = embedding_client.retrieval_contract_id if embedding_client else None

    for case in cases:
        q = case["query"]
        target = case["expected_id"]
        vec = embedding_client.encode_query(q, deadline=time.monotonic() + 2.0) if embedding_client else None
        out = hybrid_search(
            conn,
            owner_ids=[owner_id],
            query=q,
            query_vector=vec,
            contract_id=contract,
            limit=limit,
            min_similarity=min_similarity,
        )
        got = [item["id"] for item in out["items"]]
        rank = got.index(target) + 1 if target in got else None
        if rank == 1:
            r1 += 1
        if rank is not None and rank <= 3:
            r3 += 1
        if rank is not None and rank <= 5:
            r5 += 1
        if rank is not None:
            mrr += 1.0 / rank
        else:
            misses.append({"case_id": case["id"], "expected_id": target, "got": got[:5], "query": q})
        if case.get("is_ozon"):
            oz_total += 1
            if rank is not None and rank <= 3:
                oz_r3 += 1
            if rank is not None and rank <= 5:
                oz_r5 += 1

    total = max(1, len(cases))
    return {
        "total": len(cases),
        "recall_at_1": round(r1 / total, 4),
        "recall_at_3": round(r3 / total, 4),
        "recall_at_5": round(r5 / total, 4),
        "mrr": round(mrr / total, 4),
        "ozon_total": oz_total,
        "ozon_recall_at_3": round(oz_r3 / max(1, oz_total), 4),
        "ozon_recall_at_5": round(oz_r5 / max(1, oz_total), 4),
        "hits": {"r1": r1, "r3": r3, "r5": r5, "oz_r3": oz_r3, "oz_r5": oz_r5},
        "misses": misses,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate fixed hybrid retrieval paraphrase benchmark.")
    ap.add_argument("--fixture", default="tests/experience_v2/fixtures/retrieval_eval_set.json")
    ap.add_argument("--owner", default="jiangli")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--min-similarity", type=float, default=0.72)
    args = ap.parse_args(argv)

    cases = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    settings = load_pg_experience_settings()
    emb = EmbeddingClient.from_environment()
    with open_experience_conn(settings, role="reader") as conn:
        report = evaluate(conn, cases, owner_id=args.owner, embedding_client=emb,
                          limit=args.limit, min_similarity=args.min_similarity)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
