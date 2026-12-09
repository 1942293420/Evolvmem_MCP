package brand

import (
	"strings"
	"testing"
)

func TestLogoSVGIsTransparent(t *testing.T) {
	if !strings.Contains(LogoSVG, `viewBox="0 0 512 512"`) {
		t.Fatalf("LogoSVG missing expected viewBox")
	}
	if strings.Contains(LogoSVG, "<rect") {
		t.Fatalf("LogoSVG must stay 100%% transparent with no background <rect>")
	}
}

func TestEmbeddedPNGsHaveTransparentCorners(t *testing.T) {
	for _, sz := range []int{16, 20, 24, 32, 36, 48, 64} {
		img, err := DecodeNRGBA(sz)
		if err != nil {
			t.Fatalf("DecodeNRGBA(%d) failed: %v", sz, err)
		}
		if img.Bounds().Dx() != sz || img.Bounds().Dy() != sz {
			t.Fatalf("DecodeNRGBA(%d) returned %dx%d", sz, img.Bounds().Dx(), img.Bounds().Dy())
		}
		corners := [][2]int{{0, 0}, {sz - 1, 0}, {0, sz - 1}, {sz - 1, sz - 1}}
		for _, c := range corners {
			a := img.NRGBAAt(c[0], c[1]).A
			if a != 0 {
				t.Fatalf("size %d corner (%d,%d) alpha=%d, want 0 (transparent)", sz, c[0], c[1], a)
			}
		}
		center := img.NRGBAAt(sz/2, sz/2)
		if center.A < 150 {
			t.Fatalf("size %d center alpha=%d too low, expected luminous center starlight", sz, center.A)
		}
	}
}
