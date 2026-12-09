package status

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/hooks"
	"evolvmem/agent/internal/platform"
)

func TestCollectLocalAndProbeServer(t *testing.T) {
	base := t.TempDir()
	clientHome := filepath.Join(base, "client-home")
	prof := filepath.Join(base, "profile")
	t.Setenv("HOME", prof)
	t.Setenv("USERPROFILE", prof)

	var srvURL string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if budget := r.Header.Get("X-EvolvMem-Recall-Budget-Ms"); budget != "" {
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte(`{"error": "invalid_recall_budget"}`))
			return
		}
		var req map[string]any
		_ = json.NewDecoder(r.Body).Decode(&req)
		w.Header().Set("Content-Type", "application/json")
		inner, _ := json.Marshal(map[string]any{
			"available":          true,
			"backend":            "postgres",
			"active_memories":    1234,
			"session_archives":   56,
			"authenticated_user": "uuid-u1",
		})
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"id":      req["id"],
			"result": map[string]any{
				"isError": false,
				"content": []map[string]any{{"type": "text", "text": string(inner)}},
			},
		})
	}))
	defer srv.Close()
	srvURL = srv.URL

	agyRoot := filepath.Join(prof, ".gemini", "antigravity")
	agyCfgRoot := filepath.Join(prof, ".gemini", "config")
	codexRoot := filepath.Join(prof, ".codex")
	_ = os.MkdirAll(agyRoot, 0o755)
	_ = os.MkdirAll(codexRoot, 0o755)
	_ = os.WriteFile(filepath.Join(codexRoot, "config.toml"), []byte("[mcp_servers.evolvmem]\nurl = \"http://192.168.1.135:9378/mcp\"\n"), 0o600)

	bootExe := filepath.Join(clientHome, "evolvmem-bootstrap")
	if _, err := hooks.EnsureAntigravityPlugin(agyCfgRoot, bootExe, "2.0.17-test", true); err != nil {
		t.Fatal(err)
	}
	if _, err := hooks.RepairCodexConfig(codexRoot, bootExe); err != nil {
		t.Fatal(err)
	}

	preferHTTP := false
	cfg := &config.Config{
		Version:               1,
		URL:                   srvURL,
		ExpectedUser:          "uuid-u1",
		DeviceID:              "win-test-dev",
		ReleaseChannel:        "stable",
		PreferHTTPS:           &preferHTTP,
		CodexRoot:             codexRoot,
		AntigravityRoot:       agyRoot,
		AntigravityConfigRoot: agyCfgRoot,
	}
	cfg.ApplyDefaults()
	if err := config.WriteJSONAtomic(config.ConfigPath(clientHome), cfg); err != nil {
		t.Fatal(err)
	}
	if err := platform.SaveToken(clientHome, cfg.ExpectedUser, "tok-status-test"); err != nil {
		t.Fatal(err)
	}

	proxies := []platform.MCPProxyProcess{
		{PID: 4242, Agent: "antigravity", Version: "2.0.17-test"},
	}
	snap := CollectLocal(clientHome, proxies)
	if !snap.HasConfig || !snap.HasToken {
		t.Fatalf("expected config and token present: %+v", snap)
	}
	if len(snap.Agents) < 2 {
		t.Fatalf("expected agent statuses, got %d", len(snap.Agents))
	}
	if snap.Agents[0].AgentKey != "antigravity" || snap.Agents[0].State != "connected" || snap.Agents[0].ProxyPID != 4242 {
		t.Fatalf("unexpected antigravity status: %+v", snap.Agents[0])
	}
	if snap.Agents[1].AgentKey != "codex" || snap.Agents[1].State != "connected" || snap.Agents[1].MCPMode != "http-direct" {
		t.Fatalf("unexpected codex status: %+v", snap.Agents[1])
	}

	probe := ProbeServer(context.Background(), clientHome)
	if !probe.Online || probe.ActiveMemories != 1234 || probe.SessionArchives != 56 || probe.Backend != "postgres" {
		t.Fatalf("unexpected server probe: %+v", probe)
	}
	if !strings.HasSuffix(probe.WebURL, ":9377") {
		t.Fatalf("expected :9377 web console URL, got %q", probe.WebURL)
	}

	// Verify DSH cordis.patch.yml and Kimi Code ~/.kimi-code/mcp.json detection + upgrade flow
	dshRoot := filepath.Join(prof, ".dsh")
	_ = os.MkdirAll(filepath.Join(dshRoot, "profiles", "desktop"), 0o755)
	_ = os.WriteFile(filepath.Join(dshRoot, "profiles", "desktop", "cordis.patch.yml"), []byte("- insert:\n    - id: mcp-evolvmem\n      name: '@deepseek-ai/dsh-mcp-client'\n      config:\n        serverName: evolvmem\n        transport: streamable-http\n        url: http://192.168.1.135:9378/mcp\n"), 0o600)

	kimiRoot := filepath.Join(prof, ".kimi-code")
	_ = os.MkdirAll(kimiRoot, 0o755)
	_ = os.WriteFile(filepath.Join(kimiRoot, "mcp.json"), []byte(`{"mcpServers":{"evolvmem":{"transport":"http","url":"http://192.168.1.135:9378/mcp","headers":{"X-EvolvMem-Expected-User":"legacy-name"}}}}`), 0o600)

	snapWarn := CollectLocal(clientHome, nil)
	if snapWarn.Agents[3].AgentKey != "dsh" || snapWarn.Agents[3].State != "warning" {
		t.Fatalf("expected legacy DSH http config to report warning, got %+v", snapWarn.Agents[3])
	}
	if snapWarn.Agents[4].AgentKey != "kimi" || snapWarn.Agents[4].State != "warning" {
		t.Fatalf("expected stale Kimi user header to report warning, got %+v", snapWarn.Agents[4])
	}

	if res := hooks.SetupAgent("dsh", cfg, bootExe, "2.0.19-test"); !res.OK {
		t.Fatalf("dsh setup failed: %+v", res)
	}
	if res := hooks.SetupAgent("kimi", cfg, bootExe, "2.0.19-test"); !res.OK {
		t.Fatalf("kimi setup failed: %+v", res)
	}
	snapReady := CollectLocal(clientHome, []platform.MCPProxyProcess{
		{PID: 5151, Agent: "dsh", Version: "2.0.19-test"},
		{PID: 6161, Agent: "kimi", Version: "2.0.19-test"},
	})
	if snapReady.Agents[3].State != "connected" || snapReady.Agents[3].ProxyPID != 5151 {
		t.Fatalf("expected DSH connected via mcp-proxy, got %+v", snapReady.Agents[3])
	}
	if snapReady.Agents[4].State != "connected" || snapReady.Agents[4].ProxyPID != 6161 {
		t.Fatalf("expected Kimi Code connected via mcp-proxy, got %+v", snapReady.Agents[4])
	}
}
