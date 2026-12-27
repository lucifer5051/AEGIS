"""SAGE UI Server — Test Suite (100% offline, no network).

Tests:
1. EventBus subscribe/publish/unsubscribe
2. EventBus backpressure drop behaviour
3. create_app returns a FastAPI instance
4. /api/status returns component health
5. /api/tasks returns task list
6. /api/task/{id} returns task detail + steps
7. /api/task (POST) creates a task and emits event
8. /api/task/{id}/cancel transitions state
9. /api/approvals returns pending list
10. /api/approval/{id}/approve goes through ApprovalStore
11. /api/approval/{id}/reject goes through ApprovalStore
12. /api/chat calls FridayConversationHandler
13. Auth: missing token returns 401
14. Auth: wrong token returns 401
15. WebSocket rejects bad token with code 4001
16. Event bus emits APPROVAL_REQUIRED when bridge patches ApprovalStore
17. Bridge is idempotent (double attach does not double-wrap)
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.ui.events import EventBus, EventType, ExecutionEvent, get_event_bus


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_task(task_id="t-1", title="Test task", state="SUBMITTED"):
    t = MagicMock()
    t.task_id = task_id
    t.title = title
    t.state = MagicMock()
    t.state.value = state
    t.created_at = "2026-01-01T00:00:00+00:00"
    t.updated_at = "2026-01-01T00:00:00+00:00"
    return t


def _make_step(step_id="s-1", name="Step A", state="PENDING"):
    s = MagicMock()
    s.step_id = step_id
    s.name = name
    s.state = MagicMock()
    s.state.value = state
    s.tool_name = "test_tool"
    s.output_summary = "done"
    return s


def _make_approval(request_id="r-1", task_id="t-1", action_name="write_file", risk="HIGH"):
    a = MagicMock()
    a.request_id = request_id
    a.task_id = task_id
    a.action_name = action_name
    a.action_risk_level = risk
    a.target_resource = "/tmp/test"
    a.parameters_summary = '{"path": "/tmp/test"}'
    a.expires_at = "2099-01-01T00:00:00+00:00"
    a.status = "PENDING"
    return a


def _make_sage_app(*, tasks=None, steps=None, approvals=None, approve_result=None, reject_result=None):
    """Build a minimal SageApplication mock."""
    app = MagicMock()
    app.is_running = True

    # State store
    state_store = MagicMock()
    state_store.list_tasks.return_value = tasks or [_make_task()]
    state_store.get_task.return_value = (tasks or [_make_task()])[0]
    state_store.list_task_steps.return_value = steps or [_make_step()]
    state_store.create_task.return_value = _make_task()
    state_store.transition_task_state.return_value = None
    app._state_store = state_store

    # Approval store
    approval_store = MagicMock()
    approval_store.list_pending.return_value = approvals or []
    _a = approve_result or _make_approval()
    _a.status = "APPROVED"
    approval_store.approve_request.return_value = _a
    _r = reject_result or _make_approval()
    _r.status = "REJECTED"
    approval_store.reject_request.return_value = _r
    app._approval_store = approval_store
    app.approval_store = approval_store  # property alias

    # Friday
    friday = MagicMock()
    friday.handle_message.return_value = "Hello from Friday!"
    app.friday_handler = friday

    # Gateway / memory
    app.model_gateway = MagicMock()
    app.memory_engine = MagicMock()
    app.worker_manager = MagicMock()
    app.communication_gateway = MagicMock()

    # Supervisor with _store
    sup = MagicMock()
    app._supervisor = sup
    app.supervisor = sup

    # Tool broker
    app._tool_broker = MagicMock()

    return app


TOKEN = "test-token-abc"


def _make_client(sage_app=None) -> TestClient:
    # Reset module-level state between tests
    import src.ui.server as server_mod
    server_mod._sage_app = None
    server_mod._session_token = ""
    server_mod.app = None

    from src.ui.server import create_app
    fastapi_app = create_app(sage_app or _make_sage_app(), session_token=TOKEN)
    return TestClient(fastapi_app, raise_server_exceptions=True)


# ---------------------------------------------------------------------------
# 1. EventBus subscribe/publish
# ---------------------------------------------------------------------------

def test_eventbus_subscribe_publish():
    bus = EventBus()
    q = bus.subscribe()
    bus.emit(EventType.TASK_CREATED, message="hello", task_id="t1")
    # Queue should have one item
    item = q.get_nowait()
    assert item["event_type"] == EventType.TASK_CREATED
    assert item["message"] == "hello"
    assert item["task_id"] == "t1"


# ---------------------------------------------------------------------------
# 2. EventBus unsubscribe stops delivery
# ---------------------------------------------------------------------------

def test_eventbus_unsubscribe():
    bus = EventBus()
    q = bus.subscribe()
    bus.unsubscribe(q)
    bus.emit(EventType.TASK_CREATED, message="gone")
    assert q.empty()


# ---------------------------------------------------------------------------
# 3. EventBus backpressure
# ---------------------------------------------------------------------------

def test_eventbus_backpressure():
    bus = EventBus()
    q = bus.subscribe()
    # Fill well past max (256) to verify no exception
    for i in range(300):
        bus.emit(EventType.RUNTIME_STARTED, message=str(i))
    # Queue should be non-empty (not more than 256)
    count = 0
    while not q.empty():
        q.get_nowait()
        count += 1
    assert 1 <= count <= 256


# ---------------------------------------------------------------------------
# 4. create_app returns FastAPI
# ---------------------------------------------------------------------------

def test_create_app_returns_fastapi():
    from fastapi import FastAPI
    client = _make_client()
    # client wraps a FastAPI app
    assert client is not None


# ---------------------------------------------------------------------------
# 5. /api/status
# ---------------------------------------------------------------------------

def test_api_status():
    client = _make_client()
    r = client.get("/api/status", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    data = r.json()
    assert data["runtime"] == "running"
    assert "trustcore" in data["components"]


# ---------------------------------------------------------------------------
# 6. /api/tasks
# ---------------------------------------------------------------------------

def test_api_tasks():
    client = _make_client()
    r = client.get("/api/tasks", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    tasks = r.json()["tasks"]
    assert len(tasks) >= 1
    assert tasks[0]["task_id"] == "t-1"


# ---------------------------------------------------------------------------
# 7. /api/task/{id}
# ---------------------------------------------------------------------------

def test_api_task_detail():
    client = _make_client()
    r = client.get("/api/task/t-1", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    data = r.json()
    assert data["task"]["task_id"] == "t-1"
    assert len(data["steps"]) >= 1
    assert data["steps"][0]["step_id"] == "s-1"


# ---------------------------------------------------------------------------
# 8. /api/task (POST)
# ---------------------------------------------------------------------------

def test_api_task_submit():
    client = _make_client()
    r = client.post("/api/task", json={"title": "My new task"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    data = r.json()
    assert "task_id" in data
    assert "status" in data


# ---------------------------------------------------------------------------
# 9. /api/task/{id}/cancel
# ---------------------------------------------------------------------------

def test_api_task_cancel():
    client = _make_client()
    r = client.post("/api/task/t-1/cancel", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert r.json()["status"] == "CANCELLED"


# ---------------------------------------------------------------------------
# 10. /api/approvals
# ---------------------------------------------------------------------------

def test_api_approvals_empty():
    client = _make_client()
    r = client.get("/api/approvals", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert r.json()["approvals"] == []


def test_api_approvals_with_pending():
    app = _make_sage_app(approvals=[_make_approval()])
    client = _make_client(app)
    r = client.get("/api/approvals", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    items = r.json()["approvals"]
    assert len(items) == 1
    assert items[0]["action_name"] == "write_file"


# ---------------------------------------------------------------------------
# 11. /api/approval/{id}/approve
# ---------------------------------------------------------------------------

def test_api_approve():
    app = _make_sage_app()
    client = _make_client(app)
    r = client.post("/api/approval/r-1/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert r.json()["status"] == "APPROVED"
    app._approval_store.approve_request.assert_called_once_with("r-1", actor="tester")


# ---------------------------------------------------------------------------
# 12. /api/approval/{id}/reject
# ---------------------------------------------------------------------------

def test_api_reject():
    app = _make_sage_app()
    client = _make_client(app)
    r = client.post("/api/approval/r-1/reject", json={"actor": "tester", "reason": "nope"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert r.json()["status"] == "REJECTED"
    app._approval_store.reject_request.assert_called_once_with("r-1", actor="tester", reason="nope")


# ---------------------------------------------------------------------------
# 13. /api/chat
# ---------------------------------------------------------------------------

def test_api_chat():
    client = _make_client()
    r = client.post("/api/chat", json={"message": "Hello Friday"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert "reply" in r.json()
    assert r.json()["reply"] == "Hello from Friday!"


def test_api_chat_empty_message():
    client = _make_client()
    r = client.post("/api/chat", json={"message": "   "}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 14. Auth: missing token → 401
# ---------------------------------------------------------------------------

def test_auth_missing_token():
    client = _make_client()
    r = client.get("/api/status")
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 15. Auth: wrong token → 401
# ---------------------------------------------------------------------------

def test_auth_wrong_token():
    client = _make_client()
    r = client.get("/api/status", headers={"X-SAGE-Token": "wrong-token"})
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 16. UI root with wrong token → 401
# ---------------------------------------------------------------------------

def test_ui_root_wrong_token():
    client = _make_client()
    r = client.get("/?token=bad")
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 17. Bridge: approval patching emits APPROVAL_REQUIRED event
# ---------------------------------------------------------------------------

def test_bridge_patches_approval_store():
    from src.ui.bridge import attach

    bus = EventBus()
    # Temporarily inject a fresh bus
    import src.ui.events as ev_mod
    orig_bus = ev_mod._bus
    ev_mod._bus = bus

    app = _make_sage_app()
    # Make create_request return a real-ish mock
    mock_rec = _make_approval()
    mock_rec.action_name = "delete_file"
    mock_rec.action_risk_level = "HIGH"
    app._approval_store.create_request.return_value = mock_rec

    q = bus.subscribe()
    try:
        attach(app)
        # Call patched create_request
        app._approval_store.create_request(action_name="delete_file", action_risk_level="HIGH", task_id="t-1")
        # Find APPROVAL_REQUIRED event
        events = []
        while not q.empty():
            events.append(q.get_nowait())
        types_seen = [e["event_type"] for e in events]
        assert EventType.APPROVAL_REQUIRED in types_seen
    finally:
        ev_mod._bus = orig_bus
        bus.unsubscribe(q)


# ---------------------------------------------------------------------------
# 18. Bridge: idempotent double-attach
# ---------------------------------------------------------------------------

def test_bridge_idempotent():
    from src.ui.bridge import attach

    app = _make_sage_app()
    orig_execute = app._supervisor.execute_task

    attach(app)
    fn_after_first = app._supervisor.execute_task

    attach(app)
    fn_after_second = app._supervisor.execute_task

    # Should not double-wrap (same patched function)
    assert fn_after_first is fn_after_second


# ---------------------------------------------------------------------------
# 19. ExecutionEvent serialises cleanly
# ---------------------------------------------------------------------------

def test_execution_event_serialise():
    import json
    ev = ExecutionEvent(
        event_type=EventType.TASK_CREATED,
        message="hello",
        task_id="t-99",
    )
    d = ev.to_dict()
    assert d["event_type"] == EventType.TASK_CREATED
    assert d["task_id"] == "t-99"
    # Must be JSON-serialisable
    json.dumps(d)


# ---------------------------------------------------------------------------
# 20. /api/task/{id} 404 for unknown task
# ---------------------------------------------------------------------------

def test_api_task_not_found():
    app = _make_sage_app()
    app._state_store.get_task.return_value = None
    client = _make_client(app)
    r = client.get("/api/task/no-such-task", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 21. /api/events SSE auth check
# ---------------------------------------------------------------------------

def test_api_events_unauthorized():
    client = _make_client()
    r = client.get("/api/events?token=invalid")
    assert r.status_code == 401


def test_bridge_invoke_patched_keyword_args():
    from src.ui.bridge import attach

    received = []

    class _Broker:
        def invoke(self, tool_name, args=None, actor="test", project_id=None, approval_request_id=None):
            received.append((tool_name, args, actor, approval_request_id))
            return MagicMock(status="SUCCESS")

    broker = _Broker()
    app = _make_sage_app()
    app._tool_broker = broker
    attach(app)
    res = broker.invoke(tool_name="file_read", args={"path": "a.txt"}, actor="supervisor", approval_request_id="req-1")
    assert res.status == "SUCCESS"
    assert received == [("file_read", {"path": "a.txt"}, "supervisor", "req-1")]


def test_approve_completed_file_task_records_file_card(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    pdf = artifacts / "solar.pdf"
    pdf.write_bytes(b"%PDF-1.4 real bytes")

    awaiting = _make_step(step_id="s-1", name="make_pdf", state="AWAITING_APPROVAL")
    awaiting.tool_name = "make_pdf"
    finished = _make_step(step_id="s-2", name="make_pdf", state="COMPLETED")
    finished.tool_name = "make_pdf"
    finished.step_index = 2
    finished.result_summary = json.dumps(
        {
            "status": "written",
            "name": "solar.pdf",
            "path": str(pdf),
            "download_url": "/api/artifacts/download?name=solar.pdf",
        }
    )

    app = _make_sage_app(steps=[awaiting, finished], approve_result=_make_approval(task_id="t-1"))
    app._state_store.list_task_steps.return_value = [awaiting, finished]
    app._state_store.get_task.return_value.session_id = "s-1"
    app._supervisor.resume_task.return_value = types.SimpleNamespace(
        state=types.SimpleNamespace(value="COMPLETED")
    )
    registry = MagicMock()
    app.agent_registry = registry

    client = _make_client(app)
    r = client.post("/api/approval/r-1/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    client.app.state.wait_for_approval_workers()
    assert registry.record_message.called
    content = registry.record_message.call_args.kwargs["content"]
    assert "```generate-file" in content
    assert "solar.pdf" in content
    assert "/api/artifacts/download?name=solar.pdf" in content


def _completed_resume(app, awaiting_step):
    app._state_store.get_task.return_value.session_id = "s-1"

    def _resume(task_id, actor="ui-user"):
        awaiting_step.state = types.SimpleNamespace(value="COMPLETED")
        if not awaiting_step.result_summary:
            awaiting_step.result_summary = "Opened"
        return types.SimpleNamespace(state=types.SimpleNamespace(value="COMPLETED"))

    app._supervisor.resume_task.side_effect = _resume
    registry = MagicMock()
    app.agent_registry = registry
    return registry


def _awaiting(name="open", tool="windows.open_local_file"):
    step = _make_step(step_id="s-0", name=name, state="AWAITING_APPROVAL")
    step.tool_name = tool
    step.step_index = 0
    step.arguments = {}
    step.result_summary = ""
    return step


def test_approve_says_opened_the_link_not_playing_without_playback_check(monkeypatch, tmp_path):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    url = "https://www.youtube.com/watch?v=pAgnJDJN4VA"
    opened = _make_step(step_id="s-1", name="open", state="COMPLETED")
    opened.tool_name = "windows.open_local_file"
    opened.step_index = 1
    opened.arguments = {"path": url, "app": "browser"}
    opened.result_summary = "playing video"

    awaiting = _awaiting()
    app = _make_sage_app(steps=[awaiting, opened], approve_result=_make_approval(task_id="t-1"))
    app._state_store.list_task_steps.return_value = [awaiting, opened]
    registry = _completed_resume(app, awaiting)

    client = _make_client(app)
    r = client.post("/api/approval/r-1/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    client.app.state.wait_for_approval_workers()
    content = registry.record_message.call_args.kwargs["content"]
    assert "the task completed" not in content
    assert f"opened the link {url}" in content
    assert "playing" not in content.lower()


def test_approve_does_not_call_a_step_without_a_result_completed(monkeypatch, tmp_path):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    blank = _make_step(step_id="s-1", name="mystery", state="COMPLETED")
    blank.tool_name = "some_tool"
    blank.step_index = 1
    blank.arguments = {}
    blank.result_summary = ""

    awaiting = _awaiting(tool="some_tool")
    app = _make_sage_app(steps=[awaiting, blank], approve_result=_make_approval(task_id="t-1"))
    app._state_store.list_task_steps.return_value = [awaiting, blank]
    registry = _completed_resume(app, awaiting)

    client = _make_client(app)
    r = client.post("/api/approval/r-1/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    client.app.state.wait_for_approval_workers()
    content = registry.record_message.call_args.kwargs["content"]
    assert "the task completed" not in content
    assert "finished without reporting a result" in content


def test_approve_lists_what_was_done_and_what_failed(monkeypatch, tmp_path):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    url = "https://www.youtube.com/watch?v=pAgnJDJN4VA"
    done = _make_step(step_id="s-1", name="open", state="COMPLETED")
    done.tool_name = "windows.open_local_file"
    done.step_index = 1
    done.arguments = {"path": url, "app": "browser"}
    done.result_summary = "Opened"
    failed = _make_step(step_id="s-2", name="make_pdf", state="FAILED")
    failed.tool_name = "make_pdf"
    failed.step_index = 2
    failed.arguments = {"path": "out.pdf"}
    failed.result_summary = "disk full"

    awaiting = _awaiting(tool="windows.open_local_file")
    app = _make_sage_app(steps=[awaiting, done, failed], approve_result=_make_approval(task_id="t-1"))
    app._state_store.list_task_steps.return_value = [awaiting, done, failed]
    registry = _completed_resume(app, awaiting)

    client = _make_client(app)
    r = client.post("/api/approval/r-1/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    client.app.state.wait_for_approval_workers()
    content = registry.record_message.call_args.kwargs["content"]
    assert "the task completed" not in content
    assert f"opened the link {url}" in content
    assert "step 2 make_pdf did not run (disk full)" in content


def test_approve_returns_at_once_and_reports_completion_over_sse(monkeypatch, tmp_path):
    import threading
    import time

    from src.ui.events import EventType, get_event_bus

    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    gate = threading.Event()
    started = threading.Event()

    def slow_resume(task_id, actor="ui-user"):
        started.set()
        assert gate.wait(5)
        return types.SimpleNamespace(state=types.SimpleNamespace(value="COMPLETED"))

    awaiting = _awaiting(tool="make_docx")
    app = _make_sage_app(steps=[awaiting], approve_result=_make_approval(task_id="t-async"))
    app._state_store.list_task_steps.return_value = [awaiting]
    app._state_store.get_task.return_value.session_id = "s-1"
    app._supervisor.resume_task.side_effect = slow_resume
    registry = MagicMock()
    app.agent_registry = registry
    bus = get_event_bus()
    q = bus.subscribe()
    client = _make_client(app)
    try:
        t0 = time.time()
        r = client.post("/api/approval/r-1/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
        elapsed = time.time() - t0
        assert r.status_code == 200
        assert r.json()["task_state"] == "EXECUTING"
        assert elapsed < 2.0, f"approve waited {elapsed:.2f}s for the resume"
        assert started.wait(2.0)
        assert not registry.record_message.called
        events = []
        while not q.empty():
            events.append(q.get_nowait())
        assert any(e["event_type"] == EventType.TASK_STARTED and e["task_id"] == "t-async" for e in events)
        gate.set()
        client.app.state.wait_for_approval_workers()
        assert registry.record_message.called
        terminal = []
        deadline = time.time() + 2
        while time.time() < deadline:
            while not q.empty():
                terminal.append(q.get_nowait())
            if any(e["event_type"] in (EventType.TASK_COMPLETED, EventType.TASK_FAILED) for e in terminal):
                break
            time.sleep(0.02)
        assert any(e["event_type"] == EventType.TASK_COMPLETED and e["task_id"] == "t-async" for e in terminal)
    finally:
        gate.set()
        bus.unsubscribe(q)


def test_step_progress_reaches_the_event_bus_with_the_task_id():
    from src.manager.supervisor import Supervisor
    from src.ui.events import EventType, get_event_bus

    sup = Supervisor.__new__(Supervisor)
    sup._store = MagicMock()
    sup._store.list_checkpoints.return_value = []
    sup._notifications = None
    bus = get_event_bus()
    q = bus.subscribe()
    try:
        sup._emit_step_progress("t-step", 2, "started", "Writing section 2 of 4", tool_name="generate_file")
        sup._emit_step_progress("t-step", 2, "completed", "Saved the file", tool_name="generate_file")
        sup._emit_step_progress("t-step", 3, "awaiting_approval", "Waiting for approval", tool_name="make_docx")
        events = []
        while not q.empty():
            events.append(q.get_nowait())
    finally:
        bus.unsubscribe(q)
    pairs = [(e["event_type"], e["task_id"], e["status"]) for e in events]
    assert (EventType.STEP_STARTED, "t-step", "started") in pairs
    assert (EventType.STEP_COMPLETED, "t-step", "completed") in pairs
    assert (EventType.TASK_UPDATED, "t-step", "AWAITING_APPROVAL") in pairs
    started = next(e for e in events if e["event_type"] == EventType.STEP_STARTED)
    assert started["message"] == "Writing section 2 of 4"
    assert started["metadata"]["step_index"] == 2 and started["metadata"]["tool"] == "generate_file"


def test_active_tasks_endpoint_rebuilds_running_task_from_stored_state():
    task = types.SimpleNamespace(task_id="t-live", session_id="s-9", state=types.SimpleNamespace(value="EXECUTING"), created_at="2026-12-27T10:00:00Z")
    done_step = types.SimpleNamespace(step_index=1, tool_name="search", action_name="search", state=types.SimpleNamespace(value="COMPLETED"))
    running = types.SimpleNamespace(step_index=2, tool_name="make_docx", action_name="make_docx", state=types.SimpleNamespace(value="AWAITING_APPROVAL"))
    checkpoint = types.SimpleNamespace(snapshot={"detail": "Saving the document"})
    app = _make_sage_app()
    app._state_store.list_tasks.return_value = [task]
    app._state_store.list_task_steps.return_value = [done_step, running]
    app._state_store.list_checkpoints.return_value = [checkpoint]
    client = _make_client(app)
    r = client.get("/api/tasks/active", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    tasks = r.json()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["task_id"] == "t-live"
    assert tasks[0]["session_id"] == "s-9"
    assert tasks[0]["step"] == "Saving the document"
    assert [s["state"] for s in tasks[0]["steps"]] == ["COMPLETED", "AWAITING_APPROVAL"]


def test_unattended_available_when_runtime_exposes_conn_only():
    """Runtime keeps its SQLite handle as `_conn`; /api/unattended must find it."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    app = types.SimpleNamespace(_conn=conn)
    client = _make_client(app)
    r = client.get("/api/unattended", headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert "running" in r.json()


def test_desktop_control_approval_card_and_approve_resumes_worker():
    from types import SimpleNamespace
    from src.ui.routes import pending_desktop_control_approval

    rec = _make_approval(request_id="r-ctrl")
    calls = []
    worker = SimpleNamespace(
        pending_approval=lambda: {"approval_id": "r-ctrl", "control": "launch: Calculator"},
        approve_pending=lambda request_id, decision: calls.append((request_id, decision)) or True,
    )
    app = _make_sage_app(approvals=[rec])
    app._desktop_control_worker = worker
    app._approval_store.get_request.return_value = rec

    payload = pending_desktop_control_approval(app)
    assert payload is not None
    assert payload["request_id"] == "r-ctrl"
    assert payload["desktop_control"] is True

    client = _make_client(app)
    r = client.post("/api/approval/r-ctrl/approve", json={"actor": "tester"}, headers={"X-SAGE-Token": TOKEN})
    assert r.status_code == 200
    assert calls == [("r-ctrl", "approve")]
    app._approval_store.approve_request.assert_not_called()
