package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"evolvmem/agent/internal/config"
	emcrypto "evolvmem/agent/internal/crypto"
	"evolvmem/agent/internal/tlsutil"
)

type RPCError struct {
	Code    string
	Message string
}

func (e *RPCError) Error() string {
	if e.Code != "" {
		return e.Code + ": " + e.Message
	}
	return e.Message
}

type Client struct {
	Endpoint      string
	FallbackURL   string
	BaseAuthority string
	ExpectedUser  string
	DeviceID      string
	AgentName     string
	ModelName     string
	Token         string
	HTTP          *http.Client
	RateLimitKBPS int

	mu             sync.Mutex
	lastUploadTime time.Time
}

func NewClient(cfg *config.Config, pol *config.ServerPolicy, token string, timeout time.Duration) *Client {
	ep := cfg.EffectiveEndpoint(pol)
	u, _ := url.Parse(ep)
	base := ""
	if u != nil && u.Scheme != "" && u.Host != "" {
		base = u.Scheme + "://" + u.Host
	}
	return &Client{
		Endpoint:      ep,
		FallbackURL:   strings.TrimSpace(cfg.URL),
		BaseAuthority: base,
		ExpectedUser:  cfg.ExpectedUser,
		DeviceID:      cfg.DeviceID,
		AgentName:     "codex",
		Token:         token,
		HTTP:          tlsutil.NewHTTPClient(timeout),
		RateLimitKBPS: config.FeatureInt(pol, "upload_rate_limit_kbps", 0),
	}
}

func (c *Client) setHeaders(req *http.Request, recallBudgetMS int) {
	req.Header.Set("Authorization", "Bearer "+c.Token)
	req.Header.Set("X-EvolvMem-Expected-User", c.ExpectedUser)
	req.Header.Set("X-EvolvMem-Device-Id", c.DeviceID)
	req.Header.Set("X-EvolvMem-Agent", c.AgentName)
	if c.ModelName != "" {
		req.Header.Set("X-EvolvMem-Model", c.ModelName)
	}
	req.Header.Set("MCP-Protocol-Version", "2025-11-25")
	if recallBudgetMS > 0 {
		req.Header.Set("X-EvolvMem-Recall-Budget-Ms", fmt.Sprintf("%d", recallBudgetMS))
	}
}

func (c *Client) throttleBytes(nBytes int) {
	if c.RateLimitKBPS <= 0 || nBytes <= 0 {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	need := time.Duration(float64(nBytes) / (float64(c.RateLimitKBPS) * 1024.0) * float64(time.Second))
	now := time.Now()
	if !c.lastUploadTime.IsZero() && now.Before(c.lastUploadTime.Add(need)) {
		sleep := c.lastUploadTime.Add(need).Sub(now)
		c.lastUploadTime = c.lastUploadTime.Add(need)
		c.mu.Unlock()
		time.Sleep(sleep)
		c.mu.Lock()
		return
	}
	c.lastUploadTime = now
}

func (c *Client) CallTool(ctx context.Context, toolName string, arguments any, rpcID string, recallBudgetMS int) (map[string]any, error) {
	if rpcID == "" {
		rpcID = fmt.Sprintf("go-%d", time.Now().UnixNano())
	}
	payload := map[string]any{
		"jsonrpc": "2.0",
		"id":      rpcID,
		"method":  "tools/call",
		"params": map[string]any{
			"name":      toolName,
			"arguments": arguments,
		},
	}
	rawBody, err := json.Marshal(payload)
	if err != nil {
		return nil, err
	}
	if toolName == "session_archive_upload" {
		c.throttleBytes(len(rawBody))
	}

	endpoints := []string{c.Endpoint}
	if c.FallbackURL != "" && c.FallbackURL != c.Endpoint && strings.HasPrefix(c.Endpoint, "https://") {
		endpoints = append(endpoints, c.FallbackURL)
	}

	var resp *http.Response
	var lastErr error
	for _, ep := range endpoints {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, ep, bytes.NewReader(rawBody))
		if err != nil {
			lastErr = err
			continue
		}
		req.Header.Set("Content-Type", "application/json")
		c.setHeaders(req, recallBudgetMS)
		resp, lastErr = c.HTTP.Do(req)
		if lastErr == nil {
			break
		}
	}
	if lastErr != nil || resp == nil {
		return nil, fmt.Errorf("rpc_transport_failed:%v", lastErr)
	}
	defer resp.Body.Close()
	respRaw, err := io.ReadAll(io.LimitReader(resp.Body, 4*1024*1024))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, &RPCError{Code: fmt.Sprintf("http_%d", resp.StatusCode), Message: strings.TrimSpace(string(respRaw))}
	}
	var rpcResp struct {
		Error  *struct{ Message string `json:"message"` } `json:"error"`
		Result struct {
			IsError bool `json:"isError"`
			Content []struct {
				Type string `json:"type"`
				Text string `json:"text"`
			} `json:"content"`
		} `json:"result"`
	}
	if err := json.Unmarshal(respRaw, &rpcResp); err != nil {
		return nil, &RPCError{Code: "invalid_rpc_json", Message: err.Error()}
	}
	if rpcResp.Error != nil {
		return nil, &RPCError{Code: "rpc_error", Message: rpcResp.Error.Message}
	}
	if len(rpcResp.Result.Content) == 0 {
		return nil, &RPCError{Code: "empty_tool_result", Message: "missing content"}
	}
	var out map[string]any
	if err := json.Unmarshal([]byte(rpcResp.Result.Content[0].Text), &out); err != nil {
		return nil, &RPCError{Code: "invalid_tool_json", Message: err.Error()}
	}
	actualUser, _ := out["authenticated_user"].(string)
	if actualUser == "" || actualUser != c.ExpectedUser {
		return nil, &RPCError{Code: "identity_mismatch", Message: "authenticated user mismatch"}
	}
	if errCode, _ := out["error"].(string); errCode != "" || rpcResp.Result.IsError {
		if errCode == "" {
			errCode = "tool_error"
		}
		return out, &RPCError{Code: errCode, Message: errCode}
	}
	return out, nil
}

func (c *Client) baseCandidates() []string {
	var out []string
	if c.BaseAuthority != "" {
		out = append(out, c.BaseAuthority)
	}
	if u, err := url.Parse(c.FallbackURL); err == nil && u.Scheme != "" && u.Host != "" {
		fb := u.Scheme + "://" + u.Host
		if fb != c.BaseAuthority {
			out = append(out, fb)
		}
	}
	return out
}

func (c *Client) DoREST(ctx context.Context, method, path string, bodyObj any) (int, []byte, error) {
	var rawBody []byte
	var err error
	if bodyObj != nil {
		rawBody, err = json.Marshal(bodyObj)
		if err != nil {
			return 0, nil, err
		}
	}
	var lastErr error
	for _, base := range c.baseCandidates() {
		var rdr io.Reader
		if rawBody != nil {
			rdr = bytes.NewReader(rawBody)
		}
		req, err := http.NewRequestWithContext(ctx, method, base+path, rdr)
		if err != nil {
			lastErr = err
			continue
		}
		if rawBody != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		c.setHeaders(req, 0)
		resp, err := c.HTTP.Do(req)
		if err != nil {
			lastErr = err
			continue
		}
		data, rerr := io.ReadAll(io.LimitReader(resp.Body, 128*1024*1024))
		resp.Body.Close()
		if rerr != nil {
			lastErr = rerr
			continue
		}
		return resp.StatusCode, data, nil
	}
	if lastErr == nil {
		lastErr = errors.New("no_base_url")
	}
	return 0, nil, lastErr
}

type HeartbeatPayload struct {
	DeviceID              string   `json:"device_id"`
	ClientKind            string   `json:"client_kind"`
	Version               string   `json:"version"`
	Channel               string   `json:"channel"`
	LastSyncOKUTC         string   `json:"last_sync_ok_utc"`
	PendingVersions       int      `json:"pending_versions"`
	PendingFailedVersions int      `json:"pending_failed_versions"`
	ErrorCodes            []string `json:"error_codes"`
	HooksStatus           string   `json:"hooks_status"`
	DiskFreeBytes         int64    `json:"disk_free_bytes"`
	WorkerStatus          string   `json:"worker_status"`
}

type HeartbeatReply struct {
	OK            bool                 `json:"ok"`
	DeviceID      string               `json:"device_id"`
	Channel       string               `json:"channel"`
	PinnedVersion string               `json:"pinned_version"`
	TargetVersion string               `json:"target_version"`
	Policy        *config.ServerPolicy `json:"policy"`
}

func (c *Client) SendHeartbeat(ctx context.Context, payload *HeartbeatPayload) (*HeartbeatReply, error) {
	status, raw, err := c.DoREST(ctx, http.MethodPost, "/agent/heartbeat", payload)
	if err != nil {
		return nil, err
	}
	if status < 200 || status >= 300 {
		return nil, fmt.Errorf("heartbeat_http_%d:%s", status, strings.TrimSpace(string(raw)))
	}
	var reply HeartbeatReply
	if err := json.Unmarshal(raw, &reply); err != nil {
		return nil, err
	}
	return &reply, nil
}

func (c *Client) FetchManifest(ctx context.Context) (*emcrypto.ManifestEnvelope, error) {
	status, raw, err := c.DoREST(ctx, http.MethodGet, "/agent/manifest", nil)
	if err != nil {
		return nil, err
	}
	if status < 200 || status >= 300 {
		return nil, fmt.Errorf("manifest_http_%d", status)
	}
	var env emcrypto.ManifestEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return nil, err
	}
	return &env, nil
}
