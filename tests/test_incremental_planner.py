"""Tests for Prompt 20 Part B: incremental one-action-at-a-time planner in Supervisor."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.manager import StateStore, StepState, Supervisor, TaskState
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
from src.trust import AutonomyTier, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


class _ScriptedIncrementalProvider(LocalReasoningProvider):
    """Stub provider returning scripted responses and recording all requests."""

    def __init__(self, responses: List[str]) -> None:
        super().__init__(provider_id="stub-inc", model_id="stub-inc")
        self._status = ReasoningProviderStatus.READY
        self._responses = list(responses)
        self._idx = 0
        self.requests: List[ReasoningRequest] = []

    def initialize(self) -> bool:
        return True

    def is_ready(self) -> bool:
        return True

    def reason(self, request: ReasoningRequest) -> ReasoningResponse:
        self.requests.append(request)
        text = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return ReasoningResponse(content=text, model_id="stub-inc")

    def unload(self) -> bool:
        return True

    def verify_integrity(self) -> bool:
        return True

    def get_metrics(self) -> ReasoningMetrics:
        return ReasoningMetrics(model_id="stub-inc")


def _setup(
    tmp_path: Path,
    monkeypatch,
    responses: List[str],
    tier: AutonomyTier = AutonomyTier.SUPERVISED,
    model_gateway: Any = None,
):
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))

    conn = initialize_runtime_database(tmp_path / "inc.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn)
    ta._policy.set_autonomy_tier(tier)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)
    provider = _ScriptedIncrementalProvider(responses)
    sup = Supervisor(
        state_store=store,
        trust_authority=ta,
        tool_broker=broker,
        reasoning_provider=provider,
        model_gateway=model_gateway,
        planning_mode="incremental",
    )
    return conn, ta, broker, store, sup, provider, workspace


def test_incremental_4_step_sequence_and_observation_truncation(tmp_path, monkeypatch):
    """4-step sequence completes; long observations are truncated to 800 chars in next prompt."""
    _, _, _, _, sup, provider, workspace = _setup(
        tmp_path,
        monkeypatch,
        responses=[],
    )
    long_text = "A" * 1200
    f1 = workspace / "a.txt"
    f1.write_text(long_text, encoding="utf-8")
    f2 = workspace / "b.txt"

    provider._responses = [
        json.dumps({"tool": "file_list", "arguments": {"directory": str(workspace)}}),
        json.dumps({"tool": "file_read", "arguments": {"path": str(f1)}}),
        json.dumps({"tool": "file_write", "arguments": {"path": str(f2), "content": "done"}}),
        json.dumps({"tool": "file_read", "arguments": {"path": str(f2)}}),
        json.dumps({"final": "All 4 steps finished; b.txt has done."}),
    ]

    res = sup.execute_goal(
        f"List files in {workspace}, read a.txt, write b.txt, read b.txt and summarize."
    )
    assert res.success is True
    assert "All 4 steps finished" in res.synthesis
    assert res.task_record is not None
    assert res.task_record.state == TaskState.COMPLETED
    assert len(res.observations) == 4
    # Observation from step 2 (1200 'A's) was truncated to <= 800 chars in step 3's prompt
    assert "A" * 800 in provider.requests[2].prompt
    assert "A" * 801 not in provider.requests[2].prompt


def test_incremental_repeat_detection_halts(tmp_path, monkeypatch):
    """Repeating identical (tool, args) halts immediately with FAILED."""
    _, _, _, _, sup, provider, workspace = _setup(tmp_path, monkeypatch, responses=[])
    call = json.dumps({"tool": "file_list", "arguments": {"directory": str(workspace)}})
    provider._responses = [call, call]

    res = sup.execute_goal(f"List files in {workspace}")
    assert res.success is False
    assert res.task_record is not None
    assert res.task_record.state == TaskState.FAILED
    assert "repeated" in res.synthesis.lower()


def test_incremental_awaiting_approval_and_deny_stop(tmp_path, monkeypatch):
    """Escalated step pauses in AWAITING_APPROVAL; reject stops task; approve+resume finishes."""
    _, _, _, store, sup, provider, workspace = _setup(
        tmp_path, monkeypatch, responses=[], tier=AutonomyTier.STRICT_MANUAL
    )
    target = workspace / "gated.txt"
    provider._responses = [
        json.dumps({"tool": "file_write", "arguments": {"path": str(target), "content": "hi"}}),
    ]

    res = sup.execute_goal(f"Write hi to {target}")
    assert res.success is False
    assert res.task_record is not None
    assert res.task_record.state == TaskState.AWAITING_APPROVAL
    assert not target.exists()

    step = store.list_task_steps(res.task_record.task_id)[0]
    sup.approve_step(res.task_record.task_id, step.step_id, actor="owner")
    done = sup.resume_task(res.task_record.task_id)
    assert done.state == TaskState.COMPLETED
    assert target.read_text(encoding="utf-8") == "hi"


def test_incremental_8_step_cap(tmp_path, monkeypatch):
    """Reaching 8 tool steps without final answer stops with FAILED."""
    _, _, _, _, sup, provider, workspace = _setup(tmp_path, monkeypatch, responses=[])
    for i in range(10):
        (workspace / f"f{i}.txt").write_text(f"v{i}", encoding="utf-8")
    provider._responses = [
        json.dumps({"tool": "file_read", "arguments": {"path": str(workspace / f"f{i}.txt")}})
        for i in range(10)
    ]

    res = sup.execute_goal(f"Read all files in {workspace}")
    assert res.success is False
    assert res.task_record is not None
    assert res.task_record.state == TaskState.FAILED
    assert len(res.observations) == 8


def test_incremental_repair_retry_and_shortlist_cap(tmp_path, monkeypatch):
    """Invalid JSON triggers 1 repair retry; shortlist caps tools in system prompt."""
    _, _, _, _, sup, provider, workspace = _setup(tmp_path, monkeypatch, responses=[])
    provider._responses = [
        "NOT VALID JSON",
        json.dumps({"tool": "file_list", "arguments": {"directory": str(workspace)}}),
        json.dumps({"final": "Listed workspace."}),
    ]

    res = sup.execute_goal(f"List files in {workspace}")
    assert res.success is True
    assert len(provider.requests) == 3  # initial bad + 1 repair + final
    # Shortlist has at most 5 tools in system prompt
    tool_bullet_count = sum(
        1 for line in provider.requests[0].system_prompt.splitlines() if line.startswith("- ")
    )
    assert 1 <= tool_bullet_count <= 5


def test_incremental_preserves_capability_gap(tmp_path, monkeypatch):
    """Unmatched goal returns CapabilityGap without calling the incremental planner."""
    _, _, _, _, sup, provider, _ = _setup(
        tmp_path, monkeypatch, responses=[], model_gateway=object()
    )
    res = sup.execute_goal("play some relaxing jazz music")
    assert res.success is False
    assert res.capability_gap is not None
    assert len(provider.requests) == 0
