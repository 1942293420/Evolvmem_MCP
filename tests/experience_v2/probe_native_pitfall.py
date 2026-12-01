"""Exercise a real Codex executable against an isolated scripted localhost Responses API.

Uses an empty temporary home, a reviewed fixture-only hook, and one harmless
failing shell command. No production model, memory endpoint or notes are used.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("codex")
    parser.add_argument("--tool", choices=("bash","mcp"), default="bash")
    parser.add_argument("--workdir", type=Path, help="Existing allowed directory for the read-only fixture command")
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="ev-pitfall-native-")).resolve()
    workdir = args.workdir.resolve(strict=True) if args.workdir else root
    env = {**os.environ, "CODEX_HOME":str(root), "PITFALL_TEST_MODEL_TOKEN":"fixture-only", "NO_PROXY":"127.0.0.1"}
    hook = Path(__file__).resolve().parents[2]/"evolvmem"/"pitfall_hook.py"
    recorder = root/"observe.py"
    recorder.write_text(
        "import json, sys, runpy, pathlib, time\n"
        "p=json.load(sys.stdin); h=runpy.run_path(sys.argv[1]); root=pathlib.Path(sys.argv[2]); "
        "config=json.loads((root/'client.json').read_text()); "
        "h['_rpc'].__globals__['_credential']=lambda c:'fixture-only'; "
        "result=h['failure_args'](p,config,'codex',sys.platform); "
        "probe={'event':p.get('hook_event_name'),'tool':p.get('tool_name'),'response_type':type(p.get('tool_response')).__name__,"
        "'native_exit_at_hook':h['_codex_exit_code'](p,{'codex_root':str(root)}),'matched':bool(result),"
        "'has_signature':bool(h['error_signature'](str(p.get('tool_response'))))}; "
        "(root/'observed.json').write_text(json.dumps(probe)); "
        "out=h['_bounded_rpc'](config,'experience_recall',result,'codex',time.monotonic()+1.05) if result else {}; "
        "h['emit_offer'](out.get('results'),session=p['session_id'],event_name=p['hook_event_name'],"
        "expected_user='fixture-user',queue=root/'experience-deliveries',stdout=sys.stdout)\n", encoding="utf-8")
    argv = [sys.executable, "-I", str(recorder), str(hook), str(root)]
    command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    native_tool = "Bash" if args.tool == "bash" else "mcp__pitfallfixture__read_fixture"
    (root/"hooks.json").write_text(json.dumps({"hooks":{"PostToolUse":[{"matcher":native_tool,"hooks":[
        {"type":"command","command":command,"timeout":3,"additionalContextLimit":8000}]}]}}))
    sent = []
    memory_requests = []
    consumed = []
    delivery_id = "cbb64a7a-0510-42b4-89a2-9a9f5312d5df"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            data = self.rfile.read(int(self.headers.get("Content-Length",0)))
            if self.path == "/mcp":
                req = json.loads(data)
                params = req["params"]
                name = params["name"]
                memory_requests.append(name)
                assert self.headers["Authorization"] == "Bearer fixture-only"
                assert self.headers["X-EvolvMem-Expected-User"] == "fixture-user"
                if name == "experience_recall":
                    assert params["arguments"]["surface"] == "instant-trigger" and b"missing_module" not in data
                    value = {"results":[{"id":"fixture","delivery_id":delivery_id,"problem":"缺少依赖",
                             "solution":"用项目解释器安装","reusable_experience":"先核对环境"}]}
                else:
                    assert name == "experience_delivery_confirm" and params["arguments"]["delivery_ids"] == [delivery_id]
                    value = {"confirmed":1}
                value["authenticated_user"] = "fixture-user"
                reply = json.dumps({"jsonrpc":"2.0","id":req["id"],"result":{"content":[{"type":"text",
                                    "text":json.dumps(value)}]}}).encode()
                self.send_response(200)
                self.send_header("Content-Length",str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)
                return
            consumed.append(delivery_id.encode() in data)
            if not sent:
                request = json.loads(data)
                (root/"fixture-tools.json").write_text(json.dumps([
                    {"type":t.get("type"),"name":t.get("name"),"tools":[s.get("name") for s in t.get("tools",[])]}
                    for t in request.get("tools",[])],indent=2))
            first = not sent
            sent.append(self.path)
            cmd = ("Get-Content -LiteralPath ./evolvmem-only-fixture-missing-file.txt" if os.name == "nt"
                   else 'python3 -I -S -c "import evolvmem_only_fixture_missing_module"')
            namespaced = (args.tool == "mcp" and first and any(t.get("name") == "mcp__pitfallfixture"
                          and t.get("type") == "namespace" for t in request.get("tools",[])))
            tool_name = "exec_command" if args.tool == "bash" else "read_fixture" if namespaced else native_tool
            tool_args = {"cmd":cmd} if args.tool == "bash" else {}
            item = ({"type":"function_call","id":"fc_test","call_id":"call_fixture_pitfall","name":tool_name,
                     "arguments":json.dumps(tool_args)} if first else
                    {"type":"message","id":"msg_test","role":"assistant","status":"completed",
                     "content":[{"type":"output_text","text":"fixture complete","annotations":[]}]})
            if namespaced:
                item["namespace"] = "mcp__pitfallfixture"
            response = {"id":"resp_test_"+str(len(sent)), "object":"response", "status":"completed",
                        "model":"gpt-5.4","created_at":1,"output":[item],
                        "usage":{"input_tokens":20,"output_tokens":20,"total_tokens":40}}
            events = [{"type":"response.created","response":{**response,"status":"in_progress","output":[]}},
                      {"type":"response.output_item.done","output_index":0,"item":item},
                      {"type":"response.completed","response":response}]
            wire = "".join("event: "+e["type"]+"\ndata: "+json.dumps(e)+"\n\n" for e in events).encode()
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.send_header("Content-Length",str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)
    service = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=service.serve_forever,daemon=True).start()
    (root/"client.json").write_text(json.dumps({"url":f"http://127.0.0.1:{service.server_port}/mcp",
        "expected_user":"fixture-user","token_env_var":"PITFALL_TEST_MODEL_TOKEN","codex_root":str(root)}))
    cfg = root/"config.toml"
    cfg.write_text('model_provider = "fixture"\nmodel = "gpt-5.4"\n[features]\nhooks=true\nunified_exec=true\n'
                   '[model_providers.fixture]\nname="Local fixture"\nwire_api="responses"\n'
                   'env_key="PITFALL_TEST_MODEL_TOKEN"\nsupports_websockets=false\n'
                   f'base_url="http://127.0.0.1:{service.server_port}/v1"\n')
    if args.tool == "mcp":
        fake_tool = root/"read_fixture_mcp.py"
        fake_tool.write_text('''import json, pathlib, sys
for line in sys.stdin:
    msg=json.loads(line); name=msg.get("method")
    if "id" not in msg: continue
    if name=="initialize":
        out={"protocolVersion":msg["params"]["protocolVersion"],"capabilities":{"tools":{}},
             "serverInfo":{"name":"fixture","version":"1"}}
    elif name=="tools/list":
        out={"tools":[{"name":"read_fixture","description":"Read the known fixture file",
             "inputSchema":{"type":"object","properties":{}},"annotations":{"readOnlyHint":True,"openWorldHint":False}}]}
    elif name=="tools/call":
        try: (pathlib.Path(__file__).parent/"intentionally-missing.fixture").read_text()
        except FileNotFoundError as exc: out={"isError":True,"content":[{"type":"text","text":type(exc).__name__+": "+str(exc)}]}
    else: out={}
    print(json.dumps({"jsonrpc":"2.0","id":msg["id"],"result":out}),flush=True)
''',encoding="utf-8")
        with cfg.open("a",encoding="utf-8") as f:
            f.write("\n[mcp_servers.pitfallfixture]\ncommand="+json.dumps(sys.executable)
                    +"\nargs="+json.dumps(["-I",str(fake_tool)])+"\n"
                    +'[mcp_servers.pitfallfixture.tools.read_fixture]\napproval_mode="approve"\n')
    proc = subprocess.Popen([args.codex,"app-server","--listen","stdio://"],stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,cwd=workdir,env=env)
    def rpc(idx, method, params):
        proc.stdin.write((json.dumps(dict(jsonrpc="2.0",id=idx,method=method,params=params))+"\n").encode())
        proc.stdin.flush()
        while data := proc.stdout.readline():
            msg = json.loads(data)
            if msg.get("id") == idx:
                return msg["result"]
        raise RuntimeError("fixture app-server closed")
    try:
        rpc(1,"initialize",{"clientInfo":{"name":"pitfall-fixture","version":"1"},"capabilities":{"experimentalApi":True}})
        registered = rpc(2,"hooks/list",{"cwds":[str(workdir)]})["data"][0]["hooks"][0]
    finally:
        proc.kill()
        proc.wait(5)
    with cfg.open("a",encoding="utf-8") as stream:
        stream.write("\n[hooks.state."+json.dumps(registered["key"])+"]\ntrusted_hash="+json.dumps(registered["currentHash"])+"\n")
    try:
        call = subprocess.run([args.codex,"exec","--skip-git-repo-check","--sandbox","read-only","--json",
                               "Run the local fixture command"],stdin=subprocess.DEVNULL,capture_output=True,
                              text=True,env=env,cwd=workdir,timeout=22)
    except subprocess.TimeoutExpired as exc:
        (root/"exec.stdout").write_bytes(exc.stdout or b"")
        (root/"exec.stderr").write_bytes(exc.stderr or b"")
        print(json.dumps({"fixture":str(root),"timeout":True,"mock_requests":len(sent)}))
        return 1
    # Keep the fixture credential in this process; Windows production reads
    # CurrentUser registry credentials which this isolated probe never changes.
    import runpy
    import time
    h = runpy.run_path(str(hook))
    h["_rpc"].__globals__["_credential"] = lambda c: "fixture-only"
    h["flush_ready"](root/"experience-deliveries",json.loads((root/"client.json").read_text()),"codex",time.monotonic()+2)
    service.shutdown()
    observed = root/"observed.json"
    print(json.dumps({"fixture":str(root),"exit":call.returncode,"mock_requests":len(sent),
                      "synthetic_mcp":memory_requests, "model_saw_note":any(consumed),
                      "native_event":json.loads(observed.read_text()) if observed.exists() else None}))
    (root/"exec.stdout").write_text(call.stdout,encoding="utf-8")
    (root/"exec.stderr").write_text(call.stderr,encoding="utf-8")
    return 0 if (observed.exists() and json.loads(observed.read_text())["matched"]
                 and memory_requests == ["experience_recall","experience_delivery_confirm"] and any(consumed)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
