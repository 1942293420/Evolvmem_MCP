package crypto

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"testing"
)

func TestVerifyManifestAndTamperRejection(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	pubHash := sha256.Sum256(pub)
	kid := hex.EncodeToString(pubHash[:])[:16]
	t.Setenv("EVOLVMEM_AGENT_TEST_PUBKEYS_JSON", `{"`+kid+`":"`+base64.StdEncoding.EncodeToString(pub)+`"}`)

	zipBytes := []byte("PK-dummy-artifact-bytes")
	zipSum := sha256.Sum256(zipBytes)
	payload := SignedPayload{
		SchemaVersion: 1,
		Version:       "2.0.0-test.1",
		ZipSHA256:     hex.EncodeToString(zipSum[:]),
		ZipBytes:      int64(len(zipBytes)),
		Files: map[string]SignedFileEntry{
			"evolvmem-codex.ps1": {SHA256: hex.EncodeToString(zipSum[:]), Bytes: 12, ZipEntry: "a"},
		},
	}
	payloadBytes, _ := json.Marshal(payload)
	sig := ed25519.Sign(priv, payloadBytes)

	env := &ManifestEnvelope{
		SchemaVersion:    1,
		SignatureAlg:     "ed25519",
		PublicKeyID:      kid,
		SignedPayloadB64: base64.StdEncoding.EncodeToString(payloadBytes),
		SignatureB64:     base64.StdEncoding.EncodeToString(sig),
	}

	got, err := VerifyManifest(env)
	if err != nil || got.Version != "2.0.0-test.1" {
		t.Fatalf("expected valid manifest, got err=%v payload=%+v", err, got)
	}
	if err := VerifyBytesSHA256(zipBytes, got.ZipSHA256, got.ZipBytes); err != nil {
		t.Fatalf("expected valid artifact bytes: %v", err)
	}

	// Tamper payload
	badPayload := append([]byte(nil), payloadBytes...)
	badPayload[2] ^= 0x01
	envBadPayload := *env
	envBadPayload.SignedPayloadB64 = base64.StdEncoding.EncodeToString(badPayload)
	if _, err := VerifyManifest(&envBadPayload); err == nil {
		t.Fatal("expected tampered payload rejection")
	}

	// Tamper signature
	badSig := append([]byte(nil), sig...)
	badSig[5] ^= 0x01
	envBadSig := *env
	envBadSig.SignatureB64 = base64.StdEncoding.EncodeToString(badSig)
	if _, err := VerifyManifest(&envBadSig); err == nil {
		t.Fatal("expected tampered signature rejection")
	}

	// Untrusted key id
	envBadKid := *env
	envBadKid.PublicKeyID = "0000000000000000"
	if _, err := VerifyManifest(&envBadKid); err == nil {
		t.Fatal("expected untrusted key rejection")
	}

	// Corrupt artifact
	if err := VerifyBytesSHA256(append(zipBytes, 0x01), got.ZipSHA256, got.ZipBytes); err == nil {
		t.Fatal("expected artifact checksum mismatch")
	}
}
