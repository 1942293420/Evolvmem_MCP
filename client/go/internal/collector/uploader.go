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
	ChunkBytes               = 262144
	LargeFileThreshold       = 50 * 1024 * 1024 // 50 MB
	minUnixMilliOrder  int64 = 1_000_000_000_000
)

func SessionStatePath(clientHome, sessionID string) string {
	return filepath.Join(clientHome, "sessions", sessionID+".json")
}

// LegacySessionStatePath matches legacy PS1 Get-SessionPath (<sha256(session_id)>.json).
func LegacySessionStatePath(clientHome, sessionID string) string {
	sum := sha256.Sum256([]byte(sessionID))
	return filepath.Join(clientHome, "sessions", hex.EncodeToString(sum[:])+".json")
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

func nextMonotonicOrder(currentMax int64) int64 {
	next := time.Now().UnixMilli()
	if next < minUnixMilliOrder {
		next = minUnixMilliOrder
	}
	if currentMax >= next {
		next = currentMax + 1
	}
	return next
}

func loadOrInitState(clientHome string, s SourceSession) *SessionState {
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, s.SessionID), &st); err != nil {
		st = SessionState{
			Version:   1,
			SessionID: s.SessionID,
		}
	}
	var legacy SessionState
	if err := config.ReadJSONFile(LegacySessionStatePath(clientHome, s.SessionID), &legacy); err == nil {
		legacyOrder := legacy.MaxSourceOrder
		if legacy.SourceOrder > legacyOrder {
			legacyOrder = legacy.SourceOrder
		}
		// Recover from Go 2.0.0 mistakenly confirming a partial upload on server "stale" reply.
		if legacyOrder >= minUnixMilliOrder && st.SourceOrder > 0 && st.SourceOrder < minUnixMilliOrder &&
			st.AnchorConfirmedSHA256 != "" && !strings.EqualFold(st.AnchorConfirmedSHA256, legacy.AnchorConfirmedSHA256) {
			st.AnchorConfirmedSHA256 = legacy.AnchorConfirmedSHA256
			st.AnchorConfirmedBytes = 0
			st.SourceFileBytes = 0
			st.SourceLastWriteUTC = ""
			st.InFlightSHA256 = ""
			st.InFlightOffset = 0
			st.AnchorError = ""
		}
		if legacyOrder > st.MaxSourceOrder {
			st.MaxSourceOrder = legacyOrder
		}
		if st.AnchorConfirmedSHA256 == "" && legacy.AnchorConfirmedSHA256 != "" {
			st.AnchorConfirmedSHA256 = legacy.AnchorConfirmedSHA256
			if st.AnchorConfirmedBytes == 0 && legacy.SourceBytes > 0 &&
				strings.EqualFold(legacy.CurrentSHA256, legacy.AnchorConfirmedSHA256) {
				st.AnchorConfirmedBytes = legacy.SourceBytes
			}
			st.AnchorError = ""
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

func collectFallbackProjects(clientHome, sessionID, activeProject string) []string {
	seen := map[string]bool{activeProject: true}
	var out []string
	add := func(p string) {
		p = strings.TrimSpace(p)
		if !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	var prior SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sessionID), &prior); err == nil && prior.Project != "" {
		add(prior.Project)
	}
	var legacy SessionState
	if err := config.ReadJSONFile(LegacySessionStatePath(clientHome, sessionID), &legacy); err == nil && legacy.Project != "" {
		add(legacy.Project)
	}
	add("")
	return out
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
		st.CurrentSHA256 != "" && strings.EqualFold(st.AnchorConfirmedSHA256, st.CurrentSHA256) {
		if st.AnchorError != "" || st.InFlightSHA256 != "" || st.InFlightOffset != 0 {
			st.AnchorError = ""
			st.InFlightSHA256 = ""
			st.InFlightOffset = 0
			_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
		}
		return false, nil
	}

	fullSHA, totalBytes, err := HashFileStreaming(s.TranscriptPath)
	if err != nil {
		return false, err
	}
	if totalBytes == 0 {
		return false, nil
	}
	if strings.EqualFold(st.AnchorConfirmedSHA256, fullSHA) && st.AnchorConfirmedBytes == totalBytes {
		st.SourceFileBytes = fi.Size()
		st.SourceLastWriteUTC = modUTC
		st.CurrentSHA256 = fullSHA
		st.AnchorError = ""
		st.InFlightSHA256 = ""
		st.InFlightOffset = 0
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
		if strings.EqualFold(st.AnchorConfirmedSHA256, fullSHA) {
			st.AnchorConfirmedBytes = totalBytes
			st.SourceBytes = totalBytes
			st.SourceFileBytes = fi.Size()
			st.SourceLastWriteUTC = modUTC
			st.CurrentSHA256 = fullSHA
			st.AnchorError = ""
			st.InFlightSHA256 = ""
			st.InFlightOffset = 0
			_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
			return false, nil
		}
	}

	needNewOrder := !strings.EqualFold(st.CurrentSHA256, fullSHA) ||
		st.SourceOrder < minUnixMilliOrder ||
		st.SourceOrder < st.MaxSourceOrder
	if needNewOrder {
		nextOrder := nextMonotonicOrder(st.MaxSourceOrder)
		st.MaxSourceOrder = nextOrder
		st.SourceOrder = nextOrder
		st.CurrentSHA256 = fullSHA
		st.SourceBytes = totalBytes
		st.InFlightSHA256 = ""
		st.InFlightOffset = 0
	} else {
		st.SourceBytes = totalBytes
	}
	_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)

	f, err := os.Open(s.TranscriptPath)
	if err != nil {
		return false, err
	}
	defer f.Close()

	offset := baseBytes
	if strings.EqualFold(st.InFlightSHA256, fullSHA) && st.InFlightOffset > offset && st.InFlightOffset < totalBytes {
		offset = st.InFlightOffset
	}
	chunksSent := 0
	maxChunks := cfg.UploadChunksPerSession
	if maxChunks <= 0 {
		maxChunks = 256
	}
	buf := make([]byte, ChunkBytes)
	resetOffsetOnce := false
	omitEvm3 := false
	activeProject := s.Project
	fbProjects := collectFallbackProjects(clientHome, s.SessionID, activeProject)
	fbProjIdx := 0

	for offset < totalBytes && chunksSent < maxChunks {
		if ctx.Err() != nil {
			if st.InFlightOffset > 0 {
				_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
			}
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
		if fbProjIdx > 0 {
			reqID = fmt.Sprintf("%s-p%d", reqID, fbProjIdx)
		}
		args := map[string]any{
			"device_id":      cfg.DeviceID,
			"session_id":     s.SessionID,
			"project":        activeProject,
			"sha256":         fullSHA,
			"total_bytes":    totalBytes,
			"offset":         offset,
			"content_b64":    base64.StdEncoding.EncodeToString(chunk),
			"extract":        cfg.ExtractEnabled(),
			"request_id":     reqID,
			"source_order":   st.SourceOrder,
			"current_sha256": fullSHA,
			"source_format":  s.SourceFormat,
		}
		if !omitEvm3 {
			args["archive_format"] = "evm3"
			args["base_sha256"] = baseSHA
			args["base_bytes"] = baseBytes
		}
		resp, err := client.CallTool(ctx, "session_archive_upload", args, reqID, 0)
		if err != nil {
			errMsg := err.Error()
			if strings.Contains(errMsg, "archive_format_not_enabled") ||
				strings.Contains(errMsg, "invalid_archive_base") ||
				strings.Contains(errMsg, "archive_base_unavailable") {
				// Clean fallback without evm3 delta when server disallows base or base missing.
				delete(args, "archive_format")
				delete(args, "base_sha256")
				delete(args, "base_bytes")
				if strings.Contains(errMsg, "archive_format_not_enabled") {
					omitEvm3 = true
				}
				if baseBytes > 0 {
					baseSHA = ""
					baseBytes = 0
					offset = 0
					st.InFlightSHA256 = ""
					st.InFlightOffset = 0
					continue
				}
				omitEvm3 = true
				resp, err = client.CallTool(ctx, "session_archive_upload", args, reqID+"r", 0)
			} else if strings.Contains(errMsg, "invalid_chunk") {
				if baseBytes > 0 {
					baseSHA = ""
					baseBytes = 0
					offset = 0
					st.InFlightSHA256 = ""
					st.InFlightOffset = 0
					continue
				}
				if offset > 0 && !resetOffsetOnce {
					resetOffsetOnce = true
					offset = 0
					st.InFlightSHA256 = ""
					st.InFlightOffset = 0
					continue
				}
			} else if strings.Contains(errMsg, "upload_metadata_conflict") && offset == 0 && baseBytes == 0 && fbProjIdx < len(fbProjects) {
				activeProject = fbProjects[fbProjIdx]
				fbProjIdx++
				continue
			}
			if err != nil {
				st.AnchorError = err.Error()
				_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
				return false, err
			}
		}

		chunksSent++
		status, _ := resp["status"].(string)
		switch status {
		case "archived":
			st.AnchorConfirmedSHA256 = fullSHA
			st.AnchorConfirmedBytes = totalBytes
			st.SourceFileBytes = fi.Size()
			st.SourceLastWriteUTC = modUTC
			st.AnchorError = ""
			st.InFlightSHA256 = ""
			st.InFlightOffset = 0
			_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
			return true, nil
		case "stale":
			archID, hasArch := asInt64(resp["archive_id"])
			if hasArch && archID > 0 && offset+int64(n) >= totalBytes {
				st.AnchorConfirmedSHA256 = fullSHA
				st.AnchorConfirmedBytes = totalBytes
				st.SourceFileBytes = fi.Size()
				st.SourceLastWriteUTC = modUTC
				st.AnchorError = ""
				st.InFlightSHA256 = ""
				st.InFlightOffset = 0
				_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
				return true, nil
			}
			st.MaxSourceOrder = nextMonotonicOrder(st.MaxSourceOrder)
			st.InFlightSHA256 = ""
			st.InFlightOffset = 0
			st.AnchorError = "stale_upload_not_archived"
			_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
			return false, fmt.Errorf("stale_upload_not_archived")
		case "receiving":
			if nextOff, ok := asInt64(resp["next_offset"]); ok && nextOff > offset && nextOff <= totalBytes {
				offset = nextOff
			} else {
				offset += int64(n)
			}
			st.InFlightSHA256 = fullSHA
			st.InFlightOffset = offset
		default:
			offset += int64(n)
			st.InFlightSHA256 = fullSHA
			st.InFlightOffset = offset
		}
	}

	if offset > 0 && offset < totalBytes {
		st.InFlightSHA256 = fullSHA
		st.InFlightOffset = offset
		st.AnchorError = ""
		_ = config.WriteJSONAtomic(SessionStatePath(clientHome, s.SessionID), st)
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
