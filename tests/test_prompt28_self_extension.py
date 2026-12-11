"""Prompt 28 Phase 5: forge-from-task and owner-approved proposals."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.agent.proposals import ProposalError, ProposalStore
from src.tools.proposal_tools import _ProposeChangeHandler

VALID_SPEC = json.dumps(
    {
        "name": "count_words",
        "description": "Count words in text.",
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "code": "def run(args):\n    return {'count': len(str(args.get('text', '')).split())}\n",
        "test_cases": [{"args": {"text": "hello brave world"}, "expected": {"count": 3}}],
    }
)


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    return ProposalStore(tmp_path / "proposals")


# --------------------------------------------------------------------------
# 5.2 proposals
# --------------------------------------------------------------------------


def test_proposal_is_written_but_nothing_is_applied(store):
    prop = store.create(
        kind="config",
        title="Use L3",
        reason="fewer prompts",
        patch={"autonomy_profile": {"tier": "SUPERVISED"}},
    )
    md = (store.root / f"{prop.id}.md").read_text(encoding="utf-8")
    assert prop.status == "pending"
    assert "## Proposed config patch" in md
    assert f"sage proposals approve {prop.id}" in md
    assert "\"tier\": 2" in md  # friendly tier name coerced to the enum value
    assert [p.id for p in store.list(status="pending")] == [prop.id]


def test_unknown_section_and_bad_value_are_rejected_before_writing(store):
    with pytest.raises(ProposalError):
        store.create(kind="config", title="x", patch={"not_a_section": {}})
    with pytest.raises(ProposalError):
        store.create(kind="config", title="x", patch={"autonomy_profile": {"tier": "SIDEWAYS"}})
    with pytest.raises(ProposalError):
        store.create(kind="config", title="x", patch={"autonomy_profile": {"not_a_field": 1}})
    assert store.list() == []


def test_approve_returns_steps_and_moves_the_file(store):
    prop = store.create(kind="config", title="num_ctx", patch={"autonomy_profile": {"tier": 2}})
    result = store.approve(prop.id)
    assert "restart" in " ".join(result["steps"]).lower()
    assert store.list(status="pending") == []
    assert (store.root / "applied" / f"{prop.id}.decision.txt").exists()


def test_reject_moves_the_proposal_and_changes_nothing(store):
    prop = store.create(kind="docs", title="Rewrite README", after="new text")
    store.reject(prop.id)
    assert store.list(status="pending") == []
    assert (store.root / "rejected" / f"{prop.id}.md").exists()
    with pytest.raises(ProposalError):
        store.get(prop.id)


def test_propose_change_tool_returns_an_id_and_never_approves(store):
    handler = _ProposeChangeHandler(store)
    payload = json.loads(
        handler(
            {
                "title": "Raise num_ctx",
                "reason": "long docs",
                "kind": "config",
                "patch_json": json.dumps({"autonomy_profile": {"tier": 3}}),
            }
        )
    )
    assert payload["ok"] is True
    assert payload["status"] == "pending"
    assert store.get(payload["id"]).status == "pending"

    bad = json.loads(handler({"title": "x", "reason": "y", "patch_json": "{not json"}))
    assert bad["ok"] is False and "not valid JSON" in bad["error"]


# --------------------------------------------------------------------------
# 5.1 forge-from-task
# --------------------------------------------------------------------------


def _gateway(replies: Any) -> MagicMock:
    idx = {"i": 0}

    def _gen(model_req=None, *args, **kwargs):
        i = idx["i"]
        idx["i"] += 1
        text = replies[min(i, len(replies) - 1)]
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


def test_forge_from_task_ends_in_needs_approval_not_activation(tmp_path):
    from src.runtime import SageApplication
    from src.trust import AutonomyTier

    db = tmp_path / "runtime.db"
    app = SageApplication(db_path=db, migrations_dir=Path("migrations"), model_gateway=_gateway([VALID_SPEC]))
    app.start()
    try:
        from src.trust.policy import PolicyEngine

        policy = getattr(app.trust_authority, "_policy", None) or getattr(app.trust_authority, "policy", None)
        if policy is not None:
            policy.set_autonomy_tier(AutonomyTier.SUPERVISED)
        result = app.start_forge_install("count the words in a text", actor="cli_user")
        outcome = result["outcome"]
        assert outcome.success is True
        assert result["approval_request"] is not None
        # The skill exists only as a pending install - nothing is callable yet.
        installed = (
            app._tool_broker.list_tools() if hasattr(app._tool_broker, "list_tools") else []
        )
        names = [getattr(t, "name", str(t)) for t in installed]
        assert "count_words" not in names
    finally:
        app.stop()


def test_forge_spec_parse_error_is_reported_not_raised_raw():
    from src.forge.spec import ForgeSpecError, parse_forge_spec

    with pytest.raises(ForgeSpecError) as exc:
        parse_forge_spec('{"name": "x", "code": "def run(args):\n  return {"a": 1}"}')
    assert "not valid JSON" in str(exc.value)
