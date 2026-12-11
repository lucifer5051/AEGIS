"""Prompt 26 Phase 1: intent routing, final-check evidence and diagnostics.

Everything here is deterministic: fake tools, a fake broker. No real window is
driven and no planner model is called.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.desktop.auto_observation import AutoObservationService, is_interaction_tool
from src.manager.supervisor import FINAL_EVIDENCE_TOOLS, _sanitize_progress_detail
from src.skills.discovery import IntentRouter, ToolDiscoveryService, load_intent_routes
from src.tools.models import ResourceScope, ToolDefinition, ToolResultStatus
from src.trust.capability import ActionRisk


def _tool(name: str, description: str = "", action: str = "test.action") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=description or name,
        action_name=action,
        risk=ActionRisk.LOW,
        parameters=[],
        scope=ResourceScope(),
    )


def _catalog() -> Dict[str, ToolDefinition]:
    names = {
        "file_write": "Write text content to a local file path.",
        "file_delete": "Delete a local file.",
        "file_read": "Read a local file.",
        "python_eval": "Run python code.",
        "dev_runner": "Run a development command.",
        "windows.launch_app": "Launch an application window.",
        "windows.type": "Type text into the focused window.",
        "windows.save_document_as": "Save the focused document as a new file.",
        "windows.new_document": "Open a fresh untitled document in an editor.",
        "windows.open_local_file": "Open a local file in a named application or the browser.",
        "windows.snapshot": "Take a screenshot of the desktop.",
        "windows.get_text": "Read the text of the focused window.",
    }
    return {name: _tool(name, desc) for name, desc in names.items()}


def test_named_app_puts_desktop_tools_first_and_hides_file_writers() -> None:
    service = ToolDiscoveryService()
    results = service.filter_tools(
        _catalog(), intent="Open Notepad and type hello from sage.", top_k=5
    )
    names = [t.name for t in results]
    assert names, "shortlist must not be empty"
    assert names[0].startswith("windows."), names
    assert "file_write" not in names
    assert "file_delete" not in names
    assert "windows.type" in names


def test_save_as_routing_includes_save_tool_and_excludes_direct_write() -> None:
    service = ToolDiscoveryService()
    results = service.filter_tools(
        _catalog(),
        intent="In Notepad, type hello and then save as demo_note.txt on the Desktop.",
        top_k=5,
    )
    names = [t.name for t in results]
    assert "windows.save_document_as" in names
    assert "file_write" not in names
    assert "windows.open_local_file" not in names


def test_open_in_browser_routing_includes_open_local_file() -> None:
    service = ToolDiscoveryService()
    results = service.filter_tools(
        _catalog(), intent="Open page.html in the browser.", top_k=5
    )
    names = [t.name for t in results]
    assert names[0] == "windows.open_local_file"
    assert "file_write" not in names


def test_plain_goal_keeps_file_write() -> None:
    service = ToolDiscoveryService()
    results = service.filter_tools(_catalog(), intent="write notes to a file", top_k=8)
    names = [t.name for t in results]
    assert "file_write" in names


def test_router_is_data_driven_and_loaded_from_config() -> None:
    table = load_intent_routes()
    assert table, "config/intent_routes.json must load"
    route = IntentRouter({"apps": {"edge": ["edge"]}, "routes": []}).route(
        "open the page in Edge"
    )
    assert route.app_names == ("edge",)
    assert route.exclude == frozenset()


def test_sanitizer_strips_nul_and_control_characters() -> None:
    text = "Invoking windows.type\x00\x07 with\n\n  spaces\tand a nul"
    cleaned = _sanitize_progress_detail(text)
    assert "\x00" not in cleaned and "\x07" not in cleaned
    assert "\n" not in cleaned
    assert len(cleaned) <= 200
    assert _sanitize_progress_detail("x" * 500).endswith("…")


class _FakeBroker:
    def __init__(self, outputs: List[Any]) -> None:
        self.outputs = list(outputs)
        self.calls: List[Dict[str, Any]] = []
        self._definitions = {"windows.snapshot": _tool("windows.snapshot")}

    def get_definition(self, name: str) -> ToolDefinition:
        return self._definitions[name]

    def invoke(
        self,
        tool_name: str,
        args: Dict[str, Any],
        actor: str,
        project_id: Optional[str] = None,
    ):
        self.calls.append({"tool": tool_name, "args": args, "actor": actor})
        value = self.outputs.pop(0) if self.outputs else ""

        class _R:
            status = ToolResultStatus.SUCCESS
            output = value

        return _R()


def test_final_check_snapshot_runs_at_most_once() -> None:
    broker = _FakeBroker(["window: Untitled - Notepad"])
    service = AutoObservationService(broker)
    line = service.snapshot_final_check(actor="tester", step_key="task:1")
    assert line is not None and "Untitled" in line
    assert service.snapshot_final_check(actor="tester", step_key="task:1") is None
    assert len(broker.calls) == 1


def test_final_check_returns_none_without_snapshot_tool() -> None:
    broker = _FakeBroker([])
    broker._definitions.clear()
    service = AutoObservationService(broker)
    assert service.snapshot_final_check(actor="tester") is None
    assert broker.calls == []


def test_new_document_counts_as_interaction_and_evidence() -> None:
    assert is_interaction_tool("windows.new_document")
    assert "windows.new_document" in FINAL_EVIDENCE_TOOLS


def test_intent_routes_file_is_valid_json() -> None:
    path = Path(__file__).resolve().parents[1] / "config" / "intent_routes.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert "notepad" in data["apps"]
