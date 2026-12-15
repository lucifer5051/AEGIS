"""Tests for Prompt 21 Part A: desktop interaction guard (foreground, shortcut, typing, focus drift)."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.desktop.broker_integration import execute_guarded_desktop_tool, register_desktop_tools
from src.desktop.config import WindowsMCPConfig
from src.desktop.errors import DesktopSecurityError
from src.desktop.policy import (
    DESKTOP_FOCUS_DRIFT,
    DESKTOP_FOREGROUND_DENIED,
    DESKTOP_FOREGROUND_UNKNOWN,
    DESKTOP_SHORTCUT_DENIED,
    DESKTOP_TYPE_TARGET_DENIED,
    WindowsDesktopToolPolicy,
)
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.models import ToolResultStatus
from src.trust import AutonomyTier, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


class _FakeDesktopBackend:
    """Fake desktop MCP backend returning configurable foreground sequences."""

    def __init__(self, fg_sequence: List[Dict[str, Any]]) -> None:
        self._fg_sequence = list(fg_sequence)
        self._fg_idx = 0
        self.calls: List[tuple[str, Dict[str, Any]]] = []
        self.authorized_tools = {
            "Snapshot": {"name": "Snapshot", "description": "Snapshot"},
            "Click": {"name": "Click", "description": "Click"},
            "Type": {"name": "Type", "description": "Type"},
            "Shortcut": {"name": "Shortcut", "description": "Shortcut"},
        }

    def call_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "Snapshot":
            item = self._fg_sequence[min(self._fg_idx, len(self._fg_sequence) - 1)]
            self._fg_idx += 1
            return item
        self.calls.append((tool_name, dict(args)))
        return {"ok": True, "tool": tool_name}


def _make_broker(tmp_path: Path, backend: _FakeDesktopBackend, allowed_apps=None):
    conn = initialize_runtime_database(tmp_path / "guard.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn, autonomy_tier=AutonomyTier.SUPERVISED)
    broker = ToolBroker(ta)
    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=allowed_apps or ["notepad.exe", "explorer.exe"],
    )
    policy = WindowsDesktopToolPolicy(cfg)

    def _obs():
        snap = backend.call_tool("Snapshot", {})
        return policy.extract_foreground_from_snapshot(snap)

    register_desktop_tools(broker, backend, policy, foreground_observer=_obs)
    return conn, ta, broker, policy


def test_win_r_and_forbidden_shortcuts_denied_ctrl_s_allowed(tmp_path):
    backend = _FakeDesktopBackend([{"foreground_process": "notepad.exe", "window_title": "Untitled - Notepad"}])
    _, _, broker, policy = _make_broker(tmp_path, backend)

    for bad_keys in ("win+r", "Win+R", "meta+r", "super+r", "ctrl+alt+del", "alt+tab", "ctrl+shift+esc"):
        res = broker.invoke("windows.shortcut", {"keys": bad_keys}, actor="owner")
        assert res.status == ToolResultStatus.ERROR
        assert policy.last_denial_reason == DESKTOP_SHORTCUT_DENIED

    ok = broker.invoke("windows.shortcut", {"keys": "Ctrl + S"}, actor="owner")
    assert ok.status == ToolResultStatus.SUCCESS
    assert backend.calls[-1][0] == "windows.shortcut"


def test_typing_into_shell_and_run_dialog_denied_even_if_allowlisted(tmp_path):
    for proc, title in [
        ("cmd.exe", "Command Prompt"),
        ("powershell.exe", "Windows PowerShell"),
        ("notepad.exe", "Run"),
    ]:
        backend = _FakeDesktopBackend([{"foreground_process": proc, "window_title": title}])
        _, _, broker, policy = _make_broker(
            tmp_path, backend, allowed_apps=["notepad.exe", "cmd.exe", "powershell.exe"]
        )
        res = broker.invoke("windows.type", {"text": "echo hi"}, actor="owner")
        assert res.status == ToolResultStatus.ERROR
        assert policy.last_denial_reason == DESKTOP_TYPE_TARGET_DENIED
        assert len(backend.calls) == 0


def test_unknown_and_non_allowlisted_foreground_denied(tmp_path):
    # Unknown foreground
    b1 = _FakeDesktopBackend([{"content": "Focused Window:\nNo active window found\n"}])
    _, _, broker1, policy1 = _make_broker(tmp_path, b1)
    r1 = broker1.invoke("windows.click", {"x": 10, "y": 20}, actor="owner")
    assert r1.status == ToolResultStatus.ERROR
    assert policy1.last_denial_reason == DESKTOP_FOREGROUND_UNKNOWN

    # Non-allowlisted foreground
    b2 = _FakeDesktopBackend([{"foreground_process": "evil.exe", "window_title": "Evil"}])
    _, _, broker2, policy2 = _make_broker(tmp_path, b2)
    r2 = broker2.invoke("windows.click", {"x": 10, "y": 20}, actor="owner")
    assert r2.status == ToolResultStatus.ERROR
    assert policy2.last_denial_reason == DESKTOP_FOREGROUND_DENIED


def test_allowlisted_foreground_and_control_chars_and_length(tmp_path):
    backend = _FakeDesktopBackend([{"foreground_process": "notepad.exe", "window_title": "Untitled - Notepad"}])
    _, _, broker, policy = _make_broker(tmp_path, backend)

    # Allowed with newline and tab
    ok = broker.invoke("windows.type", {"text": "line1\n\tline2"}, actor="owner")
    assert ok.status == ToolResultStatus.SUCCESS

    # Control characters rejected
    bad_ctrl = broker.invoke("windows.type", {"text": "bad\x07bell"}, actor="owner")
    assert bad_ctrl.status == ToolResultStatus.ERROR
    assert policy.last_denial_reason == DESKTOP_TYPE_TARGET_DENIED

    # Length > 2000 rejected
    bad_len = broker.invoke("windows.type", {"text": "x" * 2001}, actor="owner")
    assert bad_len.status == ToolResultStatus.ERROR
    assert policy.last_denial_reason == DESKTOP_TYPE_TARGET_DENIED


def test_focus_drift_stops_task_and_audits_without_typed_canary(tmp_path, caplog):
    canary = "CANARY_SECRET_TYPED_9911"
    backend = _FakeDesktopBackend([
        {"foreground_process": "notepad.exe", "window_title": "Untitled - Notepad"},
        {"foreground_process": "cmd.exe", "window_title": "Command Prompt"},
    ])
    conn, ta, broker, policy = _make_broker(tmp_path, backend)

    with caplog.at_level(logging.DEBUG):
        res = broker.invoke("windows.type", {"text": canary}, actor="owner")

    assert res.status == ToolResultStatus.ERROR
    assert policy.last_denial_reason == DESKTOP_FOCUS_DRIFT

    # Audit record written with DESKTOP_FOCUS_DRIFT and zero canary text
    rows = conn.execute("SELECT policy_rule_id, telemetry_json FROM audit_records;").fetchall()
    assert any(r[0] == DESKTOP_FOCUS_DRIFT for r in rows)
    for row in rows:
        assert canary not in str(row)
    assert canary not in caplog.text
    assert canary not in (res.error_summary or "")


def test_alias_resolution_and_allowlist_before_approval(tmp_path):
    """B.1 & B.2: Friendly aliases resolve to allowlisted .exe; disallowed apps create 0 approval requests."""
    backend = _FakeDesktopBackend([{"foreground_process": "notepad.exe", "window_title": "Notepad"}])
    conn, ta, broker, policy = _make_broker(
        tmp_path,
        backend,
        allowed_apps=["notepad.exe", "chrome.exe", "msedge.exe", "explorer.exe", "systemsettings.exe"],
    )
    assert policy.validate_application_launch('"Notepad"') == "notepad.exe"
    # Every browser word — named or vague — resolves to the one browser SAGE
    # opens, BrowserOS neo (its exe is chrome.exe), never another browser.
    assert policy.validate_application_launch("Google Chrome") == "chrome.exe"
    assert policy.validate_application_launch("edge.exe") == "chrome.exe"
    assert policy.validate_application_launch("File Explorer") == "explorer.exe"
    assert policy.validate_application_launch("Settings") == "systemsettings.exe"

    # Launching PowerShell must fail BEFORE creating any approval request
    res = broker.invoke("windows.launch_app", {"app_name": "PowerShell"}, actor="owner")
    assert res.status != ToolResultStatus.SUCCESS
    assert ta._approval_store.list_pending() == []


@pytest.mark.skipif(os.name != "nt", reason="Windows-only live foreground observer test")
def test_live_foreground_observer_returns_non_empty_process():
    """B.3: Independent ctypes foreground observer returns a non-empty process name on Windows."""
    from src.desktop.foreground import get_foreground_window

    proc, title = get_foreground_window()
    assert isinstance(proc, str) and len(proc) > 0


def test_compact_observations_with_real_fixture_and_oversized_snapshot(tmp_path):
    """B.4: Compact formatter bounds elements to 40, text to 300, total to 1200, with untrusted delimiter."""
    import json

    sample_path = Path(__file__).resolve().parent / "data" / "windows_snapshot_sample.json"
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    policy = WindowsDesktopToolPolicy(WindowsMCPConfig(enabled=True, executable_path=r"C:\Windows\notepad.exe"))

    compact_real = policy.format_compact_desktop_observation(sample, foreground_process="notepad.exe", window_title="Notepad")
    assert len(compact_real) <= 1200
    assert "BEGIN UNTRUSTED SCREEN CONTENT" in compact_real

    oversized = {
        "elements": [
            {"id": i, "control_type": "Button" if i < 55 else "Edit", "name": f"Button_{i}_" + ("X" * 80), "value": "V" * 500}
            for i in range(60)
        ]
    }
    compact_big = policy.format_compact_desktop_observation(oversized, foreground_process="notepad.exe", window_title="Notepad")
    assert len(compact_big) <= 1200
    assert "BEGIN UNTRUSTED SCREEN CONTENT" in compact_big
    assert compact_big.count("] Button ") <= 40


def test_shortlist_surfaces_windows_tools_for_gui_queries(tmp_path):
    """B.5: Shortlist surfaces windows.* tools for key GUI requests."""
    from src.skills.discovery import ToolDiscoveryService

    backend = _FakeDesktopBackend([{"foreground_process": "notepad.exe", "window_title": "Notepad"}])
    backend.authorized_tools.update({
        "LaunchApp": {"name": "App", "description": "App"},
        "DisplayInventory": {"name": "DisplayInventory", "description": "Display"},
    })
    _, _, broker, _ = _make_broker(tmp_path, backend)
    cat = broker.list_tools()
    svc = ToolDiscoveryService()
    for q in (
        "open notepad and type hello",
        "save the file",
        "click the save button",
        "open the browser",
    ):
        sl = svc.filter_tools(cat, intent=q, top_k=5, min_score=0.1)
        assert any(t.name.startswith("windows.") for t in sl), f"No windows.* tool for {q!r}: {[t.name for t in sl]}"

