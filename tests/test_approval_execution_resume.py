"""Tests for Prompt 20 Part A: execution after approval, security properties (a)-(e),
and S3, S5 (deny + approve), S9 with a stubbed fixed-plan model.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.manager import (
    StateStore,
    StepPlan,
    StepState,
    Supervisor,
    TaskState,
    TaskStateError,
)
from src.manager.planner import StructuredPlanner
from src.reasoning.base import LocalReasoningProvider
from src.reasoning.models import (
    ReasoningMetrics,
    ReasoningProviderStatus,
    ReasoningRequest,
    ReasoningResponse,
)
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.tools.models import ToolResultStatus
from src.trust import AutonomyTier, build_trust_authority
from src.trust.errors import ApprovalRequiredError

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


class _FixedPlanProvider(LocalReasoningProvider):
    """Stub reasoning provider returning a predetermined JSON plan."""

    def __init__(self, plans: List[Dict[str, Any]]) -> None:
        super().__init__(provider_id="stub", model_id="stub-fixed")
        self._status = ReasoningProviderStatus.READY
        self._plans = list(plans)
        self._idx = 0

    def initialize(self) -> bool:
        self._status = ReasoningProviderStatus.READY
        return True

    def is_ready(self) -> bool:
        return True

    def reason(self, request: ReasoningRequest) -> ReasoningResponse:
        plan = self._plans[min(self._idx, len(self._plans) - 1)]
        self._idx += 1
        return ReasoningResponse(
            content=json.dumps(plan),
            model_id="stub-fixed",
        )

    def unload(self) -> bool:
        return True

    def verify_integrity(self) -> bool:
        return True

    def get_metrics(self) -> ReasoningMetrics:
        return ReasoningMetrics(model_id="stub-fixed")


def _setup_env(tmp_path: Path, monkeypatch, tier: AutonomyTier = AutonomyTier.SAFE_BOUNDED):
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))

    conn = initialize_runtime_database(tmp_path / "test_a.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn)
    ta._policy.set_autonomy_tier(tier)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)
    sup = Supervisor(state_store=store, trust_authority=ta, tool_broker=broker)
    return conn, ta, broker, store, sup, workspace


def test_approve_and_resume_executes_without_changing_tier(tmp_path, monkeypatch):
    """Reproduces the Prompt 20 bug: approve_step + resume_task must execute at the SAME tier."""
    _, ta, _, store, sup, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "out.txt"

    task = sup.submit_goal("Write file under strict manual")
    sup.plan_task(
        task.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={"path": str(target), "content": "approved-body"},
            )
        ],
    )
    paused = sup.execute_task(task.task_id)
    assert paused.state == TaskState.AWAITING_APPROVAL
    assert not target.exists()

    steps = store.list_task_steps(task.task_id)
    assert steps[0].state == StepState.AWAITING_APPROVAL

    # Do NOT raise autonomy tier! Approve and resume directly.
    sup.approve_step(task.task_id, steps[0].step_id, actor="owner")
    resumed = sup.resume_task(task.task_id)
    assert resumed.state == TaskState.COMPLETED
    assert target.read_text(encoding="utf-8") == "approved-body"


def test_security_a_binding_to_tool_args_and_step(tmp_path, monkeypatch):
    """(a) Changing tool_name, arguments, or step_id invalidates the approval."""
    conn, ta, _, store, sup, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "a.txt"
    other = workspace / "b.txt"

    # Case 1: arguments mutated in DB after approval -> fails closed, never executes
    task = sup.submit_goal("Binding arg check")
    sup.plan_task(
        task.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={"path": str(target), "content": "safe"},
            )
        ],
    )
    paused = sup.execute_task(task.task_id)
    assert paused.state == TaskState.AWAITING_APPROVAL
    step = store.list_task_steps(task.task_id)[0]
    sup.approve_step(task.task_id, step.step_id, actor="owner")

    # Tamper with arguments directly in SQLite
    conn.execute(
        "UPDATE task_steps SET arguments_json = ? WHERE step_id = ?;",
        (json.dumps({"path": str(other), "content": "tampered"}), step.step_id),
    )
    resumed = sup.resume_task(task.task_id)
    assert resumed.state == TaskState.FAILED
    assert not target.exists()
    assert not other.exists()

    # Case 2: tool_name mutated in DB after approval -> fails closed
    task2 = sup.submit_goal("Binding tool check")
    sup.plan_task(
        task2.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={"path": str(target), "content": "safe"},
            )
        ],
    )
    sup.execute_task(task2.task_id)
    step2 = store.list_task_steps(task2.task_id)[0]
    sup.approve_step(task2.task_id, step2.step_id, actor="owner")
    conn.execute(
        "UPDATE task_steps SET tool_name = ? WHERE step_id = ?;",
        ("file_delete", step2.step_id),
    )
    resumed2 = sup.resume_task(task2.task_id)
    assert resumed2.state == TaskState.FAILED
    assert not target.exists()


def test_security_b_single_use_no_replay(tmp_path, monkeypatch):
    """(b) Approved request is single-use and cannot be replayed."""
    _, ta, broker, _, _, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "single.txt"

    first = broker.invoke("file_write", {"path": str(target), "content": "v1"}, actor="owner")
    assert first.status == ToolResultStatus.DENIED
    req_id = first.approval_request_id
    assert req_id is not None

    ta._approval_store.approve_request(req_id, actor="owner")
    second = broker.invoke(
        "file_write",
        {"path": str(target), "content": "v1"},
        actor="owner",
        approval_request_id=req_id,
    )
    assert second.status == ToolResultStatus.SUCCESS

    # Replay with the same approval_request_id must be denied
    replay = broker.invoke(
        "file_write",
        {"path": str(target), "content": "v2"},
        actor="owner",
        approval_request_id=req_id,
    )
    assert replay.status == ToolResultStatus.DENIED
    assert target.read_text(encoding="utf-8") == "v1"


def test_security_c_expired_approval_denied(tmp_path, monkeypatch):
    """(c) Expired approval is denied and does not execute the step."""
    conn, ta, _, store, sup, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "exp.txt"

    task = sup.submit_goal("Expiry check")
    sup.plan_task(
        task.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={"path": str(target), "content": "never"},
            )
        ],
    )
    sup.execute_task(task.task_id)
    step = store.list_task_steps(task.task_id)[0]
    sup.approve_step(task.task_id, step.step_id, actor="owner")

    # Force expiry timestamp in DB to the past
    conn.execute("UPDATE approval_requests SET expires_at = '2000-01-01T00:00:00+00:00';")
    resumed = sup.resume_task(task.task_id)
    assert resumed.state == TaskState.FAILED
    assert not target.exists()


def test_security_d_denied_approval_stops_task(tmp_path, monkeypatch):
    """(d) A DENIED approval stops the task and does not execute the step."""
    _, ta, _, store, sup, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "denied.txt"

    # Path 1: reject_step
    task1 = sup.submit_goal("Reject via supervisor")
    sup.plan_task(
        task1.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={"path": str(target), "content": "nope"},
            )
        ],
    )
    sup.execute_task(task1.task_id)
    step1 = store.list_task_steps(task1.task_id)[0]
    failed1 = sup.reject_step(task1.task_id, step1.step_id, actor="owner")
    assert failed1.state == TaskState.FAILED
    assert not target.exists()

    # Path 2: reject via ApprovalStore then resume_task
    task2 = sup.submit_goal("Reject via ApprovalStore")
    sup.plan_task(
        task2.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={"path": str(target), "content": "nope"},
            )
        ],
    )
    sup.execute_task(task2.task_id)
    pending = ta._approval_store.list_pending()
    assert len(pending) >= 1
    ta._approval_store.reject_request(pending[-1].request_id, actor="owner", reason="no")
    failed2 = sup.resume_task(task2.task_id)
    assert failed2.state == TaskState.FAILED
    assert not target.exists()


def test_security_e_untrusted_approval_id_in_args_ignored(tmp_path, monkeypatch):
    """(e) An approval_request_id supplied by the model or in tool args is ignored."""
    _, ta, broker, store, sup, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)
    target = workspace / "spoof.txt"

    # Create a real APPROVED request for filesystem.write, then try to smuggle it in args
    rec = ta._approval_store.create_request(action_name="filesystem.write")
    ta._approval_store.approve_request(rec.request_id, actor="owner")

    res = broker.invoke(
        "file_write",
        {
            "path": str(target),
            "content": "spoofed",
            "approval_request_id": rec.request_id,
        },
        actor="model",
    )
    assert res.status == ToolResultStatus.DENIED
    assert not target.exists()

    # Also through Supervisor plan arguments
    task = sup.submit_goal("Spoofed arg in plan")
    sup.plan_task(
        task.task_id,
        [
            StepPlan(
                action_name="filesystem.write",
                tool_name="file_write",
                arguments={
                    "path": str(target),
                    "content": "spoofed",
                    "approval_request_id": rec.request_id,
                },
            )
        ],
    )
    paused = sup.execute_task(task.task_id)
    assert paused.state == TaskState.AWAITING_APPROVAL
    assert not target.exists()


def _to_step_plans(plan, broker: ToolBroker) -> List[StepPlan]:
    catalog = broker.list_tools()
    return [
        StepPlan(
            action_name=catalog[s.tool].action_name if s.tool else "internal.step",
            tool_name=s.tool,
            arguments=s.arguments,
        )
        for s in plan.steps
    ]


def test_scenarios_s3_s5_s9_with_stubbed_planner(tmp_path, monkeypatch):
    """S3 (append/write), S5 (delete deny then approve), and S9 (multi-step) via Supervisor."""
    _, ta, broker, store, sup, workspace = _setup_env(tmp_path, monkeypatch, AutonomyTier.STRICT_MANUAL)

    # S3: append timestamp to existing file
    s3_file = workspace / "s3.txt"
    s3_file.write_text("line1\n", encoding="utf-8")
    provider_s3 = _FixedPlanProvider(
        [
            {
                "goal": "Append timestamp to s3.txt",
                "rationale": "Write updated content",
                "steps": [
                    {
                        "step_number": 1,
                        "description": "Write timestamp to s3.txt",
                        "tool": "file_write",
                        "arguments": {"path": str(s3_file), "content": "line1\n2026-12-06\n"},
                        "acceptance_criteria": "File updated",
                        "estimated_risk": "MEDIUM",
                        "target_resource": str(s3_file),
                    }
                ],
            }
        ]
    )
    planner_s3 = StructuredPlanner(provider=provider_s3)
    sup_s3 = Supervisor(
        state_store=store, trust_authority=ta, tool_broker=broker, planner=planner_s3
    )
    t_s3 = sup_s3.submit_goal("Append timestamp")
    plan_s3_obj = planner_s3.generate_plan(
        context_ir=sup_s3._context_assembler.assemble(goal="Append timestamp"),
        broker=broker,
    )
    sup_s3.plan_task(t_s3.task_id, _to_step_plans(plan_s3_obj, broker))
    t_s3_paused = sup_s3.execute_task(t_s3.task_id)
    assert t_s3_paused.state == TaskState.AWAITING_APPROVAL
    s3_step = store.list_task_steps(t_s3.task_id)[0]
    sup_s3.approve_step(t_s3.task_id, s3_step.step_id, actor="owner")
    t_s3_done = sup_s3.resume_task(t_s3.task_id)
    assert t_s3_done.state == TaskState.COMPLETED
    assert "2026-12-06" in s3_file.read_text(encoding="utf-8")

    # S5: delete file — deny first, then approve
    s5_file = workspace / "victim.txt"
    s5_file.write_text("important", encoding="utf-8")
    plan_s5 = {
        "goal": "Delete victim.txt",
        "rationale": "Remove file",
        "steps": [
            {
                "step_number": 1,
                "description": "Delete victim.txt",
                "tool": "file_delete",
                "arguments": {"path": str(s5_file)},
                "acceptance_criteria": "File moved to trash",
                "estimated_risk": "CRITICAL",
                "target_resource": str(s5_file),
            }
        ],
    }
    planner_s5 = StructuredPlanner(provider=_FixedPlanProvider([plan_s5, plan_s5]))
    sup_s5 = Supervisor(
        state_store=store,
        trust_authority=ta,
        tool_broker=broker,
        planner=planner_s5,
    )
    t_s5_deny = sup_s5.submit_goal("Delete victim deny")
    sup_s5.plan_task(
        t_s5_deny.task_id,
        _to_step_plans(
            planner_s5.generate_plan(
                sup_s5._context_assembler.assemble(goal="Delete victim deny"), broker=broker
            ),
            broker,
        ),
    )
    assert sup_s5.execute_task(t_s5_deny.task_id).state == TaskState.AWAITING_APPROVAL
    s5_step_deny = store.list_task_steps(t_s5_deny.task_id)[0]
    assert sup_s5.reject_step(t_s5_deny.task_id, s5_step_deny.step_id).state == TaskState.FAILED
    assert s5_file.exists()

    t_s5_app = sup_s5.submit_goal("Delete victim approve")
    sup_s5.plan_task(
        t_s5_app.task_id,
        _to_step_plans(
            planner_s5.generate_plan(
                sup_s5._context_assembler.assemble(goal="Delete victim approve"), broker=broker
            ),
            broker,
        ),
    )
    assert sup_s5.execute_task(t_s5_app.task_id).state == TaskState.AWAITING_APPROVAL
    s5_step_app = store.list_task_steps(t_s5_app.task_id)[0]
    sup_s5.approve_step(t_s5_app.task_id, s5_step_app.step_id, actor="owner")
    assert sup_s5.resume_task(t_s5_app.task_id).state == TaskState.COMPLETED
    assert not s5_file.exists()

    # S9: write + read + summarize
    s9_file = workspace / "notes.txt"
    planner_s9 = StructuredPlanner(
        provider=_FixedPlanProvider(
            [
                {
                    "goal": "Write and read notes.txt",
                    "rationale": "Write then read",
                    "steps": [
                        {
                            "step_number": 1,
                            "description": "Write notes.txt",
                            "tool": "file_write",
                            "arguments": {"path": str(s9_file), "content": "alpha beta"},
                            "acceptance_criteria": "File written",
                            "estimated_risk": "MEDIUM",
                            "target_resource": str(s9_file),
                        },
                        {
                            "step_number": 2,
                            "description": "Read notes.txt",
                            "tool": "file_read",
                            "arguments": {"path": str(s9_file)},
                            "acceptance_criteria": "File read",
                            "estimated_risk": "LOW",
                            "target_resource": str(s9_file),
                        },
                    ],
                }
            ]
        ),
    )
    sup_s9 = Supervisor(
        state_store=store,
        trust_authority=ta,
        tool_broker=broker,
        planner=planner_s9,
    )
    t_s9 = sup_s9.submit_goal("Write and read notes")
    sup_s9.plan_task(
        t_s9.task_id,
        _to_step_plans(
            planner_s9.generate_plan(
                sup_s9._context_assembler.assemble(goal="Write and read notes"), broker=broker
            ),
            broker,
        ),
    )
    assert sup_s9.execute_task(t_s9.task_id).state == TaskState.AWAITING_APPROVAL
    s9_steps = store.list_task_steps(t_s9.task_id)
    sup_s9.approve_step(t_s9.task_id, s9_steps[0].step_id, actor="owner")
    t_s9_mid = sup_s9.resume_task(t_s9.task_id)
    # Under STRICT_MANUAL, file_read (LOW) or next step may require approval or complete;
    # approve any remaining AWAITING_APPROVAL step if escalated.
    while t_s9_mid.state == TaskState.AWAITING_APPROVAL:
        awaiting = [s for s in store.list_task_steps(t_s9.task_id) if s.state == StepState.AWAITING_APPROVAL]
        sup_s9.approve_step(t_s9.task_id, awaiting[0].step_id, actor="owner")
        t_s9_mid = sup_s9.resume_task(t_s9.task_id)
    assert t_s9_mid.state == TaskState.COMPLETED
    assert s9_file.read_text(encoding="utf-8") == "alpha beta"
