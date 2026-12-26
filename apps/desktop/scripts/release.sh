#!/usr/bin/env bash
set -euo pipefail

# End-to-end release ceremony modeled after Shpigford/nurb:
# - Runs on macOS with Developer ID signing, Apple notarization, and the updater signing key.
# - Builds signed & notarized macOS bundles (Apple Silicon + optional Intel).
# - Downloads the Linux AppImage & .deb built by .github/workflows/linux.yml on Ubuntu 22.04,
#   and signs the AppImage with the Tauri updater key.
# - Uploads everything to a draft GitHub release vX.Y.Z, publishes it once complete, and
#   updates the rolling desktop-latest tag with latest.json for tauri-plugin-updater.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DESKTOP="$SCRIPT_DIR/.."
REPO_ROOT="$(cd "$DESKTOP/../.." && pwd)"
cd "$DESKTOP"

[ "$(uname -s)" = Darwin ] || { echo "release.sh must run on macOS" >&2; exit 1; }

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

GITHUB_REPO="${GITHUB_REPO:?Set GITHUB_REPO (owner/repo) in apps/desktop/.env}"
APPLE_SIGNING_IDENTITY="${APPLE_SIGNING_IDENTITY:?Set APPLE_SIGNING_IDENTITY in apps/desktop/.env}"
TAURI_SIGNING_PRIVATE_KEY="${TAURI_SIGNING_PRIVATE_KEY:?Set TAURI_SIGNING_PRIVATE_KEY in apps/desktop/.env}"
TAURI_SIGNING_PRIVATE_KEY="${TAURI_SIGNING_PRIVATE_KEY/#\~/$HOME}"
TAURI_SIGNING_PRIVATE_KEY_PASSWORD="${TAURI_SIGNING_PRIVATE_KEY_PASSWORD:-}"

# Support either App Store Connect API key or Apple ID + app-specific password for notarization.
if [ -n "${APPLE_API_KEY:-}" ] || [ -n "${APPLE_API_ISSUER:-}" ] || [ -n "${APPLE_API_KEY_PATH:-}" ]; then
  APPLE_API_KEY="${APPLE_API_KEY:?Set APPLE_API_KEY in apps/desktop/.env}"
  APPLE_API_ISSUER="${APPLE_API_ISSUER:?Set APPLE_API_ISSUER in apps/desktop/.env}"
  APPLE_API_KEY_PATH="${APPLE_API_KEY_PATH:?Set APPLE_API_KEY_PATH in apps/desktop/.env}"
  APPLE_API_KEY_PATH="${APPLE_API_KEY_PATH/#\~/$HOME}"
  export APPLE_API_KEY APPLE_API_ISSUER APPLE_API_KEY_PATH
elif [ -n "${APPLE_ID:-}" ] || [ -n "${APPLE_PASSWORD:-}" ] || [ -n "${APPLE_TEAM_ID:-}" ]; then
  APPLE_ID="${APPLE_ID:?Set APPLE_ID in apps/desktop/.env}"
  APPLE_PASSWORD="${APPLE_PASSWORD:?Set APPLE_PASSWORD (app-specific password) in apps/desktop/.env}"
  APPLE_TEAM_ID="${APPLE_TEAM_ID:?Set APPLE_TEAM_ID in apps/desktop/.env}"
  export APPLE_ID APPLE_PASSWORD APPLE_TEAM_ID
else
  echo "Set notarization credentials in apps/desktop/.env (either APPLE_API_KEY/APPLE_API_ISSUER/APPLE_API_KEY_PATH or APPLE_ID/APPLE_PASSWORD/APPLE_TEAM_ID)." >&2
  exit 1
fi

export APPLE_SIGNING_IDENTITY
export TAURI_SIGNING_PRIVATE_KEY TAURI_SIGNING_PRIVATE_KEY_PASSWORD

for tool in bun uv cargo gh xcrun; do
  command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done

if grep -q "REPLACE_WITH_TAURI_SIGNER_PUBLIC_KEY" "$DESKTOP/src-tauri/tauri.conf.json"; then
  echo "Configure plugins.updater.pubkey and endpoints in apps/desktop/src-tauri/tauri.conf.json first." >&2
  exit 1
fi

case "$(gh repo view "$GITHUB_REPO" --json viewerPermission -q .viewerPermission 2>/dev/null || true)" in
  ADMIN|MAINTAIN|WRITE) ;;
  *) echo "gh cannot write to $GITHUB_REPO. Run 'gh auth login' first." >&2; exit 1 ;;
esac

VERSION="$(sed -n 's/^  "version": "\(.*\)",$/\1/p' "$DESKTOP/src-tauri/tauri.conf.json" | head -1)"
TAG="v${VERSION}"
COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD)"

echo "Releasing mBot Editor ${TAG} from ${COMMIT}"

# Ensure version sync & engine tests pass before building.
cd "$REPO_ROOT"
python3 -m unittest discover -s tests -v
bun install --frozen-lockfile
bun run --filter @mbot-editor/desktop stage

# Build signed & notarized macOS Apple Silicon bundle (+ Intel if MACOS_TARGETS overrides).
MACOS_TARGETS="${MACOS_TARGETS:-aarch64-apple-darwin x86_64-apple-darwin}"
STAGE_OUT="$(mktemp -d "${TMPDIR:-/tmp}/mbot-release-${VERSION}.XXXXXX")"
trap 'rm -rf "$STAGE_OUT"' EXIT

notarize_and_staple_dmg() {
  local dmg="$1"
  echo "Notarizing DMG: $(basename "$dmg")"
  if [ -n "${APPLE_API_KEY:-}" ]; then
    xcrun notarytool submit "$dmg" \
      --key "$APPLE_API_KEY_PATH" \
      --key-id "$APPLE_API_KEY" \
      --issuer "$APPLE_API_ISSUER" \
      --wait
  else
    xcrun notarytool submit "$dmg" \
      --apple-id "$APPLE_ID" \
      --password "$APPLE_PASSWORD" \
      --team-id "$APPLE_TEAM_ID" \
      --wait
  fi
  xcrun stapler staple "$dmg"
  xcrun stapler validate "$dmg"
  spctl -a -vv -t open --context context:primary-signature "$dmg"
}

cd "$DESKTOP"
for target in $MACOS_TARGETS; do
  echo "Building macOS target: $target"
  MBOT_BUILD_TARGET="$target" bun run tauri build --target "$target" --bundles app,dmg
  bundle_dir="$DESKTOP/src-tauri/target/$target/release/bundle"

  dmg_src="$(find "$bundle_dir/dmg" -maxdepth 1 -name "*.dmg" | head -1)"
  tar_src="$(find "$bundle_dir/macos" -maxdepth 1 -name "*.app.tar.gz" | head -1)"
  sig_src="${tar_src}.sig"

  if [ "$target" = "aarch64-apple-darwin" ]; then
    dmg_out="$STAGE_OUT/mbot-editor-macos-arm64.dmg"
    cp "$dmg_src" "$dmg_out"
    cp "$tar_src" "$STAGE_OUT/mbot-editor-aarch64.app.tar.gz"
    cp "$sig_src" "$STAGE_OUT/mbot-editor-aarch64.app.tar.gz.sig"
  else
    dmg_out="$STAGE_OUT/mbot-editor-macos-x64.dmg"
    cp "$dmg_src" "$dmg_out"
    cp "$tar_src" "$STAGE_OUT/mbot-editor-x86_64.app.tar.gz"
    cp "$sig_src" "$STAGE_OUT/mbot-editor-x86_64.app.tar.gz.sig"
  fi
  notarize_and_staple_dmg "$dmg_out"
done

# Wait for and download Linux bundles built by CI on Ubuntu 22.04 for this commit.
echo "Fetching Linux CI artifacts for commit ${COMMIT}..."
LINUX_RUN_ID="$(gh run list -R "$GITHUB_REPO" --workflow linux.yml --commit "$COMMIT" --json databaseId,status,conclusion -q '.[0].databaseId')"
if [ -n "$LINUX_RUN_ID" ]; then
  gh run watch "$LINUX_RUN_ID" -R "$GITHUB_REPO" --exit-status
  mkdir -p "$STAGE_OUT/linux-ci"
  gh run download "$LINUX_RUN_ID" -R "$GITHUB_REPO" -n mbot-editor-linux-x64 -D "$STAGE_OUT/linux-ci"

  appimage_ci="$(find "$STAGE_OUT/linux-ci" -name "*.AppImage" | head -1)"
  deb_ci="$(find "$STAGE_OUT/linux-ci" -name "*.deb" | head -1)"

  if [ -n "$appimage_ci" ]; then
    cp "$appimage_ci" "$STAGE_OUT/mbot-editor-linux-x86_64.AppImage"
    env -u TAURI_SIGNING_PRIVATE_KEY bun run tauri signer sign \
      -f "$TAURI_SIGNING_PRIVATE_KEY" \
      --app-version "$VERSION" \
      "$STAGE_OUT/mbot-editor-linux-x86_64.AppImage"
  fi
  if [ -n "$deb_ci" ]; then
    cp "$deb_ci" "$STAGE_OUT/mbot-editor-linux-amd64.deb"
  fi
  rm -rf "$STAGE_OUT/linux-ci"
else
  echo "Warning: No linux.yml CI run found for ${COMMIT}; continuing with macOS artifacts only." >&2
fi

# Generate latest.json for tauri-plugin-updater pointing at this release's signed artifacts.
PUB_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
BASE_URL="https://github.com/${GITHUB_REPO}/releases/download/${TAG}"
python3 - "$STAGE_OUT" "$VERSION" "$PUB_DATE" "$BASE_URL" <<'PY'
import json, sys
from pathlib import Path

stage, version, pub_date, base_url = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
platforms = {}
mapping = {
    "darwin-aarch64": "mbot-editor-aarch64.app.tar.gz",
    "darwin-x86_64": "mbot-editor-x86_64.app.tar.gz",
    "linux-x86_64": "mbot-editor-linux-x86_64.AppImage",
}
for key, filename in mapping.items():
    sig_file = stage / f"{filename}.sig"
    if (stage / filename).is_file() and sig_file.is_file():
        platforms[key] = {
            "signature": sig_file.read_text(encoding="utf-8").strip(),
            "url": f"{base_url}/{filename}",
        }
manifest = {
    "version": version,
    "notes": f"mBot Editor {version}",
    "pub_date": pub_date,
    "platforms": platforms,
}
(stage / "latest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY

# Create draft release, upload all assets, then publish atomically.
ASSETS=()
for f in "$STAGE_OUT"/*; do
  [ "$(basename "$f")" = "latest.json" ] && continue
  ASSETS+=("$f")
done

gh release create "$TAG" "${ASSETS[@]}" \
  -R "$GITHUB_REPO" \
  --target "$COMMIT" \
  --title "mBot Editor ${TAG}" \
  --generate-notes \
  --draft

gh release edit "$TAG" -R "$GITHUB_REPO" --draft=false

# Update the rolling desktop-latest prerelease holding only latest.json.
if gh release view desktop-latest -R "$GITHUB_REPO" >/dev/null 2>&1; then
  gh release upload desktop-latest "$STAGE_OUT/latest.json" -R "$GITHUB_REPO" --clobber
else
  gh release create desktop-latest "$STAGE_OUT/latest.json" \
    -R "$GITHUB_REPO" \
    --target "$COMMIT" \
    --title "Desktop updater feed" \
    --notes "Rolling latest.json manifest for desktop auto-updates." \
    --prerelease
fi

echo "Published ${TAG} and updated desktop-latest/latest.json."
