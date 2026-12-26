# mBot Editor Desktop

A Tauri v2 desktop wrapper around the `mbot-editor` Python engine for macOS and Linux (including Omarchy / Arch Linux and Debian/Ubuntu), modeled after [Shpigford/nurb](https://github.com/Shpigford/nurb).

## Development setup

Prerequisites:
- [Bun](https://bun.sh) 1.5+
- [uv](https://docs.astral.sh/uv/)
- Rust toolchain (`cargo`, `rustc`)
- On Linux: WebKitGTK 4.1 & GTK 3 dev libraries (Arch/Omarchy: `sudo pacman -S webkit2gtk-4.1 gtk3 librsvg`; Ubuntu/Debian: `libwebkit2gtk-4.1-dev libgtk-3-dev librsvg2-dev`)
- On macOS: Xcode Command Line Tools

From the repository root:

```sh
bun install
bun run dev:desktop
```

In debug builds, the supervisor runs the engine directly out of `packages/engine` via `uv run`, so no first-launch provisioning is required.

## First-launch provisioning model

Release builds never depend on the host system's Python:
1. `bun run stage` builds the pure-Python `mbot_editor` wheel into `src-tauri/resources/` and downloads a SHA-256 verified `uv` sidecar into `src-tauri/binaries/`.
2. On first launch, the bundled `uv` sidecar downloads a managed CPython 3.13 into `<data-dir>/runtime/python`, creates `<data-dir>/runtime/venv`, and installs the bundled wheel.
3. `provisioned.json` tracks the Python version, lock hash, and wheel SHA-256. Subsequent app updates on the same Python version reinstall only the wheel completely offline.
4. User data (`library.sqlite3`, local `apps/`, local `shared/servos.py`) lives in the shared user data directory (`~/Library/Application Support/mbot-editor` on macOS, `~/.local/share/mbot-editor` on Linux, or `$MBOT_EDITOR_HOME`), so the desktop app and CLI share one library.

## Linux & Omarchy packaging

- **AppImage & `.deb`**: `.github/workflows/linux.yml` builds both on Ubuntu 22.04 for broad glibc compatibility, and `apps/desktop/scripts/release-linux.sh` builds them locally. The `.deb` bundles the CyberPi CH340 udev rule (`99-mbot-cyberpi.rules`).
- **Omarchy / Arch Linux**: `apps/desktop/packaging/arch/PKGBUILD` packages the official AppImage into `/opt/mbot-editor`, creates `/usr/bin/mbot-editor`, installs the desktop launcher entry and icon, and installs `/usr/lib/udev/rules.d/99-mbot-cyberpi.rules` so the CyberPi USB adapter (`1a86:7523`) works immediately without manual `uucp` group changes.
- **Wayland / Hyprland note**: If WebKitGTK displays a blank window on certain NVIDIA/Wayland drivers, launch with `WEBKIT_DISABLE_DMABUF_RENDERER=1 mbot-editor`.

## Release ceremony (macOS + Linux)

1. Bump the version consistently in:
   - `package.json`
   - `packages/engine/pyproject.toml`
   - `packages/engine/src/mbot_editor/__init__.py`
   - `packages/engine/package.json`
   - `apps/desktop/package.json`
   - `apps/desktop/src-tauri/Cargo.toml`
   - `apps/desktop/src-tauri/tauri.conf.json`
   - `apps/desktop/packaging/arch/PKGBUILD`
   (Verified automatically by `tests/test_version_sync.py`.)
2. Generate a Tauri updater signing key once:
   ```sh
   bun run --filter @mbot-editor/desktop tauri signer generate -w ~/.tauri/mbot-editor.key
   ```
   Paste the public key and your GitHub repository slug into `apps/desktop/src-tauri/tauri.conf.json`.
3. Copy `apps/desktop/.env.example` to `apps/desktop/.env` with your Developer ID identity, App Store Connect API key, and updater private key path.
4. Push the version bump commit to `main` so `.github/workflows/linux.yml` produces the Ubuntu 22.04 AppImage and `.deb`, then run on macOS:
   ```sh
   ./apps/desktop/scripts/release.sh
   ```
