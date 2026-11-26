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
