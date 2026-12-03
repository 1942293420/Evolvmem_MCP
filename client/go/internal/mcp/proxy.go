package mcp

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/platform"
)

// RunStdioProxy bridges newline-delimited JSON-RPC over stdin/stdout to EvolvMem Streamable HTTP.
func RunStdioProxy(clientHome, agentName string) error {
	return RunStdioProxyIO(clientHome, agentName, os.Stdin, os.Stdout, nil)
}

// RunStdioProxyIO runs the stdio-to-HTTP JSON-RPC bridge against custom streams and optional test client.
func RunStdioProxyIO(clientHome, agentName string, in io.Reader, out io.Writer, overrideClient *Client) error {
	agentName = strings.TrimSpace(agentName)
	if agentName == "" {
		agentName = "antigravity"
	}

	var client *Client
	loadClient := func() (*Client, error) {
		if overrideClient != nil {
			if overrideClient.AgentName == "" {
				overrideClient.AgentName = agentName
			}
			return overrideClient, nil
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

	var initErr error
	client, initErr = loadClient()

	reader := bufio.NewReaderSize(in, 64*1024)
	writer := bufio.NewWriterSize(out, 64*1024)
	for {
		line, rerr := reader.ReadBytes('\n')
		trimmed := bytes.TrimSpace(line)
		if len(trimmed) > 0 {
			idRaw, hasID := extractJSONRPCID(trimmed)
			if client == nil {
				var err error
				client, err = loadClient()
				if err != nil {
					initErr = err
				}
			}
			if client == nil {
				if hasID {
					_ = writeJSONRPCError(writer, idRaw, -32000, fmt.Sprintf("evolvmem_unavailable: %v", initErr))
				}
			} else {
				respLines, status, err := forwardJSONRPC(client, trimmed)
				if (status == http.StatusUnauthorized || status == http.StatusForbidden) && overrideClient == nil {
					if reloaded, lerr := loadClient(); lerr == nil {
						client = reloaded
						respLines, status, err = forwardJSONRPC(client, trimmed)
					}
				}
				if err != nil {
					if hasID {
						_ = writeJSONRPCError(writer, idRaw, -32000, err.Error())
					}
				} else if hasID && status != http.StatusAccepted && status != http.StatusNoContent {
					for _, rl := range respLines {
						_, _ = writer.Write(rl)
						_ = writer.WriteByte('\n')
					}
					_ = writer.Flush()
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
	endpoints := []string{client.Endpoint}
	if client.FallbackURL != "" && client.FallbackURL != client.Endpoint && strings.HasPrefix(client.Endpoint, "https://") {
		endpoints = append(endpoints, client.FallbackURL)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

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
