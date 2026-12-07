#!/bin/sh
set -eu

version=0.11.0
case "$(uname -s)" in
  Linux) platform=linux ;;
  Darwin) platform=darwin ;;
  *) echo 'Use the Windows or other prebuilt archive from the GitHub release.' >&2; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) arch=amd64 ;;
  arm64|aarch64) arch=arm64 ;;
  riscv64) arch=riscv64 ;;
  *) echo 'This architecture is unavailable in the pinned release.' >&2; exit 1 ;;
esac

asset="tg_${version}_${platform}_${arch}.tar.gz"
url="https://github.com/gotd/cli/releases/download/v${version}"
destination="${1:-$HOME/.local/bin}"
temporary=$(mktemp -d)
trap 'rm -rf "$temporary"' EXIT
curl -fsSL --retry 2 "$url/$asset" -o "$temporary/$asset"
curl -fsSL --retry 2 "$url/checksums.txt" -o "$temporary/checksums.txt"
awk -v asset="$asset" '$2 == asset { print; hits++ } END { if (hits != 1) exit 1 }' \
  "$temporary/checksums.txt" > "$temporary/asset.sha256"
(
  cd "$temporary"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c asset.sha256
  else
    shasum -a 256 -c asset.sha256
  fi
  tar -xzf "$asset" tg
)
mkdir -p "$destination"
install -m 755 "$temporary/tg" "$destination/tg"
printf 'Installed %s/tg\n' "$destination"
