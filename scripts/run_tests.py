#!/usr/bin/env python3
"""scripts/run_tests.py — Run PySide6 desktop tests and core Python tests in separate processes.

Avoids intermittent Windows PySide6/C-extension Py_FinalizeEx() teardown aborts (-1073740791)
when Qt tests and full-suite tests share a single Python interpreter process.
"""
from __future__ import annotations

import subprocess
import sys


def main() -> int:
    extra = sys.argv[1:] or ["-q"]
    rc1 = subprocess.call([sys.executable, "-m", "pytest", "tests/test_desktop_app.py", *extra])
    rc2 = subprocess.call(
        [sys.executable, "-m", "pytest", "--ignore=tests/test_desktop_app.py", *extra]
    )
    return rc1 or rc2


if __name__ == "__main__":
    sys.exit(main())
