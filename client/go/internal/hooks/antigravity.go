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
	agyContextTokenRe = regexp.MustCompile(`[A-Za-z0-9_.\-/:@#]{3,}`)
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

func formatAgyRecallUserMarkdown(surface, proj string, expResp map[string]any, catalogCnt int, hasProjectCtx, hasPitfall bool) string {
	return formatAgyRecallUserMarkdownWithContext(surface, proj, expResp, catalogCnt, hasProjectCtx, hasPitfall, "", nil)
}

func formatAgyRecallUserMarkdownWithContext(surface, proj string, expResp map[string]any, catalogCnt int, hasProjectCtx, hasPitfall bool, contextCategory string, contextResp map[string]any) string {
	formatTitles := func(resp map[string]any) []string {
		results, _ := resp["results"].([]any)
		var titles []string
		for _, raw := range results {
			item, _ := raw.(map[string]any)
			for _, field := range []string{"problem", "reusable_experience", "title", "id", "item_id"} {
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
		return titles
	}
	if surface == "session-start" {
		start := "✦ **EvolvMem 已接入当前会话**"
		if proj = strings.TrimSpace(proj); proj != "" {
			start += " · 项目 `" + proj + "`"
		}
		if catalogCnt > 0 {
			return fmt.Sprintf("%s · L0 导航已就绪（共 %d 条经验按需召回）", start, catalogCnt)
		}
		return start + " · L0 导航已就绪"
	}
	mainTitles := formatTitles(expResp)
	mainResults, _ := expResp["results"].([]any)
	ctxTitles := formatTitles(contextResp)
	ctxResults, _ := contextResp["results"].([]any)

	if len(mainResults) > 0 {
		summary := ""
		if len(mainTitles) > 0 {
			summary = "：" + strings.Join(mainTitles, " · ")
		}
		if hasPitfall {
			summary += " · ⚠ 含报错避坑提醒"
		}
		if len(ctxResults) > 0 {
			catTag := strings.TrimSpace(contextCategory)
			if catTag == "" {
				catTag = "操作上下文"
			}
			summary += " · ⚙ 含" + agyEscapeMarkdown.Replace(catTag) + "上下文线索"
		}
		return fmt.Sprintf("✦ **EvolvMem 本轮召回 %d 条相关线索**%s", len(mainResults), summary)
	}
	if len(ctxResults) > 0 {
		summary := ""
		if len(ctxTitles) > 0 {
			summary = "：" + strings.Join(ctxTitles, " · ")
		}
		if hasPitfall {
			summary += " · ⚠ 含报错避坑提醒"
		}
		return fmt.Sprintf("✦ **EvolvMem 思考触发召回 %d 条线索**%s", len(ctxResults), summary)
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

func handleAgySessionStart(ctx context.Context, clientHome string, cfg *config.Config, _pol *config.ServerPolicy, client *mcp.Client, ev *AntigravityEvent, cwd string, wsPaths []string, proj string) map[string]any {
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
		"max_chars":           600,
		"disclosure":          "l0",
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
	if l0 := formatL0NavigationBlock(resp); l0 != "" {
		parts = append(parts, l0)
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
	userMd := formatAgyRecallUserMarkdown("session-start", proj, nil, catalogTotal(resp), false, false)
	return agyInjectMessageWithUserMarkdown(strings.Join(parts, "\n\n"), userMd)
}

func handleAgyPreInvocation(ctx context.Context, clientHome string, _cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, ev *AntigravityEvent, cwd string, wsPaths []string, proj string) map[string]any {
	meta := collector.LoadAgyMeta(clientHome, ev.ConversationID)
	dirty := updateAgyMetaFromEvent(meta, ev, cwd, wsPaths)

	var parts []string
	var injected map[string]any
	var contextResp map[string]any
	contextCategory := ""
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
	if pendingCtx := strings.TrimSpace(meta.PendingContextRecall); pendingCtx != "" {
		var pending map[string]any
		if json.Unmarshal([]byte(pendingCtx), &pending) == nil {
			if block := formatExperienceBlock(pending); block != "" {
				contextCategory, _ = pending["category"].(string)
				contextResp = pending
				parts = append(parts, block)
				confirmDeliveryAsync(ctx, client, ev.ConversationID, "context-trigger", pending)
			}
		}
		meta.PendingContextRecall = ""
		dirty = true
	}

	prompt := CleanAntigravityPrompt(ev.LastUserInput)
	isNewTurn := false
	if prompt != "" {
		sum := sha256.Sum256([]byte(prompt))
		promptSHA := hex.EncodeToString(sum[:])
		if promptSHA != meta.LastPromptSHA {
			isNewTurn = true
			meta.LastPromptSHA = promptSHA
			dirty = true
			if prResp, err := client.CallTool(ctx, "context_project_recall", map[string]any{"query": prompt, "max_chars": 600}, "", 0); err == nil {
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

	if !isNewTurn && (ev.InvocationNum > 0 || strings.TrimSpace(ev.TranscriptPath) != "") {
		tuning := recallTuningFromPolicy(pol)
		if config.FeatureBool(pol, "experience_recall_enabled", true) && tuning.Enabled && len(tuning.Categories) > 0 {
			if thoughtQuery, stepSHA, ok := extractLatestThoughtQuery(ev.TranscriptPath, ev.LastUserInput); ok && stepSHA != meta.LastStepSHA {
				withinCap := tuning.MaxPerSession == 0 || meta.ContextRecallTotal < tuning.MaxPerSession
				withinCooldown := true
				if tuning.CooldownSeconds > 0 && meta.ContextRecallLastUTC != nil {
					if lastRaw := strings.TrimSpace(meta.ContextRecallLastUTC["_thought"]); lastRaw != "" {
						if lastAt, perr := time.Parse(time.RFC3339Nano, lastRaw); perr == nil && time.Since(lastAt) < time.Duration(tuning.CooldownSeconds)*time.Second {
							withinCooldown = false
						}
					}
				}
				if withinCap && withinCooldown {
					meta.LastStepSHA = stepSHA
					if meta.ContextRecallLastUTC == nil {
						meta.ContextRecallLastUTC = map[string]string{}
					}
					meta.ContextRecallLastUTC["_thought"] = time.Now().UTC().Format(time.RFC3339Nano)
					dirty = true
					if ctxResp, err := client.CallTool(ctx, "experience_recall", map[string]any{
						"query":      thoughtQuery,
						"project":    proj,
						"mode":       "hook",
						"surface":    "context-trigger",
						"session_id": ev.ConversationID,
						"timeout_ms": 650,
					}, "", 650); err == nil {
						if blk := formatExperienceBlock(ctxResp); blk != "" {
							meta.ContextRecallTotal++
							contextResp = ctxResp
							parts = append(parts, blk)
							confirmDeliveryAsync(ctx, client, ev.ConversationID, "context-trigger", ctxResp)
						}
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
	userMd := formatAgyRecallUserMarkdownWithContext("pre-invocation", proj, injected, 0, hasProjectCtx, hasPitfall, contextCategory, contextResp)
	return agyInjectMessageWithUserMarkdown(strings.Join(parts, "\n\n"), userMd)
}

type agyContextTuning struct {
	Enabled         bool
	CooldownSeconds int
	MaxPerSession   int
	Categories      map[string]bool
}

func recallTuningFromPolicy(pol *config.ServerPolicy) agyContextTuning {
	out := agyContextTuning{
		Enabled:         true,
		CooldownSeconds: 0,
		MaxPerSession:   0,
		Categories: map[string]bool{
			"前端经验":   true,
			"系统环境经验": true,
			"数据经验":   true,
			"业务经验":   true,
		},
	}
	if pol == nil || pol.Features == nil {
		return out
	}
	rt, ok := pol.Features["recall_tuning"].(map[string]any)
	if !ok {
		return out
	}
	if v, ok := rt["context_trigger_enabled"].(bool); ok {
		out.Enabled = v
	}
	if v, exists := rt["context_cooldown_seconds"]; exists {
		cd := anyInt(v)
		if cd < 0 {
			cd = 0
		}
		out.CooldownSeconds = cd
	}
	if v, exists := rt["context_max_per_session"]; exists {
		mx := anyInt(v)
		if mx < 0 {
			mx = 0
		}
		out.MaxPerSession = mx
	}
	if cats, ok := rt["context_categories"].([]any); ok {
		out.Categories = map[string]bool{}
		for _, raw := range cats {
			if s, ok := raw.(string); ok && strings.TrimSpace(s) != "" {
				out.Categories[strings.TrimSpace(s)] = true
			}
		}
	}
	return out
}

func firstArgString(args map[string]any, keys ...string) string {
	for _, k := range keys {
		if v, ok := args[k].(string); ok && strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

func truncRunes(s string, max int) string {
	s = strings.Join(strings.Fields(s), " ")
	if max <= 0 || s == "" {
		return ""
	}
	r := []rune(s)
	if len(r) > max {
		return string(r[:max])
	}
	return s
}

func summarizeToolCallsForQuery(calls []struct {
	Name string         `json:"name"`
	Args map[string]any `json:"args"`
}) string {
	if len(calls) == 0 {
		return ""
	}
	var chunks []string
	for i, tc := range calls {
		if i >= 3 {
			break
		}
		name := strings.TrimSpace(tc.Name)
		if name == "" {
			continue
		}
		var bits []string
		bits = append(bits, name)
		if fp := firstArgString(tc.Args, "Path", "path", "AbsolutePath", "absolute_path", "TargetFile", "target_file", "FilePath", "file_path"); fp != "" {
			pNorm := strings.ReplaceAll(fp, `\`, "/")
			segs := strings.Split(strings.Trim(pNorm, "/"), "/")
			if len(segs) >= 2 {
				bits = append(bits, segs[len(segs)-2]+"/"+segs[len(segs)-1])
			} else if len(segs) == 1 && segs[0] != "" {
				bits = append(bits, segs[0])
			}
		}
		if cmd := firstArgString(tc.Args, "CommandLine", "command_line", "Command", "command", "query", "Query", "Pattern"); cmd != "" {
			bits = append(bits, truncRunes(cmd, 60))
		}
		if snip := firstArgString(tc.Args, "Target", "Replacement", "Content", "TargetContent", "ReplacementContent", "CodeContent"); snip != "" {
			if toks := agyContextTokenRe.FindAllString(truncRunes(snip, 120), 6); len(toks) > 0 {
				bits = append(bits, strings.Join(toks, " "))
			}
		}
		chunks = append(chunks, strings.Join(bits, " "))
	}
	return truncRunes(strings.Join(chunks, "; "), 160)
}

func extractLatestThoughtQuery(transcriptPath, lastUserInput string) (string, string, bool) {
	tp := strings.TrimSpace(transcriptPath)
	if tp == "" {
		return "", "", false
	}
	f, err := os.Open(tp)
	if err != nil {
		return "", "", false
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil || st.Size() <= 0 {
		return "", "", false
	}
	const tailMax = int64(65536)
	seeked := false
	if st.Size() > tailMax {
		if _, err := f.Seek(st.Size()-tailMax, io.SeekStart); err == nil {
			seeked = true
		}
	}
	raw, err := io.ReadAll(io.LimitReader(f, tailMax+1024))
	if err != nil || len(raw) == 0 {
		return "", "", false
	}
	text := string(raw)
	if seeked {
		if nl := strings.IndexByte(text, '\n'); nl >= 0 {
			text = text[nl+1:]
		} else {
			return "", "", false
		}
	}
	lines := strings.Split(text, "\n")

	type txStep struct {
		StepIndex int    `json:"step_index"`
		Source    string `json:"source"`
		Type      string `json:"type"`
		Thinking  string `json:"thinking"`
		Content   string `json:"content"`
		ToolCalls []struct {
			Name string         `json:"name"`
			Args map[string]any `json:"args"`
		} `json:"tool_calls"`
	}

	gotPlanner := false
	gotGeneric := false
	latestIdx := 0
	var thinkingPart, toolPart, genericPart string

	for i := len(lines) - 1; i >= 0; i-- {
		line := strings.TrimSpace(lines[i])
		if line == "" {
			continue
		}
		var step txStep
		if json.Unmarshal([]byte(line), &step) != nil {
			continue
		}
		typ := strings.ToUpper(strings.TrimSpace(step.Type))
		src := strings.ToUpper(strings.TrimSpace(step.Source))
		if typ == "USER_INPUT" || src == "USER_EXPLICIT" {
			break
		}
		if typ == "SYSTEM_MESSAGE" || src == "SYSTEM_SDK" {
			continue
		}
		if step.StepIndex > latestIdx {
			latestIdx = step.StepIndex
		}
		if typ == "PLANNER_RESPONSE" && !gotPlanner {
			gotPlanner = true
			if th := truncRunes(step.Thinking, 220); th != "" {
				thinkingPart = th
			}
			if tc := summarizeToolCallsForQuery(step.ToolCalls); tc != "" {
				toolPart = tc
			}
			if thinkingPart == "" && toolPart == "" {
				thinkingPart = truncRunes(step.Content, 160)
			}
		} else if typ == "GENERIC" && !gotGeneric {
			c := strings.TrimSpace(step.Content)
			if c != "" && !strings.EqualFold(c, "ok") {
				if strings.HasPrefix(c, "Created At:") {
					if idx := strings.Index(c, "\n\n"); idx >= 0 {
						c = strings.TrimSpace(c[idx+2:])
					} else if idx := strings.Index(c, "Command output:"); idx >= 0 {
						c = strings.TrimSpace(c[idx:])
					}
				}
				if g := truncRunes(c, 120); g != "" && !strings.EqualFold(g, "ok") {
					genericPart = g
					gotGeneric = true
				}
			}
		}
		if gotPlanner && gotGeneric {
			break
		}
	}
	if !gotPlanner && !gotGeneric {
		return "", "", false
	}

	var parts []string
	if thinkingPart != "" {
		parts = append(parts, thinkingPart)
	}
	if toolPart != "" {
		parts = append(parts, toolPart)
	}
	if genericPart != "" {
		parts = append(parts, genericPart)
	}
	combined := strings.TrimSpace(strings.Join(parts, " | "))
	if combined == "" {
		return "", "", false
	}
	if len([]rune(combined)) < 100 {
		if prompt := truncRunes(CleanAntigravityPrompt(lastUserInput), 80); prompt != "" {
			combined = combined + " | " + prompt
		}
	}
	combined = truncRunes(combined, 500)
	if combined == "" {
		return "", "", false
	}
	sum := sha256.Sum256([]byte(fmt.Sprintf("%d|%s", latestIdx, combined)))
	return combined, hex.EncodeToString(sum[:]), true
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

## Antigravity EvolvMem Session Rules (3-Layer Progressive Disclosure)
- **L0 (SessionStart)**: Read ` + "`[EvolvMem connection metadata]`" + ` and ` + "`[EvolvMem L0 导航]`" + ` (including any ` + "`常驻铁律（置顶）`" + ` rules, which apply unconditionally); use exact ` + "`device_id`" + `, ` + "`workspace_path`" + `, ` + "`project`" + `, and ` + "`session_id`" + ` values for ` + "`continuity_begin`" + `, ` + "`continuity_checkpoint`" + `, and ` + "`continuity_resume`" + `.
- **L1 (Clues & Recall)**: Check compact ` + "`[EvolvMem L1 线索]`" + ` injected before every new thought (from prompt matching or ` + "`context-trigger`" + ` reading your latest thought & tool context), or proactively call ` + "`experience_recall`" + ` / ` + "`manual_experience_search`" + ` when needed (skip trivial confirmations/chitchat).
- **L2 (On-Demand Expand & Feedback)**: When an L1 clue looks relevant, call ` + "`experience_get(ids, session_id)`" + ` to load full steps and register the expansion in Recall Analytics. Report outcomes via ` + "`experience_feedback_report`" + ` with ` + "`delivery_id`" + ` (and ` + "`item_uid`" + `).
- Whenever EvolvMem injects recalled experiences or L1 clues in this turn (or via ` + "`experience_recall`" + ` / ` + "`experience_get`" + `), begin your visible reply to the user with a single concise blockquote line (e.g. ` + "`> ✦ EvolvMem 已召回 N 条经验：「...」`" + `) before your main response so recall is visibly transparent in chat.
`

const agyPluginSkillMD = `---
name: evolvmem-memory
description: Query EvolvMem shared engineering experience, project context, and task continuity checkpoints using L0/L1/L2 progressive disclosure, and report verified experience feedback.
---

# EvolvMem 3-Layer Memory Workflow

1. **L0 Startup & Continuity**:
   - Read ` + "`[EvolvMem connection metadata]`" + ` (` + "`device_id`" + `, ` + "`workspace_path`" + `, ` + "`project`" + `, ` + "`session_id`" + `) and the ` + "`[EvolvMem L0 导航]`" + ` breakpoint pointer and category counts.
   - Call ` + "`continuity_begin`" + ` (or ` + "`continuity_resume`" + ` when continuing prior work) using those exact values, and update milestones/blockers via ` + "`continuity_checkpoint`" + `.

2. **L1 Clue Scan & Proactive Search**:
   - Inspect any compact ` + "`[EvolvMem L1 线索]`" + ` lines injected before your turn.
   - When switching topics, hitting a new error, designing UI layout, or starting substantive work without an L1 hit, call ` + "`experience_recall`" + ` (problem keywords) or ` + "`manual_experience_search`" + ` (by category).

3. **L2 On-Demand Expansion & Feedback**:
   - Call ` + "`experience_get(ids=[...], session_id=...)`" + ` to fetch full L2 steps for relevant L1 IDs (recorded in Recall Analytics under ` + "`mcp_expand`" + `).
   - After applying, verifying, or ruling out any L1/L2 experience, call ` + "`experience_feedback_report`" + ` with its ` + "`delivery_id`" + `, ` + "`item_uid`" + `, and outcome (` + "`success`" + `, ` + "`failure`" + `, ` + "`not_used`" + `, or ` + "`inapplicable`" + `).

4. **Explicit Memory Capture**:
   - When the user explicitly asks to remember a verified rule or fix, record it via the EvolvMem manual experience tools with concrete verification evidence.
`

const agyPluginLogoSVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <rect x="12" y="12" width="104" height="104" rx="24" fill="#111827"/>
  <path d="M40 44h48M40 64h38M40 84h48" stroke="#38BDF8" stroke-width="10" stroke-linecap="round"/>
  <circle cx="88" cy="64" r="7" fill="#34D399"/>
</svg>
`

// EnsureAntigravityPlugin writes/repairs ~/.gemini/config/plugins/evolvmem; when force is true it creates agyConfigRoot if absent.
func EnsureAntigravityPlugin(agyConfigRoot, bootstrapExe, agentVersion string, force bool) (bool, error) {
	if strings.TrimSpace(agyConfigRoot) == "" || strings.TrimSpace(bootstrapExe) == "" {
		return false, nil
	}
	info, err := os.Stat(agyConfigRoot)
	if err != nil || !info.IsDir() {
		if !force {
			return false, nil
		}
		if mkErr := os.MkdirAll(agyConfigRoot, 0o755); mkErr != nil {
			return false, mkErr
		}
	}
	pluginVer := strings.TrimSpace(agentVersion)
	if pluginVer == "" {
		pluginVer = "1.0.0"
	}
	pluginRoot := filepath.Join(agyConfigRoot, "plugins", "evolvmem")
	changed := false

	pluginDoc := map[string]any{
		"name":        "evolvmem",
		"displayName": "EvolvMem",
		"version":     pluginVer,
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

// RepairAntigravityPlugin ensures ~/.gemini/config/plugins/evolvmem is installed and up to date when Antigravity exists.
func RepairAntigravityPlugin(agyConfigRoot, bootstrapExe string) (bool, error) {
	return EnsureAntigravityPlugin(agyConfigRoot, bootstrapExe, "", false)
}

// CheckAntigravityPluginHealth verifies the Antigravity plugin's MCP and hooks configs when ~/.gemini/config exists.
func CheckAntigravityPluginHealth(agyConfigRoot, bootstrapExe string) string {
	if strings.TrimSpace(agyConfigRoot) == "" {
		return "absent"
	}
	info, err := os.Stat(agyConfigRoot)
	if err != nil || !info.IsDir() {
		return "absent"
	}
	pluginRoot := filepath.Join(agyConfigRoot, "plugins", "evolvmem")
	bootLow := strings.ToLower(strings.TrimSpace(bootstrapExe))
	for _, rel := range []string{"mcp_config.json", "hooks.json"} {
		raw, rerr := os.ReadFile(filepath.Join(pluginRoot, rel))
		if rerr != nil {
			return "invalid_plugin"
		}
		low := strings.ToLower(string(raw))
		if !(strings.Contains(low, "evolvmem-bootstrap") || (bootLow != "" && strings.Contains(low, bootLow))) {
			return "invalid_plugin"
		}
	}
	return "ok"
}

// RemoveAntigravityPlugin removes ~/.gemini/config/plugins/evolvmem if installed.
func RemoveAntigravityPlugin(agyConfigRoot string) (bool, error) {
	if strings.TrimSpace(agyConfigRoot) == "" {
		return false, nil
	}
	pluginRoot := filepath.Join(agyConfigRoot, "plugins", "evolvmem")
	if _, err := os.Stat(filepath.Join(pluginRoot, "plugin.json")); err != nil {
		if os.IsNotExist(err) {
			return false, nil
		}
		return false, err
	}
	if err := os.RemoveAll(pluginRoot); err != nil {
		return false, err
	}
	return true, nil
}
