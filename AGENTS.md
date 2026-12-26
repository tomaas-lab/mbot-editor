# mbot-editor agent reference

This repository holds MicroPython apps, shared motion helpers, CLI packaging tools, and a local Linux USB dashboard for a Makeblock mBot2 (CyberPi). `tools/mblock.py` converts apps to and from mBlock 5 project files (`.mblock`).

## Layout

| Path | Content |
| --- | --- |
| `apps/<slug>/main.py` | Public starter apps (`smart-rover`, `arm-diagnostics`). |
| `shared/<module>.py` | Code shared across apps. `shared/motion.py` holds driving, line following, wall detection, spin, and servo control. `shared/servos.py` holds conservative starter servo limits. |
| `template/cyberpi/` | The 9 entries of an mBlock 5.6.1 project. `codes.python` is empty in `project.json` and `mscratch.json`. |
| `tools/mblock.py` | The `unpack`, `pack`, `check`, and `migrate` commands plus unified user data path resolution (`MBOT_EDITOR_HOME` / `XDG_DATA_HOME`). Python standard library only. |
| `tools/mbot_usb.py` | Linux USB serial reads from CyberPi. Run with `--list` to enumerate adapters without opening them. |
| `tools/mbot_library.py` | SQLite storage for local programs, template metadata, the 8-slot plan, and the last USB snapshot. Use a temporary database and `data_dir` for tests. |
| `tools/mbot_dashboard.py` and `tools/dashboard/` | Local dashboard and Python editor. A single monitor shares the serial port across active tabs. |
| `tests/` | `unittest` suite covering CLI tools, USB protocol, dashboard, apps (`test_smart_rover.py`, `test_arm_diagnostics.py`), and repository hygiene (`test_repo_hygiene.py`). |
| `dist/` | Generated `.mblock` files. Git ignores this directory. Do not edit it. |

## Local user data directory

User-owned data lives outside the repository under `$MBOT_EDITOR_HOME` (falling back to `$XDG_DATA_HOME/mbot-editor` or `~/.local/share/mbot-editor`):

- `library.sqlite3`: saved programs, template metadata overrides, 8-slot plan, and dated USB snapshot.
- `apps/<slug>/main.py`: user's local file-backed apps. `discover_apps()` merges repo `apps/` and user `apps/` with user slugs winning on collision. `unpack` writes here by default when `--apps-dir` and `--out` are omitted.
- `shared/<module>.py`: per-user overrides (such as `servos.py` calibration). `bundle_source()` searches user `shared/` before repo `shared/` unless an explicit `shared_dir` is passed or `include_user_shared=False`.

Always isolate tests from the real user data directory by passing explicit `shared_dir`/`data_dir` or patching `MBOT_EDITOR_HOME`.

## Telemetry, library, and upload rules

Standard tabs request `/api/state`. Only `/api/advanced` keeps the additional USB reads active. Keep telemetry requests fixed and read-only. In `tools/mbot_usb.py`, each batch lists its fields in wire order. Use numeric lists for grouped reads because the CyberPi serializes nested booleans and strings as Python literals that are invalid JSON.

Keep the local plan separate from the dated USB snapshot. Plan entries refer to a saved program ID or an `app:<slug>` template. Editing a template creates a local copy. Renaming or removing a template changes local metadata only. Keep its stable ID on rename and clear its local assignments on removal. Only `POST /api/slots` refreshes the snapshot. Read the fixed CyberPi settings without accessing program files. Planned uploads must match the assignment, selected slot, and startup file at confirmation and transfer.

The Python editor loads examples through `Library.bundled_programs()` (`mblock.bundle_source`). Only `POST /api/upload` transfers code. It requires the one-time confirmation issued by `/api/target` for the same source and CyberPi settings. The monitor yields the serial port during these requests. Keep the staging path fixed in `tools/mbot_upload.py`. Test writes with a pseudo-terminal. An actual transfer can overwrite a program and start the motors.

## App rules

- Keep app-specific code in one `main.py`. An app can import code only from `shared/`. See [Shared modules](#shared-modules).
- Write MicroPython for the CyberPi. Packed apps import only `cyberpi`, `gamepad`, `mbot2`, `mbuild`, and `time`. Do not use f-strings, type annotations, `:=`, or `match` in `apps/` or `shared/` (enforced by `tests/test_repo_hygiene.py`).
- Do not run an app directly on the computer. Robot modules exist only on the CyberPi. `tests/test_smart_rover.py` and `tests/test_arm_diagnostics.py` run apps with stubbed robot modules.
- `check` parses code with the computer's Python; it does not detect missing CyberPi runtime modules.
- `unpack` replaces an existing target `main.py`. An archive built by `pack` from an app with `shared` imports holds the bundled script, so `unpack` does not restore those imports.

## Shared modules

An `.mblock` project stores the CyberPi code as one string. `pack` and `check` call `bundle_source`, which joins an app and the `shared` modules it imports into one script. An app without a `shared` import keeps its exact bytes.

To reuse movement helpers in a new app, import the names you need:

```python
from shared.motion import LOOP_DELAY_S, apply_drive, is_wall_blocking, read_drive
```

`bundle_source` raises `MblockError` when a file breaks one of these rules:

- Write `shared` imports at the top level as `from shared.<module> import <name>, ...`. Do not use `import shared.<module>`, `*`, `as`, a relative import, or a nested module.
- Import only names that the module defines or imports from another `shared` module.
- Do not create an import cycle between `shared` modules.
- Do not put another statement on the same line as a top-level import.
- Give each top-level name one definition across the app and its `shared` modules. The bundle has one namespace, so the rule includes names that the app does not import.

The bundle removes a comment that follows an import on the same line. Put the comment on the line above.

`shared/motion.py` must not import `cyberpi`. Each app owns its screen, LEDs, and sounds. `set_servos` clamps each supplied angle. Omit an angle to leave that servo alone. Keep public symbol names in `shared/motion.py` and `shared/servos.py` stable so user local apps in `<user-data>/apps/` keep bundling cleanly.

## Archive rules

- `project.json` and `mscratch.json` must hold the same `codes.python` string on their one `cyberpi` entry.
- `codes.python` holds the output of `bundle_source`.
- `TEMPLATE_ENTRY_ORDER` is the entry order that mBlock 5.6.1 writes.
- The same source, `shared` modules, and template produce the same archive bytes on repeated runs.

## Modes in `smart-rover`

One `mode` variable holds the active mode. `L1` alone controls turbo. `Start` plays `laser` on release only when used alone. Pressing the active mode's button returns to `MODE_NORMAL`.

| Button | Mode | Behavior |
| --- | --- | --- |
| `N1` | `MODE_POLICE` | Red, white, and blue light bar. Silent. |
| `N2` | `MODE_WORKSITE` | Amber beacon. Reversing plays `warning` on the first tick, then every 25 ticks. |
| `N3` | `MODE_K2000` | Red scanner. Silent. |
| `N4` | `MODE_SPIN` | `apply_spin(SPIN_POWER)` (`mbot2.drive_power(75, 75)`) for 40 ticks with rainbow LEDs and one `wow` sound. Drive input cancels it. |
| `R1` | `MODE_LINE` | Follow the Quad RGB line. Only `R1` switches back to manual. Ignore numbered keys and hold servo positions in line mode. |

- Do not add `time.sleep` inside a mode. Count ticks of the main loop instead (30 ms manual, 15 ms line following).
- Wall braking overrides the screen, LEDs, and forward motion in every mode. It plays `warning` each time blocking starts and does not change `mode`.
- Keep all code, comments, UI text, tests, and documentation in English.

## Verification

Run these commands from the repository root after a change:

```sh
python3 -m unittest discover -s tests -v
python3 tools/mblock.py check
python3 tools/mblock.py pack --all
```
