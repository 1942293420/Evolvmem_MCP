package collector

import (
	"bufio"
	"encoding/json"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
)

const (
	FormatCodex = "codex-jsonl"
	FormatDSH   = "dsh-session-jsonl-v1"
)

// DiscoverSessionsWithHome scans enabled collector directories (codex, dsh, kimi, antigravity) respecting capture_since_utc.
func DiscoverSessionsWithHome(clientHome string, cfg *config.Config, pol *config.ServerPolicy) ([]SourceSession, []string) {
	out, errs := DiscoverSessions(cfg, pol)
	if config.CollectorEnabled(pol, "antigravity") && strings.TrimSpace(clientHome) != "" {
		since := parseCaptureSince(cfg)
		items, e := DiscoverAntigravitySessions(clientHome, cfg, since)
		out = append(out, items...)
		errs = append(errs, e...)
	}
	return out, errs
}

func parseCaptureSince(cfg *config.Config) time.Time {
	var since time.Time
	if s := strings.TrimSpace(cfg.CaptureSinceUTC); s != "" {
		if t, err := time.Parse(time.RFC3339Nano, s); err == nil {
			since = t.UTC()
		}
	}
	return since
}

// DiscoverSessions scans enabled collector directories (codex, dsh, kimi) respecting capture_since_utc.
func DiscoverSessions(cfg *config.Config, pol *config.ServerPolicy) ([]SourceSession, []string) {
	var out []SourceSession
	var errs []string
	since := parseCaptureSince(cfg)

	if config.CollectorEnabled(pol, "codex") {
		root := cfg.ResolveCodexRoot()
		for _, sub := range []string{"sessions", "archived_sessions"} {
			dir := filepath.Join(root, sub)
			items, e := scanDir(dir, cfg, "codex", FormatCodex, since)
			out = append(out, items...)
			errs = append(errs, e...)
		}
	}
	if config.CollectorEnabled(pol, "dsh") {
		dir := filepath.Join(cfg.ResolveDSHRoot(), "sessions")
		items, e := scanDir(dir, cfg, "dsh", FormatDSH, since)
		out = append(out, items...)
		errs = append(errs, e...)
	}
	if config.CollectorEnabled(pol, "kimi") {
		dir := filepath.Join(cfg.ResolveKimiRoot(), "sessions")
		items, e := scanDir(dir, cfg, "kimi", FormatCodex, since)
		out = append(out, items...)
		errs = append(errs, e...)
	}
	return out, errs
}

func scanDir(root string, cfg *config.Config, tool, sourceFmt string, since time.Time) ([]SourceSession, []string) {
	info, err := os.Stat(root)
	if err != nil || !info.IsDir() {
		return nil, nil
	}
	var out []SourceSession
	var errs []string
	_ = filepath.WalkDir(root, func(path string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			errs = append(errs, "discovery_failed")
			return nil
		}
		if d.IsDir() {
			return nil
		}
		low := strings.ToLower(d.Name())
		if !strings.HasSuffix(low, ".jsonl") {
			return nil
		}
		fi, err := d.Info()
		if err != nil || fi.Size() <= 0 {
			return nil
		}
		if !since.IsZero() && fi.ModTime().UTC().Before(since) {
			return nil
		}
		sid, cwd, ok := ReadHeaderMeta(path)
		if !ok || sid == "" {
			sid = strings.TrimSuffix(d.Name(), filepath.Ext(d.Name()))
		}
		if sid == "" {
			return nil
		}
		proj := cfg.ResolveProject(cwd)
		out = append(out, SourceSession{
			SessionID:      sid,
			Tool:           tool,
			SourceFormat:   sourceFmt,
			TranscriptPath: path,
			WorkspacePath:  cwd,
			Project:        proj,
			FileBytes:      fi.Size(),
			ModTimeUTC:     fi.ModTime().UTC().Format(time.RFC3339Nano),
		})
		return nil
	})
	return out, errs
}

// ReadHeaderMeta reads the first line of a JSONL session transcript to extract session_id and cwd.
func ReadHeaderMeta(path string) (sessionID, cwd string, ok bool) {
	f, err := os.Open(path)
	if err != nil {
		return "", "", false
	}
	defer f.Close()
	r := bufio.NewReaderSize(f, 64*1024)
	line, err := r.ReadBytes('\n')
	if len(line) == 0 && err != nil {
		return "", "", false
	}
	var doc struct {
		Type    string `json:"type"`
		Payload struct {
			ID        string `json:"id"`
			SessionID string `json:"session_id"`
			Cwd       string `json:"cwd"`
		} `json:"payload"`
		SessionID string `json:"session_id"`
		Cwd       string `json:"cwd"`
	}
	if err := json.Unmarshal(line, &doc); err != nil {
		return "", "", false
	}
	sid := strings.TrimSpace(doc.Payload.ID)
	if sid == "" {
		sid = strings.TrimSpace(doc.Payload.SessionID)
	}
	if sid == "" {
		sid = strings.TrimSpace(doc.SessionID)
	}
	w := strings.TrimSpace(doc.Payload.Cwd)
	if w == "" {
		w = strings.TrimSpace(doc.Cwd)
	}
	return sid, w, sid != ""
}
