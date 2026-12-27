"""Tests for Prompt 25 Part A2: deterministic save/open desktop tools and path guards.

Fake desktop backend, fake launcher -- no real windows are driven.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from src.desktop.config import WindowsMCPConfig
from src.desktop.deterministic_tools import (
    DeterministicDesktopTools,
    describe_open_preview,
    describe_save_preview,
    register_deterministic_desktop_tools,
)
from src.desktop.errors import DesktopSecurityError
from src.desktop.policy import (
    DESKTOP_EDITOR_DENIED,
    DESKTOP_EXTENSION_DENIED,
    DESKTOP_FOREGROUND_DENIED,
    DESKTOP_OVERWRITE_DENIED,
    DESKTOP_PATH_DENIED,
    DESKTOP_SOURCE_MISSING,
    WindowsDesktopToolPolicy,
)
from src.tools.broker import ToolBroker
from src.trust import build_trust_authority

_CANONICAL = {"windows.shortcut": "Shortcut", "windows.type": "Type"}


class _FakeNotepad:
    """Stateful fake desktop: Save As dialog appears, typing the path saves it."""

    def __init__(self, *, process: str = "notepad.exe", title: str = "Untitled - Notepad") -> None:
        self.process = process
        self.title = title
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.typed: List[str] = []
        self._pending_path: Optional[str] = None
        self.authorized_tools = {
            "Snapshot": {"name": "Snapshot", "description": "Snapshot"},
            "Type": {"name": "Type", "description": "Type"},
            "Shortcut": {"name": "Shortcut", "description": "Shortcut"},
            "Click": {"name": "Click", "description": "Click"},
        }

    def call_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "Snapshot":
            return {"foreground_process": self.process, "window_title": self.title}
        canonical = _CANONICAL.get(tool_name, tool_name)
        self.calls.append((canonical, dict(args)))
        if canonical == "Type":
            text = str(args.get("text", ""))
            self.typed.append(text)
            self._pending_path = text
        elif canonical == "Shortcut":
            keys = str(args.get("keys", "")).strip().lower()
            if "ctrl+shift+s" in keys:
                self.title = "Save As"
            elif keys == "enter" and self.title.lower().startswith("save as"):
                if self._pending_path:
                    target = Path(self._pending_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("sage saved this note\n", encoding="utf-8")
                self.title = "Untitled - Notepad"
        return {"ok": True, "tool": tool_name}


def _make_tools(
    tmp_path: Path,
    backend: Any,
    *,
    allowed_apps: Optional[List[str]] = None,
    launcher=None,
    resolver=None,
    observer=None,
    browser_executable: Optional[str] = None,
) -> Tuple[DeterministicDesktopTools, WindowsDesktopToolPolicy]:
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=allowed_apps or ["notepad.exe", "msedge.exe"],
        browser_executable=browser_executable,
        workspace_roots=[str(tmp_path)],
    )
    policy = WindowsDesktopToolPolicy(cfg)

    # Virtual clock so wait loops finish instantly without sleeping.
    now = [0.0]

    def _clock() -> float:
        return now[0]

    def _sleep(seconds: float) -> None:
        now[0] += max(seconds, 0.0) + 0.1

    tools = DeterministicDesktopTools(
        backend,
        policy,
        foreground_observer=observer or (lambda: (backend.process, backend.title)),
        launcher=launcher,
        executable_resolver=resolver,
        clock=_clock,
        sleep=_sleep,
    )
    return tools, policy


def test_save_macro_success_writes_file(tmp_path: Path):
    backend = _FakeNotepad()
    tools, _ = _make_tools(
        tmp_path,
        backend,
        browser_executable=r"C:\fake\BrowserClaw\Application\chrome.exe",
    )
    target = tmp_path / "note2.txt"

    result = tools.save_document_as(str(target))

    assert result["saved"] is True
    assert result["path"] == str(target)
    assert result["bytes"] > 0
    assert target.read_text(encoding="utf-8").strip() == "sage saved this note"
    # Fixed macro order: Ctrl+Shift+S -> type absolute path -> Enter.
    assert [c[0] for c in backend.calls] == ["Shortcut", "Type", "Shortcut"]
    assert "ctrl+shift+s" in str(backend.calls[0][1]["keys"]).lower()
    assert backend.typed == [str(target)]
    assert backend.calls[-1][1]["keys"] == "enter"


def test_save_macro_wrong_foreground_denied(tmp_path: Path):
    # Allowlisted but not an editor: refused with the dedicated editor code.
    editor_backend = _FakeNotepad(process="msedge.exe", title="New tab")
    tools, _ = _make_tools(tmp_path, editor_backend)
    with pytest.raises(DesktopSecurityError) as exc:
        tools.save_document_as(str(tmp_path / "a.txt"))
    assert exc.value.reason_code == DESKTOP_EDITOR_DENIED
    assert editor_backend.calls == []  # refused before typing anything

    # Not allowlisted at all: hard foreground denial.
    hostile = _FakeNotepad(process="cmd.exe", title="Administrator: C:\\Windows\\system32\\cmd.exe")
    tools2, _ = _make_tools(tmp_path, hostile)
    with pytest.raises(DesktopSecurityError) as exc:
        tools2.save_document_as(str(tmp_path / "a.txt"))
    assert exc.value.reason_code == DESKTOP_FOREGROUND_DENIED
    assert hostile.calls == []


def test_workspace_path_and_extension_denied(tmp_path: Path):
    backend = _FakeNotepad()
    tools, _ = _make_tools(tmp_path, backend)

    outside = tmp_path.parent / "escape.txt"
    for bad in (
        "note2.txt",                       # relative
        str(outside),                      # outside workspace root
        str(tmp_path / ".." / "up.txt"),   # traversal
        str(tmp_path / "bad|name.txt"),    # unsafe characters
    ):
        with pytest.raises(DesktopSecurityError) as exc:
            tools.save_document_as(bad)
        assert exc.value.reason_code == DESKTOP_PATH_DENIED

    # Extension outside the allowlist is refused with the extension code.
    with pytest.raises(DesktopSecurityError) as exc:
        tools.save_document_as(str(tmp_path / "evil.exe"))
    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert backend.calls == []


def test_overwrite_requires_explicit_approval(tmp_path: Path):
    backend = _FakeNotepad()
    tools, _ = _make_tools(tmp_path, backend)
    target = tmp_path / "existing.txt"
    target.write_text("old", encoding="utf-8")

    with pytest.raises(DesktopSecurityError) as exc:
        tools.save_document_as(str(target))
    assert exc.value.reason_code == DESKTOP_OVERWRITE_DENIED
    assert backend.calls == []
    # Nothing was typed, so the original content is intact.
    assert target.read_text(encoding="utf-8") == "old"


def test_open_local_file_refuses_missing_and_unknown_app(tmp_path: Path):
    backend = _FakeNotepad()
    launched: List[Tuple[str, str]] = []
    tools, _ = _make_tools(
        tmp_path, backend, launcher=lambda exe, p: launched.append((exe, p)),
        resolver=lambda exe: r"C:\fake\msedge.exe",
    )

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_local_file(str(tmp_path / "page.html"))
    assert exc.value.reason_code == DESKTOP_SOURCE_MISSING

    page = tmp_path / "page.html"
    page.write_text("<html></html>", encoding="utf-8")
    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_local_file(str(page), app="powershell")
    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert launched == []


def test_open_local_file_defaults_to_the_configured_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.desktop.browser_resolver as resolver_mod

    backend = _FakeNotepad()
    launched: List[Tuple[str, str]] = []
    neo = tmp_path / "BrowserClaw" / "Application" / "chrome.exe"
    neo.parent.mkdir(parents=True, exist_ok=True)
    neo.write_bytes(b"MZ")
    monkeypatch.setattr(resolver_mod, "neo_path", lambda: str(neo))

    def _launcher(exe: str, path: str) -> None:
        launched.append((exe, path))
        backend.process = "chrome.exe"
        backend.title = "page.html - BrowserOS"

    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=_launcher,
        resolver=lambda exe: "C:\\fake\\" + exe,
        browser_executable=str(neo),
    )
    page = tmp_path / "page.html"
    page.write_text("<html><title>ok</title></html>", encoding="utf-8")

    result = tools.open_local_file(str(page))
    assert launched == [(str(neo), str(page))]
    assert result["process"] == "chrome.exe"


def test_tools_register_with_broker_and_previews_are_explicit(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    ta = build_trust_authority(conn)
    broker = ToolBroker(ta)
    backend = _FakeNotepad()
    tools, _ = _make_tools(
        tmp_path,
        backend,
        browser_executable=r"C:\fake\BrowserClaw\Application\chrome.exe",
    )

    registered = register_deterministic_desktop_tools(broker, tools)
    names = {d.name for d in registered}
    assert names == {
        "windows.save_document_as",
        "windows.open_local_file",
        "windows.new_document",
    }
    assert broker.get_definition("windows.save_document_as").risk.value.lower() == "medium"
    assert broker.get_definition("windows.open_local_file").risk.value.lower() == "high"

    assert "note2.txt" in describe_save_preview({"path": str(tmp_path / "note2.txt")})
    assert "overwrites existing file" in describe_save_preview(
        {"path": str(tmp_path / "note2.txt"), "overwrite": True}
    )
    assert "chrome.exe" in describe_open_preview({"path": str(tmp_path / "page.html")})
    conn.close()


# ---------------------------------------------------------------------------
# Opening a web page: real browser executable, http(s) only, no page actions.
# ---------------------------------------------------------------------------

def test_open_web_page_launches_browser_with_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.desktop.browser_resolver as resolver_mod

    calls: List[Tuple[str, str]] = []
    backend = _FakeNotepad()
    neo = tmp_path / "BrowserClaw" / "Application" / "chrome.exe"
    neo.parent.mkdir(parents=True, exist_ok=True)
    neo.write_bytes(b"MZ")
    monkeypatch.setattr(resolver_mod, "neo_path", lambda: str(neo))
    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=lambda exe, arg: calls.append((exe, arg)),
        resolver=lambda exe: r"C:\Program Files\Edge\msedge.exe",
        browser_executable=str(neo),
    )

    result = tools.open_web_page("https://www.youtube.com")

    # BrowserOS neo only: the started exe is neo's full path, never Edge/Chrome.
    assert result == {"url": "https://www.youtube.com", "browser": "chrome.exe", "launched": True}
    assert calls == [(str(neo), "https://www.youtube.com")]


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "file:///C:/Windows/System32/calc.exe",
        "https://user:secret@example.com/",
        "ftp://example.com/file",
        "https://example.com/\r\ncalc.exe",
    ],
)
def test_open_web_page_rejects_anything_but_plain_https(tmp_path: Path, url: str):
    backend = _FakeNotepad()
    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=lambda exe, arg: None,
        resolver=lambda exe: r"C:\Program Files\Edge\msedge.exe",
    )

    with pytest.raises(DesktopSecurityError):
        tools.open_web_page(url)


def test_open_local_file_routes_urls_to_the_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.desktop.browser_resolver as resolver_mod

    calls: List[Tuple[str, str]] = []
    backend = _FakeNotepad()
    neo = tmp_path / "BrowserClaw" / "Application" / "chrome.exe"
    neo.parent.mkdir(parents=True, exist_ok=True)
    neo.write_bytes(b"MZ")
    monkeypatch.setattr(resolver_mod, "neo_path", lambda: str(neo))
    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=lambda exe, arg: calls.append((exe, arg)),
        resolver=lambda exe: r"C:\Program Files\Edge\msedge.exe",
        browser_executable=str(neo),
    )

    tools.open_local_file("https://www.youtube.com", app="browser")

    assert calls == [(str(neo), "https://www.youtube.com")]


def test_browser_names_resolve_to_the_one_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.desktop.browser_resolver as resolver_mod

    neo = tmp_path / "BrowserClaw" / "Application" / "chrome.exe"
    neo.parent.mkdir(parents=True, exist_ok=True)
    neo.write_bytes(b"MZ")
    monkeypatch.setattr(resolver_mod, "neo_path", lambda: str(neo))
    browser_words = {"browser", "broswser", "chrome", "neo", "browseros", "firefox"}
    monkeypatch.setattr(
        resolver_mod,
        "resolve_browser",
        lambda name: str(neo) if str(name).strip().lower() in browser_words else None,
    )

    _, policy = _make_tools(
        tmp_path,
        _FakeNotepad(),
        allowed_apps=["notepad.exe", "msedge.exe"],
        browser_executable=str(neo),
    )

    # Every browser word — vague or named — means the one browser SAGE opens,
    # allowed by FULL PATH: chrome.exe is not in allowed_applications.
    assert policy.validate_application_launch("browser") == "chrome.exe"
    assert policy.validate_application_launch("broswser") == "chrome.exe"
    assert policy.validate_application_launch("Chrome") == "chrome.exe"
    assert policy.validate_application_launch("neo") == "chrome.exe"
    assert policy.validate_application_launch("browseros") == "chrome.exe"
    assert policy.validate_application_launch("Firefox") == "chrome.exe"
    assert policy.validate_application_launch(str(neo)) == "chrome.exe"
    # Another browser's full path is refused even when it is also chrome.exe.
    with pytest.raises(DesktopSecurityError, match="BrowserOS neo"):
        policy.validate_application_launch(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    # An unknown name fails closed and names the one browser.
    with pytest.raises(DesktopSecurityError, match="not in the permitted application allowlist"):
        policy.validate_application_launch("notabrowser")


def test_missing_browser_reports_the_configured_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import json

    import src.desktop.browser_resolver as resolver_mod

    missing = tmp_path / "missing" / "BrowserClaw" / "chrome.exe"
    alias_file = tmp_path / "browser_aliases.json"
    alias_file.write_text(
        json.dumps({"generic": ["browser"], "default": [str(missing)], "names": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(resolver_mod, "ALIAS_FILE", alias_file)
    monkeypatch.setattr(resolver_mod, "_CACHE", None)

    backend = _FakeNotepad()
    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=lambda exe, arg: None,
        resolver=lambda exe: None,
    )

    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_web_page("https://www.youtube.com")

    assert "browser_executable" in str(exc.value)
    assert "neo" in str(exc.value).lower()


def test_find_browseros_neo_executable_respects_env(tmp_path: Path, monkeypatch):
    from src.desktop.config import find_browseros_neo_executable

    fake_neo = tmp_path / "chrome.exe"
    fake_neo.write_text("exe", encoding="utf-8")
    monkeypatch.setenv("SAGE_BROWSER_EXE", str(fake_neo))
    assert find_browseros_neo_executable() == str(fake_neo)


def test_open_local_file_resolves_bare_workspace_filename(tmp_path: Path):
    backend = _FakeNotepad(process="notepad.exe", title="note - Notepad")
    launched: List[Tuple[str, str]] = []
    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=lambda exe, p: launched.append((exe, p)),
        resolver=lambda exe: r"C:\Windows\notepad.exe",
    )
    (tmp_path / "note.txt").write_text("hi", encoding="utf-8")

    result = tools.open_local_file("note.txt", app="notepad")

    assert result["process"] == "notepad.exe"
    assert launched == [(r"C:\Windows\notepad.exe", str(tmp_path / "note.txt"))]


def test_open_local_file_normalizes_notepad_exe_and_explains_extension(tmp_path: Path):
    backend = _FakeNotepad()
    tools, _ = _make_tools(
        tmp_path,
        backend,
        launcher=lambda exe, p: None,
        resolver=lambda exe: r"C:\Windows\notepad.exe",
    )
    (tmp_path / "note.txt").write_text("hi", encoding="utf-8")
    tools.open_local_file(str(tmp_path / "note.txt"), app="Notepad.exe")

    (tmp_path / "report.docx").write_bytes(b"PK")
    with pytest.raises(DesktopSecurityError) as exc:
        tools.open_local_file(str(tmp_path / "report.docx"), app="notepad")
    message = str(exc.value)
    assert exc.value.reason_code == DESKTOP_EXTENSION_DENIED
    assert ".docx" in message and ".txt" in message


def test_new_document_refusal_explains_notepad_focus_in_plain_words(tmp_path: Path):
    backend = _FakeNotepad(process="chrome.exe", title="Gmail - BrowserOS")
    tools, _ = _make_tools(tmp_path, backend)

    with pytest.raises(DesktopSecurityError) as exc:
        tools.new_document()

    message = str(exc.value)
    assert "Notepad" in message
    assert "not the active window" in message
    assert "DesktopSecurityError" not in message
    assert backend.calls == []
