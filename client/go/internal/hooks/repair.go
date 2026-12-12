package hooks

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"

	"evolvmem/agent/internal/config"
)

const AgentsBlockMarker = "<!-- EVOLVMEM_MANAGED_START -->"
const AgentsBlockEnd = "<!-- EVOLVMEM_MANAGED_END -->"

const AgentsManagedContent = AgentsBlockMarker + `
## EvolvMem Shared Engineering Memory
- For complex repo exploration, debugging, or environment setup, recall shared experience first via ` + "`experience_recall`" + ` when needed.
- Whenever you apply, verify, or disprove an experience returned by ` + "`experience_recall`" + ` or prompt/session hook injection (especially business rules or procedures without fixed shell commands), call ` + "`experience_feedback_report`" + ` with its ` + "`item_id`" + ` (and ` + "`delivery_id`" + ` when known) and outcome (` + "`success`" + `/` + "`failure`" + `/` + "`not_used`" + `) so usage counts and confidence update accurately.
` + AgentsBlockEnd

func hookCommandForOS(goos, bootstrapExe, action string) string {
	if goos == "windows" {
		// Codex passes this line to PowerShell. A quoted path alone is a
		// string, and double quotes would expand variables in the path.
		return fmt.Sprintf("& '%s' hook %s", strings.ReplaceAll(bootstrapExe, "'", "''"), action)
	}
	if strings.ContainsAny(bootstrapExe, " \\") {
		return fmt.Sprintf(`"%s" hook %s`, bootstrapExe, action)
	}
	return fmt.Sprintf("%s hook %s", bootstrapExe, action)
}

func isEvolvMemHookCmd(cmd string) bool {
	low := strings.ToLower(cmd)
	return strings.Contains(low, "evolvmem-codex.ps1") ||
		strings.Contains(low, "pitfall_hook.py") ||
		strings.Contains(low, "evolvmem-bootstrap") ||
		strings.Contains(low, "evolvmem-agent")
}

// RepairCodexConfig self-heals ~/.codex/hooks.json and ~/.codex/AGENTS.md when Codex exists.
func RepairCodexConfig(codexRoot, bootstrapExe string) (bool, error) {
	if strings.TrimSpace(codexRoot) == "" {
		return false, nil
	}
	info, err := os.Stat(codexRoot)
	if err != nil || !info.IsDir() {
		return false, nil
	}
	hooksChanged, err := repairHooksJSON(filepath.Join(codexRoot, "hooks.json"), bootstrapExe)
	if err != nil {
		return false, err
	}
	agentsChanged, err := repairAgentsMD(filepath.Join(codexRoot, "AGENTS.md"))
	if err != nil {
		return hooksChanged, err
	}
	return hooksChanged || agentsChanged, nil
}

func repairHooksJSON(hooksPath, bootstrapExe string) (bool, error) {
	doc := map[string]any{
		"description": "User lifecycle hooks, including EvolvMem.",
		"hooks":       map[string]any{},
	}
	oldBytes, err := os.ReadFile(hooksPath)
	if err != nil && !os.IsNotExist(err) {
		return false, err
	}
	if len(bytes.TrimSpace(oldBytes)) > 0 {
		if err := json.Unmarshal(oldBytes, &doc); err != nil {
			return false, err
		}
		if doc == nil {
			return false, fmt.Errorf("expected hooks configuration object")
		}
	}
	hooksMap, ok := doc["hooks"].(map[string]any)
	if !ok || hooksMap == nil {
		hooksMap = map[string]any{}
	}

	desired := []struct {
		Event   string
		Matcher string
		Action  string
		Timeout int
		Status  string
		Limit   int
	}{
		{"SessionStart", "startup|resume|clear|compact", "session-start", 12, "Loading EvolvMem context", 8000},
		{"UserPromptSubmit", "", "prompt-submit", 12, "", 8000},
		{"Stop", "", "snapshot", 3, "", 0},
		{"PreCompact", "manual|auto", "snapshot", 3, "", 0},
		{"SessionEnd", "", "snapshot", 3, "", 0},
		{"Interrupt", "", "snapshot", 3, "", 0},
		{"PostToolUse", "", "post-tool-use", 2, "", 8000},
	}

	newHooksMap := map[string]any{}
	// Copy unrelated custom event keys verbatim
	for k, v := range hooksMap {
		newHooksMap[k] = v
	}
	for _, spec := range desired {
		var preserved []any
		if existingList, ok := hooksMap[spec.Event].([]any); ok {
			for _, item := range existingList {
				m, ok := item.(map[string]any)
				if !ok {
					continue
				}
				inner, _ := m["hooks"].([]any)
				var keptInner []any
				for _, hi := range inner {
					hm, ok := hi.(map[string]any)
					if !ok {
						continue
					}
					cmdStr, _ := hm["command"].(string)
					if !isEvolvMemHookCmd(cmdStr) {
						keptInner = append(keptInner, hm)
					}
				}
				if len(keptInner) > 0 {
					copyM := map[string]any{}
					for mk, mv := range m {
						copyM[mk] = mv
					}
					copyM["hooks"] = keptInner
					preserved = append(preserved, copyM)
				}
			}
		}

		hookObj := map[string]any{
			"type":    "command",
			"command": hookCommandForOS(runtime.GOOS, bootstrapExe, spec.Action),
			"timeout": spec.Timeout,
		}
		if spec.Status != "" {
			hookObj["statusMessage"] = spec.Status
		}
		if spec.Limit > 0 {
			hookObj["additionalContextLimit"] = spec.Limit
		}
		entry := map[string]any{
			"hooks": []any{hookObj},
		}
		if spec.Matcher != "" {
			entry["matcher"] = spec.Matcher
		}
		newHooksMap[spec.Event] = append(preserved, entry)
	}
	doc["hooks"] = newHooksMap

	// Compare the same compact representation that WriteJSONAtomic writes.
	newBytes, err := json.Marshal(doc)
	if err != nil {
		return false, err
	}
	if bytes.Equal(oldBytes, newBytes) {
		return false, nil
	}
	return true, config.WriteJSONAtomic(hooksPath, doc)
}

func repairAgentsMD(agentsPath string) (bool, error) {
	raw, err := os.ReadFile(agentsPath)
	text := ""
	if err == nil {
		text = string(raw)
	}
	if strings.Contains(text, AgentsBlockMarker) && strings.Contains(text, "experience_feedback_report") {
		return false, nil
	}
	var updated string
	if idx := strings.Index(text, AgentsBlockMarker); idx >= 0 {
		if endIdx := strings.Index(text[idx:], AgentsBlockEnd); endIdx >= 0 {
			updated = text[:idx] + AgentsManagedContent + text[idx+endIdx+len(AgentsBlockEnd):]
		}
	}
	if updated == "" {
		if strings.TrimSpace(text) == "" {
			updated = AgentsManagedContent + "\n"
		} else {
			updated = strings.TrimRight(text, "\r\n") + "\n\n" + AgentsManagedContent + "\n"
		}
	}
	return true, os.WriteFile(agentsPath, []byte(updated), 0o644)
}

// CheckHooksHealth verifies that ~/.codex/hooks.json exists and points to EvolvMem.
func CheckHooksHealth(codexRoot string) string {
	raw, err := os.ReadFile(filepath.Join(codexRoot, "hooks.json"))
	if err != nil {
		if os.IsNotExist(err) {
			return "missing_hooks_json"
		}
		return "invalid_hooks_unreadable"
	}
	low := strings.ToLower(string(raw))
	if strings.Contains(low, "evolvmem-bootstrap") || strings.Contains(low, "evolvmem-agent") || strings.Contains(low, "evolvmem-codex.ps1") {
		return "ok"
	}
	return "invalid_hooks_missing_evolvmem"
}

// ClientHooksHealth combines Codex and Antigravity integration health without penalizing single-client setups.
func ClientHooksHealth(codexRoot, agyConfigRoot, bootExe string) string {
	codexStatus := "absent"
	if strings.TrimSpace(codexRoot) != "" {
		if info, err := os.Stat(codexRoot); err == nil && info.IsDir() {
			codexStatus = CheckHooksHealth(codexRoot)
		}
	}
	agyStatus := CheckAntigravityPluginHealth(agyConfigRoot, bootExe)
	if codexStatus == "absent" && agyStatus == "absent" {
		return "missing"
	}
	if codexStatus != "absent" && codexStatus != "ok" {
		return "codex:" + codexStatus
	}
	if agyStatus != "absent" && agyStatus != "ok" {
		return "agy:" + agyStatus
	}
	return "ok"
}

// RemoveCodexHooks strips EvolvMem hooks from ~/.codex/hooks.json and the managed block from ~/.codex/AGENTS.md while preserving user content.
func RemoveCodexHooks(codexRoot string) (bool, error) {
	if strings.TrimSpace(codexRoot) == "" {
		return false, nil
	}
	info, err := os.Stat(codexRoot)
	if err != nil || !info.IsDir() {
		return false, nil
	}
	changed := false

	hooksPath := filepath.Join(codexRoot, "hooks.json")
	if raw, rerr := os.ReadFile(hooksPath); rerr == nil && len(strings.TrimSpace(string(raw))) > 0 {
		var doc map[string]any
		if json.Unmarshal(raw, &doc) == nil && doc != nil {
			if hooksMap, ok := doc["hooks"].(map[string]any); ok && hooksMap != nil {
				newHooksMap := map[string]any{}
				hooksModified := false
				for eventName, rawList := range hooksMap {
					existingList, ok := rawList.([]any)
					if !ok {
						newHooksMap[eventName] = rawList
						continue
					}
					var keptEntries []any
					for _, item := range existingList {
						m, ok := item.(map[string]any)
						if !ok {
							keptEntries = append(keptEntries, item)
							continue
						}
						inner, ok := m["hooks"].([]any)
						if !ok {
							keptEntries = append(keptEntries, item)
							continue
						}
						var keptInner []any
						for _, hi := range inner {
							hm, ok := hi.(map[string]any)
							if !ok {
								keptInner = append(keptInner, hi)
								continue
							}
							cmdStr, _ := hm["command"].(string)
							if isEvolvMemHookCmd(cmdStr) {
								hooksModified = true
							} else {
								keptInner = append(keptInner, hm)
							}
						}
						if len(keptInner) > 0 {
							copyM := map[string]any{}
							for mk, mv := range m {
								copyM[mk] = mv
							}
							copyM["hooks"] = keptInner
							keptEntries = append(keptEntries, copyM)
						}
					}
					if len(keptEntries) > 0 {
						newHooksMap[eventName] = keptEntries
					}
				}
				if hooksModified {
					doc["hooks"] = newHooksMap
					if werr := config.WriteJSONAtomic(hooksPath, doc); werr != nil {
						return changed, werr
					}
					changed = true
				}
			}
		}
	}

	agentsPath := filepath.Join(codexRoot, "AGENTS.md")
	if raw, rerr := os.ReadFile(agentsPath); rerr == nil {
		text := string(raw)
		if idx := strings.Index(text, AgentsBlockMarker); idx >= 0 {
			if endRel := strings.Index(text[idx:], AgentsBlockEnd); endRel >= 0 {
				before := strings.TrimRight(text[:idx], " \t\r\n")
				after := strings.TrimLeft(text[idx+endRel+len(AgentsBlockEnd):], " \t\r\n")
				var rebuilt string
				switch {
				case before != "" && after != "":
					rebuilt = before + "\n\n" + after + "\n"
				case before != "":
					rebuilt = before + "\n"
				case after != "":
					rebuilt = strings.TrimRight(after, "\r\n") + "\n"
				default:
					rebuilt = ""
				}
				if err := os.WriteFile(agentsPath, []byte(rebuilt), 0o644); err != nil {
					return changed, err
				}
				changed = true
			}
		}
	}

	return changed, nil
}
