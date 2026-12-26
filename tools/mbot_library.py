"""Compatibility alias for mbot_editor.library."""

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "packages" / "engine" / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from mbot_editor import library as _impl  # noqa: E402

sys.modules[__name__] = _impl
