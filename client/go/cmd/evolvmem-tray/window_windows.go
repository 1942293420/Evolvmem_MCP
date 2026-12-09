//go:build windows

package main

import (
	"context"
	"fmt"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/hooks"
	"evolvmem/agent/internal/platform"
	"evolvmem/agent/internal/status"
)

const (
	panelClassName = "EvolvMemTrayPanelClass"
	panelTitleText = "EvolvMem · 客户端连接中心"

	wmCreate      = 0x0001
	wmClose       = 0x0010
	wmPaint       = 0x000F
	wmEraseBkgnd  = 0x0014
	wmSetCursor   = 0x0020
	wmMouseMove   = 0x0200
	wmLButtonDown = 0x0201
	wmMouseLeave  = 0x02A3
	wmDashUpdated = 0x8000 + 3

	wsOverlapped   = 0x00000000
	wsCaption      = 0x00C00000
	wsSysMenu      = 0x00080000
	wsMinimizeBox  = 0x00020000
	wsClipChildren = 0x02000000

	swHide    = 0
	swShow    = 5
	swRestore = 9

	idBtnRefresh     = 2001
	idBtnSetupAll    = 2002
	idBtnSyncNow     = 2003
	idBtnTogglePause = 2004
	idBtnOpenConsole = 2005
	idBtnHidePanel   = 2006
	idBtnAgentBase   = 2100 // 2100..2104 for the 5 agent rows

	dtLeft        = 0x00000000
	dtCenter      = 0x00000001
	dtRight       = 0x00000002
	dtSingleLine  = 0x00000020
	dtVCenter     = 0x00000004
	dtEndEllipsis = 0x00008000
	dtCalcRect    = 0x00000400

	idcArrow = 32512
	idcHand  = 32649
	tmeLeave = 0x00000002
)

var (
	procSetProcessDpiAwarenessContext = user32.NewProc("SetProcessDpiAwarenessContext")
	procSetProcessDPIAware            = user32.NewProc("SetProcessDPIAware")
	procGetModuleHandleW              = kernel32.NewProc("GetModuleHandleW")
	procShowWindow                    = user32.NewProc("ShowWindow")
	procIsWindowVisible               = user32.NewProc("IsWindowVisible")
	procFindWindowW                   = user32.NewProc("FindWindowW")
	procPostMessageW                  = user32.NewProc("PostMessageW")
	procInvalidateRect                = user32.NewProc("InvalidateRect")
	procBeginPaint                    = user32.NewProc("BeginPaint")
	procEndPaint                      = user32.NewProc("EndPaint")
	procGetClientRect                 = user32.NewProc("GetClientRect")
	procGetSystemMetrics              = user32.NewProc("GetSystemMetrics")
	procAdjustWindowRectEx            = user32.NewProc("AdjustWindowRectEx")
	procDrawTextW                     = user32.NewProc("DrawTextW")
	procGetDC                         = user32.NewProc("GetDC")
	procReleaseDC                     = user32.NewProc("ReleaseDC")
	procLoadCursorW                   = user32.NewProc("LoadCursorW")
	procSetCursor                     = user32.NewProc("SetCursor")
	procTrackMouseEvent               = user32.NewProc("TrackMouseEvent")
	procSetCapture                    = user32.NewProc("SetCapture")
	procReleaseCapture                = user32.NewProc("ReleaseCapture")
	procCreateCompatibleDC            = gdi32.NewProc("CreateCompatibleDC")
	procCreateCompatibleBitmap        = gdi32.NewProc("CreateCompatibleBitmap")
	procDeleteDC                      = gdi32.NewProc("DeleteDC")
	procBitBlt                        = gdi32.NewProc("BitBlt")
	procSelectObject                  = gdi32.NewProc("SelectObject")
	procCreateFontW                   = gdi32.NewProc("CreateFontW")
	procSetBkMode                     = gdi32.NewProc("SetBkMode")
	procSetTextColor                  = gdi32.NewProc("SetTextColor")
	procGetDeviceCaps                 = gdi32.NewProc("GetDeviceCaps")
)

type rect struct {
	Left   int32
	Top    int32
	Right  int32
	Bottom int32
}

type paintStruct struct {
	Hdc         uintptr
	FErase      int32
	RcPaint     rect
	FRestore    int32
	FIncUpdate  int32
	RgbReserved [32]byte
}

type trackMouseEventStruct struct {
	CbSize      uint32
	DwFlags     uint32
	HwndTrack   uintptr
	DwHoverTime uint32
}

type uiHitZone struct {
	id   uintptr
	rect rect
}

var (
	panelHwnd      uintptr
	panelDPI       float64 = 1.0
	agentOrderKeys         = [5]string{"antigravity", "codex", "claude", "dsh", "kimi"}

	fontBrand   uintptr
	fontTitle   uintptr
	fontKPI     uintptr
	fontSection uintptr
	fontBody    uintptr
	fontBold    uintptr
	fontSmall   uintptr
	fontBadge   uintptr
	fontMono    uintptr

	cursorArrow uintptr
	cursorHand  uintptr

	panelHits       []uiHitZone
	panelHoverID    uintptr
	panelPressedID  uintptr
	panelHoverRow   int = -1
	panelTrackLeave bool

	dashMu          sync.Mutex
	dashSnap        status.DashboardSnapshot
	dashProbe       status.ServerProbe
	dashProxies     []platform.MCPProxyProcess
	dashFeedback    string
	dashProbeActive bool
	lastAsyncProbe  time.Time
)

func rgb(r, g, b byte) uintptr {
	return uintptr(r) | (uintptr(g) << 8) | (uintptr(b) << 16)
}

func px(logical int32) int32 {
	v := float64(logical) * panelDPI
	if v < 1 && logical > 0 {
		return 1
	}
	return int32(v + 0.5)
}

func initDPIAwareness() {
	if procSetProcessDpiAwarenessContext.Find() == nil {
		// DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
		r, _, _ := procSetProcessDpiAwarenessContext.Call(^uintptr(3))
		if r != 0 {
			return
		}
	}
	_, _, _ = procSetProcessDPIAware.Call()
}

func measureDPIScale() float64 {
	initDPIAwareness()
	dc, _, _ := procGetDC.Call(0)
	if dc == 0 {
		return 1.0
	}
	defer procReleaseDC.Call(0, dc)
	dpiX, _, _ := procGetDeviceCaps.Call(dc, 88) // LOGPIXELSX
	scale := float64(dpiX) / 96.0
	if scale < 1.0 {
		return 1.0
	}
	if scale > 2.5 {
		return 2.5
	}
	return scale
}

func makeNamedFont(faceName string, heightPx int32, weight int32) uintptr {
	face, _ := syscall.UTF16PtrFromString(faceName)
	f, _, _ := procCreateFontW.Call(
		uintptr(int32(-px(heightPx))),
		0, 0, 0,
		uintptr(weight),
		0, 0, 0,
		1, // DEFAULT_CHARSET
		0, 0,
		5, // CLEARTYPE_QUALITY
		0,
		uintptr(unsafe.Pointer(face)),
	)
	return f
}

func initPanelFonts() {
	if fontTitle != 0 {
		return
	}
	fontBrand = makeNamedFont("Microsoft YaHei UI", 18, 700)
	fontTitle = makeNamedFont("Microsoft YaHei UI", 18, 700)
	fontKPI = makeNamedFont("Segoe UI", 21, 700)
	fontSection = makeNamedFont("Microsoft YaHei UI", 14, 700)
	fontBold = makeNamedFont("Microsoft YaHei UI", 13, 600)
	fontBody = makeNamedFont("Microsoft YaHei UI", 12, 400)
	fontSmall = makeNamedFont("Microsoft YaHei UI", 11, 400)
	fontBadge = makeNamedFont("Microsoft YaHei UI", 11, 600)
	fontMono = makeNamedFont("Consolas", 11, 400)
	cursorArrow, _, _ = procLoadCursorW.Call(0, idcArrow)
	cursorHand, _, _ = procLoadCursorW.Call(0, idcHand)
}

func destroyPanelFonts() {
	destroyPanelBrandBitmap()
	for _, f := range []uintptr{fontBrand, fontTitle, fontKPI, fontSection, fontBold, fontBody, fontSmall, fontBadge, fontMono} {
		if f != 0 {
			_, _, _ = procDeleteObject.Call(f)
		}
	}
	fontBrand, fontTitle, fontKPI, fontSection, fontBold, fontBody, fontSmall, fontBadge, fontMono = 0, 0, 0, 0, 0, 0, 0, 0, 0
}

func createPanelWindow() uintptr {
	panelDPI = measureDPIScale()
	initGdiplus()
	initPanelFonts()

	hInst, _, _ := procGetModuleHandleW.Call(0)
	clsPtr, _ := syscall.UTF16PtrFromString(panelClassName)
	titlePtr, _ := syscall.UTF16PtrFromString(panelTitleText)
	winIcon := iconAppLarge
	if winIcon == 0 {
		winIcon = iconGreen
	}
	winIconSm := iconAppSmall
	if winIconSm == 0 {
		winIconSm = winIcon
	}
	wc := wndClassExW{
		CbSize:        uint32(unsafe.Sizeof(wndClassExW{})),
		Style:         0x0003, // CS_HREDRAW | CS_VREDRAW
		LpfnWndProc:   syscall.NewCallback(panelWndProc),
		HInstance:     hInst,
		HCursor:       cursorArrow,
		HIcon:         winIcon,
		HIconSm:       winIconSm,
		HbrBackground: 0,
		LpszClassName: clsPtr,
	}
	_, _, _ = procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))

	style := uintptr(wsOverlapped | wsCaption | wsSysMenu | wsMinimizeBox | wsClipChildren)
	clientRc := rect{Left: 0, Top: 0, Right: px(920), Bottom: px(636)}
	_, _, _ = procAdjustWindowRectEx.Call(uintptr(unsafe.Pointer(&clientRc)), style, 0, 0)
	winW := clientRc.Right - clientRc.Left
	winH := clientRc.Bottom - clientRc.Top

	scrW, _, _ := procGetSystemMetrics.Call(0)
	scrH, _, _ := procGetSystemMetrics.Call(1)
	if int32(scrW) > 0 && winW > int32(scrW)-px(32) {
		winW = int32(scrW) - px(32)
	}
	if int32(scrH) > 0 && winH > int32(scrH)-px(64) {
		winH = int32(scrH) - px(64)
	}
	posX := (int32(scrW) - winW) / 2
	posY := (int32(scrH) - winH) / 2
	if posX < 0 {
		posX = 40
	}
	if posY < 0 {
		posY = 40
	}

	hwnd, _, _ := procCreateWindowExW.Call(
		0,
		uintptr(unsafe.Pointer(clsPtr)),
		uintptr(unsafe.Pointer(titlePtr)),
		style,
		uintptr(posX), uintptr(posY), uintptr(winW), uintptr(winH),
		0, 0, hInst, 0,
	)
	if hwnd != 0 {
		applyWindows11Chrome(hwnd)
	}
	return hwnd
}

func showDashboardWindow() {
	if panelHwnd == 0 {
		panelHwnd = createPanelWindow()
	}
	if panelHwnd == 0 {
		return
	}
	refreshLocalSnapshot(true)
	_, _, _ = procShowWindow.Call(panelHwnd, swRestore)
	_, _, _ = procShowWindow.Call(panelHwnd, swShow)
	_, _, _ = procSetForegroundWindow.Call(panelHwnd)
}

func signalExistingTrayShowWindow() bool {
	clsPtr, _ := syscall.UTF16PtrFromString(panelClassName)
	hwnd, _, _ := procFindWindowW.Call(uintptr(unsafe.Pointer(clsPtr)), 0)
	if hwnd != 0 {
		_, _, _ = procPostMessageW.Call(hwnd, wmShowDashboard, 0, 0)
		return true
	}
	trayCls, _ := syscall.UTF16PtrFromString("EvolvMemTrayClass")
	th, _, _ := procFindWindowW.Call(uintptr(unsafe.Pointer(trayCls)), 0)
	if th != 0 {
		_, _, _ = procPostMessageW.Call(th, wmShowDashboard, 0, 0)
		return true
	}
	return false
}

func refreshLocalSnapshot(triggerProbe bool) {
	dashMu.Lock()
	proxies := append([]platform.MCPProxyProcess(nil), dashProxies...)
	prevProbe := dashProbe
	dashMu.Unlock()

	snap := status.CollectLocal(clientHome, proxies)
	if prevProbe.Checked {
		snap.Server = prevProbe
	}

	dashMu.Lock()
	dashSnap = snap
	dashMu.Unlock()

	if panelHwnd != 0 {
		_, _, _ = procInvalidateRect.Call(panelHwnd, 0, 0)
	}
	if triggerProbe {
		triggerAsyncProbe()
	}
}

func triggerAsyncProbe() {
	triggerAsyncProbeWithKeep(false)
}

func triggerAsyncProbeWithKeep(keepFeedback bool) {
	dashMu.Lock()
	if dashProbeActive {
		dashMu.Unlock()
		return
	}
	dashProbeActive = true
	lastAsyncProbe = time.Now()
	dashMu.Unlock()

	if panelHwnd != 0 {
		_, _, _ = procInvalidateRect.Call(panelHwnd, 0, 0)
	}

	go func() {
		proxies, _ := platform.ListMCPProxyProcesses()
		ctx, cancel := context.WithTimeout(context.Background(), 7*time.Second)
		probe := status.ProbeServer(ctx, clientHome)
		cancel()
		snap := status.CollectLocal(clientHome, proxies)
		snap.Server = probe

		dashMu.Lock()
		dashProxies = proxies
		dashProbe = probe
		dashSnap = snap
		dashProbeActive = false
		if !keepFeedback || strings.TrimSpace(dashFeedback) == "" {
			dashFeedback = fmt.Sprintf("最近刷新 %s · 服务端与本地插件状态已更新", time.Now().Format("15:04:05"))
		}
		dashMu.Unlock()

		if panelHwnd != 0 {
			_, _, _ = procPostMessageW.Call(panelHwnd, wmDashUpdated, 0, 0)
		}
	}()
}

func setupAgentAsync(agentKey string) {
	dashMu.Lock()
	dashFeedback = fmt.Sprintf("正在为 %s 写入安全 mcp-proxy 与插件配置…", agentKey)
	ver := dashSnap.Version
	dashMu.Unlock()
	if panelHwnd != 0 {
		_, _, _ = procInvalidateRect.Call(panelHwnd, 0, 0)
	}
	go func() {
		cfg, err := config.LoadConfig(clientHome)
		msg := ""
		if err != nil {
			bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
			_ = exec.Command(bootExe, "enroll").Start()
			msg = "本机尚未接入，已打开设备码授权向导"
		} else {
			bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
			res := hooks.SetupAgent(agentKey, cfg, bootExe, ver)
			msg = res.Message
		}
		dashMu.Lock()
		dashFeedback = msg
		dashMu.Unlock()
		if panelHwnd != 0 {
			_, _, _ = procPostMessageW.Call(panelHwnd, wmDashUpdated, 0, 0)
		}
		triggerAsyncProbeWithKeep(true)
	}()
}

func setupAllAgentsAsync() {
	dashMu.Lock()
	dashFeedback = "正在扫描本机已安装的 Agent 并一键写入 EvolvMem MCP 配置…"
	ver := dashSnap.Version
	dashMu.Unlock()
	if panelHwnd != 0 {
		_, _, _ = procInvalidateRect.Call(panelHwnd, 0, 0)
	}
	go func() {
		cfg, err := config.LoadConfig(clientHome)
		msg := ""
		if err != nil {
			bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
			_ = exec.Command(bootExe, "enroll").Start()
			msg = "本机尚未接入，已打开设备码授权向导"
		} else {
			bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
			results := hooks.SetupAllDetectedAgents(cfg, bootExe, ver)
			var okNames, failNames []string
			for _, r := range results {
				if r.OK {
					okNames = append(okNames, r.Agent)
				} else {
					failNames = append(failNames, r.Agent)
				}
			}
			if len(results) == 0 {
				msg = "未检测到已安装的 Agent 目录（可点右侧按钮单独预配置）"
			} else if len(failNames) == 0 {
				msg = fmt.Sprintf("已完成全部接入/更新（%s），重启对应工具生效", strings.Join(okNames, "、"))
			} else {
				msg = fmt.Sprintf("成功: %s；失败: %s", strings.Join(okNames, "、"), strings.Join(failNames, "、"))
			}
		}
		dashMu.Lock()
		dashFeedback = msg
		dashMu.Unlock()
		if panelHwnd != 0 {
			_, _, _ = procPostMessageW.Call(panelHwnd, wmDashUpdated, 0, 0)
		}
		triggerAsyncProbeWithKeep(true)
	}()
}

func registerHit(id uintptr, l, t, r, b int32) {
	panelHits = append(panelHits, uiHitZone{id: id, rect: rect{Left: l, Top: t, Right: r, Bottom: b}})
}

func hitTestZones(x, y int32) uintptr {
	for i := len(panelHits) - 1; i >= 0; i-- {
		rc := panelHits[i].rect
		if x >= rc.Left && x < rc.Right && y >= rc.Top && y < rc.Bottom {
			return panelHits[i].id
		}
	}
	return 0
}

func formatIntComma(n int) string {
	if n < 0 {
		return "-" + formatIntComma(-n)
	}
	s := fmt.Sprintf("%d", n)
	if len(s) <= 3 {
		return s
	}
	var out []byte
	rem := len(s) % 3
	if rem > 0 {
		out = append(out, s[:rem]...)
		if len(s) > rem {
			out = append(out, ',')
		}
	}
	for i := rem; i < len(s); i += 3 {
		if i > rem {
			out = append(out, ',')
		}
		out = append(out, s[i:i+3]...)
	}
	return string(out)
}

func shortLocalTime(ts string) string {
	s := status.FormatLocalTimestamp(ts)
	if len(s) >= 19 && s[4] == '-' && s[10] == ' ' {
		return s[5:19] // MM-DD HH:MM:SS
	}
	return s
}

func shortVersion(v string) string {
	v = strings.TrimSpace(v)
	if v == "" {
		return "dev"
	}
	if idx := strings.Index(v, "-agent."); idx > 0 {
		return "v" + v[:idx]
	}
	return v
}

func paintPanel(hwnd uintptr) {
	var ps paintStruct
	hdc, _, _ := procBeginPaint.Call(hwnd, uintptr(unsafe.Pointer(&ps)))
	if hdc == 0 {
		return
	}
	defer procEndPaint.Call(hwnd, uintptr(unsafe.Pointer(&ps)))

	var rc rect
	_, _, _ = procGetClientRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
	w := rc.Right - rc.Left
	h := rc.Bottom - rc.Top
	if w <= 0 || h <= 0 {
		return
	}

	memDC, _, _ := procCreateCompatibleDC.Call(hdc)
	memBmp, _, _ := procCreateCompatibleBitmap.Call(hdc, uintptr(w), uintptr(h))
	oldBmp, _, _ := procSelectObject.Call(memDC, memBmp)
	defer func() {
		_, _, _ = procSelectObject.Call(memDC, oldBmp)
		_, _, _ = procDeleteObject.Call(memBmp)
		_, _, _ = procDeleteDC.Call(memDC)
	}()

	_, _, _ = procSetBkMode.Call(memDC, 1) // TRANSPARENT

	g := gpBegin(memDC)
	defer gpEnd(g)

	// Reset hit zones for this frame
	panelHits = panelHits[:0]

	dashMu.Lock()
	snap := dashSnap
	feedback := dashFeedback
	probing := dashProbeActive
	dashMu.Unlock()

	sideW := px(244)
	mainX := sideW
	mainW := w - sideW

	// 1. Two-Zone Feishu-Inspired Fluent Backdrop
	// Left frosted cool-mist rail (#EBF1F8 -> #EFF4FA)
	gpFillRectGradient(g, 0, 0, sideW, h, argb(255, 235, 241, 248), argb(255, 241, 245, 251), 1)
	// Right airy clean canvas (#F7F9FC -> #F4F7FB)
	gpFillRectGradient(g, mainX, 0, mainW, h, argb(255, 247, 249, 252), argb(255, 243, 246, 251), 1)
	// Subtle vertical divider hairline between rail & main pane
	gpFillRectSolid(g, sideW-px(1), 0, px(1), h, argb(255, 219, 228, 240))

	// =========================================================================
	// LEFT FROSTED SIDEBAR RAIL
	// =========================================================================
	sPad := px(16)
	sInnerW := sideW - sPad*2

	// Brand Lockup (Transparent Flagship v3 Logo + Wordmark + Compact Pill)
	logoDim := px(38)
	drawPanelBrandLogo(memDC, sPad, px(18), logoDim)
	drawText(memDC, fontBrand, rgb(15, 23, 42), sPad+logoDim+px(10), px(15), sideW-sPad, px(39), "EvolvMem", dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	verChip := fmt.Sprintf("%s · %s", shortVersion(snap.Version), valueOrDash(snap.Channel))
	chipX := sPad + logoDim + px(10)
	chipW := measureTextWidth(memDC, fontSmall, verChip) + px(14)
	if chipW > sideW-chipX-sPad {
		chipW = sideW - chipX - sPad
	}
	gpFillRoundedRect(g, chipX, px(40), chipW, px(19), px(6), argb(255, 222, 232, 245))
	drawText(memDC, fontSmall, rgb(65, 85, 112), chipX, px(40), chipX+chipW, px(59), verChip, dtCenter|dtSingleLine|dtVCenter|dtEndEllipsis)

	// Floating Health & Memory KPI Card (Left Rail)
	cardTop := px(76)
	cardH := px(154)
	gpDrawElevatedCard(g, sPad, cardTop, sInnerW, cardH, px(14), argb(255, 255, 255, 255), argb(255, 218, 228, 242), 18)

	pillBg, pillFg, pillText, pillDot := overallPalette(snap)
	// Status badge pill (content-hugged balanced padding)
	statusPillW := measureTextWidth(memDC, fontBadge, pillText) + px(34)
	if statusPillW < px(74) {
		statusPillW = px(74)
	}
	gpFillRoundedRect(g, sPad+px(12), cardTop+px(12), statusPillW, px(26), px(13), pillBg)
	gpFillCircle(g, sPad+px(24), cardTop+px(25), px(7), pillDot)
	drawText(memDC, fontBadge, pillFg, sPad+px(32), cardTop+px(12), sPad+px(12)+statusPillW-px(8), cardTop+px(38), pillText, dtLeft|dtSingleLine|dtVCenter)

	// Latency chip on top-right of card
	latText := "探测中"
	latBg := argb(255, 241, 245, 249)
	latFg := rgb(100, 116, 139)
	if snap.Server.Checked {
		if snap.Server.Online {
			latText = fmt.Sprintf("%dms", snap.Server.LatencyMS)
			latBg = argb(255, 236, 253, 245)
			latFg = rgb(21, 128, 61)
		} else {
			latText = "离线"
			latBg = argb(255, 254, 242, 242)
			latFg = rgb(185, 28, 28)
		}
	}
	latW := px(56)
	gpFillRoundedRect(g, sPad+sInnerW-px(12)-latW, cardTop+px(14), latW, px(22), px(11), latBg)
	drawText(memDC, fontBadge, latFg, sPad+sInnerW-px(12)-latW, cardTop+px(14), sPad+sInnerW-px(12), cardTop+px(36), latText, dtCenter|dtSingleLine|dtVCenter)

	// Two Crisp KPI Sub-Tiles (Shared Memories + Archived Sessions)
	kpiY := cardTop + px(48)
	kpiGap := px(8)
	kpiW := (sInnerW - px(24) - kpiGap) / 2
	kpiH := px(66)
	memVal := "—"
	sessVal := "—"
	if snap.Server.Checked && snap.Server.Online {
		memVal = formatIntComma(snap.Server.ActiveMemories)
		sessVal = formatIntComma(snap.Server.SessionArchives)
	}
	gpFillRoundedRect(g, sPad+px(12), kpiY, kpiW, kpiH, px(10), argb(255, 242, 246, 253))
	drawText(memDC, fontKPI, rgb(29, 78, 216), sPad+px(12), kpiY+px(9), sPad+px(12)+kpiW, kpiY+px(37), memVal, dtCenter|dtSingleLine|dtVCenter|dtEndEllipsis)
	drawText(memDC, fontSmall, rgb(100, 116, 139), sPad+px(12), kpiY+px(39), sPad+px(12)+kpiW, kpiY+px(59), "共享记忆", dtCenter|dtSingleLine|dtVCenter)

	kpi2X := sPad + px(12) + kpiW + kpiGap
	gpFillRoundedRect(g, kpi2X, kpiY, kpiW, kpiH, px(10), argb(255, 243, 244, 254))
	drawText(memDC, fontKPI, rgb(67, 56, 202), kpi2X, kpiY+px(9), kpi2X+kpiW, kpiY+px(37), sessVal, dtCenter|dtSingleLine|dtVCenter|dtEndEllipsis)
	drawText(memDC, fontSmall, rgb(100, 116, 139), kpi2X, kpiY+px(39), kpi2X+kpiW, kpiY+px(59), "历史会话", dtCenter|dtSingleLine|dtVCenter)

	// Bottom micro-telemetry strip inside KPI card
	daemonLabel := "守护未运行"
	daemonDot := argb(255, 217, 119, 6)
	if snap.DaemonRunning {
		daemonLabel = "守护进程运行中"
		daemonDot = argb(255, 22, 163, 74)
	}
	backendName := strings.TrimSpace(snap.Server.Backend)
	if backendName != "" {
		daemonLabel = fmt.Sprintf("%s · %s", backendName, daemonLabel)
	}
	gpFillCircle(g, sPad+px(20), cardTop+cardH-px(18), px(6), daemonDot)
	drawText(memDC, fontSmall, rgb(71, 85, 105), sPad+px(29), cardTop+cardH-px(28), sPad+sInnerW-px(10), cardTop+cardH-px(8), daemonLabel, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	// Feishu-Style Interactive Navigation / Action List
	navTop := cardTop + cardH + px(18)
	drawText(memDC, fontSmall, rgb(100, 116, 139), sPad+px(8), navTop, sideW-sPad, navTop+px(18), "快捷操作", dtLeft|dtSingleLine|dtVCenter)

	pauseLabel := "暂停同步"
	pauseGlyph := "pause"
	pauseIconBg := argb(255, 254, 243, 199)
	pauseIconFg := argb(255, 180, 83, 9)
	if snap.Paused {
		pauseLabel = "恢复同步"
		pauseGlyph = "play"
		pauseIconBg = argb(255, 220, 252, 231)
		pauseIconFg = argb(255, 21, 128, 61)
	}
	refreshLabel := "刷新连接探测"
	if probing {
		refreshLabel = "正在探测…"
	}

	sideItems := []struct {
		id     uintptr
		label  string
		glyph  string
		iconBg uint32
		iconFg uint32
		right  string
	}{
		{idBtnRefresh, refreshLabel, "refresh", argb(255, 219, 234, 254), argb(255, 29, 78, 216), ""},
		{idBtnSyncNow, "立即同步会话", "sync", argb(255, 224, 231, 255), argb(255, 67, 56, 202), ""},
		{idBtnTogglePause, pauseLabel, pauseGlyph, pauseIconBg, pauseIconFg, ""},
		{idBtnOpenConsole, "打开 Web 控制台", "web", argb(255, 209, 250, 229), argb(255, 4, 120, 87), "↗"},
		{idBtnHidePanel, "隐藏到托盘", "hide", argb(255, 226, 232, 240), argb(255, 71, 85, 105), ""},
	}

	itemY := navTop + px(24)
	itemH := px(40)
	itemGap := px(5)
	for _, it := range sideItems {
		hovered := panelHoverID == it.id
		pressed := panelPressedID == it.id
		rowBg := uint32(0)
		if pressed {
			rowBg = argb(255, 219, 231, 247)
			gpFillRoundedRect(g, sPad, itemY, sInnerW, itemH, px(10), rowBg)
		} else if hovered {
			rowBg = argb(255, 255, 255, 255)
			gpDrawElevatedCard(g, sPad, itemY, sInnerW, itemH, px(10), rowBg, argb(255, 214, 225, 240), 14)
		}
		// Crisp rounded-square mini icon badge (Feishu signature detail!)
		icSize := px(26)
		icX := sPad + px(8)
		icY := itemY + (itemH-icSize)/2
		gpFillRoundedRect(g, icX, icY, icSize, icSize, px(8), it.iconBg)
		drawGlyphIcon(g, it.glyph, icX+icSize/2, icY+icSize/2, px(13), it.iconFg, it.iconBg)

		txtCol := rgb(30, 41, 59)
		if hovered || pressed {
			txtCol = rgb(15, 23, 42)
		}
		drawText(memDC, fontBold, txtCol, icX+icSize+px(10), itemY, sPad+sInnerW-px(24), itemY+itemH, it.label, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
		if it.right != "" {
			drawText(memDC, fontSmall, rgb(100, 116, 139), sPad+sInnerW-px(24), itemY, sPad+sInnerW-px(10), itemY+itemH, it.right, dtRight|dtSingleLine|dtVCenter)
		}
		registerHit(it.id, sPad, itemY, sPad+sInnerW, itemY+itemH)
		itemY += itemH + itemGap
	}

	// Bottom Frosted Floating Security Pill Card (Echoing Feishu bottom card!)
	footCardH := px(54)
	footCardY := h - px(16) - footCardH
	gpDrawElevatedCard(g, sPad, footCardY, sInnerW, footCardH, px(12), argb(245, 255, 255, 255), argb(255, 218, 228, 242), 14)
	credDot := argb(255, 220, 38, 38)
	credMsg := "安全凭据缺失"
	if snap.HasToken {
		credDot = argb(255, 22, 163, 74)
		credMsg = "安全凭据已保存"
	}
	gpFillCircle(g, sPad+px(16), footCardY+px(18), px(7), credDot)
	drawText(memDC, fontBadge, rgb(30, 41, 59), sPad+px(26), footCardY+px(8), sPad+sInnerW-px(10), footCardY+px(28), credMsg, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	devLine := "设备: " + valueOrDash(snap.DeviceID)
	drawText(memDC, fontMono, rgb(100, 116, 139), sPad+px(12), footCardY+px(29), sPad+sInnerW-px(10), footCardY+px(47), devLine, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	// =========================================================================
	// RIGHT MAIN CONTENT PANE
	// =========================================================================
	mPad := px(24)
	cX := mainX + mPad
	cW := mainW - mPad*2

	// Top Page Header + Primary Cobalt CTA Button
	ctaW := px(136)
	ctaH := px(36)
	ctaX := cX + cW - ctaW
	ctaY := px(20)

	drawText(memDC, fontTitle, rgb(15, 23, 42), cX, px(14), ctaX-px(14), px(40), "连接与 Agent MCP 状态", dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	drawText(memDC, fontSmall, rgb(100, 116, 139), cX, px(41), ctaX-px(14), px(60), "实时监控服务端连通性、后台同步状态与多智能体记忆接入", dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	// Primary Cobalt Pill CTA: "一键接入全部"
	ctaHover := panelHoverID == idBtnSetupAll
	ctaPress := panelPressedID == idBtnSetupAll
	ctaTopCol := argb(255, 37, 99, 235)
	ctaBotCol := argb(255, 29, 78, 216)
	if ctaPress {
		ctaTopCol = argb(255, 30, 64, 175)
		ctaBotCol = argb(255, 30, 58, 138)
	} else if ctaHover {
		ctaTopCol = argb(255, 29, 78, 216)
		ctaBotCol = argb(255, 30, 64, 175)
	}
	// Soft blue elevation shadow under primary CTA
	gpFillRoundedRect(g, ctaX, ctaY+px(3), ctaW, ctaH, px(10), argb(42, 37, 99, 235))
	gpFillRoundedRectGradient(g, ctaX, ctaY, ctaW, ctaH, px(9), ctaTopCol, ctaBotCol, 1)
	drawGlyphIcon(g, "spark", ctaX+px(20), ctaY+ctaH/2, px(12), argb(255, 255, 255, 255), ctaTopCol)
	drawText(memDC, fontBold, rgb(255, 255, 255), ctaX+px(30), ctaY, ctaX+ctaW-px(10), ctaY+ctaH, "一键接入全部", dtCenter|dtSingleLine|dtVCenter)
	registerHit(idBtnSetupAll, ctaX, ctaY, ctaX+ctaW, ctaY+ctaH)

	// -------------------------------------------------------------------------
	// CARD 1: Server & Sync Telemetry Card
	// -------------------------------------------------------------------------
	c1Y := px(76)
	c1H := px(114)
	if len(snap.ErrorCodes) > 0 {
		c1H = px(136)
	}
	gpDrawElevatedCard(g, cX, c1Y, cW, c1H, px(14), argb(255, 255, 255, 255), argb(255, 224, 232, 243), 16)

	// Card 1 Top Status Row
	srvDotCol := argb(255, 148, 163, 184)
	srvHaloCol := argb(45, 148, 163, 184)
	srvTxtCol := rgb(71, 85, 105)
	srvHeadline := "正在探测服务端连通性…"
	if snap.Server.Checked {
		if snap.Server.Online {
			srvDotCol = argb(255, 22, 163, 74)
			srvHaloCol = argb(42, 22, 163, 74)
			srvTxtCol = rgb(21, 128, 61)
			srvHeadline = fmt.Sprintf("服务端已连通 · %s", valueOrDash(snap.Server.Endpoint))
		} else {
			srvDotCol = argb(255, 220, 38, 38)
			srvHaloCol = argb(42, 220, 38, 38)
			srvTxtCol = rgb(185, 28, 28)
			srvHeadline = "服务端未连通：" + snap.Server.Error
		}
	} else if probing {
		srvDotCol = argb(255, 217, 119, 6)
		srvHaloCol = argb(45, 217, 119, 6)
		srvTxtCol = rgb(180, 83, 9)
	}
	gpFillCircle(g, cX+px(22), c1Y+px(26), px(16), srvHaloCol)
	gpFillCircle(g, cX+px(22), c1Y+px(26), px(8), srvDotCol)
	drawText(memDC, fontSection, srvTxtCol, cX+px(36), c1Y+px(14), cX+cW-px(110), c1Y+px(38), srvHeadline, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	protoTag := "TLS 加密通道"
	protoBg := argb(255, 239, 246, 255)
	protoFg := rgb(29, 78, 216)
	if !strings.HasPrefix(strings.ToLower(strings.TrimSpace(snap.Server.Endpoint)), "https://") {
		protoTag = "内网 MCP 通道"
		protoBg = argb(255, 241, 245, 249)
		protoFg = rgb(71, 85, 105)
	}
	ptW := px(92)
	gpFillRoundedRect(g, cX+cW-px(14)-ptW, c1Y+px(15), ptW, px(22), px(11), protoBg)
	drawText(memDC, fontBadge, protoFg, cX+cW-px(14)-ptW, c1Y+px(15), cX+cW-px(14), c1Y+px(37), protoTag, dtCenter|dtSingleLine|dtVCenter)

	// Hairline inside Card 1
	gpFillRectSolid(g, cX+px(16), c1Y+px(49), cW-px(32), px(1), argb(255, 238, 242, 248))

	// Clean 3-Column Telemetry Grid (Zero '|' pipes!)
	gridY := c1Y + px(58)
	col1W := (cW - px(32)) * 46 / 100
	col2W := (cW - px(32)) * 27 / 100
	col3W := (cW - px(32)) - col1W - col2W
	col1X := cX + px(16)
	col2X := col1X + col1W
	col3X := col2X + col2W

	drawText(memDC, fontSmall, rgb(148, 163, 184), col1X, gridY, col1X+col1W-px(10), gridY+px(18), "账号标识", dtLeft|dtSingleLine|dtVCenter)
	drawText(memDC, fontMono, rgb(30, 41, 59), col1X, gridY+px(20), col1X+col1W-px(12), gridY+px(40), valueOrDash(snap.ExpectedUser), dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	drawText(memDC, fontSmall, rgb(148, 163, 184), col2X, gridY, col2X+col2W-px(8), gridY+px(18), "最近心跳", dtLeft|dtSingleLine|dtVCenter)
	drawText(memDC, fontBody, rgb(30, 41, 59), col2X, gridY+px(20), col2X+col2W-px(8), gridY+px(40), shortLocalTime(snap.LastHeartbeatUTC), dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	drawText(memDC, fontSmall, rgb(148, 163, 184), col3X, gridY, col3X+col3W, gridY+px(18), "最近同步", dtLeft|dtSingleLine|dtVCenter)
	drawText(memDC, fontBody, rgb(30, 41, 59), col3X, gridY+px(20), col3X+col3W, gridY+px(40), shortLocalTime(snap.LastSyncOKUTC), dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	if len(snap.ErrorCodes) > 0 {
		errY := c1Y + px(106)
		gpFillRoundedRect(g, cX+px(14), errY, cW-px(28), px(22), px(6), argb(255, 254, 242, 242))
		errLine := "异常提示：" + strings.Join(snap.ErrorCodes, " · ")
		drawText(memDC, fontSmall, rgb(185, 28, 28), cX+px(22), errY, cX+cW-px(22), errY+px(22), errLine, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	}

	// -------------------------------------------------------------------------
	// CARD 2: AI Agent MCP & Hooks Management Card
	// -------------------------------------------------------------------------
	toastH := px(34)
	toastY := h - px(16) - toastH
	c2Y := c1Y + c1H + px(14)
	c2H := toastY - px(12) - c2Y
	gpDrawElevatedCard(g, cX, c2Y, cW, c2H, px(14), argb(255, 255, 255, 255), argb(255, 224, 232, 243), 16)

	// Card 2 Header
	connectedCnt := 0
	for _, ag := range snap.Agents {
		if ag.State == "connected" || ag.State == "configured" {
			connectedCnt++
		}
	}
	hdrTitle := "AI Agent 接入管理"
	hdrW := measureTextWidth(memDC, fontSection, hdrTitle)
	drawText(memDC, fontSection, rgb(15, 23, 42), cX+px(18), c2Y+px(14), cX+px(22)+hdrW, c2Y+px(38), hdrTitle, dtLeft|dtSingleLine|dtVCenter)
	cntLabel := fmt.Sprintf("已配置 %d / %d", connectedCnt, len(snap.Agents))
	cntW := measureTextWidth(memDC, fontBadge, cntLabel) + px(18)
	cntX := cX + px(18) + hdrW + px(12)
	gpFillRoundedRect(g, cntX, c2Y+px(16), cntW, px(21), px(10), argb(255, 238, 244, 255))
	drawText(memDC, fontBadge, rgb(37, 99, 235), cntX, c2Y+px(16), cntX+cntW, c2Y+px(37), cntLabel, dtCenter|dtSingleLine|dtVCenter)

	drawText(memDC, fontSmall, rgb(148, 163, 184), cntX+cntW+px(12), c2Y+px(15), cX+cW-px(18), c2Y+px(37), "点击右侧按钮一键接入或更新配置", dtRight|dtSingleLine|dtVCenter)

	// Subtle divider under Card 2 header
	gpFillRectSolid(g, cX+px(16), c2Y+px(46), cW-px(32), px(1), argb(255, 238, 242, 248))

	// Agent Rows (5 spacious Feishu-style list rows!)
	listTop := c2Y + px(54)
	listAvailH := c2H - px(62)
	nAgents := len(snap.Agents)
	if nAgents > 5 {
		nAgents = 5
	}
	rowH := px(58)
	if nAgents > 0 && listAvailH/int32(nAgents) < rowH {
		rowH = listAvailH / int32(nAgents)
	}
	btnW := px(84)
	btnH := px(30)

	for i := 0; i < nAgents; i++ {
		ag := snap.Agents[i]
		ry := listTop + int32(i)*rowH
		rowX := cX + px(10)
		rowW := cW - px(20)
		btnID := uintptr(idBtnAgentBase + i)

		// Soft rounded row highlight on hover (Feishu signature interaction!)
		if panelHoverRow == i || panelHoverID == btnID {
			gpFillRoundedRect(g, rowX, ry+px(2), rowW, rowH-px(4), px(10), argb(255, 244, 247, 253))
		} else if i > 0 {
			gpFillRectSolid(g, cX+px(62), ry, cW-px(80), px(1), argb(255, 242, 245, 250))
		}

		// Colored Rounded-Square Agent App Icon Tile (Feishu-style colorful app mark!)
		tileDim := px(34)
		tileX := rowX + px(10)
		tileY := ry + (rowH-tileDim)/2
		tileBg1, tileBg2, monogram := agentAppBadgeStyle(ag.AgentKey, ag.Name)
		gpFillRoundedRectGradient(g, tileX, tileY, tileDim, tileDim, px(9), tileBg1, tileBg2, 2)
		monoFont := fontSection
		if len(monogram) > 1 {
			monoFont = fontBadge
		}
		drawText(memDC, monoFont, rgb(255, 255, 255), tileX, tileY, tileX+tileDim, tileY+tileDim, monogram, dtCenter|dtSingleLine|dtVCenter)

		// Tiny live status dot anchored to bottom-right of app icon tile
		dotCol, badgeBg, badgeFg, badgeTxt := agentFluentPalette(ag.State)
		gpFillCircle(g, tileX+tileDim-px(2), tileY+tileDim-px(2), px(11), argb(255, 255, 255, 255))
		gpFillCircle(g, tileX+tileDim-px(2), tileY+tileDim-px(2), px(7), dotCol)

		// Right-side Modern Fluent Action Pill Button
		bx := rowX + rowW - px(10) - btnW
		by := ry + (rowH-btnH)/2
		bHovered := panelHoverID == btnID
		bPressed := panelPressedID == btnID

		btnLabel := "一键接入"
		bFill, bBorder, bTxt := argb(255, 239, 246, 255), argb(255, 191, 219, 254), rgb(29, 78, 216)
		if bPressed {
			bFill, bBorder, bTxt = argb(255, 30, 64, 175), 0, rgb(255, 255, 255)
		} else if bHovered {
			bFill, bBorder, bTxt = argb(255, 37, 99, 235), 0, rgb(255, 255, 255)
		}
		switch ag.State {
		case "warning":
			btnLabel = "立即修复"
			bFill, bBorder, bTxt = argb(255, 254, 242, 242), argb(255, 254, 202, 202), rgb(185, 28, 28)
			if bPressed {
				bFill, bBorder, bTxt = argb(255, 185, 28, 28), 0, rgb(255, 255, 255)
			} else if bHovered {
				bFill, bBorder, bTxt = argb(255, 220, 38, 38), 0, rgb(255, 255, 255)
			}
		case "connected", "configured":
			btnLabel = "更新配置"
			bFill, bBorder, bTxt = argb(255, 255, 255, 255), argb(255, 206, 217, 232), rgb(51, 65, 85)
			if bPressed {
				bFill, bBorder, bTxt = argb(255, 226, 232, 240), argb(255, 148, 163, 184), rgb(15, 23, 42)
			} else if bHovered {
				bFill, bBorder, bTxt = argb(255, 241, 245, 252), argb(255, 148, 163, 184), rgb(15, 23, 42)
			}
		}
		gpDrawBorderedPill(g, bx, by, btnW, btnH, px(8), bFill, bBorder)
		drawText(memDC, fontBadge, bTxt, bx, by, bx+btnW, by+btnH, btnLabel, dtCenter|dtSingleLine|dtVCenter)
		registerHit(btnID, bx, by, bx+btnW, by+btnH)

		// Middle Two-Line Typography
		textL := tileX + tileDim + px(12)
		textR := bx - px(14)

		// Line 1: Bold Name + Soft Status Pill + Compact MCP/Hooks Meta
		nameW := measureTextWidth(memDC, fontBold, ag.Name)
		if nameW > px(120) {
			nameW = px(120)
		}
		line1Y := ry + px(8)
		drawText(memDC, fontBold, rgb(15, 23, 42), textL, line1Y, textL+nameW+px(4), line1Y+px(20), ag.Name, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

		pillX := textL + nameW + px(10)
		pillW := measureTextWidth(memDC, fontBadge, badgeTxt) + px(16)
		if pillW < px(54) {
			pillW = px(54)
		}
		gpFillRoundedRect(g, pillX, line1Y+px(1), pillW, px(19), px(9), badgeBg)
		drawText(memDC, fontBadge, badgeFg, pillX, line1Y+px(1), pillX+pillW, line1Y+px(20), badgeTxt, dtCenter|dtSingleLine|dtVCenter)

		modeLabel := "未配置"
		if ag.Configured {
			modeLabel = ag.MCPMode
		}
		metaTag := fmt.Sprintf("MCP: %s · Hooks: %s", modeLabel, ag.HooksStatus)
		metaX := pillX + pillW + px(10)
		if metaX < textR-px(60) {
			drawText(memDC, fontSmall, rgb(148, 163, 184), metaX, line1Y+px(1), textR, line1Y+px(20), metaTag, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
		}

		// Line 2: Clean Summary Line
		line2Y := ry + px(30)
		drawText(memDC, fontBody, rgb(100, 116, 139), textL, line2Y, textR, line2Y+px(20), ag.Summary, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	}

	// -------------------------------------------------------------------------
	// BOTTOM FLOATING STATUS TOAST STRIP
	// -------------------------------------------------------------------------
	gpDrawElevatedCard(g, cX, toastY, cW, toastH, px(10), argb(255, 255, 255, 255), argb(255, 224, 232, 243), 10)
	toastDot := argb(255, 22, 163, 74)
	if probing {
		toastDot = argb(255, 37, 99, 235)
		feedback = "正在探测服务端连通性与各 Agent MCP 进程…"
	} else if feedback == "" {
		feedback = "一切就绪 · 状态每 30 秒自动刷新"
	}
	gpFillCircle(g, cX+px(16), toastY+toastH/2, px(7), toastDot)
	drawText(memDC, fontSmall, rgb(51, 65, 85), cX+px(27), toastY, cX+cW-px(172), toastY+toastH, feedback, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	drawText(memDC, fontSmall, rgb(148, 163, 184), cX+cW-px(168), toastY, cX+cW-px(14), toastY+toastH, "点 [×] 最小化至托盘", dtRight|dtSingleLine|dtVCenter)

	_, _, _ = procBitBlt.Call(hdc, 0, 0, uintptr(w), uintptr(h), memDC, 0, 0, 0x00CC0020) // SRCCOPY
}

func overallPalette(snap status.DashboardSnapshot) (bg uint32, fg uintptr, txt string, dot uint32) {
	if snap.Paused {
		return argb(255, 254, 249, 195), rgb(161, 98, 7), "已暂停", argb(255, 217, 119, 6)
	}
	if !snap.HasConfig {
		return argb(255, 254, 226, 226), rgb(185, 28, 28), "未接入", argb(255, 220, 38, 38)
	}
	if snap.Server.Checked && !snap.Server.Online {
		return argb(255, 254, 226, 226), rgb(185, 28, 28), "连接异常", argb(255, 220, 38, 38)
	}
	if snap.Health == "error" || !snap.HasToken {
		return argb(255, 254, 226, 226), rgb(185, 28, 28), "存在故障", argb(255, 220, 38, 38)
	}
	if !snap.DaemonRunning || snap.Health == "warning" || snap.Health == "starting" {
		return argb(255, 254, 243, 199), rgb(180, 83, 9), "注意检查", argb(255, 217, 119, 6)
	}
	return argb(255, 220, 252, 231), rgb(21, 128, 61), "运行正常", argb(255, 22, 163, 74)
}

func agentFluentPalette(state string) (dot, bg uint32, fg uintptr, label string) {
	switch state {
	case "connected":
		return argb(255, 22, 163, 74), argb(255, 220, 252, 231), rgb(21, 128, 61), "已连接"
	case "configured":
		return argb(255, 217, 119, 6), argb(255, 254, 243, 199), rgb(180, 83, 9), "待重启"
	case "warning":
		return argb(255, 220, 38, 38), argb(255, 254, 226, 226), rgb(185, 28, 28), "需修复"
	default:
		return argb(255, 148, 163, 184), argb(255, 241, 245, 249), rgb(100, 116, 139), "未接入"
	}
}

func agentAppBadgeStyle(key, name string) (col1, col2 uint32, monogram string) {
	switch strings.ToLower(strings.TrimSpace(key)) {
	case "antigravity":
		return argb(255, 37, 99, 235), argb(255, 79, 70, 229), "A"
	case "codex":
		return argb(255, 30, 41, 59), argb(255, 51, 65, 85), "CX"
	case "claude":
		return argb(255, 217, 119, 6), argb(255, 234, 88, 12), "CL"
	case "dsh":
		return argb(255, 79, 70, 229), argb(255, 14, 165, 233), "DS"
	case "kimi":
		return argb(255, 8, 145, 178), argb(255, 37, 99, 235), "KM"
	default:
		m := "AI"
		if len(name) > 0 {
			m = strings.ToUpper(name[:1])
		}
		return argb(255, 71, 85, 105), argb(255, 100, 116, 139), m
	}
}

func valueOrDash(s string) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return "暂无"
	}
	return s
}

func measureTextWidth(hdc, font uintptr, text string) int32 {
	if font != 0 {
		oldF, _, _ := procSelectObject.Call(hdc, font)
		defer procSelectObject.Call(hdc, oldF)
	}
	var rc rect
	u16, _ := syscall.UTF16FromString(text)
	_, _, _ = procDrawTextW.Call(hdc, uintptr(unsafe.Pointer(&u16[0])), uintptr(^uintptr(0)), uintptr(unsafe.Pointer(&rc)), dtSingleLine|dtCalcRect)
	return rc.Right - rc.Left
}

func drawText(hdc, font, color uintptr, l, t, r, b int32, text string, flags uintptr) {
	if font != 0 {
		oldF, _, _ := procSelectObject.Call(hdc, font)
		defer procSelectObject.Call(hdc, oldF)
	}
	_, _, _ = procSetTextColor.Call(hdc, color)
	rc := rect{Left: l, Top: t, Right: r, Bottom: b}
	u16, _ := syscall.UTF16FromString(text)
	_, _, _ = procDrawTextW.Call(hdc, uintptr(unsafe.Pointer(&u16[0])), uintptr(^uintptr(0)), uintptr(unsafe.Pointer(&rc)), flags)
}

func isPanelVisible() bool {
	if panelHwnd == 0 {
		return false
	}
	ret, _, _ := procIsWindowVisible.Call(panelHwnd)
	return ret != 0
}

func mouseXY(lParam uintptr) (int32, int32) {
	x := int32(int16(lParam & 0xFFFF))
	y := int32(int16((lParam >> 16) & 0xFFFF))
	return x, y
}

func hitTestAgentRow(hwnd uintptr, x, y int32) int {
	var rc rect
	_, _, _ = procGetClientRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
	sideW := px(244)
	mPad := px(24)
	cX := sideW + mPad
	cW := rc.Right - sideW - mPad*2
	if x < cX+px(10) || x > cX+cW-px(10) {
		return -1
	}
	dashMu.Lock()
	hasErr := len(dashSnap.ErrorCodes) > 0
	nAgents := len(dashSnap.Agents)
	dashMu.Unlock()
	if nAgents > 5 {
		nAgents = 5
	}
	if nAgents == 0 {
		return -1
	}
	c1H := px(114)
	if hasErr {
		c1H = px(136)
	}
	c2Y := px(76) + c1H + px(14)
	toastY := rc.Bottom - px(16) - px(34)
	c2H := toastY - px(12) - c2Y
	listTop := c2Y + px(54)
	rowH := px(58)
	if (c2H-px(62))/int32(nAgents) < rowH {
		rowH = (c2H - px(62)) / int32(nAgents)
	}
	if y < listTop || y >= listTop+rowH*int32(nAgents) {
		return -1
	}
	return int((y - listTop) / rowH)
}

func dispatchPanelAction(hwnd, cmdID uintptr) {
	switch {
	case cmdID == idBtnRefresh:
		triggerAsyncProbe()
	case cmdID == idBtnSetupAll:
		setupAllAgentsAsync()
	case cmdID == idBtnSyncNow:
		bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
		dashMu.Lock()
		dashFeedback = "正在触发立即同步…"
		dashMu.Unlock()
		_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		go func() {
			cmd := exec.Command(bootExe, "sync-now")
			cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000, HideWindow: true}
			_ = cmd.Run()
			triggerAsyncProbe()
		}()
	case cmdID == idBtnTogglePause:
		handleMenuCommand(idMenuPause)
		refreshLocalSnapshot(false)
	case cmdID == idBtnOpenConsole:
		handleMenuCommand(idMenuConsole)
	case cmdID == idBtnHidePanel:
		_, _, _ = procShowWindow.Call(hwnd, swHide)
	case cmdID >= idBtnAgentBase && cmdID < idBtnAgentBase+uintptr(len(agentOrderKeys)):
		idx := int(cmdID - idBtnAgentBase)
		key := agentOrderKeys[idx]
		dashMu.Lock()
		if idx < len(dashSnap.Agents) && dashSnap.Agents[idx].AgentKey != "" {
			key = dashSnap.Agents[idx].AgentKey
		}
		dashMu.Unlock()
		setupAgentAsync(key)
	}
}

func panelWndProc(hwnd uintptr, umsg uint32, wParam, lParam uintptr) uintptr {
	switch umsg {
	case wmCreate:
		return 0
	case wmEraseBkgnd:
		return 1
	case wmPaint:
		paintPanel(hwnd)
		return 0
	case wmSetCursor:
		if (lParam & 0xFFFF) == 1 { // HTCLIENT
			if panelHoverID != 0 && cursorHand != 0 {
				_, _, _ = procSetCursor.Call(cursorHand)
				return 1
			}
			if cursorArrow != 0 {
				_, _, _ = procSetCursor.Call(cursorArrow)
				return 1
			}
		}
	case wmMouseMove:
		if !panelTrackLeave {
			tme := trackMouseEventStruct{
				CbSize:    uint32(unsafe.Sizeof(trackMouseEventStruct{})),
				DwFlags:   tmeLeave,
				HwndTrack: hwnd,
			}
			_, _, _ = procTrackMouseEvent.Call(uintptr(unsafe.Pointer(&tme)))
			panelTrackLeave = true
		}
		mx, my := mouseXY(lParam)
		hit := hitTestZones(mx, my)
		row := hitTestAgentRow(hwnd, mx, my)
		if hit != panelHoverID || row != panelHoverRow {
			panelHoverID = hit
			panelHoverRow = row
			_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		}
		return 0
	case wmMouseLeave:
		panelTrackLeave = false
		if panelHoverID != 0 || panelPressedID != 0 || panelHoverRow != -1 {
			panelHoverID = 0
			panelPressedID = 0
			panelHoverRow = -1
			_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		}
		return 0
	case wmLButtonDown:
		mx, my := mouseXY(lParam)
		hit := hitTestZones(mx, my)
		if hit != 0 {
			panelPressedID = hit
			_, _, _ = procSetCapture.Call(hwnd)
			_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		}
		return 0
	case wmLButtonUp:
		if panelPressedID != 0 {
			pressed := panelPressedID
			panelPressedID = 0
			_, _, _ = procReleaseCapture.Call()
			mx, my := mouseXY(lParam)
			_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
			if hitTestZones(mx, my) == pressed {
				dispatchPanelAction(hwnd, pressed)
			}
		}
		return 0
	case wmDashUpdated:
		refreshLocalSnapshot(false)
		return 0
	case wmShowDashboard:
		showDashboardWindow()
		return 0
	case wmClose:
		_, _, _ = procShowWindow.Call(hwnd, swHide)
		return 0
	case wmCommand:
		dispatchPanelAction(hwnd, wParam&0xffff)
		return 0
	}
	ret, _, _ := procDefWindowProcW.Call(hwnd, uintptr(umsg), wParam, lParam)
	return ret
}
