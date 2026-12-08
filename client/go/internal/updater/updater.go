package updater

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
	emcrypto "evolvmem/agent/internal/crypto"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

const UpdateExitCode = 42

type BootstrapPointer struct {
	SchemaVersion   int    `json:"schema_version"`
	CurrentVersion  string `json:"current_version"`
	PreviousVersion string `json:"previous_version,omitempty"`
	PendingVersion  string `json:"pending_version,omitempty"`
	LastGoodVersion string `json:"last_good_version,omitempty"`
	RollbackReason  string `json:"rollback_reason,omitempty"`
	UpdatedUTC      string `json:"updated_utc,omitempty"`
}

func PointerPath(clientHome string) string {
	return filepath.Join(clientHome, "current.json")
}

func VersionDir(clientHome, version string) string {
	return filepath.Join(clientHome, "versions", version)
}

func HealthOKPath(clientHome, version string) string {
	return filepath.Join(VersionDir(clientHome, version), "health-ok.json")
}

func AgentBinaryName() string {
	if runtime.GOOS == "windows" {
		return "evolvmem-agent.exe"
	}
	return "evolvmem-agent"
}

func TrayBinaryName() string {
	if runtime.GOOS == "windows" {
		return "evolvmem-tray.exe"
	}
	return "evolvmem-tray"
}

func PlatformKey() string {
	return runtime.GOOS + "-" + runtime.GOARCH
}

// DownloadRelease verifies Ed25519 manifest and extracts the current platform artifact into destDir with smoke verification.
func DownloadRelease(ctx context.Context, client *mcp.Client, destDir string) (string, error) {
	man, err := client.FetchManifest(ctx)
	if err != nil {
		return "", fmt.Errorf("manifest_fetch_failed:%w", err)
	}
	payload, err := emcrypto.VerifyManifest(man)
	if err != nil {
		return "", fmt.Errorf("update_signature_invalid:%w", err)
	}
	if man.Halted && man.RollbackTo == "" {
		return "", errors.New("update_halted")
	}
	target := strings.TrimSpace(payload.Version)
	if target == "" {
		return "", errors.New("empty_manifest_version")
	}
	platMap := payload.Platforms
	if len(platMap) == 0 {
		platMap = man.Platforms
	}
	art, ok := platMap[PlatformKey()]
	if !ok || art.ArtifactPath == "" || art.SHA256 == "" {
		return "", fmt.Errorf("missing_platform_artifact:%s", PlatformKey())
	}
	if code, err := stageVerifiedArtifact(ctx, client, art, destDir); err != nil {
		return "", fmt.Errorf("%s:%w", code, err)
	}
	return target, nil
}

func stageVerifiedArtifact(ctx context.Context, client *mcp.Client, art emcrypto.PlatformArtifact, stageDir string) (string, error) {
	if !strings.HasPrefix(art.ArtifactPath, "/agent/") && !strings.HasPrefix(art.ArtifactPath, "/client/") {
		return "invalid_artifact_path", fmt.Errorf("invalid_path:%s", art.ArtifactPath)
	}
	if strings.Contains(art.ArtifactPath, "..") || strings.Contains(art.ArtifactPath, `\`) {
		return "invalid_artifact_path", fmt.Errorf("unsafe_path:%s", art.ArtifactPath)
	}

	st, raw, err := client.DoREST(ctx, http.MethodGet, art.ArtifactPath, nil)
	if err != nil || st < 200 || st >= 300 {
		return "artifact_download_failed", fmt.Errorf("download_failed:status=%d,err=%v", st, err)
	}
	if err := emcrypto.VerifyBytesSHA256(raw, art.SHA256, art.Bytes); err != nil {
		return "artifact_sha256_mismatch", err
	}

	if err := os.MkdirAll(stageDir, 0o755); err != nil {
		return "stage_mkdir_failed", err
	}
	if strings.HasSuffix(art.ArtifactPath, ".zip") || art.Format == "zip" {
		if err := extractZip(raw, stageDir); err != nil {
			return "extract_failed", err
		}
	} else {
		if err := extractTarGz(raw, stageDir); err != nil {
			return "extract_failed", err
		}
	}

	agentPath := filepath.Join(stageDir, AgentBinaryName())
	cmd := exec.CommandContext(ctx, agentPath, "version")
	platform.HideChildWindow(cmd)
	if out, verr := cmd.CombinedOutput(); verr != nil {
		return "smoke_test_failed", fmt.Errorf("agent_version_failed:%v:%s", verr, strings.TrimSpace(string(out)))
	}
	return "", nil
}

// CheckAndStage verifies Ed25519 manifest, downloads platform artifact, stages versions/<ver>, and sets pending_version.
func CheckAndStage(ctx context.Context, clientHome, currentVersion string, client *mcp.Client) (targetVersion string, staged bool, resultCode string, err error) {
	man, err := client.FetchManifest(ctx)
	if err != nil {
		return "", false, "manifest_fetch_failed", err
	}
	payload, err := emcrypto.VerifyManifest(man)
	if err != nil {
		return "", false, "update_signature_invalid", err
	}
	if man.Halted && man.RollbackTo == "" {
		return payload.Version, false, "update_halted", nil
	}
	if !man.RolloutEligible && man.RollbackTo == "" {
		return payload.Version, false, "rollout_deferred", nil
	}
	target := payload.Version
	if target == "" || target == currentVersion {
		return currentVersion, false, "up_to_date", nil
	}

	// Pick platform artifact from envelope or signed payload.
	platMap := payload.Platforms
	if len(platMap) == 0 {
		platMap = man.Platforms
	}
	art, ok := platMap[PlatformKey()]
	if !ok || art.ArtifactPath == "" || art.SHA256 == "" {
		return target, false, "platform_artifact_missing", fmt.Errorf("missing_platform_artifact:%s", PlatformKey())
	}

	stageDir := filepath.Join(clientHome, "versions", target+".staging")
	finalDir := VersionDir(clientHome, target)
	_ = os.RemoveAll(stageDir)
	if err := os.MkdirAll(stageDir, 0o755); err != nil {
		return target, false, "stage_mkdir_failed", err
	}
	defer os.RemoveAll(stageDir)

	if code, serr := stageVerifiedArtifact(ctx, client, art, stageDir); serr != nil {
		return target, false, code, serr
	}

	_ = os.RemoveAll(finalDir)
	if err := os.Rename(stageDir, finalDir); err != nil {
		return target, false, "activate_dir_failed", err
	}

	var ptr BootstrapPointer
	_ = config.ReadJSONFile(PointerPath(clientHome), &ptr)
	ptr.SchemaVersion = 1
	if ptr.CurrentVersion == "" {
		ptr.CurrentVersion = currentVersion
	}
	ptr.PreviousVersion = ptr.CurrentVersion
	ptr.CurrentVersion = target
	ptr.PendingVersion = target
	ptr.RollbackReason = ""
	ptr.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
	if err := config.WriteJSONAtomic(PointerPath(clientHome), &ptr); err != nil {
		return target, false, "pointer_write_failed", err
	}
	return target, true, "staged_for_restart", nil
}

func extractZip(raw []byte, dst string) error {
	zr, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	if err != nil {
		return err
	}
	for _, f := range zr.File {
		base := filepath.Base(f.Name)
		if base == "." || base == "/" || f.FileInfo().IsDir() {
			continue
		}
		rc, err := f.Open()
		if err != nil {
			return err
		}
		data, rerr := io.ReadAll(rc)
		_ = rc.Close()
		if rerr != nil {
			return rerr
		}
		if err := os.WriteFile(filepath.Join(dst, base), data, 0o755); err != nil {
			return err
		}
	}
	return nil
}

func extractTarGz(raw []byte, dst string) error {
	gr, err := gzip.NewReader(bytes.NewReader(raw))
	if err != nil {
		return err
	}
	defer gr.Close()
	tr := tar.NewReader(gr)
	for {
		hdr, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
		if hdr.Typeflag != tar.TypeReg {
			continue
		}
		base := filepath.Base(hdr.Name)
		data, err := io.ReadAll(tr)
		if err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(dst, base), data, 0o755); err != nil {
			return err
		}
	}
	return nil
}

// PruneVersions removes stale subdirectories under versions/ while keeping pinned names, staging dirs, and newest keepNewest dirs.
func PruneVersions(clientHome string, keep []string, keepNewest int) ([]string, error) {
	versionsDir := filepath.Join(clientHome, "versions")
	entries, err := os.ReadDir(versionsDir)
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	keepSet := map[string]bool{}
	for _, k := range keep {
		if s := strings.TrimSpace(k); s != "" {
			keepSet[s] = true
		}
	}
	type cand struct {
		name    string
		modTime time.Time
	}
	var allDirs []cand
	for _, e := range entries {
		if !e.IsDir() {
			continue
		}
		name := e.Name()
		if strings.HasSuffix(name, ".staging") {
			continue
		}
		mt := time.Time{}
		if info, ierr := e.Info(); ierr == nil {
			mt = info.ModTime()
		}
		allDirs = append(allDirs, cand{name: name, modTime: mt})
	}
	sort.Slice(allDirs, func(i, j int) bool {
		if !allDirs[i].modTime.Equal(allDirs[j].modTime) {
			return allDirs[i].modTime.After(allDirs[j].modTime)
		}
		return allDirs[i].name > allDirs[j].name
	})
	for i := 0; i < len(allDirs) && i < keepNewest; i++ {
		keepSet[allDirs[i].name] = true
	}
	var removed []string
	for _, d := range allDirs {
		if keepSet[d.name] {
			continue
		}
		if rerr := os.RemoveAll(filepath.Join(versionsDir, d.name)); rerr == nil {
			removed = append(removed, d.name)
		}
	}
	return removed, nil
}
