"""Prompt 28 Phase 3.2: bounded test-time reasoning loop."""

from __future__ import annotations

import json

from src.agent.reasoning import MAX_REPLANS, TestTimeReasoner, reasoner_from_config


class FakeModel:
    """Scripted completer: returns replies in order, records prompts."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt, max_tokens=200, thinking=False):
        self.prompts.append(prompt)
        if not self.replies:
            return "{}"
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_low_effort_never_calls_the_model():
    model = FakeModel([json.dumps({"subgoals": ["a"]})])
    r = TestTimeReasoner(model, effort="low")
    assert r.plan("do it") == []
    assert r.verify("goal", "answer", "obs") is None
    assert r.check(0, "obs") is None
    assert model.prompts == []


def test_plan_parses_subgoals_and_text():
    model = FakeModel([json.dumps({"subgoals": ["find file", "open it", "read line 3"]})])
    r = TestTimeReasoner(model, effort="medium", tool_names=["read_file"])
    subgoals = r.plan("read line 3 of notes.txt")
    assert subgoals == ["find file", "open it", "read line 3"]
    assert "1. find file" in r.plan_text()
    assert "read_file" in model.prompts[0]


def test_check_counts_replans_and_stops_at_budget():
    replies = [json.dumps({"subgoals": ["s1"]})]
    replies += [json.dumps({"satisfied": False, "why": "not yet"}) for _ in range(MAX_REPLANS + 2)]
    model = FakeModel(replies)
    r = TestTimeReasoner(model, effort="medium")
    r.plan("goal")
    assert r.check(0, "obs") is False
    assert r.check(0, "obs") is False
    # budget of replans exhausted -> no opinion, no more model calls
    calls_before = len(model.prompts)
    assert r.check(0, "obs") is None
    assert len(model.prompts) == calls_before
    assert r.state.replans == MAX_REPLANS


def test_verify_only_runs_at_high_effort_and_rewrites_on_disagreement():
    replies = [
        json.dumps({"agrees": True}),
        json.dumps({"agrees": False, "why": "evidence says otherwise"}),
        json.dumps({"answer": "It is 42, from the file, not 41."}),
    ]
    model = FakeModel(replies)
    high = TestTimeReasoner(model, effort="high")
    assert high.verify("goal", "42", "obs") is None  # agrees -> keep answer
    assert high.state.verified is True
    rewritten = high.verify("goal", "41", "file says 42")
    assert rewritten == "It is 42, from the file, not 41."

    medium = TestTimeReasoner(FakeModel([json.dumps({"agrees": False})]), effort="medium")
    assert medium.verify("goal", "x", "y") is None


def test_provider_failure_degrades_to_no_opinion():
    model = FakeModel([RuntimeError("ollama down") for _ in range(4)])
    r = TestTimeReasoner(model, effort="high")
    assert r.plan("goal") == []
    assert r.check(0, "obs") is None
    assert r.verify("goal", "a", "b") is None


def test_call_budget_is_enforced():
    r = TestTimeReasoner(FakeModel([json.dumps({"subgoals": ["x"]})] * 10), effort="high", max_calls=2)
    r.plan("goal")
    r.check(0, "obs")
    used = r.budget.used
    assert used <= 2
    r.check(0, "obs")
    assert r.budget.used == used
    assert r.summary()["call_budget"] == 2


def test_reasoner_from_config_defaults_to_low_and_honours_effort():
    assert reasoner_from_config(FakeModel([]), {}, []).effort == "low"
    assert reasoner_from_config(FakeModel([]), {"reasoning_effort": "HIGH"}, []).effort == "high"
    assert reasoner_from_config(FakeModel([]), {"reasoning_effort": "medium"}, []).effort == "medium"
    r = reasoner_from_config(FakeModel([]), {"reasoning_effort": "high", "reasoning_max_model_calls": 7}, [])
    assert r.budget.max_calls == 7
