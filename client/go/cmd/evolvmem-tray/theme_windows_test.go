//go:build windows

package main

import (
	"image/png"
	"os"
	"path/filepath"
	"testing"
)

func TestGalaxyTaskbar(t *testing.T) {
	for _, size := range []int{16, 20, 24, 32, 48, 64} {
		day, err := orbitImage(size, true)
		if err != nil {
			t.Fatal(err)
		}
		night, err := orbitImage(size, false)
		if err != nil {
			t.Fatal(err)
		}
		if day.NRGBAAt(0, 0).A != 0 || night.NRGBAAt(0, 0).A != 0 {
			t.Fatal("opaque edge")
		}
		before := day.NRGBAAt(size/2-1, size/2)
		if before.A < 130 {
			t.Fatal("missing star", size, before)
		}
		darkPixels := 0
		for i := 0; i < len(day.Pix); i += 4 {
			if day.Pix[i+3] > 160 && int(day.Pix[i])+20 < int(night.Pix[i]) {
				darkPixels++
			}
		}
		if darkPixels < size {
			t.Fatal("insufficient contrast", size, darkPixels)
		}
		overlayStatusDot(day, 34, 197, 94)
		if before != day.NRGBAAt(size/2-1, size/2) {
			t.Fatal("badge covers star")
		}
		if out := os.Getenv("EVOLVMEM_ICON_TEST_DIR"); out != "" && size == 24 {
			file, err := os.Create(filepath.Join(out, "tray-light.png"))
			if err != nil {
				t.Fatal(err)
			}
			defer file.Close()
			if err = png.Encode(file, day); err != nil {
				t.Fatal(err)
			}
		}
	}
	initBrandIcons()
	defer releaseBrandIcons()
	if iconAppSmall == 0 || iconAppLarge == 0 || iconGreen == 0 || iconRed == 0 || iconYellow == 0 {
		t.Fatal("missing HICON")
	}
	if taskbarSets[lightTaskbar()].large != iconAppLarge {
		t.Fatal("wrong shell icon")
	}
	t.Log("light taskbar", lightTaskbar())
}
