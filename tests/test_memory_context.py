"""Memory and context for every model call: one measured budget, real turns."""

from __future__ import annotations

from types import SimpleNamespace

from src.agent.context_window import MAX_NUM_CTX, prompt_token_budget, resolve_num_ctx
from src.agent.request_brief import _turn_blob


def test_prompt_budget_is_measured_against_the_model_window():
    configured = resolve_num_ctx()
    assert prompt_token_budget() == int(configured * 0.75)
    small = prompt_token_budget(model_limit=1024)
    assert small == int(min(configured, 1024) * 0.75)
    assert prompt_token_budget(model_limit=MAX_NUM_CTX * 10) == int(configured * 0.75)


def _msg(role: str, content: str):
    return SimpleNamespace(role=role, content=content)


def test_turn_blob_keeps_agent_replies_not_only_user_messages():
    rows = [
        _msg("user", "play lofi beats in firefox"),
        _msg("agent", "Opened the page."),
        _msg("user", "make it a playlist"),
    ]
    blob = _turn_blob(rows, budget_tokens=512)
    assert blob.index("User: play lofi beats in firefox") < blob.index(
        "Assistant: Opened the page."
    )
    assert blob.index("Assistant: Opened the page.") < blob.index(
        "User: make it a playlist"
    )


def test_turn_blob_fits_the_token_budget_keeping_the_newest_turns():
    long_turn = "word " * 400
    rows = [
        _msg("user", "first request"),
        _msg("assistant", long_turn),
        _msg("agent", "short reply"),
        _msg("system", "not a turn"),
    ]
    blob = _turn_blob(rows, budget_tokens=100)
    assert "short reply" in blob
    assert "first request" not in blob
    assert "not a turn" not in blob
    # 100 tokens of headroom, nothing over
    from src.agent.conversation_memory import estimate_tokens

    assert estimate_tokens(blob) <= 100


def test_turn_blob_is_empty_without_history():
    assert _turn_blob(None, budget_tokens=512) == ""
    assert _turn_blob([], budget_tokens=512) == ""
