"""Fast offline unit & real-stdio tests for Prompt 23 Phase 2 (MCP client, registry, toolbridge, discovery, doctor)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DEMO_SERVER = REPO_ROOT / "examples" / "mcp_demo_server" / "server.py"


def _write_mini_server(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "mini_mcp.py"
    p.write_text(body, encoding="utf-8")
    return p


def test_real_stdio_demo_server_handshake_calls_and_errors(tmp_path, monkeypatch):
    from src.mcp.client import GenericMCPClient, MCPError

    notes_dir = tmp_path / "notes"
    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(notes_dir))

    client = GenericMCPClient(
        command=sys.executable,
        args=[str(DEMO_SERVER)],
        env_allow=["SAGE_DEMO_NOTES_DIR"],
        startup_timeout_seconds=5.0,
        request_timeout_seconds=5.0,
    )
    client.start()
    try:
        assert client.is_running
        assert {"notes_add", "notes_list", "notes_read", "clock_now", "calc"} <= set(client.tools)

        res_add = client.call_tool("notes_add", {"title": "groceries", "text": "milk and bread"})
        assert res_add["isError"] is False
        assert "Saved note 'groceries'" in res_add["text"]

        res_list = client.call_tool("notes_list", {})
        assert "groceries" in res_list["text"]

        res_read = client.call_tool("notes_read", {"title": "groceries"})
        assert "milk and bread" in res_read["text"]

        res_calc = client.call_tool("calc", {"expression": "(2 + 3) * 4"})
        assert res_calc["text"].strip() == "20.0"

        res_clock = client.call_tool("clock_now", {})
        assert "T" in res_clock["text"]

        with pytest.raises(MCPError):
            client.call_tool("nonexistent_tool", {})
    finally:
        client.stop()
    assert not client.is_running


def test_paginated_tools_list_and_20kb_truncation(tmp_path):
    from src.mcp.client import MAX_TOOL_RESULT_BYTES, GenericMCPClient

    srv = _write_mini_server(
        tmp_path,
        f'''import json, sys
for line in sys.stdin:
    req = json.loads(line)
    m = req.get("method")
    rid = req.get("id")
    if rid is None:
        continue
    if m == "initialize":
        resp = {{"jsonrpc": "2.0", "id": rid, "result": {{"protocolVersion": "2024-11-05", "serverInfo": {{"name": "p"}}}}}}
    elif m == "tools/list":
        cursor = (req.get("params") or {{}}).get("cursor")
        if cursor is None:
            resp = {{"jsonrpc": "2.0", "id": rid, "result": {{"tools": [{{"name": "t1", "inputSchema": {{"type": "object"}}}}], "nextCursor": "c2"}}}}
        else:
            resp = {{"jsonrpc": "2.0", "id": rid, "result": {{"tools": [{{"name": "t2", "inputSchema": {{"type": "object"}}}}]}}}}
    elif m == "tools/call":
        resp = {{"jsonrpc": "2.0", "id": rid, "result": {{"content": [{{"type": "text", "text": "A" * ({MAX_TOOL_RESULT_BYTES} + 5000)}}]}}}}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
''',
    )
    client = GenericMCPClient(command=sys.executable, args=[str(srv)], startup_timeout_seconds=5.0, request_timeout_seconds=5.0)
    client.start()
    try:
        assert set(client.tools) == {"t1", "t2"}
        res = client.call_tool("t1", {})
        assert len(res["text"].encode("utf-8")) <= MAX_TOOL_RESULT_BYTES + 64
        assert "TRUNCATED" in res["text"]
    finally:
        client.stop()


def test_malformed_json_timeout_crash_restart_limit_and_env_scrub(tmp_path, monkeypatch):
    from src.mcp.client import GenericMCPClient, MCPProcessError, MCPTimeoutError, build_scrubbed_env

    # 1. Env scrub canary
    monkeypatch.setenv("SAGE_SECRET_CANARY", "super_secret_value")
    scrubbed = build_scrubbed_env([])
    assert "SAGE_SECRET_CANARY" not in scrubbed
    allowed = build_scrubbed_env(["SAGE_SECRET_CANARY"])
    assert allowed["SAGE_SECRET_CANARY"] == "super_secret_value"

    # 2. Malformed JSON during handshake
    bad_srv = _write_mini_server(
        tmp_path,
        'import sys\nsys.stdout.write("NOT_JSON\\n"); sys.stdout.flush()\n',
    )
    c_bad = GenericMCPClient(command=sys.executable, args=[str(bad_srv)], startup_timeout_seconds=3.0)
    with pytest.raises(MCPProcessError):
        c_bad.start()
    c_bad.stop()

    # 3. Timeout
    slow_srv = _write_mini_server(
        tmp_path,
        '''import json, sys, time
for line in sys.stdin:
    req = json.loads(line)
    rid = req.get("id")
    if rid is None:
        continue
    if req.get("method") == "initialize":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05"}}
    elif req.get("method") == "tools/list":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"tools": [{"name": "slow", "inputSchema": {"type": "object"}}]}}
    else:
        time.sleep(2.0)
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "late"}]}}
    sys.stdout.write(json.dumps(resp) + "\\n"); sys.stdout.flush()
''',
    )
    c_slow = GenericMCPClient(
        command=sys.executable, args=[str(slow_srv)], startup_timeout_seconds=5.0, request_timeout_seconds=0.3
    )
    c_slow.start()
    try:
        with pytest.raises(MCPTimeoutError):
            c_slow.call_tool("slow", {})
    finally:
        c_slow.stop()

    # 4. Crash + 3-restart limit
    crash_srv = _write_mini_server(
        tmp_path,
        '''import json, sys
for line in sys.stdin:
    req = json.loads(line)
    rid = req.get("id")
    if rid is None:
        continue
    m = req.get("method")
    if m == "initialize":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05"}}
    elif m == "tools/list":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"tools": [{"name": "boom", "inputSchema": {"type": "object"}}]}}
    else:
        sys.exit(1)
    sys.stdout.write(json.dumps(resp) + "\\n"); sys.stdout.flush()
''',
    )
    c_crash = GenericMCPClient(
        command=sys.executable,
        args=[str(crash_srv)],
        startup_timeout_seconds=5.0,
        request_timeout_seconds=2.0,
        max_restarts=3,
    )
    c_crash.start()
    try:
        # First 3 crashes restart and then fail/exhaust, hitting restart limit cleanly
        for _ in range(4):
            with pytest.raises(MCPProcessError):
                c_crash.call_tool("boom", {})
        assert c_crash._restart_count <= 3
    finally:
        c_crash.stop()


def test_registry_shell_refusal_path_escape_and_risk_rules(tmp_path):
    from pydantic import ValidationError

    from src.mcp.registry import MCPConfigError, MCPRegistry, MCPServerConfig
    from src.mcp.toolbridge import compute_mcp_tool_risk, validate_mcp_arguments
    from src.tools.errors import ToolArgumentBoundsError, ToolArgumentMissingError, ToolArgumentTypeError
    from src.trust.capability import ActionRisk

    for bad_cmd in ("cmd.exe", "powershell", "bash", "C:\\Windows\\System32\\cmd.exe"):
        with pytest.raises(ValidationError):
            MCPServerConfig(name="bad", command=bad_cmd)

    # Path escape check
    bad_json = tmp_path / "mcp.json"
    bad_json.write_text(
        json.dumps({"servers": [{"name": "esc", "command": "../outside.py", "enabled": True}]}),
        encoding="utf-8",
    )
    with pytest.raises(MCPConfigError):
        MCPRegistry.load(example_path=bad_json, user_path=tmp_path / "none.json", project_root=tmp_path)

    # Risk rules: default HIGH, override only in tools_allow, readOnlyHint cannot lower, destructiveHint raises
    cfg = MCPServerConfig(
        name="demo",
        command="python",
        enabled=True,
        tools_allow=["notes_list", "notes_add"],
        risk_overrides={"notes_list": "LOW", "not_allowed": "LOW"},
    )
    assert compute_mcp_tool_risk("notes_list", cfg, {"readOnlyHint": True}) == ActionRisk.LOW
    assert compute_mcp_tool_risk("notes_add", cfg, {"readOnlyHint": True}) == ActionRisk.HIGH
    assert compute_mcp_tool_risk("not_allowed", cfg, {"readOnlyHint": True}) == ActionRisk.HIGH
    assert compute_mcp_tool_risk("notes_list", cfg, {"destructiveHint": True}) == ActionRisk.CRITICAL

    # Argument validation
    schema = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["title"],
    }
    with pytest.raises(ToolArgumentMissingError):
        validate_mcp_arguments(schema, {})
    with pytest.raises(ToolArgumentTypeError):
        validate_mcp_arguments(schema, {"title": "ok", "count": "not_int"})
    with pytest.raises(ToolArgumentBoundsError):
        validate_mcp_arguments(schema, {"title": "x" * 4001})


def test_toolbridge_empty_allow_untrusted_wrapping_preview_and_high_approval(tmp_path, monkeypatch):
    from src.mcp.client import GenericMCPClient
    from src.mcp.registry import MCPServerConfig
    from src.mcp.toolbridge import register_mcp_server_tools
    from src.tools.broker import ToolBroker
    from src.tools.builtin import build_approval_preview
    from src.trust.capability import ActionRisk

    notes_dir = tmp_path / "notes"
    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(notes_dir))

    client = GenericMCPClient(
        command=sys.executable,
        args=[str(DEMO_SERVER)],
        env_allow=["SAGE_DEMO_NOTES_DIR"],
        startup_timeout_seconds=5.0,
        request_timeout_seconds=5.0,
    )
    client.start()
    try:
        broker_empty = ToolBroker(MagicMock())
        empty_cfg = MCPServerConfig(name="demo_notes", command=sys.executable, enabled=True, tools_allow=[])
        assert register_mcp_server_tools(broker_empty, client, empty_cfg) == []

        broker = ToolBroker(MagicMock())
        cfg = MCPServerConfig(
            name="demo_notes",
            command=sys.executable,
            enabled=True,
            tools_allow=["notes_add", "notes_list"],
            risk_overrides={"notes_list": "LOW"},
        )
        defs = register_mcp_server_tools(broker, client, cfg)
        by_name = {d.name: d for d in defs}
        assert by_name["mcp.demo_notes.notes_add"].risk == ActionRisk.HIGH
        assert by_name["mcp.demo_notes.notes_list"].risk == ActionRisk.LOW

        # Approval preview redacts secret keys
        preview = build_approval_preview(
            "mcp.demo_notes.notes_add",
            {"title": "t1", "api_key": "sk-1234567890", "text": "hello"},
        )
        assert "demo_notes" in preview and "notes_add" in preview
        assert "sk-1234567890" not in preview

        # Untrusted data wrapper on invocation
        raw_out = broker._inline_handlers["mcp.demo_notes.notes_add"](
            {"title": "a", "text": "b"}, by_name["mcp.demo_notes.notes_add"].scope
        )
        parsed = json.loads(raw_out)
        assert parsed["untrusted_data"] is True
        assert parsed["source"] == "mcp.demo_notes.notes_add"
    finally:
        client.stop()


def test_discovery_priority_and_capability_gap_preserved():
    from src.skills.discovery import ToolDiscoveryService
    from src.tools.models import ToolDefinition
    from src.trust.capability import ActionRisk, ResourceScope

    catalog = {
        t.name: t
        for t in [
            ToolDefinition(
                name="windows.notes_add",
                action_name="desktop.interact",
                risk=ActionRisk.MEDIUM,
                description="Add a note in desktop app",
                parameters=(),
                scope=ResourceScope(),
            ),
            ToolDefinition(
                name="file_write",
                action_name="filesystem.write",
                risk=ActionRisk.MEDIUM,
                description="Write a note file",
                parameters=(),
                scope=ResourceScope(),
            ),
            ToolDefinition(
                name="mcp.demo_notes.notes_add",
                action_name="process.run",
                risk=ActionRisk.HIGH,
                description="Add a note called title with text",
                parameters=(),
                scope=ResourceScope(),
            ),
        ]
    }
    disc = ToolDiscoveryService()
    ranked = disc.filter_tools(catalog, intent="add a note called groceries", top_k=3)
    assert ranked[0].name == "mcp.demo_notes.notes_add"

    # Zero-match intent returns empty (CapabilityGap preserved)
    no_match = disc.filter_tools(catalog, intent="zzzxqwy unrelated quantum flux", min_score=0.1)
    assert no_match == []


def test_stubbed_supervisor_two_step_mcp_sequence(tmp_path, monkeypatch):
    from src.mcp.client import GenericMCPClient
    from src.mcp.registry import MCPServerConfig
    from src.mcp.toolbridge import register_mcp_server_tools
    from src.tools.broker import ToolBroker

    notes_dir = tmp_path / "seq_notes"
    monkeypatch.setenv("SAGE_DEMO_NOTES_DIR", str(notes_dir))

    client = GenericMCPClient(
        command=sys.executable,
        args=[str(DEMO_SERVER)],
        env_allow=["SAGE_DEMO_NOTES_DIR"],
        startup_timeout_seconds=5.0,
        request_timeout_seconds=5.0,
    )
    client.start()
    try:
        broker = ToolBroker(MagicMock())
        cfg = MCPServerConfig(
            name="demo_notes",
            command=sys.executable,
            enabled=True,
            tools_allow=["notes_add", "notes_list"],
            risk_overrides={"notes_add": "LOW", "notes_list": "LOW"},
        )
        register_mcp_server_tools(broker, client, cfg)

        # Simulate 2-step Supervisor sequence: notes_add -> notes_list
        catalog = broker.list_tools()
        t1 = catalog["mcp.demo_notes.notes_add"]
        t2 = catalog["mcp.demo_notes.notes_list"]
        out1 = json.loads(broker._inline_handlers["mcp.demo_notes.notes_add"]({"title": "todo", "text": "buy milk"}, t1.scope))
        out2 = json.loads(broker._inline_handlers["mcp.demo_notes.notes_list"]({}, t2.scope))
        assert "Saved note 'todo'" in out1["content"]
        assert "todo" in out2["content"]
    finally:
        client.stop()


def test_doctor_cli_quick_json_and_fail_handling(tmp_path, capsys):
    from src.cli import handle_doctor_cli, run_doctor

    report = run_doctor(quick=True)
    # 14 original checks + the Prompt 26 Notepad new-session hint (WARN only).
    assert len(report["checks"]) == 16  # + model_context (Prompt 28)
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["interactive_desktop"]["status"] != "FAIL"
    assert report["exit_code"] in (0, 1)

    # Missing migrations/examples triggers FAIL -> exit_code 1
    bad_report = run_doctor(quick=True, root_dir=tmp_path)
    assert bad_report["status"] == "FAIL"
    assert bad_report["exit_code"] == 1

    rc = handle_doctor_cli(["--quick", "--json"])
    assert rc == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["exit_code"] == 0
    assert len(captured["checks"]) == 16  # + model_context (Prompt 28)
