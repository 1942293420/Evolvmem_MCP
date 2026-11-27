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
