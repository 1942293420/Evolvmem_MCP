package updater

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	"evolvmem/agent/internal/config"
	emcrypto "evolvmem/agent/internal/crypto"
	"evolvmem/agent/internal/mcp"
)

func TestCheckAndStageSignedArtifact(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	pubHash := sha256.Sum256(pub)
	kid := hex.EncodeToString(pubHash[:])[:16]
	t.Setenv("EVOLVMEM_AGENT_TEST_PUBKEYS_JSON", `{"`+kid+`":"`+base64.StdEncoding.EncodeToString(pub)+`"}`)

	// Build an archive containing a harmless stub script/binary that passes `version`.
	var artBuf bytes.Buffer
	artPath := "/agent/releases/2.0.1-test/agent-" + PlatformKey()
	scriptBody := []byte("#!/bin/sh\necho 2.0.1-test\n")
	if runtime.GOOS == "windows" {
		artPath += ".zip"
		zw := zip.NewWriter(&artBuf)
		w, _ := zw.Create(AgentBinaryName())
		_, _ = w.Write([]byte("not-tested-on-win"))
		_ = zw.Close()
		t.Skip("POSIX shell stub used for smoke test on Linux")
	} else {
		artPath += ".tar.gz"
		gw := gzip.NewWriter(&artBuf)
		tw := tar.NewWriter(gw)
		_ = tw.WriteHeader(&tar.Header{Name: AgentBinaryName(), Mode: 0o755, Size: int64(len(scriptBody))})
		_, _ = tw.Write(scriptBody)
		_ = tw.Close()
		_ = gw.Close()
	}

	artBytes := artBuf.Bytes()
	artSum := sha256.Sum256(artBytes)
	artMeta := emcrypto.PlatformArtifact{
		ArtifactPath: artPath,
		SHA256:       hex.EncodeToString(artSum[:]),
		Bytes:        int64(len(artBytes)),
		Format:       "tar.gz",
	}
	payload := emcrypto.SignedPayload{
		SchemaVersion: 1,
		Version:       "2.0.1-test",
		ZipSHA256:     artMeta.SHA256,
		ZipBytes:      artMeta.Bytes,
		Files:         map[string]emcrypto.SignedFileEntry{"evolvmem-codex.ps1": {SHA256: artMeta.SHA256, Bytes: 1, ZipEntry: "a"}},
		Platforms:     map[string]emcrypto.PlatformArtifact{PlatformKey(): artMeta},
	}
	pBytes, _ := json.Marshal(payload)
	sig := ed25519.Sign(priv, pBytes)
	env := emcrypto.ManifestEnvelope{
		SchemaVersion:    1,
		Version:          "2.0.1-test",
		RolloutEligible:  true,
		SignatureAlg:     "ed25519",
		PublicKeyID:      kid,
		SignedPayloadB64: base64.StdEncoding.EncodeToString(pBytes),
		SignatureB64:     base64.StdEncoding.EncodeToString(sig),
		Platforms:        payload.Platforms,
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/agent/manifest":
			_ = json.NewEncoder(w).Encode(&env)
		case artPath:
			_, _ = w.Write(artBytes)
		default:
			w.WriteHeader(404)
		}
	}))
	defer srv.Close()

	home := t.TempDir()
	cfg := &config.Config{URL: srv.URL, ExpectedUser: "u1", DeviceID: "d1"}
	cfg.ApplyDefaults()
	client := mcp.NewClient(cfg, &config.ServerPolicy{}, "tok", 0)

	ver, staged, code, err := CheckAndStage(context.Background(), home, "2.0.0-old", client)
	if err != nil || !staged || ver != "2.0.1-test" || code != "staged_for_restart" {
		t.Fatalf("CheckAndStage failed: ver=%s staged=%v code=%s err=%v", ver, staged, code, err)
	}
	if _, err := os.Stat(filepath.Join(VersionDir(home, "2.0.1-test"), AgentBinaryName())); err != nil {
		t.Fatalf("staged binary missing: %v", err)
	}
	var ptr BootstrapPointer
	if err := config.ReadJSONFile(PointerPath(home), &ptr); err != nil || ptr.CurrentVersion != "2.0.1-test" || ptr.PreviousVersion != "2.0.0-old" || ptr.PendingVersion != "2.0.1-test" {
		t.Fatalf("unexpected pointer: %+v err=%v", ptr, err)
	}
}

func TestSyncRootBinaries(t *testing.T) {
	home := t.TempDir()
	verDir := filepath.Join(home, "versions", "2.0.6")
	if err := os.MkdirAll(verDir, 0o755); err != nil {
		t.Fatal(err)
	}

	trayBytes := []byte("tray-v2.0.6")
	bootBytes := []byte("boot-v2.0.6")
	if err := os.WriteFile(filepath.Join(verDir, "evolvmem-tray.exe"), trayBytes, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(verDir, "evolvmem-bootstrap.exe"), bootBytes, 0o755); err != nil {
		t.Fatal(err)
	}
	// Existing older tray binary and stale .old file in root
	if err := os.WriteFile(filepath.Join(home, "evolvmem-tray.exe"), []byte("tray-old"), 0o755); err != nil {
		t.Fatal(err)
	}
	staleOld := filepath.Join(home, "evolvmem-tray.exe.old.12345")
	if err := os.WriteFile(staleOld, []byte("stale"), 0o600); err != nil {
		t.Fatal(err)
	}

	names := []string{"evolvmem-tray.exe", "evolvmem-bootstrap.exe", "missing.exe"}
	updated, err := SyncRootBinaries(home, verDir, names)
	if err != nil {
		t.Fatalf("SyncRootBinaries failed: %v", err)
	}
	if len(updated) != 2 {
		t.Fatalf("expected 2 updated binaries, got %v", updated)
	}
	if _, err := os.Stat(staleOld); !os.IsNotExist(err) {
		t.Fatalf("expected stale old file removed, err=%v", err)
	}
	gotTray, err := os.ReadFile(filepath.Join(home, "evolvmem-tray.exe"))
	if err != nil || !bytes.Equal(gotTray, trayBytes) {
		t.Fatalf("unexpected tray bytes: %q err=%v", gotTray, err)
	}
	gotBoot, err := os.ReadFile(filepath.Join(home, "evolvmem-bootstrap.exe"))
	if err != nil || !bytes.Equal(gotBoot, bootBytes) {
		t.Fatalf("unexpected bootstrap bytes: %q err=%v", gotBoot, err)
	}

	// Second call must be idempotent (0 updates)
	updated2, err := SyncRootBinaries(home, verDir, names)
	if err != nil {
		t.Fatalf("second SyncRootBinaries failed: %v", err)
	}
	if len(updated2) != 0 {
		t.Fatalf("expected 0 updates on identical binaries, got %v", updated2)
	}
}

func TestPruneVersions(t *testing.T) {
	home := t.TempDir()
	vRoot := filepath.Join(home, "versions")
	names := []string{"v1", "v2", "v3", "v4", "v5", "v6.staging"}
	now := time.Now()
	for i, name := range names {
		dir := filepath.Join(vRoot, name)
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		_ = os.WriteFile(filepath.Join(dir, "dummy"), []byte("x"), 0o644)
		mt := now.Add(time.Duration(i-len(names)) * time.Hour)
		_ = os.Chtimes(dir, mt, mt)
	}

	// Pinned: v1, v5. keepNewest=2 protects v5 and v4 (since v6.staging is ignored).
	// Expected removed: v2, v3.
	removed, err := PruneVersions(home, []string{"v1", "v5"}, 2)
	if err != nil {
		t.Fatalf("PruneVersions failed: %v", err)
	}
	if len(removed) != 2 {
		t.Fatalf("expected 2 removed dirs, got %v", removed)
	}
	for _, mustExist := range []string{"v1", "v4", "v5", "v6.staging"} {
		if _, serr := os.Stat(filepath.Join(vRoot, mustExist)); serr != nil {
			t.Fatalf("expected %s to remain: %v", mustExist, serr)
		}
	}
	for _, mustGone := range []string{"v2", "v3"} {
		if _, serr := os.Stat(filepath.Join(vRoot, mustGone)); !os.IsNotExist(serr) {
			t.Fatalf("expected %s to be pruned, err=%v", mustGone, serr)
		}
	}
}
