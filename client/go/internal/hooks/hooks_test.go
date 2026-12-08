package hooks

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestPitfallErrorSignatureAndCodexRepair(t *testing.T) {
	sig1 := ErrorSignature(`Traceback: ModuleNotFoundError: No module named 'psycopg'`)
	sig2 := ErrorSignature(`Traceback: ModuleNotFoundError: No module named 'psycopg'`)
	if sig1 == "" || sig1 != sig2 || !strings.HasPrefix(sig1, "p1-module-") {
		t.Fatalf("unexpected module signature: %s vs %s", sig1, sig2)
	}
	if s := ErrorSignature("ENOENT: open '/secret/corp/file.txt'"); !strings.HasPrefix(s, "p1-code-") {
		t.Fatalf("unexpected enoent signature: %s", s)
	}
	if s := ErrorSignature("normal output without error"); s != "" {
		t.Fatalf("expected empty signature on clean text, got %s", s)
	}

	codexDir := t.TempDir()
	// Pre-seed custom hook & AGENTS rule that must be preserved!
	customHooks := `{
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "command": "powershell.exe evolvmem-codex.ps1 -Action session-start"}]},
      {"hooks": [{"type": "command", "command": "echo user-custom-hook"}]}
    ]
  }
}`
	_ = os.WriteFile(filepath.Join(codexDir, "hooks.json"), []byte(customHooks), 0o600)
	_ = os.WriteFile(filepath.Join(codexDir, "AGENTS.md"), []byte("# My Custom Rules\nAlways write tests.\n"), 0o644)

	changed, err := RepairCodexConfig(codexDir, `C:\EvolvMem\evolvmem-bootstrap.exe`)
	if err != nil || !changed {
		t.Fatalf("expected repair success & changed=true, got changed=%v err=%v", changed, err)
	}
	if CheckHooksHealth(codexDir) != "ok" {
		t.Fatalf("expected ok health after repair, got %s", CheckHooksHealth(codexDir))
	}
	rawHooks, _ := os.ReadFile(filepath.Join(codexDir, "hooks.json"))
	sHooks := string(rawHooks)
	if !strings.Contains(sHooks, "user-custom-hook") || strings.Contains(sHooks, "evolvmem-codex.ps1") || !strings.Contains(sHooks, "evolvmem-bootstrap.exe") {
		t.Fatalf("unexpected repaired hooks.json: %s", sHooks)
	}
	rawAgents, _ := os.ReadFile(filepath.Join(codexDir, "AGENTS.md"))
	if !strings.Contains(string(rawAgents), "Always write tests.") || !strings.Contains(string(rawAgents), "experience_feedback_report") {
		t.Fatalf("unexpected repaired AGENTS.md: %s", string(rawAgents))
	}
}

func TestClientHooksHealthAndCodexNoAutoMkdir(t *testing.T) {
	base := t.TempDir()
	missingCodex := filepath.Join(base, ".codex")
	agyRoot := filepath.Join(base, ".gemini", "config")
	bootExe := `C:\EvolvMem\evolvmem-bootstrap.exe`

	// RepairCodexConfig must not create ~/.codex for Antigravity-only users.
	changed, err := RepairCodexConfig(missingCodex, bootExe)
	if err != nil || changed {
		t.Fatalf("expected RepairCodexConfig no-op on missing dir, changed=%v err=%v", changed, err)
	}
	if _, serr := os.Stat(missingCodex); !os.IsNotExist(serr) {
		t.Fatalf("expected missing .codex not to be created")
	}

	// Both absent -> missing
	if st := ClientHooksHealth(missingCodex, agyRoot, bootExe); st != "missing" {
		t.Fatalf("expected missing, got %s", st)
	}

	// Only Antigravity present and valid -> ok
	if _, err := EnsureAntigravityPlugin(agyRoot, bootExe, "2.0.11", true); err != nil {
		t.Fatal(err)
	}
	if st := ClientHooksHealth(missingCodex, agyRoot, bootExe); st != "ok" {
		t.Fatalf("expected ok for Antigravity-only setup, got %s", st)
	}

	// Broken Antigravity config -> agy:invalid_plugin
	_ = os.WriteFile(filepath.Join(agyRoot, "plugins", "evolvmem", "hooks.json"), []byte(`{}`), 0o644)
	if st := ClientHooksHealth(missingCodex, agyRoot, bootExe); st != "agy:invalid_plugin" {
		t.Fatalf("expected agy:invalid_plugin, got %s", st)
	}
}

func TestRemoveCodexHooksPreservesUserContent(t *testing.T) {
	codexDir := t.TempDir()
	customHooks := `{
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "command": "powershell.exe evolvmem-codex.ps1 -Action session-start"}]},
      {"hooks": [{"type": "command", "command": "echo user-custom-hook"}]}
    ]
  }
}`
	_ = os.WriteFile(filepath.Join(codexDir, "hooks.json"), []byte(customHooks), 0o600)
	_ = os.WriteFile(filepath.Join(codexDir, "AGENTS.md"), []byte("# My Custom Rules\nAlways write tests.\n"), 0o644)

	if _, err := RepairCodexConfig(codexDir, `C:\EvolvMem\evolvmem-bootstrap.exe`); err != nil {
		t.Fatal(err)
	}

	removed, err := RemoveCodexHooks(codexDir)
	if err != nil || !removed {
		t.Fatalf("expected RemoveCodexHooks changed=true, got removed=%v err=%v", removed, err)
	}

	rawHooks, _ := os.ReadFile(filepath.Join(codexDir, "hooks.json"))
	sHooks := string(rawHooks)
	if !strings.Contains(sHooks, "user-custom-hook") || strings.Contains(sHooks, "evolvmem-bootstrap") || strings.Contains(sHooks, "evolvmem-codex.ps1") {
		t.Fatalf("unexpected cleaned hooks.json: %s", sHooks)
	}
	rawAgents, _ := os.ReadFile(filepath.Join(codexDir, "AGENTS.md"))
	sAgents := string(rawAgents)
	if !strings.Contains(sAgents, "Always write tests.") || strings.Contains(sAgents, AgentsBlockMarker) || strings.Contains(sAgents, "experience_feedback_report") {
		t.Fatalf("unexpected cleaned AGENTS.md: %s", sAgents)
	}
}
