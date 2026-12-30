"""Allow running ``python -m stabilize``."""

from __future__ import annotations

import sys

from stabilize.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
