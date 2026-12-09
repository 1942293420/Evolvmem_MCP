package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/hooks"
	"evolvmem/agent/internal/platform"
)

func TestCompactErrorCodesDedupAndCap(t *testing.T) {
	var raw []string
	for i := 0; i < 600; i++ {
		raw = append(raw, "upload_metadata_conflict: upload_metadata_conflict")
	}
	for i := 0; i < 150; i++ {
		raw = append(raw, "archive_base_unavailable: archive_base_unavailable")
	}
	for i := 0; i < 50; i++ {
		raw = append(raw, fmt.Sprintf("unique_error_%02d_very_long_detail_padding_0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", i))
	}
	out := compactErrorCodes(raw, 20)
	if len(out) > 21 {
		t.Fatalf("expected at most 21 entries, got %d", len(out))
	}
	if out[0] != "upload_metadata_conflict: upload_metadata_conflict (x600)" {
		t.Fatalf("unexpected top compacted error: %q", out[0])
	}
	if out[1] != "archive_base_unavailable: archive_base_unavailable (x150)" {
		t.Fatalf("unexpected second compacted error: %q", out[1])
	}
	b, err := json.Marshal(out)
	if err != nil {
		t.Fatal(err)
	}
	if len(b) >= 4096 {
		t.Fatalf("compacted error_codes JSON too large: %d bytes", len(b))
	}
}

func TestBuildInstallConfigFreshAndExisting(t *testing.T) {
	if _, err := buildInstallConfig(nil, "", "u1", "", ""); err == nil {
		t.Fatal("expected error when URL missing")
	}
	if _, err := buildInstallConfig(nil, "http://192.168.1.135:9378/mcp", "", "", ""); err == nil {
		t.Fatal("expected error when ExpectedUser missing")
	}

	fresh, err := buildInstallConfig(nil, "http://192.168.1.135:9378/mcp", "alice", "", "")
	if err != nil {
		t.Fatalf("fresh buildInstallConfig failed: %v", err)
	}
	if !strings.HasPrefix(fresh.DeviceID, "win-") || len(fresh.DeviceID) != 40 {
		t.Fatalf("unexpected generated device_id: %q", fresh.DeviceID)
	}
	if fresh.ReleaseChannel != "stable" {
		t.Fatalf("expected default stable channel, got %q", fresh.ReleaseChannel)
	}

	existing := &config.Config{
		Version:        1,
		URL:            "http://old:9378/mcp",
		ExpectedUser:   "bob",
		DeviceID:       "win-keep-me",
		ReleaseChannel: "canary",
	}
	merged, err := buildInstallConfig(existing, "", "", "", "")
	if err != nil {
		t.Fatalf("existing buildInstallConfig failed: %v", err)
	}
	if merged.DeviceID != "win-keep-me" || merged.ReleaseChannel != "canary" || merged.URL != "http://old:9378/mcp" {
		t.Fatalf("unexpected merged config: %+v", merged)
	}

	updated, err := buildInstallConfig(existing, "http://new:9378/mcp", "carol", "win-override", "early")
	if err != nil {
		t.Fatalf("override buildInstallConfig failed: %v", err)
	}
	if updated.URL != "http://new:9378/mcp" || updated.ExpectedUser != "carol" || updated.DeviceID != "win-override" || updated.ReleaseChannel != "early" {
		t.Fatalf("unexpected overridden config: %+v", updated)
	}
}

func TestReadFirstTokenLineStripsBOM(t *testing.T) {
	got, err := readFirstTokenLine(strings.NewReader("\xef\xbb\xbfdummy-token-for-test\r\n"))
	if err != nil {
		t.Fatalf("readFirstTokenLine(BOM) failed: %v", err)
	}
	if got != "dummy-token-for-test" {
		t.Fatalf("expected dummy-token-for-test, got %q", got)
	}

	got2, err := readFirstTokenLine(strings.NewReader("\r\n\xef\xbb\xbf\r\nabc\r\n"))
	if err != nil {
		t.Fatalf("readFirstTokenLine(empty BOM line then abc) failed: %v", err)
	}
	if got2 != "abc" {
		t.Fatalf("expected abc, got %q", got2)
	}
}

func TestRunUninstallCLI(t *testing.T) {
	base := t.TempDir()
	clientHome := filepath.Join(base, "client-home")
	profDir := filepath.Join(base, "profile")
	t.Setenv("HOME", profDir)
	t.Setenv("USERPROFILE", profDir)

	if err := os.MkdirAll(clientHome, 0o755); err != nil {
		t.Fatal(err)
	}
	codexDir := filepath.Join(profDir, ".codex")
	if err := os.MkdirAll(codexDir, 0o755); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(filepath.Join(codexDir, "hooks.json"), []byte(`{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"echo keep-custom"}]}]}}`), 0o600)
	_ = os.WriteFile(filepath.Join(codexDir, "AGENTS.md"), []byte("# Custom\nKeep this rule.\n"), 0o644)

	cfg := &config.Config{
		URL:          "http://192.168.1.135:9378/mcp",
		ExpectedUser: "uninstall-test-user",
		CodexRoot:    codexDir,
	}
	cfg.ApplyDefaults()
	if err := config.WriteJSONAtomic(config.ConfigPath(clientHome), cfg); err != nil {
		t.Fatal(err)
	}
	if err := platform.SaveToken(clientHome, cfg.ExpectedUser, "tok-uninstall-test"); err != nil {
		t.Fatal(err)
	}
	bootExe := filepath.Join(clientHome, "evolvmem-bootstrap")
	if _, err := hooks.RepairCodexConfig(codexDir, bootExe); err != nil {
		t.Fatal(err)
	}
	agyRoot := filepath.Join(profDir, ".gemini", "config")
	if _, err := hooks.EnsureAntigravityPlugin(agyRoot, bootExe, "2.0.14-test", true); err != nil {
		t.Fatal(err)
	}

	code := runUninstallCLI(clientHome, []string{"--no-stop", "--no-autostart", "--purge"})
	if code != 0 {
		t.Fatalf("runUninstallCLI failed with code %d", code)
	}
	if _, err := os.Stat(filepath.Join(agyRoot, "plugins", "evolvmem")); !os.IsNotExist(err) {
		t.Fatalf("expected antigravity plugin removed")
	}
	rawHooks, _ := os.ReadFile(filepath.Join(codexDir, "hooks.json"))
	if !strings.Contains(string(rawHooks), "keep-custom") || strings.Contains(string(rawHooks), "evolvmem-bootstrap") {
		t.Fatalf("unexpected codex hooks.json after uninstall: %s", string(rawHooks))
	}
	rawAgents, _ := os.ReadFile(filepath.Join(codexDir, "AGENTS.md"))
	if !strings.Contains(string(rawAgents), "Keep this rule.") || strings.Contains(string(rawAgents), hooks.AgentsBlockMarker) {
		t.Fatalf("unexpected codex AGENTS.md after uninstall: %s", string(rawAgents))
	}
	if _, err := platform.LoadToken(clientHome, cfg.ExpectedUser, ""); err == nil {
		t.Fatalf("expected token deleted")
	}
	if _, err := os.Stat(clientHome); !os.IsNotExist(err) {
		t.Fatalf("expected purged clientHome removed")
	}
}

func TestCopyFileVerified_SkipsIdenticalAndReplacesChanged(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "src.exe")
	dst := filepath.Join(dir, "dst.exe")

	if err := os.WriteFile(src, []byte("payload-v1"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := copyFileVerified(src, dst); err != nil {
		t.Fatalf("initial copy failed: %v", err)
	}

	// Second call with identical content must succeed as no-op without modifying dst.
	if err := copyFileVerified(src, dst); err != nil {
		t.Fatalf("identical copy failed: %v", err)
	}
	got, err := os.ReadFile(dst)
	if err != nil || string(got) != "payload-v1" {
		t.Fatalf("unexpected dst content: %q err=%v", string(got), err)
	}

	// Changed content replaces dst cleanly.
	if err := os.WriteFile(src, []byte("payload-v2"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := copyFileVerified(src, dst); err != nil {
		t.Fatalf("updated copy failed: %v", err)
	}
	got2, err := os.ReadFile(dst)
	if err != nil || string(got2) != "payload-v2" {
		t.Fatalf("unexpected updated dst content: %q err=%v", string(got2), err)
	}
}
