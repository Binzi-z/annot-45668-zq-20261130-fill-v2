#!/usr/bin/env python3
"""One-command entry point for the capcheck evidence pipeline.

Run with Windows Python 3.12 (standard library only) from the workspace root::

    python run_demo.py

This regenerates ``reports/analysis.json``, ``reports/summary.md``,
``reports/scale_results.json`` and every ``traces/*.json``, and replays all
traces.  Run the test suite separately with::

    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from capcheck.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["all", *sys.argv[1:]]))
