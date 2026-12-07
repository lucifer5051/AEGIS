"""Fast offline tests for Prompt 24 Phase 2 (Skill Forge MVP + live_pack --forge)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List
from unittest.mock import MagicMock

import pytest

UPPER_SPEC_JSON = json.dumps({
    "name": "to_uppercase",
    "description": "Convert input text to uppercase.",
    "input_schema": {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "Input text"}},
        "required": ["text"],
    },
    "code": "def run(args):\n    # CANARY_CODE_NEVER_IN_LOGS_987\n    return {'result': str(args.get('text', '')).upper()}\n",
    "test_cases": [
        {"args": {"text": "hello world"}, "expected": {"result": "HELLO WORLD"}},
    ],
})


def _make_gateway(fn_or_replies: Any) -> MagicMock:
    idx = {"i": 0}

    def _gen(model_req=None, *args, **kwargs):
        if callable(fn_or_replies):
            text = fn_or_replies(model_req)
        else:
            i = idx["i"]
            idx["i"] += 1
            text = fn_or_replies[min(i, len(fn_or_replies) - 1)]
        return SimpleNamespace(
            content=text,
            text=text,
            finish_reason="stop",
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            execution_duration_ms=1.0,
            first_token_duration_ms=0.5,
            model_id="stub-local",
            provider_id="stub",
        )

    gw = MagicMock()
    gw.generate.side_effect = _gen
    return gw


def test_forge_success_flow_through_sage_application_and_approval(tmp_path, caplog):
    from src.runtime import SageApplication
    from src.trust import AutonomyTier

    caplog.set_level(logging.DEBUG)
    goal = "uppercase 'hello world'"

    def _dispatch(req):
        meta = getattr(req, "metadata", {}) or {}
        if meta.get("forge"):
            return UPPER_SPEC_JSON
        p = getattr(req, "prompt", "")
        hist = p.split("History:", 1)[1] if "History:" in p else ""
        if "forged.to_uppercase" in hist:
            return json.dumps({"final": "HELLO WORLD"})
        return json.dumps({"tool": "forged.to_uppercase", "arguments": {"text": "hello world"}})

    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_gateway(_dispatch),
        mcp_enabled=False,
        forge_enabled=True,
        forge_data_dir=tmp_path,
    )
    app.start()
    app.trust_authority._policy.set_autonomy_tier(AutonomyTier.SUPERVISED)
    try:
        # 1. CapabilityGap -> offers Build it? [y/N]
        res1 = app.supervisor.execute_goal(goal, actor="cli_user")
        assert res1.success is False
        assert "Build it? [y/N]" in res1.synthesis

        # 2. Start forge -> pauses on CRITICAL forge_install approval with code preview
        events: List[str] = []
        f_res = app.start_forge_install(goal, actor="cli_user", progress_cb=lambda s, _: events.append(s))
        assert f_res["outcome"].success is True
        assert "attempt" in events and "validating" in events and "testing" in events and "awaiting_approval" in events

        req = f_res["approval_request"]
        task_rec = f_res["task_record"]
        assert req is not None and req.action_name == "forge.install"
        assert req.action_risk_level == "CRITICAL"
        assert "to_uppercase" in req.parameters_summary
        assert "def run(args):" in req.parameters_summary

        # 3. Approve & resume forge_install -> registers forged.to_uppercase as MEDIUM
        for s in app._state_store.list_task_steps(task_rec.task_id):
            if s.state.value == "AWAITING_APPROVAL":
                app.supervisor.approve_step(task_rec.task_id, s.step_id, actor="cli_user")
        resumed = app.supervisor.resume_task(task_rec.task_id, actor="cli_user")
        assert resumed.state.value == "COMPLETED"

        tools = app._tool_broker.list_tools()
        assert "forged.to_uppercase" in tools
        assert tools["forged.to_uppercase"].risk.value == "MEDIUM"

        # 4. Re-run original task -> completes via forged.to_uppercase
        res2 = app.supervisor.execute_goal(goal, actor="cli_user")
        assert res2.success is True
        assert "HELLO WORLD" in res2.synthesis

        # 5. Code canary never appears in logs or audit_records
        assert "CANARY_CODE_NEVER_IN_LOGS_987" not in caplog.text
        audit_rows = app._conn.execute("SELECT telemetry_json FROM audit_records").fetchall()
        for (tj,) in audit_rows:
            assert "CANARY_CODE_NEVER_IN_LOGS_987" not in (tj or "")
    finally:
        app.stop()


def test_validator_rejects_every_forbidden_construct():
    from src.forge.validator import validate_skill_code

    cases = [
        ("import_os", "import os\ndef run(args):\n    return {'x': 1}\n", "FORGE_IMPORT"),
        ("open_call", "def run(args):\n    f = open('a.txt')\n    return {'x': 1}\n", "FORGE_CALL"),
        ("dunder_import", "def run(args):\n    __import__('os')\n    return {'x': 1}\n", "FORGE_CALL"),
        ("eval_call", "def run(args):\n    return {'x': eval('1+1')}\n", "FORGE_CALL"),
        ("dunder_attr", "def run(args):\n    return {'x': ().__class__}\n", "FORGE_DUNDER"),
        ("getattr_computed", "def run(args):\n    k = 'a'\n    return {'x': getattr(args, k)}\n", "FORGE_CALL"),
        ("lambda_dunder", "f = lambda x: x.__class__\ndef run(args):\n    return {'x': str(f(1))}\n", "FORGE_DUNDER"),
        ("global_stmt", "X = 1\ndef run(args):\n    global X\n    return {'x': X}\n", "FORGE_GLOBAL"),
        ("two_run_funcs", "def run(args):\n    return {'a': 1}\ndef run(args):\n    return {'a': 2}\n", "FORGE_ENTRY"),
        ("oversize", "def run(args):\n    return {'a': '" + ("x" * 6001) + "'}\n", "FORGE_LENGTH"),
    ]
    for label, code, expected_code in cases:
        res = validate_skill_code(code)
        assert res.valid is False, f"{label} should fail"
        assert res.pure is False
        assert expected_code in {v.code for v in res.violations}, f"{label}: got {[v.code for v in res.violations]}"


def test_sandbox_timeout_and_env_canary(monkeypatch):
    from src.forge.sandbox import ForgeSandboxError, ForgeSandboxTimeoutError, run_in_sandbox

    monkeypatch.setenv("SAGE_FORGE_SECRET_CANARY", "top_secret_123")

    with pytest.raises(ForgeSandboxTimeoutError):
        run_in_sandbox("def run(args):\n    while True:\n        pass\n", {}, timeout_seconds=0.4)

    # Child cannot import os or see canary
    with pytest.raises(ForgeSandboxError):
        run_in_sandbox("import os\ndef run(args):\n    return {'v': os.environ.get('SAGE_FORGE_SECRET_CANARY')}\n", {})


def test_forge_retry_on_failing_test_and_attempt_cap():
    from src.forge.forge import ForgeOrchestrator

    prompts: List[str] = []
    bad_test_spec = json.dumps({
        "name": "bad_upper",
        "description": "Upper",
        "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        "code": "def run(args):\n    return {'result': 'wrong'}\n",
        "test_cases": [{"args": {"text": "hi"}, "expected": {"result": "HI"}}],
    })

    def _rec(req):
        prompts.append(req.prompt)
        if len(prompts) == 1:
            return bad_test_spec
        return UPPER_SPEC_JSON

    orch = ForgeOrchestrator(model_gateway=_make_gateway(_rec))
    out = orch.forge_for_task("upper", [])
    assert out.success is True
    assert len(prompts) == 2
    assert "expected={'result': 'HI'}, actual={'result': 'wrong'}" in prompts[1]

    # Attempt cap returns concise failure
    orch_fail = ForgeOrchestrator(model_gateway=_make_gateway([bad_test_spec, bad_test_spec, bad_test_spec]))
    fail_out = orch_fail.forge_for_task("upper", [])
    assert fail_out.success is False
    assert "What I tried" in fail_out.summary


def test_denying_install_tamper_detection_restart_rate_limit_and_disabled(tmp_path):
    from src.forge.forge import ForgeRateLimitError
    from src.runtime import SageApplication
    from src.trust import AutonomyTier

    # 1. Denying forge_install writes no files and registers nothing
    app = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_gateway([UPPER_SPEC_JSON]),
        mcp_enabled=False,
        forge_enabled=True,
        forge_data_dir=tmp_path,
    )
    app.start()
    app.trust_authority._policy.set_autonomy_tier(AutonomyTier.SUPERVISED)
    try:
        f_res = app.start_forge_install("upper", actor="cli_user")
        task_rec = f_res["task_record"]
        for s in app._state_store.list_task_steps(task_rec.task_id):
            if s.state.value == "AWAITING_APPROVAL":
                app.supervisor.reject_step(task_rec.task_id, s.step_id, actor="cli_user", reason="no")
        assert "forged.to_uppercase" not in app._tool_broker.list_tools()
        assert not (tmp_path / "forged_skills" / "to_uppercase").exists()

        # 2. Approve and install
        f_res2 = app.start_forge_install("upper", actor="cli_user")
        t2 = f_res2["task_record"]
        for s in app._state_store.list_task_steps(t2.task_id):
            if s.state.value == "AWAITING_APPROVAL":
                app.supervisor.approve_step(t2.task_id, s.step_id, actor="cli_user")
        app.supervisor.resume_task(t2.task_id, actor="cli_user")
        assert "forged.to_uppercase" in app._tool_broker.list_tools()

        # 3. Rate limit (4th request within an hour raises ForgeRateLimitError)
        app.start_forge_install("upper 3", actor="cli_user")
        with pytest.raises(ForgeRateLimitError):
            app.start_forge_install("upper 4", actor="cli_user")
    finally:
        app.stop()

    # 4. Restart re-registers valid skill
    app2 = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_gateway([UPPER_SPEC_JSON]),
        mcp_enabled=False,
        forge_enabled=True,
        forge_data_dir=tmp_path,
    )
    app2.start()
    try:
        assert "forged.to_uppercase" in app2._tool_broker.list_tools()
    finally:
        app2.stop()

    # 5. Tamper with skill.py -> restart skips it and records audit
    (tmp_path / "forged_skills" / "to_uppercase" / "skill.py").write_text("def run(args):\n    return {'tampered': True}\n", encoding="utf-8")
    app3 = SageApplication(
        db_path=tmp_path / "sage.db",
        model_gateway=_make_gateway([UPPER_SPEC_JSON]),
        mcp_enabled=False,
        forge_enabled=True,
        forge_data_dir=tmp_path,
    )
    app3.start()
    try:
        assert "forged.to_uppercase" not in app3._tool_broker.list_tools()
        assert len(app3._forge_startup_report["skipped"]) == 1
        rows = app3._conn.execute(
            "SELECT policy_rule_id FROM audit_records WHERE target_entity_id='to_uppercase'"
        ).fetchall()
        assert any(r[0] == "FORGE_SHA256_MISMATCH" for r in rows)
    finally:
        app3.stop()

    # 6. Disabled by config
    app_off = SageApplication(
        db_path=tmp_path / "sage_off.db",
        model_gateway=_make_gateway([UPPER_SPEC_JSON]),
        mcp_enabled=False,
        forge_enabled=False,
        forge_data_dir=tmp_path,
    )
    app_off.start()
    try:
        gap_res = app_off.supervisor.execute_goal("unknown task xyzzy", actor="cli_user")
        assert "Build it? [y/N]" not in gap_res.synthesis
        with pytest.raises(RuntimeError):
            app_off.start_forge_install("unknown task xyzzy", actor="cli_user")
    finally:
        app_off.stop()


def test_forge_cli_and_live_pack_forge_flag(tmp_path, capsys):
    from scripts import live_pack
    from src.cli import handle_forge_cli
    from src.forge.spec import ForgeSpec, ForgeTestCase
    from src.forge.store import ForgedSkillStore

    store = ForgedSkillStore(tmp_path)
    store.install(
        ForgeSpec(
            name="demo_upper",
            description="Uppercase helper",
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
            code="def run(args):\n    return {'result': str(args['text']).upper()}\n",
            test_cases=[ForgeTestCase(args={"text": "a"}, expected={"result": "A"})],
        ),
        pure=True,
    )
    assert handle_forge_cli(["list"], data_dir=tmp_path) == 0
    assert "demo_upper" in capsys.readouterr().out
    assert handle_forge_cli(["show", "demo_upper"], data_dir=tmp_path) == 0
    assert "def run(args):" in capsys.readouterr().out
    assert handle_forge_cli(["remove", "demo_upper"], data_dir=tmp_path) == 0
    assert handle_forge_cli(["show", "demo_upper"], data_dir=tmp_path) == 1

    ns = live_pack.parse_args(["--forge"])
    assert ns.forge is True
    f_res = live_pack.run_forge_scenarios(
        runner=lambda sc, trial: {
            "id": sc["id"],
            "trial": trial,
            "outcome": "SUCCESS",
            "attempts_used": 1,
            "validation_failures": [],
            "elapsed_s": 0.5,
            "first_error": "",
        },
        reps=3,
    )
    assert len(f_res) == 9
    md = live_pack.render_live_pack_report({"timestamp_utc": "t", "self_test": {"ok": True}, "forge_results": f_res})
    assert "## Skill Forge Scenarios" in md
    assert "9/9 (100.0%)" in md
