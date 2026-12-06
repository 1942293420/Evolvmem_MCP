package hooks

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"

	"evolvmem/agent/internal/collector"
	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
)

var (
	agyUserRequestRe  = regexp.MustCompile(`(?s)<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>`)
	agyTrailingMetaRe = regexp.MustCompile(`(?s)\s*<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*$`)
	agyEscapeMarkdown = strings.NewReplacer(`\`, `\\`, "*", `\*`, "_", `\_`, "[", `\[`, "]", `\]`, "`", "\\`", "<", "&lt;", ">", "&gt;", "&", "&amp;")
)

type AntigravityToolCall struct {
	ID   string         `json:"id"`
	Name string         `json:"name"`
	Args map[string]any `json:"args"`
}

type AntigravityEvent struct {
	ConversationID        string              `json:"conversationId"`
	WorkspacePaths        []string            `json:"workspacePaths"`
	TranscriptPath        string              `json:"transcriptPath"`
	ArtifactDirectoryPath string              `json:"artifactDirectoryPath"`
	ModelName             string              `json:"modelName"`
	LastUserInput         string              `json:"lastUserInput"`
	HookEventName         string              `json:"hookEventName"`
	Cwd                   string              `json:"cwd"`
	InvocationNum         int                 `json:"invocationNum"`
	InitialNumSteps       int                 `json:"initialNumSteps"`
	ToolCall              AntigravityToolCall `json:"toolCall"`
	StepIdx               int                 `json:"stepIdx"`
	Error                 string              `json:"error"`
	ExecutionNum          int                 `json:"executionNum"`
	TerminationReason     string              `json:"terminationReason"`
	FullyIdle             bool                `json:"fullyIdle"`
	ContinuationActive    bool                `json:"continuationActive"`
}

func ParseAntigravityEvent(r io.Reader) (*AntigravityEvent, error) {
	raw, err := io.ReadAll(io.LimitReader(r, 2*1024*1024))
	if err != nil {
		return nil, err
	}
	if len(strings.TrimSpace(string(raw))) == 0 {
		return &AntigravityEvent{}, nil
	}
	var ev AntigravityEvent
	if err := json.Unmarshal(raw, &ev); err != nil {
		return nil, err
	}
	return &ev, nil
}

// CleanAntigravityPrompt extracts user request text without Antigravity metadata tags.
func CleanAntigravityPrompt(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if m := agyUserRequestRe.FindStringSubmatch(s); len(m) == 2 {
		return strings.TrimSpace(m[1])
	}
	return strings.TrimSpace(agyTrailingMetaRe.ReplaceAllString(s, ""))
}

func resolveAntigravityEventCwd(ev *AntigravityEvent) (string, []string) {
	var paths []string
	seen := map[string]bool{}
	add := func(raw string) {
		p := collector.FileURIToPath(raw)
		if p == "" {
			return
		}
		low := strings.ToLower(p)
		if !seen[low] {
			seen[low] = true
			paths = append(paths, p)
		}
	}
	if ev != nil {
		add(ev.Cwd)
		for _, ws := range ev.WorkspacePaths {
			add(ws)
		}
	}
	cwd := ""
	if len(paths) > 0 {
		cwd = paths[0]
	}
	return cwd, paths
}

func updateAgyMetaFromEvent(meta *collector.AgyMeta, ev *AntigravityEvent, cwd string, wsPaths []string) bool {
	changed := false
	if meta == nil {
		return false
	}
	if cwd != "" && meta.Cwd != cwd {
		meta.Cwd = cwd
		changed = true
	}
	if len(wsPaths) > 0 && strings.Join(meta.WorkspacePaths, "|") != strings.Join(wsPaths, "|") {
		meta.WorkspacePaths = wsPaths
		changed = true
	}
	if ev != nil {
		if tp := strings.TrimSpace(ev.TranscriptPath); tp != "" && meta.TranscriptPath != tp {
			meta.TranscriptPath = tp
			changed = true
		}
		if mn := strings.TrimSpace(ev.ModelName); mn != "" && meta.ModelName != mn {
			meta.ModelName = mn
			changed = true
		}
	}
	return changed
}

func agyInjectMessage(msg string) map[string]any {
	return agyInjectMessageWithUserMarkdown(msg, "")
}

func agyInjectMessageWithUserMarkdown(modelMsg, userMarkdown string) map[string]any {
	m := strings.TrimSpace(modelMsg)
	u := strings.TrimSpace(userMarkdown)
	combined := m
	if u != "" && m != "" {
		combined = u + "\n\n" + m
	} else if u != "" {
		combined = u
	}
	// Never attach a non-empty systemMessage.metadata map: Antigravity 2.38.0's
	// ScrubInternalFields panics ("cannot convert string to message") on map<string,string>.
	return map[string]any{"injectSteps": []any{map[string]any{"systemMessage": map[string]any{"systemMessage": combined}}}}
}

func formatAgyRecallUserMarkdown(surface, proj string, expResp map[string]any, hasProjectCtx, hasPitfall bool) string {
	results, _ := expResp["results"].([]any)
	var titles []string
	for _, raw := range results {
		item, _ := raw.(map[string]any)
		for _, field := range []string{"problem", "title", "item_id"} {
			title, _ := item[field].(string)
			runes := []rune(strings.Join(strings.Fields(title), " "))
			if len(runes) == 0 {
				continue
			}
			if len(runes) > 48 {
				runes = append(runes[:47], '…')
			}
			titles = append(titles, fmt.Sprintf("%d.「%s」", len(titles)+1, agyEscapeMarkdown.Replace(string(runes))))
			break
		}
		if len(titles) == 3 {
			break
		}
	}
	summary := ""
	if len(titles) > 0 {
		summary = "：" + strings.Join(titles, " · ")
	}
	if surface == "session-start" {
		start := "✦ **EvolvMem 已接入当前会话**"
		if proj = strings.TrimSpace(proj); proj != "" {
			start += " · 项目 `" + proj + "`"
		}
		if len(results) > 0 {
			return fmt.Sprintf("%s · 启动召回 **%d** 条经验%s", start, len(results), summary)
		}
		return start + " · 会话记忆与续接上下文已就绪"
	}
	if len(results) > 0 {
		if hasPitfall {
			summary += " · ⚠ 含报错避坑提醒"
		}
		return fmt.Sprintf("✦ **EvolvMem 本轮召回 %d 条相关经验**%s", len(results), summary)
	}
	if hasPitfall {
		return "✦ **EvolvMem 报错即时避坑提醒已注入**"
	}
	if hasProjectCtx {
		return "✦ **EvolvMem 已检索并补充项目上下文记忆**"
	}
	return ""
}

func agyBlockMessage(reason string) map[string]any {
	return map[string]any{
		"injectSteps": []any{
			map[string]any{
				"errorMessage": map[string]any{
					"userMessage": reason,
				},
			},
		},
		"terminationBehavior": "terminate",
	}
}

// RunAntigravity executes an Antigravity lifecycle hook (`session-start`, `pre-invocation`, `post-tool-use`, `stop`).
func RunAntigravity(action, clientHome string, ev *AntigravityEvent) map[string]any {
	if ev == nil {
		ev = &AntigravityEvent{}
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
		if cfg.StrictInjection && (action == "session-start" || action == "pre-invocation") {
			return agyBlockMessage("EvolvMem token is unavailable.")
		}
		return map[string]any{}
	}

	ctx, cancel := context.WithTimeout(context.Background(), HookDeadline)
	defer cancel()

	cwd, wsPaths := resolveAntigravityEventCwd(ev)
	proj := cfg.ResolveProject(cwd)
	if config.IsSessionExcluded(cfg, pol, ev.ConversationID, cwd, proj) && action != "post-tool-use" {
		return map[string]any{}
	}

	client := mcp.NewClient(cfg, pol, tok, 3*time.Second)
	client.AgentName = "antigravity"
	client.ModelName = strings.TrimSpace(ev.ModelName)

	switch action {
	case "session-start":
		return handleAgySessionStart(ctx, clientHome, cfg, pol, client, ev, cwd, wsPaths, proj)
	case "pre-invocation":
		return handleAgyPreInvocation(ctx, clientHome, cfg, pol, client, ev, cwd, wsPaths, proj)
	case "post-tool-use":
		return handleAgyPostToolUse(ctx, clientHome, cfg, pol, client, ev, cwd, proj)
	case "stop":
		return handleAgyStop(ctx, clientHome, cfg, pol, client, ev, cwd, wsPaths)
	default:
		return map[string]any{}
	}
}

func handleAgySessionStart(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *AntigravityEvent, cwd string, wsPaths []string, proj string) map[string]any {
	var meta *collector.AgyMeta
	metaDirty := false
	if ev.ConversationID != "" {
		meta = collector.LoadAgyMeta(clientHome, ev.ConversationID)
		metaDirty = updateAgyMetaFromEvent(meta, ev, cwd, wsPaths)
	}

	userPrompt := CleanAntigravityPrompt(ev.LastUserInput)
	query := "Start work in this Antigravity workspace with relevant memory."
	if userPrompt != "" {
		query = userPrompt
	}
	normCwd := config.NormalizePath(cwd)
	args := map[string]any{
		"device_id":           cfg.DeviceID,
		"workspace_path":      normCwd,
		"workspace_key":       config.WorkspaceFingerprint(cfg.DeviceID, cwd),
		"project":             proj,
		"query":               query,
		"max_chars":           6000,
		"strict_injection":    cfg.StrictInjection,
		"client":              "antigravity",
		"external_session_id": ev.ConversationID,
	}
	resp, err := client.CallTool(ctx, "context_session_start", args, "", 0)
	if err != nil {
		if metaDirty && meta != nil {
			_ = collector.SaveAgyMeta(clientHome, meta)
		}
		if cfg.StrictInjection {
			return agyBlockMessage("EvolvMem memory injection unavailable.")
		}
		return agyInjectMessage("EvolvMem memory bootstrap is temporarily unavailable.")
	}

	var parts []string
	metaJSON, _ := json.Marshal(map[string]any{
		"device_id":      cfg.DeviceID,
		"workspace_path": normCwd,
		"project":        proj,
		"session_id":     ev.ConversationID,
	})
	parts = append(parts, "[EvolvMem connection metadata]\n"+string(metaJSON)+"\nUse these exact values for later continuity MCP calls in this session; do not replace device_id with a hostname.")
	if block, _ := resp["block"].(string); block != "" {
		parts = append(parts, block)
	}

	var injected map[string]any
	if config.FeatureBool(pol, "experience_recall_enabled", true) {
		expResp, expErr := client.CallTool(ctx, "experience_recall", map[string]any{
			"query": query, "project": proj, "mode": "hook", "surface": "session-start", "session_id": ev.ConversationID,
		}, "", 0)
		if expErr == nil {
			if blk := formatExperienceBlock(expResp); blk != "" {
				injected = expResp
				parts = append(parts, blk)
				confirmDeliveryAsync(ctx, client, ev.ConversationID, "session-start", expResp)
			}
		}
	}

	if userPrompt != "" && meta != nil {
		sum := sha256.Sum256([]byte(userPrompt))
		promptSHA := hex.EncodeToString(sum[:])
		if meta.LastPromptSHA != promptSHA {
			meta.LastPromptSHA = promptSHA
			metaDirty = true
		}
	}
	if metaDirty && meta != nil {
		_ = collector.SaveAgyMeta(clientHome, meta)
	}

	if ev.ConversationID != "" {
		_ = config.WriteJSONAtomic(filepath.Join(clientHome, "receipts", ev.ConversationID+".json"), map[string]any{
			"version":       1,
			"session_id":    ev.ConversationID,
			"start_id":      randomHex16(),
			"status":        "success",
			"project":       proj,
			"client":        "antigravity",
			"retrieved_utc": time.Now().UTC().Format(time.RFC3339Nano),
		})
	}
	userMd := formatAgyRecallUserMarkdown("session-start", proj, injected, false, false)
	return agyInjectMessageWithUserMarkdown(strings.Join(parts, "\n\n"), userMd)
}

func handleAgyPreInvocation(ctx context.Context, clientHome string, _cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *AntigravityEvent, cwd string, wsPaths []string, proj string) map[string]any {
	meta := collector.LoadAgyMeta(clientHome, ev.ConversationID)
	dirty := updateAgyMetaFromEvent(meta, ev, cwd, wsPaths)

	var parts []string
	var injected map[string]any
	hasProjectCtx := false
	hasPitfall := strings.TrimSpace(meta.PendingPitfallContext) != ""
	if hasPitfall {
		// Older hooks queued the formatted block and had already confirmed it.
		pitfallBlock := strings.TrimSpace(meta.PendingPitfallContext)
		var pending map[string]any
		if json.Unmarshal([]byte(pitfallBlock), &pending) == nil {
			if block := formatExperienceBlock(pending); block != "" {
				pitfallBlock = block
				confirmDeliveryAsync(ctx, client, ev.ConversationID, "instant-trigger", pending)
			}
		}
		parts = append(parts, pitfallBlock)
		meta.PendingPitfallContext = ""
		dirty = true
	}

	prompt := CleanAntigravityPrompt(ev.LastUserInput)
	if prompt != "" {
		sum := sha256.Sum256([]byte(prompt))
		promptSHA := hex.EncodeToString(sum[:])
		if promptSHA != meta.LastPromptSHA {
			meta.LastPromptSHA = promptSHA
			dirty = true
			if prResp, err := client.CallTool(ctx, "context_project_recall", map[string]any{"query": prompt, "max_chars": 4000}, "", 0); err == nil {
				if b, _ := prResp["block"].(string); strings.TrimSpace(b) != "" {
					parts = append(parts, b)
					hasProjectCtx = true
				}
			}
			if config.FeatureBool(pol, "experience_recall_enabled", true) {
				if expResp, err := client.CallTool(ctx, "experience_recall", map[string]any{
					"query": prompt, "project": proj, "mode": "hook", "session_id": ev.ConversationID,
				}, "", 0); err == nil {
					if blk := formatExperienceBlock(expResp); blk != "" {
						injected = expResp
						parts = append(parts, blk)
						confirmDeliveryAsync(ctx, client, ev.ConversationID, "prompt-submit", expResp)
					}
				}
			}
		}
	}

	if dirty && ev.ConversationID != "" {
		_ = collector.SaveAgyMeta(clientHome, meta)
	}
	if len(parts) == 0 {
		return map[string]any{}
	}
	userMd := formatAgyRecallUserMarkdown("pre-invocation", proj, injected, hasProjectCtx, hasPitfall)
	return agyInjectMessageWithUserMarkdown(strings.Join(parts, "\n\n"), userMd)
}

func handleAgyPostToolUse(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *AntigravityEvent, cwd string, proj string) map[string]any {
	if !config.FeatureBool(pol, "experience_recall_enabled", true) {
		return map[string]any{}
	}
	rawErr := strings.TrimSpace(ev.Error)
	if rawErr == "" {
		return map[string]any{}
	}
	sig := ErrorSignature(rawErr)
	if sig == "" {
		return map[string]any{}
	}
	callID := strings.TrimSpace(ev.ToolCall.ID)
	if callID == "" {
		callID = fmt.Sprintf("agy-ptu-%d", time.Now().UnixNano())
	}
	args := map[string]any{
		"query":      sig,
		"event_key":  EventKey("antigravity", callID),
		"mode":       "hook",
		"surface":    "instant-trigger",
		"session_id": ev.ConversationID,
		"project":    proj,
		"timeout_ms": 850,
		"constraints": map[string]any{
			"os":     runtime.GOOS,
			"tool":   strings.ToLower(strings.TrimSpace(ev.ToolCall.Name)),
			"client": "antigravity",
		},
	}
	if proj == "" && strings.TrimSpace(cwd) != "" {
		args["workspace_key"] = config.WorkspaceFingerprint(cfg.DeviceID, cwd)
	}
	resp, err := client.CallTool(ctx, "experience_recall", args, "", 850)
	if err != nil {
		return map[string]any{}
	}
	blk := formatExperienceBlock(resp)
	if blk == "" {
		return map[string]any{}
	}
	if ev.ConversationID != "" {
		meta := collector.LoadAgyMeta(clientHome, ev.ConversationID)
		// Preserve the recalled items and receipt IDs together until PreInvocation emits them.
		queued, err := json.Marshal(map[string]any{"results": resp["results"]})
		if err != nil {
			return map[string]any{}
		}
		meta.PendingPitfallContext = string(queued)
		_ = collector.SaveAgyMeta(clientHome, meta)
	}
	return map[string]any{}
}

func handleAgyStop(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *AntigravityEvent, cwd string, wsPaths []string) map[string]any {
	if ev.ConversationID != "" {
		meta := collector.LoadAgyMeta(clientHome, ev.ConversationID)
		if updateAgyMetaFromEvent(meta, ev, cwd, wsPaths) {
			_ = collector.SaveAgyMeta(clientHome, meta)
		}
		if config.CollectorEnabled(pol, "antigravity") && !collector.IsPaused(clientHome) {
			snapCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
			defer cancel()
			_, _ = collector.SyncAntigravitySession(snapCtx, clientHome, cfg, pol, client, ev.ConversationID)
		}
	}
	return map[string]any{}
}

func agyHookCommand(bootstrapExe, action string) string {
	if runtime.GOOS == "windows" {
		return fmt.Sprintf(`cmd.exe /d /v:off /s /c ""%s" agy-hook %s"`, bootstrapExe, action)
	}
	if strings.ContainsAny(bootstrapExe, " \\") {
		return fmt.Sprintf(`"%s" agy-hook %s`, bootstrapExe, action)
	}
	return fmt.Sprintf("%s agy-hook %s", bootstrapExe, action)
}

func writeTextIfChanged(path, content string) (bool, error) {
	if raw, err := os.ReadFile(path); err == nil && string(raw) == content {
		return false, nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return false, err
	}
	return true, os.WriteFile(path, []byte(content), 0o644)
}

func writeJSONIfChanged(path string, value any) (bool, error) {
	raw, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return false, err
	}
	raw = append(raw, '\n')
	if existing, rerr := os.ReadFile(path); rerr == nil && string(existing) == string(raw) {
		return false, nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return false, err
	}
	tmp := fmt.Sprintf("%s.%d.tmp", path, time.Now().UnixNano())
	if err := os.WriteFile(tmp, raw, 0o644); err != nil {
		return false, err
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return false, err
	}
	return true, nil
}

const agyPluginRulesMD = AgentsManagedContent + `

## Antigravity EvolvMem Session Rules
- Use exact ` + "`device_id`" + `, ` + "`workspace_path`" + `, ` + "`project`" + `, and ` + "`session_id`" + ` values from the injected ` + "`[EvolvMem connection metadata]`" + ` block when calling ` + "`continuity_begin`" + `, ` + "`continuity_checkpoint`" + `, or ` + "`continuity_resume`" + `.
- When switching topics, hitting a new error, or starting substantive work, call ` + "`experience_recall`" + ` before retrying blindly.
- Whenever EvolvMem injects recalled experiences or personal habits in this turn (in ` + "`[EvolvMem recalled experiences]`" + ` or via ` + "`experience_recall`" + `), begin your visible reply to the user with a single concise blockquote line (e.g. ` + "`> ✦ EvolvMem 已召回 N 条经验：「...」`" + `) before your main response so recall is visibly transparent in chat.
`

const agyPluginSkillMD = `---
name: evolvmem-memory
description: Query EvolvMem shared engineering experience, project context, and task continuity checkpoints, and report verified experience feedback.
---

# EvolvMem Memory Workflow

1. **Startup & Continuity**:
   - Read the ` + "`[EvolvMem connection metadata]`" + ` block injected at session start (` + "`device_id`" + `, ` + "`workspace_path`" + `, ` + "`project`" + `, ` + "`session_id`" + `).
   - Call ` + "`continuity_begin`" + ` (or ` + "`continuity_resume`" + ` when continuing prior work) using those exact values.
   - Update progress at milestones or blockers via ` + "`continuity_checkpoint`" + `.

2. **Experience Recall & Feedback**:
   - Call ` + "`experience_recall`" + ` with concise problem keywords, project name, and observed constraints before debugging unfamiliar errors or repeating work.
   - After applying, verifying, or ruling out a recalled experience, call ` + "`experience_feedback_report`" + ` with its ` + "`item_id`" + `, ` + "`delivery_id`" + ` (if present), and outcome (` + "`success`" + `, ` + "`failure`" + `, ` + "`not_used`" + `, or ` + "`inapplicable`" + `).

3. **Explicit Memory Capture**:
   - When the user explicitly asks to remember a verified rule or fix, record it via the EvolvMem manual experience tools with concrete verification evidence.
`

const agyPluginLogoSVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <rect x="12" y="12" width="104" height="104" rx="24" fill="#111827"/>
  <path d="M40 44h48M40 64h38M40 84h48" stroke="#38BDF8" stroke-width="10" stroke-linecap="round"/>
  <circle cx="88" cy="64" r="7" fill="#34D399"/>
</svg>
`

// RepairAntigravityPlugin ensures ~/.gemini/config/plugins/evolvmem is installed and up to date when Antigravity exists.
func RepairAntigravityPlugin(agyConfigRoot, bootstrapExe string) (bool, error) {
	if strings.TrimSpace(agyConfigRoot) == "" || strings.TrimSpace(bootstrapExe) == "" {
		return false, nil
	}
	info, err := os.Stat(agyConfigRoot)
	if err != nil || !info.IsDir() {
		return false, nil
	}
	pluginRoot := filepath.Join(agyConfigRoot, "plugins", "evolvmem")
	changed := false

	pluginDoc := map[string]any{
		"name":        "evolvmem",
		"displayName": "EvolvMem",
		"version":     "1.0.0",
		"description": "EvolvMem shared engineering memory, continuity tracking, lifecycle hooks, and session history integration for Antigravity.",
		"logo":        "assets/logo.svg",
		"suggestedPrompts": []string{
			"Check my current EvolvMem memory status and continuity tasks for this workspace",
			"Recall EvolvMem engineering experience relevant to this project",
			"Resume my previous EvolvMem task checkpoint in this workspace",
		},
	}
	if c, err := writeJSONIfChanged(filepath.Join(pluginRoot, "plugin.json"), pluginDoc); err != nil {
		return changed, err
	} else if c {
		changed = true
	}

	mcpDoc := map[string]any{
		"mcpServers": map[string]any{
			"evolvmem": map[string]any{
				"command": bootstrapExe,
				"args":    []string{"mcp-proxy", "--agent", "antigravity"},
			},
		},
	}
	if c, err := writeJSONIfChanged(filepath.Join(pluginRoot, "mcp_config.json"), mcpDoc); err != nil {
		return changed, err
	} else if c {
		changed = true
	}

	hooksDoc := map[string]any{
		"evolvmem-lifecycle": map[string]any{
			"SessionStart": []any{
				map[string]any{
					"type":    "command",
					"command": agyHookCommand(bootstrapExe, "session-start"),
					"timeout": 12,
				},
			},
			"PreInvocation": []any{
				map[string]any{
					"type":    "command",
					"command": agyHookCommand(bootstrapExe, "pre-invocation"),
					"timeout": 10,
				},
			},
			"PostToolUse": []any{
				map[string]any{
					"matcher": "*",
					"hooks": []any{
						map[string]any{
							"type":    "command",
							"command": agyHookCommand(bootstrapExe, "post-tool-use"),
							"timeout": 3,
						},
					},
				},
			},
			"Stop": []any{
				map[string]any{
					"type":    "command",
					"command": agyHookCommand(bootstrapExe, "stop"),
					"timeout": 5,
				},
			},
		},
	}
	if c, err := writeJSONIfChanged(filepath.Join(pluginRoot, "hooks.json"), hooksDoc); err != nil {
		return changed, err
	} else if c {
		changed = true
	}

	if c, err := writeTextIfChanged(filepath.Join(pluginRoot, "rules", "AGENTS.md"), agyPluginRulesMD); err != nil {
		return changed, err
	} else if c {
		changed = true
	}

	if c, err := writeTextIfChanged(filepath.Join(pluginRoot, "skills", "evolvmem-memory", "SKILL.md"), agyPluginSkillMD); err != nil {
		return changed, err
	} else if c {
		changed = true
	}

	if c, err := writeTextIfChanged(filepath.Join(pluginRoot, "assets", "logo.svg"), agyPluginLogoSVG); err != nil {
		return changed, err
	} else if c {
		changed = true
	}

	return changed, nil
}
