"""Lightweight 768d query embedder for PG history search via the resident embedding daemon."""
from __future__ import annotations

from collections import OrderedDict
import os
import threading
import time
from typing import Any

from evolvmem.experience_v2.embedding_client import EmbeddingClient

_CACHE_MAX = 128
_CACHE_TTL_S = 300.0
_DEFAULT_TIMEOUT_S = 1.6


class ResidentHistoryQueryEmbedder:
    """Thread-safe 768d query embedder backed by the resident bge-base-zh daemon with LRU cache."""

    def __init__(self, *, timeout_s: float = _DEFAULT_TIMEOUT_S) -> None:
        self._timeout_s = max(0.3, float(timeout_s))
        self._lock = threading.Lock()
        self._client_key: str = ""
        self._client: EmbeddingClient | None = None
        self._cache: OrderedDict[str, tuple[float, list[float]]] = OrderedDict()

    def _get_client(self) -> EmbeddingClient | None:
        cfg_path = str(os.environ.get("EVOLVMEM_EXPERIENCE_EMBEDDING_CONFIG") or "").strip()
        if not cfg_path:
            return None
        with self._lock:
            if self._client is not None and self._client_key == cfg_path:
                return self._client
        try:
            client = EmbeddingClient.from_environment()
        except Exception:
            return None
        with self._lock:
            self._client_key = cfg_path
            self._client = client
        return client

    def encode_query(self, query: str) -> list[float] | None:
        cleaned = " ".join(str(query or "").split()).strip()
        if not cleaned:
            return None
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(cleaned)
            if cached is not None:
                ts, vec = cached
                if now - ts <= _CACHE_TTL_S:
                    self._cache.move_to_end(cleaned)
                    return list(vec)
                self._cache.pop(cleaned, None)
        client = self._get_client()
        if client is None:
            return None
        try:
            vec = client.encode_legacy_query(cleaned[:512], deadline=time.monotonic() + self._timeout_s)
        except Exception:
            return None
        with self._lock:
            self._cache[cleaned] = (time.monotonic(), list(vec))
            self._cache.move_to_end(cleaned)
            while len(self._cache) > _CACHE_MAX:
                self._cache.popitem(last=False)
        return vec


_SINGLETON = ResidentHistoryQueryEmbedder()


def get_history_query_embedder() -> ResidentHistoryQueryEmbedder | None:
    """Return the shared resident 768d query embedder when embedding config is present."""
    if not str(os.environ.get("EVOLVMEM_EXPERIENCE_EMBEDDING_CONFIG") or "").strip():
        return None
    return _SINGLETON
