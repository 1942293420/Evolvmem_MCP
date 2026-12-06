package config

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestExclusionsAndPolicyFeatures(t *testing.T) {
	home := t.TempDir()
	pol := &ServerPolicy{
		PolicyVersion:      4,
		ExcludedSessionIDs: []string{"01a1e1f9*", "exact-id"},
		ExcludedWorkspaces: []string{home + "/SecretRepo"},
		ExcludedProjects:   []string{"priv-proj"},
		Collectors:         []string{"codex", "dsh"},
		Features: map[string]any{
			"upload_rate_limit_kbps": float64(512),
			"title_sync_enabled":     false,
			"upload_window_start":    "09:00",
			"upload_window_end":      "18:00",
		},
	}
	if err := SaveServerPolicy(home, pol); err != nil {
		t.Fatal(err)
	}
	loaded := LoadServerPolicy(home)
	if loaded.PolicyVersion != 4 || !CollectorEnabled(loaded, "dsh") || CollectorEnabled(loaded, "kimi") {
		t.Fatalf("unexpected loaded policy: %+v", loaded)
	}
	if FeatureBool(loaded, "title_sync_enabled", true) {
		t.Fatal("expected title_sync_enabled=false")
	}
	if FeatureInt(loaded, "upload_rate_limit_kbps", 0) != 512 {
		t.Fatal("expected rate limit 512")
	}

	cfg := &Config{Projects: map[string]string{home + "/SecretRepo": "myproj"}}
	if !IsSessionExcluded(cfg, loaded, "01a1e1f9-1234", home+"/Work", "work") {
		t.Fatal("expected prefix exclusion")
	}
	if !IsSessionExcluded(cfg, loaded, "exact-id", home+"/Work", "work") {
		t.Fatal("expected exact id exclusion")
	}
	if !IsSessionExcluded(cfg, loaded, "ok", home+"/SecretRepo/sub", "sub") {
		t.Fatal("expected workspace subdir exclusion")
	}
	if IsSessionExcluded(cfg, loaded, "ok", home+"/SecretRepoTwo", "other") {
		t.Fatal("sibling prefix must not match")
	}
	if !IsSessionExcluded(cfg, loaded, "ok", home+"/Other", "PRIV-PROJ") {
		t.Fatal("expected project exclusion")
	}

	inWin := time.Date(2026, 11, 28, 12, 0, 0, 0, time.Local)
	outWin := time.Date(2026, 11, 28, 22, 0, 0, 0, time.Local)
	if !WithinUploadWindow(loaded, inWin) || WithinUploadWindow(loaded, outWin) {
		t.Fatal("upload window check failed")
	}
}

func TestResolveProjectFromAnchor(t *testing.T) {
	root := t.TempDir()
	projDir := filepath.Join(root, "wb-俄罗斯API")
	childDir := filepath.Join(projDir, "sub", "deep")
	if err := os.MkdirAll(childDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(projDir, ".evolvmem.json"), []byte(`{"project":"wb-俄罗斯API"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg := &Config{Projects: map[string]string{}}
	if got := cfg.ResolveProject(childDir); got != "wb-俄罗斯API" {
		t.Fatalf("ResolveProject=%q want %q", got, "wb-俄罗斯API")
	}

	// Reject unsafe project names containing path traversal or slashes.
	badDir := filepath.Join(root, "bad")
	if err := os.MkdirAll(badDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(badDir, ".evolvmem.json"), []byte(`{"project":"../escape"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := cfg.ResolveProject(badDir); got != "" {
		t.Fatalf("expected empty project for invalid anchor, got %q", got)
	}

	// Single unambiguous child anchor resolves when opening a wrapper parent folder.
	wrapper := filepath.Join(root, "wrapper-single")
	childRepo := filepath.Join(wrapper, "local-ops")
	if err := os.MkdirAll(childRepo, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(childRepo, ".evolvmem.json"), []byte(`{"project":"local-ops"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := cfg.ResolveProject(wrapper); got != "local-ops" {
		t.Fatalf("single-child wrapper ResolveProject=%q want %q", got, "local-ops")
	}

	// Multiple child dirs with different anchors stay empty to avoid guessing.
	multi := filepath.Join(root, "wrapper-multi")
	for _, pair := range [][2]string{{"a", "proj-a"}, {"b", "proj-b"}} {
		dir := filepath.Join(multi, pair[0])
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, ".evolvmem.json"), []byte(`{"project":"`+pair[1]+`"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if got := cfg.ResolveProject(multi); got != "" {
		t.Fatalf("multi-child wrapper ResolveProject=%q want empty", got)
	}
}
