package collector

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
)

func TestStreamingEvm3UploadAndExclusionsAndTitles(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}

	// Build a >700KB transcript (spans 3 x 256KB chunks)
	line1 := `{"type":"session_meta","payload":{"id":"allowed-sess-1","cwd":"D:\\Work\\app"}}` + "\n"
	chunkPad := strings.Repeat(`{"type":"msg","text":"0123456789abcdef"}`+"\n", 18000)
	fullData := line1 + chunkPad
	allowedPath := filepath.Join(sessDir, "allowed.jsonl")
	if err := os.WriteFile(allowedPath, []byte(fullData), 0o600); err != nil {
		t.Fatal(err)
	}
	excludedPath := filepath.Join(sessDir, "excluded.jsonl")
	if err := os.WriteFile(excludedPath, []byte(`{"type":"session_meta","payload":{"id":"01a1e1f9-secret","cwd":"D:\\Work\\app"}}`+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	indexContent := `{"id":"01a1e1f9-secret","thread_name":"Private Chat","updated_at":"2026-11-28T01:00:00Z"}` + "\n" +
		`{"id":"allowed-sess-1","thread_name":"Allowed Chat","updated_at":"2026-11-28T01:00:00Z"}` + "\n"
	if err := os.WriteFile(filepath.Join(codexRoot, "session_index.jsonl"), []byte(indexContent), 0o600); err != nil {
		t.Fatal(err)
	}

	var uploadedBytes int64
	var seenBaseBytes []int64
	var syncedTitles []string
	var sawExcluded bool

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var rpc struct {
			Params struct {
				Name      string         `json:"name"`
				Arguments map[string]any `json:"arguments"`
			} `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&rpc)
		args := rpc.Params.Arguments
		var res map[string]any
		switch rpc.Params.Name {
		case "session_archive_upload":
			sid, _ := args["session_id"].(string)
			if strings.HasPrefix(sid, "01a1e1f9") {
				sawExcluded = true
			}
			b64, _ := args["content_b64"].(string)
			raw, _ := base64.StdEncoding.DecodeString(b64)
			off := int64(args["offset"].(float64))
			tot := int64(args["total_bytes"].(float64))
			bb := int64(args["base_bytes"].(float64))
			seenBaseBytes = append(seenBaseBytes, bb)
			uploadedBytes += int64(len(raw))
			if off+int64(len(raw)) >= tot {
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": tot}
			} else {
				res = map[string]any{"authenticated_user": "user-1", "status": "receiving", "next_offset": off + int64(len(raw))}
			}
		case "session_archive_title_sync":
			for _, item := range args["titles"].([]any) {
				m := item.(map[string]any)
				syncedTitles = append(syncedTitles, m["session_id"].(string))
			}
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{
		ExcludedSessionIDs: []string{"01a1e1f9*"},
		Collectors:         []string{"codex"},
	}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sawExcluded {
		t.Fatalf("unexpected initial sync: sum=%+v sawExcluded=%v", sum, sawExcluded)
	}
	if uploadedBytes != int64(len(fullData)) {
		t.Fatalf("uploadedBytes=%d want=%d", uploadedBytes, len(fullData))
	}
	if len(syncedTitles) != 1 || syncedTitles[0] != "allowed-sess-1" {
		t.Fatalf("unexpected synced titles: %v", syncedTitles)
	}

	// Append 50KB delta and verify ONLY delta bytes are uploaded via evm3 base_bytes!
	delta := strings.Repeat(`{"type":"msg","text":"delta-tail"}`+"\n", 1400)
	f, err := os.OpenFile(allowedPath, os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = f.WriteString(delta)
	_ = f.Close()

	uploadedBytes = 0
	seenBaseBytes = nil
	sum2 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum2.Uploaded != 1 {
		t.Fatalf("expected delta upload count=1, got %+v", sum2)
	}
	if uploadedBytes != int64(len(delta)) {
		t.Fatalf("expected incremental tail bytes=%d, got=%d", len(delta), uploadedBytes)
	}
	if len(seenBaseBytes) == 0 || seenBaseBytes[0] != int64(len(fullData)) {
		t.Fatalf("expected evm3 base_bytes=%d, got=%v", len(fullData), seenBaseBytes)
	}
}
