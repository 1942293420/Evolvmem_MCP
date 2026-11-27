package collector

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

const (
	ChunkBytes         = 262144
	LargeFileThreshold = 50 * 1024 * 1024 // 50 MB
)

func SessionStatePath(clientHome, sessionID string) string {
	return filepath.Join(clientHome, "sessions", sessionID+".json")
}

func PauseFlagPath(clientHome string) string {
	return filepath.Join(clientHome, "pause.flag")
}

func IsPaused(clientHome string) bool {
	_, err := os.Stat(PauseFlagPath(clientHome))
	return err == nil
}

func HashFileStreaming(path string) (shaHex string, totalBytes int64, err error) {
	f, err := os.Open(path)
	if err != nil {
		return "", 0, err
	}
	defer f.Close()
	h := sha256.New()
	buf := make([]byte, ChunkBytes)
	for {
		n, rerr := f.Read(buf)
		if n > 0 {
			totalBytes += int64(n)
			_, _ = h.Write(buf[:n])
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			return "", 0, rerr
		}
	}
	return hex.EncodeToString(h.Sum(nil)), totalBytes, nil
}

// SyncAll discovers local sessions, drains any legacy PS1 queue, streams deltas using evm3, and syncs titles.
func SyncAll(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, isIdle bool) SyncSummary {
	summary := SyncSummary{}
	if IsPaused(clientHome) {
		return summary
	}
	// Drain any remaining PS1 queue entries first cleanly
	summary.Uploaded += DrainLegacyQueue(ctx, clientHome, cfg, pol, client, &summary)

	if !config.WithinUploadWindow(pol, time.Now()) {
		return summary
	}

	sessions, discErrs := DiscoverSessions(cfg, pol)
	summary.Discovered = len(sessions)
	summary.Errors = append(summary.Errors, discErrs...)

	largeIdleOnly := config.FeatureBool(pol, "large_file_idle_only", false)
	for _, s := range sessions {
		if ctx.Err() != nil {
			break
		}
		if config.IsSessionExcluded(cfg, pol, s.SessionID, s.WorkspacePath, s.Project) {
			continue
		}
		if largeIdleOnly && !isIdle && s.FileBytes >= LargeFileThreshold {
			summary.SkippedLarge++
			continue
		}
		uploaded, err := syncOneSession(ctx, clientHome, cfg, client, s)
		if uploaded {
			summary.Uploaded++
			summary.LastSyncOKUTC = time.Now().UTC().Format(time.RFC3339Nano)
		}
		if err != nil {
			summary.PendingFailed++
			summary.Errors = append(summary.Errors, err.Error())
		}
	}

	if config.FeatureBool(pol, "title_sync_enabled", true) {
		_, _ = SyncSessionTitles(ctx, clientHome, cfg, pol, client)
	}
	return summary
}

func loadOrInitState(clientHome string, s SourceSession) *SessionState {
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, s.SessionID), &st); err != nil {
		st = SessionState{
			Version:   1,
			SessionID: s.SessionID,
		}
	}
	st.Version = 1
	st.SessionID = s.SessionID
	st.Tool = s.Tool
	st.SourceFormat = s.SourceFormat
	st.TranscriptPath = s.TranscriptPath
	st.WorkspacePath = s.WorkspacePath
	st.Project = s.Project
	st.LastSeenUTC = time.Now().UTC().Format(time.RFC3339Nano)
	return &st
}

func syncOneSession(ctx context.Context, clientHome string, cfg *config.Config, client *mcp.Client, s SourceSession) (bool, error) {
	lockDir := filepath.Join(clientHome, "locks")
	unlock, err := platform.AcquireFileLock(lockDir, "session-"+s.SessionID)
	if err != nil {
		return false, err
	}
	defer unlock()

	st := loadOrInitState(clientHome, s)
	fi, err := os.Stat(s.TranscriptPath)
	if err != nil || fi.Size() <= 0 {
		return false, err
	}
	modUTC := fi.ModTime().UTC().Format(time.RFC3339Nano)
	if st.SourceFileBytes == fi.Size() && st.SourceLastWriteUTC == modUTC &&
		st.CurrentSHA256 != "" && st.AnchorConfirmedSHA256 == st.CurrentSHA256 {
		return false, nil
	}

	fullSHA, totalBytes, err := HashFileStreaming(s.TranscriptPath)
	if err != nil {
		return false, err
	}
	if totalBytes == 0 {
		return false, nil
	}
	if st.AnchorConfirmedSHA256 == fullSHA && st.AnchorConfirmedBytes == totalBytes {
		st.SourceFileBytes = fi.Size()
		st.SourceLastWriteUTC = modUTC
		st.CurrentSHA256 = fullSHA
		_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
		return false, nil
	}

	// Determine evm3 incremental base when we have a prior confirmed anchor shorter than totalBytes.
	baseSHA := ""
	var baseBytes int64
	if st.AnchorConfirmedSHA256 != "" && st.AnchorConfirmedBytes > 0 && st.AnchorConfirmedBytes < totalBytes {
		if ok, _ := filePrefixMatchesSHA(s.TranscriptPath, st.AnchorConfirmedBytes, st.AnchorConfirmedSHA256); ok {
			baseSHA = st.AnchorConfirmedSHA256
			baseBytes = st.AnchorConfirmedBytes
		}
	} else if st.AnchorConfirmedSHA256 != "" && st.AnchorConfirmedBytes == 0 {
		// Migrated from PS1 where anchor_confirmed_bytes wasn't stored: check if current_sha256 already matches fullSHA.
		if st.AnchorConfirmedSHA256 == fullSHA {
			st.AnchorConfirmedBytes = totalBytes
			st.SourceBytes = totalBytes
			st.SourceFileBytes = fi.Size()
			st.SourceLastWriteUTC = modUTC
			_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
			return false, nil
		}
	}

	st.MaxSourceOrder++
	st.SourceOrder = st.MaxSourceOrder
	st.CurrentSHA256 = fullSHA
	st.SourceBytes = totalBytes
	_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)

	f, err := os.Open(s.TranscriptPath)
	if err != nil {
		return false, err
	}
	defer f.Close()

	offset := baseBytes
	chunksSent := 0
	maxChunks := cfg.UploadChunksPerSession
	if maxChunks <= 0 {
		maxChunks = 256
	}
	buf := make([]byte, ChunkBytes)

	for offset < totalBytes && chunksSent < maxChunks {
		if ctx.Err() != nil {
			return false, ctx.Err()
		}
		if _, err := f.Seek(offset, io.SeekStart); err != nil {
			return false, err
		}
		n, rerr := io.ReadFull(f, buf)
		if rerr != nil && rerr != io.EOF && rerr != io.ErrUnexpectedEOF {
			return false, rerr
		}
		if n == 0 {
			break
		}
		chunk := buf[:n]
		reqID := fmt.Sprintf("go-%s-%d-%d-%d", s.SessionID[:minInt(8, len(s.SessionID))], st.SourceOrder, offset, n)
		args := map[string]any{
			"device_id":      cfg.DeviceID,
			"session_id":     s.SessionID,
			"project":        s.Project,
			"sha256":         fullSHA,
			"total_bytes":    totalBytes,
			"offset":         offset,
			"content_b64":    base64.StdEncoding.EncodeToString(chunk),
			"extract":        cfg.ExtractEnabled(),
			"request_id":     reqID,
			"source_order":   st.SourceOrder,
			"current_sha256": fullSHA,
			"source_format":  s.SourceFormat,
			"archive_format": "evm3",
			"base_sha256":    baseSHA,
			"base_bytes":     baseBytes,
		}
		resp, err := client.CallTool(ctx, "session_archive_upload", args, reqID, 0)
		if err != nil {
			var re *mcp.RPCError
			if strings.Contains(err.Error(), "archive_format_not_enabled") || strings.Contains(err.Error(), "invalid_archive_base") {
				// Clean fallback without evm3 delta when server disallows base or base missing.
				delete(args, "archive_format")
				delete(args, "base_sha256")
				delete(args, "base_bytes")
				if baseBytes > 0 {
					baseSHA = ""
					baseBytes = 0
					offset = 0
					continue
				}
				resp, err = client.CallTool(ctx, "session_archive_upload", args, reqID+"r", 0)
			} else if strings.Contains(err.Error(), "invalid_chunk") && baseBytes > 0 {
				baseSHA = ""
				baseBytes = 0
				offset = 0
				continue
			}
			_ = re
			if err != nil {
				st.AnchorError = err.Error()
				_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
				return false, err
			}
		}

		chunksSent++
		status, _ := resp["status"].(string)
		switch status {
		case "archived", "stale":
			st.AnchorConfirmedSHA256 = fullSHA
			st.AnchorConfirmedBytes = totalBytes
			st.SourceFileBytes = fi.Size()
			st.SourceLastWriteUTC = modUTC
			st.AnchorError = ""
			_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
			return true, nil
		case "receiving":
			if nextOff, ok := asInt64(resp["next_offset"]); ok && nextOff > offset {
				offset = nextOff
			} else {
				offset += int64(n)
			}
		default:
			offset += int64(n)
		}
	}
	return false, nil
}

func filePrefixMatchesSHA(path string, prefixBytes int64, expectedSHA string) (bool, error) {
	f, err := os.Open(path)
	if err != nil {
		return false, err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.CopyN(h, f, prefixBytes); err != nil {
		return false, err
	}
	return strings.EqualFold(hex.EncodeToString(h.Sum(nil)), expectedSHA), nil
}

func asInt64(v any) (int64, bool) {
	switch x := v.(type) {
	case float64:
		return int64(x), true
	case int64:
		return x, true
	case int:
		return int64(x), true
	default:
		return 0, false
	}
}

func minInt(a, b int) int {
	if a < b {
		return a
	}
	return b
}
