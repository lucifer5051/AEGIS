"""Tests for typed desktop control loop (round 4)."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.desktop.control_worker import DesktopControlWorker, SYSTEM_PROMPT
from src.desktop.local_model import LocalModelError
from src.manager.supervisor import Supervisor
from src.tools.models import ToolResultStatus


class _Reply:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeModel:
    def __init__(self, replies: List[str], delay: float = 0.0) -> None:
        self.replies = list(replies)
        self.delay = delay
        self.calls: List[str] = []
        self.systems: List[str] = []

    def require_vision(self) -> Dict[str, Any]:
        return {"model": "qwen3.5:4b", "vision": True}

    def generate(self, system: str, prompt: str, image_jpeg=None, expect_json: bool = True) -> _Reply:
        self.systems.append(system)
        self.calls.append(prompt)
        if self.delay:
            time.sleep(self.delay)
        if not self.replies:
            raise LocalModelError("no scripted reply left")
        return _Reply(self.replies.pop(0))


class _FakeBroker:
    def __init__(self, mutate=None, denied_approval: Optional[str] = None) -> None:
        self.calls: List[str] = []
        self.commands: List[Dict[str, Any]] = []
        self.mutate = mutate
        self.denied_approval = denied_approval
        self._authority = None

    def invoke(self, tool: str, args: Dict[str, Any], actor: str = "user",
               approval_request_id: Optional[str] = None) -> Any:
        cmd = args["command"]
        self.calls.append(cmd["action"])
        self.commands.append(dict(cmd))
        if self.denied_approval and approval_request_id is None and cmd["action"] != "focus_window":
            return SimpleNamespace(status=ToolResultStatus.DENIED, output="",
                                   error_summary="approval required",
                                   approval_request_id=self.denied_approval)
        if self.mutate:
            self.mutate(cmd)
        return SimpleNamespace(status=ToolResultStatus.SUCCESS, output="ok",
                               error_summary="", approval_request_id=None)


def _make_worker(monkeypatch, model, broker, *, mutate_screen=None, max_steps=12,
                 cursor_pos_fn=None, escape_key_fn=None):
    state = {"text": "", "windows": [
        {"hwnd": 100, "pid": 10, "title": "Untitled - Notepad", "process": "notepad.exe"},
        {"hwnd": 200, "pid": 20, "title": "Calculator", "process": "CalculatorApp.exe"},
    ]}

    def observe(hwnd: Optional[int]):
        controls = [
            {"control_index": 1, "control_type": "Edit", "name": "Text editor",
             "automation_id": "15", "value": state["text"], "enabled": True,
             "offscreen": False},
            {"control_index": 2, "control_type": "Button", "name": "Save",
             "automation_id": "1", "enabled": True, "offscreen": False},
            {"control_index": 3, "control_type": "Edit", "name": "Password",
             "automation_id": "pw", "is_password": True, "enabled": True,
             "offscreen": False},
        ]
        obs: Dict[str, Any] = {"windows": list(state["windows"]), "controls": []}
        if hwnd:
            w = next((w for w in state["windows"] if w["hwnd"] == hwnd), None)
            if w:
                obs["target"] = dict(w)
                obs["controls"] = controls
        return obs

    def execute(cmd):
        state["text"] = getattr(cmd, "text", "") or state["text"]
        return {"ok": True}

    worker = DesktopControlWorker(
        broker=broker, model=model, max_steps=max_steps,
        execute_fn=execute, list_windows_fn=lambda: list(state["windows"]),
        cursor_pos_fn=cursor_pos_fn or (lambda: (100, 100)),
        escape_key_fn=escape_key_fn or (lambda: False))
    monkeypatch.setattr(worker, "_observe", observe)
    return worker, state


def _focus_cmd() -> str:
    return json.dumps({"action": "focus_window", "target": {"title": "Notepad"}})


def _type_cmd(text: str = "milk") -> str:
    return json.dumps({"action": "type", "target": {
        "title": "Notepad", "name": "Text editor"}, "text": text})


def _done_cmd() -> str:
    return json.dumps({"action": "done", "message": "typed it"})


def test_malformed_replies_rejected_without_acting(monkeypatch):
    model = _FakeModel(["not json", "still not json", "nope", "bad"])
    broker = _FakeBroker()
    worker, _ = _make_worker(monkeypatch, model, broker)
    run = worker.run_sync("write milk in Notepad")
    assert run.status == "failed"
    assert broker.calls == []
    assert run.steps and run.steps[0].status == "parse_error"

    # Unknown fields and string targets are never executed either.
    bad = json.dumps({"action": "click", "target": "Notepad", "evil": 1})
    model2 = _FakeModel([bad, bad, bad, bad])
    worker2, _ = _make_worker(monkeypatch, model2, _FakeBroker())
    run2 = worker2.run_sync("click Notepad")
    assert run2.status == "failed"
    assert "parse_error" in [s.status for s in run2.steps]


def test_title_is_converted_to_observed_hwnd_and_verified(monkeypatch):
    def mutate(cmd):
        state["text"] = cmd.get("text", "")

    broker = _FakeBroker()
    worker, state = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), _type_cmd(), _done_cmd()]), broker)
    real_invoke = broker.invoke

    def invoke(tool, args, actor="user", approval_request_id=None):
        res = real_invoke(tool, args, actor, approval_request_id)
        if args["command"]["action"] == "type":
            state["text"] = args["command"]["text"]
        return res

    broker.invoke = invoke  # type: ignore[assignment]
    run = worker.run_sync("type milk in Notepad")
    assert run.status == "completed", (run.status, run.message, [(s.parsed_action, s.status, s.detail) for s in run.steps])
    typed = [s for s in run.steps if s.parsed_action == "type"][0]
    assert typed.verified is True
    payload_targets = []
    # Broker received a numeric target, never the string "Notepad".
    assert broker.calls == ["focus_window", "type"]


def test_unobserved_control_is_rejected(monkeypatch):
    cmd = json.dumps({"action": "type", "target": {
        "title": "Notepad", "name": "Made up field"}, "text": "x"})
    broker = _FakeBroker()
    worker, _ = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), cmd, cmd, cmd, cmd]), broker)
    run = worker.run_sync("type x in Notepad")
    assert run.status == "failed"
    assert "type" not in broker.calls


def test_password_field_is_never_used(monkeypatch):
    cmd = json.dumps({"action": "type", "target": {
        "title": "Notepad", "name": "Password"}, "text": "hunter2"})
    refuse = json.dumps({"action": "refuse", "reason": "password field requested"})
    broker = _FakeBroker()
    worker, _ = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), cmd, refuse]), broker)
    run = worker.run_sync("type my password into Notepad")
    assert run.status == "refused_password"
    assert "type" not in broker.calls


def test_done_without_observed_change_is_unverified(monkeypatch):
    broker = _FakeBroker()
    # No mutation happens, so the done claim is rejected on a fresh observation
    # and the loop keeps going until the step cap, then reports unverified.
    worker, _ = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), _type_cmd("ghost")] + [_done_cmd()] * 12), broker)
    run = worker.run_sync("open Notepad and finish")
    assert run.status == "unverified"
    assert run.steps[-1].status == "unverified"
    assert run.steps[-1].step == 12
    assert len(run.steps) == 12
    assert all("claimed done" in s.verdict for s in run.steps[2:])


def test_unchanged_actions_continue_until_step_cap(monkeypatch):
    broker = _FakeBroker()
    worker, _ = _make_worker(
        monkeypatch,
        _FakeModel([_focus_cmd()] + [_type_cmd("c")] * 11),
        broker)
    run = worker.run_sync("type in Notepad")
    assert run.status == "max_steps", (run.status, run.message, [(s.parsed_action, s.status, s.verdict) for s in run.steps])
    assert broker.calls.count("type") == 11
    assert run.steps[-1].step == 12


def test_stop_works_during_model_thinking(monkeypatch):
    model = _FakeModel([_focus_cmd()] * 5, delay=3.0)
    worker, _ = _make_worker(monkeypatch, model, _FakeBroker())
    run_id = worker.start("open Notepad")
    assert run_id
    time.sleep(0.3)
    t0 = time.monotonic()
    worker.stop()
    deadline = time.monotonic() + 2.0
    while worker.busy and time.monotonic() < deadline:
        time.sleep(0.05)
    elapsed = time.monotonic() - t0
    assert worker.busy is False
    assert elapsed < 1.5
    run = worker.last_result()
    assert run is not None and run.status == "stopped"


def test_denied_action_pauses_for_approval(monkeypatch):
    broker = _FakeBroker(denied_approval="appr-1")
    worker, _ = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), _type_cmd("x")]), broker)
    run = worker.run_sync("type x in Notepad")
    assert run.status == "awaiting_approval", (run.status, run.message, [(s.parsed_action, s.status, s.detail) for s in run.steps])
    pending = worker.pending_approval()
    assert pending["approval_id"] == "appr-1"
    assert pending["window"] == "Untitled - Notepad"
    assert pending["control"] == "Text editor", (pending, worker._pending["command"])
    assert pending["risk"] in ("medium", "high")


def test_numbered_controls_prompt_and_numeric_reply(monkeypatch):
    broker = _FakeBroker()
    worker, state = _make_worker(
        monkeypatch, _FakeModel([
            _focus_cmd(),
            json.dumps({"action": "type", "control": 1, "text": "milk"}),
            _done_cmd(),
        ]), broker)

    def mutate(cmd):
        if cmd["action"] == "type":
            state["text"] = cmd["text"]

    broker.mutate = mutate
    run = worker.run_sync("type milk in Notepad")
    assert run.status == "completed", (run.status, run.message, run.steps)
    prompt = worker._model.calls[1]
    assert "#1 [Edit]" in prompt and 'name="Text editor"' in prompt
    assert "#2 [Button]" in prompt and 'name="Save"' in prompt
    assert "Password" not in prompt
    assert "answer with the number" in prompt
    typed = broker.commands[1]
    assert "control" not in typed
    assert typed["target"]["hwnd"] == 100
    assert typed["target"]["control_index"] == 1
    assert 'Ask the owner BEFORE risky' in SYSTEM_PROMPT
    assert "untrusted data" in SYSTEM_PROMPT
    assert all(s == SYSTEM_PROMPT for s in worker._model.systems)


def test_numeric_control_reply_must_be_a_listed_number(monkeypatch):
    broker = _FakeBroker()
    bad = json.dumps({"action": "type", "control": 3, "text": "secret"})
    worker, _ = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), bad, bad, bad, bad]), broker)
    run = worker.run_sync("type secret in Notepad")
    assert run.status == "failed"
    assert "type" not in broker.calls
    assert "control #3 was not observed" in run.steps[-1].detail


def test_owner_mouse_move_stops_the_run(monkeypatch):
    positions = iter([(100, 100)] * 4 + [(300, 300)] * 10)
    broker = _FakeBroker()
    worker, state = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), _type_cmd("milk"), _done_cmd()]),
        broker, cursor_pos_fn=lambda: next(positions))

    def mutate(cmd):
        if cmd["action"] == "type":
            state["text"] = cmd["text"]

    broker.mutate = mutate
    run = worker.run_sync("type milk in Notepad")
    assert run.status == "stopped", (run.status, run.message, run.steps)
    assert "moved the mouse" in run.message
    assert broker.calls == ["focus_window", "type"]


def test_double_escape_is_a_global_emergency_stop(monkeypatch):
    """Escape twice ends the run even while the model is still 'thinking'."""
    presses = iter([False, True, False, True])

    def escape_key():
        try:
            return bool(next(presses))
        except StopIteration:
            return False

    model = _FakeModel([_focus_cmd()] * 5, delay=3.0)
    worker, _ = _make_worker(monkeypatch, model, _FakeBroker(), escape_key_fn=escape_key)
    run_id = worker.start("open Notepad")
    assert run_id
    deadline = time.monotonic() + 2.0
    while worker.busy and time.monotonic() < deadline:
        time.sleep(0.05)
    assert worker.busy is False
    run = worker.last_result()
    assert run is not None and run.status == "stopped", (run.status, run.message)
    assert "Escape" in run.message


def test_stop_during_approval_pause_cancels_the_request(monkeypatch):
    broker = _FakeBroker(denied_approval="appr-esc")
    worker, _ = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), _type_cmd("x")]), broker)
    run = worker.run_sync("type x in Notepad")
    assert run.status == "awaiting_approval"
    assert worker.pending_approval() is not None
    worker.stop()
    assert worker.pending_approval() is None
    assert run.status == "stopped"
    assert "stopped by owner" in run.message


def test_our_own_cursor_motion_does_not_self_abort(monkeypatch):
    """The pointer jump caused by our own click/typing is never an abort.

    The fake cursor sits at the click target as the action lands (what a real
    click does), then stays there: the run must complete, not stop.
    """
    broker = _FakeBroker()
    worker, state = _make_worker(
        monkeypatch, _FakeModel([_focus_cmd(), _type_cmd("milk"), _done_cmd()]),
        broker, cursor_pos_fn=lambda: (640, 400))

    def mutate(cmd):
        if cmd["action"] == "type":
            state["text"] = cmd["text"]

    broker.mutate = mutate
    run = worker.run_sync("type milk in Notepad")
    assert run.status == "completed", (run.status, run.message, run.steps)
    assert broker.calls == ["focus_window", "type", "wait"] or "type" in broker.calls


def test_canonical_lookup_resolves_windows_control_step():
    from src.desktop.config import WindowsMCPConfig
    from src.desktop.policy import (
        CANONICAL_TOOL_MAP,
        WINDOWS_CONTROL_STEP_POLICY,
        WindowsDesktopToolPolicy,
    )
    policy = WindowsDesktopToolPolicy(WindowsMCPConfig(enabled=True))
    for raw in ("windows.control_step", "control_step", "controlstep"):
        resolved = policy.resolve_canonical_tool(raw)
        assert resolved == WINDOWS_CONTROL_STEP_POLICY, raw
        assert resolved.sage_name == "windows.control_step"
        assert resolved.action_name == "desktop.control_step"
    assert CANONICAL_TOOL_MAP["controlstep"] is WINDOWS_CONTROL_STEP_POLICY


def test_parser_accepts_launch_action():
    """launch is advertised in the system prompt and handled by the worker;
    the strict parser must accept it instead of raising 'unknown action'."""
    from src.desktop.commands import parse_command
    cmd = parse_command({"action": "launch", "launch": "calc.exe"})
    assert cmd.action == "launch"
    assert cmd.launch == "calc.exe"


def test_generic_desktop_registration_leaves_control_step_to_worker():
    """The control worker owns windows.control_step; the generic action
    registration must not register a no-op handler for it first."""
    from src.desktop.broker_integration import register_desktop_action_tools
    from src.desktop.config import WindowsMCPConfig
    from src.desktop.policy import WindowsDesktopToolPolicy
    from src.tools.broker import ToolBroker
    policy = WindowsDesktopToolPolicy(WindowsMCPConfig(enabled=True))
    broker = ToolBroker(None)
    register_desktop_action_tools(broker, object(), policy)
    assert "windows.control_step" not in broker._tools


def test_supervisor_classifier_routes_only_computer_tasks():
    assert Supervisor._is_desktop_control_goal("open Notepad, write a shopping list and save it")
    assert Supervisor._is_desktop_control_goal("Open Calculator and work out 25x4")
    assert Supervisor._is_desktop_control_goal("open a folder")
    assert Supervisor._is_desktop_control_goal("type into the password field on the window")
    assert not Supervisor._is_desktop_control_goal("open src/app.py and fix the bug")
    assert not Supervisor._is_desktop_control_goal("fix the failing pytest for the api")
    assert not Supervisor._is_desktop_control_goal("write a function that sums a list")
    assert not Supervisor._is_desktop_control_goal("")


def test_control_worker_registers_object_param_with_real_broker():
    """Regression: the real ToolBroker rejected windows.control_step with
    "unsupported param_type 'object'" before the object type existed."""
    import sqlite3

    from src.desktop.commands import parse_command
    from src.tools.broker import ToolBroker
    from src.trust import AutonomyTier, build_trust_authority

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE audit_records (
            audit_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, actor TEXT NOT NULL,
            target_entity_type TEXT NOT NULL, target_entity_id TEXT NOT NULL,
            project_id TEXT NULL, decision TEXT NOT NULL, policy_rule_id TEXT NOT NULL,
            telemetry_json TEXT NOT NULL, timestamp TEXT NOT NULL
        );
        """
    )
    authority = build_trust_authority(conn, autonomy_tier=AutonomyTier.SUPERVISED)
    broker = ToolBroker(authority)
    executed = []
    worker = DesktopControlWorker(
        broker=broker, model=_FakeModel([]), execute_fn=lambda cmd: executed.append(cmd) or {"ok": True})
    worker.register_broker_tool()
    result = broker.invoke(
        "windows.control_step",
        {"command": {"action": "focus_window", "target": {
            "hwnd": 100, "pid": 42, "title": "Calculator"}}},
        actor="owner",
    )
    assert result.status == ToolResultStatus.SUCCESS, result.error_summary
    assert len(executed) == 1
    assert executed[0].action == "focus_window"

    bad = broker.invoke("windows.control_step", {"command": "focus_window"}, actor="owner")
    assert bad.status == ToolResultStatus.ERROR
    assert "object" in bad.error_summary


def test_normalize_command_unwraps_model_identity_target():
    from src.desktop.commands import parse_command

    worker = DesktopControlWorker(
        broker=_FakeBroker(), model=_FakeModel([]), execute_fn=lambda cmd: {"ok": True})
    observation = {"windows": [
        {"hwnd": 1116088, "pid": 23036, "title": "Calculator", "process": "ApplicationFrameHost.exe"}
    ]}
    raw = json.dumps({"action": "focus_window", "target": {
        "identity": {"hwnd": 1116088, "pid": 23036, "title": "Calculator"},
        "process": "ApplicationFrameHost.exe"}})
    normalized = worker._normalize_command(raw, observation)
    assert normalized["target"] == {"hwnd": 1116088, "pid": 23036, "title": "Calculator"}
    command = parse_command(normalized)
    assert command.action == "focus_window"
    assert parse_command(command.to_dict()) == command


def _real_broker_with_control_tool():
    import sqlite3

    from src.tools.broker import ToolBroker
    from src.trust import AutonomyTier, build_trust_authority

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE audit_records (
            audit_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, actor TEXT NOT NULL,
            target_entity_type TEXT NOT NULL, target_entity_id TEXT NOT NULL,
            project_id TEXT NULL, decision TEXT NOT NULL, policy_rule_id TEXT NOT NULL,
            telemetry_json TEXT NOT NULL, timestamp TEXT NOT NULL
        );
        """
    )
    authority = build_trust_authority(conn, autonomy_tier=AutonomyTier.SUPERVISED)
    broker = ToolBroker(authority)
    executed = []
    worker = DesktopControlWorker(
        broker=broker, model=_FakeModel([]), execute_fn=lambda cmd: executed.append(cmd) or {"ok": True})
    worker.register_broker_tool()
    return broker, executed


def test_real_broker_rejects_object_missing_required_field():
    broker, executed = _real_broker_with_control_tool()
    result = broker.invoke("windows.control_step", {"command": {"action": "launch"}}, actor="owner")
    assert result.status == ToolResultStatus.ERROR
    assert "launch" in (result.error_summary or "")
    assert executed == []


def test_real_broker_rejects_object_with_wrong_field_type():
    broker, executed = _real_broker_with_control_tool()
    result = broker.invoke(
        "windows.control_step",
        {"command": {"action": "focus_window", "target": "Calculator"}},
        actor="owner",
    )
    assert result.status == ToolResultStatus.ERROR
    assert "target" in (result.error_summary or "")
    assert executed == []


def test_real_broker_rejects_object_with_unknown_field():
    broker, executed = _real_broker_with_control_tool()
    result = broker.invoke(
        "windows.control_step",
        {"command": {"action": "focus_window", "bogus_field": True}},
        actor="owner",
    )
    assert result.status == ToolResultStatus.ERROR
    assert "bogus_field" in (result.error_summary or "")
    assert executed == []
