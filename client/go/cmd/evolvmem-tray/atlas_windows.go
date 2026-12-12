//go:build windows

package main

import (
	"embed"
	"image"
	"image/draw"
	_ "image/jpeg"
	_ "image/png"
	"math"
)

//go:embed sky/*
var skyFiles embed.FS

type bitmapKey struct {
	file                string
	cell, width, height int
}

var skyBitmaps = map[bitmapKey]uintptr{}
var originals = map[string]*image.NRGBA{}

func readSky(file string) (*image.NRGBA, error) {
	if old := originals[file]; old != nil {
		return old, nil
	}
	f, err := skyFiles.Open("sky/" + file)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	frame, _, err := image.Decode(f)
	if err != nil {
		return nil, err
	}
	out := image.NewNRGBA(frame.Bounds())
	draw.Draw(out, out.Bounds(), frame, image.Point{}, draw.Src)
	originals[file] = out
	return out, nil
}

func orbitImage(dim int, light bool) (*image.NRGBA, error) {
	file := "orbit.png"
	if light {
		file = "orbit-light.png"
	}
	return sampleSky(bitmapKey{file, 0, dim, dim})
}

// Box-filter the premultiplied colors once per DPI to preserve small stars and fine strokes.
func sampleSky(k bitmapKey) (*image.NRGBA, error) {
	src, err := readSky(k.file)
	if err != nil {
		return nil, err
	}
	ox, oy, sw, sh := 0, 0, src.Rect.Dx(), src.Rect.Dy()
	switch k.file {
	case "stars.png":
		sw /= 3
		sh /= 3
		ox = (k.cell % 3) * sw
		oy = (k.cell / 3) * sh
	case "icons.png":
		sw = sh
		ox = sw * k.cell
	}
	dst := image.NewNRGBA(image.Rect(0, 0, k.width, k.height))
	dx, dy := float64(sw)/float64(k.width), float64(sh)/float64(k.height)
	for y := 0; y < k.height; y++ {
		y0, y1 := float64(y)*dy, float64(y+1)*dy
		for x := 0; x < k.width; x++ {
			x0, x1 := float64(x)*dx, float64(x+1)*dx
			var a, r, g, b float64
			for sy := int(y0); sy < sh && float64(sy) < y1; sy++ {
				wy := math.Min(float64(sy+1), y1) - math.Max(float64(sy), y0)
				for sx := int(x0); sx < sw && float64(sx) < x1; sx++ {
					p := (sy+oy)*src.Stride + (sx+ox)*4
					wa := wy * (math.Min(float64(sx+1), x1) - math.Max(float64(sx), x0)) * float64(src.Pix[p+3])
					a += wa
					r += wa * float64(src.Pix[p])
					g += wa * float64(src.Pix[p+1])
					b += wa * float64(src.Pix[p+2])
				}
			}
			if a > 0 {
				p := y*dst.Stride + x*4
				dst.Pix[p], dst.Pix[p+1], dst.Pix[p+2], dst.Pix[p+3] = byte(r/a+.5), byte(g/a+.5), byte(b/a+.5), byte(a/(dx*dy)+.5)
			}
		}
	}
	return dst, nil
}

func paintSkyImage(dc uintptr, file string, cell int, x, y, width, height int32) {
	if width <= 0 || height <= 0 {
		return
	}
	k := bitmapKey{file, cell, int(width), int(height)}
	bmp := skyBitmaps[k]
	if bmp == 0 {
		img, err := sampleSky(k)
		if err != nil {
			return
		}
		bmp = createDIBFromNRGBA(img, true)
		if bmp == 0 {
			return
		}
		skyBitmaps[k] = bmp
	}
	src, _, _ := procCreateCompatibleDC.Call(dc)
	if src == 0 {
		return
	}
	old, _, _ := procSelectObject.Call(src, bmp)
	procAlphaBlend.Call(dc, uintptr(x), uintptr(y), uintptr(width), uintptr(height), src, 0, 0, uintptr(width), uintptr(height), 0x01ff0000)
	procSelectObject.Call(src, old)
	procDeleteDC.Call(src)
}
func disposeSky() {
	for k, b := range skyBitmaps {
		procDeleteObject.Call(b)
		delete(skyBitmaps, k)
	}
}
