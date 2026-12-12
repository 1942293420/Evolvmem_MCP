package main

import (
	"evolvmem/agent/internal/status"
	"fmt"
	"strings"
)

const (
	allAgents = iota
	liveAgents
	attentionAgents
)

type totals struct{ connected, pending, configured int }

// Local configuration and remote reachability are separate. An active process
// is not proof of an end-to-end connection if the server is unreachable.
func panelSnapshot(s status.DashboardSnapshot) status.DashboardSnapshot {
	if s.HasConfig && s.HasToken && s.Server.Checked && s.Server.Online {
		return s
	}
	s.Agents = append([]status.AgentMCPStatus(nil), s.Agents...)
	for i := range s.Agents {
		a := &s.Agents[i]
		if a.State != "connected" {
			continue
		}
		a.State = "unverified"
		a.Summary = "检测到本地接入配置，正在验证服务端连接"
		if !s.HasConfig || !s.HasToken || s.Server.Checked {
			a.Summary = "已检测到本地接入，请先恢复服务端连接再刷新"
		}
	}
	return s
}

func countAgents(rows []status.AgentMCPStatus) (r totals) {
	for _, a := range rows {
		if a.Configured {
			r.configured++
		}
		if a.State == "connected" {
			r.connected++
		} else {
			r.pending++
		}
	}
	return
}

// The returned indexes always point into the real snapshot, even when filtered.
func visibleAgents(rows []status.AgentMCPStatus, filter int) []int {
	var out []int
	for i, a := range rows {
		if filter == liveAgents && a.State != "connected" || filter == attentionAgents && a.State == "connected" {
			continue
		}
		out = append(out, i)
	}
	return out
}
func agentTitle(a status.AgentMCPStatus) (state, action string) {
	switch a.State {
	case "connected":
		return "已连接", "更新配置"
	case "unverified":
		return "待验证", "更新配置"
	case "configured":
		return "待重启", "更新配置"
	case "warning":
		if a.Configured {
			return "需修复", "修复配置"
		}
		return "未配置", "接入"
	default:
		if !a.Installed {
			return "未安装", "预配置"
		}
		return "未接入", "接入"
	}
}
func linkMode(a status.AgentMCPStatus) string {
	switch a.MCPMode {
	case "http-direct":
		return "HTTP 直连"
	case "mcp-proxy":
		return "MCP 代理"
	default:
		return "未配置 MCP"
	}
}
func hookLabel(a status.AgentMCPStatus) string {
	switch a.HooksStatus {
	case "ok":
		return "Hooks 正常"
	case "missing":
		return "缺少 Hooks"
	case "invalid":
		return "Hooks 异常"
	case "n/a":
		return "不适用"
	default:
		return "未检测"
	}
}
func syncState(s status.DashboardSnapshot) (string, uint32) {
	switch {
	case !s.HasConfig:
		return "尚未接入", amber
	case !s.HasToken:
		return "凭据缺失", bad
	case s.Paused:
		return "同步已暂停", amber
	case s.Server.Checked && !s.Server.Online:
		return "服务不可达", bad
	case !s.DaemonRunning:
		return "同步未运行", bad
	case s.Health == "error":
		return "同步异常", bad
	case s.PendingFailed > 0:
		return fmt.Sprintf("%d 项待重试", s.PendingFailed), amber
	case s.Health == "starting":
		return "正在启动", amber
	case s.Health != "healthy" && s.Health != "ok" || len(s.ErrorCodes) > 0:
		return "需要检查", amber
	default:
		return "同步正常", mint
	}
}
func serverState(s status.DashboardSnapshot) (string, uint32) {
	switch {
	case !s.HasConfig:
		return "尚未接入服务端", amber
	case !s.HasToken:
		return "需要重新授权", bad
	case !s.Server.Checked:
		return "正在探测服务端", muted
	case !s.Server.Online:
		return "服务端连接异常", bad
	default:
		return "服务端已连接", mint
	}
}
func safeID(v string) string {
	v = strings.TrimSpace(v)
	if v == "" {
		return "未设置"
	}
	chars := []rune(v)
	if len(chars) < 12 {
		return "••••"
	}
	return string(chars[:6]) + "…" + string(chars[len(chars)-4:])
}

const (
	bg    = 0x101113
	card  = 0x191b1e
	hover = 0x22252a
	line  = 0x2e3136
	ink   = 0xe2e2df
	sub   = 0xb9bdc4
	muted = 0x9b9fa8
	mint  = 0x80d8b3
	amber = 0xedc28d
	bad   = 0xf8958b
)
