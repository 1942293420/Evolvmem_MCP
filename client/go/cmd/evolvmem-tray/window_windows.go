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

var panelClassName = "EvolvMemTrayPanelClass"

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
	panelFocusID    uintptr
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
	fontTitle = makeNamedFont("Microsoft YaHei UI", 23, 650)
	fontKPI = makeNamedFont("Segoe UI", 21, 600)
	fontSection = makeNamedFont("Microsoft YaHei UI", 16, 700)
	fontBold = makeNamedFont("Microsoft YaHei UI", 13, 600)
	fontBody = makeNamedFont("Microsoft YaHei UI", 12, 400)
	fontSmall = makeNamedFont("Microsoft YaHei UI", 12, 400)
	fontBadge = makeNamedFont("Microsoft YaHei UI", 11, 600)
	fontMono = makeNamedFont("Consolas", 13, 400)
	cursorArrow, _, _ = procLoadCursorW.Call(0, idcArrow)
	cursorHand, _, _ = procLoadCursorW.Call(0, idcHand)
}

func destroyPanelFonts() {
	disposeSky()
	for _, f := range []uintptr{fontBrand, fontTitle, fontKPI, fontSection, fontBold, fontBody, fontSmall, fontBadge, fontMono} {
		if f != 0 {
			_, _, _ = procDeleteObject.Call(f)
		}
	}
	fontBrand, fontTitle, fontKPI, fontSection, fontBold, fontBody, fontSmall, fontBadge, fontMono = 0, 0, 0, 0, 0, 0, 0, 0, 0
}

func createPanelWindow() uintptr {
	panelDPI = fitDashboard(measureDPIScale())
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
	clientRc := rect{Left: 0, Top: 0, Right: px(960), Bottom: px(664)}
	_, _, _ = procAdjustWindowRectEx.Call(uintptr(unsafe.Pointer(&clientRc)), style, 0, 0)
	winW := clientRc.Right - clientRc.Left
	winH := clientRc.Bottom - clientRc.Top

	scrW, _, _ := procGetSystemMetrics.Call(0)
	scrH, _, _ := procGetSystemMetrics.Call(1)
	if int32(scrW) > 0 && winW > int32(scrW)-px(32) {
		winW = int32(scrW) - px(32)
	}
	if int32(scrH) > 0 && winH > int32(scrH)-px(42) {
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
	fullIDs = false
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
	trayCls, _ := syscall.UTF16PtrFromString(trayClassName)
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
		if !panelBusy && (!keepFeedback || strings.TrimSpace(dashFeedback) == "") {
			dashFeedback = "最近探测  " + time.Now().Format("15:04:05")
		}
		dashMu.Unlock()

		if panelHwnd != 0 {
			_, _, _ = procPostMessageW.Call(panelHwnd, wmDashUpdated, 0, 0)
		}
	}()
}

func setupAgentAsync(agentKey string) {
	dashMu.Lock()
	if panelBusy {
		dashMu.Unlock()
		return
	}
	panelBusy = true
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
		panelBusy = false
		dashMu.Unlock()
		if panelHwnd != 0 {
			_, _, _ = procPostMessageW.Call(panelHwnd, wmDashUpdated, 0, 0)
		}
		triggerAsyncProbeWithKeep(true)
	}()
}

func setupAllAgentsAsync() {
	dashMu.Lock()
	if panelBusy {
		dashMu.Unlock()
		return
	}
	panelBusy = true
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
		panelBusy = false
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
	if r <= l || b <= t || text == "" {
		return
	}
	text = strings.ReplaceAll(text, "\x00", "")
	if font != 0 {
		oldF, _, _ := procSelectObject.Call(hdc, font)
		defer procSelectObject.Call(hdc, oldF)
	}
	_, _, _ = procSetTextColor.Call(hdc, color)
	rc := rect{Left: l, Top: t, Right: r, Bottom: b}
	u16, _ := syscall.UTF16FromString(text)
	_, _, _ = procDrawTextW.Call(hdc, uintptr(unsafe.Pointer(&u16[0])), uintptr(^uintptr(0)), uintptr(unsafe.Pointer(&rc)), flags|0x800)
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

func dispatchPanelAction(hwnd, cmdID uintptr) {
	if navigatePanel(hwnd, cmdID) {
		return
	}
	if cmdID == idBtnSetupAll || (cmdID >= idBtnAgentBase && cmdID < idBtnAgentBase+5) {
		if !confirmSetup(hwnd, cmdID) {
			return
		}
	}
	switch {
	case cmdID == idBtnRefresh:
		triggerAsyncProbe()
	case cmdID == idBtnSetupAll:
		setupAllAgentsAsync()
	case cmdID == idBtnSyncNow:
		bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
		dashMu.Lock()
		if panelBusy {
			dashMu.Unlock()
			return
		}
		panelBusy = true
		dashFeedback = "正在请求同步…"
		dashMu.Unlock()
		_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		go func() {
			cmd := exec.Command(bootExe, "sync-now")
			cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000, HideWindow: true}
			err := cmd.Run()
			dashMu.Lock()
			panelBusy = false
			dashFeedback = "同步请求已发送，请查看最近同步时间"
			if err != nil {
				dashFeedback = "同步请求失败，请在连接详情中检查后台状态"
			}
			dashMu.Unlock()
			procPostMessageW.Call(hwnd, wmDashUpdated, 0, 0)
			triggerAsyncProbeWithKeep(true)
		}()
	case cmdID == idBtnTogglePause:
		handleMenuCommand(idMenuPause)
		refreshLocalSnapshot(false)
	case cmdID == idBtnOpenConsole:
		handleMenuCommand(idMenuConsole)
	case cmdID == idBtnHidePanel:
		fullIDs = false
		hideDashboard(hwnd)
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
		if hit != panelHoverID {
			panelHoverID = hit
			_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		}
		return 0
	case wmMouseLeave:
		panelTrackLeave = false
		if panelHoverID != 0 || panelPressedID != 0 {
			panelHoverID = 0
			panelPressedID = 0
			_, _, _ = procInvalidateRect.Call(hwnd, 0, 0)
		}
		return 0
	case 0x100: // WM_KEYDOWN
		if panelKey(hwnd, wParam) {
			return 0
		}
	case wmLButtonDown:
		panelFocusID = 0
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
		fullIDs = false
		dashMu.Lock()
		busy := panelBusy
		dashMu.Unlock()
		if standalone() && !busy {
			handleMenuCommand(idMenuExit)
		} else {
			hideDashboard(hwnd)
		}
		return 0
	case wmCommand:
		dispatchPanelAction(hwnd, wParam&0xffff)
		return 0
	}
	ret, _, _ := procDefWindowProcW.Call(hwnd, uintptr(umsg), wParam, lParam)
	return ret
}
