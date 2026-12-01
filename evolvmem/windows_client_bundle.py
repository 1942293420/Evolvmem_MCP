"""Strict signed-release Windows Codex client facade (no worktree fallback)."""
from __future__ import annotations

from typing import Any

from evolvmem.client_release import read_verified_release_zip, resolve_client_manifest


def build_windows_client_zip(*, env: dict[str, Any] | None = None) -> bytes:
    """Return Ed25519-verified Windows client ZIP from EVOLVMEM_CLIENT_RELEASES_DIR."""
    _, blob = read_verified_release_zip(env=env)
    return blob


def build_windows_client_manifest(*, env: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return Ed25519-verified Windows client manifest from EVOLVMEM_CLIENT_RELEASES_DIR."""
    return resolve_client_manifest(env=env)
