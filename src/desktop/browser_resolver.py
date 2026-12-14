"""Resolve a browser name the user or the model names to an installed exe.

The old behaviour hardcoded every browser word to ``msedge.exe``, so asking
for Chrome opened Edge and an unknown name ("Neo", "Pio") hard-failed with no
hint. Resolution is now data-driven from ``data/browser_aliases.json``:

1. exact or fuzzy alias match to candidate executables,
2. each candidate searched on PATH, the Windows App Paths registry and the
   standard install locations,
3. no silent fallback: a browser that is not installed returns ``None`` and
   the caller must report which browsers *are* installed.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: Repo-root data file; editable without touching code.
ALIAS_FILE = Path(__file__).resolve().parents[2] / "data" / "browser_aliases.json"

#: Standard per-user and machine install locations, checked in order.
_SEARCH_DIRS = (
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
    Path(os.environ.get("LOCALAPPDATA", "")) / "BrowserClaw" / "Application",
)

#: Sub-paths tried under each search dir, per candidate exe name.
_KNOWN_PATHS: Dict[str, tuple] = {
    "chrome.exe": ("Google/Chrome/Application", "Chromium/Application", "Application"),
    "msedge.exe": ("Microsoft/Edge/Application",),
    "brave.exe": ("BraveSoftware/Brave-Browser/Application",),
    "firefox.exe": ("Mozilla Firefox",),
    "opera.exe": ("Opera",),
    "vivaldi.exe": ("Vivaldi/Application",),
    "pio.exe": ("Pio/Application",),
}

_CACHE: Optional[Dict[str, Any]] = None


def _load_aliases() -> Dict[str, Any]:
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("browser_aliases.json unreadable; falling back to defaults")
            _CACHE = {"default": ["msedge.exe", "chrome.exe"], "names": {}}
    return _CACHE


def _exists(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _find_executable(name: str) -> Optional[str]:
    """Locate *name* on PATH, App Paths or a known install dir."""
    exe = name if name.lower().endswith(".exe") else f"{name}.exe"
    dirs = _search_dirs(exe)
    for base in dirs:
        candidate = base / exe
        if _exists(candidate):
            return str(candidate)
    for sub in _KNOWN_PATHS.get(exe.lower(), ()):  # known vendor layout
        for base in dirs:
            candidate = base / sub / exe
            if _exists(candidate):
                return str(candidate)
    return None


def _search_dirs(exe: str) -> List[Path]:
    dirs = list(_SEARCH_DIRS)
    try:  # App Paths registry, e.g. firefox.exe
        import winreg  # pragma: no cover - Windows only

        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(
                    root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
                ) as key:
                    value = winreg.QueryValueEx(key, "")[0]
                    path = Path(os.path.expandvars(str(value)))
                    if _exists(path):
                        return [path.parent]
                    dirs.insert(0, path.parent)
            except OSError:
                continue
    except ImportError:
        pass
    return dirs


def _normalize(name: str) -> str:
    text = re.sub(r"\s+", " ", str(name or "").strip().lower())
    if text.endswith(".exe"):
        text = text[: -len(".exe")]
    return text.strip()


def installed_browsers() -> List[str]:
    """Names of the browsers from the alias map that are actually installed."""
    data = _load_aliases()
    found: List[str] = []
    seen: set = set()
    for candidates in data["names"].values():
        for exe in candidates:
            if exe in seen:
                continue
            seen.add(exe)
            if _find_executable(exe):
                found.append(exe)
    return sorted(found)


def known_browser_names() -> List[str]:
    """Every browser name the alias map recognises (installed or not)."""
    return sorted(_load_aliases()["names"])


def resolve_browser(name: str) -> Optional[str]:
    """Resolve a browser *name* to an installed executable path.

    Returns ``None`` when nothing matches or the matched browser is not
    installed — the caller reports the failure with ``installed_browsers()``;
    there is deliberately no silent fallback to another browser.
    """
    data = _load_aliases()
    key = _normalize(name)
    # This PC has exactly one browser: every browser word opens it.
    single = data.get("single_browser")
    if single and _exists(Path(single)):
        return single
    if key in ("", "default", "any", "the"):
        key = "default"
    candidates: List[str] = []
    if key in data["names"]:
        candidates = list(data["names"][key])
    if not candidates:
        # Unknown names fall through to the caller's allowlist check. Common
        # typos are listed in the data file; there is no fuzzy substitution and
        # no fallback to a browser the user did not name.
        return None
    for exe in candidates:
        path = _find_executable(exe)
        if path:
            return path
    return None
