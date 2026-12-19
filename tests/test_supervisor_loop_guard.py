"""Integration tests for loop_guard wired into Supervisor._execute_step (Round 7)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

from src.manager.models import StepState
from src.manager.supervisor import Supervisor
from src.tools.models import ToolResultStatus


class _FakeStore:
    def __init__(self) -> None:
        self.checkpoints: List[Dict[str, Any]] = []
        self.transitions: List[Dict[str, Any]] = []
        self.steps: Dict[str, Any] = {}

    def register_step(self, step: Any) -> None:
        self.steps[step.step_id] = step

    def list_checkpoints(self, task_id: str) -> List[Dict[str, Any]]:
        return [c for c in self.checkpoints if c["task_id"] == task_id]

    def create_checkpoint(self, **kwargs: Any) -> Dict[str, Any]:
        self.checkpoints.append(kwargs)
        return kwargs

    def transition_step_state(self, step_id: str, state: StepState, result_summary: str = "") -> Any:
        orig = self.steps.get(step_id)
        rec = SimpleNamespace(
            step_id=step_id,
            state=state,
            result_summary=result_summary,
            tool_name=getattr(orig, "tool_name", None),
            arguments=getattr(orig, "arguments", {}),
            step_index=getattr(orig, "step_index", 0),
        )
        self.transitions.append({"step_id": step_id, "state": state, "result_summary": result_summary})
        return rec


class _FakeBroker:
    def __init__(self, outputs: List[str]) -> None:
        self.calls: List[tuple[str, Dict[str, Any]]] = []
        self._outputs = list(outputs)

    def invoke(self, tool_name: str, args: Dict[str, Any], **kwargs: Any) -> Any:
        self.calls.append((tool_name, dict(args)))
        out = self._outputs.pop(0) if self._outputs else "{}"
        return SimpleNamespace(
            status=ToolResultStatus.SUCCESS,
            output=out,
            error_summary=None,
            approval_request_id=None,
        )


def _make_supervisor(outputs: List[str]) -> tuple[Supervisor, _FakeStore, _FakeBroker]:
    sup = object.__new__(Supervisor)
    store = _FakeStore()
    broker = _FakeBroker(outputs)
    sup._store = store
    sup._tools = broker
    sup._authority = None
    sup._get_pending_approval_checkpoint = lambda task_id, step_id: None
    sup._step_binding_hash = lambda *a, **k: "hash"
    sup._begin_goal_scope()
    return sup, store, broker


def test_supervisor_stops_reworded_repeated_research_query() -> None:
    sup, store, broker = _make_supervisor(["first result", "second result"])
    task = SimpleNamespace(task_id="t1", project_id="p1")
    step1 = SimpleNamespace(
        step_id="s1", step_index=1, action_name="research", tool_name="research_query",
        arguments={"query": "the local LLM quantization tradeoffs"},
    )
    step2 = SimpleNamespace(
        step_id="s2", step_index=2, action_name="research", tool_name="research_query",
        arguments={"query": "quantization tradeoffs local llm"},
    )
    store.register_step(step1)
    store.register_step(step2)

    r1 = sup._execute_step(task, step1, actor="web-user")
    assert r1.state == StepState.COMPLETED
    assert len(broker.calls) == 1

    r2 = sup._execute_step(task, step2, actor="web-user")
    assert r2.state == StepState.FAILED
    assert "Loop detected" in r2.result_summary
    assert "Done:" in r2.result_summary
    assert "Failed:" in r2.result_summary
    # Broker must NOT have been called a second time
    assert len(broker.calls) == 1


def test_supervisor_caps_oversized_tool_result_with_disk_handle() -> None:
    huge = "A" * 5000
    sup, store, broker = _make_supervisor([huge])
    task = SimpleNamespace(task_id="t2", project_id="p1")
    step = SimpleNamespace(
        step_id="s1", step_index=1, action_name="read", tool_name="document.read",
        arguments={"path": "big.pdf"},
    )
    store.register_step(step)
    res = sup._execute_step(task, step, actor="web-user")
    assert res.state == StepState.COMPLETED
    assert "truncated; full output cached at" in res.result_summary
    assert len(res.result_summary) < 2300


def test_supervisor_rejects_missing_pdf_artifact_before_completing(tmp_path: Path) -> None:
    missing_pdf = tmp_path / "ghost.pdf"
    sup, store, broker = _make_supervisor([json.dumps({"path": str(missing_pdf)})])
    task = SimpleNamespace(task_id="t3", project_id="p1")
    step = SimpleNamespace(
        step_id="s1", step_index=1, action_name="write", tool_name="make_pdf",
        arguments={"path": str(missing_pdf)},
    )
    store.register_step(step)
    res = sup._execute_step(task, step, actor="web-user")
    assert res.state == StepState.FAILED
    assert "Artifact verification failed" in res.result_summary


def test_supervisor_selects_at_most_eight_tools_and_compacts_at_60pct() -> None:
    sup, _, _ = _make_supervisor([])
    catalog = {f"document.tool_{i}": object() for i in range(15)}
    chosen = sup._select_planner_tools("Summarize this PDF document", catalog)
    assert len(chosen) == 8

    assert sup._maybe_compact_observations("goal", ["short"], num_ctx=8192) is None
    big_obs = ["x" * 20000]
    note = sup._maybe_compact_observations("goal", big_obs, num_ctx=8192)
    assert note is not None
    assert set(note.keys()) == {"goal", "done", "pending", "facts", "files"}
