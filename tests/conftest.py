"""Session-wide test environment configuration."""
from __future__ import annotations

import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def pytest_sessionfinish(session, exitstatus):  # type: ignore[no-untyped-def]
    """Optional teardown diagnostics when SAGE_TEST_DIAG=1 is set."""
    if os.environ.get("SAGE_TEST_DIAG") != "1":
        return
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
