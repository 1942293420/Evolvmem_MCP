"""Unit tests for 768d legacy_query embedding support, snippet extraction, and history query embedder."""
from __future__ import annotations

import math
import time
from typing import Any

from evolvmem.experience_v2.embedding_client import EmbeddingClient, EmbeddingFailure, ModelSpec, RuntimeConfig
from evolvmem.experience_v2.embedding_service import EmbeddingRuntime
from evolvmem.history_pg.candidate_reader import _extract_snippet
from evolvmem.history_pg.query_embedder import ResidentHistoryQueryEmbedder


def _unit_vec(dim: int, hot: int = 0) -> list[float]:
    v = [0.0] * dim
    v[hot] = 1.0
    return v


def _runtime_config() -> RuntimeConfig:
    return RuntimeConfig(
        url="http://127.0.0.1:9380",
        legacy=ModelSpec(
            model_path="/tmp/bge-base.gguf",
            model_sha256="a" * 64,
            dimension=768,
            query_prefix="为这个句子生成表示以用于检索相关文章：",
            document_prefix="",
            pooling="cls",
            input_tokens=512,
            query_tokens=128,
            n_threads=2,
        ),
        retrieval=ModelSpec(
            model_path="/tmp/bge-large.gguf",
            model_sha256="b" * 64,
            dimension=1024,
            query_prefix="为这个句子生成表示以用于检索相关文章：",
            document_prefix="",
            pooling="cls",
            input_tokens=512,
            query_tokens=128,
            n_threads=2,
        ),
        request_timeout_seconds=2.0,
        startup_timeout_seconds=5.0,
    )


class _FakeWorker:
    def __init__(self, spec: ModelSpec, *, startup_timeout: float = 5.0) -> None:
        self.spec = spec
        self.is_loaded = True
        self.calls: list[tuple[str, str]] = []

    def initialize(self) -> None:
        self.is_loaded = True

    def encode(self, kind: str, text: str, *, deadline: float) -> list[float]:
        self.calls.append((kind, text))
        return _unit_vec(self.spec.dimension, 1 if kind == "query" else 0)

    def close(self) -> None:
        self.is_loaded = False


def test_embedding_runtime_supports_legacy_query() -> None:
    cfg = _runtime_config()
    rt = EmbeddingRuntime(cfg, worker_factory=_FakeWorker)
    rt.start(recover=False)
    try:
        out = rt.encode({
            "kind": "legacy_query",
            "text": "退款",
            "deadline": time.monotonic() + 1.0,
            "retrieval_contract_id": cfg.retrieval.contract_id,
            "legacy_contract_id": cfg.legacy.contract_id,
        })
        assert out["contract_id"] == cfg.legacy.contract_id
        assert len(out["vector"]) == 768
        assert math.isclose(out["vector"][1], 1.0)
        assert rt.legacy.calls[-1] == ("query", "退款")
    finally:
        rt.close()


def test_embedding_client_legacy_query_falls_back_on_older_daemon(monkeypatch: Any) -> None:
    cfg = _runtime_config()
    client = EmbeddingClient(cfg)
    seen: list[dict[str, Any]] = []

    def fake_post(payload: dict[str, Any], deadline: float) -> dict[str, Any]:
        seen.append(dict(payload))
        if payload["kind"] == "legacy_query":
            raise EmbeddingFailure("invalid_embedding_input")
        return {"vector": _unit_vec(768, 2), "contract_id": cfg.legacy.contract_id}

    monkeypatch.setattr(client, "_post", fake_post)
    vec = client.encode_legacy_query("退款原因")
    assert len(vec) == 768
    assert seen[0] == {"kind": "legacy_query", "text": "退款原因"}
    assert seen[1] == {"kind": "legacy_document", "text": "为这个句子生成表示以用于检索相关文章：退款原因"}


def test_resident_history_query_embedder_caches_and_fails_open(monkeypatch: Any) -> None:
    calls = 0

    class _FakeClient:
        def encode_legacy_query(self, text: str, *, deadline: float | None = None) -> list[float]:
            nonlocal calls
            calls += 1
            if text == "boom":
                raise EmbeddingFailure("embedding_busy")
            return _unit_vec(768, 3)

    embedder = ResidentHistoryQueryEmbedder()
    monkeypatch.setattr(embedder, "_get_client", lambda: _FakeClient())

    v1 = embedder.encode_query("  美客多   退款 ")
    v2 = embedder.encode_query("美客多 退款")
    assert v1 == v2
    assert len(v1 or []) == 768
    assert calls == 1, "identical normalized query should hit LRU cache"

    # Fail-open when daemon is busy or unavailable
    assert embedder.encode_query("boom") is None
    assert embedder.encode_query("   ") is None


def test_extract_snippet_centers_around_matched_term() -> None:
    long_text = ("无关前缀内容 " * 40) + "这里是关键的退款处理流程说明" + (" 无关后缀内容" * 40)
    snip = _extract_snippet(long_text, ["退款"], max_len=120)
    assert "退款处理流程" in snip
    assert snip.startswith("…") and snip.endswith("…")
    assert len(snip) <= 122
