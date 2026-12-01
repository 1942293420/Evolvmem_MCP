package config

import (
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

type ServerPolicy struct {
	Version            int            `json:"version"`
	PolicyVersion      int            `json:"policy_version"`
	ExcludedSessionIDs []string       `json:"excluded_session_ids"`
	ExcludedWorkspaces []string       `json:"excluded_workspaces"`
	ExcludedProjects   []string       `json:"excluded_projects"`
	Collectors         []string       `json:"collectors"`
	Features           map[string]any `json:"features,omitempty"`
	SavedUTC           string         `json:"saved_utc,omitempty"`
}

func ServerPolicyPath(clientHome string) string {
	return filepath.Join(clientHome, "server-policy.json")
}

func LoadServerPolicy(clientHome string) *ServerPolicy {
	var pol ServerPolicy
	if err := ReadJSONFile(ServerPolicyPath(clientHome), &pol); err != nil {
		return &ServerPolicy{PolicyVersion: 1, Collectors: []string{"codex"}, Features: map[string]any{}}
	}
	if len(pol.Collectors) == 0 {
		pol.Collectors = []string{"codex"}
	}
	if pol.Features == nil {
		pol.Features = map[string]any{}
	}
	return &pol
}

func SaveServerPolicy(clientHome string, pol *ServerPolicy) error {
	if pol == nil {
		return nil
	}
	copyPol := *pol
	copyPol.Version = 1
	copyPol.SavedUTC = time.Now().UTC().Format(time.RFC3339Nano)
	if len(copyPol.Collectors) == 0 {
		copyPol.Collectors = []string{"codex"}
	}
	return WriteJSONAtomic(ServerPolicyPath(clientHome), &copyPol)
}

// IsSessionExcluded merges server-pushed and local exclusion rules (ID prefix/exact, workspace root/subdir, project).
func IsSessionExcluded(cfg *Config, pol *ServerPolicy, sessionID, workspace, project string) bool {
	var sessRules, wsRules, projRules []string
	if pol != nil {
		sessRules = append(sessRules, pol.ExcludedSessionIDs...)
		wsRules = append(wsRules, pol.ExcludedWorkspaces...)
		projRules = append(projRules, pol.ExcludedProjects...)
	}
	if cfg != nil {
		sessRules = append(sessRules, cfg.ExcludedSessionIDs...)
		wsRules = append(wsRules, cfg.ExcludedWorkspaces...)
		projRules = append(projRules, cfg.ExcludedProjects...)
	}

	sid := strings.TrimSpace(sessionID)
	if sid != "" {
		sidLow := strings.ToLower(sid)
		for _, r := range sessRules {
			rule := strings.ToLower(strings.TrimSpace(r))
			if rule == "" {
				continue
			}
			if strings.HasSuffix(rule, "*") {
				prefix := strings.TrimSuffix(rule, "*")
				if prefix != "" && strings.HasPrefix(sidLow, prefix) {
					return true
				}
			} else if sidLow == rule {
				return true
			}
		}
	}

	normWs := NormalizePath(workspace)
	if normWs != "" {
		wsLow := strings.ToLower(strings.ReplaceAll(normWs, `\`, `/`))
		for _, r := range wsRules {
			rNorm := NormalizePath(r)
			if rNorm == "" {
				continue
			}
			rLow := strings.ToLower(strings.ReplaceAll(rNorm, `\`, `/`))
			if wsLow == rLow || strings.HasPrefix(wsLow, rLow+"/") {
				return true
			}
		}
	}

	proj := strings.TrimSpace(project)
	if proj != "" {
		for _, r := range projRules {
			rule := strings.TrimSpace(r)
			if rule != "" && strings.EqualFold(proj, rule) {
				return true
			}
		}
	}
	return false
}

func CollectorEnabled(pol *ServerPolicy, name string) bool {
	if pol == nil || len(pol.Collectors) == 0 {
		return name == "codex"
	}
	for _, c := range pol.Collectors {
		if strings.EqualFold(strings.TrimSpace(c), name) {
			return true
		}
	}
	return false
}

func FeatureBool(pol *ServerPolicy, key string, defaultVal bool) bool {
	if pol == nil || pol.Features == nil {
		return defaultVal
	}
	if v, ok := pol.Features[key].(bool); ok {
		return v
	}
	return defaultVal
}

func FeatureInt(pol *ServerPolicy, key string, defaultVal int) int {
	if pol == nil || pol.Features == nil {
		return defaultVal
	}
	switch v := pol.Features[key].(type) {
	case float64:
		return int(v)
	case int:
		return v
	case string:
		if n, err := strconv.Atoi(strings.TrimSpace(v)); err == nil {
			return n
		}
	}
	return defaultVal
}

func FeatureString(pol *ServerPolicy, key string, defaultVal string) string {
	if pol == nil || pol.Features == nil {
		return defaultVal
	}
	if v, ok := pol.Features[key].(string); ok {
		return strings.TrimSpace(v)
	}
	return defaultVal
}

// WithinUploadWindow returns true if current local HH:MM is inside [start, end] (handles midnight wrap).
func WithinUploadWindow(pol *ServerPolicy, now time.Time) bool {
	startStr := FeatureString(pol, "upload_window_start", "")
	endStr := FeatureString(pol, "upload_window_end", "")
	if startStr == "" || endStr == "" {
		return true
	}
	sMin, ok1 := parseHHMM(startStr)
	eMin, ok2 := parseHHMM(endStr)
	if !ok1 || !ok2 {
		return true
	}
	cur := now.Hour()*60 + now.Minute()
	if sMin <= eMin {
		return cur >= sMin && cur <= eMin
	}
	return cur >= sMin || cur <= eMin
}

func parseHHMM(s string) (int, bool) {
	parts := strings.Split(strings.TrimSpace(s), ":")
	if len(parts) != 2 {
		return 0, false
	}
	h, err1 := strconv.Atoi(parts[0])
	m, err2 := strconv.Atoi(parts[1])
	if err1 != nil || err2 != nil || h < 0 || h > 23 || m < 0 || m > 59 {
		return 0, false
	}
	return h*60 + m, true
}
