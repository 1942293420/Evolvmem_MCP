//go:build windows

package main

import (
	"math"
	"syscall"
	"unsafe"
)

// Pure integer-ABI Windows GDI+ (gdiplus.dll) + DWM (dwmapi.dll) helpers.
// Every flat-API call intentionally avoids float32 parameters so Go's syscall.Call
// works identically and reliably on Windows amd64 without CGO.
var (
	gdiplusDLL = syscall.NewLazyDLL("gdiplus.dll")
	dwmapiDLL  = syscall.NewLazyDLL("dwmapi.dll")

	procGdiplusStartup               = gdiplusDLL.NewProc("GdiplusStartup")
	procGdiplusShutdown              = gdiplusDLL.NewProc("GdiplusShutdown")
	procGdipCreateFromHDC            = gdiplusDLL.NewProc("GdipCreateFromHDC")
	procGdipDeleteGraphics           = gdiplusDLL.NewProc("GdipDeleteGraphics")
	procGdipSetSmoothingMode         = gdiplusDLL.NewProc("GdipSetSmoothingMode")
	procGdipSetPixelOffsetMode       = gdiplusDLL.NewProc("GdipSetPixelOffsetMode")
	procGdipCreateSolidFill          = gdiplusDLL.NewProc("GdipCreateSolidFill")
	procGdipCreateLineBrushFromRectI = gdiplusDLL.NewProc("GdipCreateLineBrushFromRectI")
	procGdipDeleteBrush              = gdiplusDLL.NewProc("GdipDeleteBrush")
	procGdipCreatePath               = gdiplusDLL.NewProc("GdipCreatePath")
	procGdipDeletePath               = gdiplusDLL.NewProc("GdipDeletePath")
	procGdipAddPathBeziersI          = gdiplusDLL.NewProc("GdipAddPathBeziersI")
	procGdipClosePathFigure          = gdiplusDLL.NewProc("GdipClosePathFigure")
	procGdipFillPath                 = gdiplusDLL.NewProc("GdipFillPath")
	procGdipFillEllipseI             = gdiplusDLL.NewProc("GdipFillEllipseI")
	procGdipFillRectangleI           = gdiplusDLL.NewProc("GdipFillRectangleI")
	procGdipFillPolygonI             = gdiplusDLL.NewProc("GdipFillPolygonI")

	procDwmSetWindowAttribute = dwmapiDLL.NewProc("DwmSetWindowAttribute")

	gdipToken uintptr
)

type gdiplusStartupInput struct {
	GdiplusVersion           uint32
	DebugEventCallback       uintptr
	SuppressBackgroundThread int32
	SuppressExternalCodecs   int32
}

type gpRectI struct {
	X, Y, W, H int32
}

func argb(a, r, g, b byte) uint32 {
	return (uint32(a) << 24) | (uint32(r) << 16) | (uint32(g) << 8) | uint32(b)
}

func initGdiplus() {
	if gdipToken != 0 {
		return
	}
	in := gdiplusStartupInput{GdiplusVersion: 1}
	_, _, _ = procGdiplusStartup.Call(
		uintptr(unsafe.Pointer(&gdipToken)),
		uintptr(unsafe.Pointer(&in)),
		0,
	)
}

func shutdownGdiplus() {
	if gdipToken != 0 {
		_, _, _ = procGdiplusShutdown.Call(gdipToken)
		gdipToken = 0
	}
}

// applyWindows11Chrome configures Windows 11 rounded corners and seamless cool-mist
// caption tinting; silently no-ops on older Windows versions.
func applyWindows11Chrome(hwnd uintptr) {
	if hwnd == 0 || procDwmSetWindowAttribute.Find() != nil {
		return
	}
	// DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
	roundPref := uint32(2)
	_, _, _ = procDwmSetWindowAttribute.Call(hwnd, 33, uintptr(unsafe.Pointer(&roundPref)), 4)

	// DWMWA_CAPTION_COLOR = 35 (COLORREF 0x00BBGGRR) -> matches cool-mist frosted top #EBF1F8
	captionCol := uint32(rgb(235, 241, 248))
	_, _, _ = procDwmSetWindowAttribute.Call(hwnd, 35, uintptr(unsafe.Pointer(&captionCol)), 4)

	// DWMWA_TEXT_COLOR = 36 -> crisp dark slate #18263C
	textCol := uint32(rgb(24, 38, 60))
	_, _, _ = procDwmSetWindowAttribute.Call(hwnd, 36, uintptr(unsafe.Pointer(&textCol)), 4)

	// DWMWA_BORDER_COLOR = 34 -> delicate slate hairline #D3DFEE
	borderCol := uint32(rgb(211, 223, 238))
	_, _, _ = procDwmSetWindowAttribute.Call(hwnd, 34, uintptr(unsafe.Pointer(&borderCol)), 4)
}

func gpBegin(hdc uintptr) uintptr {
	if gdipToken == 0 {
		initGdiplus()
	}
	var g uintptr
	if st, _, _ := procGdipCreateFromHDC.Call(hdc, uintptr(unsafe.Pointer(&g))); st != 0 || g == 0 {
		return 0
	}
	_, _, _ = procGdipSetSmoothingMode.Call(g, 4)   // SmoothingModeAntiAlias
	_, _, _ = procGdipSetPixelOffsetMode.Call(g, 4) // PixelOffsetModeHighQuality
	return g
}

func gpEnd(g uintptr) {
	if g != 0 {
		_, _, _ = procGdipDeleteGraphics.Call(g)
	}
}

// roundedRectBezierPts generates an exact 13-point closed Cubic Bezier path
// (4 smooth corner arcs connected by straight segments) using pure integer points.
func roundedRectBezierPts(x, y, w, h, r int32) []point {
	if r < 0 {
		r = 0
	}
	maxR := w / 2
	if h/2 < maxR {
		maxR = h / 2
	}
	if r > maxR {
		r = maxR
	}
	// kappa = 0.55228475 -> handle distance from corner = r - k*r = 0.447715*r
	c := int32(math.Round(float64(r) * 0.44771525))
	x0, y0 := x, y
	x1, y1 := x+w, y+h

	// 8 cubic segments = 25 points (starting at top-left after corner, clockwise)
	return []point{
		{X: x0 + r, Y: y0},
		// top edge (straight cubic)
		{X: x0 + r, Y: y0}, {X: x1 - r, Y: y0}, {X: x1 - r, Y: y0},
		// top-right corner arc
		{X: x1 - c, Y: y0}, {X: x1, Y: y0 + c}, {X: x1, Y: y0 + r},
		// right edge
		{X: x1, Y: y0 + r}, {X: x1, Y: y1 - r}, {X: x1, Y: y1 - r},
		// bottom-right corner arc
		{X: x1, Y: y1 - c}, {X: x1 - c, Y: y1}, {X: x1 - r, Y: y1},
		// bottom edge
		{X: x1 - r, Y: y1}, {X: x0 + r, Y: y1}, {X: x0 + r, Y: y1},
		// bottom-left corner arc
		{X: x0 + c, Y: y1}, {X: x0, Y: y1 - c}, {X: x0, Y: y1 - r},
		// left edge
		{X: x0, Y: y1 - r}, {X: x0, Y: y0 + r}, {X: x0, Y: y0 + r},
		// top-left corner arc
		{X: x0, Y: y0 + c}, {X: x0 + c, Y: y0}, {X: x0 + r, Y: y0},
	}
}

func gpFillRoundedRect(g uintptr, x, y, w, h, r int32, col uint32) {
	if g == 0 || w <= 0 || h <= 0 {
		return
	}
	var brush uintptr
	if st, _, _ := procGdipCreateSolidFill.Call(uintptr(col), uintptr(unsafe.Pointer(&brush))); st != 0 || brush == 0 {
		return
	}
	defer procGdipDeleteBrush.Call(brush)
	gpFillRoundedRectBrush(g, x, y, w, h, r, brush)
}

func gpFillRoundedRectGradient(g uintptr, x, y, w, h, r int32, col1, col2 uint32, mode int32) {
	if g == 0 || w <= 0 || h <= 0 {
		return
	}
	rc := gpRectI{X: x, Y: y, W: w, H: h}
	var brush uintptr
	if st, _, _ := procGdipCreateLineBrushFromRectI.Call(
		uintptr(unsafe.Pointer(&rc)),
		uintptr(col1),
		uintptr(col2),
		uintptr(mode), // 0=Horizontal, 1=Vertical, 2=ForwardDiagonal
		3,             // WrapModeTileFlipXY (prevents edge seam)
		uintptr(unsafe.Pointer(&brush)),
	); st != 0 || brush == 0 {
		gpFillRoundedRect(g, x, y, w, h, r, col1)
		return
	}
	defer procGdipDeleteBrush.Call(brush)
	gpFillRoundedRectBrush(g, x, y, w, h, r, brush)
}

func gpFillRoundedRectBrush(g uintptr, x, y, w, h, r int32, brush uintptr) {
	if r <= 1 {
		_, _, _ = procGdipFillRectangleI.Call(g, brush, uintptr(x), uintptr(y), uintptr(w), uintptr(h))
		return
	}
	var path uintptr
	if st, _, _ := procGdipCreatePath.Call(0, uintptr(unsafe.Pointer(&path))); st != 0 || path == 0 {
		return
	}
	defer procGdipDeletePath.Call(path)
	pts := roundedRectBezierPts(x, y, w, h, r)
	_, _, _ = procGdipAddPathBeziersI.Call(path, uintptr(unsafe.Pointer(&pts[0])), uintptr(len(pts)))
	_, _, _ = procGdipClosePathFigure.Call(path)
	_, _, _ = procGdipFillPath.Call(g, brush, path)
}

// gpFillRectGradient fills an unrounded rectangular backdrop with a smooth linear gradient.
func gpFillRectGradient(g uintptr, x, y, w, h int32, col1, col2 uint32, mode int32) {
	if g == 0 || w <= 0 || h <= 0 {
		return
	}
	rc := gpRectI{X: x, Y: y, W: w, H: h}
	var brush uintptr
	if st, _, _ := procGdipCreateLineBrushFromRectI.Call(
		uintptr(unsafe.Pointer(&rc)),
		uintptr(col1),
		uintptr(col2),
		uintptr(mode),
		3,
		uintptr(unsafe.Pointer(&brush)),
	); st != 0 || brush == 0 {
		return
	}
	defer procGdipDeleteBrush.Call(brush)
	_, _, _ = procGdipFillRectangleI.Call(g, brush, uintptr(x), uintptr(y), uintptr(w), uintptr(h))
}

func gpFillRectSolid(g uintptr, x, y, w, h int32, col uint32) {
	if g == 0 || w <= 0 || h <= 0 {
		return
	}
	var brush uintptr
	if st, _, _ := procGdipCreateSolidFill.Call(uintptr(col), uintptr(unsafe.Pointer(&brush))); st != 0 || brush == 0 {
		return
	}
	defer procGdipDeleteBrush.Call(brush)
	_, _, _ = procGdipFillRectangleI.Call(g, brush, uintptr(x), uintptr(y), uintptr(w), uintptr(h))
}

func gpFillCircle(g uintptr, cx, cy, diam int32, col uint32) {
	if g == 0 || diam <= 0 {
		return
	}
	var brush uintptr
	if st, _, _ := procGdipCreateSolidFill.Call(uintptr(col), uintptr(unsafe.Pointer(&brush))); st != 0 || brush == 0 {
		return
	}
	defer procGdipDeleteBrush.Call(brush)
	_, _, _ = procGdipFillEllipseI.Call(g, brush, uintptr(cx-diam/2), uintptr(cy-diam/2), uintptr(diam), uintptr(diam))
}

func gpFillPolygon(g uintptr, pts []point, col uint32) {
	if g == 0 || len(pts) < 3 {
		return
	}
	var brush uintptr
	if st, _, _ := procGdipCreateSolidFill.Call(uintptr(col), uintptr(unsafe.Pointer(&brush))); st != 0 || brush == 0 {
		return
	}
	defer procGdipDeleteBrush.Call(brush)
	_, _, _ = procGdipFillPolygonI.Call(g, brush, uintptr(unsafe.Pointer(&pts[0])), uintptr(len(pts)), 0)
}

// gpDrawElevatedCard draws a Feishu/Fluent floating surface card with soft layered
// drop shadow, delicate 1px cool-slate border, and silky anti-aliased rounded corners.
func gpDrawElevatedCard(g uintptr, x, y, w, h, r int32, fillCol, borderCol uint32, shadowAlpha byte) {
	if shadowAlpha > 0 {
		gpFillRoundedRect(g, x-px(1), y+px(4), w+px(2), h+px(1), r+px(2), argb(shadowAlpha/2, 15, 23, 42))
		gpFillRoundedRect(g, x, y+px(2), w, h, r+px(1), argb(shadowAlpha, 15, 23, 42))
	}
	if borderCol != 0 {
		gpFillRoundedRect(g, x, y, w, h, r, borderCol)
		b := px(1)
		innerR := r - b
		if innerR < 0 {
			innerR = 0
		}
		gpFillRoundedRect(g, x+b, y+b, w-b*2, h-b*2, innerR, fillCol)
	} else {
		gpFillRoundedRect(g, x, y, w, h, r, fillCol)
	}
}

// gpDrawBorderedPill draws a crisp rounded button/badge with optional 1px hairline border.
func gpDrawBorderedPill(g uintptr, x, y, w, h, r int32, fillCol, borderCol uint32) {
	if borderCol != 0 {
		gpFillRoundedRect(g, x, y, w, h, r, borderCol)
		b := px(1)
		ir := r - b
		if ir < 0 {
			ir = 0
		}
		gpFillRoundedRect(g, x+b, y+b, w-b*2, h-b*2, ir, fillCol)
	} else {
		gpFillRoundedRect(g, x, y, w, h, r, fillCol)
	}
}

// drawGlyphIcon draws crisp anti-aliased geometric mini-icons (zero emoji/font fallback dependency).
func drawGlyphIcon(g uintptr, kind string, cx, cy, sz int32, col, cutoutBg uint32) {
	r := sz / 2
	if r < 4 {
		r = 4
	}
	switch kind {
	case "refresh":
		gpFillCircle(g, cx, cy, sz, col)
		if sz-px(4) > 2 {
			gpFillCircle(g, cx, cy, sz-px(4), cutoutBg)
		}
		gpFillRectSolid(g, cx, cy-r-px(1), r+px(2), r, cutoutBg)
		pts := []point{
			{X: cx + px(1), Y: cy - r - px(1)},
			{X: cx + r + px(1), Y: cy - r + px(3)},
			{X: cx + px(1), Y: cy - r + px(6)},
		}
		gpFillPolygon(g, pts, col)
	case "sync":
		pts := []point{
			{X: cx + px(1), Y: cy - r},
			{X: cx - r + px(2), Y: cy + px(1)},
			{X: cx, Y: cy + px(1)},
			{X: cx - px(1), Y: cy + r},
			{X: cx + r - px(2), Y: cy - px(1)},
			{X: cx, Y: cy - px(1)},
		}
		gpFillPolygon(g, pts, col)
	case "pause":
		bw := px(3)
		bh := sz - px(2)
		gap := px(3)
		gpFillRoundedRect(g, cx-gap/2-bw, cy-bh/2, bw, bh, px(1), col)
		gpFillRoundedRect(g, cx+gap/2, cy-bh/2, bw, bh, px(1), col)
	case "play":
		pts := []point{
			{X: cx - r/2, Y: cy - r + px(1)},
			{X: cx + r - px(1), Y: cy},
			{X: cx - r/2, Y: cy + r - px(1)},
		}
		gpFillPolygon(g, pts, col)
	case "web":
		// Crisp globe / network ring with meridian & equator bar
		gpFillCircle(g, cx, cy, sz, col)
		if sz-px(4) > 2 {
			gpFillCircle(g, cx, cy, sz-px(4), cutoutBg)
		}
		gpFillRectSolid(g, cx-r+px(1), cy-px(1), sz-px(2), px(2), col)
		gpFillRectSolid(g, cx-px(1), cy-r+px(1), px(2), sz-px(2), col)
	case "hide":
		gpFillRoundedRect(g, cx-r+px(1), cy+r-px(3), sz-px(2), px(2), px(1), col)
		pts := []point{
			{X: cx - r/2 - px(1), Y: cy - px(2)},
			{X: cx + r/2 + px(1), Y: cy - px(2)},
			{X: cx, Y: cy + r - px(4)},
		}
		gpFillPolygon(g, pts, col)
	case "spark":
		in := r / 3
		if in < 2 {
			in = 2
		}
		pts := []point{
			{X: cx, Y: cy - r},
			{X: cx + in, Y: cy - in},
			{X: cx + r, Y: cy},
			{X: cx + in, Y: cy + in},
			{X: cx, Y: cy + r},
			{X: cx - in, Y: cy + in},
			{X: cx - r, Y: cy},
			{X: cx - in, Y: cy - in},
		}
		gpFillPolygon(g, pts, col)
	}
}
