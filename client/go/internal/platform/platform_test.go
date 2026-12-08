package platform

import "testing"

func TestBuildWindowsAutostartSpec(t *testing.T) {
	home := `C:\Users\Test\AppData\Local\EvolvMem\Codex`
	boot := `C:\Users\Test\AppData\Local\EvolvMem\Codex\evolvmem-bootstrap.exe`

	runVal, taskExe, taskArgs := BuildWindowsAutostartSpec(home, boot, true)
	wantTray := `C:\Users\Test\AppData\Local\EvolvMem\Codex\evolvmem-tray.exe`
	if taskExe != wantTray {
		t.Fatalf("expected tray taskExe %q, got %q", wantTray, taskExe)
	}
	if taskArgs != "--ensure-daemon" {
		t.Fatalf("expected --ensure-daemon, got %q", taskArgs)
	}
	if runVal != `"`+wantTray+`"` {
		t.Fatalf("expected quoted tray runVal, got %q", runVal)
	}

	runVal2, taskExe2, taskArgs2 := BuildWindowsAutostartSpec(home, boot, false)
	if taskExe2 != boot || taskArgs2 != "run-daemon" {
		t.Fatalf("expected bootstrap fallback, got %q %q", taskExe2, taskArgs2)
	}
	if runVal2 != `"`+boot+`" run-daemon` {
		t.Fatalf("unexpected fallback runVal: %q", runVal2)
	}
}

func TestEncodePowerShellUTF16LE(t *testing.T) {
	// "hi" in UTF-16LE is 0x68 0x00 0x69 0x00 -> base64 "aABpAA=="
	got := EncodePowerShellUTF16LE("hi")
	if got != "aABpAA==" {
		t.Fatalf("expected aABpAA==, got %q", got)
	}
}
