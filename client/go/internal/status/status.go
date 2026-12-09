package status

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"evolvmem/agent/internal/collector"
	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/hooks"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
	"evolvmem/agent/internal/updater"
)

type ServerProbe struct {
	Checked         bool
	Online          bool
	LatencyMS       int64
	Endpoint        string
	WebURL          string
	ActiveMemories  int
	SessionArchives int
	Backend         string
	Error           string
}

type AgentMCPStatus struct {
	Name          string
	AgentKey      string
	Configured    bool
	MCPMode       string // "mcp-proxy" | "http-direct" | "not_configured"
	HooksStatus   string // "ok" | "missing" | "invalid" | "n/a"
	ProxyRunning  bool
	ProxyPID      int
	ProxyVersion  string
	CaptureSource bool
	State         string // "connected" | "configured" | "warning" | "absent"
	Summary       string
}

type DashboardSnapshot struct {
	CollectedAt        time.Time
	ClientHome         string
	Version            string
	Channel            string
	Health             string
	Paused             bool
	DaemonRunning      bool
	HooksStatus        string
	ExpectedUser       string
	DeviceID           string
	HasConfig          bool
	HasToken           bool
	LastSyncOKUTC      string
	LastHeartbeatUTC   string
	DiscoveredSessions int
	PendingFailed      int
	ErrorCodes         []string
	Server             ServerProbe
	Agents             []AgentMCPStatus
}

type agentStatusFile struct {
	Version       string   `json:"version"`
	Channel       string   `json:"channel"`
	Health        string   `json:"health"`
	Paused        bool     `json:"paused"`
	HooksStatus   string   `json:"hooks_status"`
	LastSyncOKUTC string   `json:"last_sync_ok_utc"`
	LastHeartbeat string   `json:"last_heartbeat_utc"`
	Discovered    int      `json:"discovered_sessions"`
	PendingFailed int      `json:"pending_failed_versions"`
	Errors        []string `json:"error_codes"`
	WebURL        string   `json:"web_url"`
	UpdatedUTC    string   `json:"updated_utc"`
}

// FormatLocalTimestamp converts an RFC3339 UTC timestamp string into local wall-clock display.
func FormatLocalTimestamp(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return "暂无"
	}
	for _, layout := range []string{time.RFC3339Nano, time.RFC3339} {
		if t, err := time.Parse(layout, s); err == nil {
			return t.Local().Format("2006-01-02 15:04:05")
		}
	}
	return s
}

func isDir(path string) bool {
	if strings.TrimSpace(path) == "" {
		return false
	}
	fi, err := os.Stat(path)
	return err == nil && fi.IsDir()
}

func findProxy(proxies []platform.MCPProxyProcess, agent string) (platform.MCPProxyProcess, bool) {
	want := strings.ToLower(strings.TrimSpace(agent))
	for _, p := range proxies {
		if strings.ToLower(strings.TrimSpace(p.Agent)) == want {
			return p, true
		}
	}
	return platform.MCPProxyProcess{}, false
}

func detectJSONMCP(path string) (configured bool, mode string) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return false, "not_configured"
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return false, "not_configured"
	}
	servers, ok := doc["mcpServers"].(map[string]any)
	if !ok {
		return false, "not_configured"
	}
	ev, ok := servers["evolvmem"].(map[string]any)
	if !ok {
		return false, "not_configured"
	}
	rawEv, _ := json.Marshal(ev)
	low := strings.ToLower(string(rawEv))
	if strings.Contains(low, "mcp-proxy") {
		return true, "mcp-proxy"
	}
	if u, _ := ev["url"].(string); strings.TrimSpace(u) != "" {
		return true, "http-direct"
	}
	if u, _ := ev["serverUrl"].(string); strings.TrimSpace(u) != "" {
		return true, "http-direct"
	}
	return true, "mcp-proxy"
}

func detectCodexTOMLMCP(path string) (configured bool, mode string) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return false, "not_configured"
	}
	text := string(raw)
	lines := strings.Split(text, "\n")
	inSection := false
	var secLines []string
	for _, line := range lines {
		trim := strings.TrimSpace(line)
		if strings.HasPrefix(trim, "[") && strings.HasSuffix(trim, "]") {
			low := strings.ToLower(trim)
			if low == "[mcp_servers.evolvmem]" || strings.HasPrefix(low, "[mcp_servers.evolvmem.") {
				inSection = true
				continue
			}
			inSection = false
			continue
		}
		if inSection {
			secLines = append(secLines, strings.ToLower(trim))
		}
	}
	if len(secLines) == 0 {
		return false, "not_configured"
	}
	joined := strings.Join(secLines, "\n")
	if strings.Contains(joined, "mcp-proxy") {
		return true, "mcp-proxy"
	}
	if strings.Contains(joined, "url") {
		return true, "http-direct"
	}
	return true, "mcp-proxy"
}

func userHomeDir() string {
	if up := strings.TrimSpace(os.Getenv("USERPROFILE")); up != "" {
		return filepath.Clean(up)
	}
	h, _ := os.UserHomeDir()
	return filepath.Clean(h)
}

func isDaemonLocked(clientHome string) bool {
	unlock, err := platform.TryAcquireFileLock(filepath.Join(clientHome, "locks"), "bootstrap-daemon")
	if err != nil {
		return true
	}
	unlock()
	return false
}

// CollectLocal gathers local configuration, daemon/hooks health, and per-Agent MCP status.
func CollectLocal(clientHome string, proxies []platform.MCPProxyProcess) DashboardSnapshot {
	snap := DashboardSnapshot{
		CollectedAt: time.Now(),
		ClientHome:  clientHome,
	}

	cfg, cfgErr := config.LoadConfig(clientHome)
	if cfgErr != nil {
		cfg = &config.Config{}
		cfg.ApplyDefaults()
	} else {
		snap.HasConfig = true
	}

	pol := config.LoadServerPolicy(clientHome)
	var ptr updater.BootstrapPointer
	_ = config.ReadJSONFile(updater.PointerPath(clientHome), &ptr)

	var st agentStatusFile
	_ = config.ReadJSONFile(filepath.Join(clientHome, "agent-status.json"), &st)

	snap.Version = strings.TrimSpace(st.Version)
	if snap.Version == "" {
		snap.Version = strings.TrimSpace(ptr.CurrentVersion)
	}
	if snap.Version == "" {
		snap.Version = "未安装"
	}
	snap.Channel = strings.TrimSpace(st.Channel)
	if snap.Channel == "" {
		snap.Channel = strings.TrimSpace(cfg.ReleaseChannel)
	}
	snap.Paused = collector.IsPaused(clientHome)
	snap.DaemonRunning = isDaemonLocked(clientHome)
	snap.ExpectedUser = strings.TrimSpace(cfg.ExpectedUser)
	snap.DeviceID = strings.TrimSpace(cfg.DeviceID)
	snap.LastSyncOKUTC = strings.TrimSpace(st.LastSyncOKUTC)
	snap.LastHeartbeatUTC = strings.TrimSpace(st.LastHeartbeat)
	snap.DiscoveredSessions = st.Discovered
	snap.PendingFailed = st.PendingFailed
	snap.ErrorCodes = append([]string(nil), st.Errors...)

	if snap.HasConfig {
		_, terr := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
		snap.HasToken = terr == nil
	}

	bootName := "evolvmem-bootstrap"
	if os.PathSeparator == '\\' {
		bootName = "evolvmem-bootstrap.exe"
	}
	bootExe := filepath.Join(clientHome, bootName)
	snap.HooksStatus = hooks.ClientHooksHealth(cfg.ResolveCodexRoot(), cfg.ResolveAntigravityConfigRoot(), bootExe)
	if strings.TrimSpace(st.HooksStatus) != "" && st.HooksStatus != "ok" && snap.HooksStatus == "ok" {
		snap.HooksStatus = st.HooksStatus
	}

	if !snap.HasConfig {
		snap.Health = "unconfigured"
	} else if snap.Paused {
		snap.Health = "paused"
	} else if !snap.HasToken {
		snap.Health = "error"
		snap.ErrorCodes = append(snap.ErrorCodes, "missing_credential")
	} else if strings.TrimSpace(st.Health) != "" {
		snap.Health = st.Health
	} else if snap.DaemonRunning {
		snap.Health = "starting"
	} else {
		snap.Health = "warning"
	}

	snap.Server.Endpoint = cfg.EffectiveEndpoint(pol)
	snap.Server.WebURL = config.ResolveWebConsoleURL(cfg.URL)

	homeDir := userHomeDir()

	// 1. Antigravity
	agyRoot := cfg.ResolveAntigravityRoot()
	agyCfgRoot := cfg.ResolveAntigravityConfigRoot()
	agyCfg, agyMode := detectJSONMCP(filepath.Join(agyCfgRoot, "plugins", "evolvmem", "mcp_config.json"))
	if !agyCfg {
		agyCfg, agyMode = detectJSONMCP(filepath.Join(agyRoot, "mcp_config.json"))
	}
	agyHooks := hooks.CheckAntigravityPluginHealth(agyCfgRoot, bootExe)
	agyProxy, agyProxyUp := findProxy(proxies, "antigravity")
	agy := AgentMCPStatus{
		Name:          "Antigravity",
		AgentKey:      "antigravity",
		Configured:    agyCfg,
		MCPMode:       agyMode,
		HooksStatus:   agyHooks,
		ProxyRunning:  agyProxyUp,
		ProxyPID:      agyProxy.PID,
		ProxyVersion:  agyProxy.Version,
		CaptureSource: config.SourceEnabled(pol, "antigravity", true),
	}
	switch {
	case agyProxyUp && agyCfg && agyHooks == "ok":
		agy.State = "connected"
		verText := agyProxy.Version
		if verText == "" {
			verText = snap.Version
		}
		agy.Summary = fmt.Sprintf("已连接 · mcp-proxy 运行中 (PID %d, %s)", agyProxy.PID, verText)
	case agyProxyUp:
		agy.State = "warning"
		agy.Summary = fmt.Sprintf("代理运行中 (PID %d)，但插件校验=%s", agyProxy.PID, agyHooks)
	case agyCfg && agyHooks == "ok":
		agy.State = "configured"
		agy.Summary = "已写入 MCP 与 Hooks · 打开或重启 Antigravity 即连接"
	case isDir(agyRoot) || isDir(agyCfgRoot):
		agy.State = "warning"
		agy.Summary = "检测到 Antigravity · 尚未写入 EvolvMem MCP/插件"
	default:
		agy.State = "absent"
		agy.Summary = "未检测到安装"
	}

	// 2. Codex
	codexRoot := cfg.ResolveCodexRoot()
	codexCfg, codexMode := detectCodexTOMLMCP(filepath.Join(codexRoot, "config.toml"))
	codexHooks := "absent"
	if isDir(codexRoot) {
		codexHooks = hooks.CheckHooksHealth(codexRoot)
	}
	codexProxy, codexProxyUp := findProxy(proxies, "codex")
	codex := AgentMCPStatus{
		Name:          "Codex",
		AgentKey:      "codex",
		Configured:    codexCfg,
		MCPMode:       codexMode,
		HooksStatus:   codexHooks,
		ProxyRunning:  codexProxyUp,
		ProxyPID:      codexProxy.PID,
		ProxyVersion:  codexProxy.Version,
		CaptureSource: config.SourceEnabled(pol, "codex", true),
	}
	switch {
	case codexProxyUp && codexHooks == "ok":
		codex.State = "connected"
		codex.Summary = fmt.Sprintf("已连接 · mcp-proxy 运行中 (PID %d)", codexProxy.PID)
	case codexCfg && codexMode == "http-direct" && codexHooks == "ok":
		codex.State = "connected"
		codex.Summary = "已接入 · HTTP 直连 MCP + Hooks 正常"
	case codexCfg && codexHooks == "ok":
		codex.State = "configured"
		codex.Summary = "已写入 MCP 与 Hooks · 待启动加载"
	case codexCfg:
		codex.State = "warning"
		codex.Summary = fmt.Sprintf("MCP 已配置 (%s) · Hooks=%s", codexMode, codexHooks)
	case isDir(codexRoot):
		codex.State = "warning"
		codex.Summary = "检测到 .codex · 未配置 EvolvMem MCP"
	default:
		codex.State = "absent"
		codex.Summary = "未检测到安装"
	}

	// 3. Claude Code
	claudeCfg, claudeMode := detectJSONMCP(filepath.Join(homeDir, ".claude.json"))
	if !claudeCfg {
		claudeCfg, claudeMode = detectJSONMCP(filepath.Join(homeDir, ".claude", "settings.json"))
	}
	claudeProxy, claudeProxyUp := findProxy(proxies, "claude")
	claude := AgentMCPStatus{
		Name:         "Claude Code",
		AgentKey:     "claude",
		Configured:   claudeCfg,
		MCPMode:      claudeMode,
		HooksStatus:  "n/a",
		ProxyRunning: claudeProxyUp,
		ProxyPID:     claudeProxy.PID,
		ProxyVersion: claudeProxy.Version,
	}
	switch {
	case claudeProxyUp:
		claude.State = "connected"
		claude.Summary = fmt.Sprintf("已连接 · mcp-proxy 运行中 (PID %d)", claudeProxy.PID)
	case claudeCfg && claudeMode == "http-direct":
		claude.State = "connected"
		claude.Summary = "已接入 · HTTP 直连 MCP"
	case claudeCfg:
		claude.State = "configured"
		claude.Summary = "已配置 · 待启动加载"
	case isDir(filepath.Join(homeDir, ".claude")):
		claude.State = "absent"
		claude.Summary = "检测到 .claude · 尚未接入 EvolvMem MCP"
	default:
		claude.State = "absent"
		claude.Summary = "未检测到安装"
	}

	// 4. DSH
	dshRoot := cfg.ResolveDSHRoot()
	dshCfg, dshMode := detectJSONMCP(filepath.Join(dshRoot, "mcp.json"))
	if !dshCfg {
		dshCfg, dshMode = detectJSONMCP(filepath.Join(dshRoot, "config.json"))
	}
	dshProxy, dshProxyUp := findProxy(proxies, "dsh")
	dshCap := config.SourceEnabled(pol, "dsh", true)
	dsh := AgentMCPStatus{
		Name:          "DSH",
		AgentKey:      "dsh",
		Configured:    dshCfg,
		MCPMode:       dshMode,
		HooksStatus:   "n/a",
		ProxyRunning:  dshProxyUp,
		ProxyPID:      dshProxy.PID,
		ProxyVersion:  dshProxy.Version,
		CaptureSource: dshCap,
	}
	switch {
	case dshProxyUp:
		dsh.State = "connected"
		dsh.Summary = fmt.Sprintf("已连接 · mcp-proxy 运行中 (PID %d)", dshProxy.PID)
	case dshCfg:
		dsh.State = "connected"
		if dshMode == "mcp-proxy" {
			dsh.State = "configured"
			dsh.Summary = "已配置 mcp-proxy · 待启动加载"
		} else {
			dsh.Summary = "已接入 · HTTP 直连 MCP"
		}
	case isDir(dshRoot):
		dsh.State = "absent"
		if dshCap {
			dsh.Summary = "会话同步已开启 · 尚未配置 EvolvMem MCP"
		} else {
			dsh.Summary = "检测到 .dsh · 未配置 EvolvMem MCP"
		}
	default:
		dsh.State = "absent"
		dsh.Summary = "未检测到安装"
	}

	// 5. Kimi
	kimiRoot := cfg.ResolveKimiRoot()
	kimiCfg, kimiMode := detectJSONMCP(filepath.Join(kimiRoot, "mcp.json"))
	kimiProxy, kimiProxyUp := findProxy(proxies, "kimi")
	kimi := AgentMCPStatus{
		Name:          "Kimi",
		AgentKey:      "kimi",
		Configured:    kimiCfg,
		MCPMode:       kimiMode,
		HooksStatus:   "n/a",
		ProxyRunning:  kimiProxyUp,
		ProxyPID:      kimiProxy.PID,
		ProxyVersion:  kimiProxy.Version,
		CaptureSource: config.SourceEnabled(pol, "kimi", true),
	}
	switch {
	case kimiProxyUp:
		kimi.State = "connected"
		kimi.Summary = fmt.Sprintf("已连接 · mcp-proxy 运行中 (PID %d)", kimiProxy.PID)
	case kimiCfg:
		kimi.State = "configured"
		kimi.Summary = "已配置 MCP · 待启动加载"
	case isDir(kimiRoot):
		kimi.State = "absent"
		kimi.Summary = "检测到 .kimi · 尚未配置 EvolvMem MCP"
	default:
		kimi.State = "absent"
		kimi.Summary = "未检测到安装"
	}

	snap.Agents = []AgentMCPStatus{agy, codex, claude, dsh, kimi}
	return snap
}

// ProbeServer performs a live memory_status RPC against the EvolvMem LAN server.
func ProbeServer(ctx context.Context, clientHome string) ServerProbe {
	probe := ServerProbe{Checked: true}
	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		probe.WebURL = config.ResolveWebConsoleURL("")
		probe.Error = "尚未完成接入配置"
		return probe
	}
	pol := config.LoadServerPolicy(clientHome)
	probe.Endpoint = cfg.EffectiveEndpoint(pol)
	probe.WebURL = config.ResolveWebConsoleURL(cfg.URL)

	tok, err := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
	if err != nil {
		probe.Error = "凭据缺失（需重新授权）"
		return probe
	}

	mc := mcp.NewClient(cfg, pol, tok, 6*time.Second)
	t0 := time.Now()
	res, cerr := mc.CallTool(ctx, "memory_status", map[string]any{}, fmt.Sprintf("tray-%d", t0.UnixNano()), 2500)
	probe.LatencyMS = time.Since(t0).Milliseconds()
	if cerr != nil {
		msg := cerr.Error()
		switch {
		case strings.Contains(msg, "http_401"), strings.Contains(msg, "http_403"), strings.Contains(msg, "identity_mismatch"):
			probe.Error = "认证失败或权限不匹配"
		case strings.Contains(msg, "rpc_transport_failed"):
			probe.Error = "无法连接服务器（网络不可达或服务未启动）"
		default:
			probe.Error = msg
		}
		return probe
	}
	probe.Online = true
	probe.Backend, _ = res["backend"].(string)
	if v, ok := res["active_memories"].(float64); ok {
		probe.ActiveMemories = int(v)
	}
	if v, ok := res["session_archives"].(float64); ok {
		probe.SessionArchives = int(v)
	}
	return probe
}
