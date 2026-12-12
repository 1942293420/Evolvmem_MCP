//go:build windows

package main

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"syscall"
	"time"
	"unsafe"

	"evolvmem/agent/internal/collector"
	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/platform"
)

var (
	user32                  = syscall.NewLazyDLL("user32.dll")
	shell32                 = syscall.NewLazyDLL("shell32.dll")
	gdi32                   = syscall.NewLazyDLL("gdi32.dll")
	kernel32                = syscall.NewLazyDLL("kernel32.dll")
	procCreateMutexW        = kernel32.NewProc("CreateMutexW")
	procCloseHandle         = kernel32.NewProc("CloseHandle")
	procRegisterClassExW    = user32.NewProc("RegisterClassExW")
	procCreateWindowExW     = user32.NewProc("CreateWindowExW")
	procDefWindowProcW      = user32.NewProc("DefWindowProcW")
	procGetMessageW         = user32.NewProc("GetMessageW")
	procTranslateMessage    = user32.NewProc("TranslateMessage")
	procDispatchMessageW    = user32.NewProc("DispatchMessageW")
	procPostQuitMessage     = user32.NewProc("PostQuitMessage")
	procSetTimer            = user32.NewProc("SetTimer")
	procCreatePopupMenu     = user32.NewProc("CreatePopupMenu")
	procAppendMenuW         = user32.NewProc("AppendMenuW")
	procTrackPopupMenu      = user32.NewProc("TrackPopupMenu")
	procDestroyMenu         = user32.NewProc("DestroyMenu")
	procGetCursorPos        = user32.NewProc("GetCursorPos")
	procSetForegroundWindow = user32.NewProc("SetForegroundWindow")
	procMessageBoxW         = user32.NewProc("MessageBoxW")
	procDestroyWindow       = user32.NewProc("DestroyWindow")
	procCreateIconIndirect  = user32.NewProc("CreateIconIndirect")
	procDestroyIcon         = user32.NewProc("DestroyIcon")
	procShellNotifyIconW    = shell32.NewProc("Shell_NotifyIconW")
	procCreateBitmap        = gdi32.NewProc("CreateBitmap")
	procDeleteObject        = gdi32.NewProc("DeleteObject")
)

const (
	wmDestroy       = 0x0002
	wmCommand       = 0x0111
	wmTimer         = 0x0113
	wmTrayCallback  = 0x8000 + 1
	wmShowDashboard = 0x8000 + 2
	wmLButtonUp     = 0x0202
	wmRButtonUp     = 0x0205
	wmLButtonDbl    = 0x0203

	nimAdd    = 0x00000000
	nimModify = 0x00000001
	nimDelete = 0x00000002
	nifMsg    = 0x00000001
	nifIcon   = 0x00000002
	nifTip    = 0x00000004

	mfString       = 0x00000000
	mfSeparator    = 0x00000800
	tpmReturnCmd   = 0x0100
	tpmBottomAlign = 0x0020

	idMenuStatus  = 1001
	idMenuSyncNow = 1002
	idMenuPause   = 1003
	idMenuConsole = 1004
	idMenuExit    = 1005
)

type wndClassExW struct {
	CbSize        uint32
	Style         uint32
	LpfnWndProc   uintptr
	CbClsExtra    int32
	CbWndExtra    int32
	HInstance     uintptr
	HIcon         uintptr
	HCursor       uintptr
	HbrBackground uintptr
	LpszMenuName  *uint16
	LpszClassName *uint16
	HIconSm       uintptr
}

type notifyIconDataW struct {
	CbSize           uint32
	HWnd             uintptr
	UID              uint32
	UFlags           uint32
	UCallbackMessage uint32
	HIcon            uintptr
	SzTip            [128]uint16
}

type iconInfo struct {
	FIcon    int32
	XHotspot uint32
	YHotspot uint32
	HbmMask  uintptr
	HbmColor uintptr
}

type point struct{ X, Y int32 }
type msg struct {
	HWnd    uintptr
	Message uint32
	WParam  uintptr
	LParam  uintptr
	Time    uint32
	Pt      point
}

var (
	clientHome      string
	trayHwnd        uintptr
	trayMutex       uintptr
	trayExePath     string
	trayExeHash     string
	lastBinaryCheck time.Time
	iconGreen       uintptr
	iconYellow      uintptr
	iconRed         uintptr
	currentIcon     uintptr
)

func trayFileSHA256(path string) string {
	raw, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func checkTrayBinaryRestart(hwnd uintptr) {
	if trayExePath == "" || trayExeHash == "" {
		return
	}
	if !lastBinaryCheck.IsZero() && time.Since(lastBinaryCheck) < 60*time.Second {
		return
	}
	lastBinaryCheck = time.Now()
	curHash := trayFileSHA256(trayExePath)
	if curHash == "" || curHash == trayExeHash {
		return
	}
	var nid notifyIconDataW
	nid.CbSize = uint32(unsafe.Sizeof(nid))
	nid.HWnd = hwnd
	nid.UID = 1
	_, _, _ = procShellNotifyIconW.Call(nimDelete, uintptr(unsafe.Pointer(&nid)))
	if trayMutex != 0 {
		_, _, _ = procCloseHandle.Call(trayMutex)
		trayMutex = 0
	}
	if panelHwnd != 0 {
		_, _, _ = procDestroyWindow.Call(panelHwnd)
		panelHwnd = 0
	}
	_ = platform.SpawnBackgroundDaemon(trayExePath)
	_, _, _ = procPostQuitMessage.Call(0)
}

func updateTrayState(action uint32) {
	if standalone() && action == nimModify && !atlasInTray {
		return
	}
	var st struct {
		Version       string `json:"version"`
		Health        string `json:"health"`
		Paused        bool   `json:"paused"`
		HooksStatus   string `json:"hooks_status"`
		LastSyncOKUTC string `json:"last_sync_ok_utc"`
	}
	_ = config.ReadJSONFile(filepath.Join(clientHome, "agent-status.json"), &st)
	paused := collector.IsPaused(clientHome)
	ic := iconGreen
	label := "正常"
	if paused {
		ic = iconYellow
		label = "已暂停"
	} else if st.Health == "error" {
		ic = iconRed
		label = "故障"
	} else if st.Health == "warning" || st.Health == "starting" || st.Health == "" {
		ic = iconYellow
		label = "同步中"
	}
	currentIcon = ic
	tip := fmt.Sprintf("EvolvMem Agent %s (%s)", st.Version, label)
	if standalone() {
		tip = "EvolvMem · 星云连接中心 · " + label
	}
	if len(tip) > 120 {
		tip = tip[:120]
	}
	var nid notifyIconDataW
	nid.CbSize = uint32(unsafe.Sizeof(nid))
	nid.HWnd = trayHwnd
	nid.UID = 1
	nid.UFlags = nifMsg | nifIcon | nifTip
	nid.UCallbackMessage = wmTrayCallback
	nid.HIcon = currentIcon
	u16, _ := syscall.UTF16FromString(tip)
	copy(nid.SzTip[:], u16)
	_, _, _ = procShellNotifyIconW.Call(uintptr(action), uintptr(unsafe.Pointer(&nid)))
}

func showContextMenu(hwnd uintptr) {
	menu, _, _ := procCreatePopupMenu.Call()
	defer procDestroyMenu.Call(menu)
	add := func(flags uintptr, id uintptr, text string) {
		p, _ := syscall.UTF16PtrFromString(text)
		_, _, _ = procAppendMenuW.Call(menu, flags, id, uintptr(unsafe.Pointer(p)))
	}
	add(mfString, idMenuStatus, "打开状态窗口")
	add(mfString, idMenuSyncNow, "立即同步")
	if collector.IsPaused(clientHome) {
		add(mfString, idMenuPause, "恢复同步")
	} else {
		add(mfString, idMenuPause, "暂停同步")
	}
	add(mfString, idMenuConsole, "打开 Web 控制台")
	add(mfSeparator, 0, "")
	add(mfString, idMenuExit, "退出托盘")

	var pt point
	_, _, _ = procGetCursorPos.Call(uintptr(unsafe.Pointer(&pt)))
	_, _, _ = procSetForegroundWindow.Call(hwnd)
	cmdID, _, _ := procTrackPopupMenu.Call(menu, tpmReturnCmd|tpmBottomAlign, uintptr(pt.X), uintptr(pt.Y), 0, hwnd, 0)
	handleMenuCommand(uintptr(cmdID))
}

func handleMenuCommand(id uintptr) {
	bootExe := filepath.Join(clientHome, "evolvmem-bootstrap.exe")
	switch id {
	case idMenuStatus:
		showDashboardWindow()
	case idMenuSyncNow:
		cmd := exec.Command(bootExe, "sync-now")
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000, HideWindow: true}
		_ = cmd.Start()
	case idMenuPause:
		arg := "pause"
		if collector.IsPaused(clientHome) {
			arg = "resume"
		}
		cmd := exec.Command(bootExe, arg)
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000, HideWindow: true}
		_ = cmd.Run()
		updateTrayState(nimModify)
	case idMenuConsole:
		webURL := "http://192.168.1.135:9377"
		if cfg, err := config.LoadConfig(clientHome); err == nil {
			webURL = config.ResolveWebConsoleURL(cfg.URL)
		}
		cmd := exec.Command("rundll32.exe", "url.dll,FileProtocolHandler", webURL)
		cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000, HideWindow: true}
		_ = cmd.Start()
	case idMenuExit:
		if panelHwnd != 0 {
			_, _, _ = procDestroyWindow.Call(panelHwnd)
			panelHwnd = 0
		}
		_, _, _ = procPostQuitMessage.Call(0)
	}
}

func wndProc(hwnd uintptr, umsg uint32, wParam, lParam uintptr) uintptr {
	switch umsg {
	case wmTrayCallback:
		if lParam == wmLButtonUp || lParam == wmLButtonDbl {
			showDashboardWindow()
			return 0
		}
		if lParam == wmRButtonUp {
			showContextMenu(hwnd)
			return 0
		}
	case wmShowDashboard:
		showDashboardWindow()
		return 0
	case wmTimer:
		updateTrayState(nimModify)
		if isPanelVisible() {
			refreshLocalSnapshot(time.Since(lastAsyncProbe) >= 30*time.Second)
		}
		checkTrayBinaryRestart(hwnd)
		return 0
	case wmCommand:
		handleMenuCommand(wParam & 0xffff)
		return 0
	case wmDestroy:
		_, _, _ = procPostQuitMessage.Call(0)
		return 0
	}
	ret, _, _ := procDefWindowProcW.Call(hwnd, uintptr(umsg), wParam, lParam)
	return ret
}

func ensureDaemonRunning(home string) {
	bootExe := filepath.Join(home, "evolvmem-bootstrap.exe")
	if _, serr := os.Stat(bootExe); serr != nil {
		return
	}
	unlock, err := platform.TryAcquireFileLock(filepath.Join(home, "locks"), "bootstrap-daemon")
	if err != nil {
		return
	}
	unlock()
	_ = platform.SpawnBackgroundDaemon(bootExe, "run-daemon")
}

// The separate desktop build coexists with the installed tray and never starts a second daemon.
var panelVariant = "tray"
var trayClassName = "EvolvMemTrayClass"
var atlasInTray bool

func standalone() bool { return panelVariant == "desktop" }
func hideDashboard(hwnd uintptr) {
	if standalone() && !atlasInTray {
		updateTrayState(nimAdd)
		atlasInTray = true
	}
	procShowWindow.Call(hwnd, swHide)
}
func main() {
	home := config.ClientHome()
	showOnStart := standalone()
	mutexName := "Local\\EvolvMemTrayMutex"
	if standalone() {
		mutexName += "Atelier"
		trayClassName += "Atelier"
		panelClassName += "Atelier"
	}
	for _, arg := range os.Args[1:] {
		if arg == "--ensure-daemon" || arg == "--watchdog" {
			if !standalone() {
				ensureDaemonRunning(home)
			}
			return
		}
		if arg == "--show" {
			showOnStart = true
		}
	}
	if !standalone() {
		ensureDaemonRunning(home)
	}

	runtime.LockOSThread()
	initDPIAwareness()
	initGdiplus()
	defer shutdownGdiplus()
	mName, _ := syscall.UTF16PtrFromString(mutexName)
	mHandle, _, err := procCreateMutexW.Call(0, 1, uintptr(unsafe.Pointer(mName)))
	if err == syscall.ERROR_ALREADY_EXISTS {
		if mHandle != 0 {
			_, _, _ = procCloseHandle.Call(mHandle)
		}
		signalExistingTrayShowWindow()
		return
	}
	trayMutex = mHandle
	defer destroyPanelFonts()

	clientHome = home
	trayExePath = filepath.Join(home, "evolvmem-tray.exe")
	if standalone() {
		trayExePath = ""
	} else {
		trayExeHash = trayFileSHA256(trayExePath)
	}
	lastBinaryCheck = time.Now()
	trayIconPx := systemIconSize(49, 20) // SM_CXSMICON
	appLargePx := systemIconSize(11, 32) // SM_CXICON
	iconGreen = createBrandHIcon(trayIconPx, true, 34, 197, 94)
	iconYellow = createBrandHIcon(trayIconPx, true, 234, 179, 8)
	iconRed = createBrandHIcon(trayIconPx, true, 239, 68, 68)
	iconAppLarge = createBrandHIcon(appLargePx, false, 0, 0, 0)
	iconAppSmall = createBrandHIcon(trayIconPx, false, 0, 0, 0)
	defer procDestroyIcon.Call(iconGreen)
	defer procDestroyIcon.Call(iconYellow)
	defer procDestroyIcon.Call(iconRed)
	defer procDestroyIcon.Call(iconAppLarge)
	defer procDestroyIcon.Call(iconAppSmall)

	clsName, _ := syscall.UTF16PtrFromString(trayClassName)
	wc := wndClassExW{
		CbSize:        uint32(unsafe.Sizeof(wndClassExW{})),
		LpfnWndProc:   syscall.NewCallback(wndProc),
		LpszClassName: clsName,
	}
	_, _, _ = procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))
	trayHwnd, _, _ = procCreateWindowExW.Call(0, uintptr(unsafe.Pointer(clsName)), 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
	if !standalone() {
		updateTrayState(nimAdd)
	}
	defer func() {
		var nid notifyIconDataW
		nid.CbSize = uint32(unsafe.Sizeof(nid))
		nid.HWnd = trayHwnd
		nid.UID = 1
		_, _, _ = procShellNotifyIconW.Call(nimDelete, uintptr(unsafe.Pointer(&nid)))
	}()

	_, _, _ = procSetTimer.Call(trayHwnd, 1, uintptr((5 * time.Second).Milliseconds()), 0)
	if showOnStart {
		showDashboardWindow()
	}
	var m msg
	for {
		ret, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&m)), 0, 0, 0)
		if int32(ret) <= 0 {
			break
		}
		_, _, _ = procTranslateMessage.Call(uintptr(unsafe.Pointer(&m)))
		_, _, _ = procDispatchMessageW.Call(uintptr(unsafe.Pointer(&m)))
	}
}
