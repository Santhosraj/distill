#!/bin/sh
# Install distill-agent on Linux or macOS: downloads the release binary for this machine,
# checks its SHA-256, and puts it in ~/.distill/bin.
#
#   curl -fsSL https://github.com/Santhosraj/distill/releases/latest/download/install.sh | sh
#
# DISTILL_VERSION=v0.1.0 pins a release; DISTILL_BIN=/usr/local/bin changes the folder;
# DISTILL_DOWNLOAD_URL=https://mirror.example.com/distill downloads from your own mirror.
set -eu

repo="Santhosraj/distill"
version="${DISTILL_VERSION:-latest}"
bin_dir="${DISTILL_BIN:-$HOME/.distill/bin}"

fail() { echo "distill-agent: $*" >&2; exit 1; }

case "$(uname -s)" in
  Linux) os=linux ;;
  Darwin) os=macos ;;
  *) fail "no release for $(uname -s); on Windows use install.ps1, otherwise build from source (agent/README.md)" ;;
esac
case "$(uname -m)" in
  x86_64 | amd64) arch=x86_64 ;;
  arm64 | aarch64) arch=aarch64 ;;
  *) fail "no release for $(uname -m); build from source (agent/README.md)" ;;
esac
asset="distill-agent-$os-$arch"

if [ -n "${DISTILL_DOWNLOAD_URL:-}" ]; then
  base="${DISTILL_DOWNLOAD_URL%/}"
elif [ "$version" = latest ]; then
  base="https://github.com/$repo/releases/latest/download"
else
  base="https://github.com/$repo/releases/download/$version"
fi

fetch() {
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2"
  elif command -v wget >/dev/null 2>&1; then wget -qO "$2" "$1"
  else fail "needs curl or wget"; fi
}
sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

echo "Downloading $asset ($version)"
fetch "$base/$asset" "$tmp/$asset" || fail "download failed: $base/$asset"
fetch "$base/SHA256SUMS" "$tmp/SHA256SUMS" || fail "download failed: $base/SHA256SUMS"
expected=$(grep " \*\{0,1\}$asset\$" "$tmp/SHA256SUMS" | cut -d' ' -f1)
[ -n "$expected" ] || fail "$asset is not listed in SHA256SUMS"
[ "$expected" = "$(sha256 "$tmp/$asset")" ] || fail "checksum mismatch, not installing"

mkdir -p "$bin_dir"
chmod 755 "$tmp/$asset"
mv -f "$tmp/$asset" "$bin_dir/distill-agent"
echo "Installed $("$bin_dir/distill-agent" --version) to $bin_dir"

case ":$PATH:" in
  *":$bin_dir:"*) ;;
  *) echo "Add it to your PATH, e.g. in ~/.bashrc or ~/.zshrc:"
     echo "  export PATH=\"$bin_dir:\$PATH\"" ;;
esac
echo "Next: distill-agent login --url <your factory>"
