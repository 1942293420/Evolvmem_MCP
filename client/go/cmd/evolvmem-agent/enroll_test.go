package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

func TestRunEnrollCLI_ApproveFlow(t *testing.T) {
	base := t.TempDir()
	clientHome := filepath.Join(base, "client-home")
	prof := filepath.Join(base, "profile")
	t.Setenv("HOME", prof)
	t.Setenv("USERPROFILE", prof)

	var pollCount atomic.Int32
	var srvURL string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/agent/enroll/start":
			var body map[string]any
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				w.WriteHeader(http.StatusBadRequest)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"device_code":      "dev-code-xyz",
				"user_code":        "ABCD-2345",
				"verification_uri": srvURL + "/v2/?enroll=ABCD-2345",
				"expires_in":       600,
				"interval":         1,
			})
		case "/agent/enroll/poll":
			n := pollCount.Add(1)
			if n <= 2 {
				_ = json.NewEncoder(w).Encode(map[string]any{"status": "authorization_pending"})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"status":        "approved",
				"token":         "tok-device-bound-secret-999",
				"expected_user": "uuid-colleague-123",
				"mcp_url":       srvURL + "/mcp",
				"user_id":       "alice",
				"device_id":     "win-test",
			})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()
	srvURL = srv.URL

	origInstall := enrollInstallFn
	origWait := enrollWaitAuthFn
	defer func() {
		enrollInstallFn = origInstall
		enrollWaitAuthFn = origWait
	}()

	enrollWaitAuthFn = func(_ context.Context, _ *config.Config, _ *config.ServerPolicy, _ string) error {
		return nil
	}
	var gotArgs []string
	enrollInstallFn = func(_ string, installArgs []string, mc *mcp.Client) int {
		gotArgs = append([]string(nil), installArgs...)
		if mc == nil || mc.Token != "tok-device-bound-secret-999" {
			t.Fatalf("expected mcp client with approved token")
		}
		return 0
	}

	code := runEnrollCLI(clientHome, []string{
		"--server", srv.URL,
		"--no-browser",
		"--no-pause",
		"--no-start",
		"--no-autostart",
		"--skip-self-test",
	}, true)
	if code != 0 {
		t.Fatalf("expected enroll exit 0, got %d", code)
	}

	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		t.Fatalf("LoadConfig failed: %v", err)
	}
	if cfg.URL != srv.URL+"/mcp" || cfg.ExpectedUser != "uuid-colleague-123" || cfg.DeviceID == "" {
		t.Fatalf("unexpected saved config: %+v", cfg)
	}
	tok, terr := platform.LoadToken(clientHome, cfg.ExpectedUser, "")
	if terr != nil || tok != "tok-device-bound-secret-999" {
		t.Fatalf("expected saved token, got %q err=%v", tok, terr)
	}
	joined := strings.Join(gotArgs, " ")
	for _, want := range []string{"--no-start", "--no-autostart", "--skip-self-test"} {
		if !strings.Contains(joined, want) {
			t.Fatalf("missing pass-through arg %s in %q", want, joined)
		}
	}
}

func TestRunEnrollCLI_DeniedLeavesNoArtifacts(t *testing.T) {
	base := t.TempDir()
	clientHome := filepath.Join(base, "client-home")
	prof := filepath.Join(base, "profile")
	t.Setenv("HOME", prof)
	t.Setenv("USERPROFILE", prof)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/agent/enroll/start":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"device_code":      "dev-deny-1",
				"user_code":        "WXYZ-6789",
				"verification_uri": "http://127.0.0.1/v2/?enroll=WXYZ-6789",
				"expires_in":       600,
				"interval":         1,
			})
		case "/agent/enroll/poll":
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "access_denied"})
		}
	}))
	defer srv.Close()

	code := runEnrollCLI(clientHome, []string{"--server", srv.URL, "--no-browser", "--no-pause"}, false)
	if code != 1 {
		t.Fatalf("expected denied exit 1, got %d", code)
	}
	if _, err := config.LoadConfig(clientHome); err == nil {
		t.Fatalf("expected no config.json written on denial")
	}
}
