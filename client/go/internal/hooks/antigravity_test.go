package hooks

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"evolvmem/agent/internal/config"
)

func TestCleanAntigravityPrompt(t *testing.T) {
	raw := "<USER_REQUEST>\nCheck EvolvMem status\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n2026\n</ADDITIONAL_METADATA>"
	if got := CleanAntigravityPrompt(raw); got != "Check EvolvMem status" {
		t.Fatalf("unexpected cleaned prompt: %q", got)
	}
	raw2 := "Plain prompt\n<USER_SETTINGS_CHANGE>\nfoo\n</USER_SETTINGS_CHANGE>"
	if got := CleanAntigravityPrompt(raw2); got != "Plain prompt" {
		t.Fatalf("unexpected cleaned prompt2: %q", got)
	}
}

func TestAntigravityHooks_DedupAndDeferredPitfall(t *testing.T) {
	clientHome := t.TempDir()
	wsDir := t.TempDir()

	var recallCalls int
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var rpc struct {
			Params struct {
				Name      string         `json:"name"`
				Arguments map[string]any `json:"arguments"`
			} `json:"params"`
		}
		_ = json.NewDecoder(r.Body).Decode(&rpc)
		var res map[string]any
		switch rpc.Params.Name {
		case "context_session_start":
			res = map[string]any{"authenticated_user": "user-1", "block": "SESSION_CTX"}
		case "context_project_recall":
			recallCalls++
			res = map[string]any{"authenticated_user": "user-1", "block": "PROJ_CTX"}
		case "experience_recall":
			surf, _ := rpc.Params.Arguments["surface"].(string)
			if surf == "instant-trigger" {
				res = map[string]any{
					"authenticated_user": "user-1",
					"results":            []any{map[string]any{"item_id": "pit-1", "delivery_id": "del-pit", "title": "Fix ModuleNotFoundError"}},
				}
			} else {
				res = map[string]any{
					"authenticated_user": "user-1",
					"results":            []any{map[string]any{"item_id": "exp-1", "delivery_id": "del-1", "title": "Tip"}},
				}
			}
		case "experience_delivery_confirm":
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		}
		txt, _ := json.Marshal(res)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"jsonrpc": "2.0",
			"result":  map[string]any{"content": []map[string]any{{"type": "text", "text": string(txt)}}},
		})
	}))
	defer srv.Close()

	t.Setenv("EVOLVMEM_TEST_TOKEN", "tok-1")
	cfg := &config.Config{
		Version:      1,
		URL:          srv.URL,
		ExpectedUser: "user-1",
		DeviceID:     "dev-1",
		TokenEnvVar:  "EVOLVMEM_TEST_TOKEN",
		Projects:     map[string]string{wsDir: "evolvmem"},
	}
	if err := config.WriteJSONAtomic(config.ConfigPath(clientHome), cfg); err != nil {
		t.Fatal(err)
	}

	// 1. SessionStart injects [EvolvMem connection metadata] + context
	startOut := RunAntigravity("session-start", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		ModelName:      "gemini-4-neon-high",
	})
	steps, ok := startOut["injectSteps"].([]any)
	if !ok || len(steps) != 1 {
		t.Fatalf("expected injectSteps on SessionStart: %#v", startOut)
	}

	// 2. First PreInvocation recalls once
	pre1 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nFix bug\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nt1\n</ADDITIONAL_METADATA>",
	})
	if len(pre1["injectSteps"].([]any)) != 1 || recallCalls != 1 {
		t.Fatalf("expected recall on first PreInvocation: calls=%d out=%#v", recallCalls, pre1)
	}

	// 3. Second PreInvocation in same turn (different metadata timestamp, same prompt) dedupes
	pre2 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nFix bug\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nt2\n</ADDITIONAL_METADATA>",
	})
	if len(pre2) != 0 || recallCalls != 1 {
		t.Fatalf("expected deduplicated empty PreInvocation: calls=%d out=%#v", recallCalls, pre2)
	}

	// 4. PostToolUse returns {} and queues deferred pitfall
	ptu := RunAntigravity("post-tool-use", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		ToolCall:       AntigravityToolCall{ID: "call-1", Name: "run_command"},
		Error:          "ModuleNotFoundError: No module named 'foo'",
	})
	if len(ptu) != 0 {
		t.Fatalf("PostToolUse must return empty object, got %#v", ptu)
	}

	// 5. Next PreInvocation (even with same prompt) injects deferred pitfall once and clears it
	pre3 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nFix bug\n</USER_REQUEST>",
	})
	steps3, ok := pre3["injectSteps"].([]any)
	if !ok || len(steps3) != 1 {
		t.Fatalf("expected deferred pitfall injectSteps on PreInvocation, got %#v", pre3)
	}
	sysMsg := steps3[0].(map[string]any)["systemMessage"].(map[string]any)["systemMessage"].(string)
	if !strings.Contains(sysMsg, "pit-1") {
		t.Fatalf("expected pit-1 in deferred injection: %q", sysMsg)
	}
	pre4 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nFix bug\n</USER_REQUEST>",
	})
	if len(pre4) != 0 {
		t.Fatalf("expected cleared pitfall on subsequent PreInvocation, got %#v", pre4)
	}
}

func TestRepairAntigravityPlugin(t *testing.T) {
	cfgRoot := t.TempDir()
	bootExe := `C:\Users\ASUS\AppData\Local\EvolvMem\Codex\evolvmem-bootstrap.exe`
	changed, err := RepairAntigravityPlugin(cfgRoot, bootExe)
	if err != nil || !changed {
		t.Fatalf("RepairAntigravityPlugin failed: changed=%v err=%v", changed, err)
	}
	// Idempotent second run
	changed2, err := RepairAntigravityPlugin(cfgRoot, bootExe)
	if err != nil || changed2 {
		t.Fatalf("expected idempotent second run, got changed=%v err=%v", changed2, err)
	}

	pluginRoot := filepath.Join(cfgRoot, "plugins", "evolvmem")
	rawPlug, err := os.ReadFile(filepath.Join(pluginRoot, "plugin.json"))
	if err != nil {
		t.Fatal(err)
	}
	var plug map[string]any
	if err := json.Unmarshal(rawPlug, &plug); err != nil {
		t.Fatal(err)
	}
	allowed := map[string]bool{
		"name": true, "displayName": true, "version": true, "description": true,
		"logo": true, "suggestedPrompts": true, "author": true, "homepage": true,
		"repository": true, "disabled": true,
	}
	for k := range plug {
		if !allowed[k] {
			t.Fatalf("unexpected top-level field %q in plugin.json", k)
		}
	}

	for _, rel := range []string{"mcp_config.json", "hooks.json", filepath.Join("rules", "AGENTS.md"), filepath.Join("skills", "evolvmem-memory", "SKILL.md"), filepath.Join("assets", "logo.svg")} {
		if _, err := os.Stat(filepath.Join(pluginRoot, rel)); err != nil {
			t.Fatalf("missing plugin file %s: %v", rel, err)
		}
	}
}
