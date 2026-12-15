"""A named browser opens that browser and nothing else (SAGE testing item 2).

The regression these cover: the alias map once pinned every browser word to one
executable, so "edge", "firefox" and "brave" all opened neo's ``chrome.exe``.
Resolution is exercised against a fake alias file so the assertions do not
depend on which browsers this machine happens to have installed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import src.desktop.browser_resolver as resolver_mod
from src.desktop.config import WindowsMCPConfig
from src.desktop.deterministic_tools import DeterministicDesktopTools
from src.desktop.errors import DesktopSecurityError
from src.desktop.policy import DESKTOP_EXTENSION_DENIED, WindowsDesktopToolPolicy


class _Backend:
    process = ""
    title = ""


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


@pytest.fixture()
def fake_browsers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    """Point the alias map at fake installs that all end in chrome.exe."""
    google = _touch(tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe")
    neo = _touch(tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe")
    edge = _touch(tmp_path / "Edge" / "msedge.exe")
    brave = _touch(tmp_path / "Brave" / "brave.exe")

    alias_file = tmp_path / "browser_aliases.json"
    alias_file.write_text(
        json.dumps(
            {
                "generic": ["browser", "the browser", "web browser", "internet", "the internet"],
                "default": [str(edge)],
                "names": {
                    "chrome": [str(google)],
                    "google chrome": [str(google)],
                    "neo": [str(neo)],
                    "browseros": [str(neo)],
                    "edge": [str(edge)],
                    "brave": [str(brave)],
                    "firefox": ["firefox.exe"],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(resolver_mod, "ALIAS_FILE", alias_file)
    monkeypatch.setattr(resolver_mod, "_CACHE", None)
    return {"google": google, "neo": neo, "edge": edge, "brave": brave}


def _tools(browser_executable: Optional[str] = None) -> Tuple[DeterministicDesktopTools, List[Tuple[str, str]]]:
    launched: List[Tuple[str, str]] = []
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "msedge.exe", "chrome.exe", "brave.exe", "firefox.exe"],
        browser_executable=browser_executable,
    )
    tools = DeterministicDesktopTools(
        _Backend(),
        WindowsDesktopToolPolicy(cfg),
        launcher=lambda exe, arg: launched.append((exe, arg)),
        executable_resolver=lambda exe: None,
    )
    return tools, launched


@pytest.mark.parametrize(
    "word,key,exe",
    [
        ("chrome", "google", "chrome.exe"),
        ("Google Chrome", "google", "chrome.exe"),
        ("neo", "neo", "chrome.exe"),
        ("browseros", "neo", "chrome.exe"),
        ("brave", "brave", "brave.exe"),
        ("edge", "edge", "msedge.exe"),
    ],
)
def test_named_browser_resolves_to_its_own_install(
    fake_browsers: Dict[str, Path], word: str, key: str, exe: str
):
    resolved = resolver_mod.resolve_browser(word)

    assert resolved == str(fake_browsers[key])
    assert Path(resolved).name == exe


def test_neo_and_google_chrome_are_not_the_same_file(fake_browsers: Dict[str, Path]):
    assert resolver_mod.resolve_browser("neo") != resolver_mod.resolve_browser("chrome")
    assert resolver_mod.resolve_browser("neo") == str(fake_browsers["neo"])
    assert resolver_mod.resolve_browser("chrome") == str(fake_browsers["google"])


def test_named_browser_that_is_not_installed_resolves_to_nothing(fake_browsers: Dict[str, Path]):
    assert resolver_mod.resolve_browser("firefox") is None
    assert resolver_mod.resolve_browser("opera") is None


def test_generic_word_follows_the_default_list(fake_browsers: Dict[str, Path]):
    for word in ("browser", "the internet", "", "default"):
        assert resolver_mod.resolve_browser(word) == str(fake_browsers["edge"])


def test_generic_detection(fake_browsers: Dict[str, Path]):
    assert resolver_mod.is_generic_browser_word("browser")
    assert resolver_mod.is_generic_browser_word("the browser")
    assert not resolver_mod.is_generic_browser_word("chrome")
    assert not resolver_mod.is_generic_browser_word("neo")


def test_installed_browsers_lists_only_what_exists(fake_browsers: Dict[str, Path]):
    installed = resolver_mod.installed_browsers()

    assert "firefox.exe" not in installed
    assert "brave.exe" in installed


def test_open_web_page_launches_the_named_browser_path(fake_browsers: Dict[str, Path]):
    tools, launched = _tools(browser_executable=str(fake_browsers["neo"]))

    result = tools.open_web_page("https://www.youtube.com", app="neo")

    assert result["browser"] == "chrome.exe"
    assert launched == [(str(fake_browsers["neo"]), "https://www.youtube.com")]


def test_open_web_page_named_chrome_does_not_use_the_configured_browser(fake_browsers: Dict[str, Path]):
    # browser_executable is neo, but a request for Chrome must open Chrome.
    tools, launched = _tools(browser_executable=str(fake_browsers["neo"]))

    tools.open_web_page("https://example.com", app="chrome")

    assert launched == [(str(fake_browsers["google"]), "https://example.com")]


def test_open_web_page_generic_word_uses_the_configured_browser(fake_browsers: Dict[str, Path]):
    tools, launched = _tools(browser_executable=str(fake_browsers["neo"]))

    tools.open_web_page("https://example.com")

    assert launched == [(str(fake_browsers["neo"]), "https://example.com")]


def test_open_web_page_generic_word_without_config_uses_the_default(fake_browsers: Dict[str, Path]):
    launched: List[Tuple[str, str]] = []
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "msedge.exe"],
    )
    tools = DeterministicDesktopTools(
        _Backend(),
        WindowsDesktopToolPolicy(cfg),
        launcher=lambda exe, arg: launched.append((exe, arg)),
        executable_resolver=lambda exe: str(fake_browsers["edge"]),
    )

    result = tools.open_web_page("https://example.com")

    assert result["browser"] == "msedge.exe"
    assert launched == [(str(fake_browsers["edge"]), "https://example.com")]


def test_open_web_page_missing_browser_names_what_is_installed(fake_browsers: Dict[str, Path]):
    tools, launched = _tools()

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_web_page("https://example.com", app="firefox")

    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert "firefox" in str(exc.value).lower()
    assert "brave.exe" in str(exc.value)
    assert launched == []


def test_open_web_page_unknown_name_fails_closed(fake_browsers: Dict[str, Path]):
    tools, launched = _tools()

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_web_page("https://example.com", app="powershell")

    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert launched == []


def test_browser_not_on_the_allowlist_is_still_refused(fake_browsers: Dict[str, Path]):
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe"],
    )
    launched: List[Any] = []
    tools = DeterministicDesktopTools(
        _Backend(),
        WindowsDesktopToolPolicy(cfg),
        launcher=lambda exe, arg: launched.append((exe, arg)),
    )

    with pytest.raises(DesktopSecurityError):
        tools.open_web_page("https://example.com", app="chrome")

    assert launched == []


def test_load_default_points_generic_words_at_neo_not_named_browsers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from src.desktop import config as config_mod

    neo = _touch(tmp_path / "BrowserClaw" / "Application" / "chrome.exe")
    cfg_file = tmp_path / "desktop_config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "enabled": True,
                "executable_path": r"C:\Windows\notepad.exe",
                "allowed_applications": ["notepad.exe", "chrome.exe"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_mod, "DEFAULT_DESKTOP_CONFIG_PATH", cfg_file)
    monkeypatch.setattr(config_mod, "find_browseros_neo_executable", lambda: str(neo))

    cfg = config_mod.WindowsMCPConfig.load_default()

    assert cfg.browser_executable == str(neo)
    assert cfg.application_aliases["browser"] == str(neo)
    # A named browser keeps its own meaning; it is never rewritten to neo.
    assert cfg.application_aliases.get("chro" + "me") in (None, "chrome.exe")
    assert cfg.application_aliases.get("neo") is None
