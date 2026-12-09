package config

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

const ClientKind = "go-agent"

type Config struct {
	Version                   int               `json:"version"`
	URL                       string            `json:"url"`
	TLSURL                    string            `json:"tls_url,omitempty"`
	ExpectedUser              string            `json:"expected_user"`
	DeviceID                  string            `json:"device_id"`
	Projects                  map[string]string `json:"projects"`
	StrictInjection           bool              `json:"strict_injection"`
	DecoderPython             string            `json:"decoder_python,omitempty"`
	PitfallPython             string            `json:"pitfall_python,omitempty"`
	CodexRoot                 string            `json:"codex_root,omitempty"`
	DSHRoot                   string            `json:"dsh_root,omitempty"`
	KimiRoot                  string            `json:"kimi_root,omitempty"`
	AntigravityRoot           string            `json:"antigravity_root,omitempty"`
	AntigravityConfigRoot     string            `json:"antigravity_config_root,omitempty"`
	CaptureSinceUTC           string            `json:"capture_since_utc,omitempty"`
	UploadChunksPerSession    int               `json:"upload_chunks_per_session,omitempty"`
	UploadRPCTimeoutSeconds   int               `json:"upload_rpc_timeout_seconds,omitempty"`
	ArchiveExtractEnabled     *bool             `json:"archive_extract_enabled,omitempty"`
	ReleaseChannel            string            `json:"release_channel,omitempty"`
	AutoUpdate                *bool             `json:"auto_update,omitempty"`
	AutoUpdateIntervalSeconds int               `json:"auto_update_interval_seconds,omitempty"`
	HeartbeatIntervalSeconds  int               `json:"heartbeat_interval_seconds,omitempty"`
	ExcludedSessionIDs        []string          `json:"excluded_session_ids,omitempty"`
	ExcludedWorkspaces        []string          `json:"excluded_workspaces,omitempty"`
	ExcludedProjects          []string          `json:"excluded_projects,omitempty"`
	TokenEnvVar               string            `json:"token_env_var,omitempty"`
	TokenFile                 string            `json:"token_file,omitempty"`
	PreferHTTPS               *bool             `json:"prefer_https,omitempty"`
}

// ClientHome returns the per-user agent data directory (matching PS1 %LOCALAPPDATA%\EvolvMem\Codex).
func ClientHome() string {
	if v := strings.TrimSpace(os.Getenv("EVOLVMEM_CLIENT_HOME")); v != "" {
		return filepath.Clean(v)
	}
	if runtime.GOOS == "windows" {
		if la := strings.TrimSpace(os.Getenv("LOCALAPPDATA")); la != "" {
			return filepath.Join(la, "EvolvMem", "Codex")
		}
		if up := strings.TrimSpace(os.Getenv("USERPROFILE")); up != "" {
			return filepath.Join(up, "AppData", "Local", "EvolvMem", "Codex")
		}
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".local", "share", "evolvmem-agent")
}

func ConfigPath(clientHome string) string {
	return filepath.Join(clientHome, "config.json")
}

func LoadConfig(clientHome string) (*Config, error) {
	p := ConfigPath(clientHome)
	raw, err := os.ReadFile(p)
	if err != nil {
		return nil, err
	}
	var cfg Config
	if err := json.Unmarshal(raw, &cfg); err != nil {
		return nil, err
	}
	cfg.ApplyDefaults()
	return &cfg, nil
}

func (c *Config) ApplyDefaults() {
	if c.Projects == nil {
		c.Projects = map[string]string{}
	}
	if c.UploadChunksPerSession <= 0 {
		c.UploadChunksPerSession = 256
	}
	if c.UploadRPCTimeoutSeconds <= 0 {
		c.UploadRPCTimeoutSeconds = 120
	}
	if strings.TrimSpace(c.ReleaseChannel) == "" {
		c.ReleaseChannel = "stable"
	}
	if c.HeartbeatIntervalSeconds < 60 {
		c.HeartbeatIntervalSeconds = 300
	}
	if c.AutoUpdateIntervalSeconds < 60 {
		c.AutoUpdateIntervalSeconds = 600
	}
	if strings.TrimSpace(c.TokenEnvVar) == "" {
		c.TokenEnvVar = "EVOLVMEM_TOKEN"
	}
}

func (c *Config) ExtractEnabled() bool {
	if c.ArchiveExtractEnabled == nil {
		return true
	}
	return *c.ArchiveExtractEnabled
}

func (c *Config) AutoUpdateEnabled() bool {
	if c.AutoUpdate == nil {
		return true
	}
	return *c.AutoUpdate
}

// EffectiveEndpoint picks HTTPS (:9443) when TLS URL is known and preferred, otherwise HTTP url.
func (c *Config) EffectiveEndpoint(pol *ServerPolicy) string {
	preferHTTPS := true
	if c.PreferHTTPS != nil {
		preferHTTPS = *c.PreferHTTPS
	}
	if pol != nil && pol.Features != nil {
		if v, ok := pol.Features["prefer_https"].(bool); ok {
			preferHTTPS = v
		}
	}
	if preferHTTPS {
		if strings.TrimSpace(c.TLSURL) != "" {
			return strings.TrimSpace(c.TLSURL)
		}
		if u := strings.TrimSpace(c.URL); strings.HasPrefix(u, "http://192.168.1.135:9378") {
			return "https://192.168.1.135:9443" + strings.TrimPrefix(u, "http://192.168.1.135:9378")
		}
	}
	return strings.TrimSpace(c.URL)
}

// ResolveWebConsoleURL derives the EvolvMem Web Console v2 HTTP URL (:9377) from the MCP URL.
func ResolveWebConsoleURL(rawURL string) string {
	u, err := url.Parse(strings.TrimSpace(rawURL))
	if err == nil && u.Hostname() != "" {
		return "http://" + u.Hostname() + ":9377"
	}
	return "http://192.168.1.135:9377"
}

func (c *Config) ResolveCodexRoot() string {
	if s := strings.TrimSpace(c.CodexRoot); s != "" {
		return filepath.Clean(s)
	}
	if s := strings.TrimSpace(os.Getenv("CODEX_HOME")); s != "" {
		return filepath.Clean(s)
	}
	if up := strings.TrimSpace(os.Getenv("USERPROFILE")); up != "" {
		return filepath.Join(up, ".codex")
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".codex")
}

func (c *Config) ResolveDSHRoot() string {
	if s := strings.TrimSpace(c.DSHRoot); s != "" {
		return filepath.Clean(s)
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".dsh")
}

func (c *Config) ResolveKimiRoot() string {
	if s := strings.TrimSpace(c.KimiRoot); s != "" {
		return filepath.Clean(s)
	}
	home, _ := os.UserHomeDir()
	kimiCode := filepath.Join(home, ".kimi-code")
	if fi, err := os.Stat(kimiCode); err == nil && fi.IsDir() {
		return kimiCode
	}
	legacy := filepath.Join(home, ".kimi")
	if fi, err := os.Stat(legacy); err == nil && fi.IsDir() {
		return legacy
	}
	return kimiCode
}

func (c *Config) ResolveAntigravityRoot() string {
	if s := strings.TrimSpace(c.AntigravityRoot); s != "" {
		return filepath.Clean(s)
	}
	if s := strings.TrimSpace(os.Getenv("ANTIGRAVITY_HOME")); s != "" {
		return filepath.Clean(s)
	}
	if up := strings.TrimSpace(os.Getenv("USERPROFILE")); up != "" {
		return filepath.Join(up, ".gemini", "antigravity")
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".gemini", "antigravity")
}

func (c *Config) ResolveAntigravityConfigRoot() string {
	if s := strings.TrimSpace(c.AntigravityConfigRoot); s != "" {
		return filepath.Clean(s)
	}
	if up := strings.TrimSpace(os.Getenv("USERPROFILE")); up != "" {
		return filepath.Join(up, ".gemini", "config")
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".gemini", "config")
}

// NormalizePath cleans paths consistently for prefix matching without resolving symlinks that might not exist.
func NormalizePath(p string) string {
	s := strings.TrimSpace(p)
	if s == "" {
		return ""
	}
	abs, err := filepath.Abs(s)
	if err == nil {
		s = abs
	}
	s = filepath.Clean(s)
	s = strings.TrimRight(s, `/\`)
	return s
}

func readAnchorProject(anchor string) string {
	fi, err := os.Stat(anchor)
	if err != nil || fi.IsDir() || fi.Size() <= 0 || fi.Size() > 16384 {
		return ""
	}
	var doc struct {
		Project string `json:"project"`
	}
	if err := ReadJSONFile(anchor, &doc); err != nil {
		return ""
	}
	proj := strings.TrimSpace(doc.Project)
	if proj != "" && len(proj) <= 128 && !strings.ContainsAny(proj, `/\`) && !strings.Contains(proj, "..") {
		return proj
	}
	return ""
}

// ResolveProjectFromAnchor walks up parent directories looking for .evolvmem.json project bindings,
// matching legacy PS1 Resolve-ProjectFromAnchor behavior. If none is found walking up, it checks
// immediate child directories and returns the project only when a single unambiguous anchor exists.
func ResolveProjectFromAnchor(workspace string) string {
	ws := NormalizePath(workspace)
	if ws == "" {
		return ""
	}
	home, _ := os.UserHomeDir()
	homeNorm := NormalizePath(home)
	cur := ws
	for depth := 0; depth < 10 && cur != ""; depth++ {
		if homeNorm != "" && strings.EqualFold(cur, homeNorm) {
			break
		}
		if proj := readAnchorProject(filepath.Join(cur, ".evolvmem.json")); proj != "" {
			return proj
		}
		parent := NormalizePath(filepath.Dir(cur))
		if parent == "" || strings.EqualFold(parent, cur) {
			break
		}
		cur = parent
	}
	if (homeNorm != "" && strings.EqualFold(ws, homeNorm)) || strings.EqualFold(NormalizePath(filepath.Dir(ws)), ws) {
		return ""
	}
	entries, err := os.ReadDir(ws)
	if err != nil {
		return ""
	}
	skipDirs := map[string]bool{
		"node_modules": true, "vendor": true, "__pycache__": true,
		"target": true, "dist": true, "build": true,
	}
	found := ""
	seenLow := ""
	checked := 0
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		name := entry.Name()
		if strings.HasPrefix(name, ".") || skipDirs[strings.ToLower(name)] {
			continue
		}
		checked++
		if checked > 40 {
			break
		}
		proj := readAnchorProject(filepath.Join(ws, name, ".evolvmem.json"))
		if proj == "" {
			continue
		}
		low := strings.ToLower(proj)
		if seenLow == "" {
			seenLow = low
			found = proj
		} else if low != seenLow {
			return ""
		}
	}
	return found
}

// ResolveProject resolves .evolvmem.json anchors first, then longest-prefix bindings from Config.Projects.
func (c *Config) ResolveProject(workspace string) string {
	ws := NormalizePath(workspace)
	if ws == "" {
		return ""
	}
	if anchored := ResolveProjectFromAnchor(ws); anchored != "" {
		return anchored
	}
	if len(c.Projects) == 0 {
		return ""
	}
	wsLow := strings.ToLower(strings.ReplaceAll(ws, `\`, `/`))
	bestProj := ""
	bestLen := -1
	for rawPrefix, proj := range c.Projects {
		np := NormalizePath(rawPrefix)
		if np == "" {
			continue
		}
		npLow := strings.ToLower(strings.ReplaceAll(np, `\`, `/`))
		if wsLow == npLow || strings.HasPrefix(wsLow, npLow+"/") {
			if len(npLow) > bestLen {
				bestLen = len(npLow)
				bestProj = strings.TrimSpace(proj)
			}
		}
	}
	return bestProj
}

func WorkspaceFingerprint(deviceID, workspace string) string {
	h := sha256.Sum256([]byte(strings.TrimSpace(deviceID) + "::" + strings.TrimSpace(workspace)))
	return hex.EncodeToString(h[:])[:32]
}

// ReadJSONFile reads and unmarshals JSON if present; returns os.ErrNotExist when absent.
func ReadJSONFile(path string, out any) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	if len(strings.TrimSpace(string(raw))) == 0 {
		return fmt.Errorf("empty_json:%s", path)
	}
	return json.Unmarshal(raw, out)
}

// WriteJSONAtomic writes compressed JSON atomically via temp file + rename.
func WriteJSONAtomic(path string, value any) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	raw, err := json.Marshal(value)
	if err != nil {
		return err
	}
	tmp := fmt.Sprintf("%s.%d.tmp", path, time.Now().UnixNano())
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return nil
}
