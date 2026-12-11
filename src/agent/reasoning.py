"""Bounded test-time reasoning loop (Prompt 28 Phase 3.2).

docs say plainly: this is agent-level test-time compute. It does not change the
model's architecture.

Effort levels (config reasoning_effort):
  low    - current behaviour; the reasoner is disabled (zero extra calls).
  medium - one PLAN (numbered subgoals, max 6) kept for the task, then one-line
           CHECK after each step; on "no", one bounded retry/replan (max 2/task).
  high   - medium plus a final VERIFY pass; if it disagrees, one self-critique
           rewrite of the answer.

All extra calls use thinking OFF, short outputs, and share a hard per-task
budget of model calls (default 24). Failures degrade to "no opinion" - the
task never loops.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

VALID_EFFORTS = ("low", "medium", "high")
DEFAULT_MAX_CALLS = 24
MAX_SUBGOALS = 6
MAX_REPLANS = 2

_PLAN_PROMPT = (
    "Plan this task in at most 6 numbered subgoals. Reply with JSON only: "
    '{{"subgoals": ["...", "..."]}}\nGOAL: {goal}\nTOOLS: {tools}'
)
_CHECK_PROMPT = (
    "Did the observation satisfy the subgoal? Reply JSON only: "
    '{{"satisfied": true|false, "why": "one short line"}}\n'
    "SUBGOAL: {subgoal}\nOBSERVATION: {observation}"
)
_VERIFY_PROMPT = (
    "Compare the answer with the goal and observations. Reply JSON only: "
    '{{"agrees": true|false, "issue": "one short line"}}\n'
    "GOAL: {goal}\nANSWER: {answer}\nOBSERVATIONS: {observations}"
)
_CRITIQUE_PROMPT = (
    "Rewrite the answer so it truthfully addresses the goal, using only the "
    "observations. No new claims. Keep it short.\n"
    "GOAL: {goal}\nANSWER: {answer}\nOBSERVATIONS: {observations}"
)


class CallBudget:
    """Hard cap on total model calls for one task."""

    def __init__(self, max_calls: int = DEFAULT_MAX_CALLS) -> None:
        self.max_calls = max(0, int(max_calls))
        self.used = 0

    @property
    def exhausted(self) -> bool:
        return self.used >= self.max_calls

    def take(self) -> bool:
        if self.exhausted:
            return False
        self.used += 1
        return True


@dataclass
class ReasoningState:
    effort: str
    subgoals: List[str] = field(default_factory=list)
    checks: List[Dict[str, Any]] = field(default_factory=list)
    replans: int = 0
    verified: Optional[bool] = None
    events: List[str] = field(default_factory=list)


def _extract_json(text: str) -> Optional[dict]:
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text
    start, end = candidate.find("{"), candidate.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


class TestTimeReasoner:
    """Provider-agnostic reasoner. ``complete(prompt, max_tokens) -> str``."""

    def __init__(
        self,
        complete_fn: Any,
        effort: str = "low",
        max_calls: int = DEFAULT_MAX_CALLS,
        tool_names: Optional[List[str]] = None,
    ) -> None:
        effort = str(effort or "low").lower()
        self.effort = effort if effort in VALID_EFFORTS else "low"
        self.state = ReasoningState(effort=self.effort)
        self.budget = CallBudget(max_calls)
        self._complete = complete_fn
        self._tools = list(tool_names or [])
        self.plan_done = False

    @property
    def enabled(self) -> bool:
        return self.effort in ("medium", "high") and self._complete is not None

    def _ask(self, prompt: str, max_tokens: int = 200) -> Optional[str]:
        if not self.enabled or not self.budget.take():
            return None
        try:
            return self._complete(prompt, max_tokens=max_tokens, thinking=False)
        except TypeError:
            try:
                return self._complete(prompt)
            except Exception as exc:  # pragma: no cover - provider specific
                logger.warning("test-time reasoning call failed: %s", exc)
                return None
        except Exception as exc:  # pragma: no cover - provider specific
            logger.warning("test-time reasoning call failed: %s", exc)
            return None

    # ------------------------------------------------------------------ plan
    def plan(self, goal: str) -> List[str]:
        if not self.enabled or self.plan_done:
            return self.state.subgoals
        self.plan_done = True
        raw = self._ask(
            _PLAN_PROMPT.format(goal=goal, tools=", ".join(self._tools[:40])), max_tokens=220
        )
        parsed = _extract_json(raw or "")
        subgoals = parsed.get("subgoals") if parsed else None
        if isinstance(subgoals, list):
            cleaned = [str(s).strip() for s in subgoals if str(s).strip()][:MAX_SUBGOALS]
            self.state.subgoals = cleaned
            if cleaned:
                self.state.events.append(f"PLAN: {len(cleaned)} subgoal(s)")
        return self.state.subgoals

    def plan_text(self) -> str:
        if not self.state.subgoals:
            return ""
        lines = ["PLAN (subgoals):"]
        lines.extend(f"{i}. {s}" for i, s in enumerate(self.state.subgoals, 1))
        return "\n".join(lines)

    # ----------------------------------------------------------------- check
    def check(self, step_index: int, observation: str) -> Optional[bool]:
        """Return True/False, or None when no opinion (budget/effort/parse)."""
        if not self.enabled or self.state.replans >= MAX_REPLANS:
            return None
        subgoal = (
            self.state.subgoals[step_index]
            if step_index < len(self.state.subgoals)
            else (self.state.subgoals[-1] if self.state.subgoals else "")
        )
        raw = self._ask(
            _CHECK_PROMPT.format(subgoal=subgoal or "(none)", observation=str(observation)[:1200]),
            max_tokens=80,
        )
        parsed = _extract_json(raw or "")
        if not parsed or not isinstance(parsed.get("satisfied"), bool):
            return None
        satisfied = bool(parsed["satisfied"])
        self.state.checks.append(
            {"step": step_index, "satisfied": satisfied, "why": str(parsed.get("why", ""))[:200]}
        )
        self.state.events.append(f"CHECK {step_index}: {'yes' if satisfied else 'no'}")
        if not satisfied:
            self.state.replans += 1
            self.state.events.append(f"REPLAN {self.state.replans}/{MAX_REPLANS}")
        return satisfied

    # ---------------------------------------------------------------- verify
    def verify(self, goal: str, answer: str, observations: str) -> Optional[str]:
        """High effort only. Returns a rewritten answer or None."""
        if not self.enabled or self.effort != "high":
            return None
        raw = self._ask(
            _VERIFY_PROMPT.format(goal=goal, answer=str(answer)[:1500], observations=str(observations)[-1500:]),
            max_tokens=120,
        )
        parsed = _extract_json(raw or "")
        if not parsed or not isinstance(parsed.get("agrees"), bool):
            self.state.verified = None
            return None
        self.state.verified = bool(parsed["agrees"])
        self.state.events.append(f"VERIFY: {'agrees' if self.state.verified else 'disagrees'}")
        if self.state.verified:
            return None
        rewritten = self._ask(
            _CRITIQUE_PROMPT.format(
                goal=goal, answer=str(answer)[:1500], observations=str(observations)[-1500:]
            ),
            max_tokens=300,
        )
        text = (rewritten or "").strip()
        if text.startswith("{"):
            parsed2 = _extract_json(text)
            if parsed2 and isinstance(parsed2.get("answer"), str):
                text = parsed2["answer"]
        if text and text != answer:
            self.state.events.append("SELF-CRITIQUE: answer rewritten")
            return text
        return None

    def summary(self) -> Dict[str, Any]:
        return {
            "effort": self.state.effort,
            "subgoals": self.state.subgoals,
            "checks": self.state.checks,
            "replans": self.state.replans,
            "verified": self.state.verified,
            "events": list(self.state.events),
            "calls_used": self.budget.used,
            "call_budget": self.budget.max_calls,
        }


def reasoner_from_config(complete_fn: Any, config: Optional[Dict[str, Any]], tool_names: List[str]) -> TestTimeReasoner:
    cfg = config or {}
    effort = str(cfg.get("reasoning_effort", "low"))
    try:
        max_calls = int(cfg.get("reasoning_max_model_calls", DEFAULT_MAX_CALLS))
    except (TypeError, ValueError):
        max_calls = DEFAULT_MAX_CALLS
    return TestTimeReasoner(complete_fn, effort=effort, max_calls=max_calls, tool_names=tool_names)
