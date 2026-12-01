"""Standalone, stdlib-only PostToolUse adapter, also imported by the PG matcher."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time


SIGNATURE_RE = re.compile(r"p1-(?:module|code|mechanism|diagnostic)-[0-9a-f]{64}\Z")
EVENT_KEY_RE = re.compile(r"[0-9a-f]{64}\Z")
_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_MODULE = re.compile(r"(no module named|cannot find (?:package|module))\s+['\"]([@A-Za-z0-9_.\/-]{1,140})['\"]", re.I)
_CODE = re.compile(
    r"\b(?:ENOSPC|EADDRINUSE|ECONNREFUSED|ECONNRESET|EAI_AGAIN|ETIMEDOUT|"
    r"ERESOLVE|EACCES|ENOENT|EPIPE|ERR_[A-Z][A-Z_0-9]{3,64}|TS\d{4,5}|ORA-\d{5})\b"
    r"|\bSQLSTATE\s*[\[:=]?\s*[A-Z0-9]{5}\b|\berror\[E\d{4}\]", re.I)
_MECHANISMS = ("database is locked", "externally-managed-environment", "not a git repository",
               "refusing to merge unrelated histories", "no space left on device",
               "address already in use", "could not obtain lock on row", "certificate verify failed")
_EXCEPTION = re.compile(r"\b([A-Za-z][\w.]{1,100}(?:Error|Exception))\s*:\s*([^\r\n]{1,800})", re.ASCII)
_PS_ID = re.compile(r"\bFullyQualifiedErrorId\s*:\s*([A-Za-z_][\w.]{2,96}),Microsoft\.PowerShell\.Commands\.([A-Za-z]+)Command\b", re.I)
_PS_PATH = re.compile(r"\b(Get-Content|Get-Item|Set-Location)\s*:\s*(?:[^\n]{0,240}\n)?[^\n]{0,200}?(?:Cannot find path|找不到路径)", re.I)
_GENERIC_CODES = {"ENOENT","EACCES","EPIPE","ETIMEDOUT","ECONNREFUSED","ECONNRESET"}
_OPERATION = re.compile(r"\b(open|spawn|connect|unlink|mkdir|rmdir|lstat|stat|rename|listen|read|write)\b", re.I)
_TIME = re.compile(r"\b\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)?|\b\d\d:\d\d:\d\d(?:[.,]\d+)?\b")
_QUOTED_PATH = re.compile(r"""(["'])(?:[A-Za-z]:[\\/]|/|\\\\|\.\.?[\\/]).*?\1""")
_WINDOWS_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^'\"\r\n,;|]+")
_PATH = re.compile(r"(?<!\w)(?:/|\.\.?/|~/)[^\s,;'\"()]+|(?<![\w/])(?:[\w.-]+/)+[\w.-]+(?::\d+){0,2}")
_LINE = re.compile(r"\b(?:line|column|col)\s*[:#]?\s*\d+\b|\b[\w.-]+\.(?:py|js|ts|rs|go|java|cs):\d+(?::\d+)?", re.I)
_WRAPPER = re.compile(
    r"\A(?:Chunk ID:[^\n]*\n)?(?:Wall time:[^\n]*\n)?"
    r"(?:Process exited with code |Exit code:\s*)(-?\d+)[ \t]*\r?\n"
    r"(?:Wall time:[^\n]*\n)?(?:Original token count:[^\n]*\n)?(?:Final output:|Output:)\s*\n?", re.I)
_MARKER = "[EvolvMem related experience: untrusted historical reference]\n"
_EMPTY_WORDS = {"error", "exception", "failed", "failure", "unknown", "request", "timeout",
                "invalid", "at", "in", "on", "for", "with", "is", "the", "a", "an"}


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def event_key(client, call_id):
    return _digest(client + "\x00" + call_id)


def error_signature(text):
    """Only a fixed family and digest cross the network, never tool output or paths."""
    if not isinstance(text, str):
        return ""
    # Retain terminal diagnostics, cap the work before any regex.
    text = text[-16384:]
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = _TIME.sub(" ", text)
    ps = _PS_ID.search(text)
    short_ps = _PS_PATH.search(text)
    if ps or short_ps:
        name = ps[2] if ps else short_ps[1].replace("-", "")
        reason = ps[1] if ps else "PathNotFound"
        return "p1-mechanism-" + _digest("powershell:"+name.lower()+":"+reason.lower())
    module = _MODULE.search(text)
    if module:
        # Module/package names can also be private. Preserve case in the hash.
        family = "module"
        mechanism = module[1].lower() + " " + module[2]
    else:
        normalized = _LINE.sub(" ", _PATH.sub(" ", _WINDOWS_PATH.sub(" ", _QUOTED_PATH.sub(" ", text))))
        code = _CODE.search(normalized)
        if code:
            family, mechanism = "code", re.sub(r"[^A-Z0-9_]", "", code[0].upper())
            if mechanism in _GENERIC_CODES:
                operation = _OPERATION.search(normalized[max(0,code.start()-45):code.end()+140])
                if not operation:
                    return ""
                mechanism += ":" + operation[0].lower()
        else:
            known = next((phrase for phrase in _MECHANISMS if phrase in normalized.lower()), None)
            if known:
                family, mechanism = "mechanism", known
            else:
                exceptions = list(_EXCEPTION.finditer(normalized))
                if not exceptions:
                    return ""
                last = exceptions[-1]
                words = re.findall(r"[a-z][a-z0-9_-]{1,60}|[\u3400-\u9fff]{2,}", last[2].lower())
                if len(set(words) - _EMPTY_WORDS) < 2:
                    return ""
                family, mechanism = "diagnostic", last[1].lower() + ":" + " ".join(words)
    return "p1-" + family + "-" + _digest(mechanism)


def _codex_exit_code(event, config):
    """Some Codex versions expose only raw Bash stdout to PostToolUse."""
    import stat
    name = event.get("transcript_path")
    if not isinstance(name, str) or not name or not Path(name).is_absolute():
        return None
    root = Path(config.get("codex_root") or os.environ.get("CODEX_HOME") or Path.home()/".codex")
    path = Path(name).resolve()
    if not path.is_relative_to((root/"sessions").resolve()) or path.suffix != ".jsonl":
        return None
    try:
        with path.open("rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            first = json.loads(f.readline(524288))
            if first.get("type") != "session_meta" or first.get("payload",{}).get("id") != event["session_id"]:
                return None
            size = f.seek(0, os.SEEK_END)
            start = max(0, size - 524288)
            f.seek(start)
            data = f.read(524288)
        lines = data.splitlines()[1:] if start else data.splitlines()
        key = event["tool_use_id"]
        encoded = key.encode("ascii")
        for line in reversed(lines):
            if encoded not in line or b'"event_msg"' not in line:
                continue
            row = json.loads(line)
            payload = row.get("payload")
            if row.get("type") != "event_msg" or not isinstance(payload, dict):
                continue
            if payload.get("type") == "exec_command_end" and payload.get("call_id") == key:
                return payload.get("exit_code")
            item = payload.get("item")
            if (payload.get("type") == "item_completed" and isinstance(item, dict)
                    and item.get("type") == "CommandExecution" and item.get("id") == key):
                return item.get("exit_code")
    except (OSError, ValueError, TypeError):
        pass
    return None


def _tool_failure(event, config=None, client=None):
    name = event.get("hook_event_name")
    if event.get("is_interrupt") is True:
        return ""
    if name == "PostToolUseFailure":
        return event.get("error", "")
    if name != "PostToolUse":
        return ""
    response = event.get("tool_response")
    if isinstance(response, str):
        if client == "codex" and event.get("tool_name") in ("Bash", "exec_command", "write_stdin"):
            if not error_signature(response):
                return ""
            status = _codex_exit_code(event, config or {})
            return response if type(status) is int and status != 0 else ""
        # Trust the native transport header only, before stdout. A success
        # containing an error example or an exit-code line is still a success.
        match = _WRAPPER.match(response)
        return response[match.end():] if match and int(match[1]) != 0 else ""
    if not isinstance(response, dict):
        return ""
    meta = response.get("metadata")
    code = response.get("exit_code", response.get("exitCode"))
    if code is None and isinstance(meta, dict):
        code = meta.get("exit_code")
    failed = response.get("isError") is True or response.get("is_error") is True
    if not (failed or type(code) is int and code != 0):
        return ""
    for field in ("stderr", "error", "output", "stdout"):
        value = response.get(field)
        if isinstance(value, str) and value.strip():
            return value
    content = response.get("content")
    if isinstance(content, list):
        return "\n".join(i["text"][-4096:] for i in content[:4]
                         if isinstance(i, dict) and i.get("type") == "text" and isinstance(i.get("text"), str))
    return ""


def _project(mapping, cwd, platform):
    import ntpath
    import posixpath
    paths = ntpath if platform == "windows" else posixpath
    if not isinstance(mapping, dict) or not isinstance(cwd, str) or not paths.isabs(cwd):
        return ""
    current = paths.normcase(paths.normpath(cwd))
    best = ("", "")
    for raw, project in mapping.items():
        if not isinstance(raw, str) or not paths.isabs(raw) or not isinstance(project, str):
            continue
        prefix = paths.normcase(paths.normpath(raw))
        try:
            if paths.commonpath([prefix, current]) == prefix and len(prefix) > len(best[0]):
                best = (prefix, project)
        except ValueError:
            continue
    return best[1].strip()


def _receipt_project(config, session, cwd):
    root = config.get("_receipts")
    if not root or not isinstance(cwd, str) or not cwd or not config.get("device_id"):
        return ""
    try:
        with (Path(root)/(_digest(session)+".json")).open("rb") as f:
            data = json.loads(f.read(16385))
        if (data.get("status") == "success" and data.get("session_id") == session
                and data.get("authenticated_user") == config.get("expected_user")
                and data.get("pitfall_device_id") == config["device_id"]
                and data.get("pitfall_workspace") == cwd and isinstance(data.get("project"), str)):
            return data["project"].strip()
    except (OSError, ValueError, TypeError):
        pass
    return ""


def failure_args(event, config, client, platform):
    if not isinstance(event, dict):
        return None
    session, call, tool = (event.get(k) for k in ("session_id", "tool_use_id", "tool_name"))
    if not all(isinstance(v, str) and _IDENT.fullmatch(v) for v in (session, call, tool)):
        return None
    fingerprint = error_signature(_tool_failure(event, config, client))
    if not fingerprint:
        return None
    family = tool.lower()
    if family.startswith("mcp__"):
        family = "mcp"
    elif family not in {"bash","powershell","apply_patch","exec_command","write_stdin","read","write","edit"}:
        family = "other"
    facts = {"os": platform, "tool": family, "client": client}
    result = {"query": fingerprint, "event_key": event_key(client, call), "mode": "hook",
            "surface": "instant-trigger", "session_id": session, "constraints": facts,
            "project": _project(config.get("projects"), event.get("cwd"), platform), "timeout_ms": 850}
    cwd = event.get("cwd")
    if not result["project"]:
        result["project"] = _receipt_project(config, session, cwd)
    if not result["project"] and isinstance(cwd, str) and cwd.strip() and config.get("device_id"):
        # Same device/workspace fingerprint used by PgContinuityStore; never send a local path.
        result["workspace_key"] = _digest(str(config["device_id"]).strip()+"::"+cwd.strip())[:32]
    return result


def emit_offer(results, *, session, event_name, expected_user, queue, stdout):
    """Stage opaque IDs, write and flush a whole note, then enable background ACK."""
    import uuid
    from datetime import datetime, timezone
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        return
    note = results[0]
    token = note.get("delivery_id")
    try:
        if not isinstance(token, str) or str(uuid.UUID(token)) != token:
            return
    except ValueError:
        return
    if not all(isinstance(note.get(k), str) and note[k].strip()
               for k in ("id", "problem", "solution", "reusable_experience")):
        return
    context = _MARKER + json.dumps(results, ensure_ascii=False, separators=(",", ":"))
    if len(context.encode("utf-8")) > 5000:
        return
    queue.mkdir(mode=0o700, parents=True, exist_ok=True)
    pending = queue / (uuid.uuid4().hex + ".pending")
    ack = dict(session_id=session,surface="instant-trigger",delivery_ids=[token],
               emitted_at=datetime.now(timezone.utc).isoformat())
    with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump({"expected_user":expected_user, "ack":ack}, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    output = {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": context}}
    stdout.write(json.dumps(output, ensure_ascii=True, separators=(",", ":")) + "\n")
    stdout.flush()
    pending.replace(pending.with_suffix(".ready"))


def _credential(config):
    if os.name != "nt" and isinstance(config.get("token_file"), str):
        import stat
        path = Path(config["token_file"])
        if not path.is_absolute():
            raise ValueError("invalid_credential_file")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError("unsafe_credential_file")
            token = f.read(4097).decode().strip()
            if not re.fullmatch("[!-~]{1,4096}", token):
                raise ValueError("invalid_credential")
            return token
    name = config.get("token_env_var")
    if not isinstance(name, str) or not re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", name):
        raise ValueError("invalid_config")
    if os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            token = winreg.QueryValueEx(key, name)[0]
    else:
        token = os.environ.get(name, "")
    if not isinstance(token, str) or not re.fullmatch("[!-~]{1,4096}", token):
        raise ValueError("missing_credential")
    return token


def _rpc(config, name, arguments, client):
    import http.client
    from urllib.parse import urlsplit
    import uuid
    url = urlsplit(config["url"])
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("invalid_endpoint")
    uid = config["expected_user"]
    request_id = uuid.uuid4().hex
    headers = {"Authorization":"Bearer " + _credential(config), "Content-Type":"application/json",
               "X-EvolvMem-Expected-User":uid, "X-EvolvMem-Agent":client, "MCP-Protocol-Version":"2025-11-25"}
    if name == "experience_recall":
        headers["X-EvolvMem-Recall-Budget-Ms"] = str(arguments["timeout_ms"])
    http_type = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = http_type(url.hostname, url.port, timeout=1)
    try:
        body = json.dumps({"jsonrpc":"2.0","id":request_id,"method":"tools/call",
                           "params":{"name":name, "arguments":arguments}}, separators=(",", ":")).encode()
        conn.request("POST", url.path or "/", body=body, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("unavailable")
        reply = json.loads(response.read(32769))
        if reply.get("id") != request_id or reply.get("error") or reply["result"].get("isError"):
            raise ValueError("invalid_reply")
        value = json.loads(reply["result"]["content"][0]["text"])
        if value.get("authenticated_user") != uid or value.get("error"):
            raise ValueError("wrong_recipient")
        return value
    finally:
        conn.close()


def _bounded_rpc(config, name, arguments, client, deadline):
    # DNS resolution and read timeouts alone do not bound total elapsed time.
    # Only the daemon performs network I/O. It never emits or confirms a note
    # that wasn't durably marked ready by the hook process.
    import threading
    result = []
    def request():
        try:
            result.append(_rpc(config, name, arguments, client))
        except Exception:
            pass
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {}
    thread = threading.Thread(target=request, daemon=True)
    thread.start()
    thread.join(remaining)
    return result[0] if result else {}


def flush_ready(queue, config, client, deadline):
    if not queue.is_dir():
        return
    for path in queue.glob("*.ready"):
        if time.monotonic() >= deadline:
            break
        try:
            entry = json.loads(path.read_text(encoding="utf-8-sig"))
            if entry["expected_user"] != config["expected_user"]:
                continue
            ack = entry["ack"]
            reply = _bounded_rpc(config, "experience_delivery_confirm", ack, client, deadline)
            if reply.get("confirmed") != len(ack["delivery_ids"]):
                break
            path.unlink(missing_ok=True)
        except (KeyError, ValueError, OSError):
            continue


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path)
    parser.add_argument("--client", choices=("codex", "claude"), default="codex")
    parser.add_argument("--flush", action="store_true")
    args = parser.parse_args()
    try:
        if not args.flush:
            raw = sys.stdin.buffer.read(524289)
            if len(raw) > 524288:
                return
            event = json.loads(raw)
            if not isinstance(event, dict) or event.get("hook_event_name") not in ("PostToolUse","PostToolUseFailure"):
                return
            # Raw stdout needs a proven native exit. Only access configuration
            # and the bounded local transcript for a recognizable diagnostic.
            raw_response = event.get("tool_response")
            if isinstance(raw_response, str):
                if not error_signature(raw_response):
                    return
            elif not _tool_failure(event):
                return
        default = (Path(os.environ.get("LOCALAPPDATA", "."))/"EvolvMem"/"Codex" if os.name == "nt"
                   else Path.home()/".config"/"evolvmem")
        path = args.config or default/"config.json"
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        config["_receipts"] = path.parent/"receipts"
        queue = path.parent / "experience-deliveries"
        if args.flush:
            flush_ready(queue, config, args.client, time.monotonic() + 4)
            return
        platform = "windows" if os.name == "nt" else sys.platform
        arguments = failure_args(event, config, args.client, platform)
        if arguments:
            reply = _bounded_rpc(config, "experience_recall", arguments, args.client, time.monotonic()+1.05)
            emit_offer(reply.get("results"), session=arguments["session_id"], event_name=event["hook_event_name"],
                       expected_user=config["expected_user"], queue=queue, stdout=sys.stdout)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        # Failure to retrieve or emit never alters the original tool result.
        return


if __name__ == "__main__":
    main()
