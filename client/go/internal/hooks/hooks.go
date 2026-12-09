package hooks

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"evolvmem/agent/internal/collector"
	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

const HookDeadline = 10500 * time.Millisecond

type Event struct {
	SessionID      string         `json:"session_id"`
	TranscriptPath string         `json:"transcript_path"`
	Cwd            string         `json:"cwd"`
	Source         string         `json:"source"`
	Prompt         string         `json:"prompt"`
	ToolName       string         `json:"tool_name"`
	ToolUseID      string         `json:"tool_use_id"`
	HookEventName  string         `json:"hook_event_name"`
	ToolResponse   map[string]any `json:"tool_response"`
	Error          string         `json:"error"`
}

func randomHex16() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

func ParseEvent(r io.Reader) (*Event, error) {
	raw, err := io.ReadAll(io.LimitReader(r, 2*1024*1024))
	if err != nil {
		return nil, err
	}
	if len(strings.TrimSpace(string(raw))) == 0 {
		return &Event{}, nil
	}
	var ev Event
	if err := json.Unmarshal(raw, &ev); err != nil {
		return nil, err
	}
	return &ev, nil
}

// Run executes a Codex lifecycle hook (`session-start`, `prompt-submit`, `snapshot`, `post-tool-use`).
func Run(action, clientHome string, ev *Event) map[string]any {
	if ev == nil {
		ev = &Event{}
	}
	lockDir := filepath.Join(clientHome, "locks")
	unlockHook, err := platform.AcquireFileLock(lockDir, "hooks-active")
	if err == nil {
		defer unlockHook()
	}

	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		return map[string]any{}
	}
	pol := config.LoadServerPolicy(clientHome)
	tok, err := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
	if err != nil {
		if cfg.StrictInjection && (action == "session-start" || action == "prompt-submit") {
			return map[string]any{"decision": "block", "reason": "EvolvMem token is unavailable."}
		}
		return map[string]any{}
	}

	ctx, cancel := context.WithTimeout(context.Background(), HookDeadline)
	defer cancel()

	proj := cfg.ResolveProject(ev.Cwd)
	if config.IsSessionExcluded(cfg, pol, ev.SessionID, ev.Cwd, proj) && action != "post-tool-use" {
		if action == "session-start" || action == "prompt-submit" {
			return map[string]any{}
		}
		return map[string]any{}
	}

	client := mcp.NewClient(cfg, pol, tok, 3*time.Second)

	switch action {
	case "session-start":
		return handleSessionStart(ctx, clientHome, cfg, pol, client, ev, proj)
	case "prompt-submit":
		return handlePromptSubmit(ctx, clientHome, cfg, pol, client, ev, proj)
	case "snapshot":
		return handleSnapshot(ctx, clientHome, cfg, pol, client, ev, proj)
	case "post-tool-use":
		return handlePostToolUse(ctx, clientHome, cfg, pol, client, ev, proj)
	default:
		return map[string]any{}
	}
}

func startQuery(source string) string {
	switch source {
	case "resume":
		return "Resume the current Codex work with relevant memory and task continuity."
	case "clear":
		return "Start a cleared Codex conversation with relevant workspace memory."
	case "compact":
		return "Continue the current work after context compaction."
	default:
		return "Start work in this Codex workspace with relevant memory."
	}
}

func injectArgs(cfg *config.Config, ev *Event, proj, query string, maxChars int) map[string]any {
	return map[string]any{
		"device_id":           cfg.DeviceID,
		"workspace_path":      config.NormalizePath(ev.Cwd),
		"workspace_key":       config.WorkspaceFingerprint(cfg.DeviceID, ev.Cwd),
		"project":             proj,
		"query":               query,
		"max_chars":           maxChars,
		"strict_injection":    cfg.StrictInjection,
		"client":              "codex",
		"external_session_id": ev.SessionID,
	}
}

func anyInt(v any) int {
	switch x := v.(type) {
	case int:
		return x
	case int64:
		return int(x)
	case float64:
		return int(x)
	default:
		return 0
	}
}

func catalogTotal(resp map[string]any) int {
	if resp == nil {
		return 0
	}
	cat, ok := resp["experience_catalog"].(map[string]any)
	if !ok {
		return 0
	}
	return anyInt(cat["total"])
}

func formatL0NavigationBlock(resp map[string]any) string {
	lines := []string{"[EvolvMem L0 导航]"}
	if resp != nil {
		if block, _ := resp["block"].(string); strings.TrimSpace(block) != "" {
			lines = append(lines, strings.TrimSpace(block))
		}
		if cat, ok := resp["experience_catalog"].(map[string]any); ok {
			total := anyInt(cat["total"])
			if total > 0 {
				byCat, _ := cat["by_category"].(map[string]any)
				order := []string{"前端经验", "业务经验", "系统环境经验", "数据经验"}
				seen := map[string]bool{}
				var catParts []string
				for _, k := range order {
					if v, exists := byCat[k]; exists && anyInt(v) > 0 {
						catParts = append(catParts, fmt.Sprintf("%s %d", k, anyInt(v)))
						seen[k] = true
					}
				}
				var extras []string
				for k, v := range byCat {
					if !seen[k] && anyInt(v) > 0 {
						extras = append(extras, k)
					}
				}
				sort.Strings(extras)
				for _, k := range extras {
					catParts = append(catParts, fmt.Sprintf("%s %d", k, anyInt(byCat[k])))
				}
				if len(catParts) > 0 {
					lines = append(lines, fmt.Sprintf("经验目录：共 %d 条（%s）", total, strings.Join(catParts, "｜")))
				} else {
					lines = append(lines, fmt.Sprintf("经验目录：共 %d 条", total))
				}
			}
			if pinnedRaw, ok := cat["pinned_rules"].([]any); ok && len(pinnedRaw) > 0 {
				var pinnedLines []string
				for _, item := range pinnedRaw {
					m, ok := item.(map[string]any)
					if !ok {
						continue
					}
					rule, _ := m["rule"].(string)
					rule = strings.TrimSpace(rule)
					if rule == "" {
						continue
					}
					rcat, _ := m["category"].(string)
					rcat = strings.TrimSpace(rcat)
					if rcat != "" {
						pinnedLines = append(pinnedLines, fmt.Sprintf("- [%s] %s", rcat, rule))
					} else {
						pinnedLines = append(pinnedLines, "- "+rule)
					}
				}
				if len(pinnedLines) > 0 {
					lines = append(lines, "常驻铁律（置顶）：\n"+strings.Join(pinnedLines, "\n"))
				}
			}
		}
	}
	lines = append(lines, "按需调用：遇具体界面布局、排错、脚本环境或业务口径先调 experience_recall(query=场景痛点) 或 manual_experience_search(category=...)；看到 L1 线索调 experience_get(ids, session_id) 展开详情；续接任务调 continuity_resume；闲聊/确认无需调用。")
	return strings.Join(lines, "\n")
}

func formatExperienceBlock(expResp map[string]any) string {
	if expResp == nil {
		return ""
	}
	rawResults, ok := expResp["results"].([]any)
	if !ok || len(rawResults) == 0 {
		return ""
	}
	var lines []string
	for _, raw := range rawResults {
		item, ok := raw.(map[string]any)
		if !ok {
			continue
		}
		id, _ := item["id"].(string)
		if strings.TrimSpace(id) == "" {
			id, _ = item["item_id"].(string)
		}
		id = strings.TrimSpace(id)
		deliv, _ := item["delivery_id"].(string)
		deliv = strings.TrimSpace(deliv)
		cat, _ := item["category"].(string)
		cat = strings.TrimSpace(cat)

		summary := ""
		for _, field := range []string{"reusable_experience", "problem", "title"} {
			if s, _ := item[field].(string); strings.TrimSpace(s) != "" {
				summary = strings.Join(strings.Fields(s), " ")
				break
			}
		}
		runes := []rune(summary)
		if len(runes) > 64 {
			summary = string(runes[:63]) + "…"
		}
		if id == "" && summary == "" {
			continue
		}
		tag := id
		if deliv != "" {
			if tag != "" {
				tag += " | deliv:" + deliv
			} else {
				tag = "deliv:" + deliv
			}
		}
		prefix := "- "
		if tag != "" {
			prefix = "- [" + tag + "] "
		}
		if cat != "" && summary != "" {
			lines = append(lines, prefix+cat+"："+summary)
		} else if summary != "" {
			lines = append(lines, prefix+summary)
		} else {
			lines = append(lines, strings.TrimSpace(prefix))
		}
	}
	if len(lines) == 0 {
		return ""
	}
	return "[EvolvMem L1 线索｜相关时调 experience_get(ids, session_id) 获取完整做法，采纳或跳过后调 experience_feedback_report 回报]\n" + strings.Join(lines, "\n")
}

func confirmDeliveryAsync(ctx context.Context, client *mcp.Client, sessionID, surface string, expResp map[string]any) {
	if expResp == nil {
		return
	}
	rawResults, ok := expResp["results"].([]any)
	if !ok || len(rawResults) == 0 {
		return
	}
	var ids []string
	for _, r := range rawResults {
		if m, ok := r.(map[string]any); ok {
			if did, ok := m["delivery_id"].(string); ok && strings.TrimSpace(did) != "" {
				ids = append(ids, strings.TrimSpace(did))
			}
		}
	}
	if len(ids) == 0 {
		return
	}
	_, _ = client.CallTool(ctx, "experience_delivery_confirm", map[string]any{
		"session_id":   sessionID,
		"surface":      surface,
		"delivery_ids": ids,
		"emitted_at":   time.Now().UTC().Format(time.RFC3339Nano),
	}, "", 0)
}

func handleSessionStart(ctx context.Context, clientHome string, cfg *config.Config, _pol *config.ServerPolicy, client *mcp.Client, ev *Event, proj string) map[string]any {
	query := startQuery(ev.Source)
	args := injectArgs(cfg, ev, proj, query, 600)
	args["disclosure"] = "l0"
	resp, err := client.CallTool(ctx, "context_session_start", args, "", 0)
	if err != nil {
		if cfg.StrictInjection {
			return map[string]any{"decision": "block", "reason": "EvolvMem memory injection unavailable."}
		}
		return map[string]any{"systemMessage": "EvolvMem memory bootstrap is temporarily unavailable."}
	}

	var parts []string
	meta, _ := json.Marshal(map[string]any{
		"device_id":      cfg.DeviceID,
		"workspace_path": config.NormalizePath(ev.Cwd),
		"project":        proj,
		"session_id":     ev.SessionID,
	})
	parts = append(parts, "[EvolvMem connection metadata]\n"+string(meta)+"\nUse these exact values for later continuity MCP calls in this session; do not replace device_id with a hostname.")
	if l0 := formatL0NavigationBlock(resp); l0 != "" {
		parts = append(parts, l0)
	}

	if ev.SessionID != "" {
		_ = config.WriteJSONAtomic(filepath.Join(clientHome, "receipts", ev.SessionID+".json"), map[string]any{
			"version":       1,
			"session_id":    ev.SessionID,
			"start_id":      randomHex16(),
			"status":        "success",
			"project":       proj,
			"retrieved_utc": time.Now().UTC().Format(time.RFC3339Nano),
		})
	}
	return map[string]any{
		"hookSpecificOutput": map[string]any{
			"hookEventName":     "SessionStart",
			"additionalContext": strings.Join(parts, "\n\n"),
		},
	}
}

func handlePromptSubmit(ctx context.Context, _clientHome string, _cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *Event, proj string) map[string]any {
	prompt := strings.TrimSpace(ev.Prompt)
	if prompt == "" {
		return map[string]any{}
	}
	var parts []string
	if prResp, err := client.CallTool(ctx, "context_project_recall", map[string]any{"query": prompt, "max_chars": 600}, "", 0); err == nil {
		if b, _ := prResp["block"].(string); strings.TrimSpace(b) != "" {
			parts = append(parts, b)
		}
	}
	if config.FeatureBool(pol, "experience_recall_enabled", true) {
		if expResp, err := client.CallTool(ctx, "experience_recall", map[string]any{
			"query": prompt, "project": proj, "mode": "hook", "session_id": ev.SessionID,
		}, "", 0); err == nil {
			if blk := formatExperienceBlock(expResp); blk != "" {
				parts = append(parts, blk)
				confirmDeliveryAsync(ctx, client, ev.SessionID, "prompt-submit", expResp)
			}
		}
	}
	if len(parts) == 0 {
		return map[string]any{}
	}
	return map[string]any{
		"hookSpecificOutput": map[string]any{
			"hookEventName":     "UserPromptSubmit",
			"additionalContext": strings.Join(parts, "\n\n"),
		},
	}
}

func handleSnapshot(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *Event, proj string) map[string]any {
	if ev.TranscriptPath == "" || ev.SessionID == "" {
		return map[string]any{}
	}
	if _, err := os.Stat(ev.TranscriptPath); err != nil {
		return map[string]any{}
	}
	// Quick non-blocking single-session sync (bounded to short hook window).
	snapCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	_ = collector.SyncAll(snapCtx, clientHome, cfg, pol, client, false)
	return map[string]any{}
}

func handlePostToolUse(ctx context.Context, _clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *Event, proj string) map[string]any {
	if !config.FeatureBool(pol, "experience_recall_enabled", true) {
		return map[string]any{}
	}
	rawErr := ev.Error
	if rawErr == "" && ev.ToolResponse != nil {
		for _, k := range []string{"stderr", "output", "error", "message"} {
			if s, ok := ev.ToolResponse[k].(string); ok && s != "" {
				rawErr += s + "\n"
			}
		}
	}
	sig := ErrorSignature(rawErr)
	if sig == "" {
		return map[string]any{}
	}
	callID := ev.ToolUseID
	if callID == "" {
		callID = fmt.Sprintf("ptu-%d", time.Now().UnixNano())
	}
	args := map[string]any{
		"query":      sig,
		"event_key":  EventKey("codex", callID),
		"mode":       "hook",
		"surface":    "instant-trigger",
		"session_id": ev.SessionID,
		"project":    proj,
		"timeout_ms": 850,
		"constraints": map[string]any{
			"os":     "windows",
			"tool":   strings.ToLower(ev.ToolName),
			"client": "codex",
		},
	}
	if proj == "" && strings.TrimSpace(ev.Cwd) != "" {
		args["workspace_key"] = config.WorkspaceFingerprint(cfg.DeviceID, ev.Cwd)
	}
	resp, err := client.CallTool(ctx, "experience_recall", args, "", 850)
	if err != nil {
		return map[string]any{}
	}
	blk := formatExperienceBlock(resp)
	if blk == "" {
		return map[string]any{}
	}
	confirmDeliveryAsync(ctx, client, ev.SessionID, "instant-trigger", resp)
	eventName := ev.HookEventName
	if eventName == "" {
		eventName = "PostToolUse"
	}
	return map[string]any{
		"hookSpecificOutput": map[string]any{
			"hookEventName":     eventName,
			"additionalContext": blk,
		},
	}
}
