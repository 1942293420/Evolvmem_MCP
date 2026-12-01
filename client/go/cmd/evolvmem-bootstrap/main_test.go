package main

import (
	"context"
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/updater"
)

func TestBootstrapAutomaticRollbackOnUnhealthyPendingVersion(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("POSIX shell stub used for rollback process test")
	}
	home := t.TempDir()
	t.Setenv("EVOLVMEM_CLIENT_HOME", home)
	t.Setenv("EVOLVMEM_ROLLBACK_TIMEOUT_MS", "400")

	vGood := "2.0.0-good"
	vBad := "2.0.1-bad"
	_ = os.MkdirAll(updater.VersionDir(home, vGood), 0o755)
	_ = os.MkdirAll(updater.VersionDir(home, vBad), 0o755)

	goodMarker := filepath.Join(home, "good-started.flag")
	goodScript := "#!/bin/sh\ntouch '" + goodMarker + "'\nsleep 2\n"
	badScript := "#!/bin/sh\nsleep 2\n" // never creates health-ok.json!

	_ = os.WriteFile(filepath.Join(updater.VersionDir(home, vGood), agentBinaryName()), []byte(goodScript), 0o755)
	_ = os.WriteFile(filepath.Join(updater.VersionDir(home, vBad), agentBinaryName()), []byte(badScript), 0o755)

	ptr := updater.BootstrapPointer{
		SchemaVersion:   1,
		CurrentVersion:  vBad,
		PreviousVersion: vGood,
		PendingVersion:  vBad,
		LastGoodVersion: vGood,
	}
	if err := config.WriteJSONAtomic(updater.PointerPath(home), &ptr); err != nil {
		t.Fatal(err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan int, 1)
	go func() {
		done <- runDaemonLoop(ctx, home)
	}()

	deadline := time.Now().Add(5 * time.Second)
	rolledBack := false
	for time.Now().Before(deadline) {
		var cur updater.BootstrapPointer
		if config.ReadJSONFile(updater.PointerPath(home), &cur) == nil && cur.CurrentVersion == vGood {
			if _, err := os.Stat(goodMarker); err == nil {
				rolledBack = true
				if cur.RollbackReason != "health_check_timeout" {
					t.Fatalf("unexpected rollback reason: %s", cur.RollbackReason)
				}
				break
			}
		}
		time.Sleep(50 * time.Millisecond)
	}
	cancel()
	<-done
	if !rolledBack {
		t.Fatalf("expected automatic rollback to %s and startup of good binary", vGood)
	}
}
