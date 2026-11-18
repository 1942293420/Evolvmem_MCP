"""Register the native failure hook and its optional user receipt timer on Linux."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile


def merge_settings(document, command, client):
    hooks = document.setdefault("hooks", {})
    events = ("PostToolUse", "PostToolUseFailure") if client == "claude" else ("PostToolUse",)
    for event in events:
        groups = hooks.setdefault(event, [])
        matches = [h for g in groups for h in g.get("hooks", []) if h.get("command") == command]
        if matches:
            if client == "codex":
                for handler in matches:
                    handler["additionalContextLimit"] = 8000
            continue
        handler = {"type":"command", "command":command, "timeout":2}
        if client == "codex":
            handler["additionalContextLimit"] = 8000
        groups.append({"hooks":[handler]})
    return document


def write_changed(path, content):
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        if path.exists():
            shutil.copy2(path, str(path)+".before-pitfall")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", required=True, choices=("codex", "claude"))
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--receipt-timer", action="store_true")
    args = parser.parse_args()
    config = args.config.resolve(strict=True)
    profile = json.loads(config.read_text())
    if not profile.get("expected_user") or not profile.get("url") or not (profile.get("token_file") or profile.get("token_env_var")):
        parser.error("the hook configuration must identify the MCP endpoint, recipient and credential reference")
    source = Path(__file__).resolve().parents[2]/"evolvmem"/"pitfall_hook.py"
    script = Path.home()/".local"/"share"/"evolvmem"/"pitfall_hook.py"
    write_changed(script, source.read_text(encoding="utf-8"))
    argv = [sys.executable, "-I", str(script), "--config", str(config), "--client",args.client]
    default = (Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")/"hooks.json" if args.client == "codex"
               else Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()/".claude")/"settings.json")
    path = (args.settings or default).resolve()
    document = json.loads(path.read_text()) if path.exists() else {}
    write_changed(path, json.dumps(merge_settings(document, shlex.join(argv), args.client), indent=2, ensure_ascii=False)+"\n")
    if args.receipt_timer:
        unit = "evolvmem-pitfall-receipts-" + args.client
        directory = Path.home()/".config"/"systemd"/"user"
        # systemd uses its own quoting and expansion, independent of the shell.
        cmd = " ".join(json.dumps(s.replace("%","%%").replace("$","$$"), ensure_ascii=False) for s in [*argv,"--flush"])
        write_changed(directory/(unit+".service"),
                      "[Unit]\nDescription=Confirm emitted EvolvMem tool-failure notes\n\n[Service]\nType=oneshot\nExecStart="+cmd+"\n")
        write_changed(directory/(unit+".timer"),
                      "[Unit]\nDescription=Retry EvolvMem tool-failure receipts\n\n[Timer]\nOnStartupSec=15s\nOnUnitInactiveSec=60s\nAccuracySec=5s\n\n[Install]\nWantedBy=timers.target\n")
        subprocess.run(["systemctl","--user","daemon-reload"], check=True)
        subprocess.run(["systemctl","--user","enable","--now",unit+".timer"], check=True)
    print(path)


if __name__ == "__main__":
    main()
