package config

import (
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
