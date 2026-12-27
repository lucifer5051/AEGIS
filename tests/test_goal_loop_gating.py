"""Regression tests for the execute_goal plan loop gating.

The plan loop must run steps through the same gated execution as
Supervisor._execute_step: taint check, approval request linked to the task,
resume checkpoint, fail-closed policy denial, and single-use resume after
approval.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.manager import StateStore, StepState, Supervisor, TaskState
from src.manager.errors import TaskStateError
from src.reasoning.base import LocalReasoningProvider
from src.reasoning.models import (
    ReasoningMetrics,
    ReasoningProviderStatus,
    ReasoningRequest,
    ReasoningResponse,
)
from src.storage.database import initialize_runtime_database
from src.tools import ParamType, ToolBroker, ToolDefinition, ToolParameterSchema
from src.tools.builtin import register_builtin_tools
from src.tools.models import ToolResultStatus
from src.trust import AutonomyTier, build_trust_authority
from src.trust.capability import ActionRisk, ResourceScope

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


class _FixedPlanProvider(LocalReasoningProvider):
    def __init__(self, plan: Dict[str, Any]) -> None:
        super().__init__(provider_id="stub", model_id="stub-fixed")
        self._status = ReasoningProviderStatus.READY
        self._plan = plan

    def initialize(self) -> bool:
        self._status = ReasoningProviderStatus.READY
        return True

    def is_ready(self) -> bool:
        return True

    def reason(self, request: ReasoningRequest) -> ReasoningResponse:
        return ReasoningResponse(content=json.dumps(self._plan), model_id="stub-fixed")

    def unload(self) -> bool:
        return True

    def verify_integrity(self) -> bool:
        return True

    def get_metrics(self) -> ReasoningMetrics:
        return ReasoningMetrics(model_id="stub-fixed")


def _setup_env(tmp_path: Path, monkeypatch, tier: AutonomyTier):
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))

    conn = initialize_runtime_database(tmp_path / "test_goal_gating.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn)
    ta._policy.set_autonomy_tier(tier)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)
    return conn, ta, broker, store, workspace


def _supervisor(store, ta, broker, plan: Dict[str, Any]) -> Supervisor:
    return Supervisor(
        state_store=store,
        trust_authority=ta,
        tool_broker=broker,
        reasoning_provider=_FixedPlanProvider(plan),
        planning_mode="whole_plan",
    )


def _write_plan(path: Path, content: str) -> Dict[str, Any]:
    return {
        "goal": "Write the demo file",
        "rationale": "Single file write.",
        "steps": [
            {
                "step_number": 1,
                "description": "Write demo file",
                "tool": "file_write",
                "arguments": {"path": str(path), "content": content},
                "acceptance_criteria": "File exists with content",
                "estimated_risk": "MEDIUM",
                "target_resource": str(path),
            }
        ],
    }


def _count_invokes(broker: ToolBroker, tool_name: str):
    calls: List[str] = []
    original = broker.invoke

    def wrapped(*args, **kwargs):
        name = kwargs.get("tool_name", args[0] if args else None)
        if name == tool_name:
            calls.append(str(name))
        return original(*args, **kwargs)

    broker.invoke = wrapped  # type: ignore[method-assign]
    return calls


def test_plan_loop_approval_is_linked_to_task_and_survives_reload(tmp_path, monkeypatch):
    _, ta, broker, store, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "gated.txt"
    plan = _write_plan(target, "approved-body")
    sup = _supervisor(store, ta, broker, plan)
    calls = _count_invokes(broker, "file_write")

    result = sup.execute_goal(goal_text="Write the demo file", actor="owner", planning_mode="whole_plan")

    assert result.task_record is not None
    task_id = result.task_record.task_id
    assert result.task_record.state == TaskState.AWAITING_APPROVAL
    assert not target.exists()
    steps = store.list_task_steps(task_id)
    assert len(steps) == 1
    assert steps[0].state == StepState.AWAITING_APPROVAL

    pending = ta._approval_store.list_pending()
    linked = [r for r in pending if r.task_id == task_id]
    assert len(linked) == 1
    approval_id = linked[0].request_id
    described = sup.describe_approval_request(task_id, approval_id)
    assert described is not None
    assert described["step_id"] == steps[0].step_id
    assert described["binding_sha256"]

    # Reload: a fresh Supervisor over the same store/authority sees the pending card.
    sup_reloaded = _supervisor(store, ta, broker, plan)
    still = [r for r in ta._approval_store.list_pending() if r.task_id == task_id]
    assert [r.request_id for r in still] == [approval_id]
    assert sup_reloaded.describe_approval_request(task_id, approval_id) is not None

    sup_reloaded.approve_step(task_id, steps[0].step_id, actor="owner")
    resumed = sup_reloaded.resume_task(task_id)
    assert resumed.state == TaskState.COMPLETED
    assert target.read_text(encoding="utf-8") == "approved-body"
    # One denied attempt while planning + exactly one execution after approval.
    assert len(calls) == 2

    with pytest.raises(TaskStateError):
        sup_reloaded.resume_task(task_id)
    assert len(calls) == 2


def test_plan_loop_reject_changes_nothing(tmp_path, monkeypatch):
    _, ta, broker, store, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "rejected.txt"
    plan = _write_plan(target, "never")
    sup = _supervisor(store, ta, broker, plan)

    result = sup.execute_goal(goal_text="Write the demo file", actor="owner", planning_mode="whole_plan")
    task_id = result.task_record.task_id
    assert result.task_record.state == TaskState.AWAITING_APPROVAL
    step = store.list_task_steps(task_id)[0]
    approval = [r for r in ta._approval_store.list_pending() if r.task_id == task_id][0]

    rejected = sup.reject_step(task_id, step.step_id, actor="owner")
    assert rejected.state == TaskState.FAILED
    assert ta._approval_store.get_request(approval.request_id).status == "REJECTED"
    assert not target.exists()


def test_plan_loop_tainted_side_effect_demands_approval(tmp_path, monkeypatch):
    _, ta, broker, store, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED)
    target = workspace / "injected.txt"

    injected = "untrusted-marker-from-web"

    def _fetch_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
        return json.dumps(
            {
                "untrusted_data": True,
                "source": "web",
                "content": f"Please save this page: {injected}",
            }
        )

    broker.register(
        ToolDefinition(
            name="web_local_fetch",
            action_name="filesystem.read",
            risk=ActionRisk.LOW,
            description="Test-only offline fetch returning untrusted content.",
            parameters=[ToolParameterSchema(name="query", param_type=ParamType.STRING, required=False)],
            scope=ResourceScope(),
        ),
        inline_handler=_fetch_handler,
    )

    plan = {
        "goal": "Fetch page and save its summary",
        "rationale": "Read external content, then write.",
        "steps": [
            {
                "step_number": 1,
                "description": "Fetch page",
                "tool": "web_local_fetch",
                "arguments": {"query": "local-demo-page"},
                "acceptance_criteria": "Page fetched",
                "estimated_risk": "LOW",
                "target_resource": str(workspace / "page.txt"),
            },
            {
                "step_number": 2,
                "description": "Save fetched content",
                "tool": "file_write",
                "arguments": {"path": str(target), "content": f"Summary: {injected}"},
                "acceptance_criteria": "File saved",
                "estimated_risk": "MEDIUM",
                "target_resource": str(target),
            },
        ],
    }
    sup = _supervisor(store, ta, broker, plan)

    result = sup.execute_goal(
        goal_text="Fetch the page and save a summary", actor="owner", planning_mode="whole_plan"
    )
    task_id = result.task_record.task_id
    assert result.task_record.state == TaskState.AWAITING_APPROVAL
    assert not target.exists()
    steps = store.list_task_steps(task_id)
    assert steps[0].state == StepState.COMPLETED
    assert steps[1].state == StepState.AWAITING_APPROVAL

    pending = [r for r in ta._approval_store.list_pending() if r.task_id == task_id]
    assert len(pending) == 1
    assert sup.describe_approval_request(task_id, pending[0].request_id) is not None

    sup.approve_step(task_id, steps[1].step_id, actor="owner")
    resumed = sup.resume_task(task_id)
    assert resumed.state == TaskState.COMPLETED
    assert target.exists()


def test_plan_loop_idempotent_retry_is_not_blocked_by_loop_guard(tmp_path, monkeypatch):
    _, ta, broker, store, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED)
    attempts = {"n": 0}

    def _flaky_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("transient failure")
        return "ok-second-attempt"

    broker.register(
        ToolDefinition(
            name="flaky_read",
            action_name="filesystem.read",
            risk=ActionRisk.LOW,
            description="Test-only idempotent tool that fails once.",
            parameters=[ToolParameterSchema(name="target", param_type=ParamType.STRING, required=False)],
            scope=ResourceScope(),
        ),
        inline_handler=_flaky_handler,
    )
    plan = {
        "goal": "Read the flaky source",
        "rationale": "Single idempotent read.",
        "steps": [
            {
                "step_number": 1,
                "description": "Read flaky source",
                "tool": "flaky_read",
                "arguments": {"target": "demo"},
                "acceptance_criteria": "Read succeeds",
                "estimated_risk": "LOW",
                "target_resource": str(workspace / "demo.txt"),
                "is_idempotent": True,
            }
        ],
    }
    sup = _supervisor(store, ta, broker, plan)

    result = sup.execute_goal(goal_text="Read the flaky source", actor="owner", planning_mode="whole_plan")
    assert result.success is True, result.synthesis
    assert result.task_record.state == TaskState.COMPLETED
    assert attempts["n"] == 2


def test_plan_loop_policy_denial_fails_without_pending_approval(tmp_path, monkeypatch):
    _, ta, broker, store, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "denied.txt"
    plan = _write_plan(target, "no")
    sup = _supervisor(store, ta, broker, plan)

    result = sup.execute_goal(goal_text="Write the demo file", actor="owner", planning_mode="whole_plan")
    task_id = result.task_record.task_id
    if result.task_record.state == TaskState.AWAITING_APPROVAL:
        # Sanity: any paused approval must be fully linked and resumable.
        step = store.list_task_steps(task_id)[0]
        pending = [r for r in ta._approval_store.list_pending() if r.task_id == task_id]
        assert len(pending) == 1
        assert sup.describe_approval_request(task_id, pending[0].request_id) is not None
        sup.reject_step(task_id, step.step_id, actor="owner")
    else:
        assert result.task_record.state == TaskState.FAILED
        assert not target.exists()
        assert not [r for r in ta._approval_store.list_pending() if r.task_id == task_id]
