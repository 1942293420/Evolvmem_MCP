package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"syscall"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/platform"
	"evolvmem/agent/internal/updater"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: evolvmem-bootstrap <run-daemon|hook|agy-hook|mcp-proxy|setup-agent|status|self-test|sync-now|pause|resume|discover-history|enroll|uninstall|version> [args...]")
		os.Exit(2)
	}
	sub := os.Args[1]
	clientHome := config.ClientHome()
	if sub == "run-daemon" {
		platform.DetachConsoleForDaemon()
		ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
		defer stop()
		os.Exit(runDaemonLoop(ctx, clientHome))
	}
	os.Exit(forwardToAgent(clientHome, os.Args[1:]))
}

func agentBinaryName() string {
	if runtime.GOOS == "windows" {
		return "evolvmem-agent.exe"
	}
	return "evolvmem-agent"
}

func resolveAgentPath(clientHome string) (string, *updater.BootstrapPointer) {
	var ptr updater.BootstrapPointer
	_ = config.ReadJSONFile(updater.PointerPath(clientHome), &ptr)

	tryOrder := []string{}
	if ptr.CurrentVersion != "" {
		tryOrder = append(tryOrder, ptr.CurrentVersion)
	}
	if ptr.PreviousVersion != "" && ptr.PreviousVersion != ptr.CurrentVersion {
		tryOrder = append(tryOrder, ptr.PreviousVersion)
	}
	if ptr.LastGoodVersion != "" {
		tryOrder = append(tryOrder, ptr.LastGoodVersion)
	}
	for _, v := range tryOrder {
		cand := filepath.Join(updater.VersionDir(clientHome, v), agentBinaryName())
		if fi, err := os.Stat(cand); err == nil && !fi.IsDir() {
			return cand, &ptr
		}
	}
	// Fallback: highest sorted directory under versions/
	if entries, err := os.ReadDir(filepath.Join(clientHome, "versions")); err == nil {
		var names []string
		for _, e := range entries {
			if e.IsDir() && !strings.HasSuffix(e.Name(), ".staging") {
				names = append(names, e.Name())
			}
		}
		sort.Sort(sort.Reverse(sort.StringSlice(names)))
		for _, v := range names {
			cand := filepath.Join(updater.VersionDir(clientHome, v), agentBinaryName())
			if fi, err := os.Stat(cand); err == nil && !fi.IsDir() {
				ptr.CurrentVersion = v
				return cand, &ptr
			}
		}
	}
	// Last fallback: alongside bootstrap executable
	exe, _ := os.Executable()
	adj := filepath.Join(filepath.Dir(exe), agentBinaryName())
	return adj, &ptr
}

func forwardToAgent(clientHome string, args []string) int {
	agentExe, _ := resolveAgentPath(clientHome)
	cmd := exec.Command(agentExe, args...)
	platform.HideChildWindow(cmd)
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	if err := cmd.Run(); err != nil {
		var ee *exec.ExitError
		if errors.As(err, &ee) {
			return ee.ExitCode()
		}
		fmt.Fprintf(os.Stderr, "evolvmem-bootstrap forward failed (%s): %v\n", agentExe, err)
		return 1
	}
	return 0
}

func rollbackTimeout() time.Duration {
	if v := strings.TrimSpace(os.Getenv("EVOLVMEM_ROLLBACK_TIMEOUT_MS")); v != "" {
		if d, err := time.ParseDuration(v + "ms"); err == nil && d > 0 {
			return d
		}
	}
	return 2 * time.Minute
}

func waitHooksIdle(clientHome string) {
	lockDir := filepath.Join(clientHome, "locks")
	done := make(chan struct{})
	go func() {
		if unlock, err := platform.AcquireFileLock(lockDir, "hooks-active"); err == nil {
			unlock()
		}
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(30 * time.Second):
	}
}

func performRollback(clientHome string, ptr *updater.BootstrapPointer, reason string) {
	if ptr == nil || ptr.PreviousVersion == "" || ptr.PreviousVersion == ptr.CurrentVersion {
		return
	}
	ptr.RollbackReason = reason
	ptr.CurrentVersion = ptr.PreviousVersion
	ptr.PendingVersion = ""
	ptr.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
	_ = config.WriteJSONAtomic(updater.PointerPath(clientHome), ptr)
}

func runDaemonLoop(ctx context.Context, clientHome string) int {
	unlock, err := platform.TryAcquireFileLock(filepath.Join(clientHome, "locks"), "bootstrap-daemon")
	if err != nil {
		return 0
	}
	defer unlock()

	for ctx.Err() == nil {
		agentExe, ptr := resolveAgentPath(clientHome)
		isPending := ptr != nil && ptr.PendingVersion != "" && ptr.PendingVersion == ptr.CurrentVersion

		cmd := exec.Command(agentExe, "daemon")
		platform.HideChildWindow(cmd)
		if runtime.GOOS != "windows" || os.Getenv("EVOLVMEM_FOREGROUND") == "1" {
			cmd.Stdout = os.Stdout
			cmd.Stderr = os.Stderr
		}
		if err := cmd.Start(); err != nil {
			if isPending {
				performRollback(clientHome, ptr, "start_failed")
				continue
			}
			select {
			case <-ctx.Done():
				return 0
			case <-time.After(10 * time.Second):
				continue
			}
		}

		waitCh := make(chan error, 1)
		go func() { waitCh <- cmd.Wait() }()

		var exitErr error
		if isPending {
			deadline := time.NewTimer(rollbackTimeout())
			healthTick := time.NewTicker(250 * time.Millisecond)
			confirmed := false
		pendingLoop:
			for !confirmed {
				select {
				case <-ctx.Done():
					_ = cmd.Process.Kill()
					<-waitCh
					deadline.Stop()
					healthTick.Stop()
					return 0
				case exitErr = <-waitCh:
					if _, serr := os.Stat(updater.HealthOKPath(clientHome, ptr.PendingVersion)); serr == nil {
						confirmed = true
					} else {
						performRollback(clientHome, ptr, "pending_exited_unhealthy")
					}
					break pendingLoop
				case <-healthTick.C:
					if _, serr := os.Stat(updater.HealthOKPath(clientHome, ptr.PendingVersion)); serr == nil {
						confirmed = true
						ptr.LastGoodVersion = ptr.PendingVersion
						ptr.PendingVersion = ""
						ptr.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
						_ = config.WriteJSONAtomic(updater.PointerPath(clientHome), ptr)
					}
				case <-deadline.C:
					_ = cmd.Process.Kill()
					<-waitCh
					performRollback(clientHome, ptr, "health_check_timeout")
					exitErr = errors.New("rollback_timeout")
					break pendingLoop
				}
			}
			deadline.Stop()
			healthTick.Stop()
			if !confirmed {
				continue
			}
			select {
			case <-ctx.Done():
				_ = cmd.Process.Kill()
				<-waitCh
				return 0
			case exitErr = <-waitCh:
			}
		} else {
			select {
			case <-ctx.Done():
				_ = cmd.Process.Kill()
				<-waitCh
				return 0
			case exitErr = <-waitCh:
			}
		}

		var ee *exec.ExitError
		if errors.As(exitErr, &ee) && ee.ExitCode() == updater.UpdateExitCode {
			waitHooksIdle(clientHome)
			continue
		}
		select {
		case <-ctx.Done():
			return 0
		case <-time.After(5 * time.Second):
		}
	}
	return 0
}
