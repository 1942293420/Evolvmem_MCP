package updater

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

func fileSHA256Hex(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func sameDir(a, b string) bool {
	ca, cb := filepath.Clean(a), filepath.Clean(b)
	if runtime.GOOS == "windows" {
		return strings.EqualFold(ca, cb)
	}
	return ca == cb
}

// SyncRootBinaries copies changed launcher/tray binaries from versionDir into clientHome.
// On Windows, renaming an in-use executable aside (*.old.*) allows the new binary to take
// effect on next launch even while the older process is still running.
func SyncRootBinaries(clientHome, versionDir string, names []string) ([]string, error) {
	if strings.TrimSpace(clientHome) == "" || strings.TrimSpace(versionDir) == "" || sameDir(clientHome, versionDir) {
		return nil, nil
	}
	if err := os.MkdirAll(clientHome, 0o755); err != nil {
		return nil, err
	}
	var updated []string
	for _, name := range names {
		if strings.TrimSpace(name) == "" {
			continue
		}
		dst := filepath.Join(clientHome, name)
		if stale, err := filepath.Glob(dst + ".old.*"); err == nil {
			for _, p := range stale {
				_ = os.Remove(p)
			}
		}

		src := filepath.Join(versionDir, name)
		fi, err := os.Stat(src)
		if err != nil || fi.IsDir() {
			continue
		}
		srcHash, err := fileSHA256Hex(src)
		if err != nil {
			return updated, err
		}
		if dstHash, err := fileSHA256Hex(dst); err == nil && dstHash == srcHash {
			continue
		}

		raw, err := os.ReadFile(src)
		if err != nil {
			return updated, err
		}
		tmp := fmt.Sprintf("%s.new.%d", dst, os.Getpid())
		if err := os.WriteFile(tmp, raw, 0o755); err != nil {
			return updated, err
		}
		tmpHash, err := fileSHA256Hex(tmp)
		if err != nil || tmpHash != srcHash {
			_ = os.Remove(tmp)
			return updated, fmt.Errorf("sync_root_sha_mismatch:%s", name)
		}

		var old string
		if _, serr := os.Stat(dst); serr == nil {
			old = fmt.Sprintf("%s.old.%d", dst, time.Now().UnixNano())
			if rerr := os.Rename(dst, old); rerr != nil {
				_ = os.Remove(tmp)
				return updated, rerr
			}
		}
		if rerr := os.Rename(tmp, dst); rerr != nil {
			if old != "" {
				_ = os.Rename(old, dst)
			}
			_ = os.Remove(tmp)
			return updated, rerr
		}
		if old != "" {
			_ = os.Remove(old)
		}
		updated = append(updated, name)
	}
	return updated, nil
}
