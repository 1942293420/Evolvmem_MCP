//go:build windows

package main

import (
	"syscall"
	"unsafe"
)

// The title bar is dark like the native dashboard. Explorer's taskbar may
// instead be light, independent of the user's application preference.
type shellIcons struct{ green, yellow, red, large uintptr }

var (
	taskbarSets       map[bool]shellIcons
	procGetThemeValue = syscall.NewLazyDLL("advapi32.dll").NewProc("RegGetValueW")
	procSetPanelIcon  = user32.NewProc("SendMessageW")
)

func lightTaskbar() bool {
	key, _ := syscall.UTF16PtrFromString(`Software\Microsoft\Windows\CurrentVersion\Themes\Personalize`)
	name, _ := syscall.UTF16PtrFromString("SystemUsesLightTheme")
	var light uint32
	n := uint32(4)
	if procGetThemeValue.Find() != nil {
		return false
	}
	status, _, _ := procGetThemeValue.Call(
		uintptr(syscall.HKEY_CURRENT_USER), uintptr(unsafe.Pointer(key)),
		uintptr(unsafe.Pointer(name)), 0x10, 0, // RRF_RT_REG_DWORD
		uintptr(unsafe.Pointer(&light)), uintptr(unsafe.Pointer(&n)))
	return status == 0 && light != 0
}

func initBrandIcons() {
	small := systemIconSize(49, 20)
	large := systemIconSize(11, 32)
	taskbarSets = make(map[bool]shellIcons, 2)
	for _, light := range []bool{false, true} {
		taskbarSets[light] = shellIcons{
			createBrandHIcon(small, light, true, 34, 197, 94),
			createBrandHIcon(small, light, true, 234, 179, 8),
			createBrandHIcon(small, light, true, 239, 68, 68),
			createBrandHIcon(large, light, false, 0, 0, 0),
		}
	}
	iconAppSmall = createBrandHIcon(small, false, false, 0, 0, 0)
	selectTaskbarIcons()
}

func selectTaskbarIcons() {
	icons, ok := taskbarSets[lightTaskbar()]
	if !ok {
		return
	}
	iconGreen, iconYellow, iconRed = icons.green, icons.yellow, icons.red
	if iconAppLarge != icons.large {
		iconAppLarge = icons.large
		if panelHwnd != 0 {
			procSetPanelIcon.Call(panelHwnd, 0x0080, 1, iconAppLarge) // WM_SETICON / ICON_BIG
		}
	}
}

func releaseBrandIcons() {
	for _, icons := range taskbarSets {
		for _, handle := range []uintptr{icons.green, icons.yellow, icons.red, icons.large} {
			if handle != 0 {
				procDestroyIcon.Call(handle)
			}
		}
	}
	taskbarSets = nil
	if iconAppSmall != 0 {
		procDestroyIcon.Call(iconAppSmall)
	}
}
