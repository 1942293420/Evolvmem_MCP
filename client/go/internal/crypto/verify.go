package crypto

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strings"
)

// TrustedPublicKeys maps 16-char SHA-256 key_id -> base64 raw 32-byte Ed25519 public key.
var TrustedPublicKeys = map[string]string{
	"035f8e9c40288170": "rH/LJ4DfZzkEVq9XYofdhgWKfCYE+zkQs3k+ACfBsxg=",
	"4c91a6621c95b599": "eUwkjAiMOy9EEzS/fXvUql9QsjD2uRyZxWKHoujiaGc=",
}

var versionRe = regexp.MustCompile(`^[A-Za-z0-9._-]{1,64}$`)

type ManifestEnvelope struct {
	SchemaVersion    int                          `json:"schema_version"`
	Version          string                       `json:"version"`
	Channel          string                       `json:"channel,omitempty"`
	PinnedVersion    string                       `json:"pinned_version,omitempty"`
	Halted           bool                         `json:"halted"`
	RollbackTo       string                       `json:"rollback_to,omitempty"`
	RolloutPercent   int                          `json:"rollout_percent"`
	RolloutEligible  bool                         `json:"rollout_eligible"`
	ZipPath          string                       `json:"zip_path,omitempty"`
	ReleaseZipPath   string                       `json:"release_zip_path,omitempty"`
	TLSUrl           string                       `json:"tls_url,omitempty"`
	SignatureAlg     string                       `json:"signature_alg"`
	PublicKeyID      string                       `json:"public_key_id"`
	SignedPayloadB64 string                       `json:"signed_payload_b64"`
	SignatureB64     string                       `json:"signature_b64"`
	AgentMigration   *AgentMigrationPolicy        `json:"agent_migration,omitempty"`
	Platforms        map[string]PlatformArtifact  `json:"platforms,omitempty"`
}

type AgentMigrationPolicy struct {
	Enabled    bool   `json:"enabled"`
	MinVersion string `json:"min_version,omitempty"`
}

type SignedFileEntry struct {
	SHA256   string `json:"sha256"`
	Bytes    int64  `json:"bytes"`
	ZipEntry string `json:"zip_entry"`
}

type PlatformArtifact struct {
	ArtifactPath string `json:"artifact_path"`
	SHA256       string `json:"sha256"`
	Bytes        int64  `json:"bytes"`
	Format       string `json:"format"`
}

type SignedPayload struct {
	SchemaVersion int                         `json:"schema_version"`
	Version       string                      `json:"version"`
	CreatedUTC    string                      `json:"created_utc"`
	GitCommit     string                      `json:"git_commit"`
	ZipSHA256     string                      `json:"zip_sha256"`
	ZipBytes      int64                       `json:"zip_bytes"`
	BundleSHA256  string                      `json:"bundle_sha256"`
	Files         map[string]SignedFileEntry  `json:"files"`
	Platforms     map[string]PlatformArtifact `json:"platforms,omitempty"`
}

func loadTrustedKeys() (map[string]string, error) {
	if raw := strings.TrimSpace(os.Getenv("EVOLVMEM_AGENT_TEST_PUBKEYS_JSON")); raw != "" {
		var m map[string]string
		if err := json.Unmarshal([]byte(raw), &m); err != nil || len(m) == 0 {
			return nil, errors.New("invalid_test_pubkeys_override")
		}
		return m, nil
	}
	return TrustedPublicKeys, nil
}

// VerifyManifest verifies the Ed25519 signature over signed_payload_b64 and optional artifact bytes.
func VerifyManifest(doc *ManifestEnvelope) (*SignedPayload, error) {
	if doc == nil {
		return nil, errors.New("nil_manifest")
	}
	if !strings.EqualFold(strings.TrimSpace(doc.SignatureAlg), "ed25519") {
		return nil, errors.New("unsupported_signature_alg")
	}
	keys, err := loadTrustedKeys()
	if err != nil {
		return nil, err
	}
	pubB64, ok := keys[strings.TrimSpace(doc.PublicKeyID)]
	if !ok || pubB64 == "" {
		return nil, fmt.Errorf("untrusted_public_key_id:%s", doc.PublicKeyID)
	}
	pubBytes, err := base64.StdEncoding.DecodeString(pubB64)
	if err != nil || len(pubBytes) != ed25519.PublicKeySize {
		return nil, errors.New("invalid_public_key")
	}
	payloadBytes, err := base64.StdEncoding.DecodeString(doc.SignedPayloadB64)
	if err != nil {
		return nil, errors.New("invalid_signed_payload_b64")
	}
	sigBytes, err := base64.StdEncoding.DecodeString(doc.SignatureB64)
	if err != nil || len(sigBytes) != ed25519.SignatureSize {
		return nil, errors.New("invalid_signature_b64")
	}
	if !ed25519.Verify(ed25519.PublicKey(pubBytes), payloadBytes, sigBytes) {
		return nil, errors.New("invalid_release_signature")
	}
	var payload SignedPayload
	if err := json.Unmarshal(payloadBytes, &payload); err != nil {
		return nil, errors.New("invalid_signed_payload_json")
	}
	if !versionRe.MatchString(payload.Version) {
		return nil, errors.New("invalid_signed_payload_version")
	}
	return &payload, nil
}

// VerifyBytesSHA256 verifies exact byte length and lowercase hex SHA-256 digest.
func VerifyBytesSHA256(data []byte, expectedSHA string, expectedLen int64) error {
	if expectedLen >= 0 && int64(len(data)) != expectedLen {
		return fmt.Errorf("artifact_size_mismatch:got=%d,want=%d", len(data), expectedLen)
	}
	sum := sha256.Sum256(data)
	got := hex.EncodeToString(sum[:])
	if !strings.EqualFold(got, strings.TrimSpace(expectedSHA)) {
		return fmt.Errorf("artifact_sha256_mismatch:got=%s,want=%s", got, expectedSHA)
	}
	return nil
}
