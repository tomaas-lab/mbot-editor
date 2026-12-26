import json
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class VersionSyncTest(unittest.TestCase):
    """Ensure the engine, desktop app, workspace manifests, and Arch PKGBUILD share one version."""

    def test_all_release_manifests_share_one_version(self):
        pyproject = tomllib.loads((ROOT / "packages" / "engine" / "pyproject.toml").read_text("utf-8"))
        expected = pyproject["project"]["version"]

        init_text = (ROOT / "packages" / "engine" / "src" / "mbot_editor" / "__init__.py").read_text("utf-8")
        init_match = re.search(r'^__version__\s*=\s*"([^"]+)"', init_text, re.MULTILINE)
        self.assertIsNotNone(init_match)
        self.assertEqual(init_match.group(1), expected)

        cargo = tomllib.loads((ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text("utf-8"))
        self.assertEqual(cargo["package"]["version"], expected)

        tauri_conf = json.loads((ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text("utf-8"))
        self.assertEqual(tauri_conf["version"], expected)

        for manifest in (
            ROOT / "package.json",
            ROOT / "packages" / "engine" / "package.json",
            ROOT / "apps" / "desktop" / "package.json",
        ):
            data = json.loads(manifest.read_text("utf-8"))
            self.assertEqual(data["version"], expected, f"{manifest} version drifted")

        pkgbuild = (ROOT / "apps" / "desktop" / "packaging" / "arch" / "PKGBUILD").read_text("utf-8")
        pkgver_match = re.search(r"^pkgver=([^\s]+)", pkgbuild, re.MULTILINE)
        self.assertIsNotNone(pkgver_match)
        self.assertEqual(pkgver_match.group(1), expected)


if __name__ == "__main__":
    unittest.main()
