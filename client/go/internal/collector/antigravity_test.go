package collector

import (
	"bytes"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"evolvmem/agent/internal/config"
)

func TestFileURIToPath(t *testing.T) {
	if runtime.GOOS == "windows" {
		if got := FileURIToPath("file:///d%3A/Antigravity/Evolvmem"); !strings.EqualFold(got, `D:\Antigravity\Evolvmem`) {
			t.Fatalf("unexpected Windows path: %q", got)
		}
	} else {
		if got := FileURIToPath("file:///home/user/Evolvmem"); got != "/home/user/Evolvmem" {
			t.Fatalf("unexpected POSIX path: %q", got)
		}
	}
}

func TestDiscoverAntigravitySessions_StagingAndPrefixStability(t *testing.T) {
	clientHome := t.TempDir()
	agyRoot := t.TempDir()
	wsDir := t.TempDir()

	cid := "conv-test-1"
	logDir := filepath.Join(agyRoot, "brain", cid, ".system_generated", "logs")
	if err := os.MkdirAll(logDir, 0o755); err != nil {
		t.Fatal(err)
	}
	line1 := `{"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE","created_at":"2026-12-03T14:00:00Z","content":"hello"}` + "\n"
	srcPath := filepath.Join(logDir, "transcript.jsonl")
	if err := os.WriteFile(srcPath, []byte(line1), 0o600); err != nil {
		t.Fatal(err)
	}

	if err := SaveAgyMeta(clientHome, &AgyMeta{
		ConversationID: cid,
		Cwd:            wsDir,
		WorkspacePaths: []string{wsDir},
	}); err != nil {
		t.Fatal(err)
	}

	cfg := &config.Config{
		AntigravityRoot: agyRoot,
		Projects:        map[string]string{wsDir: "evolvmem"},
	}

	items1, errs1 := DiscoverAntigravitySessions(clientHome, cfg, time.Time{})
	if len(errs1) != 0 || len(items1) != 1 {
		t.Fatalf("expected 1 session, got items=%d errs=%v", len(items1), errs1)
	}
	if items1[0].SourceFormat != FormatAntigravity || items1[0].Project != "evolvmem" {
		t.Fatalf("unexpected metadata: %+v", items1[0])
	}
	staged1, err := os.ReadFile(items1[0].TranscriptPath)
	if err != nil {
		t.Fatal(err)
	}

	// Append line 2 (plus an incomplete trailing partial line that must be ignored)
	line2 := `{"step_index":1,"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","created_at":"2026-12-03T14:00:01Z","content":"hi"}` + "\n"
	partial := `{"step_index":2,"incomplete":`
	if err := os.WriteFile(srcPath, []byte(line1+line2+partial), 0o600); err != nil {
		t.Fatal(err)
	}

	items2, errs2 := DiscoverAntigravitySessions(clientHome, cfg, time.Time{})
	if len(errs2) != 0 || len(items2) != 1 {
		t.Fatalf("expected 1 session on append, got items=%d errs=%v", len(items2), errs2)
	}
	staged2, err := os.ReadFile(items2[0].TranscriptPath)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.HasPrefix(staged2, staged1) {
		t.Fatalf("staged file did not preserve byte prefix across append")
	}
	if bytes.Contains(staged2, []byte("incomplete")) {
		t.Fatalf("staged file included incomplete non-LF-terminated line")
	}
}
