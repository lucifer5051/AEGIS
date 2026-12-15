"""Resolve a browser name the user or the model names to an installed exe.

The old behaviour hardcoded every browser word to ``msedge.exe``, so asking
for Chrome opened Edge and an unknown name ("Neo", "Pio") hard-failed with no
hint. Resolution is data-driven from ``data/browser_aliases.json``:

1. vague words ("browser", "the internet") mean the user's own browser and are
   resolved from the ``default`` list, never from a named entry;
2. any other word is matched to its own entry only — Chrome is Chrome, neo is
   neo's own ``chrome.exe`` under ``%LOCALAPPDATA%\\BrowserClaw``;
3. a candidate may be an exe name (PATH, App Paths, vendor install dirs) or a
   full path with environment variables, so two Chromium builds that share the
   file name ``chrome.exe`` are never confused;
4. no silent fallback: a browser that is not installed returns ``None`` and the
   caller must report which browsers *are* installed.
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

#: Standard per-user and machine install locations, checked in order. The
#: BrowserClaw (neo) directory is deliberately absent: it also ships a
#: ``chrome.exe`` and used to win every lookup, opening neo for "Google Chrome".
_SEARCH_DIRS = (
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
)

#: Sub-paths tried under each search dir, per candidate exe name.
_KNOWN_PATHS: Dict[str, tuple] = {
    "chrome.exe": ("Google/Chrome/Application", "Chromium/Application"),
    "msedge.exe": ("Microsoft/Edge/Application",),
    "brave.exe": ("BraveSoftware/Brave-Browser/Application",),
    "firefox.exe": ("Mozilla Firefox",),
    "opera.exe": ("Opera",),
    "vivaldi.exe": ("Vivaldi/Application",),
    "pio.exe": ("Pio/Application",),
}

#: Vague words that mean "the browser I use", not one named browser.
_VAGUE = ("", "default", "any", "the", "it")

_CACHE: Optional[Dict[str, Any]] = None


def _load_aliases() -> Dict[str, Any]:
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("browser_aliases.json unreadable; falling back to defaults")
            _CACHE = {"default": ["msedge.exe", "chrome.exe"], "names": {}, "generic": []}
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


def _candidate_path(candidate: str) -> Optional[str]:
    """Resolve one candidate entry: a full path (with %VARS%) or an exe name."""
    raw = os.path.expandvars(str(candidate or "").strip())
    if not raw:
        return None
    probe = Path(raw)
    if probe.is_absolute():
        return str(probe) if _exists(probe) else None
    return _find_executable(raw)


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


def is_generic_browser_word(name: str) -> bool:
    """True when *name* means "my browser" rather than one named browser."""
    key = _normalize(name)
    if key in _VAGUE:
        return True
    return key in {_normalize(n) for n in _load_aliases().get("generic") or []}


def installed_browsers() -> List[str]:
    """Names of the browsers from the alias map that are actually installed."""
    data = _load_aliases()
    found: List[str] = []
    seen: set = set()
    for candidates in data.get("names", {}).values():
        for exe in candidates:
            name = Path(os.path.expandvars(str(exe))).name.lower()
            if name in seen:
                continue
            seen.add(name)
            if _candidate_path(exe):
                found.append(name)
    return sorted(found)


def known_browser_names() -> List[str]:
    """Every browser name the alias map recognises (installed or not)."""
    return sorted(_load_aliases().get("names", {}))


def default_browser_name() -> Optional[str]:
    """First installed entry of the ``default`` list, as an exe name."""
    for exe in _load_aliases().get("default") or []:
        if _candidate_path(exe):
            return Path(os.path.expandvars(str(exe))).name.lower()
    return None


def resolve_browser(name: str) -> Optional[str]:
    """Resolve a browser *name* to an installed executable path.

    A vague word resolves through the ``default`` list. Any other word resolves
    through its own entry only. Returns ``None`` when nothing matches or the
    matched browser is not installed — the caller reports the failure with
    ``installed_browsers()``; there is deliberately no silent fallback to
    another browser.
    """
    data = _load_aliases()
    key = "default" if is_generic_browser_word(name) else _normalize(name)
    if key == "default":
        candidates: List[str] = list(data.get("default") or [])
    else:
        candidates = list((data.get("names") or {}).get(key) or [])
    if not candidates:
        # Unknown names fall through to the caller, which fails closed. There is
        # no fuzzy substitution and no fallback to a browser the user did not name.
        return None
    for exe in candidates:
        path = _candidate_path(exe)
        if path:
            return path
    return None
