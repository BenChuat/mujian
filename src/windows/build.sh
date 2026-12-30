#!/bin/sh
# Usage: sh windows/build.sh [output.zip] [build-cache-directory]
set -eu
repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
out=${1:-"$repo/packages/windows-x64.zip"}
work=${2:-"$repo/.build/portable"}
mkdir -p "$work" "$(dirname -- "$out")"
work=$(CDPATH= cd -- "$work" && pwd)
outdir=$(CDPATH= cd -- "$(dirname -- "$out")" && pwd)
outname=$(basename -- "$out")
docker run --rm --network none -v "$repo/windows:/src:ro" -v "$work:/build" -w /src \
    -e CGO_ENABLED=0 -e GOOS=windows -e GOARCH=amd64 -e GOCACHE=/build/go-cache \
    "${GO_BUILD_IMAGE:-golang:1.26.5-alpine}" sh -ec '
    go build -trimpath -buildvcs=false -ldflags="-s -w -buildid=" -o /build/launcher.exe launcher/main_windows.go
    cp /usr/local/go/LICENSE /build/GO-LICENSE.txt'
docker run --rm \
    -v "$repo:/project:ro" -v "$work:/build" -v "$outdir:/out" \
    "${PYTHON_BUILD_IMAGE:-python:3.13-alpine}" python /project/windows/build.py \
    --output "/out/$outname" --cache /build/downloads --launcher /build/launcher.exe --go-license /build/GO-LICENSE.txt
