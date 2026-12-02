package collector

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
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

func TestLegacyPS1MigrationAndUnixMsOrder(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sid := "01a21e42-e72e-7e63-b962-19343a6659c7"
	initial := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":"D:\\Work\\app"}}` + "\n" + `{"type":"msg","text":"hi"}` + "\n"
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, []byte(initial), 0o600); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte(initial))
	initialSHA := hex.EncodeToString(sum[:])

	const legacyOrder int64 = 1795763278536
	legacyState := SessionState{
		Version:               1,
		SessionID:             sid,
		TranscriptPath:        sessPath,
		SourceBytes:           int64(len(initial)),
		MaxSourceOrder:        legacyOrder,
		SourceOrder:           legacyOrder,
		CurrentSHA256:         initialSHA,
		AnchorConfirmedSHA256: initialSHA,
	}
	if err := config.WriteJSONAtomic(LegacySessionStatePath(clientHome, sid), &legacyState); err != nil {
		t.Fatal(err)
	}

	var uploadCalls int
	var seenOrders []int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var rpc struct {
			Params struct {
				Name      string         `json:"name"`
				Arguments map[string]any `json:"arguments"`
			} `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&rpc)
		res := map[string]any{"authenticated_user": "user-1", "ok": true}
		if rpc.Params.Name == "session_archive_upload" {
			uploadCalls++
			seenOrders = append(seenOrders, int64(rpc.Params.Arguments["source_order"].(float64)))
			res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": rpc.Params.Arguments["total_bytes"]}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1", CodexRoot: codexRoot}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	// 1. Unchanged file must skip via legacy state without calling server.
	sum1 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum1.Uploaded != 0 || uploadCalls != 0 {
		t.Fatalf("expected 0 uploads for unchanged legacy session, got uploaded=%d calls=%d", sum1.Uploaded, uploadCalls)
	}

	// 2. Append to file -> must upload with source_order > legacyOrder (13-digit Unix ms).
	f, err := os.OpenFile(sessPath, os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = f.WriteString(`{"type":"msg","text":"delta"}` + "\n")
	_ = f.Close()

	sum2 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum2.Uploaded != 1 || len(seenOrders) == 0 || seenOrders[len(seenOrders)-1] <= legacyOrder {
		t.Fatalf("expected upload with order > %d, sum=%+v seenOrders=%v", legacyOrder, sum2, seenOrders)
	}

	// 3. Poisoned Go 2.0.0 UUID state (low order + bogus anchor != legacy anchor) must reset & re-upload.
	poisoned := SessionState{
		Version:               1,
		SessionID:             sid,
		TranscriptPath:        sessPath,
		SourceOrder:           716,
		MaxSourceOrder:        716,
		CurrentSHA256:         "deadbeef",
		AnchorConfirmedSHA256: "deadbeef",
		AnchorConfirmedBytes:  262144,
	}
	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &poisoned); err != nil {
		t.Fatal(err)
	}
	beforeCalls := uploadCalls
	sum3 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum3.Uploaded != 1 || uploadCalls <= beforeCalls || seenOrders[len(seenOrders)-1] <= legacyOrder {
		t.Fatalf("expected poisoned state recovery upload, sum=%+v calls=%d->%d seenOrders=%v", sum3, beforeCalls, uploadCalls, seenOrders)
	}
}

func TestStalePartialDoesNotConfirm(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sid := "01a21e42-stale-test-000000000001"
	data := `{"type":"session_meta","payload":{"id":"` + sid + `"}}` + "\n" + strings.Repeat("x", ChunkBytes+1024)
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		txt := `{"authenticated_user":"user-1","status":"stale"}`
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": txt}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1", CodexRoot: codexRoot}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 0 || sum.PendingFailed != 1 {
		t.Fatalf("expected stale partial to fail and not upload, got %+v", sum)
	}
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &st); err != nil {
		t.Fatal(err)
	}
	if st.AnchorConfirmedSHA256 != "" {
		t.Fatalf("stale partial must NOT confirm AnchorConfirmedSHA256, got %q", st.AnchorConfirmedSHA256)
	}
	if st.MaxSourceOrder <= st.SourceOrder {
		t.Fatalf("expected MaxSourceOrder (%d) > SourceOrder (%d) after stale rejection", st.MaxSourceOrder, st.SourceOrder)
	}
}

func TestArchiveBaseUnavailableFallsBackToFullUpload(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sid := "01a12de1-base-unavail-000000000001"
	prefix := `{"type":"session_meta","payload":{"id":"` + sid + `"}}` + "\n" + strings.Repeat("a", 50000)
	tail := strings.Repeat("b", 50000)
	full := prefix + tail
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, []byte(full), 0o600); err != nil {
		t.Fatal(err)
	}
	pSum := sha256.Sum256([]byte(prefix))
	pSHA := hex.EncodeToString(pSum[:])
	fSum := sha256.Sum256([]byte(full))
	fSHA := hex.EncodeToString(fSum[:])

	seed := SessionState{
		Version:               1,
		SessionID:             sid,
		TranscriptPath:        sessPath,
		AnchorConfirmedSHA256: pSHA,
		AnchorConfirmedBytes:  int64(len(prefix)),
		SourceOrder:           minUnixMilliOrder + 10,
		MaxSourceOrder:        minUnixMilliOrder + 10,
	}
	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &seed); err != nil {
		t.Fatal(err)
	}

	var calls int
	var seenFallbackFull bool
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
		isErr := false
		if rpc.Params.Name == "session_archive_upload" {
			calls++
			if bb, _ := args["base_bytes"].(float64); bb > 0 {
				res = map[string]any{"authenticated_user": "user-1", "error": "archive_base_unavailable"}
				isErr = true
			} else {
				off := int64(args["offset"].(float64))
				if off == 0 {
					seenFallbackFull = true
				}
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": args["total_bytes"]}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1", CodexRoot: codexRoot}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 || !seenFallbackFull || calls != 2 {
		t.Fatalf("expected clean fallback to offset 0, sum=%+v seenFallbackFull=%v calls=%d", sum, seenFallbackFull, calls)
	}
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &st); err != nil {
		t.Fatal(err)
	}
	if st.AnchorConfirmedSHA256 != fSHA || st.AnchorConfirmedBytes != int64(len(full)) {
		t.Fatalf("unexpected confirmed state after fallback: %+v", st)
	}
}

func TestMultiTickLargeFileReusesSourceOrderAndResumesOffset(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sid := "01a13da9-multitick-000000000001"
	full := `{"type":"session_meta","payload":{"id":"` + sid + `"}}` + "\n" + strings.Repeat("z", 2*ChunkBytes+1024)
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, []byte(full), 0o600); err != nil {
		t.Fatal(err)
	}

	type seenCall struct {
		offset int64
		order  int64
	}
	var calls []seenCall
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
		if rpc.Params.Name == "session_archive_upload" {
			off := int64(args["offset"].(float64))
			tot := int64(args["total_bytes"].(float64))
			ord := int64(args["source_order"].(float64))
			calls = append(calls, seenCall{offset: off, order: ord})
			b64 := args["content_b64"].(string)
			raw, _ := base64.StdEncoding.DecodeString(b64)
			if off+int64(len(raw)) >= tot {
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": tot}
			} else {
				res = map[string]any{"authenticated_user": "user-1", "status": "receiving", "next_offset": off + int64(len(raw))}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1", CodexRoot: codexRoot, UploadChunksPerSession: 1}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	// Tick 1: chunk 0
	s1 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if s1.Uploaded != 0 || s1.PendingFailed != 0 || len(calls) != 1 || calls[0].offset != 0 {
		t.Fatalf("unexpected tick 1: sum=%+v calls=%+v", s1, calls)
	}
	// Tick 2: chunk 1, must reuse exact source_order and start at ChunkBytes
	s2 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if s2.Uploaded != 0 || s2.PendingFailed != 0 || len(calls) != 2 || calls[1].offset != ChunkBytes || calls[1].order != calls[0].order {
		t.Fatalf("unexpected tick 2: sum=%+v calls=%+v", s2, calls)
	}
	// Tick 3: chunk 2, completes & archives with same source_order
	s3 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if s3.Uploaded != 1 || s3.PendingFailed != 0 || len(calls) != 3 || calls[2].offset != 2*ChunkBytes || calls[2].order != calls[0].order {
		t.Fatalf("unexpected tick 3: sum=%+v calls=%+v", s3, calls)
	}
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &st); err != nil {
		t.Fatal(err)
	}
	if st.InFlightSHA256 != "" || st.InFlightOffset != 0 {
		t.Fatalf("expected cleared in-flight markers after completion, got %+v", st)
	}
}

func TestUploadMetadataConflictReconcilesHistoricalProject(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sid := "01a1afd3-hist-proj-000000000001"
	ws := filepath.Join(t.TempDir(), "integrated")
	data := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + func() string { b, _ := json.Marshal(ws); return string(b) }() + `}}` + "\n" + `{"type":"msg","text":"hi"}` + "\n"
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}

	var seenProjects []string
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
		isErr := false
		if rpc.Params.Name == "session_archive_upload" {
			proj, _ := args["project"].(string)
			seenProjects = append(seenProjects, proj)
			if proj == "automation_control" {
				res = map[string]any{"authenticated_user": "user-1", "error": "upload_metadata_conflict"}
				isErr = true
			} else {
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": args["total_bytes"]}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
		Projects:     map[string]string{ws: "automation_control"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected reconciled archive, got %+v (seenProjects=%v)", sum, seenProjects)
	}
	if len(seenProjects) != 2 || seenProjects[0] != "automation_control" || seenProjects[1] != "" {
		t.Fatalf("expected fallback from automation_control to empty project, got %v", seenProjects)
	}
}

func TestUploadMetadataConflictWithBaseBytes(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sid := "01a1afd3-base-conflict-000000000001"
	ws := filepath.Join(t.TempDir(), "integrated")
	prefix := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + func() string { b, _ := json.Marshal(ws); return string(b) }() + `}}` + "\n" + strings.Repeat("a", 50000)
	full := prefix + strings.Repeat("b", 50000)
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, []byte(full), 0o600); err != nil {
		t.Fatal(err)
	}
	pSum := sha256.Sum256([]byte(prefix))
	pSHA := hex.EncodeToString(pSum[:])
	seed := SessionState{
		Version:               1,
		SessionID:             sid,
		TranscriptPath:        sessPath,
		AnchorConfirmedSHA256: pSHA,
		AnchorConfirmedBytes:  int64(len(prefix)),
		SourceOrder:           minUnixMilliOrder + 10,
		MaxSourceOrder:        minUnixMilliOrder + 10,
	}
	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &seed); err != nil {
		t.Fatal(err)
	}

	var seenProjects []string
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
		isErr := false
		if rpc.Params.Name == "session_archive_upload" {
			proj, _ := args["project"].(string)
			seenProjects = append(seenProjects, proj)
			if proj == "automation_control" {
				res = map[string]any{"authenticated_user": "user-1", "error": "upload_metadata_conflict"}
				isErr = true
			} else {
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": args["total_bytes"]}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
		Projects:     map[string]string{ws: "automation_control"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected reconciled archive with baseBytes>0, got %+v (seenProjects=%v)", sum, seenProjects)
	}
	if len(seenProjects) != 2 || seenProjects[0] != "automation_control" || seenProjects[1] != "" {
		t.Fatalf("expected fallback from automation_control to empty project, got %v", seenProjects)
	}
}

func writeCollectorTestSession(t *testing.T, codexRoot, sid, ws string, prefix, suffix []byte) (string, string, string) {
	t.Helper()
	sessDir := filepath.Join(codexRoot, "sessions", "2026", "11")
	if err := os.MkdirAll(sessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	full := append(append([]byte{}, prefix...), suffix...)
	sessPath := filepath.Join(sessDir, "rollout-"+sid+".jsonl")
	if err := os.WriteFile(sessPath, full, 0o600); err != nil {
		t.Fatal(err)
	}
	pSum := sha256.Sum256(prefix)
	fSum := sha256.Sum256(full)
	return sessPath, hex.EncodeToString(pSum[:]), hex.EncodeToString(fSum[:])
}

func payloadSignatureForTest(args map[string]any) string {
	raw, _ := json.Marshal(args)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func TestResumeLegacy203FullInFlightPastBaseBytesNoConflict(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sid := "01a13da9-legacy-203-0000-000000000001"
	ws := filepath.Join(t.TempDir(), "proj")
	wsJSON, _ := json.Marshal(ws)
	header := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + string(wsJSON) + `}}` + "\n"
	prefix := append([]byte(header), []byte(strings.Repeat("a", 300000-len(header)))...)
	suffix := []byte(strings.Repeat("b", 300000)) // total 600000 (> 2 * 262144), InFlightOffset=524288 > 300000
	sessPath, pSHA, fSHA := writeCollectorTestSession(t, codexRoot, sid, ws, prefix, suffix)
	totalBytes := int64(len(prefix) + len(suffix))
	inFlightOff := int64(2 * ChunkBytes) // 524288, exact 2.0.3 stuck shape

	order := minUnixMilliOrder + 500
	seed := SessionState{
		Version:               1,
		SessionID:             sid,
		TranscriptPath:        sessPath,
		WorkspacePath:         ws,
		Project:               "proj",
		SourceBytes:           totalBytes,
		SourceOrder:           order,
		MaxSourceOrder:        order,
		CurrentSHA256:         fSHA,
		AnchorConfirmedSHA256: pSHA,
		AnchorConfirmedBytes:  int64(len(prefix)),
		InFlightSHA256:        fSHA,
		InFlightOffset:        inFlightOff,
		AnchorError:           "request_id_conflict: request_id_conflict",
	}
	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &seed); err != nil {
		t.Fatal(err)
	}

	rem := totalBytes - inFlightOff
	priorReqID := fmt.Sprintf("go-%s-%d-%d-%d", sid[:8], order, inFlightOff, rem)
	seenReqIDs := map[string]string{}
	var seenOffsets []int64
	var seenBaseBytes []int64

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
		isErr := false
		if rpc.Params.Name == "session_archive_upload" {
			rid, _ := args["request_id"].(string)
			sig := payloadSignatureForTest(args)
			if prev, exists := seenReqIDs[rid]; exists && prev != sig {
				res = map[string]any{"authenticated_user": "user-1", "error": "request_id_conflict"}
				isErr = true
			} else {
				seenReqIDs[rid] = sig
				off := int64(args["offset"].(float64))
				bb := int64(args["base_bytes"].(float64))
				seenOffsets = append(seenOffsets, off)
				seenBaseBytes = append(seenBaseBytes, bb)
				if bb != 0 {
					res = map[string]any{"authenticated_user": "user-1", "error": "request_id_conflict"}
					isErr = true
				} else if rid != priorReqID {
					t.Errorf("expected preserved full reqID %q, got %q", priorReqID, rid)
					res = map[string]any{"authenticated_user": "user-1", "error": "unexpected_reqid"}
					isErr = true
				} else {
					res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": totalBytes, "archive_id": 99}
				}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
		Projects:     map[string]string{ws: "proj"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected clean resume & heal, got %+v", sum)
	}
	if len(seenOffsets) != 1 || seenOffsets[0] != inFlightOff || seenBaseBytes[0] != 0 {
		t.Fatalf("expected single final-chunk resume in full mode, got offsets=%v baseBytes=%v", seenOffsets, seenBaseBytes)
	}
	var after SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &after); err != nil {
		t.Fatal(err)
	}
	if !strings.EqualFold(after.AnchorConfirmedSHA256, fSHA) || after.AnchorError != "" || after.InFlightOffset != 0 {
		t.Fatalf("unexpected post-heal state: %+v", after)
	}
}

func TestFullFallbackPersistsInFlightModeAcrossTicks(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sid := "01a13da9-fallback-mode-000000000002"
	ws := filepath.Join(t.TempDir(), "proj")
	wsJSON, _ := json.Marshal(ws)
	header := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + string(wsJSON) + `}}` + "\n"
	prefix := append([]byte(header), []byte(strings.Repeat("a", 400000-len(header)))...)
	suffix := []byte(strings.Repeat("b", 200000)) // total 600000 -> 3 chunks in full mode (0, 262144, 524288)
	sessPath, pSHA, fSHA := writeCollectorTestSession(t, codexRoot, sid, ws, prefix, suffix)
	totalBytes := int64(len(prefix) + len(suffix))

	order := minUnixMilliOrder + 600
	seed := SessionState{
		Version:               1,
		SessionID:             sid,
		TranscriptPath:        sessPath,
		AnchorConfirmedSHA256: pSHA,
		AnchorConfirmedBytes:  int64(len(prefix)),
		SourceOrder:           order,
		MaxSourceOrder:        order,
	}
	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &seed); err != nil {
		t.Fatal(err)
	}

	type callRecord struct {
		offset    int64
		baseBytes int64
		reqID     string
	}
	var calls []callRecord
	reqPayloads := map[string]string{}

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
		isErr := false
		if rpc.Params.Name == "session_archive_upload" {
			rid, _ := args["request_id"].(string)
			sig := payloadSignatureForTest(args)
			if prev, ok := reqPayloads[rid]; ok && prev != sig {
				res = map[string]any{"authenticated_user": "user-1", "error": "request_id_conflict"}
				isErr = true
			} else {
				reqPayloads[rid] = sig
				off := int64(args["offset"].(float64))
				bb := int64(args["base_bytes"].(float64))
				b64, _ := args["content_b64"].(string)
				raw, _ := base64.StdEncoding.DecodeString(b64)
				calls = append(calls, callRecord{offset: off, baseBytes: bb, reqID: rid})
				if bb > 0 {
					res = map[string]any{"authenticated_user": "user-1", "error": "archive_base_unavailable"}
					isErr = true
				} else if off+int64(len(raw)) >= totalBytes {
					res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": totalBytes, "archive_id": 101}
				} else {
					res = map[string]any{"authenticated_user": "user-1", "status": "receiving", "next_offset": off + int64(len(raw))}
				}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:                    srv.URL,
		ExpectedUser:           "user-1",
		DeviceID:               "dev-1",
		CodexRoot:              codexRoot,
		Projects:               map[string]string{ws: "proj"},
		UploadChunksPerSession: 1,
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum1 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum1.PendingFailed != 0 || sum1.Uploaded != 0 {
		t.Fatalf("tick 1 unexpected summary: %+v", sum1)
	}
	var mid SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &mid); err != nil {
		t.Fatal(err)
	}
	if !mid.InFlightFull || mid.InFlightOffset != ChunkBytes || mid.InFlightSHA256 != fSHA {
		t.Fatalf("expected InFlightFull=true at 262144, got %+v", mid)
	}

	sum2 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum2.PendingFailed != 0 || sum2.Uploaded != 0 {
		t.Fatalf("tick 2 unexpected summary: %+v", sum2)
	}
	sum3 := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum3.PendingFailed != 0 || sum3.Uploaded != 1 {
		t.Fatalf("tick 3 expected archived, got %+v", sum3)
	}
	if len(calls) != 4 {
		t.Fatalf("expected 4 upload calls (1 failed delta + 3 full chunks), got %d: %+v", len(calls), calls)
	}
	if calls[0].baseBytes != 400000 || calls[1].baseBytes != 0 || calls[2].baseBytes != 0 || calls[3].baseBytes != 0 {
		t.Fatalf("unexpected baseBytes sequence: %+v", calls)
	}
	if calls[2].offset != ChunkBytes || calls[3].offset != 2*ChunkBytes {
		t.Fatalf("unexpected offset progression: %+v", calls)
	}
}

func TestRequestIDConflictReconcilesViaStatusReadback(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sid := "01a1584c-status-reconcile-00000003"
	ws := filepath.Join(t.TempDir(), "proj")
	wsJSON, _ := json.Marshal(ws)
	content := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + string(wsJSON) + `}}` + "\nhello\n"
	sessPath, _, fSHA := writeCollectorTestSession(t, codexRoot, sid, ws, nil, []byte(content))
	totalBytes := int64(len(content))

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var rpc struct {
			Params struct {
				Name      string         `json:"name"`
				Arguments map[string]any `json:"arguments"`
			} `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&rpc)
		var res map[string]any
		isErr := false
		switch rpc.Params.Name {
		case "session_archive_upload":
			res = map[string]any{"authenticated_user": "user-1", "error": "request_id_conflict"}
			isErr = true
		case "session_archive_status":
			res = map[string]any{
				"authenticated_user": "user-1",
				"status":             "archived",
				"source_sha256":      fSHA,
				"total_bytes":        totalBytes,
				"archive_id":         777,
				"current":            true,
			}
		default:
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
		Projects:     map[string]string{ws: "proj"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected status readback reconciliation to succeed, got %+v", sum)
	}
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &st); err != nil {
		t.Fatal(err)
	}
	if !strings.EqualFold(st.AnchorConfirmedSHA256, fSHA) || st.AnchorError != "" {
		t.Fatalf("expected confirmed anchor after status readback, got %+v", st)
	}
	_ = sessPath
}

func TestRequestIDConflictRetriesWithFreshSuffixWhenNotArchived(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sid := "01a1e001-conflict-retry-0000000004"
	ws := filepath.Join(t.TempDir(), "proj")
	wsJSON, _ := json.Marshal(ws)
	content := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + string(wsJSON) + `}}` + "\nhello\n"
	_, _, fSHA := writeCollectorTestSession(t, codexRoot, sid, ws, nil, []byte(content))
	totalBytes := int64(len(content))

	var seenReqIDs []string
	var seenOrders []int64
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
		isErr := false
		switch rpc.Params.Name {
		case "session_archive_upload":
			rid, _ := args["request_id"].(string)
			ord := int64(args["source_order"].(float64))
			seenReqIDs = append(seenReqIDs, rid)
			seenOrders = append(seenOrders, ord)
			if len(seenReqIDs) == 1 {
				res = map[string]any{"authenticated_user": "user-1", "error": "request_id_conflict"}
				isErr = true
			} else {
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": totalBytes, "archive_id": 888}
			}
		case "session_archive_status":
			res = map[string]any{"authenticated_user": "user-1", "status": "receiving", "next_offset": 0}
		default:
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
		Projects:     map[string]string{ws: "proj"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected conflict retry to succeed, got %+v", sum)
	}
	if len(seenReqIDs) != 2 || seenReqIDs[0] == seenReqIDs[1] || !strings.HasSuffix(seenReqIDs[1], "-c1") {
		t.Fatalf("expected fresh -c1 request_id on retry, got %v", seenReqIDs)
	}
	if seenOrders[0] != seenOrders[1] {
		t.Fatalf("expected source_order preserved across conflict retry, got %v", seenOrders)
	}
	var st SessionState
	if err := config.ReadJSONFile(SessionStatePath(clientHome, sid), &st); err != nil {
		t.Fatal(err)
	}
	if !strings.EqualFold(st.AnchorConfirmedSHA256, fSHA) {
		t.Fatalf("expected confirmed sha %s, got %s", fSHA, st.AnchorConfirmedSHA256)
	}
}

func TestArchiveFormatNotEnabledRetryUpdatesArgsRequestID(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sid := "01a1e001-legacy-reqid-0000000005"
	ws := filepath.Join(t.TempDir(), "proj")
	wsJSON, _ := json.Marshal(ws)
	content := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + string(wsJSON) + `}}` + "\nhello\n"
	writeCollectorTestSession(t, codexRoot, sid, ws, nil, []byte(content))
	totalBytes := int64(len(content))

	seenPayloads := map[string]string{}
	var seenReqIDs []string
	var sawArchiveFormat []bool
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
		isErr := false
		if rpc.Params.Name == "session_archive_upload" {
			rid, _ := args["request_id"].(string)
			sig := payloadSignatureForTest(args)
			if prev, ok := seenPayloads[rid]; ok && prev != sig {
				res = map[string]any{"authenticated_user": "user-1", "error": "request_id_conflict"}
				isErr = true
			} else {
				seenPayloads[rid] = sig
				seenReqIDs = append(seenReqIDs, rid)
				_, hasFmt := args["archive_format"]
				sawArchiveFormat = append(sawArchiveFormat, hasFmt)
				if hasFmt {
					res = map[string]any{"authenticated_user": "user-1", "error": "archive_format_not_enabled"}
					isErr = true
				} else {
					res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": totalBytes, "archive_id": 999}
				}
			}
		} else {
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"isError": isErr, "content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		CodexRoot:    codexRoot,
		Projects:     map[string]string{ws: "proj"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected legacy retry to succeed without request_id_conflict, got %+v", sum)
	}
	if len(seenReqIDs) != 2 || seenReqIDs[0] == seenReqIDs[1] || !strings.HasSuffix(seenReqIDs[1], "-leg") {
		t.Fatalf("expected distinct -leg args[request_id], got %v", seenReqIDs)
	}
	if !sawArchiveFormat[0] || sawArchiveFormat[1] {
		t.Fatalf("expected archive_format present on first call and omitted on second, got %v", sawArchiveFormat)
	}
}

func TestResumeRequiredRewindsOffset(t *testing.T) {
	clientHome := t.TempDir()
	codexRoot := t.TempDir()
	sid := "01a1e001-resume-req-000000000006"
	ws := filepath.Join(t.TempDir(), "proj")
	wsJSON, _ := json.Marshal(ws)
	header := `{"type":"session_meta","payload":{"id":"` + sid + `","cwd":` + string(wsJSON) + `}}` + "\n"
	full := append([]byte(header), []byte(strings.Repeat("x", 350000))...)
	sessPath, _, fSHA := writeCollectorTestSession(t, codexRoot, sid, ws, nil, full)
	totalBytes := int64(len(full))

	order := minUnixMilliOrder + 700
	seed := SessionState{
		Version:        1,
		SessionID:      sid,
		TranscriptPath: sessPath,
		SourceOrder:    order,
		MaxSourceOrder: order,
		CurrentSHA256:  fSHA,
		InFlightSHA256: fSHA,
		InFlightOffset: ChunkBytes,
		InFlightFull:   true,
	}
	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &seed); err != nil {
		t.Fatal(err)
	}

	var seenOffsets []int64
	rewoundOnce := false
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
		if rpc.Params.Name == "session_archive_upload" {
			off := int64(args["offset"].(float64))
			b64, _ := args["content_b64"].(string)
			raw, _ := base64.StdEncoding.DecodeString(b64)
			seenOffsets = append(seenOffsets, off)
			if off == ChunkBytes && !rewoundOnce {
				rewoundOnce = true
				res = map[string]any{
					"authenticated_user": "user-1",
					"status":             "receiving",
					"resume_required":    true,
					"resume_offset":      0,
					"next_offset":        0,
				}
			} else if off+int64(len(raw)) >= totalBytes {
				res = map[string]any{"authenticated_user": "user-1", "status": "archived", "next_offset": totalBytes, "archive_id": 555}
			} else {
				res = map[string]any{"authenticated_user": "user-1", "status": "receiving", "next_offset": off + int64(len(raw))}
			}
		} else {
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
		Projects:     map[string]string{ws: "proj"},
	}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{Collectors: []string{"codex"}}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	sum := SyncAll(context.Background(), clientHome, cfg, pol, client, true)
	if sum.Uploaded != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected resume_required rewind and upload success, got %+v", sum)
	}
	if len(seenOffsets) != 3 || seenOffsets[0] != ChunkBytes || seenOffsets[1] != 0 || seenOffsets[2] != ChunkBytes {
		t.Fatalf("expected offset sequence [262144, 0, 262144], got %v", seenOffsets)
	}
}

func seedLegacyQueueFixture(t *testing.T, clientHome, stem, sid, project string, order int64, payload []byte) (string, string, string) {
	t.Helper()
	qDir := filepath.Join(clientHome, "queue")
	if err := os.MkdirAll(qDir, 0o700); err != nil {
		t.Fatal(err)
	}
	cipher, err := platform.ProtectBytesWithEntropy(payload, "evolvmem-codex-archive-v3")
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(payload)
	shaHex := hex.EncodeToString(sum[:])
	manPath := filepath.Join(qDir, stem+".json")
	binPath := filepath.Join(qDir, stem+".bin")
	if err := os.WriteFile(binPath, cipher, 0o600); err != nil {
		t.Fatal(err)
	}
	qm := legacyQueueManifest{
		SessionID:   sid,
		Project:     project,
		SHA256:      shaHex,
		TotalBytes:  int64(len(payload)),
		SourceOrder: order,
	}
	if err := config.WriteJSONAtomic(manPath, &qm); err != nil {
		t.Fatal(err)
	}
	return manPath, binPath, shaHex
}

func TestDrainLegacyQueueReconcilesUploadMetadataConflictViaStatus(t *testing.T) {
	clientHome := t.TempDir()
	sid1 := "01a1e001-leg-proj-000000000001"
	sid2 := "01a1e001-leg-ord-000000000002"
	pay1 := []byte(`{"type":"session_meta","payload":{"id":"` + sid1 + `"}}` + "\nmsg-1\n")
	pay2 := []byte(`{"type":"session_meta","payload":{"id":"` + sid2 + `"}}` + "\nmsg-2\n")

	man1, bin1, sha1 := seedLegacyQueueFixture(t, clientHome, "q-proj", sid1, "", 1796227700001, pay1)
	man2, bin2, sha2 := seedLegacyQueueFixture(t, clientHome, "q-ord", sid2, "", 1796227700002, pay2)

	var statusLookups []string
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
			res = map[string]any{"authenticated_user": "user-1", "error": "upload_metadata_conflict"}
		case "session_archive_status":
			qsha, _ := args["sha256"].(string)
			statusLookups = append(statusLookups, qsha)
			switch qsha {
			case sha1:
				res = map[string]any{
					"authenticated_user": "user-1", "status": "archived",
					"source_sha256": sha1, "total_bytes": len(pay1),
					"archive_id": 1001, "payload_state": "available",
				}
			case sha2:
				res = map[string]any{
					"authenticated_user": "user-1", "status": "archived",
					"source_sha256": sha2, "total_bytes": len(pay2),
					"archive_id": 1002, "payload_state": "available",
				}
			default:
				res = map[string]any{"authenticated_user": "user-1", "status": "not_found"}
			}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1"}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	var sum SyncSummary
	n := DrainLegacyQueue(context.Background(), clientHome, cfg, pol, client, &sum)
	if n != 2 || sum.PendingFailed != 0 || len(statusLookups) != 2 {
		t.Fatalf("expected 2 reconciled with 0 failures and 2 status lookups, got n=%d sum=%+v lookups=%v", n, sum, statusLookups)
	}
	for _, p := range []string{man1, bin1, man2, bin2} {
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Fatalf("expected reconciled legacy file %s to be deleted", p)
		}
	}
}

func TestDrainLegacyQueueFallbackProjectAndOmitOrderOnConflict(t *testing.T) {
	clientHome := t.TempDir()
	sid := "01a1e001-leg-fb-000000000003"
	pay := []byte(`{"type":"session_meta","payload":{"id":"` + sid + `"}}` + "\nmsg-fb\n")
	man, bin, shaHex := seedLegacyQueueFixture(t, clientHome, "q-fb", sid, "", 1796227700003, pay)

	if err := config.WriteJSONAtomic(SessionStatePath(clientHome, sid), &SessionState{
		Version:   1,
		SessionID: sid,
		Project:   "wb-俄罗斯API",
	}); err != nil {
		t.Fatal(err)
	}

	var seenCalls []string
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
		case "session_archive_status":
			// Simulate an older server returning head with a different sha256.
			res = map[string]any{
				"authenticated_user": "user-1", "status": "archived",
				"source_sha256": strings.Repeat("f", 64), "total_bytes": 999, "archive_id": 1,
			}
		case "session_archive_upload":
			proj, _ := args["project"].(string)
			_, hasOrder := args["source_order"]
			reqID, _ := args["request_id"].(string)
			seenCalls = append(seenCalls, fmt.Sprintf("%s|order=%v|req=%s", proj, hasOrder, reqID))
			if proj == "wb-俄罗斯API" && !hasOrder {
				res = map[string]any{
					"authenticated_user": "user-1", "status": "archived",
					"source_sha256": shaHex, "next_offset": len(pay), "archive_id": 2002,
				}
			} else {
				res = map[string]any{"authenticated_user": "user-1", "error": "upload_metadata_conflict"}
			}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1"}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	var sum SyncSummary
	n := DrainLegacyQueue(context.Background(), clientHome, cfg, pol, client, &sum)
	if n != 1 || sum.PendingFailed != 0 {
		t.Fatalf("expected fallback project retry to succeed, got n=%d sum=%+v calls=%v", n, sum, seenCalls)
	}
	if _, err := os.Stat(man); !os.IsNotExist(err) {
		t.Fatalf("expected %s to be deleted after fallback archive", man)
	}
	if _, err := os.Stat(bin); !os.IsNotExist(err) {
		t.Fatalf("expected %s to be deleted after fallback archive", bin)
	}
}

func TestDrainLegacyQueueDoesNotDeleteUnarchivedOnConflict(t *testing.T) {
	clientHome := t.TempDir()
	sid := "01a1e001-leg-fail-000000000004"
	pay := []byte(`{"type":"session_meta","payload":{"id":"` + sid + `"}}` + "\nmsg-keep\n")
	man, bin, _ := seedLegacyQueueFixture(t, clientHome, "q-keep", sid, "", 1796227700004, pay)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var rpc struct {
			Params struct {
				Name      string         `json:"name"`
				Arguments map[string]any `json:"arguments"`
			} `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&rpc)
		var res map[string]any
		switch rpc.Params.Name {
		case "session_archive_status":
			res = map[string]any{"authenticated_user": "user-1", "status": "not_found"}
		case "session_archive_upload":
			res = map[string]any{"authenticated_user": "user-1", "error": "upload_metadata_conflict"}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	cfg := &config.Config{URL: srv.URL, ExpectedUser: "user-1", DeviceID: "dev-1"}
	cfg.ApplyDefaults()
	pol := &config.ServerPolicy{}
	client := mcp.NewClient(cfg, pol, "tok-1", 0)

	var sum SyncSummary
	n := DrainLegacyQueue(context.Background(), clientHome, cfg, pol, client, &sum)
	if n != 0 || sum.PendingFailed != 1 {
		t.Fatalf("expected n=0 PendingFailed=1 when unarchived conflict persists, got n=%d sum=%+v", n, sum)
	}
	for _, p := range []string{man, bin} {
		if _, err := os.Stat(p); err != nil {
			t.Fatalf("expected %s to remain preserved on unconfirmed conflict: %v", p, err)
		}
	}
}
