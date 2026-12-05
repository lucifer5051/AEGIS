"""Tests for Prompt 19 Part B: ToolDiscoveryService min_score, planner shortlist, CapabilityGap, and JSON extraction."""
from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock

from src.manager.context import ContextIR
from src.manager.planner import CapabilityGap, Plan, StructuredPlanner
from src.manager.supervisor import Supervisor
from src.manager.state_store import StateStore
from src.reasoning.base import LocalReasoningProvider
from src.reasoning.models import ReasoningRequest, ReasoningResponse
from src.skills.discovery import ToolDiscoveryService
from src.skills.first_party import register_first_party_skills
from src.skills.registry import SkillRegistry
from src.storage.migrations import apply_migrations, bootstrap_schema_migrations, load_migrations_from_directory
from src.storage.database import create_connection
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.trust import build_trust_authority
from pathlib import Path


def _setup_broker():
    conn = sqlite3.connect(":memory:")
    ta = build_trust_authority(conn)
    broker = ToolBroker(ta)
    register_builtin_tools(broker)
    sreg = SkillRegistry()
    register_first_party_skills(sreg, broker)
    return conn, ta, broker, sreg


def test_discovery_min_score_filters_zero_score_queries():
    _, _, broker, _ = _setup_broker()
    catalog = broker.list_tools()
    disc = ToolDiscoveryService()

    # "play some music" has zero token overlap with all builtin tools -> empty list
    assert disc.filter_tools(catalog, intent="play some music", top_k=5) == []
    # "convert this text file to uppercase" matches file_write/file_read/file_search -> non-empty
    upper_res = disc.filter_tools(catalog, intent="convert this text file to uppercase", top_k=5)
    assert len(upper_res) >= 2
    assert any(t.name == "file_write" for t in upper_res)


def test_supervisor_capability_gap_play_music_skips_planner(tmp_path):
    db_file = tmp_path / "gap.db"
    conn = create_connection(str(db_file))
    bootstrap_schema_migrations(conn)
    migrations = load_migrations_from_directory(Path(__file__).resolve().parent.parent / "migrations")
    apply_migrations(conn, migrations)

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
    sup = Supervisor(
        state_store=StateStore(conn),
        trust_authority=ta,
        tool_broker=broker,
        skill_registry=sreg,
        reasoning_provider=mock_rp,
        planner=mock_planner,
        model_gateway=MagicMock(),
    )

    res = sup.execute_goal("play some music")
    assert res.success is False
    assert isinstance(res.capability_gap, CapabilityGap)
    assert res.capability_gap.reason == "no_matching_tool"
    assert "do not have a matching tool" in res.synthesis.lower()
    assert "file_write" in res.synthesis
    assert "workspace.inspect" in res.synthesis
    mock_planner.generate_plan.assert_not_called()

    # Audit row recorded without task text
    row = conn.execute(
        "SELECT policy_rule_id, target_entity_id FROM audit_records WHERE policy_rule_id = 'capability_gap_no_matching_tool'"
    ).fetchone()
    assert row is not None
    assert "play some music" not in str(row)
    conn.close()


def test_planner_prompt_only_includes_shortlist_and_parses_prose_fences(tmp_path):
    _, _, broker, _ = _setup_broker()
    seen_prompts = []

    class RecordingProvider(LocalReasoningProvider):
        def initialize(self) -> bool:
            return True

        def is_ready(self) -> bool:
            return True

        def unload(self) -> bool:
            return True

        def verify_integrity(self) -> bool:
            return True

        def get_metrics(self):
            return None

        def reason(self, request: ReasoningRequest) -> ReasoningResponse:
            seen_prompts.append(request.prompt)
            payload = {
                "goal": "List files",
                "rationale": "Use file_list",
                "steps": [
                    {
                        "step_number": 1,
                        "description": "List directory",
                        "tool": "file_list",
                        "arguments": {"directory": str(tmp_path)},
                        "is_idempotent": True,
                        "acceptance_criteria": "Directory listed",
                        "estimated_risk": "LOW",
                        "target_resource": str(tmp_path),
                    }
                ],
            }
            return ReasoningResponse(
                content=f"<think>thinking</think>\nHere is the plan:\n```json\n{json.dumps(payload)}\n```\nDone.",
                finish_reason="stop",
            )

    planner = StructuredPlanner(RecordingProvider("rec", "m"))
    plan = planner.generate_plan(
        ContextIR(active_goal="List files"),
        broker,
        allowed_tool_names=["file_list"],
    )
    assert isinstance(plan, Plan)
    assert plan.steps[0].tool == "file_list"
    assert "Tool: file_list" in seen_prompts[0]
    assert "Tool: python_eval" not in seen_prompts[0]
