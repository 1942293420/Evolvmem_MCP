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
