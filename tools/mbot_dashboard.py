#!/usr/bin/env python3
"""Compatibility entrypoint for mbot_editor.dashboard."""

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "packages" / "engine" / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from mbot_editor import dashboard as _impl  # noqa: E402

if __name__ == "__main__":
    try:
        _impl.main()
    except OSError as error:
        sys.exit(f"Unable to start dashboard. {error}")
else:
    sys.modules[__name__] = _impl
