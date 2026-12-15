"""Skill Forge orchestrator: synthesize, validate, sandbox-test, and prepare for approval."""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

from src.forge.sandbox import ForgeSandboxError, run_in_sandbox
from src.forge.spec import ForgeSpec, ForgeSpecError, parse_forge_spec
from src.forge.validator import ValidationResult, validate_skill_code

MAX_FORGE_ATTEMPTS = 3
RATE_LIMIT_MAX_PER_HOUR = 3
RATE_LIMIT_WINDOW_SECONDS = 3600.0


@dataclass
class ForgeAttemptRecord:
    attempt: int
    stage: str
    error: str = ""


@dataclass
class ForgeOutcome:
    success: bool
    spec: Optional[ForgeSpec] = None
    validation: Optional[ValidationResult] = None
    test_results: List[Dict[str, Any]] = field(default_factory=list)
    attempts: List[ForgeAttemptRecord] = field(default_factory=list)
    summary: str = ""


class ForgeRateLimitError(RuntimeError):
    """Raised when forge attempts exceed the hourly rate limit."""


class ForgeOrchestrator:
    """Bounded 3-attempt pure-function skill synthesis loop."""

    def __init__(
        self,
        *,
        model_gateway: Any,
        research_fn: Optional[Callable[[str], str]] = None,
        max_attempts: int = MAX_FORGE_ATTEMPTS,
        rate_limit_per_hour: int = RATE_LIMIT_MAX_PER_HOUR,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._gateway = model_gateway
        self._research_fn = research_fn
        self._max_attempts = max_attempts
        self._rate_limit = rate_limit_per_hour
        self._time_fn = time_fn
        self._request_times: Deque[float] = deque()

    def check_rate_limit(self) -> None:
        now = self._time_fn()
        while self._request_times and (now - self._request_times[0]) > RATE_LIMIT_WINDOW_SECONDS:
            self._request_times.popleft()
        if len(self._request_times) >= self._rate_limit:
            raise ForgeRateLimitError(
                f"Skill Forge rate limit reached ({self._rate_limit} requests per hour)."
            )
        self._request_times.append(now)

    def _call_model(self, prompt: str) -> str:
        from src.models.gateway import ModelRequest

        req = ModelRequest(
            prompt=prompt,
            system_prompt=(
                "You are SAGE Skill Forge. Output ONLY a single JSON object with keys: "
                "name (^[a-z][a-z0-9_]{2,40}$), description, input_schema, code, test_cases. "
                "The code must define a single pure function def run(args: dict) -> dict with NO file, "
                "network, OS, or process access. The code value must be one JSON string with \\n "
                "escaped newlines and \\\" escaped quotes - no raw line breaks inside any string. "
                "test_cases must be objects shaped like "
                '{"args": {"<input name>": <value>}, "expected": {"<return key>": <value>}} '
                "because run(args) returns a dict; every test needs both keys."
            ),
            task_category="CODING",
            model_alias="local",
            temperature=0.0,
            max_tokens=1500,
            metadata={"think": False, "forge": True, "network_policy": "LOCAL_ONLY"},
        )
        resp = self._gateway.generate(req, allow_fallback=True)
        return str(getattr(resp, "content", None) or getattr(resp, "text", "") or "")

    def forge_for_task(
        self,
        task_text: str,
        existing_tools: List[Dict[str, str]],
        *,
        progress_cb: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> ForgeOutcome:
        """Run up to 3 attempts to synthesize, validate, and test a pure-function skill."""
        self.check_rate_limit()

        def _emit(stage: str, **info: Any) -> None:
            if progress_cb is not None:
                progress_cb(stage, info)

        doc_hits = ""
        if self._research_fn is not None:
            try:
                doc_hits = str(self._research_fn(task_text))[:800]
            except Exception:
                doc_hits = ""

        tools_summary = "\n".join(f"- {t['name']}: {t['description']}" for t in existing_tools[:20])
        attempts: List[ForgeAttemptRecord] = []
        last_failure = ""

        for attempt in range(1, self._max_attempts + 1):
            _emit("attempt", attempt=attempt, max_attempts=self._max_attempts)
            prompt = (
                f"Task: {task_text}\n"
                f"Existing tools:\n{tools_summary}\n"
                f"Local docs:\n{doc_hits or '(none)'}\n"
            )
            if last_failure:
                prompt += f"\nPrevious attempt failed:\n{last_failure}\nFix the issue and return valid JSON."

            raw = self._call_model(prompt)
            try:
                spec = parse_forge_spec(raw)
            except ForgeSpecError as exc:
                last_failure = f"Spec parse error: {exc}"
                attempts.append(ForgeAttemptRecord(attempt, "spec_parse", last_failure))
                continue

            _emit("validating", attempt=attempt, name=spec.name)
            vres = validate_skill_code(spec.code)
            if not vres.valid:
                v_msgs = "; ".join(f"{v.code} (line {v.line}): {v.message}" for v in vres.violations)
                last_failure = f"Validation failed: {v_msgs}"
                attempts.append(ForgeAttemptRecord(attempt, "validate", last_failure))
                continue

            _emit("testing", attempt=attempt, name=spec.name, count=len(spec.test_cases))
            test_results: List[Dict[str, Any]] = []
            test_err = ""
            for idx, tc in enumerate(spec.test_cases):
                try:
                    actual = run_in_sandbox(spec.code, tc.args)
                except ForgeSandboxError as exc:
                    test_err = f"Test case {idx} error: {exc}"
                    break
                if actual != tc.expected:
                    test_err = f"Test case {idx} mismatch: expected={tc.expected}, actual={actual}"
                    break
                test_results.append({"index": idx, "passed": True, "args": tc.args, "expected": tc.expected})

            if test_err:
                last_failure = test_err
                attempts.append(ForgeAttemptRecord(attempt, "sandbox_test", last_failure))
                continue

            _emit("awaiting_approval", attempt=attempt, name=spec.name)
            return ForgeOutcome(
                success=True,
                spec=spec,
                validation=vres,
                test_results=test_results,
                attempts=attempts,
                summary=f"Skill '{spec.name}' validated (pure={vres.pure}) and passed {len(test_results)} test(s).",
            )

        tried = "; ".join(f"attempt {a.attempt} ({a.stage}): {a.error}" for a in attempts)
        return ForgeOutcome(
            success=False,
            attempts=attempts,
            summary=f"Skill Forge failed after {self._max_attempts} attempts. What I tried: {tried}",
        )
