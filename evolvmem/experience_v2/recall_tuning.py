"""Dynamic recall tuning parameters and thread-safe policy cache."""
from __future__ import annotations

import math
import threading
import time
from typing import Any

VALID_CATEGORIES: tuple[str, ...] = ("前端经验", "业务经验", "系统环境经验", "数据经验")

DEFAULT_RECALL_TUNING: dict[str, Any] = {
    "l0_pinned_enabled": True,
    "l0_pinned_limit": 5,
    "l0_pinned_max_chars": 500,
    "prompt_limit": 2,
    "prompt_min_similarity": 0.65,
    "prompt_min_keyword_score": 0.55,
    "prompt_min_keyword_matches": 3,
    "prompt_relative_floor": 0.52,
    "prompt_relative_margin": 0.03,
    "context_trigger_enabled": True,
    "context_limit": 2,
    "context_min_similarity": 0.60,
    "context_min_keyword_score": 0.45,
    "context_min_keyword_matches": 2,
    "context_relative_floor": 0.48,
    "context_relative_margin": 0.03,
    "context_cooldown_seconds": 120,
    "context_max_per_session": 6,
    "context_categories": ["前端经验", "系统环境经验", "数据经验", "业务经验"],
    "mcp_limit": 3,
    "mcp_min_similarity": 0.60,
    "mcp_min_keyword_score": 0.45,
    "mcp_min_keyword_matches": 2,
}

_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "l0_pinned_limit": (0, 20),
    "l0_pinned_max_chars": (0, 2000),
    "prompt_limit": (1, 10),
    "prompt_min_keyword_matches": (1, 10),
    "context_limit": (1, 10),
    "context_min_keyword_matches": (1, 10),
    "context_cooldown_seconds": (0, 3600),
    "context_max_per_session": (0, 50),
    "mcp_limit": (1, 10),
    "mcp_min_keyword_matches": (1, 10),
}

_FLOAT_BOUNDS: dict[str, tuple[float, float]] = {
    "prompt_min_similarity": (0.20, 0.95),
    "prompt_min_keyword_score": (0.10, 1.00),
    "prompt_relative_floor": (0.20, 0.95),
    "prompt_relative_margin": (0.00, 0.30),
    "context_min_similarity": (0.20, 0.95),
    "context_min_keyword_score": (0.10, 1.00),
    "context_relative_floor": (0.20, 0.95),
    "context_relative_margin": (0.00, 0.30),
    "mcp_min_similarity": (0.20, 0.95),
    "mcp_min_keyword_score": (0.10, 1.00),
}

_BOOL_KEYS: frozenset[str] = frozenset({"l0_pinned_enabled", "context_trigger_enabled"})

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


def _clone_default() -> dict[str, Any]:
    out = dict(DEFAULT_RECALL_TUNING)
    out["context_categories"] = list(DEFAULT_RECALL_TUNING["context_categories"])
    return out


def _clamp_int(raw: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(raw, bool):
        return default
    try:
        val = int(raw) if isinstance(raw, (int, str)) else (int(raw) if isinstance(raw, float) and raw.is_integer() else None)
    except (TypeError, ValueError):
        return default
    if val is None:
        return default
    return max(lo, min(hi, val))


def _clamp_float(raw: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(raw, bool):
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(val):
        return default
    return round(max(lo, min(hi, val)), 4)


def _norm_categories(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return list(DEFAULT_RECALL_TUNING["context_categories"])
    valid_set = set(VALID_CATEGORIES)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        cat = item.strip()
        if cat in valid_set and cat not in seen:
            seen.add(cat)
            out.append(cat)
    return out


def normalize_recall_tuning(raw: Any) -> dict[str, Any]:
    """Merge arbitrary tuning dict with defaults and clamp all fields safely."""
    out = _clone_default()
    if not isinstance(raw, dict):
        return out
    for key in _BOOL_KEYS:
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    for key, (lo, hi) in _INT_BOUNDS.items():
        if key in raw:
            out[key] = _clamp_int(raw[key], out[key], lo, hi)
    for key, (lo, hi) in _FLOAT_BOUNDS.items():
        if key in raw:
            out[key] = _clamp_float(raw[key], out[key], lo, hi)
    if "context_categories" in raw:
        out["context_categories"] = _norm_categories(raw["context_categories"])
    return out


def invalidate_recall_tuning_cache() -> None:
    """Clear the cached per-user/device recall tuning policies."""
    with _CACHE_LOCK:
        _CACHE.clear()


def load_effective_recall_tuning(
    control_store: Any,
    *,
    user_id: str = "",
    device_id: str = "",
    cache_ttl_s: float = 15.0,
) -> dict[str, Any]:
    """Load effective recall_tuning from agent_policies with a thread-safe TTL cache."""
    if control_store is None:
        return _clone_default()
    uid = str(user_id or "").strip()
    dev = str(device_id or "").strip()
    cache_key = (uid, dev)
    now = time.monotonic()
    if cache_ttl_s > 0:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit is not None and hit[0] > now:
                copied = dict(hit[1])
                copied["context_categories"] = list(copied["context_categories"])
                return copied
    try:
        from evolvmem.client_fleet import get_effective_policy

        pol = get_effective_policy(control_store, user_id=uid, device_id=dev)
        feats = pol.get("features") if isinstance(pol, dict) else {}
        tuning = normalize_recall_tuning((feats or {}).get("recall_tuning"))
    except Exception:
        tuning = _clone_default()
    if cache_ttl_s > 0:
        with _CACHE_LOCK:
            _CACHE[cache_key] = (now + cache_ttl_s, tuning)
            if len(_CACHE) > 256:
                _CACHE.pop(next(iter(_CACHE)))
    copied = dict(tuning)
    copied["context_categories"] = list(copied["context_categories"])
    return copied


def channel_search_params(
    tuning: dict[str, Any] | None,
    *,
    mode: str,
    channel: str,
) -> dict[str, Any]:
    """Resolve hybrid_search thresholds and limits for a recall channel."""
    eff = normalize_recall_tuning(tuning)
    if channel == "context-trigger":
        return {
            "limit": eff["context_limit"],
            "min_similarity": eff["context_min_similarity"],
            "min_keyword_score": eff["context_min_keyword_score"],
            "min_keyword_matches": eff["context_min_keyword_matches"],
            "relative_floor": eff["context_relative_floor"],
            "relative_margin": eff["context_relative_margin"],
        }
    if mode == "hook" or channel in ("prompt-submit", "session-start"):
        return {
            "limit": eff["prompt_limit"],
            "min_similarity": eff["prompt_min_similarity"],
            "min_keyword_score": eff["prompt_min_keyword_score"],
            "min_keyword_matches": eff["prompt_min_keyword_matches"],
            "relative_floor": eff["prompt_relative_floor"],
            "relative_margin": eff["prompt_relative_margin"],
        }
    return {
        "limit": eff["mcp_limit"],
        "min_similarity": eff["mcp_min_similarity"],
        "min_keyword_score": eff["mcp_min_keyword_score"],
        "min_keyword_matches": eff["mcp_min_keyword_matches"],
        "relative_floor": eff["prompt_relative_floor"],
        "relative_margin": eff["prompt_relative_margin"],
    }
