#!/usr/bin/env python3
"""Query a Makeblock mBot2 CyberPi over USB serial on Linux and macOS."""

import argparse
import fcntl
import json
import os
import re
import secrets
import select
import struct
import subprocess
import sys
import termios
import time
from contextlib import contextmanager
from pathlib import Path

CYBERPI_VID = 0x1A86
CYBERPI_PID = 0x7523

READINGS = {
    "language": "cyberpi.get_language()",
    "firmware": "cyberpi.get_firmware_version()",
    "battery": "cyberpi.get_battery()",
    "shield": "cyberpi.get_shield()",
    "distance": "cyberpi.ultrasonic2.get(1)",
    "arm": "cyberpi.mbot2.servo_get('S4')",
    "claw": "cyberpi.mbot2.servo_get('S3')",
}

BATCHES = {
    "live": (
        "distance arm claw",
        "[" + ",".join(READINGS[key] for key in ("distance", "arm", "claw")) + "]",
    ),
    "pad": (
        "Lx Ly Rx Ry Up Down Left Right N1 N2 N3 N4 L1 R1 Start",
        "[__import__('gamepad').get_joystick(a) for a in ('Lx','Ly','Rx','Ry')]"
        "+[int(__import__('gamepad').is_key_pressed(k)) for k in "
        "('Up','Down','Left','Right','N1','N2','N3','N4','L1','R1','Start')]",
    ),
    "imu": (
        "pitch roll yaw ax ay az gx gy gz rx ry rz",
        "[cyberpi.get_pitch(),cyberpi.get_roll(),cyberpi.get_yaw()]"
        "+[cyberpi.get_acc(a) for a in 'xyz']+[cyberpi.get_gyro(a) for a in 'xyz']"
        "+[cyberpi.get_rotation(a) for a in 'xyz']",
    ),
    "motors": (
        "speed1 speed2 angle1 angle2 power1 power2",
        "[cyberpi.mbot2.EM_get_speed(p) for p in ('EM1','EM2')]"
        "+[cyberpi.mbot2.EM_get_angle(p) for p in ('EM1','EM2')]"
        "+[cyberpi.mbot2.EM_get_power(p) for p in ('EM1','EM2')]",
    ),
    "colors": (
        "L2 L1 R1 R2",
        "[int(cyberpi.quad_rgb_sensor.get_color(c,1),16) for c in ('L2','L1','R1','R2')]",
    ),
    "line": (
        "status offset grayL2 grayL1 grayR1 grayR2 lightL2 lightL1 lightR1 lightR2",
        "[cyberpi.quad_rgb_sensor.get_line_sta(1),cyberpi.quad_rgb_sensor.get_offset_track(1)]"
        "+[cyberpi.quad_rgb_sensor.get_gray(c,1) for c in ('L2','L1','R1','R2')]"
        "+[cyberpi.quad_rgb_sensor.get_light(c,1) for c in ('L2','L1','R1','R2')]",
    ),
    "system": (
        "brightness sound volume led wifi tempo extra",
        "[cyberpi.get_bri(),cyberpi.get_loudness(),cyberpi.audio.get_vol(),"
        "cyberpi.led.get_bri(),int(cyberpi.wifi.is_connect()),cyberpi.audio.get_tempo(),"
        "cyberpi.get_extra_battery()]",
    ),
    "controls": (
        "a b up down left right middle",
        "[int(cyberpi.controller.is_press(k)) for k in ('a','b','up','down','left','right','middle')]",
    ),
    "motion": (
        "faceup facedown shake intensity freefall",
        "[int(cyberpi.is_faceup()),int(cyberpi.is_facedown()),int(cyberpi.is_shake()),"
        "cyberpi.get_shakeval(),int(cyberpi.is_freefall())]",
    ),
    "lights": (
        "led1 led2 led3 led4 led5 led6 led7 led8",
        "[cyberpi.ultrasonic2.get_bri(i,1) for i in range(1,9)]",
    ),
}

FRAME_START = 0xF3
FRAME_END = 0xF4
MAX_BODY = 1024
SCRIPT_TYPE = 0x28
WITH_RESPONSE = 1
SCRIPT_HEADER = struct.Struct("<BBHH")

_IOREG_NODE_RE = re.compile(r"^([ |]*)\+-o\s")
_IOREG_VID_RE = re.compile(r'"idVendor"\s*=\s*(\d+)')
_IOREG_PID_RE = re.compile(r'"idProduct"\s*=\s*(\d+)')
_IOREG_CALLOUT_RE = re.compile(r'"IOCalloutDevice"\s*=\s*"([^"]+)"')


def frame_header(length: int) -> bytes:
    size = length.to_bytes(2, "little")
    return bytes((FRAME_START, (FRAME_START + sum(size)) % 256)) + size


def frame(body: bytes) -> bytes:
    return frame_header(len(body)) + body + bytes((sum(body) % 256, FRAME_END))


def request(index: int, script: str, mode: int = WITH_RESPONSE) -> bytes:
    payload = script.encode("utf-8")
    if SCRIPT_HEADER.size + len(payload) > MAX_BODY:
        raise ValueError("CyberPi script exceeds frame limit")
    return frame(SCRIPT_HEADER.pack(SCRIPT_TYPE, mode, index, len(payload)) + payload)


def take_frame(buffer: bytearray) -> bytes | None:
    keep = len(buffer)
    start = -1
    while (start := buffer.find(FRAME_START, start + 1)) != -1:
        pos = start + 4
        if pos > len(buffer):
            keep = min(keep, start)
            break
        length = int.from_bytes(buffer[start + 2:pos], "little")
        if not 1 <= length <= MAX_BODY:
            continue
        if buffer[start:pos] != frame_header(length):
            continue
        end = pos + length
        if end + 2 > len(buffer):
            keep = min(keep, start)
            continue
        if buffer[end + 1] != FRAME_END or buffer[end] != sum(buffer[pos:end]) % 256:
            continue
        body = bytes(buffer[pos:end])
        del buffer[:end + 2]
        return body
    del buffer[:keep]
    return None


def reply(buffer: bytearray, index: int) -> dict | None:
    while (body := take_frame(buffer)) is not None:
        expected = (SCRIPT_TYPE, WITH_RESPONSE, index, len(body) - SCRIPT_HEADER.size)
        if len(body) < SCRIPT_HEADER.size or SCRIPT_HEADER.unpack_from(body) != expected:
            continue
        try:
            value = json.loads(body[SCRIPT_HEADER.size:].decode("utf-8"))
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _linux_ports() -> list[str]:
    candidates = []
    for port in Path("/sys/bus/usb-serial/devices").glob("ttyUSB*"):
        try:
            fields = (port.resolve().parent / "uevent").read_text().splitlines()
        except FileNotFoundError:
            continue
        if any(field.startswith("PRODUCT=1a86/7523/") for field in fields):
            candidates.append("/dev/" + port.name)
    return sorted(candidates)


def parse_macos_ioreg(output: str) -> list[str]:
    """Extract callout serial paths for 1a86:7523 adapters from `ioreg -p IOUSB -l -w 0`."""
    candidates: list[str] = []
    # Stack of (indent, vid, pid) for ancestor USB device nodes
    ancestors: list[list[int | None]] = []

    def is_cyberpi_branch() -> bool:
        return any(vid == CYBERPI_VID and pid == CYBERPI_PID for _, vid, pid in ancestors)

    for line in output.splitlines():
        if match := _IOREG_NODE_RE.match(line):
            indent = len(match.group(1))
            while ancestors and ancestors[-1][0] >= indent:
                ancestors.pop()
            ancestors.append([indent, None, None])
            continue
        if not ancestors:
            continue
        if vid := _IOREG_VID_RE.search(line):
            ancestors[-1][1] = int(vid.group(1))
        elif pid := _IOREG_PID_RE.search(line):
            ancestors[-1][2] = int(pid.group(1))
        elif callout := _IOREG_CALLOUT_RE.search(line):
            if is_cyberpi_branch():
                device = callout.group(1)
                if device not in candidates:
                    candidates.append(device)
    return sorted(candidates)


def _macos_ports() -> list[str]:
    try:
        completed = subprocess.run(
            ["/usr/sbin/ioreg", "-p", "IOUSB", "-l", "-w", "0"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if completed.returncode != 0:
        return []
    return [path for path in parse_macos_ioreg(completed.stdout) if Path(path).exists()]


def ports() -> list[str]:
    if sys.platform == "darwin":
        return _macos_ports()
    if sys.platform == "linux":
        return _linux_ports()
    return []


def detect_port() -> str:
    found = ports()
    if not found:
        raise OSError("No 1a86:7523 USB adapter detected. Check the data cable or pass --port.")
    if len(found) > 1:
        raise OSError("Multiple adapters detected. Pass --port from " + ", ".join(found))
    return found[0]


@contextmanager
def serial_port(path: str):
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BlockingIOError(f"Port {path} is already in use") from error
        original = termios.tcgetattr(fd)
        controls = original[6].copy()
        controls[termios.VMIN] = 1
        controls[termios.VTIME] = 0
        settings = [
            0,
            0,
            termios.CS8 | termios.CREAD | termios.CLOCAL,
            0,
            termios.B115200,
            termios.B115200,
            controls,
        ]
        termios.tcsetattr(fd, termios.TCSAFLUSH, settings)
        try:
            yield fd
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, original)
    finally:
        os.close(fd)


class ReadingUnavailable(OSError):
    pass


def exchange(fd, packet, parse, timeout, name):
    if os.write(fd, packet) != len(packet):
        raise OSError("Incomplete USB write")
    buffer = bytearray()
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        if not select.select([fd], [], [], remaining)[0]:
            break
        chunk = os.read(fd, 1024)
        if not chunk:
            raise OSError("CyberPi disconnected")
        buffer.extend(chunk)
        result = parse(buffer)
        if result is not None:
            return result
    raise TimeoutError(f"{name} timed out with no valid reply. Disconnect mBlock and check the port.")


def query(fd, index, script, name, timeout):
    result = exchange(fd, request(index, script), lambda buf: reply(buf, index), timeout, name)
    if "err" in result or result.get("ret") is None:
        raise ReadingUnavailable(f"{name} unavailable on CyberPi ({result!r})")
    return result["ret"]


def read_value(fd: int, index: int, name: str, timeout: float = 5.0):
    script = BATCHES[name][1] if name in BATCHES else READINGS[name]
    return query(fd, index, script, name, timeout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="serial port, e.g. /dev/ttyUSB0 or /dev/cu.wchusbserial10")
    parser.add_argument("--list", action="store_true", help="list matching adapters without opening them")
    parser.add_argument(
        "reading", nargs="?", choices=["info", *READINGS], default="info",
        help="info shows firmware, shield, and battery",
    )
    args = parser.parse_args(argv)
    try:
        if args.list:
            print("\n".join(ports()) or "No 1a86:7523 USB adapter detected.")
            return 0
        path = args.port or detect_port()
        names = ("firmware", "shield", "battery") if args.reading == "info" else (args.reading,)
        first = 1 + secrets.randbelow(65536 - len(names))
        with serial_port(path) as fd:
            for index, name in enumerate(names, first):
                value = read_value(fd, index, name)
                print(f"{path}  {name} = {value!r}")
        return 0
    except OSError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
