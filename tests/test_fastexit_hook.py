"""Subprocess tests for the SAGE_TEST_FASTEXIT hook in tests/conftest.py (X1).

The hook must (a) make the process end through os._exit so interpreter finalization (and atexit
handlers) never run, and (b) preserve pytest's exit status (0 for a pass, 1 for a failing test).
The temporary project loads the REAL hook functions from tests/conftest.py and registers an atexit
marker: if the marker file is missing after the run, the process left through os._exit.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_SOURCE = REPO_ROOT / "tests" / "conftest.py"


def _make_project(tmp_path: Path, name: str, passing: bool) -> tuple[Path, Path]:
    proj = tmp_path / name
    proj.mkdir()
    marker = proj / "atexit_ran.txt"
    (proj / "conftest.py").write_text(
        textwrap.dedent(
            f"""
            import atexit, importlib.util, pathlib

            spec = importlib.util.spec_from_file_location("sage_repo_conftest", r"{HOOK_SOURCE}")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            pytest_sessionfinish = mod.pytest_sessionfinish
            pytest_unconfigure = mod.pytest_unconfigure
            atexit.register(lambda: pathlib.Path(r"{marker}").write_text("ran"))
            """
        ),
        encoding="utf-8",
    )
    expected = 2 if passing else 3
    (proj / "test_tiny.py").write_text(f"def test_x():\n    assert 1 + 1 == {expected}\n", encoding="utf-8")
    return proj, marker


def _run(proj: Path, fastexit: bool) -> int:
    env = dict(os.environ)
    env.pop("SAGE_TEST_FASTEXIT", None)
    if fastexit:
        env["SAGE_TEST_FASTEXIT"] = "1"
    return subprocess.call(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(proj), str(proj)],
        cwd=str(proj),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_fastexit_preserves_exit_codes_and_skips_interpreter_finalization(tmp_path):
    ok_proj, ok_marker = _make_project(tmp_path, "ok", passing=True)
    bad_proj, bad_marker = _make_project(tmp_path, "bad", passing=False)

    assert _run(ok_proj, fastexit=True) == 0
    assert _run(bad_proj, fastexit=True) == 1
    # os._exit skips atexit handlers: no marker means the hook really ended the process.
    assert not ok_marker.exists()
    assert not bad_marker.exists()


def test_without_the_variable_the_process_exits_normally(tmp_path):
    ok_proj, ok_marker = _make_project(tmp_path, "ok2", passing=True)
    bad_proj, bad_marker = _make_project(tmp_path, "bad2", passing=False)

    assert _run(ok_proj, fastexit=False) == 0
    assert _run(bad_proj, fastexit=False) == 1
    # Control: normal exit runs atexit handlers, proving the marker mechanism works.
    assert ok_marker.exists()
    assert bad_marker.exists()
