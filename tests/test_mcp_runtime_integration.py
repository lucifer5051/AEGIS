"""Integration tests for Prompt 24 Phase 1: MCP wired into SageApplication, UI, doctor, and live_pack."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = Path(__file__).resolve().parent.parent
DEMO_SERVER = REPO_ROOT / "examples" / "mcp_demo_server" / "server.py"


def _make_registry(tmp_path: Path, *, allow_tools: List[str] | None = None, include_bad: bool = False):
    from src.mcp.registry import MCPRegistry, MCPServerConfig

    servers: Dict[str, MCPServerConfig] = {
        "demo": MCPServerConfig(
            name="demo",
            command=sys.executable,
            args=[str(DEMO_SERVER)],
            env_allow=["SAGE_DEMO_NOTES_DIR"],
            enabled=True,
            tools_allow=allow_tools or ["notes_add", "notes_list", "clock_now", "calc"],
            risk_overrides={"notes_list": "LOW", "clock_now": "LOW", "calc": "LOW"},
        )
    }
    if include_bad:
        servers["broken"] = MCPServerConfig(
            name="broken",
            command="nonexistent_mcp_binary_xyz_999",
            args=[],
            enabled=True,
            tools_allow=["ping"],
        )
    return MCPRegistry(servers)


def _make_stub_gateway(scripted_json_replies: List[str] | Any) -> MagicMock:
    from types import SimpleNamespace

    idx = {"i": 0}

    def _generate(model_req=None, *args, **kwargs):
        if callable(scripted_json_replies):
            prompt = getattr(model_req, "prompt", str(model_req or ""))
            text = scripted_json_replies(prompt)
        else:
            i = idx["i"]
            idx["i"] += 1
            text = scripted_json_replies[i] if i < len(scripted_json_replies) else scripted_json_replies[-1]
        return SimpleNamespace(
            content=text,
            text=text,
            finish_reason="stop",
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            execution_duration_ms=1.0,
            first_token_duration_ms=0.5,
            model_id="stub-local",
            provider_id="stub",
            provider="stub",
            latency_ms=1.0,
            tokens_used=10,
            fallback_used=False,
        )

    gw = MagicMock()
    gw.generate.side_effect = _generate
    return gw


def test_sage_application_mcp_startup_whitelist_status_doctor_and_shutdown(tmp_path, monkeypatch):
    from src.cli import run_doctor
    from src.runtime import SageApplication

    notes_dir = tmp_path / "notes"
    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(notes_dir))
    reg = _make_registry(tmp_path, allow_tools=["notes_add", "notes_list", "clock_now", "calc"])

    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_stub_gateway(['{"done": true, "answer": "ok"}']),
        mcp_enabled=True,
        mcp_registry=reg,
    )
    app.start()
    pid = None
    try:
        tools = app._tool_broker.list_tools()
        assert "mcp.demo.notes_add" in tools
        assert "mcp.demo.notes_list" in tools
        assert "mcp.demo.clock_now" in tools
        assert "mcp.demo.calc" in tools
        # (e) notes_read is NOT in tools_allow -> never registered
        assert "mcp.demo.notes_read" not in tools

        assert tools["mcp.demo.notes_add"].risk.value == "HIGH"
        assert tools["mcp.demo.notes_list"].risk.value == "LOW"

        # mcp_status() + doctor(app=app) share exact state
        statuses = app.mcp_status()
        assert len(statuses) == 1
        assert statuses[0]["name"] == "demo"
        assert statuses[0]["state"] == "UP"
        assert statuses[0]["tool_count"] == 4

        doc = run_doctor(quick=True, app=app)
        by_name = {c["name"]: c for c in doc["checks"]}
        assert "demo=UP(4)" in by_name["mcp_registry"]["detail"]

        client = app._mcp_clients["demo"]
        pid = client._process.pid
        assert client.is_running
    finally:
        app.stop()

    assert "demo" not in app._mcp_clients
    assert app.mcp_status()[0]["state"] == "STOPPED"
    if pid is not None:
        # Process terminated cleanly
        with pytest.raises((OSError, ProcessLookupError)):
            os.kill(pid, 0)


def test_sage_application_broken_mcp_server_is_down_and_non_fatal(tmp_path, monkeypatch):
    from src.runtime import SageApplication

    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(tmp_path / "notes"))
    reg = _make_registry(tmp_path, include_bad=True)
    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_stub_gateway(['{"done": true, "answer": "ok"}']),
        mcp_enabled=True,
        mcp_registry=reg,
    )
    app.start()
    try:
        by_name = {s["name"]: s for s in app.mcp_status()}
        assert by_name["demo"]["state"] == "UP"
        assert by_name["broken"]["state"] == "DOWN"
        assert by_name["broken"]["tool_count"] == 0
        # Audit record written with no arguments
        rows = app._conn.execute(
            "SELECT target_entity_id, policy_rule_id FROM audit_records WHERE target_entity_id = 'broken'"
        ).fetchall()
        assert len(rows) >= 1
        assert rows[0][1] == "MCP_SERVER_STARTUP_FAILED"
    finally:
        app.stop()


def test_sage_application_two_step_note_task_and_approval_resume(tmp_path, monkeypatch):
    from src.runtime import SageApplication
    from src.trust import AutonomyTier

    notes_dir = tmp_path / "notes"
    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(notes_dir))
    reg = _make_registry(tmp_path)

    # Incremental planner steps:
    # 1) call mcp.demo.notes_add -> pauses for HIGH approval under SUPERVISED
    # 2) call mcp.demo.notes_list
    # 3) done
    replies = [
        json.dumps({"tool": "mcp.demo.notes_add", "arguments": {"title": "groceries", "text": "milk and eggs"}}),
        json.dumps({"tool": "mcp.demo.notes_list", "arguments": {}}),
        json.dumps({"final": "Added groceries and listed notes."}),
    ]

    def _dispatch(prompt: str) -> str:
        hist = prompt.split("History:", 1)[1] if "History:" in prompt else ""
        if "mcp.demo.notes_list" in hist:
            return replies[2]
        if "mcp.demo.notes_add" in hist:
            return replies[1]
        return replies[0]

    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_stub_gateway(_dispatch),
        mcp_enabled=True,
        mcp_registry=reg,
    )
    app.start()
    app.trust_authority._policy.set_autonomy_tier(AutonomyTier.SUPERVISED)
    try:
        res = app.supervisor.execute_goal(
            goal_text="add a note called groceries saying milk and eggs, then list my notes",
            actor="cli_user",
        )
        assert res.task_record.state.value == "AWAITING_APPROVAL"

        # Approve paused step via existing approval path and resume
        pending = [
            s for s in app._state_store.list_task_steps(res.task_record.task_id) if s.state.value == "AWAITING_APPROVAL"
        ]
        assert len(pending) == 1
        app.supervisor.approve_step(res.task_record.task_id, pending[0].step_id, actor="cli_user")
        res2 = app.supervisor.resume_task(res.task_record.task_id, actor="cli_user")
        assert res2.state.value == "COMPLETED", (
            f"task={res2.model_dump()} steps={[(s.step_index, s.state.value, s.result_summary) for s in app._state_store.list_task_steps(res.task_record.task_id)]}"
        )
        assert (notes_dir / "groceries.txt").read_text(encoding="utf-8") == "milk and eggs"
    finally:
        app.stop()


def test_discovery_ranks_mcp_above_windows_and_python_eval(tmp_path, monkeypatch):
    from src.runtime import SageApplication
    from src.skills.discovery import ToolDiscoveryService
    from src.tools.models import ToolDefinition
    from src.trust.capability import ActionRisk, ResourceScope

    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(tmp_path / "notes"))
    reg = _make_registry(tmp_path)
    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_stub_gateway(['{"action": "final", "answer": "ok"}']),
        mcp_enabled=True,
        mcp_registry=reg,
    )
    app.start()
    try:
        catalog = dict(app._tool_broker.list_tools())
        # Add synthetic windows.notes_add for ranking comparison
        catalog["windows.notes_add"] = ToolDefinition(
            name="windows.notes_add",
            action_name="desktop.interact",
            risk=ActionRisk.MEDIUM,
            description="Add a note in Windows",
            parameters=(),
            scope=ResourceScope(),
        )
        disc = ToolDiscoveryService()

        r_note = disc.filter_tools(catalog, intent="add a note called groceries saying milk and eggs", top_k=5)
        assert r_note[0].name == "mcp.demo.notes_add"

        r_calc = disc.filter_tools(catalog, intent="calculate 12*(3+4)", top_k=5)
        assert r_calc[0].name == "mcp.demo.calc"

        r_clock = disc.filter_tools(catalog, intent="what time is it", top_k=5)
        assert r_clock[0].name == "mcp.demo.clock_now"
    finally:
        app.stop()


def test_ui_status_view_shows_mcp_connections(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from src.runtime import SageApplication
    from src.ui.desktop.service import UiService
    from src.ui.desktop.views.status_view import StatusView

    qt_app = QApplication.instance() or QApplication(sys.argv)
    assert qt_app is not None

    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(tmp_path / "notes"))
    reg = _make_registry(tmp_path)
    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_stub_gateway(['{"action": "final", "answer": "ok"}']),
        mcp_enabled=True,
        mcp_registry=reg,
    )
    app.start()
    try:
        svc = UiService(app)
        view = StatusView(svc)
        svc.refresh_status()
        txt = view.connections_label.text()
        assert "demo: UP (4)" in txt
        assert "mcp.demo.notes_add [HIGH]" in txt
        svc.close()
    finally:
        app.stop()


def test_live_pack_mcp_flag_and_report_with_fakes():
    from scripts import live_pack

    ns = live_pack.parse_args(["--mcp"])
    assert ns.mcp is True
    assert ns.all is False

    mcp_res = live_pack.run_mcp_scenarios(
        runner=lambda sc, trial: {
            "id": sc["id"],
            "trial": trial,
            "outcome": "SUCCESS",
            "elapsed_s": 0.4,
            "notes": sc["expect"],
        },
        reps=3,
    )
    assert len(mcp_res) == 9  # M1, M2, M3 x 3 reps

    md = live_pack.render_live_pack_report(
        {
            "timestamp_utc": "2026-12-07T00:00:00Z",
            "self_test": {"ok": True},
            "gui_results": [],
            "ui_checklist": [],
            "eval_status": "NOT_RUN",
            "mcp_results": mcp_res,
            "doctor_snapshot": {"status": "OK"},
        }
    )
    assert "## MCP Scenarios" in md
    assert "| M1 | 1 | SUCCESS |" in md
    assert "## Doctor Snapshot" in md
