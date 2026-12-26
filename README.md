# mbot-editor

`mbot-editor` is a local MicroPython toolkit, USB dashboard, and Tauri v2 desktop app for the Makeblock mBot2 (CyberPi). It bundles modular MicroPython apps into standalone mBlock 5 project files (`.mblock`), streams live telemetry over USB on Linux and macOS, organizes local programs and the eight CyberPi program slots offline, and uploads MicroPython directly to the robot.

All Python tools use the Python standard library only. The local web dashboard bundles CodeMirror and runs completely offline. The monorepo is orchestrated with Bun workspaces and Turborepo.

## Repository layout

| Path | Content |
| --- | --- |
| `cyberpi/apps/<slug>/main.py` | Public starter MicroPython apps (`smart-rover` and `arm-diagnostics`). |
| `cyberpi/shared/motion.py` | Reusable driving, line following, ultrasonic wall braking, spin, and servo helpers. |
| `cyberpi/shared/servos.py` | Conservative default Smart World arm and claw servo ports and stops. |
| `cyberpi/template/cyberpi/` | The 9 entries of an mBlock 5.6.1 CyberPi project with empty Python code. |
| `packages/engine/` | Packaged Python engine (`mbot_editor`, `uv` project) holding CLI tools, Linux/macOS USB serial monitor, SQLite library, uploader, and dashboard assets. |
| `apps/desktop/` | Tauri v2 desktop application for macOS and Linux (including AppImage, `.deb`, and Arch/Omarchy `PKGBUILD`). See [apps/desktop/README.md](apps/desktop/README.md). |
| `tools/` | Thin CLI compatibility entrypoints (`mblock.py`, `mbot_usb.py`, `mbot_dashboard.py`). |
| `tests/` | `unittest` suite covering CLI tools, USB protocol, dashboard, version sync, apps, and repo hygiene. |
| `dist/` | Generated `.mblock` archives (gitignored). |

## Desktop app (Linux, Omarchy, and macOS)

The desktop shell in `apps/desktop/` wraps the Python engine with Tauri v2 and a bundled `uv` sidecar. On first launch in release builds, `uv` downloads a managed CPython 3.13 into the platform data directory and installs the bundled `mbot_editor` wheel; subsequent updates reinstall the wheel offline.

```sh
bun install
bun run dev:desktop
```

See [apps/desktop/README.md](apps/desktop/README.md) for Linux AppImage / `.deb` builds, the Arch/Omarchy `PKGBUILD` + udev rule (`1a86:7523`), and the macOS signing, notarization, and release workflow.

## Local user files and hardware calibration

Your personal apps, robot calibration, and dashboard library live outside the git repository so every user keeps a clean checkout across pulls, branches, and fresh clones.

The user data directory resolves in this order:

1. `$MBOT_EDITOR_HOME` (if set)
2. `~/Library/Application Support/mbot-editor` on macOS
3. `$XDG_DATA_HOME/mbot-editor` on Linux (if `XDG_DATA_HOME` is set)
4. `~/.local/share/mbot-editor` on Linux

Layout inside the user data directory:

| Path | Purpose |
| --- | --- |
| `library.sqlite3` | Dashboard programs, template preferences, 8-slot plan, and last USB snapshot. |
| `apps/<slug>/main.py` | Your local file-backed apps. Discovered alongside repo templates by `mblock.py` and the dashboard; your slug wins on conflict. |
| `shared/<module>.py` | Optional per-user overrides (for example `shared/servos.py` with your arm and claw mechanical stops). Resolved ahead of the repository's `shared/` during bundling. |

To calibrate servo limits for your own Smart World assembly without editing tracked files, copy `shared/servos.py` into `~/.local/share/mbot-editor/shared/servos.py` (or `$MBOT_EDITOR_HOME/shared/servos.py`) and adjust the angles there.

If you are upgrading from an older checkout that stored personal apps in tracked `apps/`, run:

```sh
python3 tools/mblock.py migrate
```

The command is idempotent: it copies missing apps and `servos.py` into your user data directory without overwriting existing local files, backs up `library.sqlite3` before any database update, and remaps any orphaned `app:<slug>` slot references.

## Live USB dashboard (Linux)

Connect the CyberPi over USB and disconnect it from mBlock. Start the local server from the repository root:

```sh
python3 tools/mbot_dashboard.py
```

Open [the dashboard](http://127.0.0.1:8765/) in your browser. You can plug in the robot before or after opening the page; the server reconnects automatically.

- [Standard](http://127.0.0.1:8765/#standard) displays chassis info, battery level, raw servo readings, and a 10, 30, or 60 second ultrasonic distance chart with a 15 cm braking reference line. Hover over the chart to inspect individual points. This view sends no motion commands.
- [Advanced](http://127.0.0.1:8765/#advanced) displays live telemetry panels on one page:

| Panel | Readings |
| --- | --- |
| Gamepad | All four joystick axes (`Lx`, `Ly`, `Rx`, `Ry`) and eleven buttons. Zero readings do not confirm a Bluetooth connection. |
| Orientation | Pitch, roll, yaw, accelerometer, gyroscope, and rotation on all three axes. |
| Motors | Speed, angle, and power of encoder motors `EM1` and `EM2`. |
| Quad RGB | RGB color, grayscale, and light intensity across all four zones, plus line status and tracking offset. |
| Arm and claw | 30-second comparison of `Ry` vs `S4` and `Rx` vs `S3`. Raw `servo_get` readings do not confirm mechanical position. |
| CyberPi | Built-in buttons, onboard joystick, motion flags, and the eight ultrasonic sensor LEDs. |
| Environment and system | Brightness, loudness, audio volume, CyberPi LED brightness, Wi-Fi state, language, tempo, and extra battery. |

The server shares a single USB serial connection across open tabs. In Advanced mode, distance, servos, and gamepad are read every cycle while other groups rotate. When the last Advanced tab closes, extra reads stop after a few seconds.

Click **Pause** to freeze updates. Pause or close all tabs to release the serial port within a few seconds. Click **Resume** to restart polling.

Pass `--port /dev/ttyUSB0` when multiple serial adapters are connected, or `--http-port 8766` if port `8765` is busy. Press `Ctrl+C` to stop the server.

## Program library and eight-slot planner

Open the [Library](http://127.0.0.1:8765/#library) tab to organize programs and plan the eight CyberPi slots offline.

- **My programs** holds programs saved in your local SQLite library. Create a program with **+ New**, import a `.py` file, or duplicate a template. Click any entry to open it in the editor.
- Each program row supports **Rename**, **Duplicate**, and **Archive**. Renaming keeps planned slot assignments; archiving clears them and lets you restore the program from **Archive**.
- **Templates** lists repository starter apps and your local file-backed apps from `<user-data>/apps/`. **Rename** updates the local display name across the library, slot plan, and editor **Examples** menu. **Remove** hides the template locally and clears its planned slots without modifying source files, copies, or the robot. Restore removed templates from **Archive**.
- **Planned program** saves your target assignment for each of the eight slots locally without touching the robot.
- **Last USB snapshot** shows the program names and active slot read from the CyberPi at the recorded timestamp. Connect the robot and click **Read slot names** to refresh it. A default name such as `Program3` can still refer to a slot in use; the dashboard never downloads program source code from the robot.

To upload a planned program, click **Open** on its slot row, select the same slot in the CyberPi menu, and upload from the Python tab. The server refuses the upload if the plan changed or if the CyberPi's active slot and startup filename do not match.

## Python editor and USB upload

Open the [Python](http://127.0.0.1:8765/#python) tab to edit and syntax-check MicroPython without connecting the robot.

1. Start from the **Hello mBot2** example, open a UTF-8 `.py` file, or choose a template from **Examples** (bundled automatically with `shared/` modules and any local overrides).
2. Click **Check syntax** to compile the code locally without executing it (editor limit: 64 KiB). Local Python syntax checking does not guarantee CyberPi MicroPython compatibility.
3. Click **Save** (`Ctrl+S`) to store the program in your library, even while unfinished, or **Export .py** to download a file. The browser also keeps the latest draft in `localStorage`.
4. Disconnect mBlock, connect the mBot2 over USB, select a replaceable user program slot on the CyberPi, and clear the wheels, arm, and claw. The robot may start moving as soon as upload finishes.
5. Click **Upload to robot**, verify the port, slot, and selected program name in the confirmation dialog, then click **Replace and upload**. Keep the page open and cable connected until **File received** appears.

The server yields telemetry during exclusive USB access and re-checks CyberPi settings before writing. Confirmations expire after two minutes and apply only to the confirmed source.

Transfers follow the CyberPi file protocol documented by [cyberpi-upload](https://github.com/aleksanm/cyberpi-upload) and [CyberPi Uploader](https://github.com/weare2plus3/cyberpi-uploader), staging to `/flash/_xx_main.py` and disabling the REPL during transfer just like mBlock.

## Querying the mBot2 from the command line (Linux)

Connect the CyberPi over a USB data cable and disconnect mBlock:

```sh
python3 tools/mbot_usb.py
```

By default this prints the port, firmware version, detected shield (`mbot2`), and battery level without changing modes or moving motors. Pass a reading name to query a single metric:

| Command | Reading |
| --- | --- |
| `python3 tools/mbot_usb.py distance` | Distance in cm from ultrasonic sensor 1. |
| `python3 tools/mbot_usb.py arm` | Raw `servo_get('S4')` reading. |
| `python3 tools/mbot_usb.py claw` | Raw `servo_get('S3')` reading. |
| `python3 tools/mbot_usb.py battery` | Battery level percentage. |
| `python3 tools/mbot_usb.py firmware` | CyberPi firmware version. |
| `python3 tools/mbot_usb.py shield` | Extension shield identifier. |

Auto-detection looks for USB-serial adapters with VID:PID `1a86:7523`. Use `--list` to inspect matching ports without opening them, and `--port` to pick one explicitly:

```sh
python3 tools/mbot_usb.py --list
python3 tools/mbot_usb.py --port /dev/ttyUSB0
```

## Working with `.mblock` files

### Unpack an mBlock 5 project

```sh
python3 tools/mblock.py unpack "MyProject.mblock" my-rover
```

By default this writes `<user-data>/apps/my-rover/main.py` so your git checkout stays clean. Pass `--out <path>` or `--apps-dir <dir>` to write elsewhere. The project must contain a single CyberPi device in Python mode. Note that unpacking a file produced by `pack` extracts the bundled script and does not restore `from shared.*` imports.

### Check apps

```sh
python3 tools/mblock.py check
python3 tools/mblock.py check smart-rover
python3 tools/mblock.py check --repo-only
```

`check` bundles each app with its imported `shared/` modules (applying any local `<user-data>/shared/` overrides unless `--repo-only` is passed), validates Python syntax, and verifies a full `.mblock` pack/unpack round trip.

### Pack `.mblock` archives

```sh
python3 tools/mblock.py pack smart-rover
python3 tools/mblock.py pack --all
```

Outputs are written atomically to `dist/<slug>.mblock` (or `--out <path>` for a single slug) and can be opened directly in mBlock 5.

### Create a new local app

1. Create `~/.local/share/mbot-editor/apps/<slug>/main.py` (or under `$MBOT_EDITOR_HOME/apps/`).
2. Run `python3 tools/mblock.py check <slug>`.
3. Run `python3 tools/mblock.py pack <slug>` or open it in the dashboard.

## Reusing `shared/motion.py`

A minimal driving and arm/claw app:

```python
import time

from shared.motion import (
    ARM_START,
    CLAW_START,
    LOOP_DELAY_S,
    apply_drive,
    is_wall_blocking,
    read_drive,
    read_servo_targets,
    set_servos,
)

arm = ARM_START
claw = CLAW_START
set_servos(arm_angle=arm)
time.sleep(0.05)
set_servos(claw_angle=claw)

while True:
    forward, turn, turbo = read_drive()
    if is_wall_blocking(forward):
        forward = 0
    apply_drive(forward, turn, turbo)

    new_arm, new_claw = read_servo_targets(arm, claw)
    if new_arm != arm:
        arm = new_arm
        set_servos(arm_angle=arm)
    if new_claw != claw:
        claw = new_claw
        set_servos(claw_angle=claw)

    time.sleep(LOOP_DELAY_S)
```

| Helper in `shared/motion.py` | Behavior |
| --- | --- |
| `read_drive()` | Reads D-pad, left stick, and `L1`, returning `(forward, turn, turbo)`. |
| `is_wall_blocking(forward)` | Returns `True` when moving forward toward an obstacle closer than `STOP_CM` (15 cm). |
| `apply_drive(forward, turn, turbo)` | Applies differential wheel power clamped to `-100..100`. |
| `apply_spin(power)` | Rotates the robot in place. |
| `follow_line(last_offset)` | Tracks the line with the Quad RGB sensor or searches toward `last_offset`, returning `(seen, offset)`. |
| `read_servo_targets(arm_angle, claw_angle, buttons=())` | Reads the right stick with per-axis priority for passed buttons, returning clamped target angles. |
| `set_servos(arm_angle, claw_angle)` | Clamps and sends any provided angle while leaving omitted servos untouched. |

Bundling rules enforced by `bundle_source`:

- Use top-level imports only, written as `from shared.<module> import <name>, ...` (no `import shared.<module>`, `*`, `as`, relative, or nested imports).
- Put every top-level import on its own line (inline trailing comments on import lines are removed during bundling).
- Keep top-level names unique across an app and all imported `shared/` modules.
- Write CyberPi-compatible MicroPython in `apps/` and `shared/` (avoid f-strings, type annotations, `:=`, and `match`).

## Starter example: `smart-rover`

`apps/smart-rover/main.py` demonstrates manual driving, ultrasonic braking, Quad RGB line following, Smart World arm and claw control, and animated LED modes. `apps/arm-diagnostics/main.py` isolates gamepad, cable, port, and servo issues without spinning the wheels.

| Hardware item | Default setting |
| --- | --- |
| Robot | Makeblock mBot2 with CyberPi |
| mBlock target | mBlock 5.6.1, `cyberpi` extension 1.1.46 |
| Gamepad | Makeblock Bluetooth Gamepad (`gamepad` module) |
| Smart World arm | Servo on `S4`, conservative default 10 deg (up) to 65 deg (down), start 35 deg |
| Smart World claw | Servo on `S3`, conservative default 95 deg (open) to 145 deg (closed), start 95 deg |
| Ultrasonic sensor | `mbuild.ultrasonic2.get(1)`, blocks forward motion below 15 cm |
| Drive motors | `mbot2.drive_power(left, -right)`, clamped to `-100..100` (`INVERT_FWD = True`, `TURN_SCALE = 0.45`) |

| Gamepad control | Action |
| --- | --- |
| D-pad or left stick (`Lx`, `Ly`) | Drive |
| Hold `L1` | Turbo (100% power instead of 55%) |
| `R1` | Toggle Quad RGB line following vs manual mode |
| Right stick up/down (`Ry`) | Raise or lower the arm |
| Right stick left/right (`Rx`) | Open or close the claw |
| `N1` | Toggle Police mode (`POLICE!`, red/white/blue light bar, silent) |
| `N2` | Toggle Worksite mode (`WORKSITE`, amber beacon, reverse `warning` beep) |
| `N3` | Toggle K2000 mode (`K2000`, red scanner, silent) |
| `N4` | Start or cancel Spin mode (`SPIN!`, 40 ticks / ~1.2 s rainbow spin + `wow`) |
| Hold `Start` then `N1` / `N3` | Raise or lower the arm |
| Hold `Start` then `N4` / `N2` | Open or close the claw |
| Tap `Start` alone | Play `laser` on release |

Wall braking overrides the display (`STOP WALL!`), LEDs (solid red), and forward drive in every mode, playing `warning` once each time blocking starts.

## Running tests

Run the full verification suite from the repository root:

```sh
python3 -m unittest discover -s tests -v
python3 tools/mblock.py check
python3 tools/mblock.py pack --all
```

## License and third-party notices

- **mbot-editor** is licensed under the [MIT License](LICENSE).
- **CodeMirror 5.65.20** in `packages/engine/src/mbot_editor/dashboard/vendor/` is licensed under the [MIT License](packages/engine/src/mbot_editor/dashboard/vendor/CodeMirror-LICENSE). `codemirror.min.js` bundles `lib/codemirror.js` and `mode/python/python.js` (minified with Terser 5.44.1), paired with `lib/codemirror.css`.
- **CyberPi mBlock 5.6.1 project template** in `cyberpi/template/cyberpi/` contains structural project metadata and default Scratch/Makeblock stage assets extracted from Makeblock mBlock 5.6.1 (`cyberpi` extension 1.1.46) solely to generate valid `.mblock` archives compatible with mBlock 5. Those template assets remain the property of their respective copyright holders (Makeblock / Scratch).
