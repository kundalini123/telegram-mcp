#!/bin/sh
set -eu

version=0.11.0
release=v0.2.1
case "$(uname -s)" in
  Linux) platform=linux ;;
  Darwin) platform=darwin ;;
  *) echo 'This installer supports macOS and Linux.' >&2; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  arm64|aarch64) arch=arm64 ;;
  riscv64) arch=riscv64 ;;
  *) echo 'This architecture is unavailable in the pinned release.' >&2; exit 1 ;;
esac

root=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
destination=${1:-"$HOME/.local/bin"}
cache=${2:-}
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT

fetch() {
  name=$1
  base=$2
  awk -v asset="$name" '$2 == asset { print; hits++ } END { if (hits != 1) exit 1 }' \
    "$root/checksums.txt" > "$temporary/asset.sha256"
  if [ -n "$cache" ]; then
    cp "$cache/$name" "$temporary/$name"
  else
    curl -fsSL --retry 3 --max-time 180 "$base/$name" -o "$temporary/$name"
  fi
  (
    cd "$temporary"
    if command -v sha256sum >/dev/null 2>&1; then
      sha256sum -c asset.sha256
    else
      shasum -a 256 -c asset.sha256
    fi
  )
}

asset="tg_${version}_${platform}_${arch}.tar.gz"
media="tg-video_${platform}_${arch}.gz"
fetch "$asset" "https://github.com/gotd/cli/releases/download/v$version"
fetch "$media" "https://github.com/kundalini123/telegram-mcp/releases/download/$release"
tar -xzf "$temporary/$asset" -C "$temporary" tg
gzip -dc "$temporary/$media" > "$temporary/tg-video"
mkdir -p "$destination"
install -m 755 "$temporary/tg" "$destination/tg-upstream"
install -m 755 "$temporary/tg-video" "$destination/tg"
printf 'Installed %s/tg and %s/tg-upstream\n' "$destination" "$destination"
if ! command -v ffprobe >/dev/null 2>&1; then
  echo 'Video uploads require ffprobe (FFmpeg) on PATH.' >&2
fi
