//go:build windows

package main

import (
	"image"
	"math"
	"syscall"
	"unsafe"

	"evolvmem/agent/internal/brand"
)

var (
	msimg32             = syscall.NewLazyDLL("msimg32.dll")
	procAlphaBlend      = msimg32.NewProc("AlphaBlend")
	procCreateDIBSection = gdi32.NewProc("CreateDIBSection")

	iconAppLarge    uintptr
	iconAppSmall    uintptr
	panelLogoBmp    uintptr
	panelLogoBmpDim int32
)

type bitmapInfoHeader struct {
	BiSize          uint32
	BiWidth         int32
	BiHeight        int32
	BiPlanes        uint16
	BiBitCount      uint16
	BiCompression   uint32
	BiSizeImage     uint32
	BiXPelsPerMeter int32
	BiYPelsPerMeter int32
	BiClrUsed       uint32
	BiClrImportant  uint32
}

type bitmapInfo struct {
	BmiHeader bitmapInfoHeader
	BmiColors [1]uint32
}

// overlayStatusDot composites a crisp anti-aliased status badge dot onto the
// bottom-right corner of img so the tray icon stays immediately legible on both
// dark and light Windows taskbars without adding any dark square backdrop.
func overlayStatusDot(img *image.NRGBA, dotR, dotG, dotB byte) {
	w := img.Bounds().Dx()
	h := img.Bounds().Dy()
	rCore := math.Max(2.4, float64(w)*0.21)
	rBorder := rCore + math.Max(1.0, float64(w)*0.065)
	cx := float64(w) - rBorder - 0.35
	cy := float64(h) - rBorder - 0.35

	blendPixel := func(x, y int, sr, sg, sb, sa float64) {
		if x < 0 || y < 0 || x >= w || y >= h || sa <= 0 {
			return
		}
		off := y*img.Stride + x*4
		dr := float64(img.Pix[off])
		dg := float64(img.Pix[off+1])
		db := float64(img.Pix[off+2])
		da := float64(img.Pix[off+3]) / 255.0

		outA := sa + da*(1.0-sa)
		if outA <= 1e-6 {
			return
		}
		outR := (sr*sa + dr*da*(1.0-sa)) / outA
		outG := (sg*sa + dg*da*(1.0-sa)) / outA
		outB := (sb*sa + db*da*(1.0-sa)) / outA

		img.Pix[off] = uint8(math.Min(255, math.Max(0, outR+0.5)))
		img.Pix[off+1] = uint8(math.Min(255, math.Max(0, outG+0.5)))
		img.Pix[off+2] = uint8(math.Min(255, math.Max(0, outB+0.5)))
		img.Pix[off+3] = uint8(math.Min(255, math.Max(0, outA*255.0+0.5)))
	}

	minX := int(math.Floor(cx - rBorder - 1))
	maxX := int(math.Ceil(cx + rBorder + 1))
	minY := int(math.Floor(cy - rBorder - 1))
	maxY := int(math.Ceil(cy + rBorder + 1))

	for y := minY; y <= maxY; y++ {
		for x := minX; x <= maxX; x++ {
			d := math.Hypot(float64(x)+0.5-cx, float64(y)+0.5-cy)
			if d > rBorder+0.8 {
				continue
			}
			if d <= rCore-0.5 {
				blendPixel(x, y, float64(dotR), float64(dotG), float64(dotB), 1.0)
			} else if d < rCore+0.5 {
				// Smooth anti-aliased transition between colored dot and crisp white halo ring
				t := rCore + 0.5 - d
				blendPixel(x, y, 255, 255, 255, 0.96)
				blendPixel(x, y, float64(dotR), float64(dotG), float64(dotB), t)
			} else if d <= rBorder-0.5 {
				blendPixel(x, y, 255, 255, 255, 0.95)
			} else {
				cov := math.Max(0, math.Min(1, rBorder+0.5-d))
				blendPixel(x, y, 255, 255, 255, cov*0.95)
			}
		}
	}
}

// createDIBFromNRGBA allocates a 32-bit top-down BGRA DIBSection.
// Set premul=true for GDI AlphaBlend; set premul=false for CreateIconIndirect HICON color bitmaps.
func createDIBFromNRGBA(img *image.NRGBA, premul bool) uintptr {
	w := img.Bounds().Dx()
	h := img.Bounds().Dy()
	var bi bitmapInfo
	bi.BmiHeader.BiSize = uint32(unsafe.Sizeof(bi.BmiHeader))
	bi.BmiHeader.BiWidth = int32(w)
	bi.BmiHeader.BiHeight = -int32(h) // top-down DIB
	bi.BmiHeader.BiPlanes = 1
	bi.BmiHeader.BiBitCount = 32
	bi.BmiHeader.BiCompression = 0 // BI_RGB

	var bits unsafe.Pointer
	hBmp, _, _ := procCreateDIBSection.Call(
		0,
		uintptr(unsafe.Pointer(&bi)),
		0, // DIB_RGB_COLORS
		uintptr(unsafe.Pointer(&bits)),
		0,
		0,
	)
	if hBmp == 0 || bits == nil {
		return 0
	}

	dst := unsafe.Slice((*byte)(bits), w*h*4)
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			sOff := y*img.Stride + x*4
			dOff := (y*w + x) * 4
			r := img.Pix[sOff]
			g := img.Pix[sOff+1]
			b := img.Pix[sOff+2]
			a := img.Pix[sOff+3]
			if premul {
				r = uint8((uint16(r)*uint16(a) + 127) / 255)
				g = uint8((uint16(g)*uint16(a) + 127) / 255)
				b = uint8((uint16(b)*uint16(a) + 127) / 255)
			}
			dst[dOff] = b
			dst[dOff+1] = g
			dst[dOff+2] = r
			dst[dOff+3] = a
		}
	}
	return hBmp
}

// createBrandHIcon creates a crisp transparent 32-bit alpha HICON from the embedded
// brand PNG at the requested system DPI pixel dimension, optionally adding a status dot.
func createBrandHIcon(targetPx int, withStatusDot bool, dotR, dotG, dotB byte) uintptr {
	if targetPx < 16 {
		targetPx = 16
	}
	img, err := brand.DecodeNRGBA(targetPx)
	if err != nil {
		if withStatusDot {
			return makeCircleIconFallback(dotR, dotG, dotB)
		}
		return makeCircleIconFallback(56, 189, 248)
	}
	if withStatusDot {
		overlayStatusDot(img, dotR, dotG, dotB)
	}

	w := img.Bounds().Dx()
	h := img.Bounds().Dy()
	hColor := createDIBFromNRGBA(img, false)
	if hColor == 0 {
		return makeCircleIconFallback(dotR, dotG, dotB)
	}
	defer procDeleteObject.Call(hColor)

	// 1-bit monochrome AND mask (padded to 16-bit WORD boundary as required by CreateBitmap)
	maskStride := ((w + 15) / 16) * 2
	mask := make([]byte, maskStride*h)
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			if img.Pix[y*img.Stride+x*4+3] == 0 {
				mask[y*maskStride+(x>>3)] |= 1 << uint(7-(x&7))
			}
		}
	}
	hMask, _, _ := procCreateBitmap.Call(uintptr(w), uintptr(h), 1, 1, uintptr(unsafe.Pointer(&mask[0])))
	if hMask == 0 {
		return makeCircleIconFallback(dotR, dotG, dotB)
	}
	defer procDeleteObject.Call(hMask)

	ii := iconInfo{FIcon: 1, HbmMask: hMask, HbmColor: hColor}
	hIcon, _, _ := procCreateIconIndirect.Call(uintptr(unsafe.Pointer(&ii)))
	return hIcon
}

func makeCircleIconFallback(r, g, b byte) uintptr {
	const w, h = 16, 16
	pixels := make([]byte, w*h*4)
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			dx, dy := float64(x)-7.5, float64(y)-7.5
			if dx*dx+dy*dy <= 46.0 {
				off := (y*w + x) * 4
				pixels[off] = b
				pixels[off+1] = g
				pixels[off+2] = r
				pixels[off+3] = 255
			}
		}
	}
	hColor, _, _ := procCreateBitmap.Call(w, h, 1, 32, uintptr(unsafe.Pointer(&pixels[0])))
	mask := make([]byte, w*h/8)
	hMask, _, _ := procCreateBitmap.Call(w, h, 1, 1, uintptr(unsafe.Pointer(&mask[0])))
	ii := iconInfo{FIcon: 1, HbmMask: hMask, HbmColor: hColor}
	hIcon, _, _ := procCreateIconIndirect.Call(uintptr(unsafe.Pointer(&ii)))
	_, _, _ = procDeleteObject.Call(hColor)
	_, _, _ = procDeleteObject.Call(hMask)
	return hIcon
}

func systemIconSize(metric int, fallback int) int {
	v, _, _ := procGetSystemMetrics.Call(uintptr(metric))
	if int(v) >= 16 && int(v) <= 128 {
		return int(v)
	}
	return fallback
}

func destroyPanelBrandBitmap() {
	if panelLogoBmp != 0 {
		_, _, _ = procDeleteObject.Call(panelLogoBmp)
		panelLogoBmp = 0
		panelLogoBmpDim = 0
	}
}

// drawPanelBrandLogo alpha-blends the transparent EvolvMem brand emblem onto hdc
// with zero dark backdrop.
func drawPanelBrandLogo(hdc uintptr, x, y, size int32) {
	if size < 16 {
		size = 16
	}
	if panelLogoBmp == 0 || panelLogoBmpDim != size {
		destroyPanelBrandBitmap()
		if img, err := brand.DecodeNRGBA(int(size)); err == nil {
			panelLogoBmp = createDIBFromNRGBA(img, true)
			panelLogoBmpDim = size
		}
	}
	if panelLogoBmp == 0 {
		return
	}
	srcDC, _, _ := procCreateCompatibleDC.Call(hdc)
	if srcDC == 0 {
		return
	}
	defer procDeleteDC.Call(srcDC)
	oldBmp, _, _ := procSelectObject.Call(srcDC, panelLogoBmp)
	defer procSelectObject.Call(srcDC, oldBmp)

	// BLENDFUNCTION packed as uint32: BlendOp=0 (AC_SRC_OVER), BlendFlags=0,
	// SourceConstantAlpha=255 (0xFF), AlphaFormat=1 (AC_SRC_ALPHA) -> 0x01FF0000
	const blendFunc uintptr = 0x01FF0000
	_, _, _ = procAlphaBlend.Call(
		hdc,
		uintptr(x), uintptr(y), uintptr(size), uintptr(size),
		srcDC,
		0, 0, uintptr(size), uintptr(size),
		blendFunc,
	)
}
