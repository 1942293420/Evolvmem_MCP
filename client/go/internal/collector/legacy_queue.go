package collector

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

type legacyQueueManifest struct {
	SessionID   string `json:"session_id"`
	Project     string `json:"project"`
	SHA256      string `json:"sha256"`
	TotalBytes  int64  `json:"total_bytes"`
	SourceOrder int64  `json:"source_order"`
	NextOffset  int64  `json:"next_offset"`
	Extract     *bool  `json:"extract"`
}

// DrainLegacyQueue uploads and cleans any DPAPI-sealed queue/*.json + *.bin left over by PS1.
func DrainLegacyQueue(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, summary *SyncSummary) int {
	qDir := filepath.Join(clientHome, "queue")
	entries, err := os.ReadDir(qDir)
	if err != nil {
		return 0
	}
	hasJSON := make(map[string]bool)
	for _, ent := range entries {
		if !ent.IsDir() && strings.HasSuffix(ent.Name(), ".json") {
			hasJSON[strings.TrimSuffix(ent.Name(), ".json")] = true
		}
	}
	now := time.Now()
	for _, ent := range entries {
		if ent.IsDir() {
			continue
		}
		name := ent.Name()
		info, ierr := ent.Info()
		if ierr != nil {
			continue
		}
		if strings.HasSuffix(name, ".tmp") && now.Sub(info.ModTime()) > time.Hour {
			_ = os.Remove(filepath.Join(qDir, name))
		} else if strings.HasSuffix(name, ".bin") && !hasJSON[strings.TrimSuffix(name, ".bin")] && now.Sub(info.ModTime()) > 24*time.Hour {
			_ = os.Remove(filepath.Join(qDir, name))
		}
	}
	uploaded := 0
	for _, ent := range entries {
		if ctx.Err() != nil {
			break
		}
		if ent.IsDir() || !strings.HasSuffix(ent.Name(), ".json") {
			continue
		}
		manPath := filepath.Join(qDir, ent.Name())
		stem := strings.TrimSuffix(ent.Name(), ".json")
		binPath := filepath.Join(qDir, stem+".bin")

		var qm legacyQueueManifest
		if err := config.ReadJSONFile(manPath, &qm); err != nil || qm.SessionID == "" {
			continue
		}
		var sessMeta SessionState
		_ = config.ReadJSONFile(SessionStatePath(clientHome, qm.SessionID), &sessMeta)
		var legacyMeta SessionState
		_ = config.ReadJSONFile(LegacySessionStatePath(clientHome, qm.SessionID), &legacyMeta)
		wsPath := sessMeta.WorkspacePath
		if wsPath == "" {
			wsPath = legacyMeta.WorkspacePath
		}
		if config.IsSessionExcluded(cfg, pol, qm.SessionID, wsPath, qm.Project) {
			_ = os.Remove(manPath)
			_ = os.Remove(binPath)
			continue
		}
		cipherBytes, err := os.ReadFile(binPath)
		if err != nil {
			summary.PendingFailed++
			continue
		}
		plain, err := platform.UnprotectBytes(cipherBytes)
		if err != nil {
			plain, err = platform.UnprotectBytesWithEntropy(cipherBytes, "evolvmem-codex-archive-v3")
			if err != nil {
				summary.PendingFailed++
				summary.Errors = append(summary.Errors, "legacy_decrypt_failed")
				continue
			}
		}
		sum := sha256.Sum256(plain)
		shaHex := hex.EncodeToString(sum[:])
		if qm.SHA256 != "" && shaHex != qm.SHA256 {
			summary.PendingFailed++
			summary.Errors = append(summary.Errors, "legacy_checksum_mismatch")
			continue
		}
		totalBytes := int64(len(plain))
		if strings.EqualFold(sessMeta.AnchorConfirmedSHA256, shaHex) || strings.EqualFold(legacyMeta.AnchorConfirmedSHA256, shaHex) {
			if confirmed, _ := confirmLegacyArchivedViaStatus(ctx, cfg, client, qm.SessionID, shaHex, totalBytes); confirmed {
				_ = os.Remove(manPath)
				_ = os.Remove(binPath)
				uploaded++
				continue
			}
		}
		extractFlag := cfg.ExtractEnabled()
		if qm.Extract != nil && !*qm.Extract {
			extractFlag = false
		}
		offset := qm.NextOffset
		if offset < 0 || offset >= totalBytes {
			offset = 0
		}
		activeProject := qm.Project
		fbProjects := collectFallbackProjects(clientHome, qm.SessionID, activeProject)
		fbProjIdx := 0
		omitSourceOrder := false
		attempt := 0
		checkedStatus := false
		resumeRetries := 0
		ok := false
		for offset < totalBytes {
			end := offset + ChunkBytes
			if end > totalBytes {
				end = totalBytes
			}
			chunk := plain[offset:end]
			reqID := fmt.Sprintf("leg-%s-%d", stem, offset)
			if attempt > 0 {
				reqID = fmt.Sprintf("%s-r%d", reqID, attempt)
			}
			args := map[string]any{
				"device_id":   cfg.DeviceID,
				"session_id":  qm.SessionID,
				"project":     activeProject,
				"sha256":      shaHex,
				"total_bytes": totalBytes,
				"offset":      offset,
				"content_b64": base64.StdEncoding.EncodeToString(chunk),
				"extract":     extractFlag,
				"request_id":  reqID,
			}
			if qm.SourceOrder > 0 && !omitSourceOrder {
				args["source_order"] = qm.SourceOrder
			}
			resp, rerr := client.CallTool(ctx, "session_archive_upload", args, reqID, 0)
			if rerr != nil {
				if strings.Contains(rerr.Error(), "upload_metadata_conflict") {
					if !checkedStatus {
						checkedStatus = true
						if confirmed, _ := confirmLegacyArchivedViaStatus(ctx, cfg, client, qm.SessionID, shaHex, totalBytes); confirmed {
							ok = true
							break
						}
					}
					if !omitSourceOrder && qm.SourceOrder > 0 {
						omitSourceOrder = true
						offset = 0
						attempt++
						continue
					}
					if fbProjIdx < len(fbProjects) {
						activeProject = fbProjects[fbProjIdx]
						fbProjIdx++
						omitSourceOrder = true
						offset = 0
						attempt++
						continue
					}
				}
				summary.PendingFailed++
				summary.Errors = append(summary.Errors, rerr.Error())
				break
			}
			st, _ := resp["status"].(string)
			if st == "archived" || st == "stale" {
				ok = true
				break
			}
			if st == "receiving" {
				if reqResume, _ := resp["resume_required"].(bool); reqResume && resumeRetries < 2 {
					resumeOff := int64(0)
					if ro, hasRO := asInt64(resp["resume_offset"]); hasRO && ro >= 0 && ro < totalBytes {
						resumeOff = ro
					} else if no, hasNO := asInt64(resp["next_offset"]); hasNO && no >= 0 && no < totalBytes {
						resumeOff = no
					}
					offset = resumeOff
					resumeRetries++
					attempt++
					continue
				}
			}
			offset = end
		}
		if ok {
			_ = os.Remove(manPath)
			_ = os.Remove(binPath)
			uploaded++
		}
	}
	return uploaded
}
