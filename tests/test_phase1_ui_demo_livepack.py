"""Fast offline unit tests for Prompt 23 Phase 1 (UI approvals, step progress, card, raw_chat, demo CLI, live_pack)."""
from __future__ import annotations

import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    return app


def test_ui_approvals_resume_reject_double_click_and_error(qt_app):
    from src.ui.desktop.service import UiService

    gate = threading.Event()
    sup = MagicMock()

    def _slow_resume(task_id, actor="desktop-user"):
        gate.wait(timeout=0.3)
        return SimpleNamespace(state=SimpleNamespace(value="COMPLETED"))

    sup.resume_task.side_effect = _slow_resume
    step = SimpleNamespace(step_id="s-1", state=SimpleNamespace(value="AWAITING_APPROVAL"))
    state_store = MagicMock()
    state_store.list_task_steps.return_value = [step]
    state_store.list_tasks.return_value = []

    rec = SimpleNamespace(request_id="req-1", task_id="task-1", action_name="filesystem.write", status="APPROVED")
    approval_store = MagicMock()
    approval_store.approve_request.return_value = rec
    approval_store.reject_request.return_value = SimpleNamespace(
        request_id="req-2", task_id="task-1", action_name="filesystem.write", status="REJECTED"
    )
    approval_store.list_pending.return_value = []

    sage_app = SimpleNamespace(
        approval_store=approval_store,
        supervisor=sup,
        _state_store=state_store,
    )
    svc = UiService(sage_app)
    errors = []
    svc.error_occurred.connect(errors.append)

    # Double-click on same request_id must execute only once
    svc.approve_request("req-1")
    svc.approve_request("req-1")
    time.sleep(0.15)
    gate.set()
    time.sleep(0.15)
    assert sup.approve_step.call_count == 1
    assert sup.resume_task.call_count == 1
    assert errors == []

    # Reject triggers reject_step
    svc.reject_request("req-2", reason="No")
    time.sleep(0.15)
    sup.reject_step.assert_called_once_with("task-1", "s-1", actor="desktop-user", reason="No")

    # Exception is emitted, not raised
    approval_store.approve_request.side_effect = RuntimeError("db locked")
    svc.approve_request("req-err")
    for _ in range(20):
        qt_app.processEvents()
        if any("db locked" in e for e in errors):
            break
        time.sleep(0.05)
    assert any("db locked" in e for e in errors)


def test_bridge_step_progress_truncates_and_redacts():
    from src.ui.bridge import attach
    from src.ui.events import get_event_bus

    bus = get_event_bus()
    captured = []
    bus.add_listener(captured.append)

    sup = SimpleNamespace(
        execute_task=lambda tid: None,
        _execute_step=lambda sid, tid: None,
        _notifications=None,
    )
    app = SimpleNamespace(_supervisor=sup, _tool_broker=None, _approval_store=None)
    attach(app)
    sup._notifications.emit(
        "step_progress",
        {
            "task_id": "t-1",
            "step_index": 2,
            "tool": "file_read",
            "status": "completed",
            "elapsed_s": 0.42,
            "detail": "sk-ant-api03-SECRET12345678901234567890 " + ("X" * 300),
        },
    )
    step_evs = [e for e in captured if e.get("metadata", {}).get("tool") == "file_read"]
    assert len(step_evs) == 1
    obs = step_evs[0]["metadata"]["observation"]
    assert len(obs) <= 200
    assert "SECRET12345678901234567890" not in obs


def test_approval_card_formatting_and_destructive_flag():
    from src.ui.desktop.approval_widget import format_approval_card

    card_high = format_approval_card({
        "request_id": "r1",
        "action_name": "process.run",
        "action_risk_level": "HIGH",
        "parameters_summary": "python_eval code: print(1)",
        "task_id": "t1",
    })
    assert card_high["is_destructive"] is True
    assert card_high["tool_name"] == "python_eval"
    assert "python_eval" in card_high["what_will_happen"]

    card_med = format_approval_card({
        "request_id": "r2",
        "action_name": "desktop.interact",
        "action_risk_level": "MEDIUM",
        "parameters_summary": "windows.click [10,20]",
    })
    assert card_med["is_destructive"] is False


def test_model_override_does_not_bypass_tools_unless_raw_chat(qt_app):
    from src.ui.desktop.chat_widget import FridayChatWidget
    from src.ui.desktop.service import UiService

    w = FridayChatWidget()
    assert w.is_raw_chat() is False

    handler = MagicMock()
    handler.handle_message.return_value = "tool-backed reply"
    handler._build_system_prompt.return_value = "sys"
    gw = MagicMock()
    gw.generate.return_value = SimpleNamespace(content="raw reply", model_id="qwen3.5:4b")
    app = SimpleNamespace(friday_handler=handler, model_gateway=gw)
    svc = UiService(app)

    svc.send_chat_message("open notepad", model_override="qwen3.5:4b", raw_chat=False)
    for _ in range(30):
        qt_app.processEvents()
        if handler.handle_message.call_count >= 1:
            break
        time.sleep(0.05)
    assert handler.handle_message.call_count == 1
    assert gw.generate.call_count == 0

    svc.send_chat_message("hello", model_override="qwen3.5:4b", raw_chat=True)
    for _ in range(30):
        qt_app.processEvents()
        if gw.generate.call_count >= 1:
            break
        time.sleep(0.05)
    assert gw.generate.call_count == 1


def test_terminal_demo_runner_scripted_with_approval():
    from src.cli import run_demo_session

    pa = SimpleNamespace(
        request_id="req-demo",
        action_name="filesystem.write",
        action_risk_level="MEDIUM",
        parameters_summary="file_write path=a.txt",
    )
    pending_calls = [[pa], []]
    approval_store = MagicMock()
    approval_store.list_pending.side_effect = lambda: pending_calls.pop(0) if pending_calls else []

    step = SimpleNamespace(step_id="s-1", state=SimpleNamespace(value="AWAITING_APPROVAL"))
    task = SimpleNamespace(task_id="t-1", state=SimpleNamespace(value="AWAITING_APPROVAL"))
    store = MagicMock()
    store.list_tasks.side_effect = [[], [task], [task], [task]]
    store.list_task_steps.return_value = [step]

    sup = MagicMock()
    sup.resume_task.return_value = SimpleNamespace(state=SimpleNamespace(value="COMPLETED"))
    sup._notifications = None

    handler = MagicMock()
    handler.handle_message.return_value = "Paused for approval"

    app = SimpleNamespace(
        friday_handler=handler,
        supervisor=sup,
        _state_store=store,
        approval_store=approval_store,
    )
    out: list[str] = []
    rc = run_demo_session(
        ["write a.txt"],
        app=app,
        input_fn=lambda _: "y",
        output_fn=out.append,
    )
    assert rc == 0
    approval_store.approve_request.assert_called_once_with("req-demo", actor="demo_owner")
    sup.approve_step.assert_called_once()
    sup.resume_task.assert_called_once()
    assert any("Summary:" in line and "approvals=1" in line for line in out)


def test_live_pack_selftest_args_and_report():
    from scripts.live_pack import parse_args, render_live_pack_report, run_self_test

    args = parse_args(["--gui", "--skip-selftest-failure=true"])
    assert args.gui is True and args.skip_selftest_failure == "true"

    fail_res = run_self_test(
        desktop_probe=lambda: {"ok": False, "foreground": "unknown"},
        ollama_probe=lambda: {"ok": True},
        mcp_probe=lambda: {"ok": True},
    )
    assert fail_res["ok"] is False
    assert any("unlock" in msg.lower() for msg in fail_res["instructions"])

    md = render_live_pack_report({
        "timestamp_utc": "20261206T000000Z",
        "self_test": {"ok": True},
        "gui_results": [{"id": "G1", "trial": 1, "outcome": "SUCCESS", "total_s": 2.1, "steps": 2, "model_calls": 2, "mean_latency_ms": 900.0, "verification": "ok"}],
        "ui_checklist": [{"item": "1. Start", "result": "PASS"}],
        "eval_status": "rc_eval=0",
    })
    assert "SAGE Live Pack Report" in md
    assert "G1" in md and "PASS" in md
