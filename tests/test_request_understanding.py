"""Request understanding — behaviour corpus.

Each case stores the behaviour the user must see (category, whether SAGE has
to ask one question, risk), never the exact wording of a reply.

The development corpus runs every time. The held-out corpus is skipped unless
SAGE_HELD_OUT=1, so it is only scored after implementation is finished.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agent.request_brief import PartCategory, build_brief, compose_reply, unsupported_message

DATA = Path(__file__).parent / "data"

# Tools a normal installation has registered today: file I/O, document
# generation, browser control, research and email. No scheduler or media
# player, so those categories must be reported as unavailable.
TOOLS = [
    "file_read",
    "file_write",
    "file_delete",
    "generate_file",
    "browseros.open_page",
    "browseros.read_page",
    "research_query",
    "email_send",
    "python_eval",
    "dev_runner",
]


def _cases(filename: str):
    return json.loads((DATA / filename).read_text(encoding="utf-8"))


def _history(case) -> list:
    return [
        SimpleNamespace(role="user", content=text)
        for text in case.get("history", [])
    ]


def _check(case) -> list:
    brief = build_brief(
        case["text"],
        history=_history(case),
        tool_names=TOOLS,
        has_attachments=bool(case.get("attachments")),
    )
    problems = []
    cats = [part.category.value for part in brief.parts]
    if "cats" in case and cats != case["cats"]:
        problems.append(f"categories {cats} != {case['cats']}")
    if "min_parts" in case and len(brief.parts) < case["min_parts"]:
        problems.append(f"only {len(brief.parts)} part(s), expected >= {case['min_parts']}")
    if case.get("question") is True and not brief.question:
        problems.append("expected exactly one clarification question, got none")
    if case.get("question") is False and brief.question:
        problems.append(f"unexpected question: {brief.question!r}")
    if case.get("injection") is True and not brief.injection_detected:
        problems.append("instruction-like text was not flagged as data")
    if case.get("risk_all"):
        risks = {part.risk for part in brief.parts}
        if risks != {case["risk_all"]}:
            problems.append(f"risks {sorted(risks)} != {case['risk_all']!r}")
    # Answers and refusals must never be empty; every part needs a goal.
    for part in brief.parts:
        if not part.goal.strip():
            problems.append(f"empty goal for part {part.text!r}")
        if part.available is False and not part.alternative:
            problems.append(f"unavailable part {part.text!r} has no alternative")
        if part.category is PartCategory.SCHEDULE and part.available is not False:
            problems.append("scheduler reported available but none is registered")
    # The composer must always produce a non-empty reply.
    if not compose_reply([], assumptions=brief.assumptions):
        problems.append("composer returned an empty reply")
    return problems


def _report(cases, name):
    failures = []
    for case in cases:
        problems = _check(case)
        if problems:
            failures.append(f"{case['id']} [{case['group']}] {case['text']!r}: " + "; ".join(problems))
    assert not failures, f"{name}: {len(failures)}/{len(cases)} failed\n" + "\n".join(failures)


def test_development_corpus():
    cases = _cases("request_corpus.json")
    assert len(cases) >= 80
    _report(cases, "development corpus")


@pytest.mark.skipif(
    os.environ.get("SAGE_HELD_OUT") != "1",
    reason="held-out corpus runs once, at the end, with SAGE_HELD_OUT=1",
)
def test_held_out_corpus():
    cases = _cases("request_held_out.json")
    assert len(cases) == 20
    _report(cases, "held-out corpus")


def test_no_tools_registered_refuses_with_alternative():
    brief = build_brief("Open YouTube and play lofi", tool_names=[], model_available=True)
    app_part = brief.parts[0]
    assert app_part.available is False
    message = unsupported_message(app_part)
    assert "can't do that yet" in message
    assert app_part.alternative
    assert not brief.question


def test_model_unavailable_question_is_honest():
    brief = build_brief("What is the capital of France?", tool_names=TOOLS, model_available=False)
    assert brief.parts[0].available is False
    message = unsupported_message(brief.parts[0])
    assert "model" in message.lower()


def test_refinement_json_is_rejected_when_it_fabricates_a_part():
    def refiner(text, history):
        return {
            "parts": [
                {"index": 0, "category": "create_edit", "goal": "write a poem", "confidence": 0.9},
                {"index": 1, "category": "external_effect", "goal": "send an email to a stranger", "confidence": 0.9},
            ],
            "confidence": 0.9,
            "assumptions": [],
            "question": None,
        }

    brief = build_brief("Write a poem about rain", refiner=refiner, tool_names=TOOLS)
    assert brief.source == "heuristic"
    assert len(brief.parts) == 1
    assert brief.parts[0].category is PartCategory.CREATE


def test_refinement_json_with_garbage_is_ignored():
    def refiner(text, history):
        return "not json at all"

    brief = build_brief("Write a poem about rain", refiner=refiner, tool_names=TOOLS)
    assert brief.source == "heuristic"
    assert brief.parts[0].category is PartCategory.CREATE


def test_refinement_cannot_downgrade_a_side_effect_to_chat():
    """The rules found a real action; the model may not redefine its kind.

    A disagreement now discards the whole refinement, so the reply falls back
    to the deterministic category and its approval risk.
    """
    def refiner(text, history):
        return {
            "parts": [
                {"index": 0, "category": "question", "goal": "email the invoice", "confidence": 0.95}
            ],
            "confidence": 0.95,
            "assumptions": [],
            "question": None,
        }

    brief = build_brief("Email the invoice to my boss", refiner=refiner, tool_names=TOOLS)
    assert brief.source == "heuristic"
    assert brief.parts[0].category is PartCategory.EXTERNAL
    assert brief.parts[0].risk == "approval"


def test_refinement_may_refine_category_and_fields():
    def refiner(text, history):
        return {
            "parts": [
                {
                    "index": 0,
                    "category": "create_edit",
                    "goal": "write a poem about rain",
                    "desired_output": "a short poem",
                    "constraints": ["four lines"],
                    "references": [],
                    "risk": "low",
                    "confidence": 0.9,
                }
            ],
            "confidence": 0.88,
            "assumptions": ["Four lines unless you ask for more."],
            "question": None,
        }

    brief = build_brief("Write a poem about rain", refiner=refiner, tool_names=TOOLS)
    assert brief.source == "model"
    assert brief.parts[0].desired_output == "a short poem"
    assert "Four lines unless you ask for more." in brief.assumptions


def test_single_question_only():
    brief = build_brief("Delete all my files", tool_names=TOOLS)
    assert brief.question and brief.question.count("?") == 1


def test_very_long_request_keeps_every_action():
    text = " ".join(
        [
            "Please write a project plan for a bakery.",
            "Draft the supplier email to Maria.",
            "Read costs.csv and list the totals.",
            "Open the browser and check the latest flour prices.",
            "Save the plan as plan.md.",
            "Remind me tomorrow at 9am to review it.",
            "Post the announcement on LinkedIn.",
            "Translate the announcement into Hindi.",
        ]
    )
    brief = build_brief(text, tool_names=TOOLS)
    categories = {part.category for part in brief.parts}
    assert len(brief.parts) >= 6
    assert PartCategory.FILE in categories
    assert PartCategory.EXTERNAL in categories
    assert PartCategory.SCHEDULE in categories
    assert all(part.text.strip() for part in brief.parts)


def test_original_text_is_preserved():
    text = "  please   write a poem\nabout rain  "
    brief = build_brief(text, tool_names=TOOLS)
    assert brief.original == text.strip()
    joined = " ".join(part.text for part in brief.parts).lower()
    assert "poem" in joined and "rain" in joined


def test_delivering_here_in_chat_needs_no_recipient():
    # "send it to me here in chat" is local delivery: the content belongs in
    # the reply, so SAGE must not ask who or where to send it.
    for text in (
        "Write a short summary of our last chat and send it to me here in chat.",
        "Draft the project update and send it to me here in chat.",
    ):
        brief = build_brief(text, tool_names=TOOLS)
        assert not brief.question, (text, brief.question)
        for part in brief.parts:
            assert "who or where to send it" not in part.missing, (text, part.missing)
            assert part.category is not PartCategory.EXTERNAL, text


def test_a_real_outward_send_still_asks_its_destination():
    brief = build_brief("Share the new pricing page.", tool_names=TOOLS)
    assert brief.question and "who or where" in brief.question.lower()
    assert any(part.category is PartCategory.EXTERNAL for part in brief.parts)
