package collector

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

const FormatAntigravity = "antigravity-session-jsonl-v1"

type AgyMeta struct {
	Version               int               `json:"version"`
	ConversationID        string            `json:"conversation_id"`
	Cwd                   string            `json:"cwd,omitempty"`
	WorkspacePaths        []string          `json:"workspace_paths,omitempty"`
	TranscriptPath        string            `json:"transcript_path,omitempty"`
	ModelName             string            `json:"model_name,omitempty"`
	LastPromptSHA         string            `json:"last_prompt_sha,omitempty"`
	LastStepSHA           string            `json:"last_step_sha,omitempty"`
	PendingPitfallContext string            `json:"pending_pitfall_context,omitempty"`
	PendingContextRecall  string            `json:"pending_context_recall,omitempty"`
	ContextRecallTotal    int               `json:"context_recall_total,omitempty"`
	ContextRecallLastUTC  map[string]string `json:"context_recall_last_utc,omitempty"`
	UpdatedUTC            string            `json:"updated_utc,omitempty"`
}

func AgyMetaPath(clientHome, cid string) string {
	return filepath.Join(clientHome, "agy-meta", cid+".json")
}

func LoadAgyMeta(clientHome, cid string) *AgyMeta {
	if strings.TrimSpace(clientHome) == "" || strings.TrimSpace(cid) == "" {
		return &AgyMeta{Version: 1, ConversationID: cid}
	}
	var m AgyMeta
	if err := config.ReadJSONFile(AgyMetaPath(clientHome, cid), &m); err != nil {
		return &AgyMeta{Version: 1, ConversationID: cid}
	}
	m.Version = 1
	if m.ConversationID == "" {
		m.ConversationID = cid
	}
	return &m
}

func SaveAgyMeta(clientHome string, m *AgyMeta) error {
	if strings.TrimSpace(clientHome) == "" || m == nil || strings.TrimSpace(m.ConversationID) == "" {
		return nil
	}
	m.Version = 1
	m.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
	return config.WriteJSONAtomic(AgyMetaPath(clientHome, m.ConversationID), m)
}

func LoadAllAgyMeta(clientHome string) map[string]*AgyMeta {
	out := map[string]*AgyMeta{}
	if strings.TrimSpace(clientHome) == "" {
		return out
	}
	dir := filepath.Join(clientHome, "agy-meta")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return out
	}
	for _, ent := range entries {
		if ent.IsDir() || !strings.HasSuffix(strings.ToLower(ent.Name()), ".json") {
			continue
		}
		var m AgyMeta
		if config.ReadJSONFile(filepath.Join(dir, ent.Name()), &m) == nil && strings.TrimSpace(m.ConversationID) != "" {
			copyM := m
			out[strings.TrimSpace(m.ConversationID)] = &copyM
		}
	}
	return out
}

// FileURIToPath converts file:/// URIs (including percent-encoded Windows drives) into local paths.
func FileURIToPath(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if !strings.HasPrefix(strings.ToLower(s), "file://") {
		return config.NormalizePath(s)
	}
	u, err := url.Parse(s)
	if err != nil {
		return ""
	}
	p, err := url.PathUnescape(u.Path)
	if err != nil {
		p = u.Path
	}
	if u.Host != "" && !strings.EqualFold(u.Host, "localhost") {
		if runtime.GOOS == "windows" {
			return config.NormalizePath(`\\` + u.Host + strings.ReplaceAll(p, `/`, `\`))
		}
		return config.NormalizePath("//" + u.Host + p)
	}
	if len(p) >= 3 && p[0] == '/' && ((p[1] >= 'A' && p[1] <= 'Z') || (p[1] >= 'a' && p[1] <= 'z')) && p[2] == ':' {
		p = p[1:]
		if runtime.GOOS == "windows" {
			p = strings.ReplaceAll(p, `/`, `\`)
			p = strings.ToUpper(p[:1]) + p[1:]
		}
		return config.NormalizePath(p)
	}
	return config.NormalizePath(p)
}

type agyDBRow struct {
	ConversationID       string   `json:"conversation_id"`
	Title                string   `json:"title,omitempty"`
	WorkspaceURIs        []string `json:"workspace_uris,omitempty"`
	ParentConversationID string   `json:"parent_conversation_id,omitempty"`
	NestingDepth         int      `json:"nesting_depth,omitempty"`
	AppDataDir           string   `json:"app_data_dir,omitempty"`
	LastModifiedTime     string   `json:"last_modified_time,omitempty"`
}

type agyDBCache struct {
	Version  int                 `json:"version"`
	DBSize   int64               `json:"db_size"`
	DBModUTC string              `json:"db_mod_utc"`
	Rows     map[string]agyDBRow `json:"rows"`
}

func resolvePythonExe(cfg *config.Config) string {
	cands := []string{}
	if cfg != nil && strings.TrimSpace(cfg.DecoderPython) != "" {
		cands = append(cands, strings.TrimSpace(cfg.DecoderPython))
	}
	cands = append(cands, "python", "python3")
	for _, c := range cands {
		if filepath.IsAbs(c) {
			if fi, err := os.Stat(c); err == nil && !fi.IsDir() {
				return c
			}
			continue
		}
		if found, err := exec.LookPath(c); err == nil {
			return found
		}
	}
	return ""
}

const agyDBQueryScript = `import json, sqlite3, sys
db = sys.argv[1]
conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
rows = {}
for cid, title, ws_json, parent, depth, app_dir, mod in conn.execute(
    "SELECT conversation_id, title, workspace_uris, parent_conversation_id, nesting_depth, app_data_dir, last_modified_time FROM conversation_summaries"
):
    ws = []
    if ws_json:
        try:
            parsed = json.loads(ws_json)
            if isinstance(parsed, list):
                ws = [str(x) for x in parsed if isinstance(x, str)]
        except Exception:
            pass
    rows[str(cid)] = {
        "conversation_id": str(cid),
        "title": str(title or ""),
        "workspace_uris": ws,
        "parent_conversation_id": str(parent or ""),
        "nesting_depth": int(depth or 0),
        "app_data_dir": str(app_dir or "antigravity"),
        "last_modified_time": str(mod or ""),
    }
print(json.dumps(rows, ensure_ascii=True))`

func loadAgyDBSummary(clientHome string, cfg *config.Config) map[string]agyDBRow {
	agyRoot := cfg.ResolveAntigravityRoot()
	dbPath := filepath.Join(agyRoot, "conversation_summaries.db")
	fi, err := os.Stat(dbPath)
	if err != nil || fi.IsDir() || fi.Size() <= 0 {
		return map[string]agyDBRow{}
	}
	modUTC := fi.ModTime().UTC().Format(time.RFC3339Nano)
	cachePath := filepath.Join(clientHome, "agy-db-cache.json")
	var cache agyDBCache
	if clientHome != "" && config.ReadJSONFile(cachePath, &cache) == nil &&
		cache.DBSize == fi.Size() && cache.DBModUTC == modUTC && cache.Rows != nil {
		return cache.Rows
	}

	py := resolvePythonExe(cfg)
	if py == "" {
		if cache.Rows != nil {
			return cache.Rows
		}
		return map[string]agyDBRow{}
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, py, "-c", agyDBQueryScript, dbPath)
	cmd.Env = append(os.Environ(), "PYTHONUTF8=1", "PYTHONIOENCODING=utf-8")
	platform.HideChildWindow(cmd)
	out, qerr := cmd.Output()
	if qerr != nil {
		if cache.Rows != nil {
			return cache.Rows
		}
		return map[string]agyDBRow{}
	}
	var parsed map[string]agyDBRow
	if json.Unmarshal(out, &parsed) != nil || parsed == nil {
		if cache.Rows != nil {
			return cache.Rows
		}
		return map[string]agyDBRow{}
	}
	if clientHome != "" {
		_ = config.WriteJSONAtomic(cachePath, agyDBCache{
			Version:  1,
			DBSize:   fi.Size(),
			DBModUTC: modUTC,
			Rows:     parsed,
		})
	}
	return parsed
}

type agyStageMeta struct {
	Version      int    `json:"version"`
	HeaderLine   string `json:"header_line"`
	Cwd          string `json:"cwd"`
	SourceSize   int64  `json:"source_size"`
	SourceModUTC string `json:"source_mod_utc"`
}

func resolveAntigravityWorkspace(dbRow agyDBRow, hasDB bool, meta *AgyMeta) (cwd string, wsPaths []string) {
	seen := map[string]bool{}
	add := func(raw string) {
		p := FileURIToPath(raw)
		if p == "" {
			return
		}
		low := strings.ToLower(p)
		if !seen[low] {
			seen[low] = true
			wsPaths = append(wsPaths, p)
		}
		if cwd == "" {
			cwd = p
		}
	}
	if hasDB {
		for _, uri := range dbRow.WorkspaceURIs {
			add(uri)
		}
	}
	if meta != nil {
		if meta.Cwd != "" {
			add(meta.Cwd)
		}
		for _, p := range meta.WorkspacePaths {
			add(p)
		}
	}
	return cwd, wsPaths
}

func stageAntigravitySession(clientHome, cid, srcPath, cwd string, wsPaths []string, parentID string, nestingDepth int, appDataDir string) (string, int64, error) {
	srcFi, err := os.Stat(srcPath)
	if err != nil || srcFi.IsDir() || srcFi.Size() <= 0 {
		return "", 0, err
	}
	srcModUTC := srcFi.ModTime().UTC().Format(time.RFC3339Nano)

	stageDir := filepath.Join(clientHome, "agy-stage")
	if err := os.MkdirAll(stageDir, 0o700); err != nil {
		return "", 0, err
	}
	stagedPath := filepath.Join(stageDir, cid+".jsonl")
	metaPath := filepath.Join(stageDir, cid+".meta.json")

	var sm agyStageMeta
	hasMeta := config.ReadJSONFile(metaPath, &sm) == nil && sm.HeaderLine != ""
	if hasMeta && sm.SourceSize == srcFi.Size() && sm.SourceModUTC == srcModUTC && (sm.Cwd != "" || cwd == "") {
		if stFi, serr := os.Stat(stagedPath); serr == nil && stFi.Size() > 0 {
			return stagedPath, stFi.Size(), nil
		}
	}

	// Preserve existing non-empty header line to keep evm3 prefix bytes deterministic across appends.
	headerLine := ""
	headerCwd := cwd
	if hasMeta && (sm.Cwd != "" || cwd == "") {
		headerLine = sm.HeaderLine
		headerCwd = sm.Cwd
	} else {
		if appDataDir == "" {
			appDataDir = "antigravity"
		}
		hdr := struct {
			Type                 string   `json:"type"`
			Version              int      `json:"version"`
			ID                   string   `json:"id"`
			Cwd                  string   `json:"cwd"`
			WorkspacePaths       []string `json:"workspace_paths,omitempty"`
			ParentConversationID string   `json:"parent_conversation_id,omitempty"`
			NestingDepth         int      `json:"nesting_depth,omitempty"`
			AppDataDir           string   `json:"app_data_dir,omitempty"`
		}{
			Type:                 "antigravity_session",
			Version:              1,
			ID:                   cid,
			Cwd:                  cwd,
			WorkspacePaths:       wsPaths,
			ParentConversationID: parentID,
			NestingDepth:         nestingDepth,
			AppDataDir:           appDataDir,
		}
		hb, merr := json.Marshal(hdr)
		if merr != nil {
			return "", 0, merr
		}
		headerLine = string(hb)
	}

	inFile, err := os.Open(srcPath)
	if err != nil {
		return "", 0, err
	}
	defer inFile.Close()

	tmpPath := fmt.Sprintf("%s.%d.tmp", stagedPath, time.Now().UnixNano())
	outFile, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return "", 0, err
	}
	bw := bufio.NewWriterSize(outFile, 64*1024)
	if _, err := bw.WriteString(headerLine + "\n"); err != nil {
		outFile.Close()
		_ = os.Remove(tmpPath)
		return "", 0, err
	}

	br := bufio.NewReaderSize(inFile, 64*1024)
	wroteEvents := 0
	for {
		line, rerr := br.ReadBytes('\n')
		if len(line) > 0 && bytes.HasSuffix(line, []byte("\n")) {
			trimmed := bytes.TrimSpace(line)
			if len(trimmed) > 0 {
				if _, werr := bw.Write(trimmed); werr != nil {
					outFile.Close()
					_ = os.Remove(tmpPath)
					return "", 0, werr
				}
				if werr := bw.WriteByte('\n'); werr != nil {
					outFile.Close()
					_ = os.Remove(tmpPath)
					return "", 0, werr
				}
				wroteEvents++
			}
		}
		if rerr != nil {
			break
		}
	}
	if err := bw.Flush(); err != nil {
		outFile.Close()
		_ = os.Remove(tmpPath)
		return "", 0, err
	}
	if err := outFile.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return "", 0, err
	}
	if wroteEvents == 0 {
		_ = os.Remove(tmpPath)
		return "", 0, nil
	}
	if err := os.Rename(tmpPath, stagedPath); err != nil {
		_ = os.Remove(tmpPath)
		return "", 0, err
	}
	stFi, err := os.Stat(stagedPath)
	if err != nil {
		return "", 0, err
	}
	_ = config.WriteJSONAtomic(metaPath, agyStageMeta{
		Version:      1,
		HeaderLine:   headerLine,
		Cwd:          headerCwd,
		SourceSize:   srcFi.Size(),
		SourceModUTC: srcModUTC,
	})
	return stagedPath, stFi.Size(), nil
}

// DiscoverAntigravitySessions scans Antigravity brain transcripts and stages stable antigravity-session-jsonl-v1 files.
func DiscoverAntigravitySessions(clientHome string, cfg *config.Config, since time.Time) ([]SourceSession, []string) {
	if strings.TrimSpace(clientHome) == "" || cfg == nil {
		return nil, nil
	}
	brainRoot := filepath.Join(cfg.ResolveAntigravityRoot(), "brain")
	entries, err := os.ReadDir(brainRoot)
	if err != nil {
		return nil, nil
	}

	dbRows := loadAgyDBSummary(clientHome, cfg)
	metas := LoadAllAgyMeta(clientHome)

	var out []SourceSession
	var errs []string
	for _, ent := range entries {
		if !ent.IsDir() {
			continue
		}
		cid := strings.TrimSpace(ent.Name())
		if cid == "" {
			continue
		}
		srcPath := filepath.Join(brainRoot, cid, ".system_generated", "logs", "transcript.jsonl")
		fi, serr := os.Stat(srcPath)
		if serr != nil || fi.IsDir() || fi.Size() <= 0 {
			continue
		}
		if !since.IsZero() && fi.ModTime().UTC().Before(since) {
			continue
		}
		dbRow, hasDB := dbRows[cid]
		if hasDB && (strings.TrimSpace(dbRow.ParentConversationID) != "" || dbRow.NestingDepth > 0) {
			continue
		}
		meta := metas[cid]
		cwd, wsPaths := resolveAntigravityWorkspace(dbRow, hasDB, meta)
		stagedPath, stagedSize, stErr := stageAntigravitySession(
			clientHome, cid, srcPath, cwd, wsPaths,
			dbRow.ParentConversationID, dbRow.NestingDepth, dbRow.AppDataDir,
		)
		if stErr != nil {
			errs = append(errs, "antigravity_stage_failed")
			continue
		}
		if stagedPath == "" || stagedSize <= 0 {
			continue
		}
		proj := cfg.ResolveProject(cwd)
		out = append(out, SourceSession{
			SessionID:      cid,
			Tool:           "antigravity",
			SourceFormat:   FormatAntigravity,
			TranscriptPath: stagedPath,
			WorkspacePath:  cwd,
			Project:        proj,
			FileBytes:      stagedSize,
			ModTimeUTC:     fi.ModTime().UTC().Format(time.RFC3339Nano),
		})
	}
	return out, errs
}

// SyncAntigravitySession performs a bounded single-session sync (used on Stop hook).
func SyncAntigravitySession(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, cid string) (bool, error) {
	if strings.TrimSpace(cid) == "" || IsPaused(clientHome) || !config.CollectorEnabled(pol, "antigravity") {
		return false, nil
	}
	srcPath := filepath.Join(cfg.ResolveAntigravityRoot(), "brain", cid, ".system_generated", "logs", "transcript.jsonl")
	fi, err := os.Stat(srcPath)
	if err != nil || fi.IsDir() || fi.Size() <= 0 {
		return false, nil
	}
	dbRows := loadAgyDBSummary(clientHome, cfg)
	dbRow, hasDB := dbRows[cid]
	if hasDB && (strings.TrimSpace(dbRow.ParentConversationID) != "" || dbRow.NestingDepth > 0) {
		return false, nil
	}
	meta := LoadAgyMeta(clientHome, cid)
	cwd, wsPaths := resolveAntigravityWorkspace(dbRow, hasDB, meta)
	stagedPath, stagedSize, err := stageAntigravitySession(
		clientHome, cid, srcPath, cwd, wsPaths,
		dbRow.ParentConversationID, dbRow.NestingDepth, dbRow.AppDataDir,
	)
	if err != nil || stagedPath == "" || stagedSize <= 0 {
		return false, err
	}
	proj := cfg.ResolveProject(cwd)
	if config.IsSessionExcluded(cfg, pol, cid, cwd, proj) {
		return false, nil
	}
	return syncOneSession(ctx, clientHome, cfg, client, SourceSession{
		SessionID:      cid,
		Tool:           "antigravity",
		SourceFormat:   FormatAntigravity,
		TranscriptPath: stagedPath,
		WorkspacePath:  cwd,
		Project:        proj,
		FileBytes:      stagedSize,
		ModTimeUTC:     fi.ModTime().UTC().Format(time.RFC3339Nano),
	})
}

func sha256Hex(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

func syncAntigravityTitles(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client) (int, error) {
	dbRows := loadAgyDBSummary(clientHome, cfg)
	if len(dbRows) == 0 {
		return 0, nil
	}
	statePath := filepath.Join(clientHome, "agy-titles-synced.json")
	var st syncedTitlesState
	if err := config.ReadJSONFile(statePath, &st); err != nil {
		st.Titles = map[string]string{}
	}
	if st.Titles == nil {
		st.Titles = map[string]string{}
	}

	var sids []string
	for cid := range dbRows {
		sids = append(sids, cid)
	}
	sort.Strings(sids)

	type titleItem struct {
		SessionID string `json:"session_id"`
		Title     string `json:"title"`
		UpdatedAt string `json:"updated_at,omitempty"`
	}
	var diffs []titleItem
	for _, cid := range sids {
		row := dbRows[cid]
		if strings.TrimSpace(row.ParentConversationID) != "" || row.NestingDepth > 0 {
			continue
		}
		title := formatSessionTitle(row.Title)
		if title == "" {
			continue
		}
		var rec SessionState
		_ = config.ReadJSONFile(SessionStatePath(clientHome, cid), &rec)
		ws := rec.WorkspacePath
		if ws == "" {
			ws, _ = resolveAntigravityWorkspace(row, true, nil)
		}
		proj := ""
		if ws != "" {
			proj = cfg.ResolveProject(ws)
		}
		if config.IsSessionExcluded(cfg, pol, cid, ws, proj) {
			continue
		}
		if st.Titles[cid] == title {
			continue
		}
		diffs = append(diffs, titleItem{SessionID: cid, Title: title, UpdatedAt: strings.TrimSpace(row.LastModifiedTime)})
	}
	if len(diffs) == 0 {
		return 0, nil
	}
	synced := 0
	for off := 0; off < len(diffs); off += 100 {
		end := off + 100
		if end > len(diffs) {
			end = len(diffs)
		}
		batch := diffs[off:end]
		seedRaw, _ := json.Marshal(batch)
		reqID := "agy-titles-" + sha256Hex(cfg.DeviceID+"|"+string(seedRaw))[:20]
		resp, rerr := client.CallTool(ctx, "session_archive_title_sync", map[string]any{
			"device_id":  cfg.DeviceID,
			"titles":     batch,
			"request_id": reqID,
		}, reqID, 0)
		if rerr != nil {
			break
		}
		okFlag, _ := resp["ok"].(bool)
		if !okFlag {
			break
		}
		for _, item := range batch {
			st.Titles[item.SessionID] = item.Title
			synced++
		}
	}
	if synced > 0 {
		st.Version = 1
		st.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
		_ = config.WriteJSONAtomic(statePath, &st)
	}
	return synced, nil
}
