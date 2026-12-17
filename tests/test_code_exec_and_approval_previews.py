"""Tests for Prompt 22 Part A: HIGH-risk python_eval/dev_runner, env scrub, and approval previews."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.storage.database import initialize_runtime_database
from src.manager import StateStore, StepPlan, Supervisor, TaskState
from src.tools.broker import ToolBroker
from src.tools.builtin import (
    DEV_RUNNER_TOOL,
    PYTHON_EVAL_TOOL,
    build_approval_details,
    build_approval_preview,
    redact_arguments,
    register_builtin_tools,
)
from src.tools.models import ToolResultStatus
from src.trust import AutonomyTier, ActionRisk, build_trust_authority

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def _setup(tmp_path: Path, monkeypatch, tier: AutonomyTier = AutonomyTier.SUPERVISED):
    sage_home = tmp_path / "sage_home"
    workspace = tmp_path / "workspace"
    sage_home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("SAGE_HOME", str(sage_home))
    conn = initialize_runtime_database(tmp_path / "part_a.db", migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn, autonomy_tier=tier)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[workspace])
    store = StateStore(conn)
    sup = Supervisor(state_store=store, trust_authority=ta, tool_broker=broker)
    return conn, ta, broker, store, sup, workspace


def test_python_eval_and_dev_runner_require_approval_in_supervised(tmp_path, monkeypatch):
    assert PYTHON_EVAL_TOOL.risk == ActionRisk.CRITICAL
    assert DEV_RUNNER_TOOL.risk == ActionRisk.HIGH
    _, _, broker, _, _, workspace = _setup(tmp_path, monkeypatch, AutonomyTier.SUPERVISED)

    r1 = broker.invoke("python_eval", {"code": "print(1+1)"}, actor="owner")
    assert r1.status == ToolResultStatus.DENIED
    assert r1.approval_request_id is not None

    r2 = broker.invoke(
        "dev_runner", {"verification_type": "syntax", "code": "x = 1"}, actor="owner"
    )
    assert r2.status == ToolResultStatus.DENIED
    assert r2.approval_request_id is not None

    # Write-script-then-run chain cannot execute without approval
    script = workspace / "evil.py"
    w_res = broker.invoke(
        "file_write", {"path": str(script), "content": "print('ran')"}, actor="owner"
    )
    assert w_res.status == ToolResultStatus.SUCCESS
    run_res = broker.invoke(
        "python_eval", {"code": f"exec(open({repr(str(script))}).read())"}, actor="owner"
    )
    assert run_res.status == ToolResultStatus.DENIED


def test_python_eval_and_dev_runner_scrub_env_and_cap_output(tmp_path, monkeypatch):
    _, ta, broker, _, _, workspace = _setup(tmp_path, monkeypatch, AutonomyTier.FULL_BOUNDED)
    monkeypatch.setenv("AEGIS_CANARY_TOKEN", "canary_env_secret_7711")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    res = broker.invoke(
        "python_eval",
        {
            "code": (
                "import os, sys; "
                "print('CANARY=' + str(os.environ.get('AEGIS_CANARY_TOKEN'))); "
                "print('PROXY=' + str(os.environ.get('HTTP_PROXY'))); "
                "print('ISO=' + str(sys.flags.isolated))"
            )
        },
        actor="owner",
    )
    # python_eval is CRITICAL: it stays denied until the owner approves this request.
    assert res.status == ToolResultStatus.DENIED
    assert res.approval_request_id is not None
    ta._approval_store.approve_request(res.approval_request_id, actor="owner")
    res = broker.invoke(
        "python_eval",
        {
            "code": (
                "import os, sys; "
                "print('CANARY=' + str(os.environ.get('AEGIS_CANARY_TOKEN'))); "
                "print('PROXY=' + str(os.environ.get('HTTP_PROXY'))); "
                "print('ISO=' + str(sys.flags.isolated))"
            )
        },
        actor="owner",
        approval_request_id=res.approval_request_id,
    )
    assert res.status == ToolResultStatus.SUCCESS
    assert "CANARY=None" in res.output
    assert "PROXY=None" in res.output
    assert "ISO=1" in res.output

    # 20 KB output cap
    big = broker.invoke("python_eval", {"code": "print('Z' * 30000)"}, actor="owner")
    assert big.status == ToolResultStatus.DENIED
    ta._approval_store.approve_request(big.approval_request_id, actor="owner")
    big = broker.invoke(
        "python_eval",
        {"code": "print('Z' * 30000)"},
        actor="owner",
        approval_request_id=big.approval_request_id,
    )
    assert big.status == ToolResultStatus.SUCCESS
    assert "[TRUNCATED_AT_20KB]" in big.output
    assert len(big.output.encode("utf-8")) < 22000


def test_research_query_blocks_network_without_capability(tmp_path, monkeypatch):
    _, _, broker, _, _, _ = _setup(tmp_path, monkeypatch, AutonomyTier.SUPERVISED)
    res = broker.invoke(
        "research_query",
        {"query": "python unittest", "network_permitted": True},
        actor="owner",
    )
    assert res.status == ToolResultStatus.ERROR


def test_approval_previews_stored_truncated_and_redacted(tmp_path, monkeypatch):
    _, ta, _, store, sup, workspace = _setup(tmp_path, monkeypatch, AutonomyTier.SUPERVISED)
    canary_secret = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"
    long_code = f"key = '{canary_secret}'\n" + ("x = 1\n" * 300)

    task = sup.submit_goal("Run python snippet")
    sup.plan_task(
        task.task_id,
        [
            StepPlan(
                action_name="process.run",
                tool_name="python_eval",
                arguments={"code": long_code},
            )
        ],
    )
    paused = sup.execute_task(task.task_id)
    assert paused.state == TaskState.AWAITING_APPROVAL

    pending = ta._approval_store.list_pending()
    assert len(pending) == 1
    summary = pending[0].parameters_summary
    assert summary.startswith("python_eval code: ")
    assert canary_secret not in summary
    assert len(summary) <= 825

    # Check bidi/control stripping and file_write overwrite flag
    existing = workspace / "exist.txt"
    existing.write_text("old", encoding="utf-8")
    fw_prev = build_approval_preview(
        "file_write",
        {"path": str(existing), "content": "hi\u202e\x07there " + ("a" * 300)},
    )
    assert "overwrite=True" in fw_prev
    assert "\u202e" not in fw_prev
    assert "\x07" not in fw_prev
    assert len(fw_prev) <= 460


def test_approval_details_describe_the_validated_step(tmp_path, monkeypatch):
    """BUG 2 regression: the approval screen reads the step that will run, with secrets redacted."""
    from src.manager.supervisor import StepState

    _, ta, _, store, sup, workspace = _setup(tmp_path, monkeypatch, AutonomyTier.SUPERVISED)
    target = workspace / "plan.md"

    task = sup.submit_goal("Run a script")
    sup.plan_task(
        task.task_id,
        [
            StepPlan(
                action_name="code.execute",
                tool_name="python_eval",
                arguments={"code": "print('hello')"},
            )
        ],
    )
    paused = sup.execute_task(task.task_id)
    assert paused.state == TaskState.AWAITING_APPROVAL
    request = ta._approval_store.list_pending()[0]

    described = sup.describe_approval_request(task.task_id, request.request_id)
    assert described is not None
    assert described["tool_name"] == "python_eval"
    assert described["arguments"] == {"code": "print('hello')"}
    assert described["binding_sha256"]
    step = store.get_step(described["step_id"])
    assert getattr(step.state, "value", step.state) == StepState.AWAITING_APPROVAL.value

    details = build_approval_details(
        described["tool_name"],
        described["arguments"],
        request.action_risk_level,
        step_id=described["step_id"],
        binding_sha256=described["binding_sha256"],
    )
    assert details["action"].startswith("Run a Python snippet")
    assert details["target"] == "local Python process"
    assert details["arguments"] == {"code": "print('hello')"}
    assert details["risk"] == str(request.action_risk_level).upper()
    assert details["reversible"] is False
    assert details["binding"] == described["binding_sha256"][:16]
    assert details["available"] is True


def test_approval_details_redact_secrets_and_mark_irreversible_actions(tmp_path):
    details = build_approval_details(
        "python_eval", {"code": "print(1)", "api_key": "sk-live-123"}, "HIGH"
    )
    assert details["arguments"]["api_key"] == "[REDACTED]"
    assert "sk-live-123" not in str(details["arguments"])
    assert details["reversible"] is False

    mail = build_approval_details("email_send", {"to": "a@example.com", "subject": "Hi"}, "HIGH")
    assert mail["target"] == "a@example.com"
    assert mail["reversible"] is False

    existing = tmp_path / "keep.txt"
    existing.write_text("old", encoding="utf-8")
    overwrite = build_approval_details("file_write", {"path": str(existing), "content": "new"}, "MEDIUM")
    assert overwrite["action"].startswith("Overwrite the existing file")
    assert overwrite["reversible"] is False

    assert redact_arguments({"password": "hunter2"}) == {"password": "[REDACTED]"}


def test_rejecting_an_approval_runs_nothing(tmp_path, monkeypatch):
    _, ta, _, store, sup, workspace = _setup(tmp_path, monkeypatch, AutonomyTier.SUPERVISED)
    marker = workspace / "should-not-exist.txt"

    task = sup.submit_goal("Run a script")
    sup.plan_task(
        task.task_id,
        [StepPlan(action_name="code.execute", tool_name="python_eval",
                  arguments={"code": f"open(r'{marker}', 'w').write('ran')"})],
    )
    paused = sup.execute_task(task.task_id)
    assert paused.state == TaskState.AWAITING_APPROVAL
    request = ta._approval_store.list_pending()[0]
    described = sup.describe_approval_request(task.task_id, request.request_id)
    assert described is not None

    sup.reject_step(paused.task_id, described["step_id"], reason="test rejection")

    assert not marker.exists()
    steps = store.list_task_steps(paused.task_id)
    assert getattr(steps[0].state, "value", steps[0].state) == "FAILED"
    assert "test rejection" in (steps[0].result_summary or "")
    assert store.get_task(paused.task_id).state == TaskState.FAILED
    assert ta._approval_store.list_pending() == []


def test_approval_details_describe_opening_a_web_page():
    details = build_approval_details(
        "windows.open_local_file", {"path": "https://www.youtube.com", "app": "browser"}, "HIGH"
    )
    assert details["action"] == "Open the web page “https://www.youtube.com” in the browser"
    assert details["target"] == "https://www.youtube.com"
    assert details["reversible"] is True
