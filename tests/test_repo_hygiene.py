import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY_SUFFIXES = {".wav", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".icns", ".mblock"}
SKIP_PREFIXES = (
    "packages/engine/src/mbot_editor/dashboard/vendor/",
    "cyberpi/template/cyberpi/",
    "bun.lock",
    "packages/engine/uv.lock",
    "apps/desktop/src-tauri/Cargo.lock",
)

PUBLIC_REPO_SLUG = "tom" + "aas-lab/mbot-editor"

FORBIDDEN_TOKENS = (
    "tom" + "aas",
    "super" + "-voiture",
    "debug" + "-bras",
    "SUPER " + "VOITURE",
    "Diagnostic " + "du bras",
    "/" + "home/",
    "/" + "Users/",
)

FRENCH_DIACRITICS = re.compile(
    r"[\u00e0\u00e2\u00e4\u00e7\u00e8\u00e9\u00ea\u00eb\u00ee\u00ef\u00f4\u00f6\u00f9\u00fb\u00fc"
    r"\u00c0\u00c2\u00c4\u00c7\u00c8\u00c9\u00ca\u00cb\u00ce\u00cf\u00d4\u00d6\u00d9\u00db\u00dc"
    r"\u0153\u0152\u00ab\u00bb]"
)

FRENCH_WORDS = re.compile(
    r"\b(" + "|".join((
        "voiture", "chantier", "manette", "emplacement", "bibliotheque",
        "televerse", "verifiez", "demarrage", "pince", "arret",
        "butee", "recul", "tourbillon", "brouillon",
    )) + r")\b",
    re.IGNORECASE,
)


def tracked_files() -> list[Path]:
    output = subprocess.check_output(["git", "-C", str(ROOT), "ls-files"], text=True)
    return [ROOT / line for line in output.splitlines() if line]


class RepoHygieneTest(unittest.TestCase):
    def test_no_personal_agent_tooling_is_tracked(self):
        tracked = [path.relative_to(ROOT).as_posix() for path in tracked_files()]
        leaked = [p for p in tracked if p.startswith((".agents/", ".claude/"))]
        self.assertEqual(leaked, [], f"Agent tooling should not be tracked: {leaked[:10]}")

    def test_apps_and_shared_follow_cyberpi_micropython_syntax(self):
        unsupported = (ast.JoinedStr, ast.AnnAssign, ast.NamedExpr, ast.Match)
        targets = (
            sorted((ROOT / "cyberpi" / "apps").glob("*/main.py"))
            + sorted((ROOT / "cyberpi" / "shared").glob("*.py"))
        )
        self.assertTrue(targets)
        for path in targets:
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    self.assertNotIsInstance(node, unsupported)
                    if isinstance(node, ast.arg):
                        self.assertIsNone(node.annotation)
                    if isinstance(node, ast.FunctionDef):
                        self.assertIsNone(node.returns)

    def test_tracked_text_files_contain_no_personal_leaks_or_french_text(self):
        violations: list[str] = []
        for path in tracked_files():
            rel = path.relative_to(ROOT).as_posix()
            if path.suffix.lower() in BINARY_SUFFIXES or rel.startswith(SKIP_PREFIXES):
                continue
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            scrubbed = text.replace(PUBLIC_REPO_SLUG, "")
            for token in FORBIDDEN_TOKENS:
                if token.lower() in scrubbed.lower():
                    violations.append(f"{rel}: contains forbidden token {token!r}")
            if path.resolve() == Path(__file__).resolve():
                continue
            diacritic = FRENCH_DIACRITICS.search(text)
            if diacritic:
                violations.append(f"{rel}: contains French diacritic/guillemet {diacritic.group(0)!r}")
            word = FRENCH_WORDS.search(text)
            if word:
                violations.append(f"{rel}: contains French word {word.group(0)!r}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_unit_tests_ignore_poisoned_user_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            poisoned = Path(tmp)
            (poisoned / "apps" / "poison").mkdir(parents=True)
            (poisoned / "apps" / "poison" / "main.py").write_text("def broken(:\n", encoding="utf-8")
            (poisoned / "shared").mkdir(parents=True)
            (poisoned / "shared" / "servos.py").write_text("def broken(:\n", encoding="utf-8")
            env = os.environ.copy()
            env["MBOT_EDITOR_HOME"] = str(poisoned)
            targets = [
                "tests.test_smart_rover.BundledArchiveTest",
                "tests.test_arm_diagnostics.MicroPythonTest",
                "tests.test_mblock.PackTest",
                "tests.test_mbot_dashboard.DashboardTest.test_examples_are_self_contained_and_check_never_runs_the_source",
            ]
            result = subprocess.run(
                [sys.executable, "-m", "unittest", *targets],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
