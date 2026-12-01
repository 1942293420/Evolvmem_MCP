"""Unit tests for commit-only runtime bundle packager, activator, and pruner."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time

import pytest

from scripts.deploy_runtime_bundle import (
    DeployError,
    activate_bundle,
    build_bundle,
    prune_bundles,
)


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "tester"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    (repo / "evolvmem").mkdir(parents=True)
    (repo / "evolvmem" / "__init__.py").write_text("# v1\n", encoding="utf-8")
    (repo / "evolvmem" / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)


def test_build_bundle_refuses_dirty_tree_and_exports_clean_commit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    rt = tmp_path / "runtime"
    _init_git_repo(repo)

    (repo / "evolvmem" / "mod.py").write_text("VALUE = 2\n", encoding="utf-8")
    with pytest.raises(DeployError, match="git_working_tree_dirty"):
        build_bundle(repo, rt, label="test")

    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "v2"], check=True, capture_output=True)

    bundle = build_bundle(repo, rt, label="unified")
    manifest = json.loads((bundle / "runtime-manifest.json").read_text(encoding="utf-8"))
    assert manifest["label"] == "unified"
    assert manifest["file_count"] == 2
    assert "VALUE = 2" in (bundle / "evolvmem" / "mod.py").read_text(encoding="utf-8")
    assert (bundle / "runtime-SHA256SUMS").is_file()


def test_activate_preserves_env_and_prune_keeps_referenced(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    rt = tmp_path / "runtime"
    sd = tmp_path / "systemd"
    _init_git_repo(repo)
    bundle = build_bundle(repo, rt, label="unified")

    d_dir = sd / "evolvmem-web.service.d"
    d_dir.mkdir(parents=True)
    (d_dir / "40-keep.conf").write_text("[Service]\nEnvironment=KEEP_ME=yes\n", encoding="utf-8")
    (d_dir / "zzzz-old.conf").write_text(
        "[Service]\nWorkingDirectory=/tmp/evolvmem-runtime/old-1\n"
        "Environment=PYTHONPATH=/tmp/evolvmem-runtime/old-1\n"
        "Environment=EVOLVMEM_COMPANY_SSO=1\n"
        "UnsetEnvironment=FOO\n"
        "ExecStart=/usr/bin/python3 -m evolvmem.web\n",
        encoding="utf-8",
    )
    (d_dir / "99z-winbundle-20261127.conf").write_text(
        "[Service]\nWorkingDirectory=/tmp/evolvmem-runtime/old-2\n",
        encoding="utf-8",
    )

    res = activate_bundle(
        bundle,
        systemd_user_dir=sd,
        services=("evolvmem-web",),
        update_crontab=False,
        reload_systemd=False,
    )
    assert res["removed_dropins"] == 2
    assert not (d_dir / "99z-winbundle-20261127.conf").exists()
    assert (d_dir / "40-keep.conf").is_file()
    assert not (d_dir / "zzzz-old.conf").exists()
    new_conf = (d_dir / "99-evolvmem-runtime.conf").read_text(encoding="utf-8")
    assert f"WorkingDirectory={bundle}" in new_conf
    assert f"Environment=PYTHONPATH={bundle}" in new_conf
    assert "Environment=EVOLVMEM_COMPANY_SSO=1" in new_conf
    assert "UnsetEnvironment=FOO" in new_conf
    assert "ExecStart=/usr/bin/python3 -m evolvmem.web" in new_conf

    # Create extra old bundles and verify prune respects keep=1 and protected/referenced
    for idx in range(4):
        old = rt / f"stale-{idx}"
        old.mkdir()
        (old / "dummy.txt").write_text("x" * 100, encoding="utf-8")
        os.utime(old, (time.time() - 1000 + idx * 10, time.time() - 1000 + idx * 10))

    prune_res = prune_bundles(
        rt,
        keep=1,
        protected_names=["stale-0"],
        systemd_user_dir=sd,
        crontab_text="",
    )
    assert bundle.name in prune_res["kept"]
    assert "stale-0" in prune_res["kept"]
    assert "stale-3" in prune_res["kept"]
    assert set(prune_res["removed"]) == {"stale-1", "stale-2"}


def test_build_bundle_includes_scripts_windows_and_verifies_sums(tmp_path: Path) -> None:
    import subprocess

    repo = tmp_path / "repo"
    rt = tmp_path / "runtime"
    _init_git_repo(repo)
    (repo / "scripts" / "windows").mkdir(parents=True)
    (repo / "scripts" / "windows" / "install-evolvmem.ps1").write_text("# ps1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "add win"], check=True, capture_output=True)

    bundle = build_bundle(repo, rt, label="withwin")
    assert (bundle / "scripts" / "windows" / "install-evolvmem.ps1").is_file()
    sums_txt = (bundle / "runtime-SHA256SUMS").read_text(encoding="utf-8")
    assert "scripts/windows/install-evolvmem.ps1" in sums_txt
    subprocess.run(["sha256sum", "--check", "--quiet", "runtime-SHA256SUMS"], cwd=bundle, check=True)
