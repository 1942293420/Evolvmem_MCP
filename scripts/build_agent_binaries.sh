#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "usage: $0 <version> <out_dir>" >&2
  exit 2
fi

VER="$1"
OUT_DIR="$(cd "$(dirname "$2")" 2>/dev/null && pwd)/$(basename "$2")" || OUT_DIR="$2"
mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
GO_BIN="${GO:-$HOME/.local/go/bin/go}"
if ! command -v "$GO_BIN" >/dev/null 2>&1; then
  GO_BIN="go"
fi

cd "$REPO_ROOT/client/go"
export CGO_ENABLED=0

build_pair() {
  local goos="$1" goarch="$2" ext="$3"
  local dest="$OUT_DIR/${goos}-${goarch}"
  mkdir -p "$dest"
  GOOS="$goos" GOARCH="$goarch" "$GO_BIN" build -trimpath -ldflags "-s -w -X main.Version=${VER}" -o "$dest/evolvmem-agent${ext}" ./cmd/evolvmem-agent
  GOOS="$goos" GOARCH="$goarch" "$GO_BIN" build -trimpath -ldflags "-s -w" -o "$dest/evolvmem-bootstrap${ext}" ./cmd/evolvmem-bootstrap
}

build_pair windows amd64 .exe
GOOS=windows GOARCH=amd64 "$GO_BIN" build -trimpath -ldflags "-s -w -H=windowsgui" -o "$OUT_DIR/windows-amd64/evolvmem-tray.exe" ./cmd/evolvmem-tray

build_pair linux amd64 ""
build_pair darwin arm64 ""
build_pair darwin amd64 ""

echo "Built EvolvMem client binaries ($VER) into $OUT_DIR"
