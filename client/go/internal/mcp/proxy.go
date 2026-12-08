package mcp

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/platform"
)

// ProxyOptions configures RunStdioProxyWithOptions.
type ProxyOptions struct {
	OverrideClient    *Client
	ToolsPollInterval time.Duration // 0 disables background polling
}

func defaultToolsPollInterval() time.Duration {
	raw := strings.TrimSpace(os.Getenv("EVOLVMEM_MCP_TOOLS_POLL_SECONDS"))
	if raw == "" {
		return 5 * time.Minute
	}
	sec, err := strconv.Atoi(raw)
	if err != nil {
		return 5 * time.Minute
	}
	if sec <= 0 {
		return 0
	}
	return time.Duration(sec) * time.Second
}

// RunStdioProxy bridges newline-delimited JSON-RPC over stdin/stdout to EvolvMem Streamable HTTP.
func RunStdioProxy(clientHome, agentName string) error {
	return RunStdioProxyWithOptions(clientHome, agentName, os.Stdin, os.Stdout, ProxyOptions{
		ToolsPollInterval: defaultToolsPollInterval(),
	})
}

// RunStdioProxyIO runs the stdio-to-HTTP JSON-RPC bridge against custom streams and optional test client.
func RunStdioProxyIO(clientHome, agentName string, in io.Reader, out io.Writer, overrideClient *Client) error {
	poll := defaultToolsPollInterval()
	if overrideClient != nil {
		poll = 0
	}
	return RunStdioProxyWithOptions(clientHome, agentName, in, out, ProxyOptions{
		OverrideClient:    overrideClient,
		ToolsPollInterval: poll,
	})
}

// RunStdioProxyWithOptions runs the stdio-to-HTTP JSON-RPC bridge with configurable hot-refresh polling.
func RunStdioProxyWithOptions(clientHome, agentName string, in io.Reader, out io.Writer, opts ProxyOptions) error {
	agentName = strings.TrimSpace(agentName)
	if agentName == "" {
		agentName = "antigravity"
	}

	var clientMu sync.Mutex
	var client *Client
	loadClient := func() (*Client, error) {
		if opts.OverrideClient != nil {
			if opts.OverrideClient.AgentName == "" {
				opts.OverrideClient.AgentName = agentName
			}
			return opts.OverrideClient, nil
		}
		cfg, err := config.LoadConfig(clientHome)
		if err != nil {
			return nil, err
		}
		pol := config.LoadServerPolicy(clientHome)
		tok, err := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
		if err != nil {
			return nil, err
		}
		c := NewClient(cfg, pol, tok, 60*time.Second)
		c.AgentName = agentName
		return c, nil
	}
	getOrLoadClient := func() (*Client, error) {
		clientMu.Lock()
		c := client
		clientMu.Unlock()
		if c != nil {
			return c, nil
		}
		loaded, err := loadClient()
		if err != nil {
			return nil, err
		}
		clientMu.Lock()
		if client == nil {
			client = loaded
		} else {
			loaded = client
		}
		clientMu.Unlock()
		return loaded, nil
	}
	reloadClient := func() (*Client, error) {
		if opts.OverrideClient != nil {
			return nil, fmt.Errorf("override_client_not_reloadable")
		}
		loaded, err := loadClient()
		if err != nil {
			return nil, err
		}
		clientMu.Lock()
		client = loaded
		clientMu.Unlock()
		return loaded, nil
	}

	var initErr error
	client, initErr = loadClient()

	reader := bufio.NewReaderSize(in, 64*1024)
	writer := bufio.NewWriterSize(out, 64*1024)
	var writeMu sync.Mutex
	var toolsMu sync.Mutex
	var lastToolsHash string

	writeLine := func(b []byte) {
		writeMu.Lock()
		defer writeMu.Unlock()
		_, _ = writer.Write(b)
		_ = writer.WriteByte('\n')
		_ = writer.Flush()
	}
	writeErr := func(idRaw json.RawMessage, code int, msg string) {
		writeMu.Lock()
		defer writeMu.Unlock()
		_ = writeJSONRPCError(writer, idRaw, code, msg)
	}

	pollCtx, pollCancel := context.WithCancel(context.Background())
	var wg sync.WaitGroup
	defer wg.Wait()
	defer pollCancel()

	if opts.ToolsPollInterval > 0 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ticker := time.NewTicker(opts.ToolsPollInterval)
			defer ticker.Stop()
			var seq int64
			for {
				select {
				case <-pollCtx.Done():
					return
				case <-ticker.C:
					c, err := getOrLoadClient()
					if err != nil || c == nil {
						continue
					}
					seq++
					pollReq := []byte(fmt.Sprintf(`{"jsonrpc":"2.0","id":"evm-tools-poll-%d","method":"tools/list","params":{}}`, seq))
					reqCtx, reqCancel := context.WithTimeout(pollCtx, 15*time.Second)
					lines, status, ferr := forwardJSONRPCContext(reqCtx, c, pollReq)
					reqCancel()
					if (status == http.StatusUnauthorized || status == http.StatusForbidden) && opts.OverrideClient == nil {
						if reloaded, rerr := reloadClient(); rerr == nil {
							reqCtx2, reqCancel2 := context.WithTimeout(pollCtx, 15*time.Second)
							lines, _, ferr = forwardJSONRPCContext(reqCtx2, reloaded, pollReq)
							reqCancel2()
						}
					}
					if ferr != nil {
						continue
					}
					h := extractToolsListHash(lines)
					if h == "" {
						continue
					}
					changed := false
					toolsMu.Lock()
					if lastToolsHash == "" {
						lastToolsHash = h
					} else if lastToolsHash != h {
						lastToolsHash = h
						changed = true
					}
					toolsMu.Unlock()
					if changed {
						writeLine([]byte(`{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}`))
					}
				}
			}
		}()
	}

	for {
		line, rerr := reader.ReadBytes('\n')
		trimmed := bytes.TrimSpace(line)
		if len(trimmed) > 0 {
			idRaw, hasID := extractJSONRPCID(trimmed)
			method := extractJSONRPCMethod(trimmed)
			c, err := getOrLoadClient()
			if err != nil {
				initErr = err
			}
			if c == nil {
				if hasID {
					writeErr(idRaw, -32000, fmt.Sprintf("evolvmem_unavailable: %v", initErr))
				}
			} else {
				respLines, status, err := forwardJSONRPC(c, trimmed)
				if (status == http.StatusUnauthorized || status == http.StatusForbidden) && opts.OverrideClient == nil {
					if reloaded, lerr := reloadClient(); lerr == nil {
						respLines, status, err = forwardJSONRPC(reloaded, trimmed)
					}
				}
				if err != nil {
					if hasID {
						writeErr(idRaw, -32000, err.Error())
					}
				} else if hasID && status != http.StatusAccepted && status != http.StatusNoContent {
					if method == "tools/list" {
						if h := extractToolsListHash(respLines); h != "" {
							toolsMu.Lock()
							lastToolsHash = h
							toolsMu.Unlock()
						}
					}
					writeMu.Lock()
					for _, rl := range respLines {
						outLine := rl
						if method == "initialize" {
							outLine = injectToolsListChangedCapability(rl)
						}
						_, _ = writer.Write(outLine)
						_ = writer.WriteByte('\n')
					}
					_ = writer.Flush()
					writeMu.Unlock()
				}
			}
		}
		if rerr != nil {
			if rerr == io.EOF {
				return nil
			}
			return rerr
		}
	}
}

func extractJSONRPCMethod(raw []byte) string {
	var msg struct {
		Method string `json:"method"`
	}
	if err := json.Unmarshal(raw, &msg); err != nil {
		return ""
	}
	return msg.Method
}

func injectToolsListChangedCapability(raw []byte) []byte {
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		return raw
	}
	res, ok := doc["result"].(map[string]any)
	if !ok || res == nil {
		return raw
	}
	caps, ok := res["capabilities"].(map[string]any)
	if !ok || caps == nil {
		return raw
	}
	toolsCap, ok := caps["tools"].(map[string]any)
	if !ok || toolsCap == nil {
		toolsCap = map[string]any{}
	}
	toolsCap["listChanged"] = true
	caps["tools"] = toolsCap
	b, err := json.Marshal(doc)
	if err != nil {
		return raw
	}
	return b
}

func extractToolsListHash(respLines [][]byte) string {
	for _, rl := range respLines {
		var doc map[string]any
		if err := json.Unmarshal(rl, &doc); err != nil {
			continue
		}
		res, ok := doc["result"].(map[string]any)
		if !ok || res == nil {
			continue
		}
		tools, ok := res["tools"].([]any)
		if !ok {
			continue
		}
		canonical, err := json.Marshal(tools)
		if err != nil {
			continue
		}
		sum := sha256.Sum256(canonical)
		return hex.EncodeToString(sum[:])
	}
	return ""
}

func extractJSONRPCID(raw []byte) (json.RawMessage, bool) {
	var msg map[string]json.RawMessage
	if err := json.Unmarshal(raw, &msg); err != nil {
		return nil, false
	}
	idVal, ok := msg["id"]
	if !ok {
		return nil, false
	}
	return idVal, true
}

func writeJSONRPCError(w *bufio.Writer, idRaw json.RawMessage, code int, message string) error {
	if len(idRaw) == 0 {
		idRaw = json.RawMessage("null")
	}
	resp := struct {
		JSONRPC string          `json:"jsonrpc"`
		ID      json.RawMessage `json:"id"`
		Error   struct {
			Code    int    `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}{
		JSONRPC: "2.0",
		ID:      idRaw,
	}
	resp.Error.Code = code
	resp.Error.Message = message
	b, err := json.Marshal(resp)
	if err != nil {
		return err
	}
	if _, err := w.Write(b); err != nil {
		return err
	}
	if err := w.WriteByte('\n'); err != nil {
		return err
	}
	return w.Flush()
}

func forwardJSONRPC(client *Client, raw []byte) ([][]byte, int, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	return forwardJSONRPCContext(ctx, client, raw)
}

func forwardJSONRPCContext(ctx context.Context, client *Client, raw []byte) ([][]byte, int, error) {
	endpoints := []string{client.Endpoint}
	if client.FallbackURL != "" && client.FallbackURL != client.Endpoint && strings.HasPrefix(client.Endpoint, "https://") {
		endpoints = append(endpoints, client.FallbackURL)
	}

	var resp *http.Response
	var lastErr error
	for _, ep := range endpoints {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, ep, bytes.NewReader(raw))
		if err != nil {
			lastErr = err
			continue
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json, text/event-stream")
		client.setHeaders(req, 0)
		resp, lastErr = client.HTTP.Do(req)
		if lastErr == nil {
			break
		}
	}
	if lastErr != nil || resp == nil {
		return nil, 0, fmt.Errorf("rpc_transport_failed")
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 8*1024*1024))
	if err != nil {
		return nil, resp.StatusCode, fmt.Errorf("rpc_read_failed")
	}
	if resp.StatusCode == http.StatusAccepted || resp.StatusCode == http.StatusNoContent {
		return nil, resp.StatusCode, nil
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, resp.StatusCode, fmt.Errorf("rpc_http_%d", resp.StatusCode)
	}

	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	if strings.Contains(ct, "text/event-stream") {
		lines := extractSSEData(body)
		return lines, resp.StatusCode, nil
	}
	trimmed := bytes.TrimSpace(body)
	if len(trimmed) == 0 {
		return nil, resp.StatusCode, nil
	}
	var compact bytes.Buffer
	if err := json.Compact(&compact, trimmed); err != nil {
		return nil, resp.StatusCode, fmt.Errorf("invalid_rpc_response_json")
	}
	return [][]byte{compact.Bytes()}, resp.StatusCode, nil
}

func extractSSEData(body []byte) [][]byte {
	var out [][]byte
	var dataBuf bytes.Buffer
	flushEvent := func() {
		payload := bytes.TrimSpace(dataBuf.Bytes())
		dataBuf.Reset()
		if len(payload) == 0 {
			return
		}
		var compact bytes.Buffer
		if json.Compact(&compact, payload) == nil {
			out = append(out, compact.Bytes())
		}
	}
	for _, rawLine := range bytes.Split(body, []byte{'\n'}) {
		line := bytes.TrimRight(rawLine, "\r")
		if len(bytes.TrimSpace(line)) == 0 {
			flushEvent()
			continue
		}
		if bytes.HasPrefix(line, []byte("data:")) {
			val := bytes.TrimSpace(bytes.TrimPrefix(line, []byte("data:")))
			if dataBuf.Len() > 0 {
				dataBuf.WriteByte('\n')
			}
			dataBuf.Write(val)
		}
	}
	flushEvent()
	return out
}
