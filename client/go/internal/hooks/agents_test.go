package hooks

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"evolvmem/agent/internal/config"
)

func TestEnsureDSHMCPReplacesLegacyAndEmptyArray(t *testing.T) {
	base := t.TempDir()
	dshRoot := filepath.Join(base, ".dsh")
	desktopDir := filepath.Join(dshRoot, "profiles", "desktop")
	webDir := filepath.Join(dshRoot, "profiles", "web")
	_ = os.MkdirAll(desktopDir, 0o755)
	_ = os.MkdirAll(webDir, 0o755)

	legacyDesktop := `# header comment
- id: llm-deepseek
  name: "@deepseek-ai/dsh-llm-deepseek-api-key"
  config:
    baseURL: http://192.168.1.135:8000/v1

# --- EvolvMem MCP (LAN streamable-http) ---
- insert:
    - id: mcp-evolvmem
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: evolvmem
        transport: streamable-http
        url: http://192.168.1.135:9378/mcp
        headers:
          Authorization: !!js '` + "`Bearer secret`" + `'
        toolCallTimeoutMs: 120000
- id: ui-skin-maid-atelier
  disabled: false
`
	_ = os.WriteFile(filepath.Join(desktopDir, "cordis.patch.yml"), []byte(legacyDesktop), 0o600)
	_ = os.WriteFile(filepath.Join(webDir, "cordis.patch.yml"), []byte("# empty layer\n[]\n"), 0o600)

	bootExe := `C:\Users\Test\AppData\Local\EvolvMem\Codex\evolvmem-bootstrap.exe`
	res, err := EnsureDSHMCP(dshRoot, bootExe)
	if err != nil {
		t.Fatalf("EnsureDSHMCP failed: %v", err)
	}
	if !res.OK || !res.Changed || len(res.Targets) != 2 {
		t.Fatalf("unexpected result: %+v", res)
	}

	dRaw, _ := os.ReadFile(filepath.Join(desktopDir, "cordis.patch.yml"))
	dTxt := string(dRaw)
	if strings.Contains(dTxt, "streamable-http") || strings.Contains(dTxt, "Bearer secret") {
		t.Fatalf("legacy DSH HTTP block should have been removed:\n%s", dTxt)
	}
	if strings.Count(dTxt, "id: mcp-evolvmem") != 1 {
		t.Fatalf("expected exactly one mcp-evolvmem entry:\n%s", dTxt)
	}
	if !strings.Contains(dTxt, "ui-skin-maid-atelier") || !strings.Contains(dTxt, "llm-deepseek") {
		t.Fatalf("unrelated desktop entries should be preserved:\n%s", dTxt)
	}
	if !strings.Contains(dTxt, "transport: stdio") || !strings.Contains(dTxt, "C:/Users/Test/AppData/Local/EvolvMem/Codex/evolvmem-bootstrap.exe") {
		t.Fatalf("expected stdio bootstrap command with forward slashes:\n%s", dTxt)
	}

	wRaw, _ := os.ReadFile(filepath.Join(webDir, "cordis.patch.yml"))
	wTxt := string(wRaw)
	if strings.Contains(wTxt, "\n[]") || strings.HasPrefix(strings.TrimSpace(wTxt), "[]") {
		t.Fatalf("bare [] should be replaced in web cordis.patch.yml:\n%s", wTxt)
	}
	if !strings.Contains(wTxt, "id: mcp-evolvmem") {
		t.Fatalf("expected managed block in web profile:\n%s", wTxt)
	}

	// Second call must be idempotent (Changed == false)
	res2, err := EnsureDSHMCP(dshRoot, bootExe)
	if err != nil || res2.Changed {
		t.Fatalf("expected idempotent second run, got res=%+v err=%v", res2, err)
	}
}

func TestEnsureKimiAndClaudeAndCodexMCP(t *testing.T) {
	base := t.TempDir()
	t.Setenv("HOME", base)
	t.Setenv("USERPROFILE", base)

	kimiRoot := filepath.Join(base, ".kimi-code")
	_ = os.MkdirAll(kimiRoot, 0o755)
	_ = os.WriteFile(filepath.Join(kimiRoot, "mcp.json"), []byte(`{
  "mcpServers": {
    "evolvmem": {"transport": "http", "url": "http://192.168.1.135:9378/mcp", "headers": {"X-EvolvMem-Expected-User": "old-user"}},
    "rea": {"command": "npx", "args": ["-y", "rea-agents"]}
  }
}`), 0o600)

	_ = os.MkdirAll(filepath.Join(base, ".claude"), 0o755)
	_ = os.WriteFile(filepath.Join(base, ".claude.json"), []byte(`{"numStartups": 5}`), 0o600)

	codexRoot := filepath.Join(base, ".codex")
	_ = os.MkdirAll(codexRoot, 0o755)
	_ = os.WriteFile(filepath.Join(codexRoot, "config.toml"), []byte("model = \"gpt-5\"\n"), 0o600)

	cfg := &config.Config{CodexRoot: codexRoot}
	cfg.ApplyDefaults()
	bootExe := filepath.Join(base, "evolvmem-bootstrap")

	// ResolveKimiRoot should automatically pick ~/.kimi-code
	if got := cfg.ResolveKimiRoot(); got != kimiRoot {
		t.Fatalf("expected ResolveKimiRoot=%s, got %s", kimiRoot, got)
	}

	kr := SetupAgent("kimi", cfg, bootExe, "2.0.19")
	if !kr.OK || !kr.Changed {
		t.Fatalf("kimi setup failed: %+v", kr)
	}
	var kdoc map[string]any
	kraw, _ := os.ReadFile(filepath.Join(kimiRoot, "mcp.json"))
	_ = json.Unmarshal(kraw, &kdoc)
	kservers := kdoc["mcpServers"].(map[string]any)
	if _, ok := kservers["rea"]; !ok {
		t.Fatalf("existing kimi server 'rea' was lost")
	}
	ev := kservers["evolvmem"].(map[string]any)
	if ev["command"] != bootExe {
		t.Fatalf("expected evolvmem mcp-proxy command, got %+v", ev)
	}

	cr := SetupAgent("claude", cfg, bootExe, "2.0.19")
	if !cr.OK || !cr.Changed {
		t.Fatalf("claude setup failed: %+v", cr)
	}
	var cdoc map[string]any
	craw, _ := os.ReadFile(filepath.Join(base, ".claude.json"))
	_ = json.Unmarshal(craw, &cdoc)
	if cdoc["numStartups"].(float64) != 5 {
		t.Fatalf("existing .claude.json field was lost")
	}
	if _, ok := cdoc["mcpServers"].(map[string]any)["evolvmem"]; !ok {
		t.Fatalf("expected evolvmem in .claude.json")
	}

	cxr := SetupAgent("codex", cfg, bootExe, "2.0.19")
	if !cxr.OK || !cxr.Changed {
		t.Fatalf("codex setup failed: %+v", cxr)
	}
	tomlRaw, _ := os.ReadFile(filepath.Join(codexRoot, "config.toml"))
	if !strings.Contains(string(tomlRaw), "[mcp_servers.evolvmem]") || !strings.Contains(string(tomlRaw), "mcp-proxy") {
		t.Fatalf("expected codex mcp-proxy block in config.toml:\n%s", string(tomlRaw))
	}
}
