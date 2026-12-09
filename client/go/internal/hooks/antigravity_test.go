package hooks

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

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

func TestAgyHookCommandWindows(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("Windows command shell quoting")
	}
	got := agyHookCommand(`C:\Program Files\EvolvMem\bootstrap.exe`, "session-start")
	want := `cmd.exe /d /v:off /s /c ""C:\Program Files\EvolvMem\bootstrap.exe" agy-hook session-start"`
	if got != want || strings.Contains(got, `\"`) {
		t.Fatalf("invalid cmd.exe quoting: %q", got)
	}
}

func assertAgyUserMarkdown(t *testing.T, out map[string]any, expected string) {
	t.Helper()
	steps := out["injectSteps"].([]any)
	msg := steps[0].(map[string]any)["systemMessage"].(map[string]any)
	if _, hasMeta := msg["metadata"]; hasMeta {
		t.Fatalf("systemMessage must not contain metadata map (triggers Antigravity 2.38.0 ScrubInternalFields panic): %#v", msg)
	}
	actual, _ := msg["systemMessage"].(string)
	if !strings.Contains(actual, expected) {
		t.Fatalf("systemMessage %q does not contain %q", actual, expected)
	}
}

func TestAntigravityHooks_DedupAndDeferredPitfall(t *testing.T) {
	clientHome := t.TempDir()
	wsDir := t.TempDir()

	var sessionStartDisclosure string
	var sessionStartMaxChars float64
	var sessionStartCalls int
	var recallCalls int
	var expRecallSurfaces []string
	var receipts []string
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
			sessionStartCalls++
			sessionStartDisclosure, _ = rpc.Params.Arguments["disclosure"].(string)
			sessionStartMaxChars, _ = rpc.Params.Arguments["max_chars"].(float64)
			res = map[string]any{
				"authenticated_user": "user-1",
				"block":              "当前断点：ws-1 (rev=5) 召回修复已上线（续接请调 continuity_resume）",
				"experience_catalog": map[string]any{
					"total":       42,
					"by_category": map[string]any{"前端经验": 12, "业务经验": 30},
				},
			}
		case "context_project_recall":
			recallCalls++
			res = map[string]any{"authenticated_user": "user-1", "block": "PROJ_CTX"}
		case "experience_recall":
			surf, _ := rpc.Params.Arguments["surface"].(string)
			expRecallSurfaces = append(expRecallSurfaces, surf)
			if surf == "instant-trigger" {
				res = map[string]any{
					"authenticated_user": "user-1",
					"results":            []any{map[string]any{"item_id": "pit-1", "delivery_id": "del-pit", "title": "Fix ModuleNotFoundError"}},
				}
			} else {
				res = map[string]any{
					"authenticated_user": "user-1",
					"results":            []any{map[string]any{"id": "exp-1", "delivery_id": "del-1", "category": "前端经验", "problem": "高密度明细用窄侧边栏拥挤", "reusable_experience": "高密度明细禁用窄侧边栏抽屉"}},
				}
			}
		case "experience_delivery_confirm":
			receipts = append(receipts, rpc.Params.Arguments["surface"].(string))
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

	// 1. SessionStart injects [EvolvMem connection metadata] + L0 navigation without calling experience_recall
	startOut := RunAntigravity("session-start", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		ModelName:      "gemini-4-neon-high",
	})
	steps, ok := startOut["injectSteps"].([]any)
	if !ok || len(steps) != 1 {
		t.Fatalf("expected injectSteps on SessionStart: %#v", startOut)
	}
	if sessionStartCalls != 1 || sessionStartDisclosure != "l0" || sessionStartMaxChars != 600 {
		t.Fatalf("expected L0 context_session_start, got calls=%d disclosure=%q max_chars=%v", sessionStartCalls, sessionStartDisclosure, sessionStartMaxChars)
	}
	if len(expRecallSurfaces) != 0 || len(receipts) != 0 {
		t.Fatalf("SessionStart must not call experience_recall or emit delivery receipt: surfaces=%v receipts=%v", expRecallSurfaces, receipts)
	}
	assertAgyUserMarkdown(t, startOut, "✦ **EvolvMem 已接入当前会话**")
	assertAgyUserMarkdown(t, startOut, "L0 导航已就绪（共 42 条经验按需召回）")
	startSysMsg := steps[0].(map[string]any)["systemMessage"].(map[string]any)["systemMessage"].(string)
	if !strings.Contains(startSysMsg, "[EvolvMem L0 导航]") || !strings.Contains(startSysMsg, "经验目录：共 42 条（前端经验 12｜业务经验 30）") {
		t.Fatalf("unexpected L0 systemMessage: %q", startSysMsg)
	}

	// 2. First PreInvocation recalls once and renders compact L1 clue lines (no raw JSON dump)
	pre1 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nFix bug\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nt1\n</ADDITIONAL_METADATA>",
	})
	if len(pre1["injectSteps"].([]any)) != 1 || recallCalls != 1 {
		t.Fatalf("expected recall on first PreInvocation: calls=%d out=%#v", recallCalls, pre1)
	}
	assertAgyUserMarkdown(t, pre1, "本轮召回 1 条相关线索**：1.「")
	pre1SysMsg := pre1["injectSteps"].([]any)[0].(map[string]any)["systemMessage"].(map[string]any)["systemMessage"].(string)
	if !strings.Contains(pre1SysMsg, "[EvolvMem L1 线索") || !strings.Contains(pre1SysMsg, "exp-1 | deliv:del-1") || strings.Contains(pre1SysMsg, `"delivery_id":`) {
		t.Fatalf("expected compact L1 text clue without raw JSON dump, got: %q", pre1SysMsg)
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
	if got := strings.Join(receipts, ","); got != "prompt-submit" {
		t.Fatalf("unexpected receipts before deferred injection: %s", got)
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
	assertAgyUserMarkdown(t, pre3, "报错即时避坑提醒已注入")
	if got := strings.Join(receipts, ","); got != "prompt-submit,instant-trigger" {
		t.Fatalf("missing deferred delivery receipt: %s", got)
	}
	pre4 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-1",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nFix bug\n</USER_REQUEST>",
	})
	if len(pre4) != 0 {
		t.Fatalf("expected cleared pitfall on subsequent PreInvocation, got %#v", pre4)
	}

	// 6. SessionStart with LastUserInput still lets Turn-1 PreInvocation run L1 recall once, then dedupes
	startWithPrompt := RunAntigravity("session-start", clientHome, &AntigravityEvent{
		ConversationID: "cid-2",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nCheck layout\n</USER_REQUEST>",
	})
	assertAgyUserMarkdown(t, startWithPrompt, "✦ **EvolvMem 已接入当前会话**")
	preTurn1 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-2",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nCheck layout\n</USER_REQUEST>",
	})
	if len(preTurn1["injectSteps"].([]any)) != 1 || recallCalls != 2 {
		t.Fatalf("expected Turn-1 PreInvocation after L0 SessionStart to recall once: calls=%d out=%#v", recallCalls, preTurn1)
	}
	preSame := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-2",
		WorkspacePaths: []string{wsDir},
		LastUserInput:  "<USER_REQUEST>\nCheck layout\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nt3\n</ADDITIONAL_METADATA>",
	})
	if len(preSame) != 0 || recallCalls != 2 {
		t.Fatalf("expected repeated PreInvocation in Turn-1 to dedupe: calls=%d out=%#v", recallCalls, preSame)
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

func TestEnsureAntigravityPluginVersionAndForce(t *testing.T) {
	base := t.TempDir()
	missingRoot := filepath.Join(base, ".gemini", "config")
	bootExe := `C:\EvolvMem\evolvmem-bootstrap.exe`

	// force=false does not create missing root
	changed, err := EnsureAntigravityPlugin(missingRoot, bootExe, "2.0.11-test", false)
	if err != nil || changed {
		t.Fatalf("expected no-op when force=false, got changed=%v err=%v", changed, err)
	}
	if _, serr := os.Stat(missingRoot); !os.IsNotExist(serr) {
		t.Fatalf("expected missing root to remain absent")
	}

	// force=true creates root and writes agent version into plugin.json
	changed, err = EnsureAntigravityPlugin(missingRoot, bootExe, "2.0.11-test", true)
	if err != nil || !changed {
		t.Fatalf("expected force=true creation, got changed=%v err=%v", changed, err)
	}
	raw, err := os.ReadFile(filepath.Join(missingRoot, "plugins", "evolvmem", "plugin.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	if doc["version"] != "2.0.11-test" {
		t.Fatalf("expected plugin version 2.0.11-test, got %v", doc["version"])
	}
}

func TestRemoveAntigravityPlugin(t *testing.T) {
	base := t.TempDir()
	agyRoot := filepath.Join(base, ".gemini", "config")
	removed, err := RemoveAntigravityPlugin(agyRoot)
	if err != nil || removed {
		t.Fatalf("expected no-op remove when absent, removed=%v err=%v", removed, err)
	}
	if _, err := EnsureAntigravityPlugin(agyRoot, `C:\EvolvMem\evolvmem-bootstrap.exe`, "2.0.14-test", true); err != nil {
		t.Fatal(err)
	}
	removed, err = RemoveAntigravityPlugin(agyRoot)
	if err != nil || !removed {
		t.Fatalf("expected plugin removed, removed=%v err=%v", removed, err)
	}
	if _, serr := os.Stat(filepath.Join(agyRoot, "plugins", "evolvmem")); !os.IsNotExist(serr) {
		t.Fatalf("expected evolvmem plugin directory deleted")
	}
}

func TestFormatL0NavigationBlockIncludesPinnedRules(t *testing.T) {
	out := formatL0NavigationBlock(map[string]any{
		"block": "当前断点：ws-1",
		"experience_catalog": map[string]any{
			"total":       5,
			"by_category": map[string]any{"前端经验": 5},
			"pinned_rules": []any{
				map[string]any{"id": "exp-1", "category": "前端经验", "rule": "高密度列表禁用侧边抽屉"},
				map[string]any{"id": "exp-2", "category": "系统环境经验", "rule": "上线严禁覆盖远端 .env"},
			},
		},
	})
	if !strings.Contains(out, "常驻铁律（置顶）：") ||
		!strings.Contains(out, "- [前端经验] 高密度列表禁用侧边抽屉") ||
		!strings.Contains(out, "- [系统环境经验] 上线严禁覆盖远端 .env") {
		t.Fatalf("expected pinned rules in L0 block, got: %q", out)
	}
}

func TestExtractLatestThoughtQuery_TranscriptParsing(t *testing.T) {
	txPath := filepath.Join(t.TempDir(), "transcript.jsonl")
	lines := []string{
		`{"step_index":1,"source":"USER_EXPLICIT","type":"USER_INPUT","content":"<USER_REQUEST>\n旧轮次问题\n</USER_REQUEST>"}`,
		`{"step_index":2,"source":"MODEL","type":"PLANNER_RESPONSE","thinking":"old_turn_thinking_should_not_appear"}`,
		`{"step_index":3,"source":"USER_EXPLICIT","type":"USER_INPUT","content":"<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>"}`,
		`{"step_index":4,"source":"SYSTEM_SDK","type":"SYSTEM_MESSAGE","content":"SECRET_SYSTEM_INJECTION_NEVER_REFEED"}`,
		`{"step_index":5,"source":"MODEL","type":"PLANNER_RESPONSE","thinking":"先检查 render-recall-analytics.js 的按钮布局，准备修改 CSS 样式","tool_calls":[{"name":"edit_file","args":{"Path":"d:\\repo\\evolvmem\\web_static\\v2\\js\\render-recall-analytics.js","Replacement":"exportBtn"}}]}`,
		`{"step_index":6,"source":"MODEL","type":"GENERIC","content":"OK"}`,
		`{"step_index":7,"source":"SYSTEM_SDK","type":"SYSTEM_MESSAGE","content":"MORE_SYSTEM_NOISE"}`,
	}
	if err := os.WriteFile(txPath, []byte(strings.Join(lines, "\n")+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	q1, sha1, ok := extractLatestThoughtQuery(txPath, "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>")
	if !ok || q1 == "" || sha1 == "" {
		t.Fatalf("expected valid thought query, got ok=%v q=%q sha=%q", ok, q1, sha1)
	}
	if !strings.Contains(q1, "render-recall-analytics.js") || !strings.Contains(q1, "CSS 样式") {
		t.Fatalf("expected thinking and tool path in query, got %q", q1)
	}
	if strings.Contains(q1, "SECRET_SYSTEM_INJECTION") || strings.Contains(q1, "MORE_SYSTEM_NOISE") || strings.Contains(q1, "old_turn_thinking") {
		t.Fatalf("query leaked system message or prior turn: %q", q1)
	}

	// Append a new PLANNER_RESPONSE -> produces a distinct query and stepSHA
	more := strings.Join(append(lines,
		`{"step_index":8,"source":"MODEL","type":"PLANNER_RESPONSE","thinking":"现在修改数据库查询和迁移脚本","tool_calls":[{"name":"read_file","args":{"Path":"migrations/025_add_idx.sql"}}]}`,
	), "\n") + "\n"
	if err := os.WriteFile(txPath, []byte(more), 0o644); err != nil {
		t.Fatal(err)
	}
	q2, sha2, ok2 := extractLatestThoughtQuery(txPath, "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>")
	if !ok2 || sha2 == sha1 || !strings.Contains(q2, "025_add_idx.sql") {
		t.Fatalf("expected new stepSHA and new query, got ok=%v sha2=%q q2=%q", ok2, sha2, q2)
	}
}

func TestAntigravityPreInvocation_RecallsOnEveryNewThoughtAndRespectsLimits(t *testing.T) {
	clientHome := t.TempDir()
	wsDir := t.TempDir()
	txPath := filepath.Join(t.TempDir(), "transcript.jsonl")

	var surfaces []string
	var queries []string
	var categoriesSeen []string
	var confirmed []string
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
		case "context_project_recall":
			res = map[string]any{"authenticated_user": "user-1", "block": ""}
		case "experience_recall":
			surf, _ := rpc.Params.Arguments["surface"].(string)
			q, _ := rpc.Params.Arguments["query"].(string)
			cat, _ := rpc.Params.Arguments["category"].(string)
			surfaces = append(surfaces, surf)
			queries = append(queries, q)
			categoriesSeen = append(categoriesSeen, cat)
			res = map[string]any{
				"authenticated_user": "user-1",
				"results": []any{
					map[string]any{
						"id":                  "exp-thought-" + surf,
						"delivery_id":         "del-thought-1",
						"category":            "前端经验",
						"reusable_experience": "修改样式前先核对视觉令牌和表格对齐规则",
					},
				},
			}
		case "experience_delivery_confirm":
			confirmed = append(confirmed, rpc.Params.Arguments["surface"].(string))
			res = map[string]any{"authenticated_user": "user-1", "ok": true}
		default:
			res = map[string]any{"authenticated_user": "user-1"}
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
	// Default policy (no recall_tuning override): CooldownSeconds=0, MaxPerSession=0 (unlimited)
	if err := config.SaveServerPolicy(clientHome, &config.ServerPolicy{
		Version:    1,
		Collectors: []string{"antigravity"},
		Features:   map[string]any{"experience_recall_enabled": true},
	}); err != nil {
		t.Fatal(err)
	}

	userMsg := `{"step_index":1,"source":"USER_EXPLICIT","type":"USER_INPUT","content":"<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>"}`
	if err := os.WriteFile(txPath, []byte(userMsg+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	// 1. Invocation 0 -> prompt-submit
	pre0 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-thought",
		WorkspacePaths: []string{wsDir},
		TranscriptPath: txPath,
		InvocationNum:  0,
		LastUserInput:  "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>",
	})
	assertAgyUserMarkdown(t, pre0, "本轮召回 1 条相关线索")

	// 2. Model step 1 thinks about CSS layout -> Invocation 1 triggers context-trigger (cross-category: empty category)
	step1 := userMsg + "\n" + `{"step_index":2,"source":"MODEL","type":"PLANNER_RESPONSE","thinking":"调整前端页面按钮布局和 CSS 网格","tool_calls":[{"name":"edit_file","args":{"Path":"web_static/v2/styles/tokens.css"}}]}` + "\n"
	if err := os.WriteFile(txPath, []byte(step1), 0o644); err != nil {
		t.Fatal(err)
	}
	pre1 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-thought",
		WorkspacePaths: []string{wsDir},
		TranscriptPath: txPath,
		InvocationNum:  1,
		LastUserInput:  "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>",
	})
	assertAgyUserMarkdown(t, pre1, "思考触发召回 1 条线索")

	// 3. Duplicate PreInvocation on same step does NOT re-call
	pre1Dup := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-thought",
		WorkspacePaths: []string{wsDir},
		TranscriptPath: txPath,
		InvocationNum:  1,
		LastUserInput:  "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>",
	})
	if len(pre1Dup) != 0 {
		t.Fatalf("expected duplicate step not to re-inject, got %#v", pre1Dup)
	}

	// 4. Model step 2 thinks about systemd deployment -> Invocation 2 triggers context-trigger again immediately (cooldown=0, max=0)
	step2 := step1 + `{"step_index":3,"source":"MODEL","type":"PLANNER_RESPONSE","thinking":"重启服务端 systemd 守护进程并核对日志","tool_calls":[{"name":"run_command","args":{"CommandLine":"systemctl --user restart evolvmem-web"}}]}` + "\n"
	if err := os.WriteFile(txPath, []byte(step2), 0o644); err != nil {
		t.Fatal(err)
	}
	pre2 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-thought",
		WorkspacePaths: []string{wsDir},
		TranscriptPath: txPath,
		InvocationNum:  2,
		LastUserInput:  "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>",
	})
	assertAgyUserMarkdown(t, pre2, "思考触发召回 1 条线索")

	if len(surfaces) != 3 || surfaces[0] != "" || surfaces[1] != "context-trigger" || surfaces[2] != "context-trigger" {
		t.Fatalf("expected [prompt-submit(''), context-trigger, context-trigger], got surfaces=%v queries=%v", surfaces, queries)
	}
	if categoriesSeen[1] != "" || categoriesSeen[2] != "" {
		t.Fatalf("expected cross-category query without hardcoded category, got %v", categoriesSeen)
	}
	if len(confirmed) != 3 || confirmed[0] != "prompt-submit" || confirmed[1] != "context-trigger" || confirmed[2] != "context-trigger" {
		t.Fatalf("expected delivery confirms for all 3 recalls, got %v", confirmed)
	}

	// 5. Enforce max_per_session cap when configured (>0)
	if err := config.SaveServerPolicy(clientHome, &config.ServerPolicy{
		Version:    1,
		Collectors: []string{"antigravity"},
		Features: map[string]any{
			"experience_recall_enabled": true,
			"recall_tuning": map[string]any{
				"context_trigger_enabled":  true,
				"context_cooldown_seconds": 0,
				"context_max_per_session":  2,
				"context_categories":       []any{"前端经验", "系统环境经验"},
			},
		},
	}); err != nil {
		t.Fatal(err)
	}
	step3 := step2 + `{"step_index":4,"source":"MODEL","type":"PLANNER_RESPONSE","thinking":"继续第三步测试","tool_calls":[]}` + "\n"
	if err := os.WriteFile(txPath, []byte(step3), 0o644); err != nil {
		t.Fatal(err)
	}
	pre3 := RunAntigravity("pre-invocation", clientHome, &AntigravityEvent{
		ConversationID: "cid-thought",
		WorkspacePaths: []string{wsDir},
		TranscriptPath: txPath,
		InvocationNum:  3,
		LastUserInput:  "<USER_REQUEST>\n加一个导出按钮\n</USER_REQUEST>",
	})
	if len(pre3) != 0 || len(surfaces) != 3 {
		t.Fatalf("expected max_per_session=2 to cap 3rd context-trigger, got pre3=%#v surfaces=%v", pre3, surfaces)
	}
	_ = time.Now()
}
