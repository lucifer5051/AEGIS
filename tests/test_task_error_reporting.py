"""BUG 3 regressions: real task errors reach the UI instead of "unknown error".

Covers three loss points:
1. routes._goal_detail/format_task_summary keep the supervisor's failure reason.
2. launch_app names why an allowlisted app could not start.
3. the broker keeps a redacted desktop error instead of a generic one.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from src.desktop import action_adapter
from src.desktop.action_adapter import DesktopActionAdapter
from src.desktop.broker_integration import register_desktop_action_tools
from src.desktop.config import WindowsMCPConfig
from src.desktop.errors import DesktopProcessError
from src.desktop.policy import WindowsDesktopToolPolicy
from src.tools.broker import ToolBroker
from src.tools.models import ToolResultStatus
from src.trust import build_trust_authority
from src.trust.policy import AutonomyTier
from src.ui.routes import _goal_detail, format_task_summary


class _SlotsResult:
    """Stands in for the supervisor's __slots__ GoalExecutionResult."""

    __slots__ = ("goal_text", "success", "synthesis", "task_record")

    def __init__(self, success: bool, synthesis: str, task_record: Any) -> None:
        self.goal_text = "open chrome"
        self.success = success
        self.synthesis = synthesis
        self.task_record = task_record


class _TaskRecord:
    __slots__ = ("task_id", "state", "error_summary")

    def __init__(self, task_id: str, state: Any, error_summary: str | None) -> None:
        self.task_id = task_id
        self.state = state
        self.error_summary = error_summary


class _State:
    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        self.value = value


def test_failed_goal_reports_its_real_reason():
    result = _SlotsResult(
        success=False,
        synthesis="Execution halted: windows.launch_app failed.",
        task_record=_TaskRecord("t-1", _State("FAILED"), None),
    )
    detail = _goal_detail(result)
    assert detail["ok"] is False
    summary = format_task_summary(detail)
    assert "unknown error" not in summary
    assert "windows.launch_app failed" in summary


def test_missing_reason_never_says_unknown_error():
    detail = {"ok": False, "synthesis": "", "error": "", "task_id": "t-2", "state": "FAILED"}
    summary = format_task_summary(detail)
    assert "unknown error" not in summary
    assert summary.startswith("Task could not complete:")


def test_error_text_is_redacted_before_the_ui_sees_it():
    result = _SlotsResult(
        success=False,
        synthesis="failed with key sk-ant-api1234567890abcdef1234567890abcdef1234",
        task_record=_TaskRecord("t-3", _State("FAILED"), None),
    )
    detail = _goal_detail(result)
    assert "sk-ant-" not in detail["error"]
    assert "sk-ant-" not in format_task_summary(detail)


def test_launch_app_names_a_missing_install(monkeypatch):
    class _Policy:
        def validate_application_launch(self, name: str) -> str:
            return name

    monkeypatch.setattr(action_adapter, "resolve_allowlisted_executable", lambda name: None)
    adapter = DesktopActionAdapter(client=object(), policy=_Policy())
    with pytest.raises(DesktopProcessError) as excinfo:
        adapter.launch_app("chrome.exe")
    assert "allowlisted but not installed" in str(excinfo.value)
    assert "chrome.exe" in str(excinfo.value)


def test_launch_app_uses_the_resolved_install_path(monkeypatch, tmp_path):
    class _Policy:
        def validate_application_launch(self, name: str) -> str:
            return name

    exe = tmp_path / "chrome.exe"
    exe.write_bytes(b"")
    launched: Dict[str, Any] = {}

    class _Proc:
        pid = 4242

    def fake_popen(argv):
        launched["argv"] = argv
        return _Proc()

    monkeypatch.setattr(action_adapter, "resolve_allowlisted_executable", lambda name: str(exe))
    monkeypatch.setattr(action_adapter.subprocess, "Popen", fake_popen)
    adapter = DesktopActionAdapter(client=object(), policy=_Policy())
    res = adapter.launch_app("chrome.exe")
    assert res["status"] == "SUCCESS"
    assert launched["argv"] == [str(exe)]
    assert res["pid"] == 4242


def test_broker_keeps_the_real_desktop_error(tmp_path):
    from pathlib import Path

    from src.storage.database import initialize_runtime_database

    test_db = initialize_runtime_database(
        tmp_path / "error_reporting_test.db",
        migrations_dir=Path(__file__).parent.parent / "migrations",
    )

    class _RaisingAdapter:
        def launch_app(self, app_name: str) -> Dict[str, Any]:
            raise DesktopProcessError(
                "'chrome.exe' is allowlisted but not installed on this PC; "
                "it was not found on PATH."
            )

    trust_authority = build_trust_authority(test_db, autonomy_tier=AutonomyTier.FULL_BOUNDED)
    broker = ToolBroker(trust_authority)
    policy = WindowsDesktopToolPolicy(
        WindowsMCPConfig(enabled=True, allowed_applications=["chrome.exe"])
    )
    register_desktop_action_tools(broker, _RaisingAdapter(), policy)
    res = broker.invoke("windows.launch_app", {"app_name": "chrome"}, actor="sage_tester")
    assert res.status == ToolResultStatus.ERROR
    assert "unknown error" not in (res.error_summary or "")
    assert "allowlisted but not installed" in (res.error_summary or "")


def test_task_summary_strips_exception_class_names():
    summary = format_task_summary(
        {
            "ok": False,
            "task_id": "t1",
            "error": "ToolExecutionError: DesktopSecurityError: Notepad is not the active window.",
            "synthesis": "",
        }
    )
    assert summary == "Task could not complete: Notepad is not the active window."
