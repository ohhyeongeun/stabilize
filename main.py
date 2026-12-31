"""Root entrypoint for launching the ``stabilize`` web workbench."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from stabilize.webapp import run_server  # noqa: E402

if __name__ == "__main__":
    run_server()
