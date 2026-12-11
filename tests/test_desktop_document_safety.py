"""Prompt 26 Phase 0: new-document rule, windows.new_document and observation redaction.

Fake desktop backend and fake foreground observer -- no real window is driven and
no Notepad setting is read.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from src.desktop.broker_integration import register_desktop_tools
from src.desktop.config import WindowsMCPConfig
from src.desktop.deterministic_tools import (
    NEW_DOCUMENT_TOOL,
    DeterministicDesktopTools,
    describe_new_document_preview,
    register_deterministic_desktop_tools,
)
from src.desktop.errors import DesktopSecurityError
from src.desktop.policy import (
    DESKTOP_DOCUMENT_PROTECTED,
    DESKTOP_NEW_DOCUMENT_FAILED,
    DESKTOP_NOT_NOTEPAD,
    PROTECTED_DOCUMENT_PLACEHOLDER,
    WindowsDesktopToolPolicy,
)
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.models import ToolResultStatus
from src.trust import AutonomyTier, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

CANARY = "CANARY-typed-text-do-not-leak"

_CANONICAL = {
    "windows.type": "Type",
    "windows.shortcut": "Shortcut",
    "windows.launch_app": "launchapp",
}


class _FakeNotepad:
    """Stateful fake desktop: tracks title, honours Ctrl+N and the Save As dialog."""

    def __init__(self, *, process: str = "notepad.exe", title: str = "Untitled - Notepad") -> None:
        self.process = process
        self.title = title
        self.calls: List[Tuple[str, Dict[str, Any]]] = []
        self.typed: List[str] = []
        self.ctrl_n_succeeds = True
        self._pending_path: Optional[str] = None
        self.authorized_tools = {
            "Snapshot": {"name": "Snapshot", "description": "Snapshot"},
            "Type": {"name": "Type", "description": "Type"},
            "Shortcut": {"name": "Shortcut", "description": "Shortcut"},
            "launchapp": {"name": "launchapp", "description": "Launch"},
            "Click": {"name": "Click", "description": "Click"},
        }

    def call_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "Snapshot":
            return {"foreground_process": self.process, "window_title": self.title}
        canonical = _CANONICAL.get(tool_name, tool_name)
        self.calls.append((canonical, dict(args)))
        if canonical == "Type":
            self.typed.append(str(args.get("text", "")))
            self._pending_path = str(args.get("text", ""))
        elif canonical == "Shortcut":
            keys = str(args.get("keys", "")).strip().lower()
            if keys == "ctrl+n" and self.ctrl_n_succeeds:
                self.title = "Untitled - Notepad"
            elif "ctrl+shift+s" in keys:
                self.title = "Save As"
            elif keys == "enter" and self.title.lower().startswith("save as"):
                if self._pending_path:
                    target = Path(self._pending_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("sage wrote this\n", encoding="utf-8")
                    self.title = f"{target.name} - Notepad"
                else:
                    self.title = "Untitled - Notepad"
        return {"ok": True, "tool": tool_name}


def _make_policy(tmp_path: Path, backend: _FakeNotepad) -> WindowsDesktopToolPolicy:
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "msedge.exe", "explorer.exe"],
        workspace_roots=[str(tmp_path)],
    )
    return WindowsDesktopToolPolicy(cfg)


def _make_tools(
    tmp_path: Path, backend: _FakeNotepad
) -> Tuple[DeterministicDesktopTools, WindowsDesktopToolPolicy]:
    policy = _make_policy(tmp_path, backend)
    now = [0.0]

    def _clock() -> float:
        return now[0]

    def _sleep(seconds: float) -> None:
        now[0] += max(seconds, 0.0) + 0.1

    tools = DeterministicDesktopTools(
        backend,
        policy,
        foreground_observer=lambda: (backend.process, backend.title),
        clock=_clock,
        sleep=_sleep,
    )
    return tools, policy


def _make_broker(
    tmp_path: Path,
    backend: _FakeNotepad,
    *,
    tools: Optional[DeterministicDesktopTools] = None,
    tier: AutonomyTier = AutonomyTier.SUPERVISED,
):
    conn = initialize_runtime_database(tmp_path / "docs.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn, autonomy_tier=tier)
    broker = ToolBroker(ta)
    policy = tools._policy if tools is not None else _make_policy(tmp_path, backend)

    def _obs():
        return (backend.process, backend.title)

    register_desktop_tools(
        broker,
        backend,
        policy,
        foreground_observer=_obs,
        new_document_callback=tools.new_document if tools is not None else None,
    )
    if tools is not None:
        register_deterministic_desktop_tools(broker, tools)
    return conn, broker, policy


# ---------------------------------------------------------------------------
# 0.1 new-document rule
# ---------------------------------------------------------------------------


def test_typing_denied_for_named_user_document(tmp_path: Path):
    backend = _FakeNotepad(title="token.txt - Notepad")
    tools, _ = _make_tools(tmp_path, backend)
    _, broker, policy = _make_broker(tmp_path, backend, tools=tools)

    result = broker.invoke("windows.type", {"text": CANARY}, actor="owner")

    assert result.status == ToolResultStatus.ERROR
    assert policy.last_denial_reason == DESKTOP_DOCUMENT_PROTECTED
    assert backend.typed == []
    assert CANARY not in str(result.output)
    assert "windows.new_document" in str(result.error_summary)


def test_typing_allowed_for_untitled_document(tmp_path: Path):
    backend = _FakeNotepad(title="*Untitled - Notepad")
    tools, _ = _make_tools(tmp_path, backend)
    _, broker, _ = _make_broker(tmp_path, backend, tools=tools)

    result = broker.invoke("windows.type", {"text": "saved by sage"}, actor="owner")

    assert result.status == ToolResultStatus.SUCCESS
    assert backend.typed == ["saved by sage"]


def test_content_shortcuts_denied_for_named_user_document(tmp_path: Path):
    backend = _FakeNotepad(title="token.txt - Notepad")
    tools, _ = _make_tools(tmp_path, backend)
    _, broker, policy = _make_broker(tmp_path, backend, tools=tools)

    for keys in ("ctrl+a", "ctrl+x", "ctrl+v", "ctrl+z", "ctrl+y"):
        result = broker.invoke("windows.shortcut", {"keys": keys}, actor="owner")
        assert result.status == ToolResultStatus.ERROR, keys
        assert policy.last_denial_reason == DESKTOP_DOCUMENT_PROTECTED

    # Ctrl+N does not change content and stays allowed (it is the escape hatch).
    result = broker.invoke("windows.shortcut", {"keys": "ctrl+n"}, actor="owner")
    assert result.status == ToolResultStatus.SUCCESS
    assert backend.title == "Untitled - Notepad"


def test_document_sage_saved_is_writable_in_same_task(tmp_path: Path):
    backend = _FakeNotepad()
    tools, policy = _make_tools(tmp_path, backend)
    target = tmp_path / "note2.txt"

    tools.save_document_as(str(target))
    backend.title = "note2.txt - Notepad"

    assert policy.is_protected_document("notepad.exe", backend.title) is False
    tools.save_document_as(str(target), overwrite=True)

    # A new task starts a new scope; the document is the user's again.
    policy.begin_task()
    assert policy.is_protected_document("notepad.exe", backend.title) is True
    with pytest.raises(DesktopSecurityError) as excinfo:
        policy.validate_document_safety("notepad.exe", backend.title)
    assert excinfo.value.reason_code == DESKTOP_DOCUMENT_PROTECTED


def test_save_as_dialog_title_is_not_a_document(tmp_path: Path):
    backend = _FakeNotepad(title="Save As")
    _, policy = _make_tools(tmp_path, backend)

    policy.validate_document_safety("notepad.exe", "Save As")
    assert policy.is_protected_document("notepad.exe", "Save As") is False


# ---------------------------------------------------------------------------
# 0.2 windows.new_document
# ---------------------------------------------------------------------------


def test_new_document_opens_untitled_and_is_registered(tmp_path: Path):
    backend = _FakeNotepad(title="token.txt - Notepad")
    tools, _ = _make_tools(tmp_path, backend)
    _, broker, _ = _make_broker(tmp_path, backend, tools=tools)

    definition = broker.get_definition(NEW_DOCUMENT_TOOL)
    assert definition.risk.value == "MEDIUM"
    assert definition.action_name == "desktop.interact"

    result = broker.invoke(NEW_DOCUMENT_TOOL, {}, actor="owner")

    assert result.status == ToolResultStatus.SUCCESS
    assert backend.title.startswith("Untitled")
    assert [c for c in backend.calls if c[0] == "Shortcut"] == [("Shortcut", {"keys": "ctrl+n"})]
    assert "nothing is closed" in describe_new_document_preview({}).lower()


def test_new_document_retries_once_then_fails(tmp_path: Path):
    backend = _FakeNotepad(title="token.txt - Notepad")
    backend.ctrl_n_succeeds = False
    tools, _ = _make_tools(tmp_path, backend)

    with pytest.raises(DesktopSecurityError) as excinfo:
        tools.new_document()

    assert excinfo.value.reason_code == DESKTOP_NEW_DOCUMENT_FAILED
    assert len([c for c in backend.calls if c[0] == "Shortcut"]) == 2


def test_new_document_returns_early_when_already_untitled(tmp_path: Path):
    backend = _FakeNotepad()
    tools, _ = _make_tools(tmp_path, backend)

    result = tools.new_document()

    assert result["new_document"] is True
    assert backend.calls == []


def test_new_document_refused_outside_editor(tmp_path: Path):
    backend = _FakeNotepad(process="explorer.exe", title="Downloads")
    tools, _ = _make_tools(tmp_path, backend)

    with pytest.raises(DesktopSecurityError) as excinfo:
        tools.new_document()

    assert excinfo.value.reason_code == DESKTOP_NOT_NOTEPAD
    assert backend.calls == []


def test_launching_notepad_opens_a_new_document(tmp_path: Path):
    backend = _FakeNotepad(title="Untitled - Notepad")
    tools, _ = _make_tools(tmp_path, backend)
    _, broker, policy = _make_broker(tmp_path, backend, tools=tools, tier=AutonomyTier.FULL_BOUNDED)

    # The window restored the owner's document after launch.
    backend.title = "token.txt - Notepad"
    result = broker.invoke("windows.launch_app", {"app_name": "notepad"}, actor="owner")

    assert result.status == ToolResultStatus.SUCCESS
    assert backend.title == "Untitled - Notepad"
    assert ("Shortcut", {"keys": "ctrl+n"}) in backend.calls
    assert policy.launches_notepad("notepad.exe") is True


# ---------------------------------------------------------------------------
# 0.3 redaction
# ---------------------------------------------------------------------------


def _snapshot_with_canary() -> Dict[str, Any]:
    return {
        "foreground_process": "notepad.exe",
        "window_title": "token.txt - Notepad",
        "elements": [{"id": 1, "name": CANARY, "type": "Edit"}],
        "edit_snippets": [CANARY],
    }


def test_protected_document_observation_hides_content(tmp_path: Path):
    backend = _FakeNotepad(title="token.txt - Notepad")
    _, policy = _make_tools(tmp_path, backend)

    text = policy.format_compact_desktop_observation(
        _snapshot_with_canary(),
        foreground_process="notepad.exe",
        window_title="token.txt - Notepad",
    )

    assert CANARY not in text
    assert PROTECTED_DOCUMENT_PLACEHOLDER in text


def test_untitled_document_observation_keeps_content(tmp_path: Path):
    backend = _FakeNotepad()
    _, policy = _make_tools(tmp_path, backend)

    text = policy.format_compact_desktop_observation(
        _snapshot_with_canary(), foreground_process="notepad.exe", window_title="Untitled - Notepad"
    )

    assert CANARY in text
    assert PROTECTED_DOCUMENT_PLACEHOLDER not in text


def test_observation_of_sage_document_is_not_redacted(tmp_path: Path):
    backend = _FakeNotepad()
    tools, policy = _make_tools(tmp_path, backend)
    tools.save_document_as(str(tmp_path / "note2.txt"))

    text = policy.format_compact_desktop_observation(
        _snapshot_with_canary(),
        foreground_process="notepad.exe",
        window_title="note2.txt - Notepad",
    )

    assert CANARY in text
