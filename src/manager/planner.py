"""SAGE Provider-Neutral Structured Planner.

Translates ContextIR into a typed, validated machine-checkable Plan
using the active LocalReasoningProvider.

Core Invariants:
1. Intelligence proposes; deterministic authority decides.
2. Structured output validation against typed Pydantic models (no fragile regex).
3. Tools verified strictly against ToolBroker registry.
4. Bounded repair: exactly one repair attempt on validation failure, then fail-closed.
5. No empty or impossible plans.
6. Zero secret leakage.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field

from src.manager.context import ContextIR
from src.reasoning.base import LocalReasoningProvider
from src.reasoning.models import ReasoningRequest
from src.storage.paths import (
    is_path_inside_onedrive,
    is_path_inside_recovery_repo,
    is_path_inside_repo,
)
from src.tools.broker import ToolBroker
from src.tools.errors import ToolArgumentError, ToolNotFoundError
from src.trust.capability import ActionRisk

logger = logging.getLogger(__name__)

# Recipient-shaped argument names on tools that reach an outside person or
# mailbox. A value here that the user never wrote is invented by the model.
_RECIPIENT_ARG_NAMES = frozenset(
    {"to", "cc", "bcc", "recipient", "recipients", "email", "to_email", "phone", "number", "jid", "address"}
)
_EXTERNAL_RECIPIENT_TOOL_PREFIXES = (
    "email",
    "mail",
    "whatsapp",
    "sms",
    "telegram",
    "slack",
    "message",
    "send_email",
)
# Addresses a person types into a flow that are not invented: the operator's own.
_RECIPIENT_PLACEHOLDERS = frozenset({"", "me", "self", "user", "*", "owner"})
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"^\+?\d{7,15}$")


def reject_invented_recipient(
    tool_name: str, arguments: Dict[str, Any], request_text: str
) -> None:
    """Raise PlanValidationError when an outbound recipient was never named by the user.

    Shared by the structured-plan validation and the incremental loop, which
    invokes tools directly and must not run email policy on a non-email task.
    """
    if not any(tool_name.startswith(p) for p in _EXTERNAL_RECIPIENT_TOOL_PREFIXES):
        return
    request_lower = (request_text or "").lower()
    request_digits = re.sub(r"\D", "", request_text or "")
    for name, value in arguments.items():
        if name.lower() not in _RECIPIENT_ARG_NAMES:
            continue
        values = value if isinstance(value, (list, tuple)) else [value]
        for raw in values:
            if not isinstance(raw, str):
                continue
            text = raw.strip()
            if text.lower() in _RECIPIENT_PLACEHOLDERS:
                continue
            if _EMAIL_RE.fullmatch(text):
                grounded = text.lower() in request_lower
            elif _PHONE_RE.fullmatch(text):
                digits = re.sub(r"\D", "", text)
                grounded = bool(digits) and digits in request_digits
            else:
                grounded = text.lower() in request_lower
            if not grounded:
                raise PlanValidationError(
                    f"would contact '{text}' with tool '{tool_name}', but the "
                    "user's request never gave that recipient. Never invent an email "
                    "address, phone number or contact. If the user wants the result shown "
                    "in this chat, use generate_file instead of an outbound tool."
                )


class PlannedStep(BaseModel):
    """Single discrete machine-checkable execution step."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    step_number: int = Field(ge=1, description="1-indexed execution sequence number.")
    description: str = Field(min_length=1, description="Human-readable step intent.")
    tool: str = Field(min_length=1, description="Exact name of registered tool in ToolBroker.")
    arguments: Dict[str, Any] = Field(
        default_factory=dict, description="Dictionary of named arguments matching tool schema."
    )
    is_idempotent: bool = Field(
        default=False,
        description="Whether executing this step multiple times yields identical state.",
    )
    acceptance_criteria: str = Field(
        min_length=1,
        description="Deterministic condition used by the verifier to assess step success.",
    )
    estimated_risk: ActionRisk = Field(
        default=ActionRisk.MEDIUM, description="Estimated risk classification tier."
    )
    target_resource: str = Field(
        default="*", description="Target filesystem path, host, or command string."
    )


class Plan(BaseModel):
    """Complete machine-checkable execution plan."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    goal: str = Field(min_length=1, description="Original user goal statement.")
    rationale: str = Field(min_length=1, description="Strategic overview of the planned steps.")
    steps: List[PlannedStep] = Field(
        min_length=1, description="Ordered non-empty sequence of discrete execution steps."
    )


class PlanValidationError(RuntimeError):
    """Raised when a candidate plan fails structural, semantic, or boundary validation."""


@dataclass(frozen=True)
class CapabilityGap:
    """Structured result when no registered tool matches the user's goal."""

    task_text: str
    tools_checked: List[str]
    reason: str = "no_matching_tool"


class StructuredPlanner:
    """Provider-neutral planner generating strictly validated task plans."""

    def __init__(self, provider: LocalReasoningProvider, structured_plans: bool = False) -> None:
        self.provider = provider
        self.structured_plans = structured_plans

    def validate_synthesis_context(self, synthesis: Any) -> bool:
        """Inspect synthesis status to distinguish successful AI synthesis from degraded fallback.

        Args:
            synthesis: String or SynthesisResult object.

        Returns:
            bool: True if synthesis is valid, non-degraded model output or standard string.
                  False if synthesis represents degraded fallback output.
        """
        if hasattr(synthesis, "is_degraded"):
            if synthesis.is_degraded:
                logger.warning(
                    "StructuredPlanner observed degraded synthesis context (fallback_used=%s, error=%s)",
                    getattr(synthesis, "fallback_used", True),
                    getattr(synthesis, "provider_error", None),
                )
                return False
            return True
        return True

    def generate_plan(
        self,
        context_ir: ContextIR,
        broker: ToolBroker,
        synthesis: Optional[Any] = None,
        allowed_tool_names: Optional[Sequence[str]] = None,
    ) -> Plan:
        """Generate a validated Plan from ContextIR using local reasoning.

        On the first validation failure, attempts one repair query with error
        feedback. If the repair also fails, fails closed with PlanValidationError.

        Args:
            context_ir: Bounded context assembly.
            broker: ToolBroker providing the authoritative tool catalog.
            synthesis: Optional SynthesisResult or summary string from prior task.

        Returns:
            Validated Plan instance.

        Raises:
            PlanValidationError: If valid plan cannot be produced or verified.
        """
        if synthesis is not None:
            is_valid = self.validate_synthesis_context(synthesis)
            if not is_valid:
                logger.warning(
                    "StructuredPlanner: Planning initiated with degraded synthesis input. "
                    "Refusing to treat generic fallback as verified model-generated content."
                )

        system_prompt = self._build_system_prompt()
        prompt = self._build_planning_prompt(context_ir, broker, allowed_tool_names=allowed_tool_names)
        return self._execute_plan_with_repair(
            prompt=prompt,
            system_prompt=system_prompt,
            context_ir=context_ir,
            broker=broker,
            allowed_tool_names=allowed_tool_names,
        )

    def generate_replan(
        self,
        context_ir: ContextIR,
        broker: ToolBroker,
        failed_step_description: str,
        observation_summary: str,
        completed_step_summaries: List[Dict[str, Any]],
        synthesis: Optional[Any] = None,
    ) -> Plan:
        """Generate a revised validated Plan after a step execution failure or semantic gap.

        Integrates completed steps, the failed step, and empirical observations into the
        reasoning prompt. Uses bounded repair on validation failure.

        Args:
            context_ir: ContextIR with updated observation history.
            broker: ToolBroker for tool definition verification.
            failed_step_description: Description of the step that produced the failure.
            observation_summary: Empirical result/observation that triggered replanning.
            completed_step_summaries: List of dictionaries describing already completed steps.
            synthesis: Optional SynthesisResult or summary string from previous step.

        Returns:
            Validated Plan representing the remaining steps to achieve the goal.

        Raises:
            PlanValidationError: If the revised plan fails validation and cannot be repaired.
        """
        if synthesis is not None:
            self.validate_synthesis_context(synthesis)

        system_prompt = self._build_system_prompt()
        prompt = self._build_replan_prompt(
            context=context_ir,
            broker=broker,
            failed_step_description=failed_step_description,
            observation_summary=observation_summary,
            completed_step_summaries=completed_step_summaries,
        )
        return self._execute_plan_with_repair(
            prompt=prompt,
            system_prompt=system_prompt,
            context_ir=context_ir,
            broker=broker,
        )

    def _execute_plan_with_repair(
        self,
        prompt: str,
        system_prompt: str,
        context_ir: ContextIR,
        broker: ToolBroker,
        allowed_tool_names: Optional[Sequence[str]] = None,
    ) -> Plan:
        """Execute a planning query with one bounded repair attempt on validation failure."""
        fmt: Dict[str, Any] = {"type": "json_object"}
        if self.structured_plans:
            fmt = {"type": "json_object", "schema": Plan.model_json_schema()}
        req = ReasoningRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=0.0,
            max_tokens=2048,
            response_format=fmt,
        )
        response = self.provider.reason(req)

        try:
            raw_obj = self._parse_json(response.content)
            plan = Plan.model_validate(raw_obj)
            self.validate_plan(plan, broker, request_text=context_ir.active_goal)
            return plan
        except Exception as first_error:
            logger.warning(
                "Initial plan candidate failed validation: %s. Attempting bounded repair.",
                first_error,
            )

            # Repair attempt (bounded to 1)
            repair_prompt = self._build_repair_prompt(
                goal=context_ir.active_goal,
                failed_output=response.content,
                error_message=str(first_error),
                broker=broker,
                allowed_tool_names=allowed_tool_names,
            )
            repair_req = ReasoningRequest(
                prompt=repair_prompt,
                system_prompt=system_prompt,
                temperature=0.0,
                max_tokens=2048,
                response_format=fmt,
            )
            repair_response = self.provider.reason(repair_req)

            try:
                repaired_obj = self._parse_json(repair_response.content)
                repaired_plan = Plan.model_validate(repaired_obj)
                self.validate_plan(repaired_plan, broker, request_text=context_ir.active_goal)
                logger.info("Plan repair succeeded.")
                return repaired_plan
            except Exception as repair_error:
                logger.error(
                    "Plan repair failed closed: %s. (Initial failure: %s)",
                    repair_error,
                    first_error,
                )
                raise PlanValidationError(
                    f"Failed to generate valid plan after repair attempt. "
                    f"Initial error: {first_error}; Repair error: {repair_error}"
                ) from repair_error

    def validate_plan(
        self, plan: Plan, broker: ToolBroker, request_text: Optional[str] = None
    ) -> None:
        """Deterministically validate plan steps, arguments, and boundaries.

        Args:
            plan: The Plan model to validate.
            broker: The ToolBroker against which tools and arguments are checked.
            request_text: The user's own request. When given, recipient values on
                outbound tools must come from it; the model may not invent them.

        Raises:
            PlanValidationError: On any unknown tool, malformed step, invalid args,
                                 ungrounded recipient value, or illegal capability scope.
        """
        if not plan.steps:
            raise PlanValidationError("Plan must contain at least one step.")

        for idx, step in enumerate(plan.steps, start=1):
            if step.step_number != idx:
                raise PlanValidationError(
                    f"Step sequence error: step at position {idx} has "
                    f"step_number {step.step_number}. "
                    "Steps must be sequentially numbered starting from 1."
                )

            # 1. Reject unknown tools
            try:
                tool_def = broker.get_definition(step.tool)
            except ToolNotFoundError as exc:
                available = sorted(broker.list_tools().keys())
                raise PlanValidationError(
                    f"Unknown tool '{step.tool}' at step {idx}. Available tools: {available}"
                ) from exc

            # 2. Reject malformed / missing required arguments
            try:
                tool_def.validate_args(step.arguments)
            except ToolArgumentError as exc:
                raise PlanValidationError(
                    f"Invalid arguments for tool '{step.tool}' at step {idx}: {exc}"
                ) from exc

            # 3. Reject illegal capability scopes (e.g. forbidden paths)
            self._validate_step_scope(step)

            # 4. Reject recipient values the user never wrote (invented emails)
            if request_text is not None:
                self._validate_argument_grounding(step, request_text, idx)

    def _validate_argument_grounding(self, step: PlannedStep, request_text: str, idx: int) -> None:
        """Fail a step whose outbound recipient was never named by the user."""
        try:
            reject_invented_recipient(step.tool, step.arguments, request_text)
        except PlanValidationError as exc:
            raise PlanValidationError(f"Step {idx} {exc}") from exc

    def _validate_step_scope(self, step: PlannedStep) -> None:
        """Verify step arguments and target resource do not violate security boundaries."""
        # Check target_resource and any string/path arguments
        candidates: List[str] = []
        if step.target_resource and step.target_resource != "*":
            candidates.append(step.target_resource)

        for val in step.arguments.values():
            if isinstance(val, str) and ("\\" in val or "/" in val):
                candidates.append(val)

        for path_str in candidates:
            try:
                p = Path(path_str).resolve()
                if is_path_inside_onedrive(p):
                    raise PlanValidationError(
                        f"Illegal capability scope: path '{path_str}' resides inside OneDrive."
                    )
                if is_path_inside_repo(p):
                    raise PlanValidationError(
                        f"Illegal capability scope: path '{path_str}' "
                        "resides inside the repository."
                    )
                if is_path_inside_recovery_repo(p):
                    raise PlanValidationError(
                        f"Illegal capability scope: path '{path_str}' "
                        "resides inside recovery repository."
                    )
                # Check C:\AEGIS forbidden
                if str(p).upper().startswith("C:\\AEGIS"):
                    raise PlanValidationError(
                        f"Illegal capability scope: path '{path_str}' "
                        "violates C:\\AEGIS isolation boundary."
                    )
            except (ValueError, RuntimeError) as exc:
                if isinstance(exc, PlanValidationError):
                    raise

    def _parse_json(self, content: str) -> Dict[str, Any]:
        """Extract and parse JSON object from model response, stripping <think>, fences, and leading text."""
        text = re.sub(r"<think\b[^>]*>.*?(?:</think\s*>|\Z)", "", content or "", flags=re.IGNORECASE | re.DOTALL).strip()
        # Strip markdown json code block fences if present
        if "```" in text:
            fence_m = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.IGNORECASE | re.DOTALL)
            if fence_m:
                text = fence_m.group(1).strip()
            elif text.startswith("```"):
                lines = text.splitlines()[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                text = "\n".join(lines).strip()

        # Strip leading/trailing prose around the first JSON object if needed
        if not text.startswith("{"):
            first_brace = text.find("{")
            last_brace = text.rfind("}")
            if first_brace != -1 and last_brace > first_brace:
                text = text[first_brace : last_brace + 1]

        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise PlanValidationError(f"Expected JSON object, got {type(data).__name__}")
            return data
        except json.JSONDecodeError as exc:
            raise PlanValidationError(f"Invalid JSON in model output: {exc}") from exc

    def _build_system_prompt(self) -> str:
        return (
            "You are the SAGE Core Planning Agent.\n"
            "Your task is to decompose the user's goal into an ordered, "
            "minimal, machine-checkable execution plan.\n"
            "Rules:\n"
            "1. Output ONLY a valid JSON object matching the Plan schema.\n"
            "2. Use only the provided tools.\n"
            "3. Every step must have step_number (1-indexed), description, "
            "tool, arguments, is_idempotent, "
            "acceptance_criteria, estimated_risk, and target_resource.\n"
            "4. Never output markdown prose or explanations outside the JSON object.\n"
            "5. Never invent values the user did not give (email addresses, phone "
            "numbers, paths, names). A result for this chat is produced with "
            "generate_file, never by emailing it.\n"
        )

    def _build_planning_prompt(
        self,
        context: ContextIR,
        broker: ToolBroker,
        allowed_tool_names: Optional[Sequence[str]] = None,
    ) -> str:
        allowed_set = set(allowed_tool_names) if allowed_tool_names is not None else None
        tools_summary = []
        for name, tool_def in broker.list_tools().items():
            if allowed_set is not None and name not in allowed_set:
                continue
            param_docs = []
            for p in tool_def.parameters:
                req_str = "required" if p.required else "optional"
                param_docs.append(
                    f"    - {p.name} ({p.param_type.value}, {req_str}): {p.description}"
                )
            params_str = "\n".join(param_docs) if param_docs else "    (no parameters)"
            tools_summary.append(
                f"- Tool: {name}\n"
                f"  Description: {tool_def.description}\n"
                f"  Risk: {tool_def.risk.value}\n"
                f"  Parameters:\n{params_str}"
            )

        tools_catalog = "\n".join(tools_summary)

        lessons_section = ""
        if context.relevant_lessons:
            lesson_lines = []
            for les in context.relevant_lessons[:5]:
                risk_str = getattr(les, "risk_level", "LOW")
                lesson_lines.append(
                    f"- [{les.lesson_id[:8]}] {les.title} (Risk: {risk_str}):\n"
                    f"  Trigger: {les.trigger_condition}\n"
                    f"  Action: {les.recommended_action}\n"
                    f"  Observed: {les.observation}"
                )
            lessons_section = (
                f"\n\nOPERATIONAL LESSONS FROM PAST EXPERIENCE (ADVISORY):\n"
                + "\n".join(lesson_lines)
            )

        return (
            f"GOAL:\n{context.active_goal}\n\n"
            f"CONSTRAINTS:\n"
            + ("\n".join(f"- {c}" for c in context.constraints) if context.constraints else "None")
            + f"{lessons_section}\n\n"
            f"AVAILABLE TOOLS:\n{tools_catalog}\n\n"
            "Produce the execution plan as a JSON object with this exact structure:\n"
            "{\n"
            '  "goal": "<user goal>",\n'
            '  "rationale": "<brief rationale>",\n'
            '  "steps": [\n'
            "    {\n"
            '      "step_number": 1,\n'
            '      "description": "<step description>",\n'
            '      "tool": "<tool_name>",\n'
            '      "arguments": { ... },\n'
            '      "is_idempotent": true|false,\n'
            '      "acceptance_criteria": "<observable check>",\n'
            '      "estimated_risk": "LOW"|"MEDIUM"|"HIGH"|"CRITICAL",\n'
            '      "target_resource": "<target path or resource>"\n'
            "    }\n"
            "  ]\n"
            "}"
        )

    def _build_repair_prompt(
        self,
        goal: str,
        failed_output: str,
        error_message: str,
        broker: ToolBroker,
        allowed_tool_names: Optional[Sequence[str]] = None,
    ) -> str:
        allowed_set = set(allowed_tool_names) if allowed_tool_names is not None else None
        tools_list = ", ".join(
            name for name in broker.list_tools().keys() if allowed_set is None or name in allowed_set
        )
        return (
            f"Your previous plan output was REJECTED due to validation errors.\n"
            f"ERROR: {error_message}\n\n"
            f"ORIGINAL GOAL: {goal}\n\n"
            f"ALLOWED TOOLS: {tools_list}\n\n"
            f"PREVIOUS INVALID OUTPUT:\n{failed_output}\n\n"
            "Fix the errors and return ONLY a valid JSON object matching the required schema."
        )

    def _build_replan_prompt(
        self,
        context: ContextIR,
        broker: ToolBroker,
        failed_step_description: str,
        observation_summary: str,
        completed_step_summaries: List[Dict[str, Any]],
    ) -> str:
        tool_defs = broker.list_tools()
        # Bounded catalog: as the tool suite grows, full per-parameter docs would
        # blow the replan prompt budget. Keep one line per tool while the list is
        # small; above the budget fall back to names + risk only (signatures are
        # unchanged from the initial plan, which carries the full catalog).
        tools_catalog = "\n".join(
            f"- {name} ({tool_def.risk.value}): {tool_def.description}"
            for name, tool_def in tool_defs.items()
        )
        if len(tools_catalog) > 1500:
            tools_catalog = (
                "Tool names and risk only (full parameter docs were in the initial plan):\n"
                + ", ".join(f"{name} ({td.risk.value})" for name, td in tool_defs.items())
            )

        completed_section = "None"
        if completed_step_summaries:
            from src.manager.context import truncate_tool_output

            completed_lines = []
            for idx, c in enumerate(completed_step_summaries, start=1):
                tool = c.get("tool", "unknown")
                desc = c.get("description", "")
                result = str(c.get("result_summary", ""))
                truncated_res = truncate_tool_output(result, max_chars=300)
                completed_lines.append(f"{idx}. [{tool}] {desc} -> {truncated_res}")

            if len(completed_lines) > 6:
                older_count = len(completed_lines) - 5
                completed_lines = [
                    f"(Steps 1..{older_count} completed successfully)"
                ] + completed_lines[-5:]
            completed_section = "\n".join(completed_lines)

        obs_history_section = ""
        if context.observation_history:
            selected_obs = (
                context.observation_history
                if any(o.startswith("[COMPACTED HISTORY") for o in context.observation_history)
                else context.observation_history[-5:]
            )
            obs_lines = [f"- {o}" for o in selected_obs]
            obs_history_section = f"\n\nPRIOR OBSERVATIONS:\n" + "\n".join(obs_lines)

        from src.manager.context import truncate_tool_output
        bounded_obs_summary = truncate_tool_output(observation_summary, max_chars=800)

        lessons_section = ""
        if context.relevant_lessons:
            lesson_lines = []
            for les in context.relevant_lessons[:5]:
                risk_str = getattr(les, "risk_level", "LOW")
                lesson_lines.append(
                    f"- [{les.lesson_id[:8]}] {les.title} (Risk: {risk_str}):\n"
                    f"  Trigger: {les.trigger_condition}\n"
                    f"  Action: {les.recommended_action}\n"
                    f"  Observed: {les.observation}"
                )
            lessons_section = (
                f"\n\nOPERATIONAL LESSONS FROM PAST EXPERIENCE (ADVISORY):\n"
                + "\n".join(lesson_lines)
            )

        return (
            f"GOAL:\n{context.active_goal}\n\n"
            f"ALREADY COMPLETED WORK (DO NOT REPEAT THESE ACTIONS):\n"
            f"{completed_section}\n\n"
            f"STEP THAT FAILED OR REQUIRED REPLAN:\n"
            f"- Step: {failed_step_description}\n"
            f"- Observation: {bounded_obs_summary}"
            f"{obs_history_section}\n\n"
            f"CONSTRAINTS:\n"
            + ("\n".join(f"- {c}" for c in context.constraints) if context.constraints else "None")
            + f"{lessons_section}\n\n"
            f"AVAILABLE TOOLS:\n{tools_catalog}\n\n"
            "Produce the revised execution plan for the REMAINING steps to achieve the goal.\n"
            "Rules:\n"
            "1. Do NOT repeat completed actions.\n"
            "2. Address or work around the observed failure.\n"
            "3. Number new steps starting from 1 sequentially.\n"
            "4. Return ONLY a JSON object with this exact structure:\n"
            "{\n"
            '  "goal": "<user goal>",\n'
            '  "rationale": "<brief rationale for revised approach>",\n'
            '  "steps": [\n'
            "    {\n"
            '      "step_number": 1,\n'
            '      "description": "<step description>",\n'
            '      "tool": "<tool_name>",\n'
            '      "arguments": { ... },\n'
            '      "is_idempotent": true|false,\n'
            '      "acceptance_criteria": "<observable check>",\n'
            '      "estimated_risk": "LOW"|"MEDIUM"|"HIGH"|"CRITICAL",\n'
            '      "target_resource": "<target path or resource>"\n'
            "    }\n"
            "  ]\n"
            "}"
        )

