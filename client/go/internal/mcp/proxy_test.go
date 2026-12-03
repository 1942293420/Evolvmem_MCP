package mcp

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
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
