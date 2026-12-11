"""Tests for Prompt 25 Part A1: automatic post-action desktop observation.

Fake backend/broker only -- no real desktop, no real model calls.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

from src.desktop.auto_observation import (
    INTERACTION_TOOLS,
    SNAPSHOT_TOOL,
    AutoObservationService,
    is_interaction_tool,
)
from src.manager.context import ContextIR
from src.manager.planner import StructuredPlanner
from src.manager.state_store import StateStore
from src.skills.first_party import register_first_party_skills
from src.skills.registry import SkillRegistry
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.tools.models import ToolResultStatus
from src.trust import build_trust_authority


class _SnapshotResult:
    def __init__(self, status: ToolResultStatus, output: str) -> None:
        self.status = status
        self.output = output


class _FakeBroker:
    """Records invocations; answers the snapshot tool with a fixed observation."""

    def __init__(
        self,
        *,
        registered: bool = True,
        status: ToolResultStatus = ToolResultStatus.SUCCESS,
        output: str = "Focused Window: Untitled - Notepad | Process: notepad.exe",
        raise_on_invoke: bool = False,
    ) -> None:
        self._registered = registered
        self._status = status
        self._output = output
        self._raise = raise_on_invoke
        self.invocations: List[Dict[str, Any]] = []

    def get_definition(self, name: str) -> Any:
        if self._registered and name == SNAPSHOT_TOOL:
            return object()
        raise KeyError(name)

    def invoke(self, *, tool_name: str, args: Dict[str, Any], actor: str,
               project_id: Optional[str] = None) -> _SnapshotResult:
        self.invocations.append({"tool": tool_name, "args": args, "actor": actor})
        if self._raise:
            raise RuntimeError("broker exploded")
        return _SnapshotResult(self._status, self._output)


def test_interaction_tool_set_matches_contract():
    for name in (
        "windows.click",
        "windows.type",
        "windows.shortcut",
        "windows.scroll",
        "windows.move",
        "windows.invoke",
        "windows.launch_app",
        "windows.save_document_as",
        "windows.open_local_file",
    ):
        assert is_interaction_tool(name)
    assert not is_interaction_tool("file_read")
    assert not is_interaction_tool(None)
    assert "windows.click" in INTERACTION_TOOLS


def test_auto_snapshot_only_after_successful_interaction():
    broker = _FakeBroker()
    svc = AutoObservationService(broker)

    assert svc.observe(tool_name="windows.type", status=ToolResultStatus.DENIED,
                       actor="owner", step_key="s1") is None
    assert svc.observe(tool_name="windows.type", status=ToolResultStatus.ERROR,
                       actor="owner", step_key="s2") is None
    assert svc.observe(tool_name="windows.type", status=ToolResultStatus.TIMEOUT,
                       actor="owner", step_key="s3") is None
    assert svc.observe(tool_name="file_read", status=ToolResultStatus.SUCCESS,
                       actor="owner", step_key="s4") is None
    assert broker.invocations == []

    line = svc.observe(tool_name="windows.type", status=ToolResultStatus.SUCCESS,
                       actor="owner", step_key="s5")
    assert line is not None
    assert line.startswith("Automatic observation after windows.type:")
    assert "Untitled - Notepad" in line
    assert len(broker.invocations) == 1
    assert broker.invocations[0]["tool"] == SNAPSHOT_TOOL


def test_observation_appended_once_and_never_after_denial():
    broker = _FakeBroker()
    svc = AutoObservationService(broker)

    first = svc.observe_step(step_id="step-1", tool_name="windows.click",
                             status=ToolResultStatus.SUCCESS, actor="owner")
    assert first is not None
    # Same step id: budget exhausted -> no second snapshot, no second invocation.
    second = svc.observe_step(step_id="step-1", tool_name="windows.click",
                              status=ToolResultStatus.SUCCESS, actor="owner")
    assert second is None
    assert len(broker.invocations) == 1

    # A fresh step with a denied call never snapshots.
    denied = svc.observe_step(step_id="step-2", tool_name="windows.shortcut",
                              status=ToolResultStatus.DENIED, actor="owner")
    assert denied is None
    assert len(broker.invocations) == 1


def test_no_observation_when_snapshot_unavailable_or_failing():
    unavailable = _FakeBroker(registered=False)
    assert AutoObservationService(unavailable).observe(
        tool_name="windows.type", status=ToolResultStatus.SUCCESS, actor="owner"
    ) is None
    assert unavailable.invocations == []

    failed = _FakeBroker(status=ToolResultStatus.ERROR)
    assert AutoObservationService(failed).observe(
        tool_name="windows.type", status=ToolResultStatus.SUCCESS, actor="owner"
    ) is None

    raising = _FakeBroker(raise_on_invoke=True)
    assert AutoObservationService(raising).observe(
        tool_name="windows.type", status=ToolResultStatus.SUCCESS, actor="owner"
    ) is None


def test_observation_is_compacted_to_the_char_budget():
    broker = _FakeBroker(output="x" * 5000)
    svc = AutoObservationService(broker, max_chars=200)
    line = svc.observe(tool_name="windows.type", status=ToolResultStatus.SUCCESS,
                       actor="owner", step_key="k")
    assert line is not None
    prefix = "Automatic observation after windows.type: "
    assert line.startswith(prefix)
    assert len(line) <= len(prefix) + 200 + 1
    assert line.endswith("…")


def _build_supervisor():
    conn = sqlite3.connect(":memory:")
    ta = build_trust_authority(conn)
    broker = ToolBroker(ta)
    register_builtin_tools(broker)
    sreg = SkillRegistry()
    register_first_party_skills(sreg, broker)
    mock_rp = MagicMock()
    mock_rp.is_ready.return_value = True
    mock_rp.provider_id = "mock_rp"
    mock_planner = MagicMock(spec=StructuredPlanner)
    mock_planner.provider = mock_rp
    from src.manager.supervisor import Supervisor

    sup = Supervisor(
        state_store=StateStore(conn),
        trust_authority=ta,
        tool_broker=broker,
        skill_registry=sreg,
        reasoning_provider=mock_rp,
        planner=mock_planner,
        model_gateway=MagicMock(),
    )
    return conn, sup


def test_append_auto_observation_puts_line_in_next_planner_prompt():
    conn, sup = _build_supervisor()
    try:
        sup._context_assembler = None  # type: ignore[attr-defined]
        base = ContextIR(
            active_goal="Open Notepad and type hello",
            recent_events=["step-1 completed"],
        )
        line = "Automatic observation after windows.type: hello from sage"
        updated = sup._append_auto_observation(base, line)
        assert line in updated.observation_history
        assert base.observation_history == []  # original untouched (frozen model)
        prompt = updated.to_prompt_context()
        assert "hello from sage" in prompt
        assert updated.recent_events == ["step-1 completed"]
    finally:
        conn.close()


def test_observe_after_desktop_action_wraps_service_failures():
    conn, sup = _build_supervisor()
    try:
        planned = MagicMock()
        planned.tool = "windows.type"
        observation = MagicMock()
        observation.status = ToolResultStatus.SUCCESS
        sup._auto_observation = MagicMock()  # type: ignore[assignment]
        sup._auto_observation.observe_step.side_effect = RuntimeError("boom")
        assert sup._observe_after_desktop_action(
            planned_step=planned, observation=observation, actor="owner",
            project_id=None, step_id="step-9",
        ) is None
    finally:
        conn.close()


def test_discovery_ranks_declared_intent_phrases_above_generic_tools(tmp_path: Path):
    from src.skills.discovery import ToolDiscoveryService

    conn = sqlite3.connect(":memory:")
    ta = build_trust_authority(conn)
    broker = ToolBroker(ta)
    register_builtin_tools(broker)
    sreg = SkillRegistry()
    register_first_party_skills(sreg, broker)

    from src.desktop.config import WindowsMCPConfig
    from src.desktop.deterministic_tools import (
        DeterministicDesktopTools,
        register_deterministic_desktop_tools,
    )
    from src.desktop.policy import WindowsDesktopToolPolicy

    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Windows\notepad.exe",
        allowed_applications=["notepad.exe", "msedge.exe"],
        workspace_roots=[str(tmp_path)],
    )
    policy = WindowsDesktopToolPolicy(cfg)
    register_deterministic_desktop_tools(
        broker, DeterministicDesktopTools(MagicMock(), policy)
    )

    disc = ToolDiscoveryService()
    catalog = broker.list_tools()

    save_res = disc.filter_tools(catalog, intent="save it as note2.txt", top_k=5)
    assert save_res, "save intent returned no tools"
    assert save_res[0].name == "windows.save_document_as"

    open_res = disc.filter_tools(catalog, intent="open page.html in the browser", top_k=5)
    assert open_res, "open intent returned no tools"
    assert open_res[0].name == "windows.open_local_file"
    conn.close()
