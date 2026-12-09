package platform

import (
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf16"
)

func ValidateToken(tok string) (string, error) {
	t := strings.TrimSpace(tok)
	if len(t) < 1 || len(t) > 4096 {
		return "", fmt.Errorf("invalid_token_format")
	}
	for i := 0; i < len(t); i++ {
		if t[i] < 0x21 || t[i] > 0x7e {
			return "", fmt.Errorf("invalid_token_format")
		}
	}
	return t, nil
}

// AcquireFileLock opens a lockfile and blocks until acquired, returning a release func.
func AcquireFileLock(lockDir, scope string) (func(), error) {
	return lockPath(lockDir, scope, false)
}

// TryAcquireFileLock tries non-blocking exclusive lock; returns error immediately if already held.
func TryAcquireFileLock(lockDir, scope string) (func(), error) {
	return lockPath(lockDir, scope, true)
}

func lockPath(lockDir, scope string, nonBlocking bool) (func(), error) {
	if err := os.MkdirAll(lockDir, 0o700); err != nil {
		return nil, err
	}
	safe := strings.Map(func(r rune) rune {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '-' || r == '_' {
			return r
		}
		return '_'
	}, scope)
	return flockFile(filepath.Join(lockDir, safe+".lock"), nonBlocking)
}

// BuildWindowsAutostartSpec computes the HKCU Run value and Scheduled Task action for Windows.
func BuildWindowsAutostartSpec(clientHome, bootstrapExe string, trayExists bool) (runVal, taskExe, taskArgs string) {
	if trayExists {
		sep := string(filepath.Separator)
		if strings.Contains(clientHome, `\`) {
			sep = `\`
		}
		trayExe := strings.TrimRight(clientHome, `\/`) + sep + "evolvmem-tray.exe"
		return fmt.Sprintf(`"%s"`, trayExe), trayExe, "--ensure-daemon"
	}
	return fmt.Sprintf(`"%s" run-daemon`, bootstrapExe), bootstrapExe, "run-daemon"
}

// EncodePowerShellUTF16LE encodes a PowerShell script for powershell.exe -EncodedCommand.
func EncodePowerShellUTF16LE(script string) string {
	u16 := utf16.Encode([]rune(script))
	raw := make([]byte, len(u16)*2)
	for i, v := range u16 {
		binary.LittleEndian.PutUint16(raw[i*2:], v)
	}
	return base64.StdEncoding.EncodeToString(raw)
}

// MCPProxyProcess describes a running EvolvMem mcp-proxy bridge process.
type MCPProxyProcess struct {
	PID     int    `json:"pid"`
	Agent   string `json:"agent"`
	Version string `json:"version"`
	Command string `json:"command"`
}

// ParseMCPProxyCommandLine extracts the target agent name and client version from an mcp-proxy command line.
func ParseMCPProxyCommandLine(cmdLine string) (agent, version string, ok bool) {
	low := strings.ToLower(cmdLine)
	if !strings.Contains(low, "mcp-proxy") || !strings.Contains(low, "evolvmem") {
		return "", "", false
	}
	// Extract version from versions/<ver>/ or versions\<ver>\ path segment if present.
	norm := strings.ReplaceAll(cmdLine, `\`, "/")
	if idx := strings.Index(strings.ToLower(norm), "/versions/"); idx >= 0 {
		rest := norm[idx+len("/versions/"):]
		if slash := strings.IndexByte(rest, '/'); slash > 0 {
			version = strings.TrimSpace(rest[:slash])
		}
	}
	fields := strings.Fields(cmdLine)
	for i, f := range fields {
		clean := strings.Trim(f, `"'`)
		if clean == "--agent" && i+1 < len(fields) {
			agent = strings.ToLower(strings.Trim(fields[i+1], `"'`))
			break
		}
		if strings.HasPrefix(clean, "--agent=") {
			agent = strings.ToLower(strings.TrimPrefix(clean, "--agent="))
			break
		}
	}
	if agent == "" {
		agent = "antigravity"
	}
	return agent, version, true
}
