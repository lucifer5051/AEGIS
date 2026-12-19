"""Process-wide typed desktop-control worker (one long-lived worker)."""

from __future__ import annotations

import threading
from typing import Any, Optional

from src.desktop.control_worker import DesktopControlWorker

_lock = threading.Lock()
_worker: Optional[DesktopControlWorker] = None


def attach_control_worker(broker: Any, **kwargs: Any) -> DesktopControlWorker:
    """Create (once) and attach the single long-lived control worker."""
    global _worker
    with _lock:
        if _worker is None:
            _worker = DesktopControlWorker(broker=broker, **kwargs)
            _worker.register_broker_tool()
        return _worker


def get_control_worker(broker: Any = None) -> Optional[DesktopControlWorker]:
    if _worker is not None:
        return _worker
    if broker is not None:
        return attach_control_worker(broker)
    return None


def reset_control_worker_for_tests() -> None:
    global _worker
    with _lock:
        if _worker is not None:
            _worker.stop()
        _worker = None
