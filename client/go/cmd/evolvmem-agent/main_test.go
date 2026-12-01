package main

import (
	"encoding/json"
	"fmt"
	"testing"
)

func TestCompactErrorCodesDedupAndCap(t *testing.T) {
	var raw []string
	for i := 0; i < 600; i++ {
		raw = append(raw, "upload_metadata_conflict: upload_metadata_conflict")
	}
	for i := 0; i < 150; i++ {
		raw = append(raw, "archive_base_unavailable: archive_base_unavailable")
	}
	for i := 0; i < 50; i++ {
		raw = append(raw, fmt.Sprintf("unique_error_%02d_very_long_detail_padding_0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", i))
	}
	out := compactErrorCodes(raw, 20)
	if len(out) > 21 {
		t.Fatalf("expected at most 21 entries, got %d", len(out))
	}
	if out[0] != "upload_metadata_conflict: upload_metadata_conflict (x600)" {
		t.Fatalf("unexpected top compacted error: %q", out[0])
	}
	if out[1] != "archive_base_unavailable: archive_base_unavailable (x150)" {
		t.Fatalf("unexpected second compacted error: %q", out[1])
	}
	b, err := json.Marshal(out)
	if err != nil {
		t.Fatal(err)
	}
	if len(b) >= 4096 {
		t.Fatalf("compacted error_codes JSON too large: %d bytes", len(b))
	}
}
