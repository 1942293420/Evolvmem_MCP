// Package brand embeds the canonical transparent-background EvolvMem vector SVG
// and multi-DPI RGBA PNG icon assets shared by desktop executables, tray UI,
// and editor plugins.
package brand

import (
	"bytes"
	_ "embed"
	"image"
	"image/draw"
	"image/png"
	"math"
)

//go:embed assets/logo.svg
var LogoSVG string

//go:embed assets/logo_16.png
var png16 []byte

//go:embed assets/logo_20.png
var png20 []byte

//go:embed assets/logo_24.png
var png24 []byte

//go:embed assets/logo_32.png
var png32 []byte

//go:embed assets/logo_48.png
var png48 []byte

//go:embed assets/logo_64.png
var png64 []byte

// PNGForSize returns the best-matching pre-rendered transparent RGBA PNG asset
// for the requested pixel dimension (picking the smallest size >= targetPx to
// preserve maximum crispness, or 64px when larger).
func PNGForSize(targetPx int) []byte {
	switch {
	case targetPx <= 16:
		return png16
	case targetPx <= 20:
		return png20
	case targetPx <= 24:
		return png24
	case targetPx <= 32:
		return png32
	case targetPx <= 48:
		return png48
	default:
		return png64
	}
}

// DecodeNRGBA decodes the transparent brand icon resized cleanly to targetPx x targetPx.
func DecodeNRGBA(targetPx int) (*image.NRGBA, error) {
	if targetPx < 16 {
		targetPx = 16
	}
	if targetPx > 256 {
		targetPx = 256
	}
	srcImg, err := png.Decode(bytes.NewReader(PNGForSize(targetPx)))
	if err != nil {
		return nil, err
	}
	b := srcImg.Bounds()
	src := image.NewNRGBA(image.Rect(0, 0, b.Dx(), b.Dy()))
	draw.Draw(src, src.Bounds(), srcImg, b.Min, draw.Src)
	if b.Dx() == targetPx && b.Dy() == targetPx {
		return src, nil
	}
	return resizeBilinearPremul(src, targetPx, targetPx), nil
}

// resizeBilinearPremul resamples an NRGBA image in premultiplied alpha space so
// semi-transparent edges never pick up dark or light halo fringes.
func resizeBilinearPremul(src *image.NRGBA, dstW, dstH int) *image.NRGBA {
	srcW := src.Bounds().Dx()
	srcH := src.Bounds().Dy()
	dst := image.NewNRGBA(image.Rect(0, 0, dstW, dstH))
	scaleX := float64(srcW) / float64(dstW)
	scaleY := float64(srcH) / float64(dstH)

	sample := func(x, y int) (r, g, b, a float64) {
		if x < 0 {
			x = 0
		} else if x >= srcW {
			x = srcW - 1
		}
		if y < 0 {
			y = 0
		} else if y >= srcH {
			y = srcH - 1
		}
		off := y*src.Stride + x*4
		af := float64(src.Pix[off+3]) / 255.0
		return float64(src.Pix[off]) * af,
			float64(src.Pix[off+1]) * af,
			float64(src.Pix[off+2]) * af,
			af
	}

	clampByte := func(v float64) uint8 {
		if v <= 0 {
			return 0
		}
		if v >= 255 {
			return 255
		}
		return uint8(v + 0.5)
	}

	for dy := 0; dy < dstH; dy++ {
		sy := (float64(dy)+0.5)*scaleY - 0.5
		y0 := int(math.Floor(sy))
		fy := sy - float64(y0)
		for dx := 0; dx < dstW; dx++ {
			sx := (float64(dx)+0.5)*scaleX - 0.5
			x0 := int(math.Floor(sx))
			fx := sx - float64(x0)

			r00, g00, b00, a00 := sample(x0, y0)
			r10, g10, b10, a10 := sample(x0+1, y0)
			r01, g01, b01, a01 := sample(x0, y0+1)
			r11, g11, b11, a11 := sample(x0+1, y0+1)

			w00 := (1 - fx) * (1 - fy)
			w10 := fx * (1 - fy)
			w01 := (1 - fx) * fy
			w11 := fx * fy

			a := a00*w00 + a10*w10 + a01*w01 + a11*w11
			off := dy*dst.Stride + dx*4
			if a <= 1e-6 {
				continue
			}
			r := (r00*w00 + r10*w10 + r01*w01 + r11*w11) / a
			g := (g00*w00 + g10*w10 + g01*w01 + g11*w11) / a
			b := (b00*w00 + b10*w10 + b01*w01 + b11*w11) / a
			dst.Pix[off] = clampByte(r)
			dst.Pix[off+1] = clampByte(g)
			dst.Pix[off+2] = clampByte(b)
			dst.Pix[off+3] = clampByte(a * 255.0)
		}
	}
	return dst
}
