"""Resolve a browser name the user or the model names to an installed exe.

SAGE opens exactly one browser: BrowserOS neo. Resolution is data-driven from
``data/browser_aliases.json``, where every browser word — vague ("browser"),
named ("Chrome", "Edge", "Firefox", "Brave") or a misspelling — points at
neo's own ``chrome.exe`` under ``%LOCALAPPDATA%\\BrowserClaw``:

1. vague words mean "the browser SAGE opens" and are resolved from the
   ``default`` list;
2. any other word is matched to its own entry; every entry is neo, so a named
   browser is never a silent substitute for another browser — it *is* neo;
3. a candidate may be an exe name (PATH, App Paths, vendor install dirs) or a
   full path with environment variables;
4. no silent fallback: when neo is not installed every browser word returns
   ``None`` and the caller reports the path it expected, so the user can point
   ``browser_executable`` at it. No other browser is ever started.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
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


#: Where BrowserOS neo installs its own Chromium; the only browser SAGE opens.
_NEO_ALIAS = r"%LOCALAPPDATA%\BrowserClaw\Application\chrome.exe"


def neo_path() -> str:
    """Full path where BrowserOS neo is expected, whether or not it is installed.

    The alias file is the source of truth (tests and deployments can point it
    somewhere else); the hardcoded BrowserClaw path is the fallback.
    """
    try:
        aliases = _load_aliases()
        for key in ("neo", "default"):
            for candidate in aliases.get(key, []) or []:
                raw = os.path.expandvars(str(candidate or "").strip())
                if raw and "chrome.exe" in raw.lower():
                    return raw
    except Exception:
        pass
    return os.path.expandvars(_NEO_ALIAS)


def _load_aliases() -> Dict[str, Any]:
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("browser_aliases.json unreadable; falling back to neo only")
            _CACHE = {"default": [_NEO_ALIAS], "names": {}, "generic": []}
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
    allowed = neo_path()
    for exe in candidates:
        path = _candidate_path(exe)
        if path and _same_path(path, allowed):
            return path
    return None


#: Executable basenames of browsers. SAGE never resolves one of these by name
#: search (Chrome and neo share chrome.exe); all of them mean BrowserOS neo.
BROWSER_EXE_NAMES = frozenset({
    "chrome.exe", "chromium.exe", "msedge.exe", "firefox.exe", "brave.exe",
    "opera.exe", "vivaldi.exe", "pio.exe", "iexplore.exe", "safari.exe",
    "waterfox.exe", "librewolf.exe", "floorp.exe", "palemoon.exe",
    "yandex.exe", "yandexbrowser.exe", "arc.exe", "thorium.exe", "tor.exe",
})


def browser_exe_names() -> frozenset[str]:
    """Every exe basename that means a browser: the static list plus alias-table names."""
    names = {n.lower() for n in BROWSER_EXE_NAMES}
    # "explorer" in the alias table means the legacy browser word; on Windows
    # explorer.exe is the File Explorer application and stays an allowed app.
    app_exceptions = {"explorer.exe"}
    try:
        table = _load_aliases().get("names") or {}
        for key in table:
            clean = str(key or "").strip().lower()
            if clean:
                exe = clean if clean.endswith(".exe") else f"{clean}.exe"
                if exe not in app_exceptions:
                    names.add(exe)
    except Exception:
        pass
    return frozenset(names - app_exceptions)


class BrowserUnavailableError(RuntimeError):
    """BrowserOS neo is not installed; SAGE starts no other browser."""


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def neo_executable() -> Optional[str]:
    """Full path of the installed BrowserOS neo, or None when it is missing."""
    target = neo_path()
    return target if _exists(Path(target)) else None


def is_browser_name(name: str) -> bool:
    """True when *name* is any browser word, translation, misspelling or exe."""
    raw = str(name or "").strip().lower()
    if not raw:
        return False
    base = Path(raw).name.lower()
    if base in BROWSER_EXE_NAMES:
        return True
    if base.endswith(".exe"):
        # A path is only a browser by exe name list; a bare name such as
        # "opera.exe" or "browser.exe" still means a browser word.
        if os.path.isabs(raw) or "/" in raw or "\\" in raw:
            return False
        stem = base[:-4]
        return (
            stem in _VAGUE
            or is_generic_browser_word(stem)
            or stem in (_load_aliases().get("names") or {})
        )
    key = _normalize(raw)
    return key in _VAGUE or is_generic_browser_word(raw) or key in (_load_aliases().get("names") or {})


def browser_launch_target(name: str) -> Optional[str]:
    """Full path SAGE may launch for *name*, or None when neo is missing.

    A browser path is accepted only when it is neo's own full path; every other
    browser name resolves through the alias map (which points at neo) and is
    checked against neo's full path. Unknown names return None.
    """
    raw = str(name or "").strip()
    neo = neo_executable()
    if not raw or not neo:
        return None
    if os.path.isabs(raw) or "/" in raw or "\\" in raw:
        return neo if _same_path(raw, neo) else None
    if not is_browser_name(raw):
        return None
    return resolve_browser(raw)


def launch_in_neo(target: str = "") -> str:
    """Start BrowserOS neo by its full path, optionally opening *target*."""
    neo = neo_executable()
    if not neo:
        raise BrowserUnavailableError(
            f"BrowserOS neo was not found at {neo_path()}. SAGE opens no other browser."
        )
    args = [neo] + ([target] if target else [])
    subprocess.Popen(args, shell=False)
    return neo
