import contextlib
import json
import os
import select
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if sys.platform in ("linux", "darwin"):
    from tools import mbot_dashboard as dashboard
    from tools import mbot_library, mbot_usb


SLOT_CONFIG = {
    "__import__('config').read_config('run_script_type')": 2,
    "__import__('config').read_config('run_script_idx')": 2,
    "__import__('config').read_config('user_script2')": "_xx_main",
    "__import__('config').read_config('run_file_name')": "main2.py",
}


def file_receiver(packets, status=0):
    def answer(body):
        if body[0] == 13:
            return body
        if body[0] == 40:
            return b'\x28\x01\0\0\x0c\0{"ret":None}'
        packets.append(body)
        return bytes.fromhex("01 00 5e f0 01 00") + bytes([status])

    return answer


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "POSIX USB serial ports")
class DashboardTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.port = self.tmp / "robot"
        self.monitor = dashboard.Monitor(str(self.port))
        self.server = dashboard.LocalHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        self.server.monitor = self.monitor
        self.server.library = mbot_library.Library(self.tmp / "library.db", data_dir=self.tmp)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.server_close)
        server = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        server.start()
        self.addCleanup(server.join)
        self.addCleanup(self.server.shutdown)

    def start_monitor(self):
        worker = threading.Thread(target=self.monitor.run)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.monitor.stop.set)

    def state(self, path="/api/state"):
        request = Request(self.url + path, headers={"X-MBot-Monitor": "1"})
        with urlopen(request, timeout=2) as response:
            return json.load(response)

    def wait_for(self, key):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            data = self.state()
            if key in data:
                return data
            time.sleep(0.02)
        self.fail(f"No {key} in {data}")

    def test_only_dashboard_assets_and_guarded_get_routes_are_served(self):
        for path in ("/", "/style.css", "/dashboard.js", "/advanced.js", "/advanced.css", "/robot.svg",
                     "/library.js", "/library.css", "/slots.js", "/slots.css",
                     "/editor.js", "/editor.css", "/vendor/codemirror.min.js", "/vendor/codemirror.css",
                     "/updater.js", "/updater.css"):
            with urlopen(self.url + path, timeout=2) as response:
                self.assertTrue(response.read())
                self.assertEqual(
                    response.headers["Content-Security-Policy"],
                    "default-src 'self'; connect-src 'self' ipc: http://ipc.localhost; frame-ancestors 'none'",
                )
        for path, code in (("/../mbot_usb.py", 404), ("/api/state", 403), ("/api/advanced", 403)):
            with self.assertRaises(HTTPError) as error:
                urlopen(self.url + path, timeout=2)
            error.exception.close()
            self.assertEqual(error.exception.code, code)
        with urlopen(self.url + "/api/health", timeout=2) as response:
            health = json.load(response)
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["port"], self.server.server_port)
            self.assertEqual(health["pid"], os.getpid())
            self.assertIs(health["busy"], False)
        self.assertEqual(self.state(), {})

    @contextlib.contextmanager
    def robot(self, distance, extra=None, delay_first=None, transfer=None):
        master, slave = os.openpty()
        self.port.symlink_to(os.ttyname(slave))
        stopped = threading.Event()
        replies = {
            "cyberpi.get_firmware_version()": "44.01.017",
            "cyberpi.get_shield()": "mbot2",
            "cyberpi.get_battery()": 50,
            "cyberpi.ultrasonic2.get(1)": distance,
            "cyberpi.mbot2.servo_get('S4')": None,
            "cyberpi.mbot2.servo_get('S3')": 0,
        }

        requests = []
        replies.update(extra or {})

        def answer():
            delayed = b""
            while not stopped.is_set():
                if select.select([master], [], [], 0.02)[0]:
                    frame = os.read(master, 1024)
                    if transfer and frame[4:6] != b"\x28\x01":
                        body = transfer(frame[4:-2])
                        answer = mbot_usb.frame(body)
                        os.write(master, b"boot\r\n" + answer[:3])
                        os.write(master, answer[3:])
                        continue
                    index = int.from_bytes(frame[6:8], "little")
                    script = frame[10:-2].decode()
                    requests.append(script)
                    value = replies.get(script)
                    data = {"err": "NameError"} if value is None else {"ret": value}
                    if script == delay_first and requests.count(script) == 1:
                        delayed = mbot_usb.request(index, '{"ret":999}')
                        continue
                    os.write(master, delayed + mbot_usb.request(index, json.dumps(data)))
                    delayed = b""

        worker = threading.Thread(target=answer)
        worker.start()
        try:
            yield requests
        finally:
            stopped.set()
            worker.join()
            self.port.unlink()
            os.close(master)
            os.close(slave)

    def test_shared_stream_survives_missing_sensor_disconnect_and_reconnect(self):
        with self.robot(45.5):
            self.start_monitor()
            data = self.wait_for("time")
            self.assertEqual(data["history"], [[data["time"], 45.5]])
            self.assertEqual(data["shield"], "mbot2")
            self.assertEqual(data["battery"], 50)
            self.assertEqual(data["claw"], 0)
            self.assertIsNone(data["arm"])
            self.assertEqual(self.state()["time"], data["time"])
        self.assertNotIn("distance", self.wait_for("error"))
        with self.robot(10):
            data = self.wait_for("history")
            self.assertEqual(data["history"], [[data["time"], 10]])

    def test_retry_ignores_late_reply_to_first_request(self):
        script = "cyberpi.ultrasonic2.get(1)"
        with self.robot(25, delay_first=script) as requests:
            self.start_monitor()
            self.assertEqual(self.wait_for("distance")["distance"], 25)
            self.assertGreaterEqual(requests.count(script), 2)

    def test_advanced_client_shares_the_connection_and_standard_stops_extra_reads(self):
        replies = {
            "cyberpi.get_language()": "english",
            mbot_usb.BATCHES["live"][1]: [23, 100, 0],
            mbot_usb.BATCHES["pad"][1]: [0, -20, 45, -90, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0],
            mbot_usb.BATCHES["colors"][1]: [0, 0x001122, 0xffffff, 0xabc123],
            mbot_usb.BATCHES["imu"][1]: [7, 0],
            mbot_usb.BATCHES["motors"][1]: [-5, 6, 8, 0, -30, 40],
        }
        with (
            self.robot(23, replies) as requests,
            mock.patch.object(dashboard, "INTERVAL", 0.02),
            mock.patch.object(dashboard, "IDLE_SECONDS", 0.3),
        ):
            self.start_monitor()
            self.wait_for("time")
            self.assertFalse(set(requests).intersection(replies))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                data = self.state("/api/advanced")
                groups = data.get("advanced", {})
                if "lights" in groups:
                    break
                time.sleep(0.02)
            self.assertEqual(groups["pad"]["Up"], 1)
            self.assertEqual(groups["pad"]["N4"], 1)
            self.assertEqual(groups["traces"][-1], [data["time"], -90, 100, 45, 0])
            self.assertEqual(groups["colors"]["L1"], 0x001122)
            self.assertEqual(groups["motors"]["speed1"], -5)
            self.assertIsNone(groups["imu"])
            self.assertIsNone(groups["lights"])
            self.assertEqual(groups["language"], "english")
            self.assertNotIn("advanced", self.state())
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if self.state().get("arm") is None:
                    break
                time.sleep(0.02)
            self.assertIsNone(self.state()["arm"])
            self.assertEqual(requests.count("cyberpi.get_shield()"), 1)
            last_batch = max(i for i, script in enumerate(requests) if script in replies)
            self.assertIn("cyberpi.ultrasonic2.get(1)", requests[last_batch + 1:])

    def test_stopping_requests_releases_port(self):
        with self.robot(42), mock.patch.object(dashboard, "IDLE_SECONDS", 0.15):
            self.start_monitor()
            self.wait_for("time")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    with mbot_usb.serial_port(self.port):
                        return
                except BlockingIOError:
                    time.sleep(0.02)
            self.fail("Port stayed locked")

    def post(self, path, body, status=200, **headers):
        request = Request(self.url + "/api/" + path, json.dumps(body).encode(), {
            "Content-Type": "application/json", "Origin": self.url, "X-MBot-Monitor": "1", **headers
        })
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.status, status)
            if response.headers.get_content_type() == "application/json":
                return json.load(response)

    def test_examples_are_self_contained_and_check_never_runs_the_source(self):
        programs = self.state("/api/programs")["programs"]
        self.assertIn("def read_drive()", programs["smart-rover"])
        self.assertIn("arm-diagnostics", programs)
        for source in [*programs.values(), "raise Exception('screen')"]:
            result = self.post("check", {"source": source})
            self.assertEqual(result["size"], len(source.encode()))
        self.assertEqual(self.post("check", {"source": "a = 1\nif :"}, 422)["line"], 2)
        for bad in [" ", None, 1, "\u2603" * 21846]:
            self.post("check", {"source": bad}, 422)

    def test_user_data_apps_and_servo_override_are_served_by_dashboard(self):
        user_app = self.tmp / "apps" / "custom-demo" / "main.py"
        user_app.parent.mkdir(parents=True)
        user_app.write_text("from shared.servos import ARM_DOWN\nval = ARM_DOWN\n")
        user_shared = self.tmp / "shared"
        user_shared.mkdir(parents=True)
        (user_shared / "servos.py").write_text(
            'ARM_PORT = "S4"\nARM_UP = 3\nARM_DOWN = 71\nARM_START = 35\n'
            'CLAW_PORT = "S3"\nCLAW_OPEN = 90\nCLAW_CLOSED = 150\nCLAW_START = 90\n'
        )
        programs = self.state("/api/programs")["programs"]
        self.assertIn("ARM_DOWN = 71", programs["custom-demo"])
        self.assertIn("ARM_DOWN = 71", programs["smart-rover"])
        models = {m["id"]: m for m in self.state("/api/library")["models"]}
        self.assertEqual(models["app:custom-demo"]["name"], "Custom Demo")

    def test_unsafe_upload_requests_are_rejected_before_usb(self):
        body = {"source": "pass"}
        for headers in [{"Origin": "http://example.org"}, {"Origin": ""}, {"Host": "example.org"},
                        {"X-MBot-Monitor": ""}]:
            self.post("upload", body, 403, **headers)
        self.post("upload", body, 400, **{"Content-Type": "text/plain"})
        self.post("upload", body, 422)
        self.post("upload", dict(body, token="unknown"), 422)
        self.post("upload", {"source": "if :"}, 422)

    def test_upload_to_selected_slot_pauses_monitor_and_rejects_replay(self):
        packets = []
        source = "print('ok \u2713')\n" * 20
        with self.robot(33, SLOT_CONFIG, transfer=file_receiver(packets)):
            self.start_monitor()
            before = self.wait_for("time")
            target = self.post("target", {"source": source})
            self.assertEqual((target["port"], target["slot"], target["name"]), (str(self.port), 2, "main"))
            self.assertEqual(packets, [])
            payload = dict(source=source, token=target["token"])
            self.assertEqual(self.post("upload", payload)["size"], len(source.encode()))
            self.post("upload", payload, 422)
            self.assertGreater(self.wait_for_new_time(before["time"]), before["time"])
        header, *parts = packets
        self.assertEqual(header[:4], bytes.fromhex("01 00 5e 01"))
        self.assertEqual(header[15:], b"/flash/_xx_main.py")
        size, checksum = struct.unpack_from("<II", header, 7)
        received = bytearray()
        for block in parts:
            self.assertEqual(block[:4], bytes.fromhex("01 00 5e 02"))
            self.assertEqual(struct.unpack_from("<I", block, 6)[0], len(received))
            self.assertEqual(len(block) - 6, int.from_bytes(block[4:6], "little"))
            received.extend(block[10:])
        self.assertEqual(len(received), size)
        self.assertEqual(received.rstrip(b"\n"), source.encode().rstrip(b"\n"))
        for index, value in enumerate(received):
            checksum ^= value << (8 * (index % 4))
        self.assertEqual(checksum, 0)

    def wait_for_new_time(self, previous):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            value = self.state().get("time")
            if value and value != previous:
                return value
            time.sleep(.02)
        self.fail("Telemetry did not resume")

    def test_target_or_source_change_prevents_upload(self):
        slot = "__import__('config').read_config('run_script_idx')"
        config = {**SLOT_CONFIG, "__import__('config').read_config('user_script3')": "Program3"}
        sent = []
        with self.robot(33, config, transfer=lambda b: sent.append(b) or b"wrong"):
            token = self.post("target", {"source": "pass"})["token"]
            self.post("upload", {"source": "other()", "token": token}, 422)
            token = self.post("target", {"source": "pass"})["token"]
        with self.robot(33, {**config, slot: 3}, transfer=lambda b: sent.append(b) or b"wrong"):
            self.post("upload", {"source": "pass", "token": token}, 422)
        self.assertFalse(sent)

    def test_refused_file_header_stops_before_first_block(self):
        packets = []
        with self.robot(33, SLOT_CONFIG, transfer=file_receiver(packets, status=1)):
            token = self.post("target", {"source": "pass"})["token"]
            self.post("upload", {"source": "pass", "token": token}, 503)
        self.assertEqual(len(packets), 1)

    def test_factory_program_and_unknown_slot_cannot_be_confirmed(self):
        for key, value in [("run_script_type", 1), ("run_script_idx", 0), ("run_script_idx", 9)]:
            config = {**SLOT_CONFIG, f"__import__('config').read_config('{key}')": value}
            with self.robot(33, config):
                self.post("target", {"source": "pass"}, 503)

    def test_library_persists_unfinished_code_and_plan_without_a_robot(self):
        item = self.post("library", {"action": "save", "name": "Draft", "source": "if :"})
        self.post("library", {"action": "assign", "slot": 8, "id": item["id"], "previous": None})
        renamed = self.post("library", {**item, "action": "save", "name": "Renamed", "source": "print(2)"})
        self.post("library", {**item, "action": "save", "source": "stale"}, 409)
        self.post("library", {"action": "assign", "slot": 8, "id": None, "previous": None}, 409)
        self.server.library = mbot_library.Library(self.server.library.path, data_dir=self.tmp)
        saved = self.state("/api/library")
        self.assertEqual(saved["programs"], [renamed])
        self.assertEqual(saved["plan"], [None] * 7 + [item["id"]])
        self.assertIsNone(saved["snapshot"])
        archived = self.post("library", {**renamed, "action": "archive"})
        self.assertTrue(archived["archived"])
        self.assertEqual(self.state("/api/library")["plan"], [None] * 8)
        self.post("library", {"action": "assign", "slot": 1, "id": item["id"], "previous": None}, 422)
        restored = self.post("library", {**archived, "action": "restore"})
        self.assertFalse(restored["archived"])
        self.assertEqual(restored["source"], "print(2)")

    def test_renaming_and_removing_a_model_preserves_its_source_and_copies(self):
        source = self.state("/api/programs")["programs"]["smart-rover"]
        copy = self.post("library", dict(action="save", name="My Rover", source=source))
        model = next(m for m in self.state("/api/library")["models"] if m["id"] == "app:smart-rover")
        for slot, program in [(1, model), (2, copy), (8, model)]:
            self.post("library", dict(action="assign", slot=slot, id=program["id"], previous=None))

        renamed = self.post("library", {**model, "action": "rename", "name": "  Rocket  "})
        self.assertEqual(renamed["name"], "Rocket")
        self.assertEqual(renamed["id"], model["id"])
        self.post("library", {**model, "action": "archive"}, 409)
        self.assertEqual(self.state("/api/library")["plan"], [model["id"], copy["id"]] + [None] * 5 + [model["id"]])

        removed = self.post("library", {**renamed, "action": "archive"})
        self.server.library = mbot_library.Library(self.server.library.path, data_dir=self.tmp)
        state = self.state("/api/library")
        self.assertTrue(removed["archived"])
        self.assertIn(removed, state["models"])
        self.assertEqual(state["programs"], [copy])
        self.assertEqual(state["plan"], [None, copy["id"]] + [None] * 6)
        assign = dict(action="assign", slot=8, id=model["id"], previous=None)
        self.post("library", assign, 422)
        restored = self.post("library", {**removed, "action": "restore"})
        self.assertFalse(restored["archived"])
        self.assertEqual(restored["name"], "Rocket")
        self.assertEqual(self.state("/api/library")["plan"], state["plan"])
        self.post("library", assign)
        self.assertEqual(self.state("/api/programs")["programs"]["smart-rover"], source)

    def test_model_changes_reject_invalid_names_ids_and_stale_edits(self):
        models = {m["id"]: m for m in self.state("/api/library")["models"]}
        rename = dict(models["app:arm-diagnostics"], action="rename", name="Arm")
        for bad in [{"name": " "}, {"name": "a\nb"}, {"name": "x" * 65}, {"name": None},
                    {"version": False}, {"id": "app:../tools"}]:
            self.post("library", {**rename, **bad}, 422)
        self.post("library", {**rename, "name": "smart rover"}, 409)
        saved = self.post("library", rename)
        self.post("library", {**rename, "name": "Stale Tab"}, 409)
        self.assertIn(saved, self.state("/api/library")["models"])

    def test_library_input_and_access_checks(self):
        self.post("library", {"action": "save", "name": "Test", "source": ""})
        self.post("library", {"action": "save", "name": "TEST ", "source": "pass"}, 409)
        for bad in [{"name": " "}, {"source": 5}, {"source": "\u2603" * 21846}, {"id": 0}]:
            self.post("library", {"action": "save", "name": "X", "source": "", **bad}, 422)
        assign = dict(action="assign", slot=1, id="app:smart-rover", previous=None)
        for bad in [{"slot": 0}, {"slot": 9}, {"slot": True}, {"id": "app:../tools"}]:
            self.post("library", {**assign, **bad}, 422)
        self.post("library", assign)
        self.assertEqual(self.state("/api/library")["plan"][0], assign["id"])
        self.post("library", {**assign, "id": None, "previous": assign["id"]})
        self.assertEqual(self.state("/api/library")["plan"][0], None)
        for endpoint in ("slots", "library"):
            self.post(endpoint, {}, 403, Origin="http://example.org")
        with self.assertRaises(HTTPError) as error:
            urlopen(self.url + "/api/library", timeout=2)
        error.exception.close()
        self.assertEqual(error.exception.code, 403)

    def test_only_read_settings_for_eight_slots_and_keep_snapshot_offline(self):
        config = {**SLOT_CONFIG, **{
            f"__import__('config').read_config('user_script{i}')": f"_xx_Mission {i}"
            for i in range(1, 9) if i != 4
        }}
        with self.robot(25, config) as requests:
            snapshot = self.post("slots", {})
            self.assertEqual(snapshot["active"], 2)
            self.assertEqual(snapshot["names"], [None if i == 4 else f"Mission {i}" for i in range(1, 9)])
            self.assertEqual(snapshot["filename"], "main2.py")
            self.assertTrue(set(requests) <= set(config) | {
                "cyberpi.get_shield()", "__import__('config').read_config('user_script4')"
            })
        self.post("slots", {}, 503)
        self.assertEqual(self.state("/api/library")["snapshot"], snapshot)
        self.assertEqual(self.state("/api/library")["plan"], [None] * 8)

    def test_changed_plan_blocks_confirmation_and_transfer(self):
        assignment = dict(action="assign", slot=2, id="app:smart-rover", previous=None)
        request = dict(source="pass", slot=2, planned=assignment["id"])
        self.post("target", request, 409)
        self.post("library", assignment)
        packets = []
        with self.robot(25, SLOT_CONFIG, transfer=file_receiver(packets)):
            token = self.post("target", request)["token"]
            self.post("library", {**assignment, "previous": assignment["id"], "id": None})
            self.post("upload", {"source": "pass", "token": token}, 409)
        self.assertEqual(packets, [])

    def test_planned_upload_needs_matching_real_selection_and_boot_file(self):
        with self.robot(25, SLOT_CONFIG):
            self.post("target", {"source": "pass", "slot": 1}, 422)
            self.assertIn("token", self.post("target", {"source": "pass", "slot": 2}))
        with self.robot(25, {**SLOT_CONFIG, "__import__('config').read_config('run_file_name')": "main1.py"}):
            self.post("target", {"source": "pass", "slot": 2}, 422)

    def test_sigterm_waits_for_active_upload_to_complete(self):
        packets = []
        receive = file_receiver(packets)
        started = threading.Event()

        def slow_receiver(frame):
            reply = receive(frame)
            if len(packets) > 1:
                started.set()
                time.sleep(0.01)
            return reply

        serve_file = self.tmp / "serve.json"
        env = dict(os.environ, MBOT_EDITOR_HOME=str(self.tmp))
        engine_src = str(Path(__file__).resolve().parent.parent / "packages" / "engine" / "src")
        env["PYTHONPATH"] = engine_src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        with self.robot(33, SLOT_CONFIG, transfer=slow_receiver):
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "mbot_editor.dashboard",
                    "--port",
                    str(self.port),
                    "--http-port",
                    "0",
                    "--serve-file",
                    str(serve_file),
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            try:
                deadline = time.monotonic() + 15
                while not serve_file.exists():
                    if proc.poll() is not None:
                        stderr = proc.stderr.read().decode("utf-8", errors="replace")
                        self.fail(f"Dashboard subprocess exited early ({proc.returncode}): {stderr}")
                    if time.monotonic() > deadline:
                        self.fail("Dashboard subprocess did not write serve.json")
                    time.sleep(0.03)
                sub_url = json.loads(serve_file.read_text(encoding="utf-8"))["url"].rstrip("/")
                orig_url = self.url
                self.url = sub_url
                try:
                    source = "#" + ("a" * 6000) + "\n"
                    target = self.post("target", {"source": source})
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(self.post, "upload", {"source": source, "token": target["token"]})
                        self.assertTrue(started.wait(3))
                        with urlopen(sub_url + "/api/health", timeout=2) as response:
                            self.assertIs(json.load(response)["busy"], True)
                        proc.terminate()
                        result = future.result(timeout=5)
                finally:
                    self.url = orig_url
                self.assertEqual(proc.wait(timeout=5), 0)
                self.assertEqual(result["size"], len(source.encode("utf-8")))
                announced = struct.unpack_from("<I", packets[0], 7)[0]
                received = sum(len(chunk) - 10 for chunk in packets[1:])
                self.assertEqual(received, announced)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=4)
                if proc.stderr is not None:
                    proc.stderr.close()


class DesktopWindowConfigTest(unittest.TestCase):
    def test_main_window_min_size_fits_narrow_tiled_layouts(self):
        config_path = (
            Path(__file__).resolve().parent.parent
            / "apps"
            / "desktop"
            / "src-tauri"
            / "tauri.conf.json"
        )
        config = json.loads(config_path.read_text(encoding="utf-8"))
        windows = config.get("app", {}).get("windows", [])
        main_window = next((w for w in windows if w.get("label") == "main"), None)
        self.assertIsNotNone(main_window, "main window missing from tauri.conf.json")
        self.assertLessEqual(main_window["minWidth"], 480)
        self.assertLessEqual(main_window["minHeight"], 480)
