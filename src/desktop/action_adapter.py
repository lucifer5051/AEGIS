"""SAGE Desktop Awareness Subsystem -- Semantic Action Adapter.

Translates authorized SAGE tool invocations into concrete UI Automation actions.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

from src.desktop.client import DesktopObserverClient
from src.desktop.element_registry import DesktopElementRegistry
from src.desktop.errors import DesktopProcessError, DesktopSecurityError
from src.desktop.policy import WindowsDesktopToolPolicy

logger = logging.getLogger(__name__)

#: Install roots searched (two levels deep) for an allowlisted executable that
#: is not on PATH, e.g. Edge under Program Files (x86) or a per-user Spotify.
_INSTALL_ROOTS = (
    "%LOCALAPPDATA%\\BrowserClaw\\Application",
    "%ProgramFiles%",
    "%ProgramFiles(x86)%",
    "%LOCALAPPDATA%\\Programs",
    "%APPDATA%",
    "%SystemRoot%",
    "%SystemRoot%\\System32",
)


@lru_cache(maxsize=None)
def resolve_allowlisted_executable(name: str) -> Optional[str]:
    """Locate an already-allowlisted executable and return its absolute path.

    The caller has validated *name* against the application allowlist; this
    only finds where it is installed so it can be launched by full path when it
    is missing from PATH. The returned file must share the validated basename,
    so a match can never swap in a different binary.
    """
    from src.desktop.browser_resolver import (
        BROWSER_EXE_NAMES,
        browser_launch_target,
        is_browser_name,
        is_generic_browser_word,
    )
    from src.desktop.config import DEFAULT_APPLICATION_ALIASES

    raw = (name or "").strip()
    if not raw:
        return None
    raw_base = Path(raw).name.lower()
    raw_stem = raw_base[:-4] if raw_base.endswith(".exe") else raw_base
    # Every browser word and browser exe name resolves to neo's full path only
    # (Chrome and neo are both chrome.exe, so searching by name starts Chrome).
    if raw_base in BROWSER_EXE_NAMES or (
        raw.lower() not in DEFAULT_APPLICATION_ALIASES
        and (is_browser_name(raw) or is_generic_browser_word(raw_stem))
    ):
        return browser_launch_target(raw)
    name = DEFAULT_APPLICATION_ALIASES.get(raw.lower(), raw)
    wanted = Path(name).name.lower()
    found = shutil.which(name)
    if found and Path(found).name.lower() == wanted:
        return str(Path(found).resolve())

    if os.name == "nt":
        try:
            import winreg

            for root, flag in (
                (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_READ | winreg.KEY_WOW64_64KEY),
                (winreg.HKEY_CURRENT_USER, winreg.KEY_READ),
            ):
                try:
                    with winreg.OpenKey(
                        root,
                        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}",
                        0,
                        flag,
                    ) as key:
                        value, _ = winreg.QueryValueEx(key, "")
                except OSError:
                    continue
                candidate = Path(str(value))
                if candidate.name.lower() == wanted and candidate.is_file():
                    return str(candidate)
        except ImportError:  # pragma: no cover - winreg is Windows-only
            pass

    for root in _INSTALL_ROOTS:
        base = os.path.expandvars(root)
        if not base or base == root or not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            depth = Path(dirpath).relative_to(base).parts
            if len(depth) >= 3:
                dirnames[:] = []
            for filename in filenames:
                if filename.lower() == wanted:
                    return str(Path(dirpath, filename))
    return None


class DesktopActionAdapter:
    """Dispatches semantic UIA actions to the observer and enforces perimeter boundaries."""

    def __init__(
        self,
        client: DesktopObserverClient,
        policy: WindowsDesktopToolPolicy,
        registry: Optional[DesktopElementRegistry] = None,
    ) -> None:
        self._client = client
        self._policy = policy
        self._registry = registry or DesktopElementRegistry()

    def snapshot(self, hwnd: int = 0, max_depth: int = 5) -> Dict[str, Any]:
        """Capture hierarchical accessibility tree."""
        raw = self._client.inspect(hwnd=hwnd, max_depth=max_depth)
        return self._policy.sanitize_untrusted_output(str(raw))

    def screenshot(self, hwnd: int = 0) -> Dict[str, Any]:
        """Capture desktop or window visual frame."""
        raw = self._client.screenshot(hwnd=hwnd)
        return {
            "screenshot_base64": raw.get("screenshot_base64", ""),
            "bounds": raw.get("bounds", {}),
            "untrusted_data": True,
        }

    def get_text(self, automation_id: str = "", name: str = "") -> Dict[str, Any]:
        """Read text from an element via inspect tree."""
        raw = self._client.inspect(hwnd=0, max_depth=3)
        return self._policy.sanitize_untrusted_output(str(raw))

    def invoke(self, automation_id: str = "", name: str = "") -> Dict[str, Any]:
        """Trigger an InvokePattern on a control."""
        if automation_id and self._registry.get_element(automation_id) is not None:
            is_stale, reason = self._registry.is_reference_stale(
                automation_id,
                current_session_generation=getattr(self._client, "session_generation", 1),
            )
            if is_stale:
                raise DesktopSecurityError(f"Stale element reference rejected: {reason}")

        res = self._client.invoke(automation_id=automation_id, name=name)
        return {"status": "SUCCESS", "invoked": True, "detail": res}

    def set_value(self, value: str, automation_id: str = "", name: str = "") -> Dict[str, Any]:
        """Set text into an editable control via ValuePattern."""
        if automation_id and self._registry.get_element(automation_id) is not None:
            is_stale, reason = self._registry.is_reference_stale(
                automation_id,
                current_session_generation=getattr(self._client, "session_generation", 1),
            )
            if is_stale:
                raise DesktopSecurityError(f"Stale element reference rejected: {reason}")

        res = self._client.set_value(value=value, automation_id=automation_id, name=name)
        return {"status": "SUCCESS", "value_set": True, "detail": res}

    def click(self, x: int = -1, y: int = -1, automation_id: str = "", name: str = "") -> Dict[str, Any]:
        """Click a control by selector or coordinate fallback."""
        if automation_id and self._registry.get_element(automation_id) is not None:
            is_stale, reason = self._registry.is_reference_stale(
                automation_id,
                current_session_generation=getattr(self._client, "session_generation", 1),
            )
            if is_stale:
                raise DesktopSecurityError(f"Stale element reference rejected: {reason}")

        res = self._client.click(x=x, y=y, automation_id=automation_id, name=name)
        return {"status": "SUCCESS", "clicked": True, "detail": res}

    def type_text(self, text: str) -> Dict[str, Any]:
        """Simulate keyboard typing into active element."""
        res = self._client.type_text(text=text)
        return {"status": "SUCCESS", "typed": True, "detail": res}

    def shortcut(self, keys: str) -> Dict[str, Any]:
        """Send a keyboard shortcut."""
        res = self._client.shortcut(keys=keys)
        return {"status": "SUCCESS", "shortcut_sent": True, "detail": res}

    def launch_app(self, app_name: str) -> Dict[str, Any]:
        """Launch an allowlisted application."""
        validated_app = self._policy.validate_application_launch(app_name)
        executable = resolve_allowlisted_executable(validated_app)
        if executable is None:
            raise DesktopProcessError(
                f"'{validated_app}' is allowlisted but not installed on this PC; "
                "it was not found on PATH, in the Windows App Paths registry, or "
                "in the standard install folders."
            )
        try:
            proc = subprocess.Popen([executable])
        except OSError as exc:
            raise DesktopProcessError(
                f"Could not start '{executable}': {exc.strerror or exc}"
            ) from exc
        return {"status": "SUCCESS", "launched": executable, "pid": proc.pid}
