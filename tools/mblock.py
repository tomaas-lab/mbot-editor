#!/usr/bin/env python3
"""Compatibility entrypoint for mbot_editor.mblock."""

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "packages" / "engine" / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from mbot_editor import mblock as _impl  # noqa: E402

if __name__ == "__main__":
    sys.exit(_impl.main())
else:
    sys.modules[__name__] = _impl
