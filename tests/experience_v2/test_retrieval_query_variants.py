from tests.experience_v2.test_hybrid_search import db, seed, vec
from evolvmem.experience_v2.hybrid_search import hybrid_search
from evolvmem.experience_v2.query_expansion import generate_query_variants, upsert_note_query_variants


class _FixedEmbedder:
    retrieval_contract_id = "test1024"

    def __init__(self, mapping):
        self.mapping = mapping

    def encode_query(self, text, *, deadline=None):
        for k, v in self.mapping.items():
            if k in text:
                return v
        return vec(0.1)


def test_query_variant_paraphrase_recall_and_staleness(db):
    seed(
        db,
        "ozon-1",
        problem="Ozon推广账单接口返回KZT坚戈需要按固定系数折算且CPC与CPO混杂",
        solution="按CPC过滤掉CPO活动后再除以70换算人民币",
        similarity=0.1,
    )
    paraphrase = "俄罗斯电商广告账单外币折算怎么处理"

    # Without query variants, orthogonal paraphrase misses both keyword and vector lanes.
    before = hybrid_search(db, owner_ids=["alice"], query=paraphrase, query_vector=vec(1.0), contract_id="test1024", limit=3)
    assert before["items"] == []

    emb = _FixedEmbedder({"外币": vec(0.96), "俄罗斯电商": vec(0.95)})
    inserted = upsert_note_query_variants(
        db,
        owner_id="alice",
        note_id="ozon-1",
        category="业务经验",
        problem="Ozon推广账单接口返回KZT坚戈需要按固定系数折算且CPC与CPO混杂",
        solution="按CPC过滤掉CPO活动后再除以70换算人民币",
        reusable_experience="核实真实来源后采用",
        embedding_client=emb,
        llm_fn=lambda _: '["俄罗斯电商广告账单外币折算", "外币推广费汇率怎么算", "海外平台广告支出拆分"]',
    )
    assert inserted == 3
    # Second call with identical content skips work cleanly.
    assert upsert_note_query_variants(
        db,
        owner_id="alice",
        note_id="ozon-1",
        category="业务经验",
        problem="Ozon推广账单接口返回KZT坚戈需要按固定系数折算且CPC与CPO混杂",
        solution="按CPC过滤掉CPO活动后再除以70换算人民币",
        reusable_experience="核实真实来源后采用",
        embedding_client=emb,
    ) == 0

    after = hybrid_search(db, owner_ids=["alice"], query=paraphrase, query_vector=vec(1.0), contract_id="test1024", limit=3)
    assert [r["id"] for r in after["items"]] == ["ozon-1"]
    assert set(after["items"][0]["match_types"]) == {"keyword", "vector"}
    assert after["diagnostics"]["variant_vector_candidates"] == 1

    paged = hybrid_search(db, owner_ids=["alice"], query=paraphrase, query_vector=vec(1.0), contract_id="test1024", include_total=True, limit=3)
    assert paged["total"] == 1 and [r["id"] for r in paged["items"]] == ["ozon-1"]

    # Mutating note text invalidates variants via content_sha256 mismatch cleanly.
    db.execute("UPDATE experience_notes SET solution='改用新接口重算' WHERE id='ozon-1'")
    stale = hybrid_search(db, owner_ids=["alice"], query=paraphrase, query_vector=vec(1.0), contract_id="test1024", limit=3)
    assert stale["items"] == []


def test_deterministic_fallback_variants():
    variants = generate_query_variants("Ozon店铺关闭报错", "逐店ID关闭", "操作完毕后逐个关闭", scope={"platform": "Ozon"})
    assert 3 <= len(variants) <= 5


def test_query_expansion_uses_separate_llm_track_and_budget(db):
    from datetime import datetime, timedelta, timezone
    import pytest
    from evolvmem.experience_v2 import effect_metrics
    from evolvmem.experience_v2.llm_meter import BudgetConfig, BudgetDeferred, metered_llm

    cfg = BudgetConfig(backfill_daily_tokens=500, query_expansion_daily_tokens=300)
    calls = 0

    def _fake_transport(model, messages, max_output_tokens):
        nonlocal calls
        calls += 1
        return {"text": '["怎么排查报错"]', "input_tokens": 200, "output_tokens": 120, "usage_reported": True}

    res = metered_llm(
        track="query_expansion",
        stage="query_expansion",
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "note"}],
        session_id="qv:exp-1",
        owner_id="alice",
        max_output_tokens=220,
        conn=db,
        budget=cfg,
        transport=_fake_transport,
    )
    assert res.track == "query_expansion" and calls == 1
    row = db.execute("SELECT track, stage FROM llm_calls WHERE id = %s", (res.call_id,)).fetchone()
    assert row == ("query_expansion", "query_expansion")

    # Separate daily budget blocks further query_expansion calls while backfill remains untouched.
    with pytest.raises(BudgetDeferred, match="daily"):
        metered_llm(
            track="query_expansion",
            stage="query_expansion",
            model="deepseek-v4-flash",
            messages=[{"role": "user", "content": "note 2"}],
            session_id="qv:exp-2",
            owner_id="alice",
            max_output_tokens=220,
            conn=db,
            budget=cfg,
            transport=_fake_transport,
        )

    now = datetime.now(timezone.utc)
    costs, _ = effect_metrics._cost(db, "alice", now - timedelta(days=1), now + timedelta(days=1))
    assert costs["backfill"]["observed"] == 0
    assert costs["live"]["observed"] == 0
