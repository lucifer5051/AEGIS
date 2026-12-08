"""Subprocess tests for SAGE_TEST_FASTEXIT=1 pytest_sessionfinish hook (X1)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_fastexit_hook_preserves_zero_and_nonzero_exit_codes(tmp_path):
    pass_file = tmp_path / "test_pass_tiny.py"
    pass_file.write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")

    fail_file = tmp_path / "test_fail_tiny.py"
    fail_file.write_text("def test_fail():\n    assert 1 + 1 == 3\n", encoding="utf-8")

    env = dict(os.environ)
    env["SAGE_TEST_FASTEXIT"] = "1"
    # Load repo tests/conftest.py via -o pythonpath=. and --confcutdir=REPO_ROOT/tests or explicit -p
    rc_pass = subprocess.call(
        [sys.executable, "-m", "pytest", "-q", "-c", str(REPO_ROOT / "pyproject.toml"), str(pass_file)],
        cwd=str(REPO_ROOT),
        env=env,
    )
    rc_fail = subprocess.call(
        [sys.executable, "-m", "pytest", "-q", "-c", str(REPO_ROOT / "pyproject.toml"), str(fail_file)],
        cwd=str(REPO_ROOT),
        env=env,
    )
    assert rc_pass == 0
    assert rc_fail == 1
