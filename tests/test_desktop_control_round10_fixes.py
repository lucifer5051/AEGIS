"""Round 10 regressions: command serialization, nested model output, approved failure."""
from __future__ import annotations

import json
from types import SimpleNamespace

from src.desktop.commands import parse_command
from src.tools.models import ToolResultStatus
from test_desktop_control_loop import _FakeBroker, _FakeModel, _make_worker


def test_command_to_dict_keys_round_trips_as_combo_string():
    parsed = parse_command({
        "action": "key",
        "target": {"hwnd": 100, "pid": 10, "title": "Untitled - Notepad", "control_index": 1},
        "keys": "ctrl+s",
    })
    data = parsed.to_dict()
    assert data["keys"] == "ctrl+s"
    assert parse_command(data).keys == ("ctrl", "s")


def test_nested_command_object_is_unwrapped(monkeypatch):
    broker = _FakeBroker()
    worker, state = _make_worker(monkeypatch, _FakeModel([]), broker)
    observation = {
        "target": {"hwnd": 100, "pid": 10, "title": "Untitled - Notepad"},
        "windows": list(state["windows"]),
        "controls": [{"control_index": 1, "name": "Text editor", "control_type": "Edit",
                      "enabled": True, "offscreen": False}],
    }
    raw = json.dumps({"command": {"action": "type", "control": 1, "text": "hi"}})
    command = worker._normalize_command(raw, observation)
    assert command["action"] == "type"
    assert command["target"]["hwnd"] == 100
    assert command["target"]["control_index"] == 1


class _ApprovalStore:
    def __init__(self):
        self.approved = []

    def approve_request(self, approval_id, actor=None):
        self.approved.append(approval_id)


class _FailOnceAfterApprovalBroker(_FakeBroker):
    def __init__(self, approval_id):
        super().__init__()
        self.approval_id = approval_id
        self.approval_store = _ApprovalStore()
        self.failed_once = False

    def invoke(self, tool, args, actor="user", approval_request_id=None):
        cmd = args["command"]
        self.calls.append(cmd["action"])
        self.commands.append(dict(cmd))
        if cmd["action"] != "focus_window" and not self.failed_once:
            if approval_request_id is None:
                return SimpleNamespace(status=ToolResultStatus.DENIED, output="",
                                       error_summary="approval required",
                                       approval_request_id=self.approval_id)
            self.failed_once = True
            return SimpleNamespace(status=ToolResultStatus.ERROR, output="",
                                   error_summary="control is disabled",
                                   approval_request_id=None)
        if self.mutate:
            self.mutate(cmd)
        return SimpleNamespace(status=ToolResultStatus.SUCCESS, output="ok",
                               error_summary="", approval_request_id=None)


def test_failed_approved_action_continues_the_loop(monkeypatch):
    broker = _FailOnceAfterApprovalBroker("appr-2")
    model = _FakeModel([
        json.dumps({"action": "focus_window", "target": {"title": "Untitled - Notepad"}}),
        json.dumps({"action": "type", "control": 1, "text": "first"}),
        json.dumps({"action": "type", "control": 1, "text": "second"}),
    ])
    worker, state = _make_worker(monkeypatch, model, broker)

    def mutate(cmd):
        if cmd["action"] == "type":
            state["text"] = cmd["text"]

    broker.mutate = mutate
    run = worker.run_sync("type second in Notepad")
    assert run.status == "awaiting_approval"
    assert worker.approve_pending("appr-2", "approve")
    worker._thread.join(timeout=10)
    assert broker.approval_store.approved == ["appr-2"]
    assert broker.calls.count("type") == 3  # denied once, failed once, then the retry
    assert state["text"] == "second"
    failed_step = run.steps[1]
    assert failed_step.status == "failed"
    assert failed_step.verdict == "action failed"
    assert "control is disabled" in failed_step.detail
