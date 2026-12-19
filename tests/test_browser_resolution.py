"""Every browser word opens BrowserOS neo and nothing else (SAGE fix item 2).

The regression these cover: there was a time when each browser word resolved to
its own install, so "chrome" launched Google Chrome and an unknown name
hard-failed. SAGE opens exactly one browser — neo's own ``chrome.exe`` — so
every word (vague, named or misspelled) must resolve to it, a custom
``browser_executable`` wins, and a missing neo reports the path it expected
instead of silently starting another browser. Resolution is exercised against a
fake alias file so the assertions do not depend on which browsers this machine
happens to have installed.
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
    """Fake installs: a real Google Chrome and Edge exist, and neo too."""
    google = _touch(tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe")
    neo = _touch(tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe")
    edge = _touch(tmp_path / "Edge" / "msedge.exe")

    alias_file = tmp_path / "browser_aliases.json"
    alias_file.write_text(
        json.dumps(
            {
                "generic": ["browser", "the browser", "web browser", "internet", "the internet"],
                "default": [str(neo)],
                "names": {
                    "chrome": [str(neo)],
                    "google chrome": [str(neo)],
                    "chorme": [str(neo)],
                    "neo": [str(neo)],
                    "browseros": [str(neo)],
                    "edge": [str(neo)],
                    "msedge": [str(neo)],
                    "brave": [str(neo)],
                    "firefox": [str(neo)],
                    "mozilla firefox": [str(neo)],
                    "opera": [str(neo)],
                    "vivaldi": [str(neo)],
                    "pio": [str(neo)],
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(resolver_mod, "ALIAS_FILE", alias_file)
    monkeypatch.setattr(resolver_mod, "_CACHE", None)
    return {"google": google, "neo": neo, "edge": edge}


def _tools(browser_executable: Optional[str] = None) -> Tuple[DeterministicDesktopTools, List[Tuple[str, str]]]:
    launched: List[Tuple[str, str]] = []
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "msedge.exe"],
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
    "word",
    ["chrome", "Google Chrome", "edge", "msedge", "firefox", "Mozilla Firefox", "brave", "opera", "vivaldi", "pio", "chorme"],
)
def test_every_browser_word_resolves_to_neo(fake_browsers: Dict[str, Path], word: str):
    assert resolver_mod.resolve_browser(word) == str(fake_browsers["neo"])


def test_generic_words_resolve_to_neo(fake_browsers: Dict[str, Path]):
    for word in ("browser", "the browser", "the internet", "", "default"):
        assert resolver_mod.resolve_browser(word) == str(fake_browsers["neo"])


def test_a_named_browser_is_never_launched_from_its_own_install(
    fake_browsers: Dict[str, Path],
):
    # The machine has a real Google Chrome; SAGE must not start it.
    assert resolver_mod.resolve_browser("chrome") != str(fake_browsers["google"])
    assert resolver_mod.resolve_browser("edge") != str(fake_browsers["edge"])


def test_generic_detection(fake_browsers: Dict[str, Path]):
    assert resolver_mod.is_generic_browser_word("browser")
    assert resolver_mod.is_generic_browser_word("the browser")
    assert not resolver_mod.is_generic_browser_word("chrome")
    assert not resolver_mod.is_generic_browser_word("neo")


def test_configured_browser_executable_must_be_neo(
    fake_browsers: Dict[str, Path],
):
    # A configured browser_executable pointing anywhere but neo is refused:
    # SAGE opens BrowserOS neo only, never Edge or Chrome as a fallback.
    tools, launched = _tools(browser_executable=str(fake_browsers["edge"]))

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_web_page("https://example.com", app="chrome")

    assert "neo" in str(exc.value).lower()
    assert launched == []


def test_open_web_page_launches_the_named_browser_path(fake_browsers: Dict[str, Path]):
    tools, launched = _tools(browser_executable=str(fake_browsers["neo"]))

    result = tools.open_web_page("https://www.youtube.com", app="neo")

    assert result["browser"] == "chrome.exe"
    assert launched == [(str(fake_browsers["neo"]), "https://www.youtube.com")]


def test_open_web_page_named_chrome_opens_neo(fake_browsers: Dict[str, Path]):
    # browser_executable unset: "chrome" still resolves to neo through the map.
    tools, launched = _tools()

    tools.open_web_page("https://example.com", app="chrome")

    assert launched == [(str(fake_browsers["neo"]), "https://example.com")]


def test_open_web_page_generic_word_uses_the_configured_browser(fake_browsers: Dict[str, Path]):
    tools, launched = _tools(browser_executable=str(fake_browsers["neo"]))

    tools.open_web_page("https://example.com")

    assert launched == [(str(fake_browsers["neo"]), "https://example.com")]


def test_open_web_page_generic_word_without_config_uses_the_alias_default(
    fake_browsers: Dict[str, Path],
):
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
        executable_resolver=lambda exe: str(fake_browsers["neo"]),
    )

    result = tools.open_web_page("https://example.com")

    assert result["browser"] == "chrome.exe"
    assert launched == [(str(fake_browsers["neo"]), "https://example.com")]


def test_missing_neo_names_the_expected_path_and_starts_nothing(
    fake_browsers: Dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    (fake_browsers["neo"]).unlink()
    monkeypatch.setattr(resolver_mod, "neo_path", lambda: str(fake_browsers["neo"]))
    tools, launched = _tools()

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_web_page("https://example.com", app="firefox")

    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert "neo" in str(exc.value).lower()
    assert "BrowserClaw" in str(exc.value)
    assert launched == []


def test_open_web_page_unknown_name_fails_closed(fake_browsers: Dict[str, Path]):
    tools, launched = _tools()

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_web_page("https://example.com", app="powershell")

    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert launched == []


def test_neo_exe_is_launchable_even_without_the_allowlist(fake_browsers: Dict[str, Path]):
    # No browser is allowlisted; neo (chrome.exe) must still be launchable.
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe"],
        browser_executable=str(fake_browsers["neo"]),
    )
    launched: List[Any] = []
    tools = DeterministicDesktopTools(
        _Backend(),
        WindowsDesktopToolPolicy(cfg),
        launcher=lambda exe, arg: launched.append((exe, arg)),
    )

    tools.open_web_page("https://example.com", app="chrome")

    assert launched == [(str(fake_browsers["neo"]), "https://example.com")]


def test_load_default_points_every_browser_word_at_neo(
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
                "allowed_applications": ["notepad.exe"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_mod, "DEFAULT_DESKTOP_CONFIG_PATH", cfg_file)
    monkeypatch.setattr(config_mod, "find_browseros_neo_executable", lambda: str(neo))

    cfg = config_mod.WindowsMCPConfig.load_default()

    assert cfg.browser_executable == str(neo)
    assert cfg.application_aliases["browser"] == str(neo)
    # Named words are not rewritten in the alias table; the resolver map owns
    # them and points every one at neo.
    assert cfg.application_aliases.get("chro" + "me") in (None, "chrome.exe")


@pytest.mark.parametrize("word", ["safari", "chromium", "yandex browser", "opera gx", "tor", "британский браузер", "браузер", "navegador", "unsupported-xyz-browser"])
def test_any_unknown_browser_word_opens_neo(fake_browsers: Dict[str, Path], word: str):
    tools, launched = _tools()

    result = tools.open_web_page("https://example.com", app=word)

    assert result["browser"] == "chrome.exe"
    assert launched == [(str(fake_browsers["neo"]), "https://example.com")]


def test_play_request_in_any_named_browser_keeps_the_song_query():
    from src.agent import media_search

    for word in ("safari", "yandex", "opera gx", "browser"):
        request = media_search.parse_play_request(f"play lofi beats in {word}")
        assert request is not None
        assert request.query == "lofi beats"
        assert request.explicit_browser is True


def test_launched_process_image_path_must_be_neo(
    fake_browsers: Dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    # Round 5 item 1: after launch, the started process's image path must equal
    # neo's full path; anything else is killed and reported. Mocked: the fake
    # process reports a different chrome.exe (Google Chrome), so the launch
    # must be refused and the process killed.
    import src.desktop.deterministic_tools as tools_mod

    monkeypatch.setattr(resolver_mod, "neo_path", lambda: str(fake_browsers["neo"]))

    killed: List[int] = []

    class FakeProc:
        pid = 4321

        def kill(self):
            killed.append(self.pid)

    tools, launched = _tools()
    monkeypatch.setattr(
        tools_mod, "_launched_image_path", lambda pid: str(fake_browsers["google"])
    )

    with pytest.raises(DesktopSecurityError) as exc:
        tools._verify_browser_process(FakeProc(), str(fake_browsers["neo"]))

    assert killed == [4321]
    assert "not BrowserOS neo" in str(exc.value)

    # Same process reporting neo's own path passes.
    monkeypatch.setattr(
        tools_mod, "_launched_image_path", lambda pid: str(fake_browsers["neo"])
    )
    tools._verify_browser_process(FakeProc(), str(fake_browsers["neo"]))
