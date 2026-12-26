#!/bin/sh
# Build Linux desktop bundles (.AppImage and .deb) into apps/desktop/dist-linux.
# Publishes nothing: no git tag, no GitHub release, no updater feed.
#
# Requires: Rust, Bun, uv, and WebKitGTK 4.1 development libraries.
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
desktop="$here/.."
repo="$(cd "$desktop/../.." && pwd)"

[ "$(uname -s)" = Linux ] || { echo "release-linux: run this on Linux" >&2; exit 1; }
for tool in cargo bun uv; do
  command -v "$tool" >/dev/null || { echo "release-linux: $tool is not on PATH" >&2; exit 1; }
done

version="$(sed -n 's/^  "version": "\(.*\)",$/\1/p' "$desktop/src-tauri/tauri.conf.json" | head -1)"
arch="$(uname -m)"

cd "$repo"
bun install --frozen-lockfile
bun run --filter @mbot-editor/desktop stage

cd "$desktop"
# tauri.linux.conf.json is merged automatically on Linux.
bun run tauri build --bundles deb,appimage

bundle="$desktop/src-tauri/target/release/bundle"
out="$desktop/dist-linux"
mkdir -p "$out"

appimage_arch="$([ "$arch" = x86_64 ] && echo amd64 || echo "$arch")"
deb_arch="$(dpkg --print-architecture 2>/dev/null || { [ "$arch" = aarch64 ] && echo arm64 || echo "$appimage_arch"; })"

appimage_src="$(find "$bundle/appimage" -maxdepth 1 -name "*_${version}_${appimage_arch}.AppImage" | head -1)"
deb_src="$(find "$bundle/deb" -maxdepth 1 -name "*_${version}_${deb_arch}.deb" | head -1)"

[ -n "$appimage_src" ] && cp "$appimage_src" "$out/mbot-editor-${version}-${arch}.AppImage"
[ -n "$deb_src" ] && cp "$deb_src" "$out/mbot-editor-${version}-${arch}.deb"

(cd "$out" && sha256sum "mbot-editor-${version}-${arch}".* > "SHA256SUMS-${version}-${arch}")
echo "release-linux: built into $out"
ls -la "$out"
