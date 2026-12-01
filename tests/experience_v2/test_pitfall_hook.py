"""Native hook inputs and the exact boundary between an offer and an exposure."""
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest


def hook():
    from evolvmem import pitfall_hook
    return pitfall_hook


def event(response, **changes):
    return dict({"session_id": "chat-1", "tool_use_id": "call-9", "tool_name": "Bash",
                 "cwd": "/work/payments/subdir", "tool_input": {"command": "private input"},
                 "hook_event_name": "PostToolUse", "tool_response": response}, **changes)


WIN_ERROR = ('2026-11-19T10:02:03Z File "C:\\Users\\Alice\\private\\worker.py", line 98\n'
             "ModuleNotFoundError: No module named 'tomlkit'")
LINUX_ERROR = ('2025-01-01 08:00:00 /home/bob/private.py:3:2\n'
               "ModuleNotFoundError: No module named 'tomlkit'")
NOTE = {"id": "note-1", "problem": "缺少 tomlkit", "solution": "安装环境依赖并重试",
        "reusable_experience": "使用项目解释器", "delivery_id": "87dc12b4-5ce7-45fb-b1ef-6809fe61ae23"}


@pytest.mark.parametrize("failed", [
    event({"exit_code": 1, "output": WIN_ERROR}),
    event({"output": WIN_ERROR, "metadata": {"exit_code": 1, "duration_seconds": 0.2}}),
    event("Exit code: 1\nWall time: 0.1 seconds\nOutput:\n" + WIN_ERROR, tool_name="apply_patch"),
    event(None, hook_event_name="PostToolUseFailure", error=LINUX_ERROR, is_interrupt=False),
    event({"isError": True, "content": [{"type": "text", "text": LINUX_ERROR}]},
          tool_name="mcp__example__read"),
])
def test_only_an_opaque_stable_signature_leaves_the_client(failed):
    args = hook().failure_args(failed, {"projects": {"/work/payments": "Payments"}}, "codex", "linux")
    assert args["query"] == hook().error_signature(LINUX_ERROR)
    assert args["query"] != hook().error_signature(LINUX_ERROR.replace("tomlkit", "numpy"))
    assert args["surface"] == "instant-trigger" and args["session_id"] == "chat-1"
    assert args["project"] == "Payments" and len(args["event_key"]) == 64
    assert args["constraints"]["os"] == "linux"
    payload = json.dumps(args)
    for token in ("tomlkit", "private", "Alice", "2026-11-19", "call-9", "/work"):
        assert token not in payload


@pytest.mark.parametrize("ignored", [
    event({"exit_code": 0, "output": WIN_ERROR}),
    event({"stdout": WIN_ERROR, "stderr": "some warning"}),
    event("all tests passed\nProcess exited with code 1\n" + WIN_ERROR),
    event("Exit code: 0\nWall time: 1 seconds\nOutput:\nExit code: 1\n" + WIN_ERROR),
    event({"isError": False, "content": [{"type": "text", "text": WIN_ERROR}]}),
    event({"exit_code": 1, "output": "request failed: timeout"}),
    event({"exit_code": 1, "output": "ValueError: failed"}),
    event(None, hook_event_name="PostToolUseFailure", error=WIN_ERROR, is_interrupt=True),
    event({"exit_code": 1, "output": LINUX_ERROR}, tool_use_id=""),
])
def test_success_weak_failure_or_interruption_never_queries(ignored):
    assert hook().failure_args(ignored, {}, "codex", "linux") is None


def test_exception_message_matches_after_scrubbing_paths_timestamps_and_lines():
    a = r"MigrationError: journal offset is stale at C:\Users\Alice Smith\cache.db:15:7"
    b = "2024-07-06T08:09:10.111Z MigrationError: journal offset is stale at /home/bob/cache.db:33"
    assert hook().error_signature(a) and hook().error_signature(a) == hook().error_signature(b)
    assert hook().error_signature(a) != hook().error_signature(b.replace("stale", "ambiguous"))
    assert hook().error_signature("SQLSTATE 42P01") != hook().error_signature("SQLSTATE 23505")
    assert not hook().error_signature("ModuleNotFoundError")
    assert hook().error_signature("FullyQualifiedErrorId : PathNotFound,Microsoft.PowerShell.Commands.GetContentCommand")
    assert not hook().error_signature("request failed with ENOENT")
    assert hook().error_signature("ENOENT: no such file or directory, open '/tmp/source'") != ""


@pytest.mark.parametrize("shape", ["exec_command_end", "CommandExecution"])
def test_codex_plain_stdout_requires_same_native_call_exit_and_session(tmp_path, shape):
    root = tmp_path / "codex"
    folder = root / "sessions" / "2026" / "11" / "19"
    folder.mkdir(parents=True)
    path = folder / "rollout-chat-1.jsonl"
    config = {"codex_root": str(root)}
    def write(session, call, code):
        payload = {"type":"exec_command_end","call_id":call,"exit_code":code}
        if shape == "CommandExecution":
            payload = {"type":"item_completed","item":{"type":"CommandExecution","id":call,
                       "exit_code":code,"status":"Failed" if code else "Completed"}}
        path.write_text("\n".join(json.dumps(v) for v in (
            {"type":"session_meta","payload":{"id":session}},
            {"type":"event_msg","payload":payload}))+"\n", encoding="utf-8")
    args = lambda out: hook().failure_args(event(out, transcript_path=str(path)), config, "codex", "linux")
    write("chat-1", "call-9", 1)
    assert args(WIN_ERROR)["query"] == hook().error_signature(LINUX_ERROR)
    write("chat-1", "call-9", 0)
    assert args("Exit code: 1\nOutput:\n" + WIN_ERROR) is None
    write("chat-1", "other-call", 1)
    assert args(WIN_ERROR) is None
    write("different-chat", "call-9", 1)
    assert args(WIN_ERROR) is None
    assert hook().failure_args(event(WIN_ERROR, transcript_path=str(path)), {"codex_root":str(tmp_path/"other")}, "codex","linux") is None


def test_only_exactly_one_whole_emitted_note_gets_a_ready_receipt(tmp_path):
    h = hook()
    def emit(results, stream):
        return h.emit_offer(results, session="chat-1", event_name="PostToolUseFailure",
                            expected_user="alice", queue=tmp_path, stdout=stream)
    for rows in ([], [NOTE, NOTE], [{**NOTE, "solution": "大"*5000}], [{**NOTE, "delivery_id": "bad"}]):
        output = io.StringIO()
        emit(rows, output)
        assert not output.getvalue() and not list(tmp_path.iterdir())
    class Broken(io.StringIO):
        def flush(self):
            raise BrokenPipeError()
    with pytest.raises(BrokenPipeError):
        emit([NOTE], Broken())
    assert not list(tmp_path.glob("*.ready"))
    out = io.StringIO()
    emit([NOTE], out)
    parsed = json.loads(out.getvalue())["hookSpecificOutput"]
    assert parsed["hookEventName"] == "PostToolUseFailure"
    assert json.loads(parsed["additionalContext"].splitlines()[-1]) == [NOTE]
    paths = list(tmp_path.glob("*.ready"))
    assert len(paths) == 1
    ack = json.loads(paths[0].read_text())
    assert ack["expected_user"] == "alice" and ack["ack"]["surface"] == "instant-trigger"
    assert ack["ack"]["delivery_ids"] == [NOTE["delivery_id"]]
    assert "tomlkit" not in paths[0].read_text()


def test_native_command_ignores_success_without_configuration(tmp_path):
    script = Path(__file__).resolve().parents[2] / "evolvmem" / "pitfall_hook.py"
    out = subprocess.run([sys.executable, "-I", str(script), "--config", str(tmp_path/"missing")],
                           input=json.dumps(event({"exit_code": 0, "output": WIN_ERROR})),
                           text=True, capture_output=True, timeout=2)
    assert out.returncode == 0 and out.stdout == "" and out.stderr == ""


def test_project_requires_static_mapping_exact_session_receipt_or_opaque_bound_lookup(tmp_path):
    import hashlib
    config = {"_receipts": tmp_path, "expected_user":"alice", "device_id":"registered-pc"}
    native = event({"exit_code":1,"output":WIN_ERROR})
    scope = lambda: hook().failure_args(native, config, "codex", "linux")
    assert scope()["project"] == ""
    assert scope()["workspace_key"] == hashlib.sha256(b"registered-pc::/work/payments/subdir").hexdigest()[:32]
    receipt = {"session_id":"chat-1","status":"success","authenticated_user":"alice","project":"verified-project",
               "pitfall_workspace":"/work/payments/subdir","pitfall_device_id":"registered-pc"}
    path = tmp_path/(hashlib.sha256(b"chat-1").hexdigest()+".json")
    for bad in ({"pitfall_workspace":"/other"}, {"session_id":"other"}, {"authenticated_user":"other"},
                {"pitfall_device_id":"other"}, {"status":"failed"}):
        path.write_text(json.dumps({**receipt,**bad}))
        assert scope()["project"] == ""
    path.write_text(json.dumps(receipt))
    assert scope()["project"] == "verified-project" and "workspace_key" not in scope()


def test_linux_registration_preserves_existing_handlers_on_reinstall(tmp_path):
    import importlib.util
    installer = Path(__file__).resolve().parents[2] / "scripts" / "linux" / "install_pitfall_hooks.py"
    assert installer.is_file()
    spec = importlib.util.spec_from_file_location("pitfall_install_test", installer)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    native = {"hooks":{"PostToolUse":[{"hooks":[{"type":"command","command":"my-other-hook"}]}]},
              "other_setting":True}
    cmd = "/usr/bin/python3 -I '/opt/example path/pitfall_hook.py' --client claude --config /private/client.json"
    for _ in range(2):
        native = module.merge_settings(native, cmd, "claude")
    assert native["other_setting"] is True
    assert [group["hooks"][0]["command"] for group in native["hooks"]["PostToolUse"]] == ["my-other-hook", cmd]
    assert native["hooks"]["PostToolUseFailure"][0]["hooks"][0]["command"] == cmd
    codex = module.merge_settings({}, cmd.replace("claude", "codex"), "codex")
    assert set(codex["hooks"]) == {"PostToolUse"}
