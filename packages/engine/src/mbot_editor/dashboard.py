#!/usr/bin/env python3
"""Local mBot2 USB dashboard and MicroPython editor."""

import argparse
import itertools
import json
import math
import os
import secrets
import signal
import sqlite3
import sys
import termios
import threading
import time
from collections import deque
from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socketserver

from . import __version__, library as mbot_library, mblock, upload as mbot_upload, usb as mbot_usb


ASSETS = Path(__file__).with_name("dashboard")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css"),
    "/dashboard.js": ("dashboard.js", "text/javascript"),
    "/advanced.js": ("advanced.js", "text/javascript"),
    "/advanced.css": ("advanced.css", "text/css"),
    "/library.js": ("library.js", "text/javascript"),
    "/library.css": ("library.css", "text/css"),
    "/slots.js": ("slots.js", "text/javascript"),
    "/slots.css": ("slots.css", "text/css"),
    "/editor.js": ("editor.js", "text/javascript"),
    "/editor.css": ("editor.css", "text/css"),
    "/updater.js": ("updater.js", "text/javascript"),
    "/updater.css": ("updater.css", "text/css"),
    "/vendor/codemirror.min.js": ("vendor/codemirror.min.js", "text/javascript"),
    "/vendor/codemirror.css": ("vendor/codemirror.css", "text/css"),
    "/robot.svg": ("robot.svg", "image/svg+xml"),
}
INTERVAL = 0.5
IDLE_SECONDS = 3


ROTATION = ("imu", "motors", "colors", "controls", "system", "line", "imu", "motors", "motion", "lights")


def numeric(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def samples(port, advanced):
    index = secrets.randbelow(65535)

    def read(name):
        nonlocal index
        for attempt in range(2):
            index = index % 65535 + 1
            try:
                value = mbot_usb.read_value(fd, index, name, timeout=1.0)
                break
            except mbot_usb.ReadingUnavailable:
                return None
            except TimeoutError:
                if attempt == 0:
                    continue
                if name in mbot_usb.BATCHES or name == "language":
                    return None
                raise
        if name in mbot_usb.BATCHES:
            keys = mbot_usb.BATCHES[name][0].split()
            if isinstance(value, list) and len(value) == len(keys):
                return {key: v if numeric(v) else None for key, v in zip(keys, value)}
            return None
        if name in ("firmware", "shield", "language"):
            return value if isinstance(value, str) else None
        return value if numeric(value) else None

    with mbot_usb.serial_port(port) as fd:
        device = dict(port=port, firmware=read("firmware"), shield=read("shield"))
        history = deque(maxlen=121)
        next_battery = 0
        groups = {}
        traces = deque(maxlen=121)
        rotation = itertools.cycle(ROTATION)
        while True:
            if time.monotonic() >= next_battery:
                battery = read("battery")
                next_battery = time.monotonic() + 5
            details = {}
            values = None
            if advanced():
                if not groups:
                    language = read("language")
                values = read("live")
                for group in ("pad", next(rotation)):
                    data = read(group)
                    groups[group] = dict(data, time=round(time.time() * 1000)) if data else None
                details = dict(groups, language=language)
            elif groups:
                groups.clear()
                traces.clear()
                rotation = itertools.cycle(ROTATION)
            if values is None:
                values = {name: read(name) for name in ("distance", "arm", "claw")}
            now = round(time.time() * 1000)
            history.append((now, values["distance"]))
            if details:
                pad = details["pad"] or {}
                traces.append((now, pad.get("Ry"), values["arm"], pad.get("Rx"), values["claw"]))
                details["traces"] = list(traces)
            yield dict(device, **values, battery=battery, time=now, history=list(history), advanced=details)


@dataclass(frozen=True)
class Confirmation:
    token: str
    data: bytes
    target: dict
    planned: str | None
    expires: float


class Monitor:
    def __init__(self, port=None):
        self.port = port
        self.last_request = None
        self.last_advanced = None
        self.latest = {}
        self.stop = threading.Event()
        self.serial = threading.Lock()
        self.editor = threading.Lock()
        self.pending = None

    @contextmanager
    def exclusive(self, token=None, data=None):
        if not self.editor.acquire(blocking=False):
            raise BlockingIOError("A USB operation is already in progress.")
        try:
            pending = self.pending
            if token is not None:
                self.pending = None
                if not pending or pending.token != token or pending.data != data or time.monotonic() > pending.expires:
                    raise ValueError("Confirmation expired. Check the target slot again.")
            with self.serial:
                port = self.port or mbot_usb.detect_port()
                with mbot_usb.serial_port(port) as fd:
                    yield fd, port, pending
        finally:
            self.editor.release()

    def read_slots(self):
        with self.exclusive() as (fd, _, _):
            return mbot_upload.read_slots(fd)

    def transfer(self, data, library, token=None, slot=None, planned=None):
        if slot is not None and (type(slot) is not int or not 1 <= slot <= 8):
            raise ValueError("Invalid slot number.")
        with self.exclusive(token, data) as (fd, port, pending):
            target = mbot_upload.target(fd, port)
            if token is not None:
                if target != pending.target:
                    raise ValueError("The robot or selected program changed. Upload cancelled.")
                if pending.planned is not None:
                    library.require_plan(target["slot"], pending.planned)
                mbot_upload.send(fd, data)
                return {"size": len(data)}
            self.pending = None
            if slot is not None and (slot != target["slot"] or target["filename"] != f"main{slot}.py"):
                raise ValueError(f"Select slot {slot} on the CyberPi and verify the startup file. "
                                 "Current settings do not confirm this destination.")
            key = secrets.token_urlsafe(24)
            self.pending = Confirmation(key, data, target, planned, time.monotonic() + 120)
            return dict(target, token=key)

    def snapshot(self, advanced=False):
        if not self.active():
            self.latest = {}
        self.last_request = time.monotonic()
        if advanced:
            self.last_advanced = self.last_request
            return self.latest
        return {key: value for key, value in self.latest.items() if key != "advanced"}

    def advanced(self):
        return self.last_advanced is not None and time.monotonic() - self.last_advanced < IDLE_SECONDS

    def active(self):
        return self.last_request is not None and time.monotonic() - self.last_request < IDLE_SECONDS

    def run(self):
        while not self.stop.is_set():
            if self.editor.locked():
                self.stop.wait(0.05)
                continue
            if not self.active():
                self.latest = {}
                self.stop.wait(0.1)
                continue
            try:
                with self.serial, closing(samples(self.port or mbot_usb.detect_port(), self.advanced)) as stream:
                    while self.active() and not self.stop.is_set() and not self.editor.locked():
                        start = time.monotonic()
                        self.latest = next(stream)
                        self.stop.wait(max(0, INTERVAL - (time.monotonic() - start)))
            except (OSError, termios.error) as error:
                message = str(error)
                if isinstance(error, termios.error) or isinstance(error, FileNotFoundError):
                    message = "USB connection lost. Check the CyberPi cable."
                self.latest = {"error": message}
                self.stop.wait(1)


class Handler(BaseHTTPRequestHandler):
    def local(self):
        return self.headers.get("Host") in (
            f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"
        )

    def do_GET(self):
        if not self.local():
            self.send_error(403)
            return
        if self.path == "/api/health":
            self.json(200, {
                "status": "ok",
                "version": __version__,
                "pid": os.getpid(),
                "port": self.server.server_port,
                "busy": self.server.monitor.editor.locked(),
            })
            return
        if self.path in FILES:
            filename, content_type = FILES[self.path]
            self.respond(200, (ASSETS / filename).read_bytes(), content_type)
        elif self.path not in ("/api/state", "/api/advanced", "/api/programs", "/api/library"):
            self.send_error(404)
        elif self.headers.get("X-MBot-Monitor") != "1":
            self.send_error(403)
        elif self.path == "/api/library":
            try:
                self.json(200, self.server.library.read())
            except sqlite3.Error:
                self.json(503, {"error": "Local library unavailable."})
        elif self.path == "/api/programs":
            try:
                self.json(200, {"programs": self.server.library.bundled_programs()})
            except (OSError, mblock.MblockError) as error:
                self.json(422, {"error": str(error)})
        else:
            self.json(200, self.server.monitor.snapshot(advanced=self.path == "/api/advanced"))

    def do_POST(self):
        if (not self.local() or self.headers.get("X-MBot-Monitor") != "1"
                or self.headers.get("Origin") != "http://" + self.headers["Host"]):
            self.send_error(403)
            return
        if self.path not in ("/api/check", "/api/target", "/api/upload", "/api/library", "/api/slots"):
            self.send_error(404)
            return
        length = self.headers.get("Content-Length", "")
        if (self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers
                or not length.isdecimal() or len(length) > 6 or int(length) > 6 * mbot_upload.MAX_PROGRAM + 512):
            self.json(400, {"error": "Invalid or oversized JSON request."})
            return
        try:
            body = json.loads(self.rfile.read(int(length)).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("Missing program payload.")
            if self.path == "/api/library":
                result = self.server.library.update(body)
            elif self.path == "/api/slots":
                result = self.server.monitor.read_slots()
                self.server.library.remember(result)
            else:
                result = self.program_request(body)
        except mbot_library.Conflict as error:
            self.json(409, {"error": str(error)})
        except sqlite3.Error:
            self.json(503, {"error": "Unable to save the local library."})
        except SyntaxError as error:
            self.json(422, {"error": error.msg, "line": error.lineno})
        except (UnicodeError, json.JSONDecodeError, RecursionError, OverflowError):
            self.json(400, {"error": "Invalid Python code or JSON request."})
        except ValueError as error:
            self.json(422, {"error": str(error)})
        except BlockingIOError as error:
            self.json(409, {"error": str(error)})
        except (OSError, termios.error) as error:
            self.json(503, {"error": str(error)})
        else:
            self.json(200, result)

    def program_request(self, body):
        data = mbot_upload.check(body.get("source"))
        if self.path == "/api/check":
            return {"size": len(data)}
        if self.path == "/api/target":
            slot, planned = body.get("slot"), body.get("planned")
            if planned is not None:
                self.server.library.require_plan(slot, planned)
            return self.server.monitor.transfer(data, self.server.library, slot=slot, planned=planned)
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("Confirm the target slot before uploading.")
        return self.server.monitor.transfer(data, self.server.library, token)

    def json(self, status, value):
        self.respond(status, json.dumps(value, allow_nan=False).encode(), "application/json")

    def respond(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # The desktop app's webview calls Tauri commands through these IPC endpoints.
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; connect-src 'self' ipc: http://ipc.localhost; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


class LocalHTTPServer(ThreadingHTTPServer):
    daemon_threads = False

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


def write_serve_file(path: Path, port: int, app_pid: int) -> None:
    payload = {
        "url": f"http://127.0.0.1:{port}/",
        "port": port,
        "pid": os.getpid(),
        "app": app_pid,
        "version": __version__,
    }
    mblock.write_bytes_atomic(path, (json.dumps(payload) + "\n").encode("utf-8"))


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="serial port, e.g. /dev/ttyUSB0 or /dev/cu.wchusbserial10")
    parser.add_argument("--http-port", type=int, default=8765, help="local HTTP port (0 picks a free port)")
    parser.add_argument("--serve-file", type=Path, help="write connection metadata JSON once bound")
    parser.add_argument("--app-pid", type=int, default=0, help="parent desktop app PID (0 when launched manually)")
    args = parser.parse_args(argv)
    with LocalHTTPServer(("127.0.0.1", args.http_port), Handler) as server:
        server.monitor = Monitor(args.port)
        server.library = mbot_library.Library()
        worker = threading.Thread(target=server.monitor.run)
        worker.start()

        def handle_term(signum, frame):
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, handle_term)
        if args.serve_file is not None:
            write_serve_file(args.serve_file, server.server_port, args.app_pid)
        print(f"http://127.0.0.1:{server.server_port}/  (Ctrl+C to quit)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if args.serve_file is not None:
                args.serve_file.unlink(missing_ok=True)
            server.monitor.stop.set()
            worker.join()


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(f"Unable to start dashboard. {error}")
