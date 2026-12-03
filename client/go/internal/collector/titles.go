package collector

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
	"unicode"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
)

type syncedTitlesState struct {
	Version             int               `json:"version"`
	SourceFileBytes     int64             `json:"source_file_bytes"`
	SourceLastWriteUTC  string            `json:"source_last_write_utc"`
	Titles              map[string]string `json:"titles"`
	UpdatedUTC          string            `json:"updated_utc"`
}

func formatSessionTitle(raw string) string {
	var b strings.Builder
	lastSpace := true
	for _, r := range raw {
		if r < 0x20 || r == 0x7f || unicode.IsSpace(r) {
			if !lastSpace {
				b.WriteByte(' ')
				lastSpace = true
			}
			continue
		}
		b.WriteRune(r)
		lastSpace = false
	}
	s := strings.TrimSpace(b.String())
	if s == "" || strings.EqualFold(s, "Guardian review") {
		return ""
	}
	runes := []rune(s)
	if len(runes) > 160 {
		s = strings.TrimSpace(string(runes[:160]))
	}
	return s
}

func SyncSessionTitles(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client) (int, error) {
	codexSynced, codexErr := syncCodexSessionTitles(ctx, clientHome, cfg, pol, client)
	agySynced := 0
	if config.CollectorEnabled(pol, "antigravity") {
		agySynced, _ = syncAntigravityTitles(ctx, clientHome, cfg, pol, client)
	}
	return codexSynced + agySynced, codexErr
}

func syncCodexSessionTitles(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client) (int, error) {
	indexPath := filepath.Join(cfg.ResolveCodexRoot(), "session_index.jsonl")
	fi, err := os.Stat(indexPath)
	if err != nil {
		return 0, nil
	}
	statePath := filepath.Join(clientHome, "session-titles-synced.json")
	var st syncedTitlesState
	if err := config.ReadJSONFile(statePath, &st); err != nil {
		st.Titles = map[string]string{}
	}
	if st.Titles == nil {
		st.Titles = map[string]string{}
	}
	modUTC := fi.ModTime().UTC().Format(time.RFC3339Nano)
	if st.SourceFileBytes == fi.Size() && st.SourceLastWriteUTC == modUTC {
		return 0, nil
	}

	f, err := os.Open(indexPath)
	if err != nil {
		return 0, err
	}
	defer f.Close()

	latest := map[string]struct {
		Title     string
		UpdatedAt string
	}{}
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64*1024), 4*1024*1024)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		var row struct {
			ID         string `json:"id"`
			ThreadName string `json:"thread_name"`
			UpdatedAt  string `json:"updated_at"`
		}
		if json.Unmarshal([]byte(line), &row) != nil || strings.TrimSpace(row.ID) == "" {
			continue
		}
		title := formatSessionTitle(row.ThreadName)
		if title == "" {
			continue
		}
		latest[strings.TrimSpace(row.ID)] = struct {
			Title     string
			UpdatedAt string
		}{Title: title, UpdatedAt: strings.TrimSpace(row.UpdatedAt)}
	}

	var sids []string
	for sid := range latest {
		sids = append(sids, sid)
	}
	sort.Strings(sids)

	type titleItem struct {
		SessionID string `json:"session_id"`
		Title     string `json:"title"`
		UpdatedAt string `json:"updated_at,omitempty"`
	}
	var diffs []titleItem
	for _, sid := range sids {
		var rec SessionState
		_ = config.ReadJSONFile(SessionStatePath(clientHome, sid), &rec)
		ws := rec.WorkspacePath
		proj := ""
		if ws != "" {
			proj = cfg.ResolveProject(ws)
		}
		if config.IsSessionExcluded(cfg, pol, sid, ws, proj) {
			continue
		}
		ent := latest[sid]
		if st.Titles[sid] == ent.Title {
			continue
		}
		diffs = append(diffs, titleItem{SessionID: sid, Title: ent.Title, UpdatedAt: ent.UpdatedAt})
	}
	if len(diffs) == 0 {
		st.Version = 1
		st.SourceFileBytes = fi.Size()
		st.SourceLastWriteUTC = modUTC
		st.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
		_ = config.WriteJSONAtomic(statePath, &st)
		return 0, nil
	}

	synced := 0
	allOK := true
	for off := 0; off < len(diffs); off += 100 {
		end := off + 100
		if end > len(diffs) {
			end = len(diffs)
		}
		batch := diffs[off:end]
		seedRaw, _ := json.Marshal(batch)
		h := sha256.Sum256([]byte(cfg.DeviceID + "|" + string(seedRaw)))
		reqID := "titles-" + hex.EncodeToString(h[:])[:24]
		args := map[string]any{
			"device_id":  cfg.DeviceID,
			"titles":     batch,
			"request_id": reqID,
		}
		resp, rerr := client.CallTool(ctx, "session_archive_title_sync", args, reqID, 0)
		if rerr != nil {
			allOK = false
			break
		}
		okFlag, _ := resp["ok"].(bool)
		if !okFlag {
			allOK = false
			break
		}
		for _, item := range batch {
			st.Titles[item.SessionID] = item.Title
			synced++
		}
	}
	if synced > 0 || allOK {
		st.Version = 1
		st.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
		if allOK {
			st.SourceFileBytes = fi.Size()
			st.SourceLastWriteUTC = modUTC
		}
		_ = config.WriteJSONAtomic(statePath, &st)
	}
	return synced, nil
}
