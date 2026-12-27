"""SAGE Supervisor -- Central Execution Coordinator.

Canonical Reference:
    docs/specifications/AEGIS_TECHNICAL_FOUNDATION_SPECIFICATION.md § 27
    docs/specifications/AEGIS_DATABASE_SCHEMA_ARCHITECTURE.md

Core Invariants:
1. "Intelligence proposes; deterministic authority decides."
2. The Supervisor coordinates planning and tool invocation, but NEVER acts
   as an authorization authority.
3. Every tool invocation must go through TrustAuthority and ToolBroker.
4. Fast Decision is strictly advisory; it has zero authorization privileges.
5. All executions are checkpointed durably to SQLite before dispatch and
   after completion.
6. Fail-closed: denied or ambiguous actions halt task execution and escalate
   to AWAITING_APPROVAL or FAILED.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import uuid4

from src.decision.models import FastDecisionRequest, RequestContext
from src.decision.routing import (
    ExecutionRouter,
    ExecutionStrategy,
    RoutingDecision,
)
from src.decision.service import FastDecisionService
from src.desktop.auto_observation import INTERACTION_TOOLS, AutoObservationService
from src.manager.briefing import (
    ConfirmationGate,
    ContextBriefing,
    ExecutionBudget,
    ProvenanceType,
)
from src.agent.command_router import RoutedCommand, route_clear_command
from src.agent.loop_guard import (
    LoopGuard,
    cap_tool_result,
    compact_turns,
    select_tools_for_category,
    should_compact,
    verify_artifact,
)
from src.trust.taint import TAINT_APPROVAL_REASON, TaintTracker
from src.manager.context import ContextAssembler, ContextIR
from src.manager.errors import (
    StepNotFoundError,
    TaskNotFoundError,
    TaskStateError,
)
from src.manager.models import (
    ExecutionMode,
    StepPlan,
    StepRecord,
    StepState,
    TaskRecord,
    TaskState,
)
from src.manager.observation import ObservationStatus, StepObservation
from src.manager.persistent_engine import PersistentExecutionEngine
from src.manager.planner import (
    CapabilityGap,
    Plan,
    PlanValidationError,
    PlannedStep,
    StructuredPlanner,
    reject_invented_recipient,
)
from src.skills.discovery import ToolDiscoveryService
from src.manager.research import (
    DiagnosticInvestigator,
    LocalDocResearchProvider,
    ResearchProvider,
)
from src.manager.state_store import StateStore
from src.manager.synthesis import (
    SynthesisDegradationPolicy,
    SynthesisError,
    SynthesisResult,
    TaskSynthesizer,
)
from src.manager.verifier import StepVerifier, VerificationOutcome
from src.reasoning.base import LocalReasoningProvider
from src.agent.reasoning import MAX_REPLANS
from src.tools.broker import ToolBroker
from src.tools.models import ToolResultStatus
from src.trust.authority import TrustAuthority

logger = logging.getLogger(__name__)

#: Research tools that count against the per-task research budget.
RESEARCH_TOOLS = frozenset({"web_research", "web_fetch_text"})
#: Maximum research calls per goal before the loop tells the model to move on.
MAX_RESEARCH_CALLS = 3
#: Research output goes to the planner in full up to this many characters.
RESEARCH_OBSERVATION_CHARS = 4000

#: Tools whose successful output is on-screen evidence a "final" answer must see.
FINAL_EVIDENCE_TOOLS = frozenset(
    {
        "windows.click",
        "windows.type",
        "windows.shortcut",
        "windows.scroll",
        "windows.move",
        "windows.invoke",
        "windows.launch_app",
        "windows.snapshot",
        "windows.get_text",
        "windows.save_document_as",
        "windows.open_local_file",
        "windows.new_document",
    }
)


def _sanitize_progress_detail(text: object, limit: int = 200) -> str:
    """Make a progress/diagnostic line printable: no control bytes, one line."""
    raw = str(text or "")
    cleaned = "".join(
        ch if (ch.isprintable() or ch in "\n\t") else " " for ch in raw
    )
    collapsed = " ".join(cleaned.split())
    if len(collapsed) > limit:
        collapsed = collapsed[: max(0, limit - 1)].rstrip() + "…"
    return collapsed


class Supervisor:
    """Central supervisor coordinating task lifecycle, planning, and execution."""

    # Max retry attempts for idempotent steps
    MAX_STEP_RETRIES = 2
    # Bounded observation-driven replan limits
    MAX_REPLAN_ATTEMPTS = 3
    MAX_TOTAL_EXECUTED_STEPS = 20

    def __init__(
        self,
        state_store: StateStore,
        trust_authority: TrustAuthority,
        tool_broker: ToolBroker,
        fast_decision: Optional[FastDecisionService] = None,
        reasoning_provider: Optional[LocalReasoningProvider] = None,
        planner: Optional[StructuredPlanner] = None,
        verifier: Optional[StepVerifier] = None,
        synthesizer: Optional[TaskSynthesizer] = None,
        context_assembler: Optional[ContextAssembler] = None,
        skill_registry: Optional[Any] = None,
        clarification_gate: Optional[Any] = None,
        admission_controller: Optional[Any] = None,
        experience_service: Optional[Any] = None,
        memory_store: Optional[Any] = None,
        retriever: Optional[Any] = None,
        lesson_manager: Optional[Any] = None,
        unified_memory: Optional[Any] = None,
        config_manager: Optional[Any] = None,
        confirmation_gate: Optional[ConfirmationGate] = None,
        persistent_engine: Optional[PersistentExecutionEngine] = None,
        research_provider: Optional[ResearchProvider] = None,
        notification_manager: Optional[Any] = None,
        reasoning_providers: Optional[Dict[str, LocalReasoningProvider]] = None,
        model_gateway: Optional[Any] = None,
        strict_synthesis: bool = False,
        synthesis_policy: Optional[SynthesisDegradationPolicy] = None,
        planning_mode: str = "incremental",
        desktop_control_worker: Optional[Any] = None,
    ) -> None:
        """Initialize supervisor with required subsystems."""
        self._store = state_store
        self._authority = trust_authority
        self._tools = tool_broker
        self._desktop_control_worker = desktop_control_worker
        self._auto_observation = AutoObservationService(tool_broker)
        #: Called at the start of every goal so per-task desktop scopes (e.g. the
        #: set of documents SAGE created) are reset.
        self.on_goal_start: Optional[Callable[[], None]] = None
        self._decision = fast_decision
        self._model_gateway = model_gateway
        self._reasoning_provider = reasoning_provider
        self._reasoning_providers = dict(reasoning_providers) if reasoning_providers else {}
        if self._reasoning_provider is None and self._model_gateway is not None:
            try:
                from src.models.provider_adapter import GatewayReasoningProvider
                self._reasoning_provider = GatewayReasoningProvider(self._model_gateway)
            except Exception:
                pass
        self._planner = planner or (
            StructuredPlanner(self._reasoning_provider) if self._reasoning_provider else None
        )
        self._verifier = verifier or StepVerifier()
        self._strict_synthesis = strict_synthesis
        self._synthesizer = synthesizer or (
            TaskSynthesizer(self._reasoning_provider) if self._reasoning_provider else None
        )
        if self._synthesizer is not None:
            if synthesis_policy is not None:
                self._synthesizer.policy = synthesis_policy
            elif strict_synthesis:
                self._synthesizer.policy = SynthesisDegradationPolicy.STRICT
        self._memory_store = memory_store
        self._retriever = retriever
        self._lesson_manager = lesson_manager
        self._unified_memory = unified_memory
        self._config_manager = config_manager

        # Auto-wire memory & experience subsystems if conn available and not explicitly provided
        conn = getattr(state_store, "_conn", None) if state_store else None
        if self._config_manager is None:
            try:
                from src.config.manager import SageConfigurationManager

                self._config_manager = SageConfigurationManager(
                    conn=conn,
                    trustcore_policy=getattr(self._authority, "_policy", None),
                )
            except Exception:
                self._config_manager = None

        if self._unified_memory is None and conn is not None:
            try:
                from src.memory.engine import UnifiedMemoryEngine

                self._unified_memory = UnifiedMemoryEngine(conn)
            except Exception:
                self._unified_memory = None

        if self._memory_store is None and conn is not None:
            try:
                from src.memory.store import EKMMemoryStore

                self._memory_store = EKMMemoryStore(conn)
            except Exception:
                pass

        if self._lesson_manager is None and conn is not None:
            try:
                from src.memory.lessons import LessonManager

                self._lesson_manager = LessonManager(conn, memory_store=self._memory_store)
            except Exception:
                pass

        if experience_service is not None:
            self._experience_service = experience_service
        elif conn is not None:
            try:
                from src.skills.experience import ExperienceFeedbackService

                self._experience_service = ExperienceFeedbackService(
                    conn=conn,
                    memory_store=self._memory_store,
                    unified_memory=self._unified_memory,
                )
            except Exception:
                self._experience_service = None
        else:
            self._experience_service = None

        if self._retriever is None and self._memory_store is not None:
            try:
                from src.memory.retriever import EKMRetriever

                self._retriever = EKMRetriever(
                    self._memory_store, lesson_manager=self._lesson_manager
                )
            except Exception:
                pass

        if context_assembler is not None:
            self._context_assembler = context_assembler
        else:
            self._context_assembler = ContextAssembler(
                conn=conn,
                memory_store=self._memory_store,
                retriever=self._retriever,
                lesson_manager=self._lesson_manager,
                unified_memory=self._unified_memory,
            )
        self._skill_registry = skill_registry
        self._router = ExecutionRouter(
            skill_registry=self._skill_registry,
            reasoning_providers=self._reasoning_providers,
            default_provider_id=(
                getattr(reasoning_provider, "provider_id", "default")
                if reasoning_provider
                else None
            ),
        )
        self._clarification_gate = clarification_gate
        self._admission_controller = admission_controller
        self._notifications = notification_manager
        self._planning_mode = planning_mode if planning_mode in ("incremental", "whole_plan") else "incremental"
        self._confirmation_gate = confirmation_gate or ConfirmationGate(
            context_assembler=self._context_assembler,
            planner=self._planner,
            tool_broker=self._tools,
            trust_authority=self._authority,
            clarification_gate=self._clarification_gate,
        )
        self._persistent_engine = persistent_engine or PersistentExecutionEngine(
            state_store=self._store,
            trust_authority=self._authority,
            tool_broker=self._tools,
            verifier=self._verifier,
            investigator=DiagnosticInvestigator(
                research_provider=research_provider or LocalDocResearchProvider(),
                lesson_manager=self._lesson_manager,
            ),
            research_provider=research_provider,
            notification_manager=notification_manager,
            experience_service=self._experience_service,
        )

    @property
    def router(self) -> ExecutionRouter:
        """Return the active ExecutionRouter."""
        return self._router


    @property
    def context_assembler(self) -> ContextAssembler:
        """Return the active ContextAssembler."""
        return self._context_assembler

    def _observe_after_desktop_action(
        self,
        *,
        planned_step: StepPlan,
        observation: StepObservation,
        actor: str,
        project_id: Optional[str],
        step_id: str,
    ) -> Optional[str]:
        """Run the single automatic desktop snapshot after a successful action."""
        try:
            return self._auto_observation.observe_step(
                step_id=step_id,
                tool_name=planned_step.tool,
                status=observation.status,
                actor=actor,
                project_id=project_id,
            )
        except Exception as exc:  # pragma: no cover - observational only
            logger.debug(
                "Automatic desktop observation skipped for tool=%r: %s",
                planned_step.tool,
                type(exc).__name__,
            )
            return None

    def _get_taint_tracker(self, task: TaskRecord) -> TaintTracker:
        trackers = getattr(self, "_task_taint_trackers", None)
        if trackers is None:
            trackers = {}
            self._task_taint_trackers = trackers
        tracker = trackers.get(task.task_id)
        if tracker is None:
            goal_text = str(getattr(task, "goal", "") or getattr(task, "title", "") or "")
            tracker = TaintTracker(user_messages=goal_text)
            trackers[task.task_id] = tracker
        return tracker

    def _begin_goal_scope(self) -> None:
        """Reset per-goal desktop scopes, loop guards, and taint trackers."""
        self._task_loop_guards: Dict[str, LoopGuard] = {}
        self._task_taint_trackers: Dict[str, TaintTracker] = {}
        hook = getattr(self, "on_goal_start", None)
        if hook is None:
            return
        try:
            hook()
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("Goal-start hook failed: %s", type(exc).__name__)

    def _select_planner_tools(self, goal_text: str, catalog: Dict[str, Any], max_tools: int = 8) -> List[str]:
        """Select at most ``max_tools`` (<=8) tool names by deterministic task category.

        ``catalog`` must be the full catalog (or a relevance-ordered one): selecting
        from a pre-truncated shortlist dropped the tool the route asked for.
        """
        low = (goal_text or "").lower()
        try:
            from src.skills.discovery import IntentRouter

            route = IntentRouter().route(goal_text)
        except Exception:  # pragma: no cover - routing never breaks planning
            route = None
        routed_desktop = bool(route and (route.names_app or route.browser or route.include))
        if routed_desktop:
            category = "desktop"
        elif any(w in low for w in ("email", "gmail", "mail", "inbox", "reply")):
            category = "mail"
        elif any(w in low for w in ("file", "folder", "download", "organize", "csv")):
            category = "files"
        elif any(w in low for w in ("pdf", "docx", "word", "xlsx", "excel", "pptx", "document", "summarize")):
            category = "docs"
        elif any(w in low for w in ("search", "research", "web", "browse", "url", "http")):
            category = "web"
        elif any(w in low for w in ("open", "launch", "click", "calculator", "notepad", "window", "desktop", "kholo", "khol do", "open karo", "browser")):
            category = "desktop"
        else:
            category = "code"
        cap = min(max_tools, 8)
        if category == "code":
            # No keyword named a category: the relevance-ranked order leads.
            return list(catalog.keys())[:cap]
        return select_tools_for_category(category, list(catalog.keys()), max_tools=cap)

    def _build_routed_plan(self, goal_text: str, routed: RoutedCommand) -> Optional[Plan]:
        """Build a one-step plan for a clear routed command.

        The step runs through the normal execution loop, so TrustCore, the
        ToolBroker, the taint check and approval gates all still decide it.
        """
        if routed.kind != "run" or not routed.tool:
            return None
        arguments = dict(routed.arguments)
        target = str(arguments.get("path") or arguments.get("app_name") or "*")
        step = PlannedStep(
            step_number=1,
            description=routed.reason or f"Run {routed.tool}",
            tool=routed.tool,
            arguments=arguments,
            is_idempotent=False,
            acceptance_criteria=(
                f"{routed.tool} reports success for {target}"
            ),
            target_resource=target,
        )
        return Plan(
            goal=goal_text,
            rationale=f"Deterministic route: {routed.reason or routed.tool}",
            steps=[step],
        )

    def _maybe_compact_observations(
        self,
        goal_text: str,
        observations: List[str],
        num_ctx: int = 8192,
    ) -> Optional[Dict[str, Any]]:
        """Compact raw observations into a structured state note past ~60% context."""
        used_tokens = sum(len(o) // 4 + 1 for o in observations) + (len(goal_text) // 4 + 1)
        if not should_compact(used_tokens, num_ctx):
            return None
        return compact_turns(
            goal=goal_text,
            done=[o[:160] for o in observations[-6:]],
            pending=[],
            facts=[],
            files=[],
        )

    def _append_auto_observation(self, context_ir: ContextIR, line: str) -> ContextIR:
        """Return a ContextIR whose planner prompt carries *line* as an observation."""
        history = list(context_ir.observation_history)
        history.append(line)
        updated = ContextIR(
            active_goal=context_ir.active_goal,
            project_id=context_ir.project_id,
            task_id=context_ir.task_id,
            relevant_preferences=context_ir.relevant_preferences,
            relevant_facts=context_ir.relevant_facts,
            relevant_lessons=context_ir.relevant_lessons,
            recent_events=list(context_ir.recent_events),
            constraints=context_ir.constraints,
            observation_history=history,
            available_token_budget=context_ir.available_token_budget,
        )
        assembler = getattr(self, "_context_assembler", None)
        if assembler is None:
            return updated
        try:
            return assembler.compact_context(updated)
        except Exception:  # pragma: no cover - defensive
            return updated

    @property
    def confirmation_gate(self) -> ConfirmationGate:
        """Return the active ConfirmationGate."""
        return self._confirmation_gate

    @property
    def persistent_engine(self) -> PersistentExecutionEngine:
        """Return the active PersistentExecutionEngine."""
        return self._persistent_engine

    @property
    def memory_store(self) -> Optional[Any]:
        """Return the active EKM memory store, if configured."""
        return self._memory_store

    @property
    def lesson_manager(self) -> Optional[Any]:
        """Return the active LessonManager, if configured."""
        return self._lesson_manager

    @property
    def experience_service(self) -> Optional[Any]:
        """Return the active ExperienceFeedbackService, if configured."""
        return self._experience_service

    @property
    def retriever(self) -> Optional[Any]:
        """Return the active EKMRetriever, if configured."""
        return self._retriever

    @property
    def synthesizer(self) -> Optional[TaskSynthesizer]:
        """Return the active TaskSynthesizer, if configured."""
        return self._synthesizer

    def _record_goal_experience(
        self,
        task: Optional[TaskRecord],
        goal_text: str,
        success: bool,
        completed_steps: Sequence[Dict[str, Any]],
        error_summary: Optional[str] = None,
        project_id: Optional[str] = None,
        latency_ms: float = 0.0,
        skill_id: Optional[str] = None,
        synthesis_degraded: bool = False,
        synthesis_error: Optional[str] = None,
    ) -> Optional[Any]:
        """Record an ExperienceEvent upon task completion or terminal failure."""
        from src.skills.experience import ExperienceEvent, ExperienceOutcomeType

        task_id = task.task_id if task else str(uuid4())
        tools_used = tuple(str(s.get("tool", "")) for s in completed_steps if s.get("tool"))
        path = tuple(
            f"{s.get('tool', '')}:{s.get('description', '')}"
            for s in completed_steps
            if s.get("tool")
        )

        outcome = (
            ExperienceOutcomeType.VERIFIED_SUCCESS
            if success
            else ExperienceOutcomeType.EXECUTION_FAILURE
        )

        err_info = error_summary if not success else None
        if synthesis_degraded:
            degraded_tag = f"[DEGRADED_SYNTHESIS] {synthesis_error or 'Deterministic fallback substituted'}"
            err_info = f"{err_info}; {degraded_tag}" if err_info else degraded_tag

        if self._experience_service is None:
            if self._unified_memory is not None:
                try:
                    self._unified_memory.record_task_outcome(
                        task_id=task_id,
                        intent=goal_text,
                        success=success,
                        details=f"Tools: {list(tools_used)}; Outcome: {outcome.value}; Latency: {latency_ms:.1f}ms",
                        error=err_info if not success else None,
                        project_id=project_id,
                        actor="supervisor",
                    )
                except Exception as exc:
                    logger.debug("Direct unified memory recording failed: %s", exc)
            return None

        conf = 1.0 if success else 0.5
        if synthesis_degraded and success:
            conf = 0.8  # Reflect slight degradation in user-facing synthesis fidelity

        event = ExperienceEvent(
            task_id=task_id,
            invocation_id=str(uuid4()),
            skill_id=skill_id or "supervisor.goal_execution",
            intent=goal_text,
            selected_tools=tools_used,
            execution_path=path,
            verification_result="VERIFIED" if success else "FAILED",
            outcome_type=outcome,
            latency_ms=max(0.0, latency_ms),
            error_or_recovery_info=err_info,
            project_id=project_id,
            provenance="sage.manager.supervisor",
            confidence=conf,
        )
        try:
            self._experience_service.record_event(event)
            return event
        except Exception as exc:
            logger.warning("Recording goal experience failed non-blockingly: %s", exc)
            return None

    def assemble_context(
        self,
        goal: str,
        project_id: Optional[str] = None,
        task_id: Optional[str] = None,
        additional_constraints: Optional[List[str]] = None,
    ) -> Any:
        """Assemble bounded ContextIR for reasoning and planning."""
        return self._context_assembler.assemble(
            goal=goal,
            project_id=project_id,
            task_id=task_id,
            additional_constraints=additional_constraints,
        )

    # ==========================================================================
    # TASK CREATION & PLANNING
    # ==========================================================================

    _DESKTOP_TARGET_RE = re.compile(
        r"\b(notepad|calculator|calc(?:\.exe)?|file explorer|explorer|folder|desktop|"
        r"window|browser|chrome|edge|firefox|settings|paint|wordpad|control panel|"
        r"taskbar|menu|button|text field|input field|checkbox|dropdown|password field|"
        r"note|shopping list|app|navegador|navigateur|tarayıcı|браузер|хром)\b", re.IGNORECASE)
    _DESKTOP_ACTION_RE = re.compile(
        r"\b(open|launch|start|click|double[- ]click|type|write|save|close|scroll|"
        r"toggle|check|uncheck|select|press|drag|fill|enter|maximize|minimize|"
        r"kholo|khol|kholiye|kholen|abre|abrir|abra|ouvre|ouvrir|ouvrez|"
        r"öffne|oeffne|offne|apri|apra|открой|открыть|открывай|aç|açmak|buka)\b",
        re.IGNORECASE)
    # CJK has no word boundaries between verb and noun, so match these separately.
    _DESKTOP_CJK_TARGET_RE = re.compile(r"浏览器|瀏覽器|ブラウザ|브라우저|窗口|視窗|ウィンドウ|창")
    _DESKTOP_CJK_ACTION_RE = re.compile(r"打开|開啟|開く|開け|열어|열기|关闭|關閉")
    _CODE_TASK_RE = re.compile(
        r"(\b[\w-]+\.(?:py|ts|tsx|js|jsx|json|md|ya?ml|toml|sql|html|css|sh|ps1|cs|java|go|rs)\b|"
        r"\b(?:src|tests?)/|`|\b(?:git|pytest|pip|npm|function|class|regex|api|database|"
        r"repository|repo|commit|merge|code|script)\b)", re.IGNORECASE)

    @classmethod
    def _is_desktop_control_goal(cls, goal_text: str) -> bool:
        text = (goal_text or "").strip()
        if not text or len(text) > 600:
            return False
        if cls._CODE_TASK_RE.search(text):
            return False
        if cls._DESKTOP_TARGET_RE.search(text) and cls._DESKTOP_ACTION_RE.search(text):
            return True
        return bool(cls._DESKTOP_CJK_TARGET_RE.search(text)
                    and cls._DESKTOP_CJK_ACTION_RE.search(text))

    def _run_desktop_control_goal(self, goal_text: str, actor: str) -> "GoalExecutionResult":
        worker = self._desktop_control_worker
        try:
            run = worker.run_sync(goal_text, actor=actor)
            status = getattr(run, "status", "failed")
            message = getattr(run, "message", "") or status
            steps = getattr(run, "steps", None) or []
        except Exception:
            logger.exception("desktop control goal failed to start")
            return GoalExecutionResult(
                goal_text=goal_text, success=False,
                synthesis="Desktop control could not run. Check the SAGE log for details.",
                task_record=None, observations=[])
        lines = [f"Desktop control: {status} - {message}"]
        for s in steps[-12:]:
            detail = f" ({s.detail})" if getattr(s, "detail", "") else ""
            lines.append(f"  step {s.step}: {s.parsed_action or '?'} -> {s.status}{detail}")
        return GoalExecutionResult(
            goal_text=goal_text,
            success=status == "completed",
            synthesis="\n".join(lines)[:4000],
            task_record=None,
            observations=[],
        )

    def submit_goal(
        self,
        goal_text: str,
        session_id: Optional[str] = None,
        project_id: Optional[str] = None,
        priority: int = 100,
        metadata: Optional[Dict[str, Any]] = None,
        execution_mode: Optional[Any] = None,
        routing_intent: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        root_task_id: Optional[str] = None,
    ) -> TaskRecord:
        """Submit a user goal into the system, creating a durable task in SUBMITTED state.

        Advisory intent classification is optionally queried via FastDecisionService,
        preserving the advisory-only invariant.
        """
        if routing_intent is None and self._decision is not None:
            try:
                decision_req = FastDecisionRequest(
                    user_input=goal_text,
                    context=RequestContext(project_scope=project_id),
                )
                eval_result = self._decision.evaluate(decision_req)
                if eval_result and eval_result.route:
                    routing_intent = (
                        eval_result.route.value
                        if hasattr(eval_result.route, "value")
                        else str(eval_result.route)
                    )
            except Exception as exc:
                logger.warning("Advisory Fast Decision evaluation skipped: %s", exc)


        task = self._store.create_task(
            title=goal_text,
            session_id=session_id,
            project_id=project_id,
            priority=priority,
            routing_intent=routing_intent,
            metadata=metadata,
            execution_mode=execution_mode,
            parent_task_id=parent_task_id,
            root_task_id=root_task_id,
        )
        logger.info(
            "Goal submitted: task_id=%r, routing_intent=%r, mode=%s, parent_task_id=%r",
            task.task_id,
            routing_intent,
            task.execution_mode.value,
            task.parent_task_id,
        )
        return task

    def create_task(
        self,
        goal_text: str,
        session_id: Optional[str] = None,
        project_id: Optional[str] = None,
        priority: int = 100,
        metadata: Optional[Dict[str, Any]] = None,
        execution_mode: Optional[Any] = None,
        parent_task_id: Optional[str] = None,
        root_task_id: Optional[str] = None,
    ) -> TaskRecord:
        """Alias for submit_goal to create a durable task."""
        return self.submit_goal(
            goal_text=goal_text,
            session_id=session_id,
            project_id=project_id,
            priority=priority,
            metadata=metadata,
            execution_mode=execution_mode,
            parent_task_id=parent_task_id,
            root_task_id=root_task_id,
        )

    def create_subtask(
        self,
        parent_task_id: str,
        title: str,
        priority: int = 100,
        routing_intent: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        execution_mode: Optional[Any] = None,
    ) -> TaskRecord:
        """Create a child subtask explicitly linked to a parent task and its root lineage."""
        return self._store.create_task(
            title=title,
            parent_task_id=parent_task_id,
            priority=priority,
            routing_intent=routing_intent,
            metadata=metadata,
            execution_mode=execution_mode,
        )

    # ==========================================================================
    # CONTEXT UNDERSTANDING & CONFIRMATION GATE
    # ==========================================================================

    def build_context_briefing(
        self,
        task_id: str,
        initial_requirements: Optional[Sequence[str]] = None,
        initial_constraints: Optional[Sequence[str]] = None,
        deliverables: Optional[Sequence[str]] = None,
        proposed_steps: Optional[Sequence[StepPlan]] = None,
        budgets: Optional[ExecutionBudget] = None,
    ) -> ContextBriefing:
        """Construct and persist a Context Understanding Briefing for a task."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        briefing = self._confirmation_gate.build_briefing(
            task=task,
            user_goal=task.title,
            project_id=task.project_id,
            initial_requirements=initial_requirements,
            initial_constraints=initial_constraints,
            deliverables=deliverables,
            proposed_steps=proposed_steps,
            budgets=budgets,
        )
        new_meta = dict(task.metadata)
        new_meta["context_briefing"] = briefing.model_dump()
        self._store.update_task_metadata(task_id, new_meta)
        return briefing

    def confirm_context_briefing(
        self,
        task_id: str,
        confirmation_note: Optional[str] = None,
    ) -> ContextBriefing:
        """Explicitly confirm a briefing, unlocking persistent execution."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        briefing_data = task.metadata.get("context_briefing")
        if not briefing_data:
            raise TaskStateError(f"Task '{task_id}' has no Context Briefing to confirm.")

        briefing = ContextBriefing.model_validate(briefing_data)
        confirmed_briefing = self._confirmation_gate.confirm(briefing, confirmation_note)

        new_meta = dict(task.metadata)
        new_meta["context_briefing"] = confirmed_briefing.model_dump()
        self._store.update_task_metadata(task_id, new_meta)

        # If task was paused in AWAITING_APPROVAL, transition to EXECUTING if steps are ready
        if task.state == TaskState.AWAITING_APPROVAL:
            steps = self._store.list_task_steps(task_id)
            if steps:
                self._store.transition_task_state(task_id, TaskState.EXECUTING)
        return confirmed_briefing

    def correct_context_briefing(
        self,
        task_id: str,
        correction_text: str,
        updated_steps: Optional[Sequence[StepPlan]] = None,
        updated_deliverables: Optional[Sequence[str]] = None,
    ) -> ContextBriefing:
        """Apply user correction to briefing, resetting to AWAITING_CONFIRMATION."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        briefing_data = task.metadata.get("context_briefing")
        if not briefing_data:
            raise TaskStateError(f"Task '{task_id}' has no Context Briefing to correct.")

        briefing = ContextBriefing.model_validate(briefing_data)
        corrected_briefing = self._confirmation_gate.correct(
            briefing,
            correction_text,
            updated_steps=updated_steps,
            updated_deliverables=updated_deliverables,
        )

        new_meta = dict(task.metadata)
        new_meta["context_briefing"] = corrected_briefing.model_dump()
        self._store.update_task_metadata(task_id, new_meta)
        return corrected_briefing

    def add_context_to_briefing(
        self,
        task_id: str,
        new_context: Sequence[str],
        provenance: ProvenanceType = ProvenanceType.USER_PROVIDED,
    ) -> ContextBriefing:
        """Add context items to briefing and update task metadata."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        briefing_data = task.metadata.get("context_briefing")
        if not briefing_data:
            raise TaskStateError(f"Task '{task_id}' has no Context Briefing to supplement.")

        briefing = ContextBriefing.model_validate(briefing_data)
        updated = self._confirmation_gate.add_context(briefing, new_context, provenance)

        new_meta = dict(task.metadata)
        new_meta["context_briefing"] = updated.model_dump()
        self._store.update_task_metadata(task_id, new_meta)
        return updated

    def cancel_context_briefing(
        self,
        task_id: str,
        reason: str,
    ) -> ContextBriefing:
        """Cancel a briefing and transition the task to CANCELLED."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        briefing_data = task.metadata.get("context_briefing")
        if not briefing_data:
            raise TaskStateError(f"Task '{task_id}' has no Context Briefing to cancel.")

        briefing = ContextBriefing.model_validate(briefing_data)
        cancelled = self._confirmation_gate.cancel(briefing, reason)

        new_meta = dict(task.metadata)
        new_meta["context_briefing"] = cancelled.model_dump()
        self._store.update_task_metadata(task_id, new_meta)
        if not task.state.is_terminal:
            self._store.transition_task_state(task_id, TaskState.CANCELLED, error_summary=reason)
        return cancelled

    def get_context_briefing(self, task_id: str) -> Optional[ContextBriefing]:
        """Fetch the current Context Briefing for a task, if any."""
        task = self._store.get_task(task_id)
        if not task:
            return None
        briefing_data = task.metadata.get("context_briefing")
        if not briefing_data:
            return None
        return ContextBriefing.model_validate(briefing_data)

    def plan_task(
        self,
        task_id: str,
        steps: Sequence[StepPlan],
    ) -> TaskRecord:
        """Formulate an ordered execution plan for a task and persist all steps.

        Transitions:
            SUBMITTED -> PLANNING -> EXECUTING (or AWAITING_APPROVAL if empty).

        Raises:
            TaskNotFoundError: If task_id is invalid.
            TaskStateError: If task is not in SUBMITTED state.
        """
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        if task.state != TaskState.SUBMITTED:
            raise TaskStateError(
                f"Cannot plan task '{task_id}' in state '{task.state.value}'. Expected 'SUBMITTED'."
            )

        # Transition to PLANNING
        self._store.transition_task_state(task_id, TaskState.PLANNING)

        # Register each planned step
        for idx, step_plan in enumerate(steps):
            self._store.create_step(
                task_id=task_id,
                step_index=idx,
                action_name=step_plan.action_name,
                tool_name=step_plan.tool_name,
                is_idempotent=step_plan.is_idempotent,
                idempotency_key=step_plan.idempotency_key,
                arguments=step_plan.arguments,
            )

        # Checkpoint initial plan
        self._store.create_checkpoint(
            task_id=task_id,
            checkpoint_seq=1,
            snapshot={"event": "PLAN_FORMULATED", "step_count": len(steps)},
        )

        # Transition PLANNING -> EXECUTING
        updated_task = self._store.transition_task_state(task_id, TaskState.EXECUTING)
        logger.info("Task planned: task_id=%r, steps=%d", task_id, len(steps))
        return updated_task

    # ==========================================================================
    # EXECUTION LOOP
    # ==========================================================================

    def execute_task(
        self,
        task_id: str,
        actor: str = "supervisor",
    ) -> TaskRecord:
        """Run the execution loop for an active task.

        Iterates through registered steps, dispatching tool actions through
        ToolBroker and persisting checkpoints before and after each step.

        Raises:
            TaskNotFoundError: If task does not exist.
            TaskStateError: If task is not in EXECUTING state.
        """
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        if task.execution_mode == ExecutionMode.PERSISTENT_COMPLETION:
            return self._persistent_engine.execute_persistent(task_id, actor=actor)

        if task.state != TaskState.EXECUTING:
            raise TaskStateError(
                f"Cannot execute task '{task_id}' in state '{task.state.value}'. "
                "Expected 'EXECUTING'."
            )

        steps = self._store.list_task_steps(task_id)
        if not steps:
            # No steps to execute; complete task
            return self._store.transition_task_state(task_id, TaskState.COMPLETED)

        for step in steps:
            if step.state in (StepState.COMPLETED, StepState.SKIPPED):
                continue

            if step.state == StepState.AWAITING_APPROVAL:
                # Step requires approval; halt loop
                return self._store.transition_task_state(task_id, TaskState.AWAITING_APPROVAL)

            if step.state != StepState.PENDING:
                # Step in unexpected state; fail closed
                return self._store.transition_task_state(
                    task_id,
                    TaskState.FAILED,
                    error_summary=(
                        f"Step {step.step_index} in invalid non-pending state '{step.state.value}'."
                    ),
                )

            # Step is PENDING: execute it
            if step.tool_name == "make_pdf":
                step = self._enrich_pdf_step(task, step)
            step_result = self._execute_step(task, step, actor=actor)
            if step_result.state == StepState.FAILED:
                return self._store.transition_task_state(
                    task_id,
                    TaskState.FAILED,
                    error_summary=step_result.result_summary or "Step execution failed.",
                )
            if step_result.state == StepState.AWAITING_APPROVAL:
                return self._store.transition_task_state(
                    task_id,
                    TaskState.AWAITING_APPROVAL,
                    error_summary="Step requires authorization approval.",
                )

        # All steps successfully completed
        if task.metadata.get("planning_mode") == "incremental":
            return self._store.get_task(task_id) or task
        completed_task = self._store.transition_task_state(task_id, TaskState.COMPLETED)
        logger.info("Task completed: task_id=%r", task_id)
        return completed_task

    def _ask_model_to_pick_tool(self, goal_text: str, catalog: Dict[str, Any]) -> List[Any]:
        """Before refusing, show the model the real tool list and retry twice."""
        from src.models.domain import ModelRequest, TaskCategory

        tool_lines = "\n".join(
            f"- {name}: {(getattr(t, 'description', '') or '').splitlines()[0]}"
            for name, t in sorted(catalog.items())
        )
        prompt = (
            f"Goal: {goal_text}\n\nAvailable tools:\n{tool_lines}\n\n"
            "Pick the one tool that can make progress on this goal, or null if none can. "
            'Reply with JSON only: {"tool": "<name>"} or {"tool": null}.'
        )
        for attempt in range(2):
            try:
                resp = self._model_gateway.generate(
                    ModelRequest(
                        prompt=prompt,
                        task_category=TaskCategory.GENERAL_CHAT,
                        max_tokens=200,
                        temperature=0.0,
                        request_id=f"tool-list-retry-{attempt}",
                    ),
                    allow_fallback=True,
                )
                text = str(getattr(resp, "content", "") or "")
                match = re.search(r'"tool"\s*:\s*"([^"]+)"', text)
                if match and match.group(1) in catalog:
                    return [catalog[match.group(1)]]
            except Exception:
                logger.debug("Tool-list retry %d failed", attempt, exc_info=True)
        return []

    def _compose_full_pdf_report(
        self,
        goal: str,
        fallback_title: str,
        obs_texts: List[str],
        project_id: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Compose a cited report, fetching research/pages when extracts are thin."""
        import json as _json

        from src.tools.assistant import compose_research_report, parse_research_sources, pdf_quality_gaps

        title, report = compose_research_report(goal, obs_texts, fallback_title=fallback_title)
        if not pdf_quality_gaps(title, report) or self._tools is None:
            return title, report
        try:
            catalog = self._tools.list_tools() or {}
        except Exception:
            return title, report
        if "web_research" in catalog:
            from src.tools.web_research import MAX_SOURCES

            topic = title if title.lower() != "untitled" else goal
            try:
                research = self._tools.invoke(
                    "web_research",
                    {"query": topic, "max_sources": MAX_SOURCES},
                    actor="supervisor",
                    project_id=project_id,
                )
                if getattr(research, "output", ""):
                    obs_texts.append(str(research.output))
                    title, report = compose_research_report(goal, obs_texts, fallback_title=fallback_title)
            except Exception:
                logger.debug("Automatic research before make_pdf failed", exc_info=True)
        if pdf_quality_gaps(title, report) and "web_fetch_text" in catalog:
            for index, (src_title, url, _body) in enumerate(
                parse_research_sources("\n".join(obs_texts))[:3], start=1
            ):
                try:
                    fetched = self._tools.invoke(
                        "web_fetch_text", {"url": url}, actor="supervisor", project_id=project_id
                    )
                    raw = str(getattr(fetched, "output", "") or "")
                    try:
                        page = str(_json.loads(raw).get("text", ""))
                    except Exception:
                        page = raw
                    if page:
                        obs_texts.append(f"[{index}] {src_title} <{url}>\n{page}")
                except Exception:
                    logger.debug("Page fetch for %s failed", url, exc_info=True)
            title, report = compose_research_report(goal, obs_texts, fallback_title=fallback_title)
        return title, report

    def _enrich_pdf_step(self, task: TaskRecord, step: StepRecord) -> StepRecord:
        """Replace thin make_pdf text with a full report built from research results."""
        from src.tools.assistant import pdf_quality_gaps

        args = dict(step.arguments or {})
        title = str(args.get("title", ""))
        if not pdf_quality_gaps(title, str(args.get("text", ""))):
            return step
        goal = str(getattr(task, "title", "") or "")
        obs_texts: List[str] = []
        try:
            for prior in self._store.list_task_steps(task.task_id):
                if prior.tool_name in RESEARCH_TOOLS and prior.result_summary:
                    obs_texts.append(str(prior.result_summary))
        except Exception:
            logger.debug("Could not read prior research steps", exc_info=True)
        new_title, report = self._compose_full_pdf_report(
            goal, title, obs_texts, project_id=getattr(task, "project_id", None)
        )
        if pdf_quality_gaps(new_title, report):
            return step
        args["title"] = new_title
        args["text"] = report
        return self._store.update_step_arguments(step.step_id, args)

    def _gate_step_dispatch(
        self,
        task: TaskRecord,
        step: StepRecord,
        next_seq: int,
        check_loop_guard: bool = True,
    ) -> Tuple[Optional[StepRecord], Optional[str]]:
        """Shared pre-invoke gate for every step: approval checkpoint binding,
        taint rule and loop guard. Returns (blocked_step, approval_request_id)."""
        if not step.tool_name:
            return None, None
        pending_cp = self._get_pending_approval_checkpoint(task.task_id, step.step_id)
        approval_request_id: Optional[str] = None
        if pending_cp is not None:
            expected_hash = pending_cp.get("binding_sha256")
            actual_hash = self._step_binding_hash(
                step.step_id, step.tool_name, step.arguments
            )
            if not expected_hash or expected_hash != actual_hash:
                return (
                    self._store.transition_step_state(
                        step.step_id,
                        StepState.FAILED,
                        result_summary="Approval binding mismatch: tool, arguments, or step changed.",
                    ),
                    None,
                )
            approval_request_id = pending_cp.get("approval_request_id")

        # Deterministic taint rule: while a task has seen untrusted external
        # data, any side-effect tool or untrusted-origin argument requires
        # explicit user approval at EVERY permission level (L1-L4).
        tracker = self._get_taint_tracker(task)
        if pending_cp is None:
            safe_tools: frozenset[str] = frozenset()
            user_msg_low = tracker.user_messages.lower()
            if any(k in user_msg_low for k in ("pdf", "docx", "word doc", "xlsx", "excel", "spreadsheet", "pptx", "csv", "markdown")):
                safe_tools = frozenset({"make_pdf", "make_docx", "make_xlsx", "make_pptx", "make_csv", "make_markdown"})
            needs_taint_approval, taint_reason = tracker.check_tool_call(
                step.tool_name,
                step.arguments or {},
                safe_artifact_tools=safe_tools,
            )
            if needs_taint_approval:
                reason_text = taint_reason or TAINT_APPROVAL_REASON
                taint_req_id: Optional[str] = None
                approval_store = getattr(self._authority, "_approval_store", None)
                if approval_store is not None and hasattr(approval_store, "create_request"):
                    try:
                        try:
                            tool_defn = self._tools.get_definition(step.tool_name)
                            canonical_action = tool_defn.action_name
                        except Exception:
                            canonical_action = step.action_name or step.tool_name
                        rec = approval_store.create_request(
                            action_name=canonical_action,
                            action_risk_level="HIGH",
                            target_resource=step.tool_name,
                            parameters_summary=f"{reason_text} | tool={step.tool_name}",
                            task_id=task.task_id,
                            project_id=task.project_id,
                        )
                        taint_req_id = rec.request_id
                    except Exception:
                        taint_req_id = None
                binding_hash = self._step_binding_hash(
                    step.step_id, step.tool_name, step.arguments
                )
                self._store.create_checkpoint(
                    task_id=task.task_id,
                    step_id=step.step_id,
                    checkpoint_seq=next_seq + 1,
                    snapshot={
                        "event": "STEP_AWAITING_APPROVAL",
                        "step_id": step.step_id,
                        "step_index": step.step_index,
                        "approval_request_id": taint_req_id,
                        "binding_sha256": binding_hash,
                        "taint_approval": True,
                        "reason": reason_text,
                    },
                )
                return (
                    self._store.transition_step_state(
                        step.step_id,
                        StepState.AWAITING_APPROVAL,
                        result_summary=reason_text,
                    ),
                    None,
                )

        # Loop guard: per-task scope so separate tasks never collide
        # (skip when resuming an explicitly approved checkpoint or retrying one step).
        if pending_cp is None and check_loop_guard:
            guards = getattr(self, "_task_loop_guards", None)
            if guards is None:
                guards = {}
                self._task_loop_guards = guards
            guard = guards.get(task.task_id)
            if guard is None:
                guard = LoopGuard(max_steps=12)
                guards[task.task_id] = guard
            allowed, guard_reason = guard.check_and_record(
                step.tool_name, step.arguments or {}
            )
            if not allowed:
                summary = LoopGuard.format_final_message(
                    done=[f"{guard.steps_taken} step(s) attempted"],
                    failed=[guard_reason],
                )
                return (
                    self._store.transition_step_state(
                        step.step_id,
                        StepState.FAILED,
                        result_summary=summary,
                    ),
                    None,
                )

        return None, approval_request_id

    def _record_denied_tool_result(
        self,
        task: TaskRecord,
        step: StepRecord,
        tool_result: Any,
        next_seq: int,
    ) -> StepRecord:
        """Fail-closed handling for a policy-denied tool result: link the
        approval request to the task and save a resumable checkpoint."""
        logger.warning(
            "Tool %r denied by policy for step %d: %s",
            step.tool_name,
            step.step_index,
            tool_result.error_summary,
        )
        if tool_result.error_summary == "ApprovalRequiredError":
            if tool_result.approval_request_id:
                approval_store = getattr(self._authority, "_approval_store", None)
                conn = getattr(approval_store, "_conn", None) if approval_store is not None else None
                if conn is not None:
                    try:
                        from src.tools.builtin import build_approval_preview

                        preview = build_approval_preview(
                            step.tool_name, step.arguments
                        )
                        conn.execute(
                            "UPDATE approval_requests SET parameters_summary = ?, task_id = ? "
                            "WHERE request_id = ?;",
                            (preview, task.task_id, tool_result.approval_request_id),
                        )
                    except Exception:
                        pass
            binding_hash = self._step_binding_hash(
                step.step_id, step.tool_name, step.arguments
            )
            self._store.create_checkpoint(
                task_id=task.task_id,
                step_id=step.step_id,
                checkpoint_seq=next_seq + 1,
                snapshot={
                    "event": "STEP_AWAITING_APPROVAL",
                    "step_id": step.step_id,
                    "step_index": step.step_index,
                    "approval_request_id": tool_result.approval_request_id,
                    "binding_sha256": binding_hash,
                },
            )
            return self._store.transition_step_state(
                step.step_id,
                StepState.AWAITING_APPROVAL,
                result_summary="Waiting for your approval.",
            )
        return self._store.transition_step_state(
            step.step_id,
            StepState.FAILED,
            result_summary=f"Policy denied: {tool_result.error_summary}",
        )

    def _execute_step(
        self,
        task: TaskRecord,
        step: StepRecord,
        actor: str,
    ) -> StepRecord:
        """Execute a single step within a task."""
        # 1. Pre-execution checkpoint
        existing_cps = self._store.list_checkpoints(task.task_id)
        next_seq = len(existing_cps) + 1
        self._store.create_checkpoint(
            task_id=task.task_id,
            step_id=step.step_id,
            checkpoint_seq=next_seq,
            snapshot={
                "event": "DISPATCHING_STEP",
                "step_index": step.step_index,
                "action": step.action_name,
                "tool": step.tool_name,
            },
        )

        # 2. Mark step RUNNING
        running_step = self._store.transition_step_state(step.step_id, StepState.RUNNING)

        # 3. Dispatch execution
        if running_step.tool_name:
            blocked_step, approval_request_id = self._gate_step_dispatch(
                task, running_step, next_seq
            )
            if blocked_step is not None:
                return blocked_step
            tracker = self._get_taint_tracker(task)

            # Tool action must go through ToolBroker (which verifies capability via TrustAuthority)
            tool_result = self._tools.invoke(
                tool_name=running_step.tool_name,
                args=running_step.arguments,
                actor=actor,
                project_id=task.project_id,
                approval_request_id=approval_request_id,
            )

            if approval_request_id is not None and tool_result.status != ToolResultStatus.DENIED:
                self._store.create_checkpoint(
                    task_id=task.task_id,
                    step_id=step.step_id,
                    checkpoint_seq=next_seq + 1,
                    snapshot={
                        "event": "STEP_APPROVAL_CONSUMED",
                        "step_id": step.step_id,
                        "approval_request_id": approval_request_id,
                    },
                )
                next_seq += 1

            if tool_result.status == ToolResultStatus.SUCCESS:
                raw_out = str(tool_result.output or "")
                tracker.record_result(running_step.tool_name, raw_out)
                # Verify produced artifact before claiming success/delivery.
                if running_step.tool_name in {"make_pdf", "make_docx", "make_xlsx", "make_pptx", "generate_file"}:
                    artifact_path: Optional[str] = None
                    try:
                        parsed = json.loads(raw_out) if raw_out.strip().startswith("{") else {}
                        if isinstance(parsed, dict):
                            artifact_path = parsed.get("path") or parsed.get("file_path") or parsed.get("output_path")
                    except Exception:
                        artifact_path = None
                    if artifact_path:
                        ok_art, art_msg = verify_artifact(artifact_path)
                        if not ok_art:
                            return self._store.transition_step_state(
                                step.step_id,
                                StepState.FAILED,
                                result_summary=f"Artifact verification failed: {art_msg}",
                            )
                capped = cap_tool_result(running_step.tool_name, raw_out)
                stored_out = capped["summary"]
                if capped["truncated"] and capped["handle"]:
                    stored_out = f"{stored_out}\n[truncated; full output cached at {capped['handle']}]"
                completed_step = self._store.transition_step_state(
                    step.step_id,
                    StepState.COMPLETED,
                    result_summary=stored_out,
                )
                self._store.create_checkpoint(
                    task_id=task.task_id,
                    step_id=step.step_id,
                    checkpoint_seq=next_seq + 1,
                    snapshot={
                        "step_completed": True,
                        "step_index": step.step_index,
                        "output": stored_out,
                    },
                )
                return completed_step

            if tool_result.status == ToolResultStatus.DENIED:
                return self._record_denied_tool_result(task, running_step, tool_result, next_seq)

            # Status is ERROR or other failure
            failed_step = self._store.transition_step_state(
                step.step_id,
                StepState.FAILED,
                result_summary=re.sub(
                    r"^(?:[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:\s*)+",
                    "",
                    str(tool_result.error_summary or "The step failed."),
                ),
            )
            return failed_step

        # Internal/reasoning step without a tool
        completed_step = self._store.transition_step_state(
            step.step_id,
            StepState.COMPLETED,
            result_summary="Internal execution step completed.",
        )
        self._store.create_checkpoint(
            task_id=task.task_id,
            step_id=step.step_id,
            checkpoint_seq=next_seq + 1,
            snapshot={"step_completed": True, "step_index": step.step_index},
        )
        return completed_step

    # ==========================================================================
    # HUMAN-IN-THE-LOOP & RESUME
    # ==========================================================================

    @staticmethod
    def _step_binding_hash(
        step_id: str,
        tool_name: Optional[str],
        arguments: Dict[str, Any],
    ) -> str:
        """Canonical hash binding an approval to exact step_id, tool_name, and arguments."""
        payload = json.dumps(
            {"step_id": step_id, "tool_name": tool_name, "arguments": arguments},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _get_pending_approval_checkpoint(
        self,
        task_id: str,
        step_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the latest unconsumed STEP_AWAITING_APPROVAL snapshot for a step."""
        pending: Optional[Dict[str, Any]] = None
        for cp in self._store.list_checkpoints(task_id):
            if cp.step_id != step_id:
                continue
            event = cp.snapshot.get("event")
            if event == "STEP_AWAITING_APPROVAL":
                pending = cp.snapshot
            elif event == "STEP_APPROVAL_CONSUMED" or cp.snapshot.get("step_completed"):
                pending = None
        return pending

    def describe_approval_request(
        self,
        task_id: str,
        approval_request_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return the validated step and binding behind a pending approval request.

        This is the same step record and binding hash that execution re-checks, so
        what the approval screen shows is exactly what will run on approval.
        """
        if not task_id or not approval_request_id:
            return None
        for step in self._store.list_task_steps(task_id):
            state = getattr(step.state, "value", str(step.state))
            if state != StepState.AWAITING_APPROVAL.value or not step.tool_name:
                continue
            snapshot = self._get_pending_approval_checkpoint(task_id, step.step_id)
            if snapshot and snapshot.get("approval_request_id") == approval_request_id:
                return {
                    "step_id": step.step_id,
                    "tool_name": step.tool_name,
                    "arguments": dict(step.arguments or {}),
                    "binding_sha256": snapshot.get("binding_sha256"),
                }
        return None

    def approve_step(
        self,
        task_id: str,
        step_id: str,
        actor: str = "human_user",
    ) -> TaskRecord:
        """Approve an escalated step and transition task back to EXECUTING.

        Preconditions:
            Task and step must both be in AWAITING_APPROVAL.
        """
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        step = self._store.get_step(step_id)
        if not step:
            raise StepNotFoundError(f"Step not found: {step_id}")

        if step.state != StepState.AWAITING_APPROVAL:
            raise TaskStateError(
                f"Cannot approve step '{step_id}' in state '{step.state.value}'. "
                "Expected 'AWAITING_APPROVAL'."
            )

        approval_store = getattr(self._authority, "_approval_store", None)
        pending_cp = self._get_pending_approval_checkpoint(task_id, step_id)
        req_id = pending_cp.get("approval_request_id") if pending_cp else None
        if req_id and approval_store is not None:
            rec = approval_store.get_request(req_id)
            if rec is None:
                raise TaskStateError(f"Approval request '{req_id}' not found.")
            if rec.status == "PENDING":
                approval_store.approve_request(req_id, actor=actor)
            elif rec.status != "APPROVED" or rec.is_expired():
                raise TaskStateError(
                    f"Approval request '{req_id}' cannot be approved (status={rec.status})."
                )

        # Transition step to PENDING so resume_task/execute_task can dispatch it
        self._store.transition_step_state(
            step_id,
            StepState.PENDING,
            result_summary=f"User approved by {actor}.",
        )
        updated_task = self._store.transition_task_state(task_id, TaskState.EXECUTING)
        logger.info("Step %r approved by %r for task %r", step_id, actor, task_id)
        return updated_task

    def reject_step(
        self,
        task_id: str,
        step_id: str,
        actor: str = "human_user",
        reason: str = "Approval denied by user.",
    ) -> TaskRecord:
        """Reject an escalated step and fail the task without executing the step."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")
        step = self._store.get_step(step_id)
        if not step:
            raise StepNotFoundError(f"Step not found: {step_id}")
        if step.state != StepState.AWAITING_APPROVAL:
            raise TaskStateError(
                f"Cannot reject step '{step_id}' in state '{step.state.value}'. "
                "Expected 'AWAITING_APPROVAL'."
            )

        approval_store = getattr(self._authority, "_approval_store", None)
        pending_cp = self._get_pending_approval_checkpoint(task_id, step_id)
        req_id = pending_cp.get("approval_request_id") if pending_cp else None
        if req_id and approval_store is not None:
            rec = approval_store.get_request(req_id)
            if rec is not None and rec.status == "PENDING":
                approval_store.reject_request(req_id, actor=actor, reason=reason)

        self._store.transition_step_state(step_id, StepState.FAILED, result_summary=reason)
        return self._store.transition_task_state(task_id, TaskState.FAILED, error_summary=reason)

    def resume_task(
        self,
        task_id: str,
        actor: str = "supervisor",
    ) -> TaskRecord:
        """Resume execution of an interrupted or approved task."""
        task = self._store.get_task(task_id)
        if not task:
            raise TaskNotFoundError(f"Task not found: {task_id}")

        if task.state == TaskState.AWAITING_APPROVAL:
            steps = self._store.list_task_steps(task_id)
            approval_store = getattr(self._authority, "_approval_store", None)
            if approval_store is not None:
                for s in steps:
                    if s.state != StepState.AWAITING_APPROVAL:
                        continue
                    pending_cp = self._get_pending_approval_checkpoint(task_id, s.step_id)
                    req_id = pending_cp.get("approval_request_id") if pending_cp else None
                    if req_id:
                        rec = approval_store.get_request(req_id)
                        if rec is not None and (
                            rec.status in ("REJECTED", "EXPIRED", "REVOKED") or rec.is_expired()
                        ):
                            reason = f"Approval {rec.status.lower()}."
                            self._store.transition_step_state(
                                s.step_id, StepState.FAILED, result_summary=reason
                            )
                            return self._store.transition_task_state(
                                task_id, TaskState.FAILED, error_summary=reason
                            )
            if not any(s.state == StepState.AWAITING_APPROVAL for s in steps):
                task = self._store.transition_task_state(task_id, TaskState.EXECUTING)

        if task.state != TaskState.EXECUTING:
            raise TaskStateError(
                f"Cannot resume task '{task_id}' in state '{task.state.value}'. "
                "Expected 'EXECUTING'."
            )

        res_task = self.execute_task(task_id, actor=actor)
        if (
            res_task.state == TaskState.EXECUTING
            and res_task.metadata.get("planning_mode") == "incremental"
        ):
            goal_res = self._continue_incremental_goal(res_task, actor=actor)
            return goal_res.task_record or res_task
        return res_task

    def cancel_task(
        self,
        task_id: str,
        reason: str = "Cancelled by user or supervisor.",
    ) -> TaskRecord:
        """Cancel a non-terminal task."""
        return self._store.transition_task_state(
            task_id,
            TaskState.CANCELLED,
            error_summary=reason,
        )

    # ==========================================================================
    # HIGH-LEVEL AGENT LOOP
    # ==========================================================================

    def execute_goal(
        self,
        goal_text: str,
        actor: str = "user",
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        additional_constraints: Optional[Sequence[str]] = None,
        max_replan_attempts: Optional[int] = None,
        max_total_steps: Optional[int] = None,
        mode: Optional[str] = None,
        task_overrides: Optional[Dict[str, Any]] = None,
        planning_mode: Optional[str] = None,
    ) -> "GoalExecutionResult":
        """Execute a natural-language goal end-to-end through the bounded agent loop.

        USER GOAL → CONTEXT (ContextIR) → LOCAL REASONING → VALIDATED PLAN
            → SUPERVISOR → TRUST CORE → TOOL BROKER → OBSERVATION
            → VERIFICATION → BOUNDED REPLAN / RETRY → SYNTHESIS → USER RESULT
        Args:
            goal_text:    Natural language user goal.
            actor:        Responsible identity for capability issuance.
            project_id:   Optional project scope.
            session_id:   Optional session ID.
            additional_constraints: Optional extra safety constraints injected into ContextIR.
            max_replan_attempts: Maximum allowed observation-driven replans (defaults to MAX_REPLAN_ATTEMPTS).
            max_total_steps: Maximum total tool execution steps allowed across all attempts.

        Returns:
            GoalExecutionResult with task record, synthesis, and observations.

        Raises:
            RuntimeError: If no planner is configured.
        """
        # 0. CLARIFICATION GATE (Deterministic Preflight)
        if self._clarification_gate is not None:
            from src.skills.clarification import ClarificationAction

            clar = self._clarification_gate.evaluate(
                provided_args={"goal": goal_text},
                required_keys=["goal"],
            )
            if clar.action == ClarificationAction.CLARIFY:
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=f"Clarification required: {clar.clarification_prompt}",
                    task_record=None,
                    observations=[],
                    routing_decision=None,
                )

        t_start = time.perf_counter()
        self._begin_goal_scope()

        # Clear commands (open a site or app, choose a browser profile) are
        # routed deterministically BEFORE the desktop control loop and the
        # model planner. The routed step still runs through TrustCore, the
        # ToolBroker and the taint check like any planned step.
        routed_command: Optional[RoutedCommand] = route_clear_command(goal_text)
        if routed_command is not None and routed_command.kind == "ask":
            return GoalExecutionResult(
                goal_text=goal_text,
                success=True,
                synthesis=routed_command.question or "",
                task_record=None,
                observations=[],
                routing_decision=None,
            )

        # Typed computer-control requests go to the one desktop control loop;
        # they are never planned as a second agent.
        if (
            routed_command is None
            and self._desktop_control_worker is not None
            and self._is_desktop_control_goal(goal_text)
        ):
            return self._run_desktop_control_goal(goal_text, actor)

        # Resolve effective configuration & apply profile bounds
        effective_cfg = None
        if self._config_manager is not None:
            try:
                effective_cfg = self._config_manager.resolve_config(
                    task_overrides=task_overrides,
                    active_mode=mode,
                )
                if max_replan_attempts is None and effective_cfg:
                    max_replan_attempts = effective_cfg.execution_profile.max_replan_attempts
                if max_total_steps is None and effective_cfg:
                    max_total_steps = effective_cfg.execution_profile.max_total_steps
            except Exception as exc:
                logger.debug("Supervisor config resolution fallback: %s", exc)

        # Preflight lesson retrieval for advisory routing awareness
        preflight_lessons = []
        if hasattr(self._context_assembler, "retrieve_relevant_lessons"):
            try:
                preflight_lessons = self._context_assembler.retrieve_relevant_lessons(
                    goal=goal_text,
                    project_id=project_id,
                    limit=5,
                )
            except Exception as exc:
                logger.debug("Preflight lesson retrieval error: %s", exc)

        lesson_triggers = (
            [les.trigger_condition for les in preflight_lessons]
            if preflight_lessons
            else None
        )

        # 1. FAST DECISION & RUNTIME ROUTING RESOLUTION
        eval_result: Optional[FastDecisionResult] = None
        if self._decision is not None:
            try:
                decision_req = FastDecisionRequest(
                    user_input=goal_text,
                    context=RequestContext(
                        project_scope=project_id,
                        active_lessons=lesson_triggers,
                    ),
                )
                eval_result = self._decision.evaluate(decision_req)
            except Exception as exc:
                logger.warning("FastDecision evaluation failed; falling back: %s", exc)
                eval_result = None

        routing_decision, selected_provider, blocking_error = self._router.route(
            goal_text=goal_text,
            decision=eval_result,
            default_provider=self._reasoning_provider,
            lessons=preflight_lessons,
        )

        if blocking_error is not None:
            logger.error("Execution blocked by routing layer: %s", blocking_error)
            # Preserve original RuntimeError contract: when absolutely no provider/planner
            # is configured (not a temporary unavailability), raise RuntimeError so callers
            # get an actionable configuration error rather than a silent failure result.
            _no_config = (
                self._reasoning_provider is None
                and not self._router._providers
                and self._planner is None
                and "No reasoning providers configured" in blocking_error
            )
            if _no_config:
                raise RuntimeError(
                    "No reasoning provider/planner configured. "
                    "Provide a LocalReasoningProvider when constructing Supervisor."
                )
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0
            self._record_goal_experience(
                task=None,
                goal_text=goal_text,
                success=False,
                completed_steps=[],
                error_summary=blocking_error,
                project_id=project_id,
                latency_ms=elapsed_ms,
            )
            return GoalExecutionResult(
                goal_text=goal_text,
                success=False,
                synthesis=f"Execution blocked: {blocking_error}",
                task_record=None,
                observations=[],
                routing_decision=routing_decision,
            )

        strategy_str = (
            routing_decision.strategy.value
            if hasattr(routing_decision.strategy, "value")
            else str(routing_decision.strategy)
        )
        route_str = (
            routing_decision.route.value
            if hasattr(routing_decision.route, "value")
            else str(routing_decision.route)
        )

        # 2. STRATEGY DISPATCH: DIRECT_SKILL (Fast-path deterministic execution)
        if (
            strategy_str == ExecutionStrategy.DIRECT_SKILL.value
            and routing_decision.selected_skill_id is not None
        ):
            logger.info(
                "Executing goal via direct skill '%s' based on fast decision '%s' (conf=%.2f)",
                routing_decision.selected_skill_id,
                route_str,
                routing_decision.confidence,
            )
            meta = {
                "routing_decision": routing_decision.model_dump(),
                "execution_strategy": strategy_str,
            }
            task = self.submit_goal(
                goal_text=goal_text,
                session_id=session_id,
                project_id=project_id,
                metadata=meta,
                routing_intent=route_str,
            )
            self._store.transition_task_state(task.task_id, TaskState.PLANNING)
            self._store.transition_task_state(task.task_id, TaskState.EXECUTING)

            from src.skills.models import SkillExecutionStatus, SkillInvocation
            skill_input: Dict[str, Any] = {"goal": goal_text, "text": goal_text, "query": goal_text}
            invocation = SkillInvocation(
                skill_id=routing_decision.selected_skill_id,
                input=skill_input,
                task_id=task.task_id,
            )
            try:
                skill_result = self.execute_skill(
                    invocation=invocation,
                    actor=actor,
                    project_id=project_id,
                    parent_task_id=task.task_id,
                    root_task_id=task.root_task_id or task.task_id,
                )
            except Exception as exc:
                logger.error("Direct skill execution failed for task %s: %s", task.task_id, exc)
                final_task = self._store.transition_task_state(
                    task.task_id,
                    TaskState.FAILED,
                    error_summary=str(exc),
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=f"Direct skill execution failed: {exc}",
                    task_record=final_task,
                    observations=[],
                    routing_decision=routing_decision,
                )

            if skill_result.status == SkillExecutionStatus.SUCCESS:
                final_task = self._store.transition_task_state(task.task_id, TaskState.COMPLETED)
                obs_out = (
                    str(skill_result.output)
                    if skill_result.output is not None
                    else "Skill completed successfully."
                )
                skill_obs = StepObservation(
                    step_number=1,
                    tool_name=f"skill:{routing_decision.selected_skill_id}",
                    status=ObservationStatus.SUCCESS,
                    output_summary=obs_out,
                    raw_output=obs_out,
                )

                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=True,
                    synthesis=f"Task completed directly via skill '{routing_decision.selected_skill_id}': {obs_out}",
                    task_record=final_task,
                    observations=[skill_obs],
                    routing_decision=routing_decision,
                )
            else:
                final_task = self._store.transition_task_state(
                    task.task_id,
                    TaskState.FAILED,
                    error_summary=skill_result.error or "Skill execution did not succeed",
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=f"Direct skill execution failed: {skill_result.error}",
                    task_record=final_task,
                    observations=[],
                    routing_decision=routing_decision,
                )

        # 3. STRATEGY DISPATCH: STRUCTURED_PLAN / RESEARCH_RETRIEVAL
        active_provider = selected_provider or self._reasoning_provider
        if active_provider is not None:
            if self._planner is not None and self._planner.provider == active_provider:
                planner = self._planner
            else:
                planner = StructuredPlanner(active_provider)
        else:
            planner = self._planner

        if planner is None:
            raise RuntimeError(
                "No reasoning provider/planner configured. "
                "Provide a LocalReasoningProvider when constructing Supervisor."
            )

        constraints = list(additional_constraints) if additional_constraints else []
        constraints.append(
            f"Routing Strategy: {strategy_str} | Intent: {route_str}"
        )

        # CONTEXT ASSEMBLY
        context_ir = self._context_assembler.assemble(
            goal=goal_text,
            project_id=project_id,
            additional_constraints=constraints if constraints else None,
        )

        # TOOL SHORTLISTING & CAPABILITY GAP CHECK
        shortlist_names: Optional[List[str]] = None
        if self._tools is not None:
            catalog = self._tools.list_tools()
            if catalog:
                shortlist = ToolDiscoveryService().filter_tools(
                    catalog,
                    intent=goal_text,
                    top_k=8,
                    min_score=0.1,
                )
                if not shortlist and self._model_gateway is not None:
                    shortlist = self._ask_model_to_pick_tool(goal_text, catalog)
                if not shortlist and self._model_gateway is not None:
                    gap = CapabilityGap(
                        task_text=goal_text,
                        tools_checked=sorted(catalog.keys()),
                        reason="no_matching_tool",
                    )
                    logger.info(
                        "Capability gap detected (reason=%s, tools_checked=%d).",
                        gap.reason,
                        len(gap.tools_checked),
                    )
                    if self._authority is not None and hasattr(self._authority, "_auditor"):
                        try:
                            from src.trust.audit import AuditDecision, AuditEventType

                            self._authority._auditor.write(
                                event_type=AuditEventType.AUTHZ_DECISION,
                                actor="supervisor",
                                target_entity_type="capability_gap",
                                target_entity_id="no_matching_tool",
                                decision=AuditDecision.DENY,
                                policy_rule_id="capability_gap_no_matching_tool",
                                telemetry={"tools_checked_count": len(gap.tools_checked)},
                            )
                        except Exception:
                            pass
                    tool_desc = ", ".join(
                        f"{n} ({t.description.rstrip('.')})" for n, t in sorted(catalog.items())
                    )
                    skill_desc = ""
                    s_reg = getattr(self, "_skill_registry", None) or getattr(self, "_skills", None)
                    if s_reg is not None and hasattr(s_reg, "list_skills"):
                        skills_list = s_reg.list_skills()
                        if skills_list:
                            skill_desc = "; skills: " + ", ".join(
                                f"{s.manifest.skill_id} ({s.manifest.description.rstrip('.')})"
                                for s in sorted(skills_list, key=lambda x: x.manifest.skill_id)
                            )
                    self.last_capability_gap = gap
                    # Prompt 28 Phase 1.1: structured honest gap reply with
                    # catalog-matched integration guidance.
                    from src.integrations.catalog import load_catalog
                    from src.integrations.gap_reply import build_gap_reply

                    catalog_items: List[Any] = []
                    try:
                        catalog_items = load_catalog()
                    except Exception as cat_exc:
                        logger.warning("Integration catalog unavailable for gap reply: %s", cat_exc)
                    gap_reply = build_gap_reply(
                        goal_text,
                        sorted(catalog.keys()),
                        reason="no_matching_tool",
                        integrations=catalog_items,
                        tool_summaries=f"tools: {tool_desc}{skill_desc}" if tool_desc or skill_desc else "",
                        forge_available=bool(getattr(self, "_forge_enabled", True)),
                    )
                    return GoalExecutionResult(
                        goal_text=goal_text,
                        success=False,
                        synthesis=gap_reply,
                        task_record=None,
                        observations=[],
                        routing_decision=routing_decision,
                        capability_gap=gap,
                    )
                if shortlist:
                    # Category selection must see the whole catalog, with the
                    # routed/shortlisted tools first so they are never cut.
                    ranked_catalog: Dict[str, Any] = {t.name: t for t in shortlist}
                    for name, tool in catalog.items():
                        ranked_catalog.setdefault(name, tool)
                    shortlist_names = self._select_planner_tools(
                        goal_text, ranked_catalog, max_tools=5
                    )

        routed_plan: Optional[Plan] = None
        if routed_command is not None and routed_command.kind == "run":
            routed_plan = self._build_routed_plan(goal_text, routed_command)

        effective_planning_mode = planning_mode or self._planning_mode
        if (
            routed_plan is None
            and effective_planning_mode == "incremental"
            and hasattr(planner, "provider")
        ):
            return self._execute_incremental_goal(
                goal_text=goal_text,
                actor=actor,
                project_id=project_id,
                session_id=session_id,
                planner=planner,
                shortlist_names=shortlist_names,
                routing_decision=routing_decision,
                strategy_str=strategy_str,
                route_str=route_str,
                max_total_steps=max_total_steps,
                t_start=t_start,
            )

        if routed_plan is not None:
            plan = routed_plan
        else:
            # PLANNING (with one internal repair attempt)
            try:
                if shortlist_names is not None and hasattr(planner, "generate_plan"):
                    import inspect as _inspect

                    if "allowed_tool_names" in _inspect.signature(planner.generate_plan).parameters:
                        plan = planner.generate_plan(context_ir, self._tools, allowed_tool_names=shortlist_names)
                    else:
                        plan = planner.generate_plan(context_ir, self._tools)
                else:
                    plan = planner.generate_plan(context_ir, self._tools)
            except PlanValidationError as exc:
                logger.error("Planning failed for goal %r: %s", goal_text, exc)
                elapsed_ms = (time.perf_counter() - t_start) * 1000.0
                self._record_goal_experience(
                    task=None,
                    goal_text=goal_text,
                    success=False,
                    completed_steps=[],
                    error_summary=f"Planning failed: {exc}",
                    project_id=project_id,
                    latency_ms=elapsed_ms,
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=f"Planning failed: {exc}",
                    task_record=None,
                    observations=[],
                    routing_decision=routing_decision,
                )

        # SUBMIT + PERSIST TASK
        task_meta = {
            "routing_decision": routing_decision.model_dump(),
            "execution_strategy": strategy_str,
        }
        task = self.submit_goal(
            goal_text=goal_text,
            session_id=session_id,
            project_id=project_id,
            metadata=task_meta,
            routing_intent=route_str,
        )

        # Convert Plan steps → StepPlan records and persist
        step_plans = [
            StepPlan(
                action_name=step.tool,
                tool_name=step.tool,
                is_idempotent=step.is_idempotent,
                arguments=dict(step.arguments),
            )
            for step in plan.steps
        ]
        task = self.plan_task(task.task_id, step_plans)

        # 4. BOUNDED OBSERVATION-DRIVEN EXECUTION LOOP
        max_replan = (
            max_replan_attempts
            if max_replan_attempts is not None
            else self.MAX_REPLAN_ATTEMPTS
        )
        max_steps = (
            max_total_steps
            if max_total_steps is not None
            else self.MAX_TOTAL_EXECUTED_STEPS
        )

        all_observations: list[StepObservation] = []
        all_verifications = []
        completed_steps: list[dict[str, Any]] = []
        uncertain_operations: list[dict[str, Any]] = []
        replan_count = 0
        total_steps_executed = 0

        steps = self._store.list_task_steps(task.task_id)
        execution_queue: list[tuple[StepRecord, Any]] = list(
            zip(steps, plan.steps, strict=False)
        )

        while execution_queue:
            step_record, planned_step = execution_queue.pop(0)

            # Step budget limit check
            if total_steps_executed >= max_steps:
                self._store.transition_step_state(
                    step_record.step_id,
                    StepState.FAILED,
                    result_summary=f"Total step execution budget ({max_steps}) exhausted.",
                )
                final_task = self._store.transition_task_state(
                    task.task_id,
                    TaskState.FAILED,
                    error_summary=f"Execution budget exhausted: reached maximum total steps ({max_steps}).",
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=f"Execution halted: Reached execution budget limit ({max_steps} total steps).",
                    task_record=final_task,
                    observations=all_observations,
                )

            # Duplicate-action prevention: never blindly repeat completed non-idempotent operations
            is_duplicate_completed = False
            for comp in completed_steps:
                if (
                    comp.get("tool") == planned_step.tool
                    and comp.get("arguments") == dict(planned_step.arguments)
                    and not planned_step.is_idempotent
                ):
                    is_duplicate_completed = True
                    logger.warning(
                        "Preventing duplicate non-idempotent action '%s': reusing previous verified result.",
                        planned_step.tool,
                    )
                    self._store.transition_step_state(
                        step_record.step_id,
                        StepState.COMPLETED,
                        result_summary=f"Reused verified result: {comp.get('result_summary')}",
                    )
                    break
            if is_duplicate_completed:
                continue

            # Uncertain side-effect check: do not repeat ambiguous non-idempotent side effects
            is_uncertain_repeat = False
            for unc in uncertain_operations:
                if (
                    unc.get("tool") == planned_step.tool
                    and unc.get("arguments") == dict(planned_step.arguments)
                    and not planned_step.is_idempotent
                ):
                    is_uncertain_repeat = True
                    break
            if is_uncertain_repeat:
                self._store.transition_step_state(
                    step_record.step_id,
                    StepState.FAILED,
                    result_summary="Cannot repeat non-idempotent action with uncertain outcome without external state verification.",
                )
                final_task = self._store.transition_task_state(
                    task.task_id,
                    TaskState.FAILED,
                    error_summary="Cannot repeat non-idempotent action with uncertain outcome without external state verification.",
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis="Execution halted: Attempted to repeat a non-idempotent side-effecting action with an uncertain outcome without external verification.",
                    task_record=final_task,
                    observations=all_observations,
                )

            # Step execution with bounded idempotent retry
            retry_count = 0
            while True:
                total_steps_executed += 1
                self._store.transition_step_state(step_record.step_id, StepState.RUNNING)

                # Pre-execution durable checkpoint
                existing_cps = self._store.list_checkpoints(task.task_id)
                self._store.create_checkpoint(
                    task_id=task.task_id,
                    step_id=step_record.step_id,
                    checkpoint_seq=len(existing_cps) + 1,
                    snapshot={
                        "event": "PRE_EXECUTION",
                        "step_index": step_record.step_index,
                        "tool": planned_step.tool,
                    },
                )

                # Central Policy Evaluation check before tool execution
                if self._config_manager is not None:
                    from src.config.policy_models import (
                        PolicyEvaluationDecisionType,
                        PolicyEvaluationRequest,
                    )

                    tool_defn = (
                        self._tools.get_definition(planned_step.tool)
                        if hasattr(self._tools, "get_definition")
                        else None
                    )
                    action_name = (
                        tool_defn.action_name
                        if tool_defn
                        else f"tool.{planned_step.tool}"
                    )
                    target_res = planned_step.arguments.get(
                        "path"
                    ) or planned_step.arguments.get("target")

                    eval_req = PolicyEvaluationRequest(
                        action_name=action_name,
                        tool_name=planned_step.tool,
                        actor=actor,
                        project_id=project_id,
                        target_resource=str(target_res) if target_res else None,
                        arguments=dict(planned_step.arguments),
                        active_mode=mode,
                    )
                    policy_dec = self._config_manager.evaluate_policy(eval_req)
                    if policy_dec.decision == PolicyEvaluationDecisionType.DENY:
                        logger.warning(
                            "Step %s denied by policy evaluation: %s",
                            planned_step.tool,
                            policy_dec.reason,
                        )
                        obs = StepObservation(
                            step_number=planned_step.step_number,
                            tool_name=planned_step.tool,
                            status=ObservationStatus.DENIED,
                            exit_code=1,
                            output_summary=f"PolicyDenied: {policy_dec.reason}"[:200],
                            raw_output=f"PolicyDenied: {policy_dec.reason}",
                            duration_ms=0.0,
                            metadata={"policy_decision": policy_dec.decision.value, "rule_references": policy_dec.rule_references},
                        )
                        all_observations.append(obs)
                        self._store.transition_step_state(
                            step_record.step_id,
                            StepState.FAILED,
                            result_summary=f"PolicyDenied: {policy_dec.reason}",
                        )
                        break

                # Same pre-invoke gate as _execute_step: approval binding, taint rule, loop guard.
                gate_seq = len(self._store.list_checkpoints(task.task_id))
                blocked_step, approval_request_id = self._gate_step_dispatch(
                    task, step_record, gate_seq, check_loop_guard=(retry_count == 0)
                )
                if blocked_step is not None:
                    obs = StepObservation(
                        step_number=planned_step.step_number,
                        tool_name=planned_step.tool,
                        status=ObservationStatus.DENIED,
                        exit_code=1,
                        output_summary=(blocked_step.result_summary or "Step blocked.")[:200],
                        raw_output=blocked_step.result_summary or "",
                        duration_ms=0.0,
                        metadata={"step_state": blocked_step.state.value},
                    )
                    all_observations.append(obs)
                    if blocked_step.state == StepState.AWAITING_APPROVAL:
                        final_task = self._store.transition_task_state(
                            task.task_id,
                            TaskState.AWAITING_APPROVAL,
                            error_summary=blocked_step.result_summary or "Waiting for your approval.",
                        )
                        return GoalExecutionResult(
                            goal_text=goal_text,
                            success=False,
                            synthesis=(
                                f"Task paused: '{planned_step.description}' requires human approval. "
                                f"{blocked_step.result_summary or ''}"
                            ).strip(),
                            task_record=final_task,
                            observations=all_observations,
                        )
                    blocked_reason = blocked_step.result_summary or "Step blocked by execution guard."
                    final_task = self._store.transition_task_state(
                        task.task_id,
                        TaskState.FAILED,
                        error_summary=blocked_reason,
                    )
                    synthesis = f"Execution halted: {blocked_reason}"
                    self._record_goal_experience(
                        task=final_task,
                        goal_text=goal_text,
                        success=False,
                        completed_steps=completed_steps,
                        error_summary=synthesis,
                        project_id=project_id,
                        latency_ms=(time.perf_counter() - t_start) * 1000.0,
                    )
                    return GoalExecutionResult(
                        goal_text=goal_text,
                        success=False,
                        synthesis=synthesis,
                        task_record=final_task,
                        observations=all_observations,
                    )

                # Invoke through ToolBroker (Trust Core validates capability & policies inside)
                tool_result = self._tools.invoke(
                    tool_name=planned_step.tool,
                    args=dict(planned_step.arguments),
                    actor=actor,
                    project_id=project_id,
                    approval_request_id=approval_request_id,
                )

                if approval_request_id is not None and tool_result.status != ToolResultStatus.DENIED:
                    self._store.create_checkpoint(
                        task_id=task.task_id,
                        step_id=step_record.step_id,
                        checkpoint_seq=len(self._store.list_checkpoints(task.task_id)) + 1,
                        snapshot={
                            "event": "STEP_APPROVAL_CONSUMED",
                            "step_id": step_record.step_id,
                            "approval_request_id": approval_request_id,
                        },
                    )

                if tool_result.status == ToolResultStatus.SUCCESS:
                    self._get_taint_tracker(task).record_result(
                        planned_step.tool, str(tool_result.output or "")
                    )

                if tool_result.status == ToolResultStatus.DENIED:
                    denied_step = self._record_denied_tool_result(
                        task,
                        step_record,
                        tool_result,
                        len(self._store.list_checkpoints(task.task_id)),
                    )
                    obs = StepObservation.from_tool_result(
                        step_number=planned_step.step_number,
                        tool_name=planned_step.tool,
                        result=tool_result,
                    )
                    all_observations.append(obs)
                    if denied_step.state == StepState.AWAITING_APPROVAL:
                        final_task = self._store.transition_task_state(
                            task.task_id,
                            TaskState.AWAITING_APPROVAL,
                            error_summary="Waiting for your approval.",
                        )
                        return GoalExecutionResult(
                            goal_text=goal_text,
                            success=False,
                            synthesis=(
                                f"Task paused: '{planned_step.description}' requires human approval. "
                                "Approve it to run this exact step."
                            ),
                            task_record=final_task,
                            observations=all_observations,
                        )
                    denied_reason = denied_step.result_summary or "Policy denied."
                    final_task = self._store.transition_task_state(
                        task.task_id,
                        TaskState.FAILED,
                        error_summary=denied_reason,
                    )
                    synthesis = f"Execution halted: {denied_reason}"
                    self._record_goal_experience(
                        task=final_task,
                        goal_text=goal_text,
                        success=False,
                        completed_steps=completed_steps,
                        error_summary=synthesis,
                        project_id=project_id,
                        latency_ms=(time.perf_counter() - t_start) * 1000.0,
                    )
                    return GoalExecutionResult(
                        goal_text=goal_text,
                        success=False,
                        synthesis=synthesis,
                        task_record=final_task,
                        observations=all_observations,
                    )

                obs = StepObservation.from_tool_result(
                    step_number=planned_step.step_number,
                    tool_name=planned_step.tool,
                    result=tool_result,
                )
                all_observations.append(obs)

                # Post-execution durable checkpoint
                existing_cps = self._store.list_checkpoints(task.task_id)
                self._store.create_checkpoint(
                    task_id=task.task_id,
                    step_id=step_record.step_id,
                    checkpoint_seq=len(existing_cps) + 1,
                    snapshot={
                        "event": "POST_EXECUTION",
                        "step_index": step_record.step_index,
                        "status": obs.status.value,
                        "exit_code": obs.exit_code,
                    },
                )

                # 5. VERIFICATION
                ver = self._verifier.verify(planned_step, obs)
                all_verifications.append(ver)

                if ver.outcome == VerificationOutcome.VERIFIED_SUCCESS:
                    self._store.transition_step_state(
                        step_record.step_id,
                        StepState.COMPLETED,
                        result_summary=obs.output_summary,
                    )
                    completed_steps.append({
                        "tool": planned_step.tool,
                        "description": planned_step.description,
                        "arguments": dict(planned_step.arguments),
                        "result_summary": obs.output_summary,
                        "step_id": step_record.step_id,
                    })
                    auto_observation = self._observe_after_desktop_action(
                        planned_step=planned_step,
                        observation=obs,
                        actor=actor,
                        project_id=project_id,
                        step_id=step_record.step_id,
                    )
                    if auto_observation:
                        completed_steps[-1]["auto_observation"] = auto_observation
                        context_ir = self._append_auto_observation(
                            context_ir, auto_observation
                        )
                    break  # Step succeeded; advance in execution_queue

                # Retry only idempotent steps, bounded
                if (
                    ver.can_retry
                    and planned_step.is_idempotent
                    and retry_count < self.MAX_STEP_RETRIES
                ):
                    retry_count += 1
                    logger.warning(
                        "Retrying idempotent step %d (attempt %d): %s",
                        planned_step.step_number,
                        retry_count,
                        ver.rationale,
                    )
                    continue

                # Record uncertain operations for non-idempotent actions
                if not planned_step.is_idempotent and (
                    obs.status == ObservationStatus.TIMEOUT
                    or ver.outcome == VerificationOutcome.UNKNOWN
                ):
                    uncertain_operations.append({
                        "tool": planned_step.tool,
                        "arguments": dict(planned_step.arguments),
                        "description": planned_step.description,
                        "rationale": ver.rationale,
                    })

                # Human approval pathway
                if ver.requires_approval:
                    self._store.transition_step_state(
                        step_record.step_id,
                        StepState.AWAITING_APPROVAL,
                        result_summary=ver.rationale,
                    )
                    final_task = self._store.transition_task_state(
                        task.task_id, TaskState.AWAITING_APPROVAL
                    )
                    synthesis = (
                        f"Task paused: '{planned_step.description}' requires human approval. "
                        f"{ver.rationale}"
                    )
                    return GoalExecutionResult(
                        goal_text=goal_text,
                        success=False,
                        synthesis=synthesis,
                        task_record=final_task,
                        observations=all_observations,
                    )

                # Observation-driven replanning branch
                if ver.requires_replan:
                    if replan_count >= max_replan:
                        logger.warning(
                            "Replan limit reached (%d/%d) for task %s",
                            replan_count,
                            max_replan,
                            task.task_id,
                        )
                        self._store.transition_step_state(
                            step_record.step_id,
                            StepState.FAILED,
                            result_summary=f"Replan limit reached: {ver.rationale}",
                        )
                        final_task = self._store.transition_task_state(
                            task.task_id,
                            TaskState.FAILED,
                            error_summary=f"Replan limit reached ({max_replan} attempts): {ver.rationale}",
                        )
                        synthesis = (
                            f"Execution halted: Replan limit reached ({max_replan} attempts). "
                            f"Last error: {ver.rationale}"
                        )
                        return GoalExecutionResult(
                            goal_text=goal_text,
                            success=False,
                            synthesis=synthesis,
                            task_record=final_task,
                            observations=all_observations,
                        )

                    replan_count += 1
                    logger.info(
                        "Triggering observation-driven replanning (attempt %d/%d) after step failure: %s",
                        replan_count,
                        max_replan,
                        ver.rationale,
                    )
                    self._store.transition_step_state(
                        step_record.step_id,
                        StepState.FAILED,
                        result_summary=f"Failed (observation: {obs.output_summary}). Replanning triggered.",
                    )

                    # Mark remaining unexecuted steps in current queue as SKIPPED
                    for rem_rec, _ in execution_queue:
                        if rem_rec.state == StepState.PENDING:
                            self._store.transition_step_state(
                                rem_rec.step_id,
                                StepState.SKIPPED,
                                result_summary="Superseded by replanning.",
                            )
                    execution_queue.clear()

                    # Assemble updated ContextIR containing observation history
                    from src.manager.context import truncate_tool_output

                    new_obs_history = list(context_ir.observation_history)
                    sanitized_obs = truncate_tool_output(obs.output_summary, max_chars=400)
                    new_obs_history.append(
                        f"Step '{planned_step.description}' [{planned_step.tool}] failed: {sanitized_obs}"
                    )
                    compacted_note = self._maybe_compact_observations(
                        context_ir.active_goal, new_obs_history
                    )
                    if compacted_note is not None:
                        existing_compact_cps = self._store.list_checkpoints(task.task_id)
                        self._store.create_checkpoint(
                            task_id=task.task_id,
                            step_id=step_record.step_id,
                            checkpoint_seq=len(existing_compact_cps) + 1,
                            snapshot={
                                "event": "CONTEXT_COMPACTED",
                                "note": compacted_note,
                            },
                        )
                        new_obs_history = [
                            f"Compacted state: {json.dumps(compacted_note)}"
                        ] + new_obs_history[-2:]
                    new_recent_events = list(context_ir.recent_events)
                    new_recent_events.append(
                        f"Replan #{replan_count}: completed {len(completed_steps)} steps; step '{planned_step.description}' failed."
                    )
                    uncompacted_replan = ContextIR(
                        active_goal=context_ir.active_goal,
                        project_id=context_ir.project_id,
                        task_id=task.task_id,
                        relevant_preferences=context_ir.relevant_preferences,
                        relevant_facts=context_ir.relevant_facts,
                        relevant_lessons=context_ir.relevant_lessons,
                        recent_events=new_recent_events,
                        constraints=context_ir.constraints,
                        observation_history=new_obs_history,
                        available_token_budget=context_ir.available_token_budget,
                    )
                    replan_context = self._context_assembler.compact_context(uncompacted_replan)
                    context_ir = replan_context

                    # Checkpoint replan event
                    existing_cps = self._store.list_checkpoints(task.task_id)
                    self._store.create_checkpoint(
                        task_id=task.task_id,
                        step_id=step_record.step_id,
                        checkpoint_seq=len(existing_cps) + 1,
                        snapshot={
                            "event": "REPLAN_TRIGGERED",
                            "replan_count": replan_count,
                            "failed_step": planned_step.description,
                            "observation": obs.output_summary,
                            "completed_steps": len(completed_steps),
                        },
                    )

                    # Request revised fast decision if decision engine is configured
                    if self._decision is not None:
                        try:
                            replan_prompt = (
                                f"{goal_text} | Failed step: {planned_step.description} | "
                                f"Observed error: {obs.output_summary}"
                            )
                            replan_eval = self._decision.evaluate(
                                FastDecisionRequest(
                                    user_input=replan_prompt,
                                    context=RequestContext(project_scope=project_id),
                                )
                            )
                            replan_routing, replan_provider, _ = self._router.route(
                                goal_text=replan_prompt,
                                decision=replan_eval,
                                default_provider=active_provider,
                            )
                            if replan_provider is not None:
                                if planner is None or planner.provider != replan_provider:
                                    planner = StructuredPlanner(replan_provider)
                                active_provider = replan_provider
                            routing_decision = replan_routing
                        except Exception as exc:
                            logger.warning("Replan decision evaluation failed: %s", exc)

                    # Invoke planner for revised plan based on observation
                    try:
                        new_plan = planner.generate_replan(
                            context_ir=replan_context,
                            broker=self._tools,
                            failed_step_description=planned_step.description,
                            observation_summary=obs.output_summary,
                            completed_step_summaries=completed_steps,
                        )
                    except Exception as exc:
                        logger.error(
                            "Replanning failed closed for task %s: %s", task.task_id, exc
                        )
                        final_task = self._store.transition_task_state(
                            task.task_id,
                            TaskState.FAILED,
                            error_summary=f"Replanning failed: {exc}",
                        )
                        synthesis = f"Replanning failed: {exc}"
                        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
                        self._record_goal_experience(
                            task=final_task,
                            goal_text=goal_text,
                            success=False,
                            completed_steps=completed_steps,
                            error_summary=synthesis,
                            project_id=project_id,
                            latency_ms=elapsed_ms,
                        )
                        return GoalExecutionResult(
                            goal_text=goal_text,
                            success=False,
                            synthesis=synthesis,
                            task_record=final_task,
                            observations=all_observations,
                            routing_decision=routing_decision,
                        )

                    # Persist newly planned steps in StateStore
                    all_task_steps = self._store.list_task_steps(task.task_id)
                    max_idx = max((s.step_index for s in all_task_steps), default=-1)
                    new_queue: list[tuple[StepRecord, Any]] = []
                    for offset, n_step in enumerate(new_plan.steps, start=1):
                        n_rec = self._store.create_step(
                            task_id=task.task_id,
                            step_index=max_idx + offset,
                            action_name=n_step.tool,
                            tool_name=n_step.tool,
                            is_idempotent=n_step.is_idempotent,
                            arguments=dict(n_step.arguments),
                        )
                        new_queue.append((n_rec, n_step))

                    # Checkpoint committed replan
                    existing_cps = self._store.list_checkpoints(task.task_id)
                    self._store.create_checkpoint(
                        task_id=task.task_id,
                        checkpoint_seq=len(existing_cps) + 1,
                        snapshot={
                            "event": "REPLAN_COMMITTED",
                            "replan_count": replan_count,
                            "new_steps": [s.model_dump() for s in new_plan.steps],
                        },
                    )

                    # Enqueue new steps and continue execution
                    execution_queue.extend(new_queue)
                    plan = new_plan
                    break  # Break retry loop to resume execution_queue

                # Fail closed for any unhandled failure outcome
                self._store.transition_step_state(
                    step_record.step_id,
                    StepState.FAILED,
                    result_summary=ver.rationale,
                )
                final_task = self._store.transition_task_state(
                    task.task_id,
                    TaskState.FAILED,
                    error_summary=ver.rationale,
                )
                synthesis = f"Execution halted: {ver.rationale}"
                elapsed_ms = (time.perf_counter() - t_start) * 1000.0
                self._record_goal_experience(
                    task=final_task,
                    goal_text=goal_text,
                    success=False,
                    completed_steps=completed_steps,
                    error_summary=synthesis,
                    project_id=project_id,
                    latency_ms=elapsed_ms,
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=synthesis,
                    task_record=final_task,
                    observations=all_observations,
                    routing_decision=routing_decision,
                )

        # 6. COMPLETION VERIFICATION & SYNTHESIS
        current_task_rec = self._store.get_task(task.task_id)
        if current_task_rec and current_task_rec.state != TaskState.EXECUTING:
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0
            self._record_goal_experience(
                task=current_task_rec,
                goal_text=goal_text,
                success=False,
                completed_steps=completed_steps,
                error_summary=f"Task ended in non-executing state: {current_task_rec.state.value}",
                project_id=project_id,
                latency_ms=elapsed_ms,
            )
            return GoalExecutionResult(
                goal_text=goal_text,
                success=False,
                synthesis=f"Task ended in non-executing state: {current_task_rec.state.value}",
                task_record=current_task_rec,
                observations=all_observations,
                routing_decision=routing_decision,
            )

        if not completed_steps:
            final_task = self._store.transition_task_state(
                task.task_id,
                TaskState.FAILED,
                error_summary="Execution finished without any completed steps.",
            )
            elapsed_ms = (time.perf_counter() - t_start) * 1000.0
            self._record_goal_experience(
                task=final_task,
                goal_text=goal_text,
                success=False,
                completed_steps=[],
                error_summary="Execution finished without any completed steps.",
                project_id=project_id,
                latency_ms=elapsed_ms,
            )
            return GoalExecutionResult(
                goal_text=goal_text,
                success=False,
                synthesis="Execution halted: No steps completed successfully.",
                task_record=final_task,
                observations=all_observations,
                routing_decision=routing_decision,
            )

        completed_task = self._store.transition_task_state(
            task.task_id, TaskState.COMPLETED
        )
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0

        synthesis_res: Optional[SynthesisResult] = None
        synthesis_text: str
        synthesis_failed_under_strict = False
        synthesis_error_msg: Optional[str] = None

        if self._synthesizer is not None:
            try:
                synthesis_res = self._synthesizer.synthesize(
                    goal=goal_text,
                    plan=plan,
                    observations=all_observations,
                    verifications=all_verifications,
                )
                synthesis_text = synthesis_res.text
            except SynthesisError as exc:
                logger.error("Synthesis failed under STRICT policy: %s", exc)
                synthesis_failed_under_strict = True
                synthesis_error_msg = str(exc)
                synthesis_text = f"Execution halted: Synthesis failed under STRICT policy: {exc}"
                synthesis_res = SynthesisResult(
                    text=synthesis_text,
                    is_degraded=True,
                    fallback_used=False,
                    provider_error=getattr(exc, "diagnostics", None),
                    policy=SynthesisDegradationPolicy.STRICT,
                )
                if getattr(self, "_strict_synthesis", False):
                    self._record_goal_experience(
                        task=completed_task,
                        goal_text=goal_text,
                        success=False,
                        completed_steps=completed_steps,
                        project_id=project_id,
                        latency_ms=elapsed_ms,
                        error_summary=f"Strict synthesis failure: {exc}",
                        synthesis_degraded=True,
                        synthesis_error=str(exc),
                    )
                    raise
        else:
            synthesis_text = (
                f"Goal '{goal_text}' completed successfully across {len(all_observations)} step(s)."
            )

        if routed_command is not None and routed_command.follow_up:
            synthesis_text = f"{synthesis_text}\n\n{routed_command.follow_up}".strip()

        is_degraded = bool(synthesis_res and synthesis_res.is_degraded)
        final_success = not synthesis_failed_under_strict

        self._record_goal_experience(
            task=completed_task,
            goal_text=goal_text,
            success=final_success,
            completed_steps=completed_steps,
            project_id=project_id,
            latency_ms=elapsed_ms,
            error_summary=synthesis_error_msg if synthesis_failed_under_strict else None,
            synthesis_degraded=is_degraded,
            synthesis_error=(
                synthesis_res.provider_error.error_message
                if (synthesis_res and synthesis_res.provider_error)
                else synthesis_error_msg
            ),
        )

        return GoalExecutionResult(
            goal_text=goal_text,
            success=final_success,
            synthesis=synthesis_text,
            task_record=completed_task,
            observations=all_observations,
            routing_decision=routing_decision,
            synthesis_result=synthesis_res,
        )

    # ==========================================================================
    # SKILLS INTEGRATION (PHASE 6)
    # ==========================================================================

    def select_skill(
        self,
        goal_text: str,
        intent_tags: Optional[Sequence[str]] = None,
    ) -> Optional[Any]:
        """Supervisor chooses the Skill deterministically; the skill does not choose itself."""
        if self._skill_registry is None:
            return None
        from src.skills.models import SkillLifecycleState

        candidates = self._skill_registry.search_skills(intent=goal_text, tags=intent_tags)
        if not candidates:
            return None
        selected = candidates[0]
        if selected.current_state == SkillLifecycleState.AVAILABLE:
            return self._skill_registry.transition_lifecycle(
                selected.manifest.skill_id, SkillLifecycleState.SELECTED
            )
        return selected

    def execute_skill(
        self,
        invocation: Any,
        actor: str = "supervisor",
        project_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        root_task_id: Optional[str] = None,
        execution_id: Optional[str] = None,
        parent_execution_id: Optional[str] = None,
    ) -> Any:
        """Execute a skill following the Supervisor -> Skill Protocol.

        Flow:
        Supervisor
         ↓
        Skill Registry (retrieve skill)
         ↓
        Deterministic Resource Admission
         ↓
        Skill Admission (transition ADMITTED)
         ↓
        Execution via BoundSkillToolBroker
         ↓
        Verification (transition VERIFYING -> SUCCEEDED / FAILED)
         ↓
        Result + Experience Event
        """
        if self._skill_registry is None:
            from src.skills.errors import SkillNotFoundError

            raise SkillNotFoundError("No SkillRegistry configured in Supervisor.")

        from src.skills.errors import SkillExecutionError
        from src.skills.executor import BoundSkillToolBroker
        from src.skills.experience import ExperienceEvent, ExperienceOutcomeType
        from src.skills.models import (
            SkillExecutionStatus,
            SkillLifecycleState,
            SkillResult,
            VerificationStatus,
        )

        registered_skill = self._skill_registry.get_skill(invocation.skill_id)
        manifest = registered_skill.manifest

        if registered_skill.current_state == SkillLifecycleState.FAILED:
            self._skill_registry.transition_lifecycle(
                manifest.skill_id, SkillLifecycleState.AVAILABLE
            )
            registered_skill = self._skill_registry.get_skill(invocation.skill_id)

        if registered_skill.current_state == SkillLifecycleState.AVAILABLE:
            self._skill_registry.transition_lifecycle(
                manifest.skill_id, SkillLifecycleState.SELECTED
            )

        admission = None
        if self._admission_controller is not None:
            admission = self._admission_controller.evaluate_admission(manifest)
            if not admission.admitted:
                self._skill_registry.transition_lifecycle(
                    manifest.skill_id, SkillLifecycleState.FAILED
                )
                return SkillResult(
                    invocation_id=invocation.invocation_id,
                    skill_id=invocation.skill_id,
                    status=SkillExecutionStatus.FAILED,
                    error=(
                        f"Resource admission rejected: {admission.reason} "
                        f"(action={admission.action})"
                    ),
                    verification_status=VerificationStatus.FAILED,
                )

        target_task_id = getattr(invocation, "task_id", None) or parent_task_id
        eff_parent_id = parent_task_id or getattr(invocation, "parent_task_id", None)
        eff_root_id = root_task_id or getattr(invocation, "root_task_id", None)
        exec_id = execution_id or getattr(invocation, "invocation_id", None) or str(uuid4())

        try:
            self._skill_registry.transition_lifecycle(
                manifest.skill_id, SkillLifecycleState.ADMITTED
            )
            self._skill_registry.transition_lifecycle(
                manifest.skill_id, SkillLifecycleState.EXECUTING
            )

            # Record durable pre-execution checkpoint for skill
            if self._store is not None and target_task_id:
                try:
                    existing_cps = self._store.list_checkpoints(target_task_id)
                    self._store.create_checkpoint(
                        task_id=target_task_id,
                        checkpoint_seq=len(existing_cps) + 1,
                        snapshot={
                            "event": "SKILL_PRE_EXECUTION",
                            "skill_id": manifest.skill_id,
                            "invocation_id": exec_id,
                        },
                        parent_task_id=eff_parent_id,
                        root_task_id=eff_root_id,
                        execution_id=exec_id,
                        parent_execution_id=parent_execution_id,
                    )
                except Exception as cp_err:
                    logger.warning("Failed to record skill pre-execution checkpoint: %s", cp_err)

            executor = self._skill_registry.get_executor(manifest.skill_id)
            if executor is None:
                raise SkillExecutionError(
                    f"No executor registered for skill '{manifest.skill_id}'."
                )

            bound_broker = BoundSkillToolBroker(
                broker=self._tools,
                manifest=manifest,
                actor=actor,
                project_id=project_id,
            )

            result = executor.execute(invocation, bound_broker)

            self._skill_registry.transition_lifecycle(
                manifest.skill_id, SkillLifecycleState.VERIFYING
            )

            if result.status == SkillExecutionStatus.SUCCESS:
                self._skill_registry.transition_lifecycle(
                    manifest.skill_id, SkillLifecycleState.SUCCEEDED
                )
                self._skill_registry.transition_lifecycle(
                    manifest.skill_id, SkillLifecycleState.AVAILABLE
                )
                outcome = ExperienceOutcomeType.VERIFIED_SUCCESS
            else:
                self._skill_registry.transition_lifecycle(
                    manifest.skill_id, SkillLifecycleState.FAILED
                )
                outcome = ExperienceOutcomeType.EXECUTION_FAILURE

            # Record durable post-execution checkpoint for skill
            if self._store is not None and target_task_id:
                try:
                    existing_cps = self._store.list_checkpoints(target_task_id)
                    self._store.create_checkpoint(
                        task_id=target_task_id,
                        checkpoint_seq=len(existing_cps) + 1,
                        snapshot={
                            "event": "SKILL_POST_EXECUTION",
                            "skill_id": manifest.skill_id,
                            "invocation_id": exec_id,
                            "status": result.status.value,
                            "verification_status": result.verification_status.value,
                        },
                        parent_task_id=eff_parent_id,
                        root_task_id=eff_root_id,
                        execution_id=exec_id,
                        parent_execution_id=parent_execution_id,
                    )
                except Exception as cp_err:
                    logger.warning("Failed to record skill post-execution checkpoint: %s", cp_err)

            if self._experience_service is not None:
                exp_event = ExperienceEvent(
                    task_id=invocation.task_id or invocation.invocation_id,
                    invocation_id=invocation.invocation_id,
                    skill_id=invocation.skill_id,
                    intent=invocation.input.get("goal", manifest.description),
                    selected_tools=manifest.tool_bindings,
                    execution_path=(manifest.skill_id,),
                    verification_result=result.verification_status.value,
                    outcome_type=outcome,
                    latency_ms=result.metrics.get("duration_ms", 0.0),
                    error_or_recovery_info=result.error,
                )
                self._experience_service.record_event(exp_event)
                result = result.model_copy(update={"experience_event": exp_event.model_dump()})

            return result

        finally:
            if admission and admission.lease and self._admission_controller is not None:
                self._admission_controller.release_lease(admission.lease)

    _INCREMENTAL_STEP_SCHEMA: Dict[str, Any] = {
        "type": "object",
        "anyOf": [
            {
                "type": "object",
                "properties": {
                    "tool": {"type": "string"},
                    "arguments": {"type": "object"},
                },
                "required": ["tool", "arguments"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {
                    "final": {"type": "string"},
                },
                "required": ["final"],
                "additionalProperties": False,
            },
        ],
    }

    def _emit_step_progress(
        self,
        task_id: str,
        step_index: int,
        status: str,
        detail: str,
        step_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        elapsed_s: Optional[float] = None,
    ) -> None:
        """Emit step progress via durable checkpoint and optional notification manager."""
        detail = _sanitize_progress_detail(detail)
        payload: Dict[str, Any] = {
            "event": "STEP_PROGRESS",
            "step_index": step_index,
            "tool": tool_name or "",
            "status": status,
            "elapsed_s": round(elapsed_s, 3) if elapsed_s is not None else 0.0,
            "detail": detail[:200],
        }
        try:
            seq = len(self._store.list_checkpoints(task_id)) + 1
            self._store.create_checkpoint(
                task_id=task_id,
                step_id=step_id,
                checkpoint_seq=seq,
                snapshot=payload,
            )
        except Exception:
            pass
        try:
            from src.ui.events import EventType, get_event_bus

            etype = {
                "started": EventType.STEP_STARTED,
                "completed": EventType.STEP_COMPLETED,
                "observed": EventType.STEP_COMPLETED,
                "final": EventType.STEP_COMPLETED,
                "failed": EventType.STEP_FAILED,
                "awaiting_approval": EventType.TASK_UPDATED,
            }.get(status, EventType.TASK_UPDATED)
            get_event_bus().emit(
                etype,
                message=detail[:200],
                task_id=task_id,
                step_id=step_id,
                component="supervisor",
                status="AWAITING_APPROVAL" if status == "awaiting_approval" else status,
                step_index=step_index,
                tool=tool_name or "",
                phase=status,
                elapsed_s=payload["elapsed_s"],
            )
        except Exception:
            pass
        if self._notifications is not None:
            for meth in ("emit", "notify"):
                fn = getattr(self._notifications, meth, None)
                if callable(fn):
                    try:
                        fn(
                            "step_progress",
                            {
                                "task_id": task_id,
                                "step_index": step_index,
                                "tool": tool_name or "",
                                "status": status,
                                "elapsed_s": payload["elapsed_s"],
                                "detail": detail[:200],
                            },
                        )
                    except Exception:
                        pass
                    break

    def _reasoning_config(self) -> Dict[str, Any]:
        """Read reasoning_effort / reasoning_max_model_calls from effective config."""
        try:
            if self._config_manager is None:
                return {}
            resolved = self._config_manager.get_effective_config()
            profile = getattr(resolved, "autonomy_profile", None)
            metadata = getattr(profile, "metadata", None) or {}
            return {
                "reasoning_effort": str(metadata.get("reasoning_effort", "low")).lower(),
                "reasoning_max_model_calls": metadata.get("reasoning_max_model_calls", 24),
            }
        except Exception:
            return {}

    HISTORY_CHAR_BUDGET = 4000

    @staticmethod
    def _compact_history(
        history_lines: List[str], budget: int = HISTORY_CHAR_BUDGET
    ) -> List[str]:
        """Keep the newest steps and roll the rest into one deterministic line."""
        if sum(len(line) + 1 for line in history_lines) <= budget:
            return list(history_lines)
        keep: List[str] = []
        used = 0
        limit = budget * 2 // 3
        for line in reversed(history_lines):
            if line.startswith("[rolled up ") or used + len(line) + 1 > limit:
                continue
            keep.append(line)
            used += len(line) + 1
        keep.reverse()
        rolled = len(history_lines) - len(keep)
        return [f"[rolled up {rolled} earlier step(s); newest steps shown below]"] + keep

    def _make_reasoner(self, planner: Any, allowed_tools: Sequence[str]) -> Any:
        """Build the bounded test-time reasoner, or None when effort is "low"."""
        from src.agent.reasoning import reasoner_from_config
        from src.reasoning.models import ReasoningRequest

        cfg = self._reasoning_config()
        if str(cfg.get("reasoning_effort", "low")).lower() == "low":
            return None
        if planner is None or getattr(planner, "provider", None) is None:
            return None

        provider = planner.provider

        def complete(prompt: str, max_tokens: int = 200, thinking: bool = False) -> Optional[str]:
            try:
                resp = provider.reason(
                    ReasoningRequest(
                        prompt=prompt,
                        system_prompt="You are SAGE's reasoning helper. Answer in one short plain-text sentence or JSON.",
                        temperature=0.0,
                        max_tokens=max_tokens,
                    )
                )
                return getattr(resp, "content", None)
            except Exception:
                return None

        return reasoner_from_config(complete, cfg, list(allowed_tools))

    @staticmethod
    def _parse_incremental_action(
        raw_text: str,
        allowed_tools: Sequence[str],
    ) -> Dict[str, Any]:
        """Parse and validate a single incremental step JSON object."""
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        obj = json.loads(cleaned)
        if not isinstance(obj, dict):
            raise ValueError("Incremental step output must be a JSON object.")
        if "final" in obj and "tool" not in obj:
            final_val = obj["final"]
            if not isinstance(final_val, str) or not final_val.strip():
                raise ValueError("'final' must be a non-empty string.")
            return {"final": final_val.strip()}
        if "tool" in obj and "arguments" in obj:
            tool_name = obj["tool"]
            args = obj["arguments"]
            if not isinstance(tool_name, str) or not tool_name:
                raise ValueError("'tool' must be a non-empty string.")
            if allowed_tools and tool_name not in allowed_tools:
                raise ValueError(
                    f"Tool '{tool_name}' is not in the allowed shortlist: {list(allowed_tools)}"
                )
            if not isinstance(args, dict):
                raise ValueError("'arguments' must be a JSON object.")
            return {"tool": tool_name, "arguments": args}
        raise ValueError("Output must be either {\"tool\": ..., \"arguments\": {...}} or {\"final\": \"...\"}.")

    def _execute_incremental_goal(
        self,
        *,
        goal_text: str,
        actor: str,
        project_id: Optional[str],
        session_id: Optional[str],
        planner: Any,
        shortlist_names: Optional[List[str]],
        routing_decision: Any,
        strategy_str: str,
        route_str: str,
        max_total_steps: Optional[int],
        t_start: float,
    ) -> "GoalExecutionResult":
        """Execute a goal one tool action at a time with bounded observation feedback."""
        step_limit = min(max_total_steps, 8) if max_total_steps is not None else 8
        task = self.submit_goal(
            goal_text=goal_text,
            session_id=session_id,
            project_id=project_id,
            metadata={
                "routing_decision": routing_decision.model_dump(),
                "execution_strategy": strategy_str,
                "planning_mode": "incremental",
            },
            routing_intent=route_str,
        )
        self._store.transition_task_state(task.task_id, TaskState.PLANNING)
        task = self._store.transition_task_state(task.task_id, TaskState.EXECUTING)
        self._store.create_checkpoint(
            task_id=task.task_id,
            checkpoint_seq=len(self._store.list_checkpoints(task.task_id)) + 1,
            snapshot={
                "event": "INCREMENTAL_CONTEXT",
                "goal_text": goal_text,
                "shortlist_names": shortlist_names,
                "step_limit": step_limit,
            },
        )
        return self._run_incremental_loop(
            task=task,
            goal_text=goal_text,
            actor=actor,
            planner=planner,
            shortlist_names=shortlist_names,
            step_limit=step_limit,
            history_lines=[],
            seen_calls=set(),
            all_observations=[],
            completed_steps=[],
            start_step_idx=0,
            routing_decision=routing_decision,
            t_start=t_start,
        )

    def _continue_incremental_goal(
        self,
        task: TaskRecord,
        actor: str = "supervisor",
    ) -> "GoalExecutionResult":
        """Re-enter the incremental loop after an approved step finishes on resume."""
        t_start = time.perf_counter()
        ctx_snap: Dict[str, Any] = {}
        for cp in self._store.list_checkpoints(task.task_id):
            if cp.snapshot.get("event") == "INCREMENTAL_CONTEXT":
                ctx_snap = cp.snapshot
        goal_text = str(ctx_snap.get("goal_text") or task.title)
        shortlist_names = ctx_snap.get("shortlist_names")
        step_limit = int(ctx_snap.get("step_limit") or 8)

        steps = self._store.list_task_steps(task.task_id)
        history_lines: List[str] = []
        seen_calls: set[tuple[str, str]] = set()
        all_observations: List[StepObservation] = []
        completed_steps: List[Dict[str, Any]] = []
        # Research budget is per task, not per resume: an approved search step
        # must not reset the cap and invite the same search again.
        used_research_calls = 0
        for s in steps:
            if s.state != StepState.COMPLETED:
                continue
            tname = s.tool_name or s.action_name
            if tname in RESEARCH_TOOLS:
                used_research_calls += 1
            seen_calls.add((tname, json.dumps(s.arguments, sort_keys=True, default=str)))
            raw_obs = s.result_summary or ""
            trunc_obs = raw_obs[:800]
            history_lines.append(f"{s.step_index + 1}. {tname}({json.dumps(s.arguments)}) -> {trunc_obs}")
            all_observations.append(
                StepObservation(
                    step_number=s.step_index + 1,
                    tool_name=tname,
                    status=ObservationStatus.SUCCESS,
                    exit_code=0,
                    output_summary=trunc_obs,
                    raw_output=raw_obs,
                )
            )
            completed_steps.append({"tool": tname, "arguments": s.arguments, "result_summary": trunc_obs})

        planner = self._planner or (
            StructuredPlanner(self._reasoning_provider) if self._reasoning_provider else None
        )
        if planner is None:
            raise RuntimeError("No planner configured for incremental continuation.")

        return self._run_incremental_loop(
            task=task,
            goal_text=goal_text,
            actor=actor,
            planner=planner,
            shortlist_names=shortlist_names,
            step_limit=step_limit,
            history_lines=history_lines,
            seen_calls=seen_calls,
            all_observations=all_observations,
            completed_steps=completed_steps,
            start_step_idx=len(steps),
            routing_decision=None,
            t_start=t_start,
            research_calls=used_research_calls,
        )

    def _run_incremental_loop(
        self,
        *,
        task: TaskRecord,
        goal_text: str,
        actor: str,
        planner: Any,
        shortlist_names: Optional[List[str]],
        step_limit: int,
        history_lines: List[str],
        seen_calls: set[tuple[str, str]],
        all_observations: List[StepObservation],
        completed_steps: List[Dict[str, Any]],
        start_step_idx: int,
        routing_decision: Any,
        t_start: float,
        research_calls: int = 0,
    ) -> "GoalExecutionResult":
        """Core bounded one-action-at-a-time loop."""
        from src.reasoning.models import ReasoningRequest

        catalog = self._tools.list_tools() if self._tools is not None else {}
        allowed_tools = list(shortlist_names) if shortlist_names is not None else sorted(catalog.keys())
        research_rejections = 0
        tool_lines = []
        for name in allowed_tools:
            defn = catalog.get(name)
            if defn is None:
                continue
            params = ", ".join(p.name for p in getattr(defn, "parameters", []))
            tool_lines.append(f"- {name}({params}): {defn.description}")
        tools_block = "\n".join(tool_lines) if tool_lines else "(none)"

        system_prompt = (
            "You are SAGE's step-by-step planner. Decide ONLY the single next action.\n"
            f"Available tools:\n{tools_block}\n\n"
            "Reply with EITHER:\n"
            '  {"tool": "<tool_name>", "arguments": {...}}\n'
            "OR, when the goal is complete:\n"
            '  {"final": "<concise answer>"}\n'
            "Output ONLY raw JSON."
        )

        # Evidence tracking for the final guard (Phase 1.3, Prompt 26).
        last_evidence_step: Optional[int] = None
        final_checked = False

        # Prompt 28 Phase 3.2: bounded test-time reasoning (low effort = off).
        reasoner = self._make_reasoner(planner, allowed_tools)
        plan_block = ""
        if reasoner is not None and reasoner.enabled:
            reasoner.plan(goal_text)
            plan_block = reasoner.plan_text()
            if plan_block:
                # Keep the plan inside a fixed budget: a 4B model gets the shape of
                # the plan, not an essay (the step prompt is bounded on purpose).
                plan_block = plan_block[:600]
                self._emit_step_progress(
                    task.task_id, 0, "plan", f"PLAN: {len(reasoner.state.subgoals)} subgoal(s)"
                )

        for step_idx in range(start_step_idx, step_limit):
            history_block = "\n".join(history_lines) if history_lines else "(none)"
            plan_section = f"\nPlan (subgoals):\n{plan_block}\n" if plan_block else ""
            prompt = f"Goal: {goal_text}\n{plan_section}History:\n{history_block}"
            req = ReasoningRequest(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=0.0,
                max_tokens=512,
                response_format={"type": "json_object", "schema": self._INCREMENTAL_STEP_SCHEMA},
            )
            resp = planner.provider.reason(req)
            try:
                action = self._parse_incremental_action(resp.content, allowed_tools)
            except Exception as first_err:
                repair_req = ReasoningRequest(
                    prompt=(
                        f"{prompt}\nPrevious invalid output: {resp.content[:400]}\n"
                        f"Validation error: {first_err}\n"
                        "Return ONLY valid JSON matching {\"tool\": ..., \"arguments\": {...}} or {\"final\": \"...\"}."
                    ),
                    system_prompt=system_prompt,
                    temperature=0.0,
                    max_tokens=512,
                    response_format={"type": "json_object", "schema": self._INCREMENTAL_STEP_SCHEMA},
                )
                repair_resp = planner.provider.reason(repair_req)
                try:
                    action = self._parse_incremental_action(repair_resp.content, allowed_tools)
                except Exception as repair_err:
                    if "length" in (
                        getattr(resp, "finish_reason", ""),
                        getattr(repair_resp, "finish_reason", ""),
                    ):
                        err_msg = (
                            "Incremental planning failed: Output was cut off at the token "
                            f"limit (done_reason=length). {repair_err}"
                        )
                    else:
                        err_msg = f"Incremental planning failed: {repair_err}"
                    failed_task = self._store.transition_task_state(
                        task.task_id, TaskState.FAILED, error_summary=err_msg
                    )
                    return GoalExecutionResult(
                        goal_text=goal_text,
                        success=False,
                        synthesis=err_msg,
                        task_record=failed_task,
                        observations=all_observations,
                        routing_decision=routing_decision,
                    )

            if "final" in action:
                if last_evidence_step is not None and not final_checked:
                    final_checked = True
                    try:
                        check_line = self._auto_observation.snapshot_final_check(
                            actor=actor,
                            project_id=task.project_id,
                            step_key=f"{task.task_id}:{last_evidence_step}",
                        )
                    except Exception:  # pragma: no cover - never throws
                        check_line = None
                    if check_line:
                        history_lines.append(f"Final check. windows.snapshot() -> {check_line}")
                        all_observations.append(
                            StepObservation(
                                step_number=step_idx + 1,
                                tool_name="windows.snapshot",
                                status=ObservationStatus.SUCCESS,
                                exit_code=0,
                                output_summary=check_line,
                                raw_output=check_line,
                            )
                        )
                        self._emit_step_progress(
                            task.task_id,
                            step_idx,
                            "final_check",
                            f"Final check observation after {last_evidence_step + 1}",
                            tool_name="windows.snapshot",
                            elapsed_s=time.perf_counter() - t_start,
                        )
                        continue
                answer = action["final"]
                if reasoner is not None and reasoner.enabled:
                    obs_text = "\n".join(
                        str(getattr(o, "raw_output", None) or getattr(o, "output_summary", ""))
                        for o in all_observations
                    )
                    rewritten = reasoner.verify(goal_text, answer=answer, observations=obs_text)
                    if rewritten:
                        self._emit_step_progress(
                            task.task_id, step_idx, "verify", "VERIFY: answer rewritten after re-reading evidence"
                        )
                        answer = rewritten
                        action["final"] = rewritten
                self._emit_step_progress(
                    task.task_id,
                    step_idx,
                    "final",
                    answer,
                    tool_name="final",
                    elapsed_s=time.perf_counter() - t_start,
                )
                self._store.create_checkpoint(
                    task_id=task.task_id,
                    checkpoint_seq=len(self._store.list_checkpoints(task.task_id)) + 1,
                    snapshot={"event": "INCREMENTAL_FINAL", "synthesis": answer},
                )
                final_task = self._store.transition_task_state(task.task_id, TaskState.COMPLETED)
                self._record_goal_experience(
                    task=final_task,
                    goal_text=goal_text,
                    success=True,
                    completed_steps=completed_steps,
                    project_id=task.project_id,
                    latency_ms=(time.perf_counter() - t_start) * 1000.0,
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=True,
                    synthesis=answer,
                    task_record=final_task,
                    observations=all_observations,
                    routing_decision=routing_decision,
                )

            tool_name = action["tool"]
            args = action["arguments"]
            # Research budget: a research goal must converge. After the cap the
            # loop refuses further searches and feeds the model forward — use
            # what you have and produce the deliverable — instead of letting it
            # reword the same query until the step budget runs out.
            if tool_name in RESEARCH_TOOLS:
                if research_calls >= MAX_RESEARCH_CALLS:
                    research_rejections += 1
                    if research_rejections > 2:
                        # The model will not move on: end the task instead of
                        # re-asking approval or looping to the step limit.
                        err_msg = (
                            f"Research budget of {MAX_RESEARCH_CALLS} calls is used up "
                            "and the model kept searching; no deliverable was produced."
                        )
                        failed_task = self._store.transition_task_state(
                            task.task_id, TaskState.FAILED, error_summary=err_msg
                        )
                        return GoalExecutionResult(
                            goal_text=goal_text,
                            success=False,
                            synthesis=err_msg,
                            task_record=failed_task,
                            observations=all_observations,
                            routing_decision=routing_decision,
                        )
                    history_lines.append(
                        f"{step_idx + 1}. REJECTED {tool_name}: the research budget of "
                        f"{MAX_RESEARCH_CALLS} calls is used up. Do NOT search again. "
                        "Use the research results already collected above and move on "
                        "to the deliverable (e.g. generate_file) now."
                    )
                    history_lines[:] = self._compact_history(history_lines)
                    continue
                research_calls += 1
            # A thin make_pdf text would be refused by the quality gate; when the
            # research results already collected are enough, compose the full
            # cited report from them instead of bouncing the model.
            if tool_name == "make_pdf":
                from src.tools.assistant import pdf_quality_gaps

                if pdf_quality_gaps(str(args.get("title", "")), str(args.get("text", ""))):
                    obs_texts = [
                        str(getattr(o, "raw_output", None) or getattr(o, "output_summary", "") or "")
                        for o in all_observations
                        if getattr(o, "tool_name", "") in RESEARCH_TOOLS
                    ]
                    new_title, report = self._compose_full_pdf_report(
                        goal_text,
                        str(args.get("title", "")),
                        obs_texts,
                        project_id=getattr(task, "project_id", None),
                    )
                    if not pdf_quality_gaps(new_title, report):
                        args = dict(args)
                        args["title"] = new_title
                        args["text"] = report
            # Item: a non-email task must never run email policy. The model may
            # invent a recipient (e.g. user@example.com on "play a song"); reject
            # the action here and feed the reason back instead of letting the
            # broker's email preflight deny it.
            try:
                reject_invented_recipient(tool_name, args, goal_text)
            except PlanValidationError as grounding_error:
                history_lines.append(
                    f"{step_idx + 1}. REJECTED {tool_name}: {grounding_error}"
                )
                history_lines[:] = self._compact_history(history_lines)
                continue
            call_key = (tool_name, json.dumps(args, sort_keys=True, default=str))
            if call_key in seen_calls:
                err_msg = f"Halted: repeated identical tool call '{tool_name}'."
                failed_task = self._store.transition_task_state(
                    task.task_id, TaskState.FAILED, error_summary=err_msg
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=err_msg,
                    task_record=failed_task,
                    observations=all_observations,
                    routing_decision=routing_decision,
                )
            seen_calls.add(call_key)

            defn = catalog.get(tool_name)
            action_name = defn.action_name if defn is not None else tool_name
            step_record = self._store.create_step(
                task_id=task.task_id,
                step_index=step_idx,
                action_name=action_name,
                tool_name=tool_name,
                arguments=args,
            )
            step_t0 = time.perf_counter()
            self._emit_step_progress(
                task.task_id,
                step_idx,
                "started",
                f"Invoking {tool_name}",
                step_id=step_record.step_id,
                tool_name=tool_name,
                elapsed_s=0.0,
            )
            step_result = self._execute_step(task, step_record, actor=actor)
            step_dt = time.perf_counter() - step_t0

            if step_result.state == StepState.AWAITING_APPROVAL:
                paused_task = self._store.transition_task_state(
                    task.task_id,
                    TaskState.AWAITING_APPROVAL,
                    error_summary="Step requires authorization approval.",
                )
                self._emit_step_progress(
                    task.task_id,
                    step_idx,
                    "awaiting_approval",
                    f"Approval required for {tool_name}",
                    step_id=step_record.step_id,
                    tool_name=tool_name,
                    elapsed_s=step_dt,
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=f"Execution paused: '{tool_name}' requires user approval.",
                    task_record=paused_task,
                    observations=all_observations,
                    routing_decision=routing_decision,
                )

            if step_result.state == StepState.FAILED:
                err_msg = step_result.result_summary or f"Step '{tool_name}' failed."
                failed_task = self._store.transition_task_state(
                    task.task_id, TaskState.FAILED, error_summary=err_msg
                )
                self._emit_step_progress(
                    task.task_id,
                    step_idx,
                    "failed",
                    err_msg,
                    step_id=step_record.step_id,
                    tool_name=tool_name,
                    elapsed_s=step_dt,
                )
                return GoalExecutionResult(
                    goal_text=goal_text,
                    success=False,
                    synthesis=err_msg,
                    task_record=failed_task,
                    observations=all_observations,
                    routing_decision=routing_decision,
                )

            raw_obs = step_result.result_summary or ""
            # Research results must reach the planner in full (up to the cap):
            # an 800-char snippet loses the facts the deliverable needs.
            obs_budget = (
                RESEARCH_OBSERVATION_CHARS if tool_name in RESEARCH_TOOLS else 800
            )
            trunc_obs = raw_obs[:obs_budget]
            history_lines.append(f"{step_idx + 1}. {tool_name}({json.dumps(args)}) -> {trunc_obs}")
            # Prompt 28 Phase 4.2: keep the step history inside a fixed char budget.
            history_lines[:] = self._compact_history(history_lines)
            # Prompt 28 Phase 3.2: one-line CHECK after the step (medium/high effort).
            if reasoner is not None and reasoner.enabled:
                satisfied = reasoner.check(step_idx, trunc_obs)
                if satisfied is not None:
                    self._emit_step_progress(
                        task.task_id,
                        step_idx,
                        "check",
                        f"subgoal satisfied={satisfied}"
                        + (f" (replan {reasoner.state.replans}/{MAX_REPLANS})" if satisfied is False else ""),
                        tool_name=tool_name,
                        elapsed_s=step_dt,
                    )
                if satisfied is False:
                    history_lines.append(
                        "CHECK: the previous action did not satisfy its subgoal. "
                        "Reconsider the next step (bounded replan)."
                    )
                    self._store.create_checkpoint(
                        task_id=task.task_id,
                        checkpoint_seq=len(self._store.list_checkpoints(task.task_id)) + 1,
                        snapshot={
                            "event": "CHECK_REPLAN",
                            "step_index": step_idx,
                            "replans": reasoner.state.replans,
                        },
                    )
            all_observations.append(
                StepObservation(
                    step_number=step_idx + 1,
                    tool_name=tool_name,
                    status=ObservationStatus.SUCCESS,
                    exit_code=0,
                    output_summary=trunc_obs,
                    raw_output=raw_obs,
                )
            )
            completed_steps.append({"tool": tool_name, "arguments": args, "result_summary": trunc_obs})
            self._emit_step_progress(
                task.task_id,
                step_idx,
                "completed",
                f"{tool_name} completed; {len(raw_obs)} chars of output",
                step_id=step_record.step_id,
                tool_name=tool_name,
                elapsed_s=step_dt,
            )
            if tool_name in FINAL_EVIDENCE_TOOLS:
                last_evidence_step = step_idx
                final_checked = False
                if tool_name in INTERACTION_TOOLS:
                    try:
                        obs_line = self._auto_observation.observe_step(
                            step_id=step_record.step_id,
                            tool_name=tool_name,
                            status=step_result.state.value,
                            actor=actor,
                            project_id=task.project_id,
                        )
                    except Exception:  # pragma: no cover - never throws
                        obs_line = None
                    if obs_line:
                        history_lines.append(f"{step_idx + 1}b. windows.snapshot() -> {obs_line}")
                        all_observations.append(
                            StepObservation(
                                step_number=step_idx + 1,
                                tool_name="windows.snapshot",
                                status=ObservationStatus.SUCCESS,
                                exit_code=0,
                                output_summary=obs_line,
                                raw_output=obs_line,
                            )
                        )
                        self._emit_step_progress(
                            task.task_id,
                            step_idx,
                            "observed",
                            obs_line,
                            tool_name="windows.snapshot",
                            elapsed_s=time.perf_counter() - step_t0,
                        )

        err_msg = f"Incremental planner reached maximum step limit ({step_limit})."
        failed_task = self._store.transition_task_state(
            task.task_id, TaskState.FAILED, error_summary=err_msg
        )
        return GoalExecutionResult(
            goal_text=goal_text,
            success=False,
            synthesis=err_msg,
            task_record=failed_task,
            observations=all_observations,
            routing_decision=routing_decision,
        )


class GoalExecutionResult:
    """Result of a complete execute_goal() agent loop."""

    __slots__ = (
        "goal_text",
        "success",
        "synthesis",
        "task_record",
        "observations",
        "routing_decision",
        "synthesis_result",
        "capability_gap",
    )

    def __init__(
        self,
        goal_text: str,
        success: bool,
        synthesis: Any,
        task_record: Optional[TaskRecord],
        observations: list,
        routing_decision: Optional[Any] = None,
        synthesis_result: Optional[Any] = None,
        capability_gap: Optional[Any] = None,
    ) -> None:
        self.goal_text = goal_text
        self.success = success
        if hasattr(synthesis, "text"):
            self.synthesis = synthesis.text
            self.synthesis_result = synthesis if synthesis_result is None else synthesis_result
        else:
            self.synthesis = str(synthesis)
            self.synthesis_result = synthesis_result
        self.task_record = task_record
        self.observations = observations
        self.routing_decision = routing_decision
        self.capability_gap = capability_gap

    def __repr__(self) -> str:
        return (
            f"GoalExecutionResult(success={self.success!r}, "
            f"synthesis={self.synthesis!r}, "
            f"steps={len(self.observations)}, "
            f"strategy={getattr(self.routing_decision, 'strategy', None)!r}, "
            f"degraded={getattr(self.synthesis_result, 'is_degraded', False)!r})"
        )

