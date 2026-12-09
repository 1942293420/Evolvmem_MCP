package hooks

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"evolvmem/agent/internal/config"
)

const (
	DSHManagedBegin = "# BEGIN evolvmem-managed-mcp"
	DSHManagedEnd   = "# END evolvmem-managed-mcp"
)

// AgentSetupResult describes the result of configuring EvolvMem MCP/Hooks for one Agent.
type AgentSetupResult struct {
	Agent   string   `json:"agent"`
	OK      bool     `json:"ok"`
	Changed bool     `json:"changed"`
	Targets []string `json:"targets,omitempty"`
	Message string   `json:"message"`
	Error   string   `json:"error,omitempty"`
}

func isDirPath(p string) bool {
	if strings.TrimSpace(p) == "" {
		return false
	}
	fi, err := os.Stat(p)
	return err == nil && fi.IsDir()
}

func userHomeDirOrEmpty() string {
	if up := strings.TrimSpace(os.Getenv("USERPROFILE")); up != "" && os.PathSeparator == '\\' {
		return up
	}
	h, _ := os.UserHomeDir()
	return h
}

func renderDSHMCPBlock(bootstrapExe string) string {
	cmdPath := strings.ReplaceAll(filepath.ToSlash(filepath.Clean(bootstrapExe)), `\`, `/`)
	cmdPath = strings.ReplaceAll(cmdPath, "'", "''")
	return strings.Join([]string{
		DSHManagedBegin,
		"- insert:",
		"    - id: mcp-evolvmem",
		"      name: '@deepseek-ai/dsh-mcp-client'",
		"      config:",
		"        serverName: evolvmem",
		"        transport: stdio",
		fmt.Sprintf("        command: '%s'", cmdPath),
		"        args:",
		"          - mcp-proxy",
		"          - --agent",
		"          - dsh",
		"        toolCallTimeoutMs: 120000",
		DSHManagedEnd,
	}, "\n")
}

// stripManagedAndLegacyDSHMCP removes any previous EvolvMem managed block or legacy
// manual `- insert:` block containing `id: mcp-evolvmem` from cordis.patch.yml while
// preserving all unrelated entries and comments.
func stripManagedAndLegacyDSHMCP(raw string) string {
	norm := strings.ReplaceAll(raw, "\r\n", "\n")
	lines := strings.Split(norm, "\n")

	var pass1 []string
	inManaged := false
	for _, ln := range lines {
		trim := strings.TrimSpace(ln)
		if trim == DSHManagedBegin {
			inManaged = true
			continue
		}
		if inManaged {
			if trim == DSHManagedEnd {
				inManaged = false
			}
			continue
		}
		pass1 = append(pass1, ln)
	}

	// Pass 2: remove any legacy manual `- insert:` block whose body contains `id: mcp-evolvmem`
	var out []string
	for i := 0; i < len(pass1); {
		trim := strings.TrimSpace(pass1[i])
		// Check for a top-level `- insert:` sequence item (column 0)
		if strings.HasPrefix(pass1[i], "- insert:") || trim == "- insert:" && !strings.HasPrefix(pass1[i], " ") && !strings.HasPrefix(pass1[i], "\t") {
			j := i + 1
			hasEvolvMem := false
			for j < len(pass1) {
				next := pass1[j]
				nt := strings.TrimSpace(next)
				if nt == "" {
					// Peek ahead: if next non-empty line is top-level (not indented), stop before blank
					k := j + 1
					for k < len(pass1) && strings.TrimSpace(pass1[k]) == "" {
						k++
					}
					if k >= len(pass1) || (!strings.HasPrefix(pass1[k], " ") && !strings.HasPrefix(pass1[k], "\t")) {
						break
					}
					j++
					continue
				}
				if !strings.HasPrefix(next, " ") && !strings.HasPrefix(next, "\t") {
					break
				}
				if strings.Contains(nt, "id: mcp-evolvmem") || strings.Contains(nt, "serverName: evolvmem") {
					hasEvolvMem = true
				}
				j++
			}
			if hasEvolvMem {
				// Also drop an immediately preceding `# --- EvolvMem MCP ...` header comment if present
				for len(out) > 0 {
					prev := strings.TrimSpace(out[len(out)-1])
					if strings.HasPrefix(prev, "#") && strings.Contains(strings.ToLower(prev), "evolvmem") {
						out = out[:len(out)-1]
						continue
					}
					break
				}
				i = j
				continue
			}
		}
		out = append(out, pass1[i])
		i++
	}
	return strings.Join(out, "\n")
}

func patchDSHCordisYAML(path, bootstrapExe string) (bool, error) {
	var orig string
	if raw, err := os.ReadFile(path); err == nil {
		orig = string(raw)
	}
	cleaned := stripManagedAndLegacyDSHMCP(orig)
	block := renderDSHMCPBlock(bootstrapExe)

	// Check if cleaned file only contains comments/blank lines and a bare `[]`
	lines := strings.Split(strings.ReplaceAll(cleaned, "\r\n", "\n"), "\n")
	var nonEmptyNonComment []int
	for idx, ln := range lines {
		t := strings.TrimSpace(ln)
		if t == "" || strings.HasPrefix(t, "#") {
			continue
		}
		nonEmptyNonComment = append(nonEmptyNonComment, idx)
	}

	var updated string
	if len(nonEmptyNonComment) == 1 && strings.TrimSpace(lines[nonEmptyNonComment[0]]) == "[]" {
		// Remove the bare empty array `[]` line so remaining header comments format identically on re-runs
		lines = append(lines[:nonEmptyNonComment[0]], lines[nonEmptyNonComment[0]+1:]...)
		cleaned = strings.Join(lines, "\n")
	}
	trimmed := strings.TrimRight(cleaned, " \t\r\n")
	if trimmed == "" {
		updated = "# EvolvMem MCP patch layer\n" + block + "\n"
	} else {
		updated = trimmed + "\n\n" + block + "\n"
	}

	if strings.ReplaceAll(orig, "\r\n", "\n") == updated {
		return false, nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return false, err
	}
	if err := writeTextAtomic(path, updated); err != nil {
		return false, err
	}
	return true, nil
}

func writeTextAtomic(path, content string) error {
	tmp := fmt.Sprintf("%s.tmp.%d", path, os.Getpid())
	if err := os.WriteFile(tmp, []byte(content), 0o600); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return os.WriteFile(path, []byte(content), 0o600)
	}
	return nil
}

// DiscoverDSHProfiles returns profile names under <dshRoot>/profiles (e.g. desktop, web, headless, tui).
func DiscoverDSHProfiles(dshRoot string) []string {
	profRoot := filepath.Join(dshRoot, "profiles")
	entries, err := os.ReadDir(profRoot)
	if err != nil {
		return nil
	}
	var names []string
	for _, e := range entries {
		if !e.IsDir() {
			continue
		}
		name := e.Name()
		if strings.HasPrefix(name, ".") || strings.EqualFold(name, "node_modules") {
			continue
		}
		// Only treat directories that have cordis.yml / cordis.patch.yml / package.json as real profiles
		dir := filepath.Join(profRoot, name)
		hasMarker := false
		for _, f := range []string{"cordis.patch.yml", "cordis.yml", "package.json"} {
			if _, serr := os.Stat(filepath.Join(dir, f)); serr == nil {
				hasMarker = true
				break
			}
		}
		if hasMarker {
			names = append(names, name)
		}
	}
	sort.Strings(names)
	return names
}

// EnsureDSHMCP installs or updates the EvolvMem stdio mcp-proxy entry in every DSH profile's cordis.patch.yml.
func EnsureDSHMCP(dshRoot, bootstrapExe string) (AgentSetupResult, error) {
	res := AgentSetupResult{Agent: "dsh"}
	if strings.TrimSpace(dshRoot) == "" {
		res.Error = "dsh_root_empty"
		return res, fmt.Errorf("dsh root empty")
	}
	profiles := DiscoverDSHProfiles(dshRoot)
	if len(profiles) == 0 {
		profiles = []string{"desktop", "web"}
	}
	var changedAny bool
	for _, prof := range profiles {
		p := filepath.Join(dshRoot, "profiles", prof, "cordis.patch.yml")
		changed, err := patchDSHCordisYAML(p, bootstrapExe)
		if err != nil {
			res.Error = err.Error()
			return res, err
		}
		if changed {
			changedAny = true
		}
		res.Targets = append(res.Targets, prof)
	}
	res.OK = true
	res.Changed = changedAny
	if changedAny {
		res.Message = fmt.Sprintf("已为 DSH 写入安全 mcp-proxy 配置（%s），重启 DSH 生效", strings.Join(res.Targets, ", "))
	} else {
		res.Message = fmt.Sprintf("DSH MCP 配置已是最新（%s），若未连接请重启 DSH", strings.Join(res.Targets, ", "))
	}
	return res, nil
}

// EnsureKimiMCP installs or upgrades EvolvMem stdio mcp-proxy inside <kimiRoot>/mcp.json
// while preserving all other MCP servers (e.g. rea).
func EnsureKimiMCP(kimiRoot, bootstrapExe string) (AgentSetupResult, error) {
	res := AgentSetupResult{Agent: "kimi"}
	if strings.TrimSpace(kimiRoot) == "" {
		res.Error = "kimi_root_empty"
		return res, fmt.Errorf("kimi root empty")
	}
	if err := os.MkdirAll(kimiRoot, 0o755); err != nil {
		res.Error = err.Error()
		return res, err
	}
	mcpPath := filepath.Join(kimiRoot, "mcp.json")
	doc := map[string]any{}
	if raw, err := os.ReadFile(mcpPath); err == nil && len(strings.TrimSpace(string(raw))) > 0 {
		_ = json.Unmarshal(raw, &doc)
	}
	servers, ok := doc["mcpServers"].(map[string]any)
	if !ok || servers == nil {
		servers = map[string]any{}
	}
	desired := map[string]any{
		"command":          filepath.Clean(bootstrapExe),
		"args":             []any{"mcp-proxy", "--agent", "kimi"},
		"startupTimeoutMs": 60000,
		"toolTimeoutMs":    60000,
	}
	prevRaw, _ := json.Marshal(servers["evolvmem"])
	nextRaw, _ := json.Marshal(desired)
	changed := string(prevRaw) != string(nextRaw)
	servers["evolvmem"] = desired
	doc["mcpServers"] = servers
	if changed {
		if err := config.WriteJSONAtomic(mcpPath, doc); err != nil {
			res.Error = err.Error()
			return res, err
		}
	}
	res.OK = true
	res.Changed = changed
	res.Targets = []string{mcpPath}
	if changed {
		res.Message = fmt.Sprintf("已为 Kimi Code 写入安全 mcp-proxy 配置（%s），重启 Kimi Code 生效", filepath.Base(kimiRoot))
	} else {
		res.Message = fmt.Sprintf("Kimi Code MCP 配置已是最新（%s），若未连接请重启 Kimi Code", filepath.Base(kimiRoot))
	}
	return res, nil
}

// EnsureClaudeMCP installs or upgrades EvolvMem stdio mcp-proxy in ~/.claude.json
// while preserving all existing Claude Code settings.
func EnsureClaudeMCP(homeDir, bootstrapExe string) (AgentSetupResult, error) {
	res := AgentSetupResult{Agent: "claude"}
	if strings.TrimSpace(homeDir) == "" {
		res.Error = "home_dir_empty"
		return res, fmt.Errorf("home dir empty")
	}
	claudeJSON := filepath.Join(homeDir, ".claude.json")
	doc := map[string]any{}
	if raw, err := os.ReadFile(claudeJSON); err == nil && len(strings.TrimSpace(string(raw))) > 0 {
		_ = json.Unmarshal(raw, &doc)
	}
	servers, ok := doc["mcpServers"].(map[string]any)
	if !ok || servers == nil {
		servers = map[string]any{}
	}
	desired := map[string]any{
		"type":    "stdio",
		"command": filepath.Clean(bootstrapExe),
		"args":    []any{"mcp-proxy", "--agent", "claude"},
	}
	prevRaw, _ := json.Marshal(servers["evolvmem"])
	nextRaw, _ := json.Marshal(desired)
	changed := string(prevRaw) != string(nextRaw)
	servers["evolvmem"] = desired
	doc["mcpServers"] = servers
	if changed {
		if err := config.WriteJSONAtomic(claudeJSON, doc); err != nil {
			res.Error = err.Error()
			return res, err
		}
	}
	res.OK = true
	res.Changed = changed
	res.Targets = []string{claudeJSON}
	if changed {
		res.Message = "已为 Claude Code 写入安全 mcp-proxy 配置（~/.claude.json），重启 Claude Code 生效"
	} else {
		res.Message = "Claude Code MCP 配置已是最新，若未连接请重启 Claude Code"
	}
	return res, nil
}

// EnsureCodexMCPAndHooks repairs Codex hooks/AGENTS.md and adds a stdio mcp-proxy
// section to config.toml if [mcp_servers.evolvmem] is missing.
func EnsureCodexMCPAndHooks(codexRoot, bootstrapExe string) (AgentSetupResult, error) {
	res := AgentSetupResult{Agent: "codex"}
	if strings.TrimSpace(codexRoot) == "" {
		res.Error = "codex_root_empty"
		return res, fmt.Errorf("codex root empty")
	}
	if err := os.MkdirAll(codexRoot, 0o755); err != nil {
		res.Error = err.Error()
		return res, err
	}
	hooksChanged, err := RepairCodexConfig(codexRoot, bootstrapExe)
	if err != nil {
		res.Error = err.Error()
		return res, err
	}
	tomlPath := filepath.Join(codexRoot, "config.toml")
	tomlChanged := false
	orig := ""
	if raw, rerr := os.ReadFile(tomlPath); rerr == nil {
		orig = string(raw)
	}
	if !strings.Contains(strings.ToLower(orig), "[mcp_servers.evolvmem]") {
		escapedCmd := strings.ReplaceAll(filepath.Clean(bootstrapExe), `\`, `\\`)
		block := fmt.Sprintf("\n[mcp_servers.evolvmem]\ncommand = \"%s\"\nargs = [\"mcp-proxy\", \"--agent\", \"codex\"]\nstartup_timeout_sec = 60\ntool_timeout_sec = 60\n", escapedCmd)
		updated := strings.TrimRight(orig, "\r\n") + "\n" + block
		if strings.TrimSpace(orig) == "" {
			updated = strings.TrimLeft(block, "\n")
		}
		if werr := writeTextAtomic(tomlPath, updated); werr != nil {
			res.Error = werr.Error()
			return res, werr
		}
		tomlChanged = true
	}
	res.OK = true
	res.Changed = hooksChanged || tomlChanged
	res.Targets = []string{tomlPath}
	if res.Changed {
		res.Message = "已写入并校验 Codex MCP、Hooks 与 AGENTS.md（重启 Codex 生效）"
	} else {
		res.Message = "Codex MCP、Hooks 与 AGENTS.md 已是最新配置"
	}
	return res, nil
}

// SetupAgent configures EvolvMem MCP (and Hooks where applicable) for a single Agent key.
func SetupAgent(agentKey string, cfg *config.Config, bootstrapExe, version string) AgentSetupResult {
	key := strings.ToLower(strings.TrimSpace(agentKey))
	switch key {
	case "antigravity", "agy":
		changed, err := EnsureAntigravityPlugin(cfg.ResolveAntigravityConfigRoot(), bootstrapExe, version, true)
		if err != nil {
			return AgentSetupResult{Agent: "antigravity", Error: err.Error(), Message: "修复 Antigravity 失败: " + err.Error()}
		}
		msg := "Antigravity MCP、Hooks 与规则已是最新配置（若显示待加载，请重启 Antigravity）"
		if changed {
			msg = "已写入 Antigravity MCP 与插件配置（请重启 Antigravity 生效）"
		}
		return AgentSetupResult{Agent: "antigravity", OK: true, Changed: changed, Targets: []string{cfg.ResolveAntigravityConfigRoot()}, Message: msg}
	case "codex":
		r, err := EnsureCodexMCPAndHooks(cfg.ResolveCodexRoot(), bootstrapExe)
		if err != nil {
			r.Message = "配置 Codex 失败: " + err.Error()
		}
		return r
	case "claude", "claude-code":
		r, err := EnsureClaudeMCP(userHomeDirOrEmpty(), bootstrapExe)
		if err != nil {
			r.Message = "配置 Claude Code 失败: " + err.Error()
		}
		return r
	case "dsh":
		r, err := EnsureDSHMCP(cfg.ResolveDSHRoot(), bootstrapExe)
		if err != nil {
			r.Message = "配置 DSH 失败: " + err.Error()
		}
		return r
	case "kimi", "kimi-code":
		r, err := EnsureKimiMCP(cfg.ResolveKimiRoot(), bootstrapExe)
		if err != nil {
			r.Message = "配置 Kimi Code 失败: " + err.Error()
		}
		return r
	default:
		return AgentSetupResult{Agent: key, Error: "unsupported_agent", Message: "不支持的 Agent: " + key}
	}
}

// SetupAllDetectedAgents configures EvolvMem MCP for Antigravity and every other locally detected Agent.
func SetupAllDetectedAgents(cfg *config.Config, bootstrapExe, version string) []AgentSetupResult {
	home := userHomeDirOrEmpty()
	var results []AgentSetupResult

	if isDirPath(cfg.ResolveAntigravityRoot()) || isDirPath(cfg.ResolveAntigravityConfigRoot()) {
		results = append(results, SetupAgent("antigravity", cfg, bootstrapExe, version))
	}
	if isDirPath(cfg.ResolveCodexRoot()) {
		results = append(results, SetupAgent("codex", cfg, bootstrapExe, version))
	}
	if isDirPath(filepath.Join(home, ".claude")) {
		results = append(results, SetupAgent("claude", cfg, bootstrapExe, version))
	}
	if isDirPath(cfg.ResolveDSHRoot()) {
		results = append(results, SetupAgent("dsh", cfg, bootstrapExe, version))
	}
	if isDirPath(cfg.ResolveKimiRoot()) {
		results = append(results, SetupAgent("kimi", cfg, bootstrapExe, version))
	}
	return results
}
