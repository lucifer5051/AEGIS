"""Session-wide test environment configuration."""
from __future__ import annotations

import os
import sys
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


_FASTEXIT_CODE: int | None = None


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):  # type: ignore[no-untyped-def]
    """Optional teardown diagnostics (SAGE_TEST_DIAG=1) and fast-exit code capture."""
    global _FASTEXIT_CODE
    if os.environ.get("SAGE_TEST_DIAG") == "1":
        live_threads = [
            f"{t.name}(daemon={t.daemon},ident={t.ident})"
            for t in threading.enumerate()
            if t is not threading.main_thread() and t.is_alive()
        ]
        print(
            f"\n[SAGE_TEST_DIAG] exitstatus={exitstatus} live_threads={live_threads}",
            file=sys.stderr,
            flush=True,
        )
    if os.environ.get("SAGE_TEST_FASTEXIT") == "1":
        _FASTEXIT_CODE = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):  # type: ignore[no-untyped-def]
    """Exit immediately after summary output when SAGE_TEST_FASTEXIT=1 is set."""
    if os.environ.get("SAGE_TEST_FASTEXIT") == "1" and _FASTEXIT_CODE is not None:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_FASTEXIT_CODE)
