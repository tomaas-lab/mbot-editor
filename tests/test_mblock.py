import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tools import mblock

SMART_ROVER = Path(__file__).resolve().parent.parent / "cyberpi" / "apps" / "smart-rover" / "main.py"
MBLOCK_561_ENTRIES = [
    "project.json",
    "83a9787d4cb6f3b7632b4ddfebf74367.wav",
    "83c36d806dc92327b9e7049a565c6bff.wav",
    "17de46c9724828fbe0c199648cfe8579.svg",
    "fb1d4d05079092f85e037530303e1941.svg",
    "1828582f8a2212f26fa082d46b00714c.svg",
    "2982fc8705b563ff942c3eba3cb6358b.svg",
    "mscratch.json",
    "mblock5",
]


def read_entries(archive: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(archive) as file:
        return {name: file.read(name) for name in file.namelist()}


def write_entries(archive: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(archive, "w") as file:
        for name, payload in entries.items():
            file.writestr(name, payload)


def cyberpi_of(document: dict) -> dict:
    devices = document.get("targets") or document["spritesState"].values()
    [device] = [device for device in devices if device.get("deviceId") == "cyberpi"]
    return device


def run_without_shared(code: str, **modules: object) -> dict[str, object]:
    blocked = {"shared": None, "shared.motion": None}
    namespace = {"__name__": "__main__"}
    with mock.patch.dict(sys.modules, modules | blocked):
        exec(code, namespace)
    return namespace


class MblockTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.apps = self.tmp / "apps"
        self.dist = self.tmp / "dist"
        self.shared = self.tmp / "shared"
        self.data_home = self.tmp / "user-data"
        env_patch = mock.patch.dict(os.environ, {"MBOT_EDITOR_HOME": str(self.data_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def write_app(self, slug: str, code: str) -> Path:
        source = self.apps / slug / "main.py"
        source.parent.mkdir(parents=True)
        source.write_bytes(code.encode("utf-8"))
        return source

    def write_shared(self, **codes: str) -> None:
        self.shared.mkdir(exist_ok=True)
        for name, code in codes.items():
            (self.shared / f"{name}.py").write_bytes(code.encode("utf-8"))


class PackTest(MblockTestCase):
    def test_smart_rover_archive_matches_the_mblock_layout(self):
        archive = mblock.pack_source(
            SMART_ROVER, self.dist / "app.mblock", shared_dir=mblock.DEFAULT_SHARED_DIR
        )

        code = mblock.bundle_source(SMART_ROVER, shared_dir=mblock.DEFAULT_SHARED_DIR)
        self.assertNotRegex(code, r"(?m)^\s*from shared")
        entries = read_entries(archive)
        self.assertEqual(list(entries), MBLOCK_561_ENTRIES)
        for name in ("project.json", "mscratch.json"):
            document = json.loads(entries[name])
            self.assertEqual(cyberpi_of(document)["codes"]["python"], code)
            compact = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
            self.assertEqual(entries[name], compact.encode("utf-8"))

        app = mblock.extract_mblock(archive)
        self.assertEqual(app.code, code)
        self.assertEqual(app.mblock_version, "5.6.1")
        self.assertEqual(app.cyberpi_ext_version, "1.1.46")

    def test_repeated_packs_overwrite_with_identical_bytes(self):
        output = self.dist / "app.mblock"
        first = mblock.pack_source(
            SMART_ROVER, output, shared_dir=mblock.DEFAULT_SHARED_DIR
        ).read_bytes()
        output.write_bytes(b"stale")
        second = mblock.pack_source(
            SMART_ROVER, output, shared_dir=mblock.DEFAULT_SHARED_DIR
        ).read_bytes()

        self.assertEqual(first, second)
        self.assertEqual(list(self.dist.iterdir()), [output])

    def test_source_bytes_survive_pack_and_unpack(self):
        codes = {
            "unicode": 'print("Ready to roll \u2713 \U0001f916")\n',
            "crlf": 'a = 1\r\nprint("ok")\r\n',
            "no-final-newline": "a = 1",
        }
        for slug, code in codes.items():
            with self.subTest(slug):
                source = self.write_app(slug, code)
                archive = mblock.pack_source(source, self.dist / f"{slug}.mblock")
                output = self.tmp / slug / "main.py"
                mblock.unpack_mblock(archive, output)
                self.assertEqual(output.read_bytes(), code.encode("utf-8"))

    def test_unicode_is_stored_as_utf8(self):
        source = self.write_app("app", 'print("mBot2 \u2192 ok")\n')
        entries = read_entries(mblock.pack_source(source, self.dist / "app.mblock"))
        for name in ("project.json", "mscratch.json"):
            self.assertIn("mBot2 \u2192 ok".encode("utf-8"), entries[name])

    def test_failed_pack_keeps_the_previous_archive(self):
        source = self.write_app("app", "a = 1\n")
        output = mblock.pack_source(source, self.dist / "app.mblock")
        before = output.read_bytes()
        source.write_text("def broken(:\n")

        with self.assertRaises(mblock.MblockError):
            mblock.pack_source(source, output)
        self.assertEqual(output.read_bytes(), before)


class BundleTest(MblockTestCase):
    def bundle(self, code: str) -> str:
        return mblock.bundle_source(self.write_app("app", code), self.shared)

    def test_app_using_shared_motion_runs_without_the_shared_package(self):
        source = self.write_app(
            "app", "from shared.motion import apply_drive\n\napply_drive(100, 0, True)\n"
        )
        mblock.check_source(source)
        archive = mblock.pack_source(source, self.dist / "app.mblock")
        first = archive.read_bytes()
        self.assertEqual(mblock.pack_source(source, archive).read_bytes(), first)

        mbot2 = mock.Mock()
        code = mblock.extract_mblock(archive).code
        run_without_shared(code, gamepad=mock.Mock(), mbot2=mbot2, mbuild=mock.Mock())
        mbot2.drive_power.assert_called_once_with(-100, 100)

    def test_bundle_layout(self):
        self.write_shared(
            low="# Ready\r\nimport time\r\nimport mbot2\r\n\r\nLOW = 1  # low\r\n",
            high=(
                "import time\n\nfrom shared.low import LOW\n\n"
                "def high():\n    # high\n    return LOW + 1\n\n\n"
            ),
        )
        bundle = self.bundle(
            "# app\nimport time\nfrom cyberpi import (\n    led,\n    audio,\n)\n"
            "from shared.high import (\n    high,\n)\n\nresult = high()  # end"
        )
        self.assertEqual(
            bundle,
            "import time\nimport mbot2\nfrom cyberpi import (\n    led,\n    audio,\n)\n\n"
            "# --- shared/low.py ---\n# Ready\n\nLOW = 1  # low\n\n"
            "# --- shared/high.py ---\ndef high():\n    # high\n    return LOW + 1\n\n"
            "# --- app/main.py ---\n# app\n\nresult = high()  # end\n",
        )

    def test_user_shared_override_takes_precedence_over_repo_shared(self):
        user_shared = self.data_home / "shared"
        user_shared.mkdir(parents=True)
        (user_shared / "servos.py").write_text(
            'ARM_PORT = "S4"\nARM_UP = 2\nARM_DOWN = 70\nARM_START = 35\n'
            'CLAW_PORT = "S3"\nCLAW_OPEN = 88\nCLAW_CLOSED = 152\nCLAW_START = 88\n'
        )
        source = self.write_app("custom", "from shared.motion import ARM_DOWN, CLAW_CLOSED\n")
        bundled = mblock.bundle_source(source, data_dir=self.data_home)
        self.assertIn("ARM_DOWN = 70", bundled)
        self.assertIn("CLAW_CLOSED = 152", bundled)

        repo_only = mblock.bundle_source(source, include_user_shared=False, data_dir=self.data_home)
        self.assertNotIn("ARM_DOWN = 70", repo_only)

    def test_module_shared_by_two_dependents_is_bundled_once(self):
        self.write_shared(
            a="LOG = []\nLOG.append('a')\n",
            b="from shared.a import LOG\nLOG.append('b')\n",
            c="from shared.a import LOG\nLOG.append('c')\n",
        )
        bundle = self.bundle("from shared.c import LOG\nfrom shared.b import LOG\n")
        self.assertEqual(run_without_shared(bundle)["LOG"], ["a", "c", "b"])

    def test_text_that_looks_like_an_import_is_kept(self):
        self.write_shared(a="A = 1\n")
        text = "\nimport time\nfrom shared.a import A\n"
        bundle = self.bundle(f'from shared.a import A\nTEXT = """{text}"""\n')
        self.assertEqual(run_without_shared(bundle)["TEXT"], text)

    def test_names_local_to_functions_and_comprehensions_do_not_collide(self):
        self.write_shared(
            a="A = [i for i in range(3)]\n\ndef first():\n    x = A[0]\n    return x\n"
        )
        bundle = self.bundle(
            "from shared.a import A, first\nx = first()\nresult = [i + x for i in A]\n"
        )
        self.assertEqual(run_without_shared(bundle)["result"], [0, 1, 2])

    def test_rejected_bundles(self):
        self.write_shared(
            a="import json\n\nA = 1\n",
            uses_missing="from shared.a import GHOST\n",
            loop_one="from shared.loop_two import TWO\nONE = 1\n",
            loop_two="from shared.loop_one import ONE\nTWO = 2\n",
            loop_self="from shared.loop_self import ME\nME = 1\n",
            same_a="A = 2\nB = 3\n",
            sibling="from .a import A\nS = 1\n",
            state="def reset():\n    global count\n    count = 0\n",
            broken="def broken(:\n",
        )
        cases = {
            "missing module": ("from shared.ghost import A", "ghost.py"),
            "missing symbol": ("from shared.a import GHOST", "GHOST"),
            "missing symbol in a shared module": ("from shared.uses_missing import GHOST", "GHOST"),
            "external import is not a symbol": ("from shared.a import json", "json"),
            "cycle": ("from shared.loop_one import ONE", "loop_one -> loop_two -> loop_one"),
            "self import": ("from shared.loop_self import ME", "loop_self -> loop_self"),
            "syntax error": ("from shared.broken import x", "broken.py"),
            "name in app and shared": ("from shared.a import A\nA = 2", "'A'"),
            "function in app and shared": ("from shared.a import A\ndef A(): pass", "'A'"),
            "name in a conditional block": ("from shared.a import A\nif A:\n    A = 2", "'A'"),
            "name in two shared modules": (
                "from shared.a import A\nfrom shared.same_a import B", "'A'"
            ),
            "name hides an import": ("from shared.a import A\njson = 1", "'json'"),
            "one name for two imports": ("from shared.a import A\nimport time as json", "'json'"),
            "global state": ("from shared.state import reset\ncount = 5", "'count'"),
            "plain package import": ("import shared", "main.py:1"),
            "plain module import": ("import shared.a", "main.py:1"),
            "import among others": ("import time, shared.a", "main.py:1"),
            "module from package": ("from shared import a", "main.py:1"),
            "star": ("from shared.a import *", "main.py:1"),
            "alias": ("from shared.a import A as B", "main.py:1"),
            "inside a function": ("def f():\n    from shared.a import A", "main.py:2"),
            "inside a condition": ("if True:\n    from shared.a import A", "main.py:2"),
            "nested module": ("from shared.a.b import A", "main.py:1"),
            "relative": ("from .shared.a import A", "main.py:1"),
            "relative in a shared module": ("from shared.sibling import S", "sibling.py:1"),
            "statement after an import": ("from shared.a import A; x = 1", "main.py:1"),
            "statement before an import": (
                "from shared.a import A\nx = 1; import time", "main.py:2"
            ),
        }
        source = self.write_app("app", "")
        for label, (code, culprit) in cases.items():
            with self.subTest(label):
                source.write_text(code + "\n")
                with self.assertRaises(mblock.MblockError) as caught:
                    mblock.bundle_source(source, self.shared)
                self.assertIn(culprit, str(caught.exception))

    def test_collision_names_both_files(self):
        self.write_shared(a="A = 1\n")
        with self.assertRaises(mblock.MblockError) as caught:
            self.bundle("from shared.a import A\nA = 2\n")
        message = str(caught.exception)
        self.assertIn(str(self.shared / "a.py"), message)
        self.assertIn(str(self.apps / "app" / "main.py"), message)


class BoundaryErrorTest(MblockTestCase):
    def setUp(self):
        super().setUp()
        self.archive = mblock.pack_source(
            SMART_ROVER, self.tmp / "app.mblock", shared_dir=mblock.DEFAULT_SHARED_DIR
        )
        self.entries = read_entries(self.archive)

    def edit_cyberpi(self, name: str, **changes: object) -> None:
        document = json.loads(self.entries[name])
        cyberpi_of(document).update(changes)
        self.entries[name] = json.dumps(document).encode("utf-8")

    def assert_unpack_rejected(self) -> None:
        output = self.tmp / "out.py"
        with self.assertRaises(mblock.MblockError):
            mblock.unpack_mblock(self.archive, output)
        self.assertFalse(output.exists())

    def test_rewritten_archive_is_accepted_when_unchanged(self):
        write_entries(self.archive, self.entries)
        app = mblock.unpack_mblock(self.archive, self.tmp / "out.py")
        self.assertEqual(
            app.code, mblock.bundle_source(SMART_ROVER, shared_dir=mblock.DEFAULT_SHARED_DIR)
        )

    def test_corrupt_zip(self):
        damaged_data = bytearray(self.archive.read_bytes())
        damaged_data[60:200] = b"\xff" * 140
        for label, payload in {"not a zip": b"nope", "damaged": bytes(damaged_data)}.items():
            with self.subTest(label):
                self.archive.write_bytes(payload)
                self.assert_unpack_rejected()

    def test_missing_archive_member(self):
        for name in ("project.json", "mscratch.json", "mblock5"):
            with self.subTest(name):
                entries = {key: value for key, value in self.entries.items() if key != name}
                write_entries(self.archive, entries)
                self.assert_unpack_rejected()

    def test_invalid_json(self):
        for payload in (b"{", b"[]", b"\xff"):
            with self.subTest(payload):
                write_entries(self.archive, self.entries | {"project.json": payload})
                self.assert_unpack_rejected()

    def test_mismatched_code(self):
        self.edit_cyberpi("mscratch.json", codes={"python": "other = 1"})
        write_entries(self.archive, self.entries)
        self.assert_unpack_rejected()

    def test_missing_cyberpi_target(self):
        self.edit_cyberpi("project.json", deviceId="codey")
        write_entries(self.archive, self.entries)
        self.assert_unpack_rejected()

    def test_block_mode_project(self):
        self.edit_cyberpi("project.json", editorMode="block")
        write_entries(self.archive, self.entries)
        self.assert_unpack_rejected()

    def test_missing_archive_file(self):
        self.archive.unlink()
        self.assert_unpack_rejected()

    def test_python_syntax_error(self):
        source = self.write_app("app", "def broken(:\n")
        with self.assertRaises(mblock.MblockError):
            mblock.check_source(source)

    def test_source_that_is_not_utf8(self):
        source = self.write_app("app", "")
        source.write_bytes(b'print("\xff")\n')
        with self.assertRaises(mblock.MblockError):
            mblock.check_source(source)

    def test_slug_that_leaves_the_apps_directory(self):
        self.assertEqual(mblock.validate_slug("smart-rover"), "smart-rover")
        for slug in ("", ".", "..", "../x", "a/b", "a\\b", "/x"):
            with self.subTest(slug), self.assertRaises(mblock.MblockError):
                mblock.validate_slug(slug)


class LocalStorageAndMigrationTest(MblockTestCase):
    def test_discover_apps_merges_repo_and_user_with_user_precedence(self):
        user_app = self.data_home / "apps" / "custom-bot" / "main.py"
        user_app.parent.mkdir(parents=True)
        user_app.write_text("x = 1\n")
        override = self.data_home / "apps" / "smart-rover" / "main.py"
        override.parent.mkdir(parents=True)
        override.write_text("x = 2\n")

        found = {p.parent.name: p for p in mblock.discover_apps(data_dir=self.data_home)}
        self.assertEqual(found["custom-bot"], user_app)
        self.assertEqual(found["smart-rover"], override)
        self.assertIn("arm-diagnostics", found)

    def test_migrate_on_fresh_repo_skips_public_defaults_unless_requested(self):
        noop = mblock.migrate_local_data(data_dir=self.data_home)
        self.assertEqual(noop["copied_apps"], [])
        self.assertEqual(noop["copied_shared"], [])

        explicit = mblock.migrate_local_data(
            data_dir=self.data_home,
            app_slugs=("smart-rover",),
            include_defaults=True,
        )
        self.assertEqual(explicit["copied_apps"], ["smart-rover"])
        self.assertEqual(explicit["copied_shared"], ["servos.py"])

    def test_migrate_is_idempotent_and_remaps_orphaned_sqlite_references(self):
        self.write_app("legacy-bot", "x = 1\n")
        self.write_shared(servos='ARM_PORT = "S4"\nARM_UP = 1\nARM_DOWN = 71\nARM_START = 35\n')
        self.data_home.mkdir(parents=True)
        db_path = self.data_home / "library.sqlite3"
        with sqlite3.connect(db_path) as db:
            db.executescript("""
                CREATE TABLE programs (
                    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, source TEXT NOT NULL,
                    version INTEGER NOT NULL, modified INTEGER NOT NULL, archived INTEGER NOT NULL
                );
                CREATE TABLE plan (
                    slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 1 AND 8), program TEXT NOT NULL
                );
                CREATE TABLE snapshot (id INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE models (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, archived INTEGER NOT NULL, version INTEGER NOT NULL
                );
            """)
            db.execute("INSERT INTO plan VALUES (1, 'app:removed-bot')")
            db.execute("INSERT INTO models VALUES ('app:removed-bot', 'Old Custom', 0, 2)")
        self.write_app("removed-bot", "y = 2\n")

        first = mblock.migrate_local_data(
            apps_source=self.apps,
            shared_source=self.shared,
            data_dir=self.data_home,
            app_slugs=("legacy-bot",),
        )
        self.assertEqual(first["copied_apps"], ["legacy-bot"])
        self.assertEqual(first["copied_shared"], ["servos.py"])
        self.assertEqual(first["remapped"], [("app:removed-bot", "migrated-removed-bot")])
        self.assertTrue(Path(first["backup"]).is_file())

        # Modify user file and verify a second migration never overwrites user edits.
        user_servos = self.data_home / "shared" / "servos.py"
        user_servos.write_text("ARM_DOWN = 75\n")
        second = mblock.migrate_local_data(
            apps_source=self.apps,
            shared_source=self.shared,
            data_dir=self.data_home,
            app_slugs=("legacy-bot",),
        )
        self.assertEqual(second["copied_apps"], [])
        self.assertEqual(second["copied_shared"], [])
        self.assertEqual(second["remapped"], [])
        self.assertIsNone(second["backup"])
        self.assertEqual(user_servos.read_text(), "ARM_DOWN = 75\n")

        with sqlite3.connect(db_path) as db:
            self.assertEqual(
                db.execute("SELECT slot, program FROM plan").fetchall(),
                [(1, "migrated-removed-bot")],
            )
            self.assertEqual(
                db.execute("SELECT id, name, source FROM programs").fetchall(),
                [("migrated-removed-bot", "Old Custom", "y = 2\n")],
            )
            self.assertEqual(db.execute("SELECT * FROM models").fetchall(), [])


class CliTest(MblockTestCase):
    def run_cli(self, *args: object) -> int:
        self.stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.stderr):
            return mblock.main([str(arg) for arg in args])

    def assert_cli_error(self, *args: object) -> None:
        self.assertEqual(self.run_cli(*args), 1)
        self.assertTrue(self.stderr.getvalue().startswith("error: "))

    def pack(self, *args: object) -> tuple[object, ...]:
        return ("pack", *args, "--apps-dir", self.apps, "--dist-dir", self.dist)

    def test_pack_then_unpack(self):
        source = self.write_app("robot", "a = 1\n")
        self.assertEqual(self.run_cli(*self.pack("robot")), 0)

        archive = self.dist / "robot.mblock"
        self.assertEqual(self.run_cli("unpack", archive, "copy", "--apps-dir", self.apps), 0)
        copy = self.apps / "copy" / "main.py"
        self.assertEqual(copy.read_bytes(), source.read_bytes())

    def test_unpack_defaults_to_user_data_dir(self):
        source = self.write_app("robot", "a = 1\n")
        self.assertEqual(self.run_cli(*self.pack("robot")), 0)

        archive = self.dist / "robot.mblock"
        self.assertEqual(self.run_cli("unpack", archive, "my-copy"), 0)
        copy = self.data_home / "apps" / "my-copy" / "main.py"
        self.assertEqual(copy.read_bytes(), source.read_bytes())

    def test_out_replaces_the_default_destination(self):
        self.write_app("robot", "a = 1\n")
        archive = self.tmp / "custom.mblock"
        output = self.tmp / "custom.py"
        self.assertEqual(self.run_cli(*self.pack("robot"), "--out", archive), 0)
        self.assertEqual(self.run_cli("unpack", archive, "robot", "--out", output), 0)

        self.assertEqual(output.read_text(), "a = 1\n")
        self.assertFalse(self.dist.exists())

    def test_pack_all_writes_one_archive_per_app(self):
        self.write_app("one", "a = 1\n")
        self.write_app("two", "a = 2\n")
        self.assertEqual(self.run_cli(*self.pack("--all")), 0)

        codes = {path.name: mblock.extract_mblock(path).code for path in self.dist.iterdir()}
        self.assertEqual(codes, {"one.mblock": "a = 1\n", "two.mblock": "a = 2\n"})

    def test_check_covers_one_app_or_every_app(self):
        self.write_app("good", "a = 1\n")
        self.assertEqual(self.run_cli("check", "--apps-dir", self.apps), 0)

        self.write_app("wrong", "def broken(:\n")
        self.assertEqual(self.run_cli("check", "good", "--apps-dir", self.apps), 0)
        self.assert_cli_error("check", "wrong", "--apps-dir", self.apps)
        self.assert_cli_error("check", "--apps-dir", self.apps)

    def test_shared_dir_is_used_by_pack_and_check(self):
        self.write_shared(speed="SPEED = 40\n")
        self.write_app("robot", "from shared.speed import SPEED\nresult = SPEED * 2\n")
        shared = ("--shared-dir", self.shared)
        self.assertEqual(self.run_cli("check", "robot", "--apps-dir", self.apps, *shared), 0)
        self.assertEqual(self.run_cli(*self.pack("robot"), *shared), 0)

        code = mblock.extract_mblock(self.dist / "robot.mblock").code
        self.assertEqual(run_without_shared(code)["result"], 80)

        self.assert_cli_error("check", "robot", "--apps-dir", self.apps)
        self.assert_cli_error(*self.pack("robot"))

    def test_errors_return_1(self):
        self.write_app("robot", "a = 1\n")
        bad_archive = self.tmp / "bad.mblock"
        bad_archive.write_bytes(b"nope")
        cases = {
            "corrupt archive": ("unpack", bad_archive, "new", "--apps-dir", self.apps),
            "unknown app": self.pack("ghost"),
            "unknown app check": ("check", "ghost", "--apps-dir", self.apps),
            "path traversal": self.pack("../x"),
            "nested slug": self.pack("a/b"),
            "no selection": self.pack(),
            "slug with --all": self.pack("robot", "--all"),
            "--all with --out": self.pack("--all", "--out", self.tmp / "x.mblock"),
            "output is a directory": self.pack("robot", "--out", self.tmp),
            "no app": ("check", "--apps-dir", self.tmp / "empty"),
        }
        for label, args in cases.items():
            with self.subTest(label):
                self.assert_cli_error(*args)
        self.assertFalse(self.dist.exists())


if __name__ == "__main__":
    unittest.main()
