//go:build linux

package platform

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

func ProtectBytes(plain []byte) ([]byte, error) {
	return append([]byte(nil), plain...), nil
}

func ProtectBytesWithEntropy(plain []byte, _ string) ([]byte, error) {
	return append([]byte(nil), plain...), nil
}

func UnprotectBytes(cipher []byte) ([]byte, error) {
	return append([]byte(nil), cipher...), nil
}

func UnprotectBytesWithEntropy(cipher []byte, _ string) ([]byte, error) {
	return append([]byte(nil), cipher...), nil
}

func SaveToken(clientHome, _expectedUser, token string) error {
	clean, err := ValidateToken(token)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(clientHome, 0o700); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(clientHome, "token.secret"), []byte(clean+"\n"), 0o600)
}

func LoadToken(clientHome, _expectedUser, envVarName string) (string, error) {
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

func DeleteToken(clientHome, _expectedUser string) error {
	if clientHome == "" {
		return nil
	}
	if err := os.Remove(filepath.Join(clientHome, "token.secret")); err != nil && !os.IsNotExist(err) {
		return err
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
	unitDir := filepath.Join(home, ".config", "systemd", "user")
	if err := os.MkdirAll(unitDir, 0o755); err != nil {
		return err
	}
	svc := fmt.Sprintf("[Unit]\nDescription=EvolvMem Agent\nAfter=network-online.target\n\n[Service]\nType=simple\nExecStart=%s run-daemon\nRestart=on-failure\nRestartSec=10\n\n[Install]\nWantedBy=default.target\n", bootstrapExe)
	if err := os.WriteFile(filepath.Join(unitDir, "evolvmem-agent.service"), []byte(svc), 0o644); err != nil {
		return err
	}
	_ = exec.Command("systemctl", "--user", "daemon-reload").Run()
	return exec.Command("systemctl", "--user", "enable", "--now", "evolvmem-agent.service").Run()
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
	unitPath := filepath.Join(home, ".config", "systemd", "user", "evolvmem-agent.service")
	_ = exec.Command("systemctl", "--user", "disable", "--now", "evolvmem-agent.service").Run()
	if err := os.Remove(unitPath); err != nil && !os.IsNotExist(err) {
		return err
	}
	_ = exec.Command("systemctl", "--user", "daemon-reload").Run()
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
