//go:build darwin

package platform

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

func ProtectBytes(plain []byte) ([]byte, error)                     { return append([]byte(nil), plain...), nil }
func ProtectBytesWithEntropy(plain []byte, _ string) ([]byte, error) { return append([]byte(nil), plain...), nil }
func UnprotectBytes(cipher []byte) ([]byte, error)                  { return append([]byte(nil), cipher...), nil }
func UnprotectBytesWithEntropy(cipher []byte, _ string) ([]byte, error) {
	return append([]byte(nil), cipher...), nil
}

func SaveToken(clientHome, expectedUser, token string) error {
	clean, err := ValidateToken(token)
	if err != nil {
		return err
	}
	acct := expectedUser
	if acct == "" {
		acct = "default"
	}
	if err := exec.Command("security", "add-generic-password", "-U", "-a", acct, "-s", "EvolvMem.Token", "-w", clean).Run(); err == nil {
		return nil
	}
	if err := os.MkdirAll(clientHome, 0o700); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(clientHome, "token.secret"), []byte(clean+"\n"), 0o600)
}

func LoadToken(clientHome, expectedUser, envVarName string) (string, error) {
	acct := expectedUser
	if acct == "" {
		acct = "default"
	}
	if out, err := exec.Command("security", "find-generic-password", "-a", acct, "-s", "EvolvMem.Token", "-w").Output(); err == nil {
		if tok, verr := ValidateToken(string(out)); verr == nil {
			return tok, nil
		}
	}
	if raw, err := os.ReadFile(filepath.Join(clientHome, "token.secret")); err == nil {
		if tok, verr := ValidateToken(string(raw)); verr == nil {
			return tok, nil
		}
	}
	if envVarName == "" {
		envVarName = "EVOLVMEM_TOKEN"
	}
	if v := strings.TrimSpace(os.Getenv(envVarName)); v != "" {
		if tok, verr := ValidateToken(v); verr == nil {
			return tok, nil
		}
	}
	return "", fmt.Errorf("missing_credential")
}

func DeleteToken(clientHome, expectedUser string) error {
	acct := expectedUser
	if acct == "" {
		acct = "default"
	}
	_ = exec.Command("security", "delete-generic-password", "-a", acct, "-s", "EvolvMem.Token").Run()
	if clientHome != "" {
		if err := os.Remove(filepath.Join(clientHome, "token.secret")); err != nil && !os.IsNotExist(err) {
			return err
		}
	}
	return nil
}

func DiskFreeBytes(path string) (int64, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, err
	}
	return int64(st.Bavail) * int64(st.Bsize), nil
}

func flockFile(path string, nonBlocking bool) (func(), error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	how := syscall.LOCK_EX
	if nonBlocking {
		how |= syscall.LOCK_NB
	}
	if err := syscall.Flock(int(f.Fd()), how); err != nil {
		_ = f.Close()
		return nil, err
	}
	return func() {
		_ = syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
		_ = f.Close()
	}, nil
}

func InstallAutostart(_clientHome, bootstrapExe string) error {
	home, _ := os.UserHomeDir()
	laDir := filepath.Join(home, "Library", "LaunchAgents")
	if err := os.MkdirAll(laDir, 0o755); err != nil {
		return err
	}
	plist := fmt.Sprintf(`<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.evolvmem.agent</string>
<key>ProgramArguments</key><array><string>%s</string><string>run-daemon</string></array>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>`, bootstrapExe)
	plistPath := filepath.Join(laDir, "com.evolvmem.agent.plist")
	if err := os.WriteFile(plistPath, []byte(plist), 0o644); err != nil {
		return err
	}
	_ = exec.Command("launchctl", "unload", plistPath).Run()
	return exec.Command("launchctl", "load", plistPath).Run()
}

func SpawnBackgroundDaemon(exePath string, args ...string) error {
	return exec.Command(exePath, args...).Start()
}

func HideChildWindow(_ *exec.Cmd) {}

func DetachConsoleForDaemon() {}

func EnableUTF8Console() {}

func EnsureAutostartSilent(_, _ string) error { return nil }

func UninstallAutostart(_clientHome string) error {
	home, _ := os.UserHomeDir()
	plistPath := filepath.Join(home, "Library", "LaunchAgents", "com.evolvmem.agent.plist")
	_ = exec.Command("launchctl", "unload", plistPath).Run()
	if err := os.Remove(plistPath); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}

func StopClientProcesses(_clientHome string) (int, error) {
	return 0, nil
}

func ListMCPProxyProcesses() ([]MCPProxyProcess, error) {
	return nil, nil
}

func EnsureTrayShortcuts(_ string) error { return nil }

func RemoveTrayShortcuts() error { return nil }
