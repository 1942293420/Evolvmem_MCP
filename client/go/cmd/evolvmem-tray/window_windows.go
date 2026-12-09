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
	panelTitleText = "EvolvMem 客户端 · 连接与 Agent MCP 状态"

	wmCreate      = 0x0001
	wmClose       = 0x0010
	wmPaint       = 0x000F
	wmEraseBkgnd  = 0x0014
	wmSetFont     = 0x0030
	wmDashUpdated = 0x8000 + 3

	wsOverlapped   = 0x00000000
	wsCaption      = 0x00C00000
	wsSysMenu      = 0x00080000
	wsMinimizeBox  = 0x00020000
	wsClipChildren = 0x02000000
	wsVisible      = 0x10000000
	wsChild        = 0x40000000
	wsTabStop      = 0x00010000
	bsPushButton   = 0x00000000
	bsDefButton    = 0x00000001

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
	dtSingleLine  = 0x00000020
	dtVCenter     = 0x00000004
	dtEndEllipsis = 0x00008000
)

var (
	procSetProcessDpiAwarenessContext = user32.NewProc("SetProcessDpiAwarenessContext")
	procSetProcessDPIAware            = user32.NewProc("SetProcessDPIAware")
	procGetModuleHandleW              = kernel32.NewProc("GetModuleHandleW")
	procShowWindow                    = user32.NewProc("ShowWindow")
	procIsWindowVisible         = user32.NewProc("IsWindowVisible")
	procFindWindowW             = user32.NewProc("FindWindowW")
	procPostMessageW            = user32.NewProc("PostMessageW")
	procInvalidateRect          = user32.NewProc("InvalidateRect")
	procBeginPaint              = user32.NewProc("BeginPaint")
	procEndPaint                = user32.NewProc("EndPaint")
	procGetClientRect           = user32.NewProc("GetClientRect")
	procGetSystemMetrics        = user32.NewProc("GetSystemMetrics")
	procFillRect                = user32.NewProc("FillRect")
	procDrawTextW               = user32.NewProc("DrawTextW")
	procSendMessageW            = user32.NewProc("SendMessageW")
	procSetWindowTextW          = user32.NewProc("SetWindowTextW")
	procGetDC                   = user32.NewProc("GetDC")
	procReleaseDC               = user32.NewProc("ReleaseDC")
	procLoadCursorW             = user32.NewProc("LoadCursorW")
	procCreateCompatibleDC      = gdi32.NewProc("CreateCompatibleDC")
	procCreateCompatibleBitmap  = gdi32.NewProc("CreateCompatibleBitmap")
	procDeleteDC                = gdi32.NewProc("DeleteDC")
	procBitBlt                  = gdi32.NewProc("BitBlt")
	procSelectObject            = gdi32.NewProc("SelectObject")
	procCreateSolidBrush        = gdi32.NewProc("CreateSolidBrush")
	procCreatePen               = gdi32.NewProc("CreatePen")
	procCreateFontW             = gdi32.NewProc("CreateFontW")
	procRoundRect               = gdi32.NewProc("RoundRect")
	procEllipse                 = gdi32.NewProc("Ellipse")
	procSetBkMode               = gdi32.NewProc("SetBkMode")
	procSetTextColor            = gdi32.NewProc("SetTextColor")
	procGetDeviceCaps           = gdi32.NewProc("GetDeviceCaps")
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

var (
	panelHwnd      uintptr
	panelDPI       float64 = 1.0
	btnPauseHwnd   uintptr
	agentBtnHwnds  [5]uintptr
	agentOrderKeys = [5]string{"antigravity", "codex", "claude", "dsh", "kimi"}

	fontTitle   uintptr
	fontSection uintptr
	fontBody    uintptr
	fontBold    uintptr
	fontSmall   uintptr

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

func makeUIFont(heightPx int32, weight int32) uintptr {
	face, _ := syscall.UTF16PtrFromString("Microsoft YaHei UI")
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
	fontTitle = makeUIFont(18, 700)
	fontSection = makeUIFont(14, 700)
	fontBold = makeUIFont(13, 600)
	fontBody = makeUIFont(13, 400)
	fontSmall = makeUIFont(12, 400)
}

func destroyPanelFonts() {
	destroyPanelBrandBitmap()
	for _, f := range []uintptr{fontTitle, fontSection, fontBold, fontBody, fontSmall} {
		if f != 0 {
			_, _, _ = procDeleteObject.Call(f)
		}
	}
	fontTitle, fontSection, fontBold, fontBody, fontSmall = 0, 0, 0, 0, 0
}

func createPanelWindow() uintptr {
	panelDPI = measureDPIScale()
	initPanelFonts()

	hInst, _, _ := procGetModuleHandleW.Call(0)
	clsPtr, _ := syscall.UTF16PtrFromString(panelClassName)
	titlePtr, _ := syscall.UTF16PtrFromString(panelTitleText)
	cursor, _, _ := procLoadCursorW.Call(0, 32512) // IDC_ARROW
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
		HCursor:       cursor,
		HIcon:         winIcon,
		HIconSm:       winIconSm,
		HbrBackground: 0,
		LpszClassName: clsPtr,
	}
	_, _, _ = procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))

	winW := px(820)
	winH := px(696)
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

	style := uintptr(wsOverlapped | wsCaption | wsSysMenu | wsMinimizeBox | wsClipChildren)
	hwnd, _, _ := procCreateWindowExW.Call(
		0,
		uintptr(unsafe.Pointer(clsPtr)),
		uintptr(unsafe.Pointer(titlePtr)),
		style,
		uintptr(posX), uintptr(posY), uintptr(winW), uintptr(winH),
		0, 0, hInst, 0,
	)
	return hwnd
}

func panelLayoutMetrics() (pad, hdrH, c1Top, c1Bot, c2Top, rowStartY, rowH, rowBtnW, rowBtnH int32) {
	pad = px(18)
	hdrH = px(62)
	c1Top = hdrH + px(12)
	c1Bot = c1Top + px(152)
	c2Top = c1Bot + px(12)
	rowStartY = c2Top + px(42)
	rowH = px(50)
	rowBtnW = px(78)
	rowBtnH = px(28)
	return
}

func createPanelButtons(hwnd uintptr) {
	var rc rect
	_, _, _ = procGetClientRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
	btnSpecs := []struct {
		id    uintptr
		label string
		def   bool
	}{
		{idBtnRefresh, "刷新探测", true},
		{idBtnSetupAll, "一键接入全部", false},
		{idBtnSyncNow, "立即同步", false},
		{idBtnTogglePause, "暂停同步", false},
		{idBtnOpenConsole, "打开 Web 控制台", false},
		{idBtnHidePanel, "隐藏到托盘", false},
	}

	pad, _, _, _, _, rowStartY, rowH, rowBtnW, rowBtnH := panelLayoutMetrics()
	gap := px(8)
	n := int32(len(btnSpecs))
	availW := rc.Right - pad*2 - gap*(n-1)
	btnW := availW / n
	btnH := px(32)
	btnY := rc.Bottom - px(46)

	hInst, _, _ := procGetModuleHandleW.Call(0)
	btnCls, _ := syscall.UTF16PtrFromString("BUTTON")
	for i, spec := range btnSpecs {
		x := pad + int32(i)*(btnW+gap)
		st := uintptr(wsChild | wsVisible | wsTabStop | bsPushButton)
		if spec.def {
			st = uintptr(wsChild | wsVisible | wsTabStop | bsDefButton)
		}
		txt, _ := syscall.UTF16PtrFromString(spec.label)
		bh, _, _ := procCreateWindowExW.Call(
			0,
			uintptr(unsafe.Pointer(btnCls)),
			uintptr(unsafe.Pointer(txt)),
			st,
			uintptr(x), uintptr(btnY), uintptr(btnW), uintptr(btnH),
			hwnd, spec.id, hInst, 0,
		)
		if bh != 0 {
			_, _, _ = procSendMessageW.Call(bh, wmSetFont, fontBody, 1)
			if spec.id == idBtnTogglePause {
				btnPauseHwnd = bh
			}
		}
	}

	// Per-Agent action buttons inside Card 2
	rowBtnX := rc.Right - pad - px(14) - rowBtnW
	for i := 0; i < len(agentBtnHwnds); i++ {
		ry := rowStartY + int32(i)*rowH + px(10)
		txt, _ := syscall.UTF16PtrFromString("一键接入")
		bh, _, _ := procCreateWindowExW.Call(
			0,
			uintptr(unsafe.Pointer(btnCls)),
			uintptr(unsafe.Pointer(txt)),
			uintptr(wsChild|wsVisible|wsTabStop|bsPushButton),
			uintptr(rowBtnX), uintptr(ry), uintptr(rowBtnW), uintptr(rowBtnH),
			hwnd, uintptr(idBtnAgentBase+i), hInst, 0,
		)
		if bh != 0 {
			_, _, _ = procSendMessageW.Call(bh, wmSetFont, fontSmall, 1)
			agentBtnHwnds[i] = bh
		}
	}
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

	if btnPauseHwnd != 0 {
		lbl := "暂停同步"
		if snap.Paused {
			lbl = "恢复同步"
		}
		p, _ := syscall.UTF16PtrFromString(lbl)
		_, _, _ = procSetWindowTextW.Call(btnPauseHwnd, uintptr(unsafe.Pointer(p)))
	}
	for i, ag := range snap.Agents {
		if i >= len(agentBtnHwnds) || agentBtnHwnds[i] == 0 {
			continue
		}
		lbl := "一键接入"
		switch ag.State {
		case "warning":
			lbl = "立即修复"
		case "connected", "configured":
			lbl = "更新配置"
		}
		p, _ := syscall.UTF16PtrFromString(lbl)
		_, _, _ = procSetWindowTextW.Call(agentBtnHwnds[i], uintptr(unsafe.Pointer(p)))
	}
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
			dashFeedback = fmt.Sprintf("最近刷新: %s", time.Now().Format("15:04:05"))
		}
		dashMu.Unlock()

		if panelHwnd != 0 {
			_, _, _ = procPostMessageW.Call(panelHwnd, wmDashUpdated, 0, 0)
		}
	}()
}

func setupAgentAsync(agentKey string) {
	dashMu.Lock()
	dashFeedback = fmt.Sprintf("正在为 %s 写入安全 mcp-proxy 与插件配置...", agentKey)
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
	dashFeedback = "正在扫描本机已安装的 Agent 并一键写入 EvolvMem MCP 配置..."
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
				msg = "未检测到已安装的 Agent 目录（可点某一行右侧按钮单独预配置）"
			} else if len(failNames) == 0 {
				msg = fmt.Sprintf("已完成全部接入/更新（%s），重启对应工具生效", strings.Join(okNames, ", "))
			} else {
				msg = fmt.Sprintf("成功: %s；失败: %s", strings.Join(okNames, ", "), strings.Join(failNames, ", "))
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

	// Snapshot copy
	dashMu.Lock()
	snap := dashSnap
	feedback := dashFeedback
	probing := dashProbeActive
	dashMu.Unlock()

	fillRectColor(memDC, 0, 0, w, h, rgb(244, 246, 250))

	pad, hdrH, c1Top, c1Bot, c2Top, rowStartY, rowH, rowBtnW, _ := panelLayoutMetrics()
	// Header Card
	fillRectColor(memDC, 0, 0, w, hdrH, rgb(255, 255, 255))
	fillRectColor(memDC, 0, hdrH, w, hdrH+px(1), rgb(226, 232, 240))

	logoDim := px(38)
	drawPanelBrandLogo(memDC, pad, (hdrH-logoDim)/2, logoDim)
	titleX := pad + logoDim + px(11)
	drawText(memDC, fontTitle, rgb(15, 23, 42), titleX, px(10), w-px(210), px(34), "EvolvMem 客户端连接中心", dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	subTitle := fmt.Sprintf("版本：%s  ·  更新通道：%s", snap.Version, valueOrDash(snap.Channel))
	drawText(memDC, fontSmall, rgb(100, 116, 139), titleX, px(36), w-px(210), px(56), subTitle, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	pillBg, pillFg, pillText := overallBadge(snap)
	drawRoundedCard(memDC, w-px(142), px(16), w-pad, px(46), px(14), pillBg, pillBg)
	drawDot(memDC, w-px(126), px(27), px(8), pillFg)
	drawText(memDC, fontBold, pillFg, w-px(112), px(16), w-pad-px(8), px(46), pillText, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	// Card 1: Server & Daemon Status
	drawRoundedCard(memDC, pad, c1Top, w-pad, c1Bot, px(10), rgb(255, 255, 255), rgb(220, 227, 238))
	drawText(memDC, fontSection, rgb(15, 23, 42), pad+px(14), c1Top+px(10), w-pad-px(14), c1Top+px(32), "服务器与守护进程连接状态", dtLeft|dtSingleLine|dtVCenter)

	srvColor := rgb(100, 116, 139)
	srvLine := "正在探测服务器连通性..."
	if snap.Server.Checked {
		if snap.Server.Online {
			srvColor = rgb(22, 163, 74)
			srvLine = fmt.Sprintf("已连接服务端 (%dms) · %s · 记忆 %d 条 / 会话 %d 条", snap.Server.LatencyMS, valueOrDash(snap.Server.Backend), snap.Server.ActiveMemories, snap.Server.SessionArchives)
		} else {
			srvColor = rgb(220, 38, 38)
			srvLine = "服务端未连通：" + snap.Server.Error
		}
	} else if probing {
		srvColor = rgb(217, 119, 6)
	}
	drawDot(memDC, pad+px(16), c1Top+px(43), px(8), srvColor)
	drawText(memDC, fontBold, srvColor, pad+px(30), c1Top+px(36), w-pad-px(14), c1Top+px(58), srvLine, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	credText := "缺失"
	if snap.HasToken {
		credText = "已保存 (安全凭据)"
	}
	daemonText := "未运行"
	if snap.DaemonRunning {
		daemonText = "运行中"
	}
	r2 := fmt.Sprintf("连接地址：%s    |    凭据：%s", valueOrDash(snap.Server.Endpoint), credText)
	r3 := fmt.Sprintf("账号标识：%s    |    设备 ID：%s", valueOrDash(snap.ExpectedUser), valueOrDash(snap.DeviceID))
	r4 := fmt.Sprintf("守护进程：%s    |    最近心跳：%s    |    最近同步：%s", daemonText, status.FormatLocalTimestamp(snap.LastHeartbeatUTC), status.FormatLocalTimestamp(snap.LastSyncOKUTC))
	drawText(memDC, fontBody, rgb(51, 65, 85), pad+px(14), c1Top+px(62), w-pad-px(14), c1Top+px(84), r2, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	drawText(memDC, fontBody, rgb(51, 65, 85), pad+px(14), c1Top+px(86), w-pad-px(14), c1Top+px(108), r3, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	drawText(memDC, fontBody, rgb(51, 65, 85), pad+px(14), c1Top+px(110), w-pad-px(14), c1Top+px(132), r4, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	if len(snap.ErrorCodes) > 0 {
		errLine := "异常提示：" + strings.Join(snap.ErrorCodes, ", ")
		drawText(memDC, fontSmall, rgb(220, 38, 38), pad+px(14), c1Top+px(132), w-pad-px(14), c1Top+px(150), errLine, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
	}

	// Card 2: Agent MCP & Hooks Status
	c2Bot := h - px(82)
	drawRoundedCard(memDC, pad, c2Top, w-pad, c2Bot, px(10), rgb(255, 255, 255), rgb(220, 227, 238))
	drawText(memDC, fontSection, rgb(15, 23, 42), pad+px(14), c2Top+px(10), w-pad-px(14), c2Top+px(32), "各 Agent MCP 与 Hooks 连接状态（点击右侧按钮一键接入/修复）", dtLeft|dtSingleLine|dtVCenter)

	rowY := rowStartY
	pillRight := w - pad - px(14) - rowBtnW - px(8)
	pillLeft := pillRight - px(78)
	for i, ag := range snap.Agents {
		if rowY+rowH > c2Bot-px(4) {
			break
		}
		if i > 0 {
			fillRectColor(memDC, pad+px(14), rowY-px(2), w-pad-px(14), rowY-px(1), rgb(241, 245, 249))
		}
		dotCol, badgeBg, badgeFg, badgeTxt := agentPalette(ag.State)
		drawDot(memDC, pad+px(16), rowY+px(19), px(9), dotCol)
		drawText(memDC, fontBold, rgb(15, 23, 42), pad+px(32), rowY+px(5), pad+px(150), rowY+px(25), ag.Name, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

		modeLabel := "未配置"
		if ag.Configured {
			modeLabel = ag.MCPMode
		}
		metaLine := fmt.Sprintf("MCP: %s · Hooks: %s", modeLabel, ag.HooksStatus)
		drawText(memDC, fontSmall, rgb(100, 116, 139), pad+px(32), rowY+px(25), pad+px(250), rowY+px(43), metaLine, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

		drawRoundedCard(memDC, pillLeft, rowY+px(11), pillRight, rowY+px(37), px(10), badgeBg, badgeBg)
		drawText(memDC, fontSmall, badgeFg, pillLeft, rowY+px(11), pillRight, rowY+px(37), badgeTxt, dtCenter|dtSingleLine|dtVCenter)

		drawText(memDC, fontBody, rgb(51, 65, 85), pad+px(156), rowY+px(5), pillLeft-px(10), rowY+px(27), ag.Summary, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)
		rowY += rowH
	}

	// Footer status bar above buttons
	footY := c2Bot + px(8)
	if probing {
		feedback = "正在探测服务器连通性与各 Agent MCP 进程..."
	} else if feedback == "" {
		feedback = "提示：点击关闭按钮 [×] 会隐藏到托盘；菜单「退出托盘」才会结束托盘图标。"
	}
	drawText(memDC, fontSmall, rgb(71, 85, 105), pad, footY, w-pad, footY+px(22), feedback, dtLeft|dtSingleLine|dtVCenter|dtEndEllipsis)

	_, _, _ = procBitBlt.Call(hdc, 0, 0, uintptr(w), uintptr(h), memDC, 0, 0, 0x00CC0020) // SRCCOPY
}

func overallBadge(snap status.DashboardSnapshot) (bg, fg uintptr, txt string) {
	if snap.Paused {
		return rgb(254, 249, 195), rgb(161, 98, 7), "已暂停"
	}
	if !snap.HasConfig {
		return rgb(254, 226, 226), rgb(185, 28, 28), "未接入"
	}
	if snap.Server.Checked && !snap.Server.Online {
		return rgb(254, 226, 226), rgb(185, 28, 28), "连接异常"
	}
	if snap.Health == "error" || !snap.HasToken {
		return rgb(254, 226, 226), rgb(185, 28, 28), "存在故障"
	}
	if !snap.DaemonRunning || snap.Health == "warning" || snap.Health == "starting" {
		return rgb(254, 243, 199), rgb(180, 83, 9), "注意检查"
	}
	return rgb(220, 252, 231), rgb(21, 128, 61), "运行正常"
}

func agentPalette(state string) (dot, bg, fg uintptr, label string) {
	switch state {
	case "connected":
		return rgb(22, 163, 74), rgb(220, 252, 231), rgb(21, 128, 61), "已连接"
	case "configured":
		return rgb(217, 119, 6), rgb(254, 243, 199), rgb(180, 83, 9), "待重启/加载"
	case "warning":
		return rgb(220, 38, 38), rgb(254, 226, 226), rgb(185, 28, 28), "需修复"
	default:
		return rgb(148, 163, 184), rgb(241, 245, 249), rgb(100, 116, 139), "未接入"
	}
}

func valueOrDash(s string) string {
	s = strings.TrimSpace(s)
	if s == "" {
		return "暂无"
	}
	return s
}

func fillRectColor(hdc uintptr, l, t, r, b int32, color uintptr) {
	br, _, _ := procCreateSolidBrush.Call(color)
	if br == 0 {
		return
	}
	defer procDeleteObject.Call(br)
	rc := rect{Left: l, Top: t, Right: r, Bottom: b}
	_, _, _ = procFillRect.Call(hdc, uintptr(unsafe.Pointer(&rc)), br)
}

func drawRoundedCard(hdc uintptr, l, t, r, b, radius int32, bg, border uintptr) {
	br, _, _ := procCreateSolidBrush.Call(bg)
	pen, _, _ := procCreatePen.Call(0, 1, border) // PS_SOLID
	oldBr, _, _ := procSelectObject.Call(hdc, br)
	oldPen, _, _ := procSelectObject.Call(hdc, pen)
	_, _, _ = procRoundRect.Call(hdc, uintptr(l), uintptr(t), uintptr(r), uintptr(b), uintptr(radius), uintptr(radius))
	_, _, _ = procSelectObject.Call(hdc, oldBr)
	_, _, _ = procSelectObject.Call(hdc, oldPen)
	_, _, _ = procDeleteObject.Call(br)
	_, _, _ = procDeleteObject.Call(pen)
}

func drawDot(hdc uintptr, x, y, size int32, color uintptr) {
	br, _, _ := procCreateSolidBrush.Call(color)
	pen, _, _ := procCreatePen.Call(0, 1, color)
	oldBr, _, _ := procSelectObject.Call(hdc, br)
	oldPen, _, _ := procSelectObject.Call(hdc, pen)
	_, _, _ = procEllipse.Call(hdc, uintptr(x), uintptr(y), uintptr(x+size), uintptr(y+size))
	_, _, _ = procSelectObject.Call(hdc, oldBr)
	_, _, _ = procSelectObject.Call(hdc, oldPen)
	_, _, _ = procDeleteObject.Call(br)
	_, _, _ = procDeleteObject.Call(pen)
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

func panelWndProc(hwnd uintptr, umsg uint32, wParam, lParam uintptr) uintptr {
	switch umsg {
	case wmCreate:
		createPanelButtons(hwnd)
		return 0
	case wmEraseBkgnd:
		return 1
	case wmPaint:
		paintPanel(hwnd)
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
		cmdID := wParam & 0xffff
		switch {
		case cmdID == idBtnRefresh:
			triggerAsyncProbe()
		case cmdID == idBtnSetupAll:
			setupAllAgentsAsync()
		case cmdID == idBtnSyncNow:
			bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
			dashMu.Lock()
			dashFeedback = "正在触发立即同步..."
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
		return 0
	}
	ret, _, _ := procDefWindowProcW.Call(hwnd, uintptr(umsg), wParam, lParam)
	return ret
}
