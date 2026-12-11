package hooks

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func TestCodexCommandShell(t *testing.T) {
	for _, tc := range []struct{ platform, exe, want string }{
		{"windows", `C:\EvolvMem\evolvmem-bootstrap.exe`, `& 'C:\EvolvMem\evolvmem-bootstrap.exe' hook session-start`},
		{"windows", "C:\\O'Brien $team & data\\bootstrap.exe", `& 'C:\O''Brien $team & data\bootstrap.exe' hook session-start`},
		{"linux", "/opt/evolvmem-bootstrap", "/opt/evolvmem-bootstrap hook session-start"},
		{"darwin", "/Applications/My App/bootstrap", `"/Applications/My App/bootstrap" hook session-start`},
	} {
		if got := hookCommandForOS(tc.platform, tc.exe, "session-start"); got != tc.want {
			t.Errorf("%s: got %q, want %q", tc.platform, got, tc.want)
		}
	}
}

func TestCodexRepairMigratesOnce(t *testing.T) {
	path := filepath.Join(t.TempDir(), "hooks.json")
	const exe = `C:\EvolvMem\evolvmem-bootstrap.exe`
	const old = `{"hooks":{"Stop":[{"hooks":[{"command":"echo keep"},{"command":"\"C:\\EvolvMem\\evolvmem-bootstrap.exe\" hook snapshot"}]}]}}`
	if err := os.WriteFile(path, []byte(old), 0600); err != nil {
		t.Fatal(err)
	}
	if changed, err := repairHooksJSON(path, exe); err != nil || !changed {
		t.Fatalf("migration: changed=%v err=%v", changed, err)
	}
	var doc struct {
		Hooks map[string][]struct{ Hooks []struct{ Command string } }
	}
	raw, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(raw, &doc) != nil {
		t.Fatalf("read repaired hooks: %v, %s", err, raw)
	}
	for event, action := range map[string]string{
		"SessionStart": "session-start", "UserPromptSubmit": "prompt-submit", "PostToolUse": "post-tool-use",
		"Stop": "snapshot", "PreCompact": "snapshot", "SessionEnd": "snapshot", "Interrupt": "snapshot",
	} {
		groups := doc.Hooks[event]
		if event == "Stop" {
			if len(groups) != 2 || len(groups[0].Hooks) != 1 || groups[0].Hooks[0].Command != "echo keep" {
				t.Fatalf("lost custom hook: %s", raw)
			}
			groups = groups[1:]
		}
		want := hookCommandForOS(runtime.GOOS, exe, action)
		if len(groups) != 1 || len(groups[0].Hooks) != 1 || groups[0].Hooks[0].Command != want {
			t.Fatalf("%s: got %+v, want %s", event, groups, want)
		}
	}
	if changed, err := repairHooksJSON(path, exe); err != nil || changed {
		t.Fatalf("repeat repair: changed=%v err=%v", changed, err)
	}
}

func TestCodexRepairPreservesUnreadableJSON(t *testing.T) {
	path := filepath.Join(t.TempDir(), "hooks.json")
	for _, raw := range []string{`{"hooks":`, "null"} {
		if err := os.WriteFile(path, []byte(raw), 0600); err != nil {
			t.Fatal(err)
		}
		if changed, err := repairHooksJSON(path, "bootstrap"); changed || err == nil {
			t.Fatalf("invalid config: changed=%v err=%v", changed, err)
		}
		if got, err := os.ReadFile(path); err != nil || string(got) != raw {
			t.Fatalf("invalid config was overwritten: %q, %v", got, err)
		}
	}
}
