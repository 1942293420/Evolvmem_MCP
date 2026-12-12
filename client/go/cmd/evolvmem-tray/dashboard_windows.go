//go:build windows

package main

import (
	"fmt"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"evolvmem/agent/internal/status"
)

const (
	filterStart = 2200
	infoServer  = 2210
	infoBack    = 2211
	infoIDs     = 2212
	infoStart   = 2220
)

var agentFilter int
var details uintptr
var panelBusy bool
var fullIDs bool

func fitDashboard(dpi float64) float64 {
	w, _, _ := procGetSystemMetrics.Call(0)
	h, _, _ := procGetSystemMetrics.Call(1)
	if w == 0 || h == 0 {
		return dpi
	}
	return min(dpi, float64(w)/1000, float64(h)/752)
}

func repaint(hwnd uintptr) { procInvalidateRect.Call(hwnd, 0, 0) }
func navigatePanel(hwnd, id uintptr) bool {
	switch {
	case id >= filterStart && id <= filterStart+2:
		agentFilter = int(id - filterStart)
		details = 0
	case id == infoIDs && details == infoServer:
		fullIDs = !fullIDs
	case id == infoBack:
		details = 0
		fullIDs = false
	case id == infoServer || id >= infoStart && id < infoStart+5:
		details = id
		fullIDs = false
	default:
		return false
	}
	panelFocusID = 0
	panelHoverID = 0
	repaint(hwnd)
	return true
}
func panelKey(hwnd, key uintptr) bool {
	if key == 27 && details != 0 {
		return navigatePanel(hwnd, infoBack)
	}
	if key == 0x74 {
		triggerAsyncProbe()
		return true
	}
	if key == 13 || key == 32 {
		for _, z := range panelHits {
			if panelFocusID == z.id {
				dispatchPanelAction(hwnd, z.id)
				return true
			}
		}
	}
	if key != 9 || len(panelHits) == 0 {
		return false
	}
	state, _, _ := user32.NewProc("GetKeyState").Call(16)
	n := len(panelHits)
	index := -1
	step := 1
	if state&0x8000 != 0 {
		index = 0
		step = -1
	}
	for i, z := range panelHits {
		if z.id == panelFocusID {
			index = i
		}
	}
	panelFocusID = panelHits[(n+index+step)%n].id
	repaint(hwnd)
	return true
}
func confirmSetup(hwnd, id uintptr) bool {
	dashMu.Lock()
	s := dashSnap
	busy := panelBusy
	dashMu.Unlock()
	if busy {
		return false
	}
	target := "本机已安装的所有 Agent"
	if id != idBtnSetupAll {
		i := int(id - idBtnAgentBase)
		if i >= len(s.Agents) {
			return false
		}
		target = s.Agents[i].Name
	}
	message := "将更新 " + target + " 的 EvolvMem 接入配置。部分应用需要重新打开才能生效。\n\n继续更新吗？"
	if !s.HasConfig {
		message = "当前设备尚未接入。打开授权向导吗？"
	}
	title, _ := syscall.UTF16PtrFromString("EvolvMem · 确认接入")
	prompt, _ := syscall.UTF16PtrFromString(message)
	result, _, _ := procMessageBoxW.Call(hwnd, uintptr(unsafe.Pointer(prompt)), uintptr(unsafe.Pointer(title)), 0x124)
	return result == 6
}

type board struct {
	dc, g uintptr
	w, h  int32
}

func winColor(c uint32) uintptr { return rgb(byte(c>>16), byte(c>>8), byte(c)) }
func (p board) label(font uintptr, col uint32, x, y, width int32, s string, align uintptr) {
	drawText(p.dc, font, winColor(col), px(x), px(y-15), px(x+width), px(y+15), s, dtSingleLine|dtVCenter|dtEndEllipsis|align)
}
func (p board) block(x, y, w, h, r int32, c uint32) {
	gpFillRoundedRect(p.g, px(x), px(y), px(w), px(h), px(r), c|0xff000000)
}
func (p board) frame(x, y, w, h, r int32, fill, border uint32) {
	p.block(x, y, w, h, r, border)
	gpFillRoundedRect(p.g, px(x)+1, px(y)+1, px(w)-2, px(h)-2, max(0, px(r)-1), 0xff000000|fill)
}
func (p board) rule(x, y, width int32) {
	gpFillRectSolid(p.g, px(x), px(y), px(width), 1, 0xff000000|line)
}
func (p board) dot(x, y int32, c uint32) {
	gpFillCircle(p.g, px(x), px(y), px(7), 0xff000000|c)
}
func (p board) pic(file string, index int, x, cy, size int32) {
	paintSkyImage(p.dc, file, index, px(x), px(cy)-px(size)/2, px(size), px(size))
}
func (p board) icon(index int, x, cy, size int32) { p.pic("icons.png", index, x, cy, size) }
func (p board) hit(id uintptr, x, y, w, h int32) {
	registerHit(id, px(x), px(y), px(x+w), px(y+h))
}
func hot(id uintptr) bool { return panelHoverID == id || panelFocusID == id }
func (p board) button(id uintptr, x, cy, w, h int32, caption string, glyph int, style int) {
	// 0 outlined, 1 primary, 2 quiet, 3 overlay
	p.hit(id, x, cy-h/2, w, h)
	fill, edge, fg := uint32(0x202226), uint32(0x3b3e43), uint32(0xd4d6da)
	if style == 3 {
		fill = 0x111316
		edge = 0x34373b
	}
	if hot(id) {
		fill = 0x303339
		edge = 0x5b6068
		fg = ink
	}
	if style == 1 {
		fill = 0xe1ded6
		fg = 0x191b1e
		if hot(id) {
			fill = 0xf4f3ed
		}
		edge = fill
	}
	if panelFocusID == id {
		edge = 0x97cfd2
	}
	if panelPressedID == id {
		cy++
		fill = 0x30353a
		if style == 1 {
			fill = 0xc3bcae
		}
	}
	if style != 2 || hot(id) {
		p.frame(x, cy-h/2, w, h, 8, fill, edge)
	}
	if glyph >= 0 {
		if caption == "" {
			p.icon(glyph, x+(w-16)/2, cy, 16)
			return
		}
		p.icon(glyph, x+12, cy, 15)
		p.label(fontBody, fg, x+33, cy, w-37, caption, dtLeft)
	} else {
		p.label(fontBody, fg, x+3, cy, w-6, caption, dtCenter)
	}
}

func paintPanel(hwnd uintptr) {
	var ps paintStruct
	hdc, _, _ := procBeginPaint.Call(hwnd, uintptr(unsafe.Pointer(&ps)))
	if hdc == 0 {
		return
	}
	defer procEndPaint.Call(hwnd, uintptr(unsafe.Pointer(&ps)))
	var rc rect
	procGetClientRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
	w, h := rc.Right, rc.Bottom
	if w <= 0 || h <= 0 {
		return
	}
	dc, _, _ := procCreateCompatibleDC.Call(hdc)
	bmp, _, _ := procCreateCompatibleBitmap.Call(hdc, uintptr(w), uintptr(h))
	old, _, _ := procSelectObject.Call(dc, bmp)
	defer func() { procSelectObject.Call(dc, old); procDeleteObject.Call(bmp); procDeleteDC.Call(dc) }()
	procSetBkMode.Call(dc, 1)
	panelHits = panelHits[:0]
	dashMu.Lock()
	s, feedback, probing, busy := dashSnap, dashFeedback, dashProbeActive, panelBusy
	dashMu.Unlock()
	g := gpBegin(dc)
	b := board{dc, g, int32(float64(w)/panelDPI + .5), int32(float64(h)/panelDPI + .5)}
	gpFillRectSolid(g, 0, 0, w, h, 0xff000000|bg)
	s = panelSnapshot(s)
	b.header(s, probing)
	b.syncBar(s, busy)
	if details == 0 {
		b.agentList(s, busy)
	} else {
		b.inspector(s)
	}
	b.footer(s, feedback)
	gpEnd(g)
	procBitBlt.Call(hdc, 0, 0, uintptr(w), uintptr(h), dc, 0, 0, 0x00CC0020)
}
func (p board) header(s status.DashboardSnapshot, probing bool) {
	paintSkyImage(p.dc, "horizon.jpg", 0, 0, 0, px(p.w), px(195))
	p.pic("orbit.png", 0, 28, 30, 30)
	p.label(fontBrand, ink, 66, 30, 112, "EvolvMem", dtLeft)
	p.label(fontSmall, muted, 175, 31, 248, shortVersion(s.Version)+"   ·   "+s.Channel, dtLeft)
	probe := "刷新连接"
	if probing {
		probe = "探测中…"
	}
	p.button(idBtnRefresh, p.w-243, 31, 98, 32, probe, 0, 3)
	p.button(idBtnOpenConsole, p.w-134, 31, 106, 32, "Web 控制台", 1, 3)
	title, tone := serverState(s)
	p.label(fontTitle, ink, 30, 84, 190, title, dtLeft)
	if s.Server.Online && s.HasConfig && s.HasToken {
		p.block(182, 72, 78, 24, 12, 0x122821)
		p.dot(194, 84, tone)
		p.label(fontBadge, tone, 201, 84, 54, fmt.Sprintf("%d ms", s.Server.LatencyMS), dtCenter)
	} else {
		p.dot(19, 84, tone)
	}
	endpoint := s.Server.Endpoint
	if s.Server.Checked && !s.Server.Online {
		endpoint = s.Server.Error
	}
	if endpoint == "" {
		endpoint = "正在读取本机配置…"
	}
	secure := strings.HasPrefix(strings.ToLower(endpoint), "https://")
	sym := 9
	if secure {
		sym = 2
	}
	p.icon(sym, 31, 114, 14)
	p.label(fontMono, sub, 52, 114, 342, endpoint, dtLeft)
	mem, hist := "—", "—"
	if s.Server.Checked && s.Server.Online && s.HasConfig && s.HasToken {
		mem = formatIntComma(s.Server.ActiveMemories)
		hist = formatIntComma(s.Server.SessionArchives)
	}
	metric := func(x int32, value, name string) int32 {
		width := min(int32(127), int32(float64(measureTextWidth(p.dc, fontKPI, value))/panelDPI+.99)+3)
		p.label(fontKPI, ink, x, 156, width, value, dtLeft)
		p.label(fontBody, sub, x+width+13, 158, 60, name, dtLeft)
		return x + width + 85
	}
	sep := metric(30, mem, "共享记忆")
	p.block(sep, 146, 1, 22, 0, 0x393b3f)
	metric(sep+22, hist, "历史会话")
}

func (p board) syncBar(s status.DashboardSnapshot, busy bool) {
	p.frame(26, 193, p.w-52, 56, 12, card, line)
	title, clr := syncState(s)
	symbol := 3
	if clr != mint {
		symbol = 13
	}
	p.icon(symbol, 44, 221, 19)
	p.label(fontBold, clr, 72, 221, 110, title, dtLeft)
	p.block(178, 212, 1, 18, 0, 0x36383d)
	tm := func(str string) string {
		local := shortLocalTime(str)
		if len(local) == 14 && local[:5] == time.Now().Format("01-02") {
			return local[6:]
		}
		return local
	}
	p.label(fontBody, muted, 201, 221, 53, "最近同步", dtLeft)
	p.label(fontBody, ink, 262, 221, 128, tm(s.LastSyncOKUTC), dtLeft)
	p.label(fontBody, muted, 396, 221, 53, "最近心跳", dtLeft)
	p.label(fontBody, ink, 457, 221, 150, tm(s.LastHeartbeatUTC), dtLeft)
	pause, ic := "暂停同步", 5
	if s.Paused {
		pause = "恢复同步"
		ic = 6
	}
	sync := "立即同步"
	if busy {
		sync = "处理中…"
	}
	p.button(idBtnSyncNow, p.w-249, 221, 98, 32, sync, 4, 0)
	p.button(idBtnTogglePause, p.w-142, 221, 98, 32, pause, ic, 0)
}

// The five app marks are embedded, so the dashboard needs no network or shell lookup.
func (p board) agentLogo(key string, cx, cy, size int32) {
	name := "orbit.png"
	switch key {
	case "antigravity", "codex", "claude", "dsh", "kimi":
		name = "agent-" + key + ".png"
	}
	// Compensate for the internal padding in the native icon resources.
	switch key {
	case "codex", "claude":
		size = (size*115 + 50) / 100
	case "antigravity":
		size = (size*106 + 50) / 100
	}
	p.pic(name, 0, cx-size/2, cy, size)
}
func stateColor(s string) uint32 {
	switch s {
	case "connected":
		return mint
	case "configured", "unverified":
		return amber
	case "warning":
		return bad
	}
	return muted
}
func (p board) agentList(s status.DashboardSnapshot, busy bool) {
	cnt := countAgents(s.Agents)
	p.label(fontSection, ink, 29, 286, 126, "Agent 接入", dtLeft)
	p.label(fontSmall, muted, 135, 287, 110, fmt.Sprintf("已配置 %d / %d", cnt.configured, len(s.Agents)), dtLeft)
	p.block(251, 278, 1, 17, 0, 0x35383b)
	for i, title := range []string{fmt.Sprintf("全部  %d", len(s.Agents)), fmt.Sprintf("已连接  %d", cnt.connected), fmt.Sprintf("待处理  %d", cnt.pending)} {
		x := int32(269 + i*86)
		id := uintptr(filterStart + i)
		p.hit(id, x, 271, 82, 30)
		tone := uint32(muted)
		if agentFilter == i || hot(id) {
			fill := uint32(0x202226)
			if agentFilter == i {
				fill = 0x2a2d31
			}
			p.block(x, 271, 82, 30, 8, fill)
			tone = ink
			if panelFocusID == id {
				p.frame(x, 271, 82, 30, 8, fill, 0x8dabb0)
			}
		}
		p.label(fontBody, tone, x, 286, 82, title, dtCenter)
	}
	caption := "一键接入全部"
	if busy {
		caption = "处理中…"
	}
	p.button(idBtnSetupAll, p.w-148, 286, 122, 34, caption, 7, 1)
	rows := visibleAgents(s.Agents, agentFilter)
	top := int32(318)
	bottom := p.h - 54
	rh := min(int32(63), (bottom-top-4)/int32(max(1, len(rows))))
	height := rh*int32(len(rows)) + 4
	if len(rows) == 0 {
		height = 100
	}
	p.frame(26, top, p.w-52, height, 12, card, line)
	if len(rows) == 0 {
		msg := "暂无符合条件的 Agent"
		if agentFilter == attentionAgents {
			msg = "全部 Agent 已连接"
		}
		p.label(fontBody, sub, 50, top+50, p.w-100, msg, dtCenter)
	}
	for j, i := range rows {
		a := s.Agents[i]
		y := top + 2 + int32(j)*rh
		cy := y + rh/2
		if j > 0 {
			p.rule(44, y, p.w-88)
		}
		id := uintptr(infoStart + i)
		if hot(id) {
			p.block(29, y+1, p.w-58, rh-2, 9, hover)
		}
		p.hit(id, 29, y, p.w-58, rh)
		p.agentLogo(a.AgentKey, 62, cy, 30)
		p.label(fontBold, ink, 94, cy, 142, a.Name, dtLeft)
		label, action := agentTitle(a)
		color := stateColor(a.State)
		p.dot(259, cy, color)
		p.label(fontBody, color, 272, cy, 82, label, dtLeft)
		p.label(fontBody, sub, 379, cy, 122, linkMode(a), dtLeft)
		note := hookLabel(a)
		if a.State == "unverified" {
			note = "请检查服务端连接"
		}
		if a.State == "configured" {
			note = "重新打开 " + a.Name
		}
		if note == "不适用" {
			note = "Hooks 不适用"
		}
		if a.State == "absent" {
			note = "可预先配置"
			if a.Installed {
				note = "已安装，尚未接入"
			}
		}
		p.label(fontBody, muted, 530, cy, p.w-715, note, dtLeft)
		p.button(idBtnAgentBase+uintptr(i), p.w-167, cy, 86, 29, action, -1, 0)
		p.icon(8, p.w-61, cy, 15)
	}
}
func (p board) inspector(s status.DashboardSnapshot) {
	p.button(infoBack, 26, 286, 100, 34, "返回列表", 11, 0)
	p.label(fontSection, ink, 145, 286, p.w-350, "连接详情", dtLeft)
	p.frame(26, 318, p.w-52, p.h-372, 12, card, line)
	type pair struct{ k, v string }
	var rows []pair
	var title, desc string
	if details == infoServer {
		title = "本机与服务端"
		p.pic("stars.png", 8, 47, 361, 49)
		user, device := safeID(s.ExpectedUser), safeID(s.DeviceID)
		action := "显示完整标识"
		if fullIDs {
			user, device = s.ExpectedUser, s.DeviceID
			action = "隐藏完整标识"
		}
		p.button(infoIDs, p.w-143, 286, 117, 34, action, -1, 0)
		run := "运行中"
		if !s.DaemonRunning {
			run = "未运行"
		}
		token := "已保存"
		if !s.HasToken {
			token = "未找到"
		}
		desc = "守护进程" + run + "   ·   安全凭据" + token
		if len(s.ErrorCodes) > 0 {
			desc += "   ·   " + strings.Join(s.ErrorCodes, "，")
		}
		if s.Server.Error != "" {
			desc += "   ·   " + s.Server.Error
		}
		transport := "未使用 TLS"
		if strings.HasPrefix(strings.ToLower(s.Server.Endpoint), "https://") {
			transport = "TLS 加密"
		} else if s.Server.Endpoint == "" {
			transport = "未探测"
		}
		rows = []pair{{"账号标识", user}, {"设备标识", device}, {"客户端版本", s.Version + "   ·   " + s.Channel}, {"服务端", s.Server.Endpoint}, {"连接方式", transport + "   ·   " + s.Server.Backend}, {"最近同步", status.FormatLocalTimestamp(s.LastSyncOKUTC)}, {"最近心跳", status.FormatLocalTimestamp(s.LastHeartbeatUTC)}, {"同步异常", fmt.Sprintf("%d 项待重试", s.PendingFailed)}}
	} else if i := int(details - infoStart); i >= 0 && i < len(s.Agents) {
		a := s.Agents[i]
		title = a.Name
		desc = a.Summary
		p.agentLogo(a.AgentKey, 72, 361, 40)
		label, action := agentTitle(a)
		p.button(idBtnAgentBase+uintptr(i), p.w-143, 286, 117, 34, action, -1, 1)
		pid := "—"
		if a.ProxyRunning && a.ProxyPID > 0 {
			pid = fmt.Sprintf("%d", a.ProxyPID)
		}
		install := "未检测到"
		if a.Installed {
			install = "已安装"
		}
		cfg := "未配置"
		if a.Configured {
			cfg = "已配置"
		}
		rows = []pair{{"连接状态", label}, {"本机应用", install}, {"接入方式", linkMode(a)}, {"Hooks", hookLabel(a)}, {"代理进程 PID", pid}, {"代理版本", a.ProxyVersion}, {"配置状态", cfg}, {"服务端", s.Server.Endpoint}}
	}
	p.label(fontSection, ink, 114, 349, p.w-180, title, dtLeft)
	p.label(fontBody, sub, 114, 375, p.w-180, desc, dtLeft)
	p.rule(48, 402, p.w-96)
	cw := (p.w - 96) / 2
	for i, item := range rows {
		x := int32(50) + int32(i%2)*cw
		y := int32(434 + i/2*47)
		v := item.v
		if strings.TrimSpace(v) == "" {
			v = "—"
		}
		p.label(fontBody, muted, x, y, 96, item.k, dtLeft)
		p.label(fontBody, ink, x+101, y, cw-111, v, dtLeft)
	}
}
func (p board) footer(s status.DashboardSnapshot, feedback string) {
	cy := p.h - 27
	p.button(infoServer, 26, cy, 99, 30, "设备详情", 9, 2)
	if len(s.ErrorCodes) > 0 {
		feedback = "需要检查   " + strings.Join(s.ErrorCodes, "，") + "    " + feedback
	}
	if feedback == "" {
		feedback = "正在读取连接状态…"
	}
	p.label(fontSmall, muted, 142, cy, p.w-456, feedback, dtLeft)
	if s.HasToken {
		p.icon(12, p.w-269, cy, 15)
		p.label(fontSmall, muted, p.w-247, cy, 100, "凭据已保存", dtLeft)
	}
	p.button(idBtnHidePanel, p.w-136, cy, 111, 30, "隐藏到托盘", 10, 2)
}
