"""Independent Windows foreground window observer using ctypes + stdlib only.

Never depends on the MCP server being guarded. On non-Windows platforms or any
inspection failure, returns ("unknown", "").
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
from typing import Tuple

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def get_foreground_window() -> Tuple[str, str]:
    """Return (lowercase_process_basename, window_title) for the current foreground window.

    Returns ("unknown", "") on non-Windows OS or if any Win32 call fails.
    """
    if os.name != "nt":
        return ("unknown", "")
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ("unknown", "")

        title_buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, title_buf, len(title_buf))
        title = title_buf.value or ""

        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ("unknown", title)

        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ("unknown", title)
        try:
            exe_buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(exe_buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, exe_buf, ctypes.byref(size)):
                return ("unknown", title)
            proc_name = Path(exe_buf.value).name.lower() or "unknown"
            return (proc_name, title)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ("unknown", "")
