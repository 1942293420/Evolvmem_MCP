"""Commit-only runtime bundle packager, systemd/crontab activator, and retention pruner."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
from typing import Iterable, Sequence

DEFAULT_RUNTIME_BASE = Path.home() / ".local/share/automation-task-ai/evolvmem-runtime"
DEFAULT_SYSTEMD_USER_DIR = Path.home() / ".config/systemd/user"
DEFAULT_SERVICES = (
    "evolvmem-web",
    "evolvmem-lan-mcp",
    "evolvmem-experience-pipeline",
    "evolvmem-experience-backfill",
    "evolvmem-history-workspaces-jiangli",
    "evolvmem-embedding",
)
LONG_RUNNING_SERVICES = ("evolvmem-web", "evolvmem-lan-mcp", "evolvmem-embedding")
_RUNTIME_DROPIN_RE = re.compile(r"^(?:90-stage2-runtime|zz+.*|99-evolvmem-runtime|99z-.*)\.conf$")
_RUNTIME_PATH_RE = re.compile(r"evolvmem-runtime/([A-Za-z0-9._-]+)")


class DeployError(RuntimeError):
    """Raised on dirty working tree, missing commit, or verification failure."""


def _git(repo_root: Path, *args: str, text: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=True,
        capture_output=True,
        text=text,
    )


def ensure_clean_commit(repo_root: Path, ref: str = "HEAD", *, allow_dirty: bool = False) -> tuple[str, str]:
    """Verify git tree is clean (unless allow_dirty) and return (full_sha, branch_name)."""
    if not allow_dirty:
        st = _git(repo_root, "status", "--porcelain").stdout.strip()
        if st:
            raise DeployError(f"git_working_tree_dirty: commit or stash changes first\n{st[:400]}")
    try:
        sha = _git(repo_root, "rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()
    except subprocess.CalledProcessError as exc:
        raise DeployError(f"invalid_git_ref: {ref}") from exc
    branch = _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    return sha, branch


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _chmod_readonly(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for fn in filenames:
            os.chmod(Path(dirpath) / fn, 0o444)
        for dn in dirnames:
            os.chmod(Path(dirpath) / dn, 0o555)
    os.chmod(root, 0o555)


def _chmod_writable_tree(root: Path) -> None:
    if not root.exists():
        return
    os.chmod(root, 0o755)
    for dirpath, dirnames, filenames in os.walk(root):
        os.chmod(dirpath, 0o755)
        for dn in dirnames:
            p = Path(dirpath) / dn
            if p.exists():
                os.chmod(p, 0o755)
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.exists():
                os.chmod(p, 0o644)


def build_bundle(
    repo_root: Path,
    runtime_base: Path,
    *,
    label: str = "unified",
    ref: str = "HEAD",
    allow_dirty: bool = False,
    force: bool = False,
) -> Path:
    """Export `evolvmem/` strictly from a git commit into an immutable runtime bundle."""
    repo_root = Path(repo_root).resolve()
    runtime_base = Path(runtime_base).expanduser().resolve()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", label):
        raise DeployError(f"invalid_bundle_label: {label}")

    commit_sha, branch = ensure_clean_commit(repo_root, ref, allow_dirty=allow_dirty)
    short_sha = commit_sha[:8]
    bundle_name = f"{label}-{short_sha}"
    target = runtime_base / bundle_name
    runtime_base.mkdir(parents=True, exist_ok=True)

    if target.exists():
        sums = target / "runtime-SHA256SUMS"
        if not force and sums.is_file():
            subprocess.run(
                ["sha256sum", "--check", "--quiet", str(sums)],
                cwd=target,
                check=True,
            )
            return target
        _chmod_writable_tree(target)
        shutil.rmtree(target)

    tmp_dir = Path(tempfile.mkdtemp(prefix=f".staging-{bundle_name}-", dir=str(runtime_base)))
    try:
        archive_paths = ["evolvmem"]
        if _git(repo_root, "ls-tree", "-d", "--name-only", commit_sha, "scripts/windows").stdout.strip():
            archive_paths.append("scripts/windows")
        archive_bytes = _git(repo_root, "archive", "--format=tar", commit_sha, *archive_paths, text=False).stdout
        with tempfile.TemporaryFile() as tf:
            tf.write(archive_bytes)
            tf.seek(0)
            with tarfile.open(fileobj=tf, mode="r:") as tar:
                tar.extractall(tmp_dir, filter="data")

        files = sorted(
            p.relative_to(tmp_dir).as_posix()
            for p in tmp_dir.rglob("*")
            if p.is_file()
        )
        if not files:
            raise DeployError("empty_git_archive")

        manifest = {
            "label": label,
            "git_commit": commit_sha,
            "short_sha": short_sha,
            "git_branch": branch,
            "built_at": datetime.now(timezone.utc).isoformat(),
            "file_count": len(files),
        }
        (tmp_dir / "runtime-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        sum_entries = [*files, "runtime-manifest.json"]
        lines = [f"{_sha256_file(tmp_dir / rel)}  {rel}" for rel in sorted(sum_entries)]
        (tmp_dir / "runtime-SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")

        subprocess.run(
            ["sha256sum", "--check", "--quiet", "runtime-SHA256SUMS"],
            cwd=tmp_dir,
            check=True,
        )
        _chmod_readonly(tmp_dir)
        tmp_dir.rename(target)
        return target
    except Exception:
        _chmod_writable_tree(tmp_dir)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def _parse_existing_dropin_settings(dropin_dir: Path) -> tuple[list[str], list[str], list[str]]:
    """Collect ordered Environment, UnsetEnvironment, and ExecStart overrides from existing runtime drop-ins."""
    envs: dict[str, str] = {}
    env_order: list[str] = []
    unsets: list[str] = []
    exec_starts: list[str] = []

    if not dropin_dir.is_dir():
        return [], [], []
    for conf in sorted(dropin_dir.glob("*.conf")):
        if not _RUNTIME_DROPIN_RE.match(conf.name):
            continue
        for raw_line in conf.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "[", ";")):
                continue
            if line.startswith("Environment="):
                val = line[len("Environment="):].strip()
                unquoted = val[1:-1] if len(val) >= 2 and val[0] == '"' and val[-1] == '"' else val
                key = unquoted.split("=", 1)[0]
                if key == "PYTHONPATH":
                    continue
                if key not in envs:
                    env_order.append(key)
                envs[key] = val
            elif line.startswith("UnsetEnvironment="):
                for tok in line[len("UnsetEnvironment="):].split():
                    if tok not in unsets:
                        unsets.append(tok)
            elif line.startswith("ExecStart="):
                rhs = line[len("ExecStart="):].strip()
                if rhs:
                    exec_starts = [rhs]
    return [f"Environment={envs[k]}" for k in env_order], unsets, exec_starts



def ensure_client_watchdog_units(bundle_dir: Path, systemd_user_dir: Path = DEFAULT_SYSTEMD_USER_DIR) -> None:
    """Install and enable the 5-minute client fleet watchdog timer for Feishu status alerts."""
    sd = Path(systemd_user_dir)
    sd.mkdir(parents=True, exist_ok=True)
    py_bin = Path.home() / ".worktrees/evolvmem-evolution/.venv/bin/python"
    rel_dir = Path.home() / ".local/share/evolvmem-client-releases"
    ctrl_cfg = Path.home() / ".config/evolvmem-pg/control.json"
    team_cfg = Path.home() / ".config/evolvmem-pg/unified-mcp.json"
    svc = (
        "[Unit]\nDescription=EvolvMem Client Fleet Watchdog\n\n"
        "[Service]\nType=oneshot\n"
        f"WorkingDirectory={bundle_dir}\n"
        f"Environment=PYTHONPATH={bundle_dir}\n"
        f"Environment=EVOLVMEM_CONSOLE_PG_CONFIG={ctrl_cfg}\n"
        f"Environment=EVOLVMEM_CLIENT_RELEASES_DIR={rel_dir}\n"
        f"Environment=EVOLVMEM_LAN_MCP_CONFIG={team_cfg}\n"
        f"ExecStart={py_bin} -m evolvmem.client_alerts\n"
    )
    timer = (
        "[Unit]\nDescription=Run EvolvMem Client Fleet Watchdog every 5 minutes\n\n"
        "[Timer]\nOnBootSec=2min\nOnUnitActiveSec=5min\nUnit=evolvmem-client-watchdog.service\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    (sd / "evolvmem-client-watchdog.service").write_text(svc, encoding="utf-8")
    (sd / "evolvmem-client-watchdog.timer").write_text(timer, encoding="utf-8")


def ensure_review_digest_units(bundle_dir: Path, systemd_user_dir: Path = DEFAULT_SYSTEMD_USER_DIR) -> None:
    """Install and enable the daily 09:00 Feishu review-inbox digest timer."""
    sd = Path(systemd_user_dir)
    sd.mkdir(parents=True, exist_ok=True)
    py_bin = Path.home() / ".worktrees/evolvmem-evolution/.venv/bin/python"
    exp_cfg = Path.home() / ".config/evolvmem-pg/experience-v2.json"
    ctrl_cfg = Path.home() / ".config/evolvmem-pg/control.json"
    pol_cfg = Path.home() / ".config/evolvmem/product-policy.json"

    extra_envs: list[str] = []
    web_dropin = sd / "evolvmem-web.service.d"
    if web_dropin.is_dir():
        web_envs, _, _ = _parse_existing_dropin_settings(web_dropin)
        for line in web_envs:
            if line.startswith(("Environment=EVOLVMEM_CONSOLE_OWNER_ID=", "Environment=EVOLVMEM_COMPANY_SSO_PUBLIC_ORIGIN=")):
                extra_envs.append(line)

    svc_lines = [
        "[Unit]",
        "Description=EvolvMem Daily Review Inbox Feishu Digest",
        "",
        "[Service]",
        "Type=oneshot",
        f"WorkingDirectory={bundle_dir}",
        f"Environment=PYTHONPATH={bundle_dir}",
        f"Environment=EVOLVMEM_EXPERIENCE_PG_CONFIG={exp_cfg}",
        f"Environment=EVOLVMEM_CONSOLE_PG_CONFIG={ctrl_cfg}",
        f"Environment=EVOLVMEM_PRODUCT_POLICY_FILE={pol_cfg}",
        *extra_envs,
        f"ExecStart={py_bin} -m evolvmem.experience_v2.review_digest",
        "",
    ]
    timer = (
        "[Unit]\nDescription=Run EvolvMem Daily Review Inbox Feishu Digest at 09:00\n\n"
        "[Timer]\nOnCalendar=*-*-* 09:00:00\nPersistent=true\nUnit=evolvmem-review-digest.service\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    (sd / "evolvmem-review-digest.service").write_text("\n".join(svc_lines), encoding="utf-8")
    (sd / "evolvmem-review-digest.timer").write_text(timer, encoding="utf-8")


def activate_bundle(
    bundle_dir: Path,
    *,
    systemd_user_dir: Path = DEFAULT_SYSTEMD_USER_DIR,
    services: Sequence[str] = DEFAULT_SERVICES,
    update_crontab: bool = True,
    reload_systemd: bool = True,
    restart_services: bool = False,
) -> dict[str, object]:
    """Point systemd services and crontab to `bundle_dir` via a single clean 99-evolvmem-runtime.conf."""
    bundle_dir = Path(bundle_dir).expanduser().resolve()
    sums = bundle_dir / "runtime-SHA256SUMS"
    if not sums.is_file():
        raise DeployError(f"missing_runtime_sha256sums: {sums}")

    updated_services: list[str] = []
    removed_dropins: list[str] = []
    for svc in services:
        dropin_dir = Path(systemd_user_dir) / f"{svc}.service.d"
        dropin_dir.mkdir(parents=True, exist_ok=True)
        env_lines, unsets, exec_starts = _parse_existing_dropin_settings(dropin_dir)
        if svc in ("evolvmem-web", "evolvmem-lan-mcp") and not any(
            line.startswith("Environment=EVOLVMEM_CLIENT_RELEASES_DIR=") for line in env_lines
        ):
            rel_dir = Path.home() / ".local/share/evolvmem-client-releases"
            env_lines.append(f"Environment=EVOLVMEM_CLIENT_RELEASES_DIR={rel_dir}")
        if svc in ("evolvmem-experience-pipeline", "evolvmem-experience-backfill") and not any(
            line.startswith("Environment=EVOLVMEM_CONSOLE_PG_CONFIG=") for line in env_lines
        ):
            ctrl_cfg = Path.home() / ".config/evolvmem-pg/control.json"
            if ctrl_cfg.is_file():
                env_lines.append(f"Environment=EVOLVMEM_CONSOLE_PG_CONFIG={ctrl_cfg}")
        if svc == "evolvmem-lan-mcp":
            tls_crt = Path.home() / ".config/evolvmem-lan-tls/evolvmem-lan-server.crt"
            tls_key = Path.home() / ".config/evolvmem-lan-tls/evolvmem-lan-server.key"
            if tls_crt.is_file() and tls_key.is_file():
                for ek, ev in (
                    ("EVOLVMEM_LAN_TLS_PORT", "9443"),
                    ("EVOLVMEM_LAN_TLS_CERT", str(tls_crt)),
                    ("EVOLVMEM_LAN_TLS_KEY", str(tls_key)),
                ):
                    if not any(line.startswith(f"Environment={ek}=") for line in env_lines):
                        env_lines.append(f"Environment={ek}={ev}")

        for conf in sorted(dropin_dir.glob("*.conf")):
            if _RUNTIME_DROPIN_RE.match(conf.name):
                conf.unlink()
                removed_dropins.append(str(conf))

        lines = [
            "[Service]",
            f"WorkingDirectory={bundle_dir}",
            f"Environment=PYTHONPATH={bundle_dir}",
        ]
        if unsets:
            lines.append("UnsetEnvironment=" + " ".join(unsets))
        lines.extend(env_lines)
        lines.append("ExecStartPre=")
        lines.append(f"ExecStartPre=/usr/bin/sha256sum --check --quiet {sums}")
        if exec_starts:
            lines.append("ExecStart=")
            lines.append(f"ExecStart={exec_starts[-1]}")

        out_conf = dropin_dir / "99-evolvmem-runtime.conf"
        out_conf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        updated_services.append(svc)

    cron_updated = False
    if update_crontab:
        cron_updated = _update_crontab_bundle(bundle_dir)

    if reload_systemd:
        ensure_client_watchdog_units(bundle_dir, systemd_user_dir=systemd_user_dir)
        ensure_review_digest_units(bundle_dir, systemd_user_dir=systemd_user_dir)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", "evolvmem-client-watchdog.timer"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", "evolvmem-review-digest.timer"], check=True)
        if restart_services:
            for svc in services:
                if svc in LONG_RUNNING_SERVICES:
                    subprocess.run(["systemctl", "--user", "restart", f"{svc}.service"], check=True)

    return {
        "bundle_dir": str(bundle_dir),
        "updated_services": updated_services,
        "removed_dropins": len(removed_dropins),
        "crontab_updated": cron_updated,
    }


def _update_crontab_bundle(bundle_dir: Path) -> bool:
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if proc.returncode != 0:
        return False
    orig = proc.stdout
    new_lines: list[str] = []
    changed = False
    for line in orig.splitlines():
        if "continuity_backfill_pg" in line and "evolvmem-runtime/" in line:
            updated = re.sub(
                r"/[^\s'\"]*?/evolvmem-runtime/[A-Za-z0-9._-]+",
                str(bundle_dir),
                line,
            )
            if updated != line:
                changed = True
            new_lines.append(updated)
        else:
            new_lines.append(line)
    if not changed:
        return False
    new_cron = "\n".join(new_lines) + "\n"
    subprocess.run(["crontab", "-"], input=new_cron, text=True, check=True)
    return True


def referenced_bundle_names(
    *,
    runtime_base: Path | None = None,
    systemd_user_dir: Path = DEFAULT_SYSTEMD_USER_DIR,
    crontab_text: str | None = None,
) -> set[str]:
    """Return bundle directory names currently referenced by systemd units/drop-ins or crontab."""
    patterns = [_RUNTIME_PATH_RE]
    if runtime_base is not None:
        base_str = re.escape(str(Path(runtime_base).expanduser().resolve()).rstrip("/"))
        patterns.append(re.compile(base_str + r"/([A-Za-z0-9._-]+)"))
    names: set[str] = set()
    sd = Path(systemd_user_dir)
    if sd.is_dir():
        for pat in patterns:
            for p in sd.rglob("*.service"):
                if p.is_file():
                    names.update(pat.findall(p.read_text(encoding="utf-8", errors="ignore")))
            for p in sd.rglob("*.conf"):
                if p.is_file():
                    names.update(pat.findall(p.read_text(encoding="utf-8", errors="ignore")))
    if crontab_text is None:
        proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
        crontab_text = proc.stdout if proc.returncode == 0 else ""
    for pat in patterns:
        names.update(pat.findall(crontab_text))
    return names


def prune_bundles(
    runtime_base: Path,
    *,
    keep: int = 5,
    protected_names: Iterable[str] = (),
    systemd_user_dir: Path = DEFAULT_SYSTEMD_USER_DIR,
    crontab_text: str | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Remove old runtime bundles while preserving referenced bundles, protected names, and latest `keep`."""
    runtime_base = Path(runtime_base).expanduser().resolve()
    if not runtime_base.is_dir():
        return {"kept": [], "removed": [], "freed_bytes": 0}

    referenced = referenced_bundle_names(runtime_base=runtime_base, systemd_user_dir=systemd_user_dir, crontab_text=crontab_text)
    protected = set(protected_names) | referenced
    dirs = [d for d in runtime_base.iterdir() if d.is_dir() and not d.name.startswith(".")]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)

    kept: list[str] = []
    removed: list[str] = []
    freed = 0
    recent_unprotected = 0
    for d in dirs:
        if d.name in protected:
            kept.append(d.name)
            continue
        if recent_unprotected < max(0, int(keep)):
            recent_unprotected += 1
            kept.append(d.name)
            continue
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        freed += size
        removed.append(d.name)
        if not dry_run:
            _chmod_writable_tree(d)
            shutil.rmtree(d)

    return {"kept": kept, "removed": removed, "freed_bytes": freed, "dry_run": dry_run}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and deploy EvolvMem runtime bundles strictly from Git commits.")
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--runtime-base", default=str(DEFAULT_RUNTIME_BASE))
    parser.add_argument("--label", default="unified")
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--prune", action="store_true")
    parser.add_argument("--keep", type=int, default=5)
    parser.add_argument("--protect", action="append", default=[])
    parser.add_argument("--dry-run-prune", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    out: dict[str, object] = {}
    bundle = build_bundle(
        Path(args.repo),
        Path(args.runtime_base),
        label=args.label,
        ref=args.ref,
        force=args.force,
    )
    out["bundle"] = str(bundle)
    if args.activate:
        out["activation"] = activate_bundle(bundle, restart_services=args.restart)
    if args.prune or args.dry_run_prune:
        out["prune"] = prune_bundles(
            Path(args.runtime_base),
            keep=args.keep,
            protected_names=[bundle.name, *args.protect],
            dry_run=args.dry_run_prune,
        )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
