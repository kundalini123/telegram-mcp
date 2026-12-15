#!/bin/sh
# Build the video client from the same commit as the official v0.11.0 CLI.
# No private configuration, application secrets or session files are required.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
out=${1:-"$PWD"}
mkdir -p "$out"
out=$(CDPATH= cd -- "$out" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
revision=ed990651fb1dfbf7c18b6f8fe611f40baadfa970
cd "$tmp"
curl -fsSL --retry 3 "https://codeload.github.com/gotd/cli/tar.gz/$revision" -o cli.tar.gz
echo '6c10af5d7a34f221cf0d3a55abc6f4603debb937d73f85fe52d85fd620236e01  cli.tar.gz' > source.sha256
if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c source.sha256
else
    shasum -a 256 -c source.sha256
fi
tar -xzf cli.tar.gz
cd "cli-$revision"
git apply "$root/video.patch"
cp "$root/video/"*.go cmd/tg/
export CGO_ENABLED=0 GOWORK=off GOFLAGS=''
# Do not exercise macOS Keychain migration on the build host.
go test -mod=readonly -skip '^TestKeychainMigration$' ./...
if [ "$#" -gt 0 ]; then shift; fi
if [ "$#" -eq 0 ]; then set -- "$(go env GOOS)_$(go env GOARCH)"; fi
for platform in "$@"; do
    case "$platform" in
        darwin_amd64|darwin_arm64|linux_amd64|linux_arm64|linux_riscv64) ;;
        *) echo "Unsupported platform: $platform" >&2; exit 1 ;;
    esac
    echo "Building $platform"
    GOOS=${platform%_*} GOARCH=${platform#*_} go build -mod=readonly -buildvcs=false \
        -trimpath -ldflags="-s -w" -o "$tmp/tg" ./cmd/tg
    gzip -n -c "$tmp/tg" > "$out/tg-video_$platform.gz"
done
