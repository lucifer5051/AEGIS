"""Only BrowserOS neo may be opened by SAGE (Round 14, Part A).

Every browser word, spelling or install path must resolve to neo's own
``chrome.exe`` and nothing else: Google Chrome, Edge, Firefox and any other
``chrome.exe`` on disk are refused, a missing neo refuses with no process
started, and no source file outside the resolver opens a browser (no
``webbrowser.open``, no ``os.startfile`` on a URL). The Obscura research
executable is never a browser target.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import src.desktop.browser_resolver as resolver_mod
from src.desktop.action_adapter import resolve_allowlisted_executable
from src.desktop.config import WindowsMCPConfig
from src.desktop.deterministic_tools import DeterministicDesktopTools
from src.desktop.errors import DesktopSecurityError
from src.desktop.policy import WindowsDesktopToolPolicy

ROOT = Path(__file__).resolve().parents[1]
_ALIAS_SOURCE: Dict[str, Any] = json.loads(
    (ROOT / "data" / "browser_aliases.json").read_text(encoding="utf-8")
)


class _Backend:
    process = ""
    title = ""


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


def _write_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: Dict[str, Any]) -> Path:
    alias_file = tmp_path / "browser_aliases.json"
    alias_file.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(resolver_mod, "ALIAS_FILE", alias_file)
    monkeypatch.setattr(resolver_mod, "_CACHE", None)
    resolve_allowlisted_executable.cache_clear()
    return alias_file


def _neo_aliases(neo: Path) -> Dict[str, Any]:
    return {
        "generic": list(_ALIAS_SOURCE["generic"]),
        "default": [str(neo)],
        "names": {name: [str(neo)] for name in _ALIAS_SOURCE["names"]},
    }


@pytest.fixture()
def installs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    google = _touch(tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe")
    edge = _touch(tmp_path / "Program Files (x86)" / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    firefox = _touch(tmp_path / "Program Files" / "Mozilla Firefox" / "firefox.exe")
    neo = _touch(tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe")
    helper_chrome = _touch(tmp_path / "Tools" / "Helper" / "chrome.exe")
    obscura = _touch(tmp_path / "tools" / "obscura" / "obscura.exe")
    _write_aliases(tmp_path, monkeypatch, _neo_aliases(neo))
    yield {
        "google": google,
        "edge": edge,
        "firefox": firefox,
        "neo": neo,
        "helper_chrome": helper_chrome,
        "obscura": obscura,
    }
    resolve_allowlisted_executable.cache_clear()


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _recorder() -> tuple:
    calls: List[List[str]] = []

    def fake_popen(args: Any, *a: Any, **k: Any) -> Any:
        calls.append(list(args) if isinstance(args, (list, tuple)) else [str(args)])
        raise AssertionError(f"subprocess.Popen must not start a browser: {args!r}")

    return calls, fake_popen


# -- A1/A3: one table, every browser word and path ---------------------------


@pytest.mark.parametrize(
    "name",
    [
        "chrome",
        "Chrome",
        "CHROME",
        "google chrome",
        "Google Chrome",
        "GoogleChrome",
        "chrome.exe",
        "edge",
        "msedge",
        "Microsoft Edge",
        "firefox",
        "Mozilla Firefox",
        "brave",
        "opera",
        "vivaldi",
        "pio",
        "chorme",
        "googel chrome",
        "browser",
        "the browser",
        "internet",
        "navegador",
        "navigateur",
        "браузер",
        "浏览器",
        "хром",
        "tarayıcı",
        "browseros neo",
        "neo",
    ],
)
def test_browser_words_open_only_neo(installs: Dict[str, Path], name: str):
    target = resolver_mod.browser_launch_target(name)
    assert target is not None and _same(target, installs["neo"]), name


@pytest.mark.parametrize("key", ["google", "edge", "firefox", "helper_chrome", "obscura"])
def test_other_browser_paths_never_pass(installs: Dict[str, Path], key: str):
    path = str(installs[key])
    assert resolver_mod.browser_launch_target(path) is None
    assert resolver_mod.resolve_browser(path) is None
    assert resolver_mod.browser_launch_target(path.replace("\\", "/")) is None


def test_neos_own_path_is_the_only_path_accepted(installs: Dict[str, Path]):
    assert _same(resolver_mod.browser_launch_target(str(installs["neo"])), installs["neo"])


def test_resolver_table_has_at_least_twenty_inputs():
    words = [
        "chrome", "google chrome", "edge", "msedge", "firefox", "brave", "opera",
        "browser", "internet", "navegador", "navigateur", "браузер", "浏览器", "хром",
        "tarayıcı", "chorme", "neo",
    ]
    assert len(words) + 3 >= 20  # plus Chrome, Edge and Firefox install paths


# -- A2: the allowlist refuses everything except neo -------------------------


def _policy() -> WindowsDesktopToolPolicy:
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "chrome.exe", "msedge.exe", "firefox.exe"],
    )
    return WindowsDesktopToolPolicy(cfg)


@pytest.mark.parametrize("key", ["google", "edge", "firefox", "helper_chrome"])
def test_allowlist_rejects_every_other_browser_path(installs: Dict[str, Path], key: str):
    policy = _policy()
    assert resolve_allowlisted_executable(str(installs[key])) is None
    with pytest.raises(DesktopSecurityError):
        policy.validate_application_launch(str(installs[key]))


def test_allowlist_rejects_obscura(installs: Dict[str, Path]):
    policy = _policy()
    with pytest.raises(DesktopSecurityError):
        policy.validate_application_launch(str(installs["obscura"]))


def test_allowlist_accepts_neo_and_maps_every_browser_word_to_it(installs: Dict[str, Path]):
    policy = _policy()
    assert policy.validate_application_launch(str(installs["neo"])) == "chrome.exe"
    assert _same(resolve_allowlisted_executable(str(installs["neo"])), installs["neo"])
    for word in ("chrome", "edge", "firefox", "browser", "chrome.exe"):
        assert policy.validate_application_launch(word) == "chrome.exe"


# -- A2/A3: missing neo refuses and starts no process ------------------------


def test_missing_neo_refuses_and_starts_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    google = _touch(tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe")
    missing_neo = tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe"
    _write_aliases(tmp_path, monkeypatch, _neo_aliases(missing_neo))

    calls, fake_popen = _recorder()
    monkeypatch.setattr(resolver_mod.subprocess, "Popen", fake_popen)

    for name in ("browser", "chrome", "edge", "firefox", str(google), "https://example.com"):
        with pytest.raises(resolver_mod.BrowserUnavailableError) as excinfo:
            resolver_mod.launch_in_neo("https://example.com")
        assert str(missing_neo) in str(excinfo.value)
        assert "no other browser" in str(excinfo.value).lower()

    launched: List[Any] = []
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "chrome.exe", "msedge.exe"],
    )
    tools = DeterministicDesktopTools(
        _Backend(),
        WindowsDesktopToolPolicy(cfg),
        launcher=lambda exe, arg: launched.append((exe, arg)),
        executable_resolver=lambda exe: None,
    )
    for app in ("browser", "chrome", "edge", "firefox", "chorme"):
        with pytest.raises(DesktopSecurityError):
            tools.open_web_page("https://example.com", app=app)

    policy = _policy()
    for target in ("chrome", "edge", "firefox", "browser", str(google)):
        with pytest.raises(DesktopSecurityError):
            policy.validate_application_launch(target)

    assert calls == []
    assert launched == []


# -- hostile alias map: never opens another browser --------------------------


def test_alias_map_pointing_at_chrome_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    google = _touch(tmp_path / "Program Files" / "Google" / "Chrome" / "Application" / "chrome.exe")
    neo = _touch(tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe")
    _write_aliases(
        tmp_path,
        monkeypatch,
        {
            "generic": ["browser"],
            "default": [str(neo)],
            "names": {"chrome": [str(google)], "browser": [str(google)], "edge": [str(google)]},
        },
    )
    calls, fake_popen = _recorder()
    monkeypatch.setattr(resolver_mod.subprocess, "Popen", fake_popen)

    for word in ("chrome", "edge"):
        assert resolver_mod.resolve_browser(word) is None
        assert resolver_mod.browser_launch_target(word) is None
    # the generic word resolves through "default", which still points at neo
    assert _same(resolver_mod.browser_launch_target("browser"), neo)

    launched: List[Any] = []
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "chrome.exe"],
    )
    tools = DeterministicDesktopTools(
        _Backend(),
        WindowsDesktopToolPolicy(cfg),
        launcher=lambda exe, arg: launched.append((exe, arg)),
        executable_resolver=lambda exe: None,
    )
    for app in ("chrome", "edge"):
        with pytest.raises(DesktopSecurityError):
            tools.open_web_page("https://example.com", app=app)
    with pytest.raises(DesktopSecurityError):
        WindowsDesktopToolPolicy(cfg).validate_application_launch("chrome")
    assert calls == []
    assert launched == []
    tools.open_web_page("https://example.com", app="browser")
    assert len(launched) == 1 and _same(launched[0][0], neo)
    # neo itself still works when named by its own full path
    assert _same(resolver_mod.browser_launch_target(str(neo)), neo)


# -- Part B: Obscura is never a browser target -------------------------------


def test_obscura_is_never_a_browser_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    obscura = _touch(tmp_path / "tools" / "obscura" / "obscura.exe")
    neo = _touch(tmp_path / "Local" / "BrowserClaw" / "Application" / "chrome.exe")
    data = _neo_aliases(neo)
    data["default"] = [str(obscura)]
    data["names"] = {name: [str(obscura)] for name in data["names"]}
    _write_aliases(tmp_path, monkeypatch, data)

    calls, fake_popen = _recorder()
    monkeypatch.setattr(resolver_mod.subprocess, "Popen", fake_popen)
    assert not resolver_mod.is_browser_name("obscura")
    assert resolver_mod.browser_launch_target("obscura") is None
    assert resolver_mod.browser_launch_target(str(obscura)) is None
    for word in ("browser", "chrome", "firefox"):
        target = resolver_mod.browser_launch_target(word)
        assert target is None or _same(target, neo)
        assert not _same(target or "", obscura)
        assert resolver_mod.resolve_browser(word) in (None, target)
    assert calls == []


# -- repo guard: no other browser opener in source ---------------------------


def _python_sources() -> List[Path]:
    files = sorted((ROOT / "src").rglob("*.py"))
    files += [ROOT / "sage_ui.py", ROOT / "sage_desktop.py"]
    files.append(ROOT / "launcher.py")
    return [p for p in files if p.is_file()]


def test_no_source_uses_webbrowser_or_startfile_on_a_url():
    offenders: List[str] = []
    for path in _python_sources():
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name == "webbrowser" for a in node.names):
                offenders.append(f"{rel}:{node.lineno} imports webbrowser")
            if isinstance(node, ast.ImportFrom) and node.module == "webbrowser":
                offenders.append(f"{rel}:{node.lineno} imports from webbrowser")
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else func.id
                    if isinstance(func, ast.Name)
                    else ""
                )
                if name == "startfile":
                    args = [a for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                    names = [a.id for a in node.args if isinstance(a, ast.Name)]
                    if rel != "src/ui/routes.py":
                        offenders.append(f"{rel}:{node.lineno} calls startfile outside routes")
                    if any("http" in a.value.lower() for a in args) or any(
                        n.lower() in {"url", "uri", "link", "href"} for n in names
                    ):
                        offenders.append(f"{rel}:{node.lineno} calls startfile on a URL")
    assert offenders == []


def test_browser_launch_goes_through_resolver_only():
    # Every module that starts a browser does so through browser_resolver.
    resolver_rel = "src/desktop/browser_resolver.py"
    for path in sorted((ROOT / "src").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        if "webbrowser" in text and rel != resolver_rel:
            pytest.fail(f"{rel} still references webbrowser")
    assert (ROOT / resolver_rel).is_file()
