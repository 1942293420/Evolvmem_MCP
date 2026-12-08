package mcp

import (
	"bufio"
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestRunStdioProxy_JSONAndSSEAndNotifications(t *testing.T) {
	var seenHeaders []http.Header
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenHeaders = append(seenHeaders, r.Header.Clone())
		var req map[string]any
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		method, _ := req["method"].(string)
		switch method {
		case "notifications/initialized":
			w.WriteHeader(http.StatusAccepted)
		case "tools/list":
			w.Header().Set("Content-Type", "text/event-stream")
			_, _ = w.Write([]byte("event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"tools\":[{\"name\":\"memory_status\"}]}}\n\n"))
		case "fail/http":
			w.WriteHeader(http.StatusInternalServerError)
		default:
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte("{\n  \"jsonrpc\": \"2.0\",\n  \"id\": 1,\n  \"result\": {\"ok\": true}\n}"))
		}
	}))
	defer srv.Close()

	client := &Client{
		Endpoint:     srv.URL,
		ExpectedUser: "user-123",
		DeviceID:     "dev-123",
		AgentName:    "antigravity",
		Token:        "secret-tok",
		HTTP:         srv.Client(),
	}

	input := strings.Join([]string{
		`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`,
		`{"jsonrpc":"2.0","method":"notifications/initialized"}`,
		`{"jsonrpc":"2.0","id":2,"method":"tools/list"}`,
		`{"jsonrpc":"2.0","id":3,"method":"fail/http"}`,
	}, "\n") + "\n"

	var out bytes.Buffer
	if err := RunStdioProxyIO("", "antigravity", strings.NewReader(input), &out, client); err != nil {
		t.Fatalf("RunStdioProxyIO failed: %v", err)
	}
	if strings.Contains(out.String(), "secret-tok") {
		t.Fatalf("token leaked to stdout")
	}

	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 3 {
		t.Fatalf("expected 3 output lines (notification suppressed), got %d: %q", len(lines), out.String())
	}

	var r1, r2, r3 map[string]any
	if err := json.Unmarshal([]byte(lines[0]), &r1); err != nil {
		t.Fatalf("line 0 invalid json: %v", err)
	}
	if err := json.Unmarshal([]byte(lines[1]), &r2); err != nil {
		t.Fatalf("line 1 invalid json: %v", err)
	}
	if err := json.Unmarshal([]byte(lines[2]), &r3); err != nil {
		t.Fatalf("line 2 invalid json: %v", err)
	}
	if _, ok := r3["error"]; !ok {
		t.Fatalf("expected JSON-RPC error object on line 2: %v", r3)
	}
	if len(seenHeaders) < 1 || seenHeaders[0].Get("X-EvolvMem-Agent") != "antigravity" {
		t.Fatalf("missing X-EvolvMem-Agent header")
	}
}

func TestRunStdioProxy_ToolsListChangedNotification(t *testing.T) {
	var updatedTools atomic.Bool
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req map[string]any
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		method, _ := req["method"].(string)
		w.Header().Set("Content-Type", "application/json")
		switch method {
		case "initialize":
			_, _ = w.Write([]byte(`{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-11-25","capabilities":{"tools":{}}}}`))
		case "tools/list":
			tools := []map[string]any{{"name": "memory_status"}}
			if updatedTools.Load() {
				tools = append(tools, map[string]any{"name": "experience_recall"})
			}
			b, _ := json.Marshal(map[string]any{
				"jsonrpc": "2.0",
				"id":      req["id"],
				"result":  map[string]any{"tools": tools},
			})
			_, _ = w.Write(b)
		default:
			w.WriteHeader(http.StatusAccepted)
		}
	}))
	defer srv.Close()

	client := &Client{
		Endpoint:     srv.URL,
		ExpectedUser: "user-123",
		DeviceID:     "dev-123",
		AgentName:    "antigravity",
		Token:        "secret-tok",
		HTTP:         srv.Client(),
	}

	inR, inW := io.Pipe()
	outR, outW := io.Pipe()
	errCh := make(chan error, 1)
	go func() {
		errCh <- RunStdioProxyWithOptions("", "antigravity", inR, outW, ProxyOptions{
			OverrideClient:    client,
			ToolsPollInterval: 25 * time.Millisecond,
		})
	}()

	lineCh := make(chan string, 16)
	go func() {
		sc := bufio.NewScanner(outR)
		for sc.Scan() {
			lineCh <- sc.Text()
		}
		close(lineCh)
	}()

	readLine := func() string {
		t.Helper()
		select {
		case l, ok := <-lineCh:
			if !ok {
				t.Fatalf("stdout closed unexpectedly")
			}
			return l
		case <-time.After(2 * time.Second):
			t.Fatalf("timed out waiting for stdout line")
			return ""
		}
	}

	if _, err := io.WriteString(inW, "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{}}\n"); err != nil {
		t.Fatal(err)
	}
	initLine := readLine()
	var initDoc map[string]any
	if err := json.Unmarshal([]byte(initLine), &initDoc); err != nil {
		t.Fatal(err)
	}
	res := initDoc["result"].(map[string]any)
	caps := res["capabilities"].(map[string]any)
	toolsCap := caps["tools"].(map[string]any)
	if toolsCap["listChanged"] != true {
		t.Fatalf("expected tools.listChanged=true, got %#v", toolsCap)
	}

	if _, err := io.WriteString(inW, "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\",\"params\":{}}\n"); err != nil {
		t.Fatal(err)
	}
	listLine := readLine()
	if !strings.Contains(listLine, "memory_status") {
		t.Fatalf("unexpected tools/list line: %s", listLine)
	}

	updatedTools.Store(true)
	notifLine := readLine()
	var notifDoc map[string]any
	if err := json.Unmarshal([]byte(notifLine), &notifDoc); err != nil {
		t.Fatalf("invalid notification json: %v (%s)", err, notifLine)
	}
	if notifDoc["method"] != "notifications/tools/list_changed" {
		t.Fatalf("expected notifications/tools/list_changed, got %#v", notifDoc)
	}

	_ = inW.Close()
	select {
	case err := <-errCh:
		if err != nil {
			t.Fatalf("proxy exited with error: %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatalf("proxy did not exit after stdin close")
	}
}
