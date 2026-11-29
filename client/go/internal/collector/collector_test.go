package collector

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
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
