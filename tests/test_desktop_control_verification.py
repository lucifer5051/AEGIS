"""Round 10: desktop control loop verification, continuation and honest reporting."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from src.desktop.control_worker import DesktopControlWorker, expected_arithmetic_result
from src.tools.models import ToolResultStatus


class _Reply:
    def __init__(self, text: str) -> None:
        self.text = text
        self.model = "qwen3.5:4b"


class _FakeModel:
    def __init__(self, replies: List[str]) -> None:
        self.replies = list(replies)
        self.calls: List[str] = []

    def require_vision(self) -> Dict[str, Any]:
        return {"model": "qwen3.5:4b", "vision": True}

    def generate(self, system: str, prompt: str, image_jpeg=None, expect_json: bool = True) -> _Reply:
        self.calls.append(prompt)
        if not self.replies:
            return _Reply(json.dumps({"action": "ask", "message": "no reply left"}))
        return _Reply(self.replies.pop(0))


class _FakeBroker:
    def __init__(self, on_click=None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.on_click = on_click

    def invoke(self, tool: str, args: Dict[str, Any], actor: str = "user",
               approval_request_id: Optional[str] = None) -> Any:
        cmd = args["command"]
        self.calls.append(dict(cmd))
        if cmd["action"] == "click" and self.on_click:
            self.on_click(cmd)
        return SimpleNamespace(status=ToolResultStatus.SUCCESS, output="ok",
                               error_summary="", approval_request_id=None)


def _worker(monkeypatch, model, broker, *, execute_fn=None, list_windows_fn=None,
            max_steps: int = 12):
    worker = DesktopControlWorker(
        broker=broker, model=model, max_steps=max_steps,
        execute_fn=execute_fn or (lambda cmd: {"ok": True}),
        list_windows_fn=list_windows_fn or (lambda: []),
        cursor_pos_fn=lambda: (100, 100),
        escape_key_fn=lambda: False,
    )
    return worker


def _opening_observation(monkeypatch, state: Dict[str, Any]):
    """Observe like the real worker: controls only for the observed hwnd."""
    seen_hwnds: List[Optional[int]] = []

    def observe(hwnd: Optional[int]):
        seen_hwnds.append(hwnd)
        obs: Dict[str, Any] = {"windows": list(state["windows"]), "controls": []}
        w = next((w for w in state["windows"] if w["hwnd"] == hwnd), None)
        if w:
            obs["target"] = dict(w)
            obs["controls"] = [dict(c) for c in state["controls"]]
        return obs

    monkeypatch.setattr(worker_ref[0], "_observe", observe)
    return seen_hwnds


worker_ref: List[Any] = [None]


def test_expected_arithmetic_result_is_general_and_app_agnostic():
    assert expected_arithmetic_result("Open Calculator and add 12 and 30") == "42"
    assert expected_arithmetic_result("what is 12 plus 30") == "42"
    assert expected_arithmetic_result("sum of 5 and 7") == "12"
    assert expected_arithmetic_result("subtract 4 from 10") == "6"
    assert expected_arithmetic_result("multiply 7 by 8") == "56"
    assert expected_arithmetic_result("divide 20 by 4") == "5"
    assert expected_arithmetic_result("open Notepad and type hello") is None
    assert expected_arithmetic_result("rename the file") is None


def test_done_rejected_until_fresh_observation_shows_expected_result(monkeypatch):
    state: Dict[str, Any] = {
        "windows": [{"hwnd": 200, "pid": 20, "title": "Calculator", "process": "CalculatorApp.exe"}],
        "controls": [
            {"control_index": 1, "control_type": "Button", "name": "One", "enabled": True, "offscreen": False},
            {"control_index": 2, "control_type": "Text", "name": "Display is 0", "enabled": True, "offscreen": False},
        ],
        "display": "0",
    }

    def on_click(cmd):
        state["display"] = "1" if cmd["target"].get("control_index") == 1 else "12"
        state["controls"][1]["name"] = f"Display is {state['display']}"

    state["controls"].append(
        {"control_index": 3, "control_type": "Button", "name": "Two", "enabled": True, "offscreen": False})
    broker = _FakeBroker(on_click=on_click)
    model = _FakeModel([
        json.dumps({"action": "focus_window", "target": {"title": "Calculator"}}),
        json.dumps({"action": "click", "control": 1}),
        json.dumps({"action": "done", "message": "finished"}),
        json.dumps({"action": "click", "control": 3}),
        json.dumps({"action": "done", "message": "finished now"}),
    ])
    worker = _worker(monkeypatch, model, broker)
    worker_ref[0] = worker
    _opening_observation(monkeypatch, state)
    run = worker.run_sync("open Calculator and add 5 and 7")
    # The first done is rejected because the screen showed 1, not the expected 12;
    # the second done is accepted only after a fresh observation shows 12.
    assert run.status == "completed", (run.status, run.message, [(s.verdict, s.detail) for s in run.steps])
    assert run.steps[2].status == "unverified"
    assert "12" in run.steps[2].detail
    assert run.steps[4].status == "executed"
    assert "12" in run.steps[4].detail or "12" in run.steps[4].verdict


def test_done_rejected_when_expected_result_never_shown(monkeypatch):
    state: Dict[str, Any] = {
        "windows": [{"hwnd": 200, "pid": 20, "title": "Calculator", "process": "CalculatorApp.exe"}],
        "controls": [
            {"control_index": 1, "control_type": "Text", "name": "Display is 0", "enabled": True, "offscreen": False},
        ],
    }
    broker = _FakeBroker()
    model = _FakeModel([json.dumps({"action": "done", "message": "all done"})] * 12)
    worker = _worker(monkeypatch, model, broker)
    worker_ref[0] = worker
    _opening_observation(monkeypatch, state)
    run = worker.run_sync("open Calculator and add 12 and 30")
    assert run.status == "unverified", (run.status, run.message)
    assert len(run.steps) == 12
    assert run.steps[-1].step == 12
    assert all(s.status == "unverified" for s in run.steps)
    assert all("42" in s.detail for s in run.steps)


def test_ask_does_not_end_the_loop_early(monkeypatch):
    state: Dict[str, Any] = {
        "windows": [{"hwnd": 200, "pid": 20, "title": "Calculator", "process": "CalculatorApp.exe"}],
        "controls": [
            {"control_index": 1, "control_type": "Button", "name": "Equals", "enabled": True, "offscreen": False},
            {"control_index": 2, "control_type": "Text", "name": "Display is 9", "enabled": True, "offscreen": False},
        ],
    }

    def on_click(cmd):
        state["controls"][1]["name"] = "Display is 12"

    broker = _FakeBroker(on_click=on_click)
    model = _FakeModel([
        json.dumps({"action": "focus_window", "target": {"title": "Calculator"}}),
        json.dumps({"action": "ask", "message": "Which control should I press?"}),
        json.dumps({"action": "click", "control": 1}),
        json.dumps({"action": "done", "message": "result is shown"}),
    ])
    worker = _worker(monkeypatch, model, broker)
    worker_ref[0] = worker
    _opening_observation(monkeypatch, state)
    run = worker.run_sync("add 6 and 6")
    assert run.status == "completed", (run.status, run.message, [(s.parsed_action, s.status) for s in run.steps])
    assert run.steps[1].status == "needs_input"
    assert len(run.steps) == 4


def test_launch_waits_for_new_window_and_observes_it(monkeypatch):
    state: Dict[str, Any] = {
        "windows": [{"hwnd": 100, "pid": 10, "title": "Desktop", "process": "explorer.exe"}],
        "polls": 0,
        "controls": [
            {"control_index": 1, "control_type": "Button", "name": "Seven", "enabled": True, "offscreen": False},
            {"control_index": 2, "control_type": "Text", "name": "Display is 7", "enabled": True, "offscreen": False},
        ],
    }

    def list_windows():
        state["polls"] += 1
        if state["polls"] >= 2 and len(state["windows"]) == 1:
            state["windows"].append(
                {"hwnd": 300, "pid": 30, "title": "Some App", "process": "SomeApp.exe"})
        return list(state["windows"])

    broker = _FakeBroker()
    model = _FakeModel([json.dumps({"action": "launch", "launch": " Calculator "})])
    worker = _worker(monkeypatch, model, broker, list_windows_fn=list_windows, max_steps=2)
    worker_ref[0] = worker
    seen = _opening_observation(monkeypatch, state)
    run = worker.run_sync("open Calculator and add 3 and 4")
    # Launch is verified by the new window appearing, and the next observation
    # targets that new window so its controls are visible to the model.
    assert run.steps[0].status == "executed"
    assert run.steps[0].changed is True
    assert "new window appeared" in run.steps[0].detail
    assert 300 in seen
    # The loop continued to the cap instead of ending the moment the app opened.
    assert run.status == "max_steps", (run.status, run.message)
