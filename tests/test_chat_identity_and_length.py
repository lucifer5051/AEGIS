"""BUG 4 regressions: every chat path describes SAGE accurately.

The local model used to invent "Sage accounting software" because the system
prompts never said what the project is; long answers were also cut off by a
256-token default.
"""

from __future__ import annotations

from types import SimpleNamespace

from src.communication.identity import SAGE_IDENTITY


def test_identity_names_the_project_and_disowns_sage_accounting():
    assert "System for Autonomous Guidance & Execution" in SAGE_IDENTITY
    assert "not Sage accounting software" in SAGE_IDENTITY
    assert "TrustCore" in SAGE_IDENTITY
    assert "approval" in SAGE_IDENTITY.lower()
    assert "say so" in SAGE_IDENTITY


def test_friday_default_prompt_carries_identity():
    from src.communication.friday import DEFAULT_FRIDAY_SYSTEM_PROMPT

    assert SAGE_IDENTITY in DEFAULT_FRIDAY_SYSTEM_PROMPT


def test_friday_keeps_identity_for_custom_personalities():
    from src.communication.friday import FridayConversationHandler

    handler = FridayConversationHandler.__new__(FridayConversationHandler)

    class _Personality:
        custom_system_prompt = "You are a pirate assistant."
        tone = "dry"
        verbosity = "short"

    handler._personality = _Personality()
    context = SimpleNamespace(display_name="Web User", user_id="web-user")
    prompt = handler._build_system_prompt(context)
    assert SAGE_IDENTITY in prompt
    assert "pirate assistant" in prompt


def test_chat_fallback_prompt_carries_identity():
    # routes._conversation_request uses SAGE_IDENTITY when no handler is wired.
    import inspect

    from src.ui import routes

    source = inspect.getsource(routes)
    assert "system_prompt = SAGE_IDENTITY" in source


def test_central_brain_and_whatsapp_prompts_carry_identity():
    import inspect

    import src.brain.central_brain as cb
    import src.brain.whatsapp_router as wr

    assert "SAGE_IDENTITY" in inspect.getsource(cb)
    assert "SAGE_IDENTITY" in inspect.getsource(wr)


def test_chat_output_is_not_capped_at_256_tokens():
    import inspect

    from src.models.adapters import ollama

    source = inspect.getsource(ollama)
    assert "else 256" not in source
    assert "max(request.max_tokens or 0, 1024)" in source
