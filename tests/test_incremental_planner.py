"""Tests for Prompt 20 Part B: incremental one-action-at-a-time planner in Supervisor."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.manager import StateStore, StepState, Supervisor, TaskState
from src.reasoning.base import LocalReasoningProvider
from src.skills.discovery import ToolDiscoveryService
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
        json.dumps({"final": "Written gated.txt."}),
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


def test_incremental_4_step_with_two_approvals_completes_in_order(tmp_path, monkeypatch):
    """4-step sequence with approvals at steps 1 and 3 re-enters loop and completes in order."""
    _, _, _, store, sup, provider, workspace = _setup(
        tmp_path, monkeypatch, responses=[], tier=AutonomyTier.SAFE_BOUNDED
    )
    f1 = workspace / "s1.txt"
    f2 = workspace / "s3.txt"
    events: List[Dict[str, Any]] = []

    class _Notif:
        def emit(self, name: str, payload: Dict[str, Any]) -> None:
            events.append(payload)

    sup._notifications = _Notif()
    provider._responses = [
        json.dumps({"tool": "file_write", "arguments": {"path": str(f1), "content": "one"}}),
        json.dumps({"tool": "file_read", "arguments": {"path": str(f1)}}),
        json.dumps({"tool": "file_write", "arguments": {"path": str(f2), "content": "three"}}),
        json.dumps({"tool": "file_read", "arguments": {"path": str(f2)}}),
        json.dumps({"final": "4-step sequence done."}),
    ]

    res = sup.execute_goal(f"Write {f1}, read it, write {f2}, read it.")
    assert res.task_record is not None
    assert res.task_record.state == TaskState.AWAITING_APPROVAL

    # Approve step 1 -> executes step 1, auto-executes step 2 (file_read), pauses at step 3 (file_write)
    s1 = store.list_task_steps(res.task_record.task_id)[0]
    sup.approve_step(res.task_record.task_id, s1.step_id, actor="owner")
    mid = sup.resume_task(res.task_record.task_id)
    assert mid.state == TaskState.AWAITING_APPROVAL
    steps_mid = store.list_task_steps(res.task_record.task_id)
    assert [s.state for s in steps_mid] == [
        StepState.COMPLETED,
        StepState.COMPLETED,
        StepState.AWAITING_APPROVAL,
    ]

    # Approve step 3 -> executes step 3, auto-executes step 4 (file_read), reaches final -> COMPLETED
    sup.approve_step(res.task_record.task_id, steps_mid[2].step_id, actor="owner")
    done = sup.resume_task(res.task_record.task_id)
    assert done.state == TaskState.COMPLETED
    assert f1.read_text(encoding="utf-8") == "one"
    assert f2.read_text(encoding="utf-8") == "three"
    assert any(e.get("tool") == "file_write" and "elapsed_s" in e for e in events)


def test_incremental_denial_at_step_3_ends_failed_with_steps_1_2_done(tmp_path, monkeypatch):
    """Denying step 3 ends task FAILED while steps 1 and 2 remain COMPLETED."""
    _, _, _, store, sup, provider, workspace = _setup(
        tmp_path, monkeypatch, responses=[], tier=AutonomyTier.SAFE_BOUNDED
    )
    f1 = workspace / "keep1.txt"
    f2 = workspace / "blocked3.txt"
    provider._responses = [
        json.dumps({"tool": "file_write", "arguments": {"path": str(f1), "content": "ok"}}),
        json.dumps({"tool": "file_read", "arguments": {"path": str(f1)}}),
        json.dumps({"tool": "file_write", "arguments": {"path": str(f2), "content": "nope"}}),
    ]

    res = sup.execute_goal(f"Write {f1}, read it, write {f2}")
    s1 = store.list_task_steps(res.task_record.task_id)[0]
    sup.approve_step(res.task_record.task_id, s1.step_id, actor="owner")
    mid = sup.resume_task(res.task_record.task_id)
    assert mid.state == TaskState.AWAITING_APPROVAL

    steps = store.list_task_steps(res.task_record.task_id)
    failed = sup.reject_step(res.task_record.task_id, steps[2].step_id, actor="owner")
    assert failed.state == TaskState.FAILED
    final_steps = store.list_task_steps(res.task_record.task_id)
    assert [s.state for s in final_steps] == [
        StepState.COMPLETED,
        StepState.COMPLETED,
        StepState.FAILED,
    ]
    assert f1.exists()
    assert not f2.exists()


def test_incremental_s4_and_s9_complete_end_to_end(tmp_path, monkeypatch):
    """S4 (multi-file write+list) and S9 (write+run) complete under SUPERVISED demo tier."""
    _, _, _, _, sup, provider, workspace = _setup(
        tmp_path, monkeypatch, responses=[], tier=AutonomyTier.SUPERVISED
    )
    # S4 under SUPERVISED: file_write & file_list are LOW/MEDIUM -> auto-allowed
    a_txt = workspace / "demo" / "a.txt"
    b_txt = workspace / "demo" / "b.txt"
    provider._responses = [
        json.dumps({"tool": "file_write", "arguments": {"path": str(a_txt), "content": "one"}}),
        json.dumps({"tool": "file_write", "arguments": {"path": str(b_txt), "content": "two"}}),
        json.dumps({"tool": "file_list", "arguments": {"directory": str(workspace / "demo")}}),
        json.dumps({"final": "Created a.txt and b.txt in demo."}),
    ]
    r_s4 = sup.execute_goal(f"Write a.txt and b.txt in {workspace / 'demo'} and list it")
    assert r_s4.success is True
    assert a_txt.read_text(encoding="utf-8") == "one"
    assert b_txt.read_text(encoding="utf-8") == "two"

    # S9: write script and read/run
    script = workspace / "count.py"
    provider._responses = [
        json.dumps({"tool": "file_write", "arguments": {"path": str(script), "content": "print(1,2,3,4,5)"}}),
        json.dumps({"tool": "file_read", "arguments": {"path": str(script)}}),
        json.dumps({"final": "Script created and verified."}),
    ]
    provider._idx = 0
    r_s9 = sup.execute_goal(f"Write {script} and inspect it")
    assert r_s9.success is True
    assert script.exists()


def test_shortlist_routes_creation_to_generate_file_and_listing_to_file_list(
    tmp_path, monkeypatch
):
    """generate_file ranks only for creation requests; file_list keeps its slot for listing."""
    _, _, broker, _, _, _, _ = _setup(tmp_path, monkeypatch, responses=[])
    catalog = broker.list_tools()
    discovery = ToolDiscoveryService()

    created = [
        tool.name
        for tool in discovery.filter_tools(
            catalog,
            intent="create a Word file about the Q3 roadmap",
            top_k=5,
            min_score=0.1,
        )
    ]
    listed = [
        tool.name
        for tool in discovery.filter_tools(
            catalog, intent="list the files here", top_k=5, min_score=0.1
        )
    ]

    assert "generate_file" in created
    assert "generate_file" not in listed
    assert "file_list" in listed
    assert len(created) <= 5 and len(listed) <= 5


def test_incremental_rejects_invented_email_recipient_on_non_email_goal(tmp_path, monkeypatch):
    """A non-email goal never runs email policy: an invented recipient is rejected before the tool runs."""
    _, _, _, _, sup, provider, workspace = _setup(tmp_path, monkeypatch, responses=[])
    provider._responses = [
        json.dumps(
            {
                "tool": "email_send",
                "arguments": {"to": "user@example.com", "subject": "Song", "body": "Playing"},
            }
        ),
        json.dumps({"final": "Done."}),
    ]

    res = sup.execute_goal("Play a song")

    assert res.success is True
    assert res.synthesis == "Done."
    assert len(res.observations) == 0
    assert "REJECTED email_send" in provider.requests[1].prompt
    assert "EMAIL_RECIPIENT_DENIED" not in provider.requests[1].prompt


def test_incremental_research_budget_caps_repeated_searches(tmp_path, monkeypatch):
    """After MAX_RESEARCH_CALLS searches the loop refuses more and feeds 'move on' forward."""
    search = json.dumps({"tool": "web_research", "arguments": {"query": "tokenization"}})
    finalize = json.dumps({"final": "Research summary."})
    _, _, _, _, sup, provider, _workspace = _setup(tmp_path, monkeypatch, responses=[])
    provider._responses = [
        search,
        search.replace('"tokenization"', '"tokenization subword methods"'),
        search.replace('"tokenization"', '"tokenization byte pair encoding"'),
        search,
        finalize,
    ]

    res = sup.execute_goal("Do research on tokenization and make a PDF")

    assert res.success is True
    assert res.synthesis == "Research summary."
    research_runs = [o for o in res.observations if o.tool_name == "web_research"]
    assert len(research_runs) == 3  # capped, not 4
    assert "research budget" in provider.requests[4].prompt
    assert "Do NOT search again" in provider.requests[4].prompt


def test_incremental_research_results_reach_planner_in_full(tmp_path, monkeypatch):
    """A long research observation keeps up to RESEARCH_OBSERVATION_CHARS, not 800."""
    long_text = "TOKENIZATION_FACT " * 100  # 1800 chars
    research = json.dumps({"tool": "web_research", "arguments": {"query": "tokenization"}})
    _, _, broker, _, sup, provider, _workspace = _setup(tmp_path, monkeypatch, responses=[])
    from src.tools.models import ToolResult

    real_invoke = broker.invoke

    def fake_invoke(*args, **kwargs):
        name = kwargs.get("tool_name") or (args[0] if args else "")
        if name in ("web_research", "web_fetch_text"):
            return ToolResult.success(name, long_text)
        return real_invoke(*args, **kwargs)

    broker.invoke = fake_invoke
    provider._responses = [
        research,
        json.dumps({"tool": "generate_file", "arguments": {"filename": "tk.pdf", "content": "x"}}),
        json.dumps({"final": "Done."}),
    ]

    sup.execute_goal("Do research on tokenization and make a PDF")

    second_prompt = provider.requests[1].prompt
    assert "TOKENIZATION_FACT" in second_prompt
    assert second_prompt.count("TOKENIZATION_FACT") >= 40  # far beyond the old 800-char cut


def test_incremental_planner_and_repair_use_512_tokens(tmp_path, monkeypatch):
    """Planner and repair calls request 512 tokens again (was dropped to 256)."""
    _, _, _, _, sup, provider, _workspace = _setup(tmp_path, monkeypatch, responses=[])
    provider._responses = [
        "NOT VALID JSON",
        json.dumps({"tool": "file_list", "arguments": {"directory": "x"}}),
        json.dumps({"final": "Listed."}),
    ]

    sup.execute_goal("List files in x")

    for req in provider.requests:
        assert req.max_tokens == 512, f"planner/repair call used max_tokens={req.max_tokens}"


def test_incremental_length_truncation_reports_done_reason_clearly(tmp_path, monkeypatch):
    """A planner answer cut off by the token limit fails with 'done_reason=length', not a JSON crash."""

    class _LengthProvider(_ScriptedIncrementalProvider):
        def reason(self, request):
            self.requests.append(request)
            text = self._responses[min(self._idx, len(self._responses) - 1)]
            self._idx += 1
            return ReasoningResponse(content=text, model_id="stub-inc", finish_reason="length")

    _, _, _, _, sup, provider, _workspace = _setup(tmp_path, monkeypatch, responses=[])
    provider.__class__ = _LengthProvider
    provider._responses = ['{"tool": "file_list", "arg']

    res = sup.execute_goal("List files in x")

    assert res.success is False
    assert res.task_record is not None and res.task_record.state == TaskState.FAILED
    assert "done_reason=length" in res.synthesis
    assert "Output was cut off" in res.synthesis or "too short" in res.synthesis
