"""Tests for Prompt 25 Part B: live-pack runners, no-runner failure, dry-run, report rates."""

from __future__ import annotations

import json

from scripts import live_pack


def test_no_runner_is_loud_and_never_a_silent_skip(monkeypatch):
    monkeypatch.setattr(
        live_pack, "runner_unavailable_reason", lambda: "Ollama is not reachable (test)"
    )
    mcp_rows = live_pack.run_mcp_scenarios(reps=1)
    forge_rows = live_pack.run_forge_scenarios(reps=1)

    assert len(mcp_rows) == len(live_pack.MCP_SCENARIOS)
    assert len(forge_rows) == len(live_pack.FORGE_SCENARIOS)
    for row in mcp_rows + forge_rows:
        assert row["outcome"] == "ERROR_NO_RUNNER"
        assert "Runner unavailable" in row["notes"]
        assert "ollama serve" in row["notes"]
        assert row["outcome"] != "SKIPPED_OFFLINE"


def test_runner_build_failure_is_reported_not_hidden(monkeypatch):
    monkeypatch.setattr(live_pack, "runner_unavailable_reason", lambda: None)

    def _boom():
        raise RuntimeError("gateway construction failed")

    monkeypatch.setattr(live_pack, "build_real_forge_runner", _boom)
    rows = live_pack.run_forge_scenarios(reps=1)
    assert all(r["outcome"] == "ERROR_NO_RUNNER" for r in rows)
    assert all("gateway construction failed" in r["first_error"] for r in rows)


def test_dry_run_uses_fake_runners_without_services(monkeypatch):
    def _forbidden():
        raise AssertionError("dry-run must not build real runners")

    monkeypatch.setattr(live_pack, "build_real_mcp_runner", _forbidden)
    monkeypatch.setattr(live_pack, "build_real_forge_runner", _forbidden)
    monkeypatch.setattr(live_pack, "runner_unavailable_reason", _forbidden)

    rows = live_pack.run_mcp_scenarios(reps=1, dry_run=True)
    rows += live_pack.run_forge_scenarios(reps=1, dry_run=True)
    assert rows and all(r["outcome"] == "SUCCESS" for r in rows)
    assert all("runner=dry_run" in r["notes"] for r in rows)


def test_runner_receives_scenario_and_trial_and_rows_are_complete(monkeypatch):
    seen = []

    def _runner(scenario, trial):
        seen.append((scenario["id"], trial))
        return {
            "id": scenario["id"],
            "trial": trial,
            "outcome": "SUCCESS",
            "elapsed_s": 0.1,
            "attempts_used": 1,
            "validation_failures": [],
            "first_error": "",
            "notes": json.dumps({"expect": scenario["expect"]}),
        }

    rows = live_pack.run_mcp_scenarios(runner=_runner, reps=2)
    assert seen == [(s["id"], t) for s in live_pack.MCP_SCENARIOS for t in (1, 2)]
    assert all(r["goal"] for r in rows)


def test_report_shows_self_test_check_lines_and_mcp_rate():
    from scripts.live_pack import render_live_pack_report

    md = render_live_pack_report({
        "timestamp_utc": "20261211T000000Z",
        "self_test": {
            "ok": False,
            "checks": {
                "desktop": {
                    "ok": True,
                    "foreground": "Untitled - Notepad",
                    "process": "notepad.exe",
                },
                "ollama": {"ok": False, "error": "model not installed"},
                "mcp": {"ok": True},
            },
        },
        "mcp_results": [
            {"id": "M1", "trial": 1, "outcome": "SUCCESS", "elapsed_s": 3.0,
             "notes": "ok"},
            {"id": "M1", "trial": 2, "outcome": "ERROR_NO_RUNNER", "elapsed_s": 0.0,
             "notes": "Runner unavailable: x"},
        ],
        "forge_results": [
            {"id": "F1", "trial": 1, "outcome": "FAILED", "attempts_used": 3,
             "validation_failures": ["sandbox_test: boom"], "elapsed_s": 1.2,
             "first_error": "boom"},
        ],
    })
    assert "## Self-Test Checks" in md
    assert "- desktop: **PASS**" in md
    assert "- ollama: **FAIL**" in md and "model not installed" in md
    assert "**MCP success rate:** 1/2 (50.0%)" in md
    assert "**Runner errors:** 1" in md
    assert "| F1 | 1 | FAILED |" in md


def test_warm_up_default_timeout_is_120_seconds():
    import inspect

    sig = inspect.signature(live_pack.warm_up_model)
    assert sig.parameters["timeout_seconds"].default == 120.0


def test_parse_args_accepts_dry_run():
    args = live_pack.parse_args(["--mcp", "--forge", "--dry-run"])
    assert args.dry_run is True
    assert live_pack.parse_args(["--mcp"]).dry_run is False
