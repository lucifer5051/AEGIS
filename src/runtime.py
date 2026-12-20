"""SAGE Central Application Composition Root & Lifecycle Manager.

Canonical Reference:
    PROMPT 073: SAGE Application Runtime Integration & Communication Security Hardening

Invariants:
- Single authoritative application composition root.
- Deterministic 12-step initialization sequence.
- All dependent subsystems receive shared, single-instance services.
- Clean lifecycle management: graceful shutdown, no leaked background threads or orphaned processes.
- 100% offline-capable, local-first operation.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from src.communication.adapters.telegram import TelegramChannelAdapter
from src.communication.adapters.whatsapp import WhatsAppChannelAdapter
from src.communication.domain import ChannelPermissionLevel, ChannelPlatform, IdentityMapping
from src.communication.friday import FridayConversationHandler
from src.communication.gateway import CommunicationGateway
from src.communication.outbound import OutboundPolicyEngine
from src.communication.security import SecurityPolicyEnforcer
from src.config.manager import SageConfigurationManager
from src.config.models import TelegramConfig, WhatsAppConfig
from src.config.policy_models import ConfigurationLayer, NetworkMode
from src.desktop.action_adapter import DesktopActionAdapter
from src.desktop.broker_integration import (
    register_desktop_action_tools,
    register_desktop_tools,
)
from src.desktop.client import DesktopObserverClient
from src.desktop.config import WindowsMCPConfig
from src.desktop.control_service import attach_control_worker
from src.desktop.deterministic_tools import (
    DeterministicDesktopTools,
    register_deterministic_desktop_tools,
)
from src.desktop.mcp_client import WindowsMCPClient
from src.desktop.policy import WindowsDesktopToolPolicy
from src.forge.forge import ForgeOrchestrator
from src.forge.store import ForgedSkillStore, register_all_installed
from src.mcp.client import GenericMCPClient
from src.mcp.registry import MCPRegistry
from src.mcp.toolbridge import register_mcp_server_tools
from src.manager.state_store import StateStore
from src.manager.supervisor import Supervisor
from src.memory.engine import UnifiedMemoryEngine
from src.models.adapters.llamacpp import LlamaCppProviderAdapter
from src.models.credentials import ModelCredentialStore
from src.models.domain import ModelCapabilities, ModelDescriptor, ProviderType
from src.models.gateway import ModelGateway
from src.models.provider_adapter import GatewayReasoningProvider
from src.models.registry import ModelRegistry
from src.models.router import ModelRouter
from src.reasoning.provider import LocalReasoningProvider
from src.scheduler.job_queue import JobQueue
from src.scheduler.scheduler import WorkflowScheduler
from src.scheduler.store import SchedulerStore
from src.scheduler.worker_manager import WorkerManager
from src.skills.desktop_automation import register_desktop_automation_skill
from src.skills.first_party import register_first_party_skills
from src.skills.registry import SkillRegistry
from src.storage.database import initialize_runtime_database
from src.tasks import TaskService
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.tools.document_reader import register_document_reader_tools
from src.trust import build_trust_authority
from src.trust.approval import ApprovalStore
from src.trust.authority import TrustAuthority
from src.trust.policy import AutonomyTier as TrustCoreAutonomyTier

logger = logging.getLogger(__name__)


def _default_runtime_db_path() -> Path:
    return Path.home() / ".aegis" / "runtime" / "sage.db"


def _default_migrations_dir() -> Path:
    return Path(__file__).parent.parent / "migrations"


class SageApplication:
    """Central SAGE application runtime composing all foundational subsystems."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        conn: Optional[sqlite3.Connection] = None,
        migrations_dir: Optional[Path] = None,
        config_manager: Optional[SageConfigurationManager] = None,
        model_gateway: Optional[ModelGateway] = None,
        start_workers: bool = False,
        num_workers: int = 1,
        admin_users: Optional[Set[str]] = None,
        windows_mcp_config: Optional[WindowsMCPConfig] = None,
        desktop_client: Optional[Any] = None,
        mcp_enabled: Optional[bool] = None,
        mcp_registry: Optional[MCPRegistry] = None,
        mcp_example_path: Optional[Path] = None,
        mcp_user_path: Optional[Path] = None,
        mcp_project_root: Optional[Path] = None,
        mcp_handshake_timeout: float = 10.0,
        forge_enabled: Optional[bool] = None,
        forge_data_dir: Optional[Path] = None,
    ) -> None:
        self._owns_connection = conn is None
        self._start_workers_on_boot = start_workers
        self._num_workers = num_workers
        self._running: bool = False

        # =====================================================================
        # 1. LOAD CONFIGURATION
        # =====================================================================
        # Pre-initialize connection if provided or temporary for config
        resolved_migrations = migrations_dir or _default_migrations_dir()
        if conn is not None:
            self._conn = conn
        else:
            resolved_db = db_path or _default_runtime_db_path()
            self._conn = initialize_runtime_database(resolved_db, migrations_dir=resolved_migrations)

        self._config_mgr = config_manager or SageConfigurationManager(conn=self._conn)
        self._effective_config = self._config_mgr.get_effective_config()
        sec_pol = self._effective_config.security_policy

        # =====================================================================
        # 2. INITIALIZE TRUSTCORE & SECURITY
        # =====================================================================
        autonomy_tier = getattr(self._effective_config.autonomy_profile, "tier", "STRICT_MANUAL")
        tier_str = str(autonomy_tier).upper()
        if "FULL" in tier_str or "3" in tier_str:
            trustcore_tier = TrustCoreAutonomyTier.FULL_BOUNDED
        elif "SUPERVISED" in tier_str or "2" in tier_str:
            trustcore_tier = TrustCoreAutonomyTier.SUPERVISED
        elif "SAFE" in tier_str or "1" in tier_str:
            trustcore_tier = TrustCoreAutonomyTier.SAFE_BOUNDED
        else:
            trustcore_tier = TrustCoreAutonomyTier.STRICT_MANUAL

        self._trust_authority = build_trust_authority(self._conn, autonomy_tier=trustcore_tier)

        # Prompt 28 Phase 3.1: an owner-set permission level wins over the config tier.
        try:
            from src.agent.permissions import apply_level_to_authority, level_file_path

            if level_file_path().exists():
                self._permission_level = apply_level_to_authority(self._trust_authority)
        except Exception:  # pragma: no cover - missing/corrupt level file keeps config tier
            pass
        self._approval_store = ApprovalStore(self._conn)

        # =====================================================================
        # 3. INITIALIZE SECRET-MANAGEMENT
        # =====================================================================
        self._credential_store = ModelCredentialStore(self._conn)

        # =====================================================================
        # 4. INITIALIZE UNIFIED MEMORY ENGINE
        # =====================================================================
        self._memory_engine = UnifiedMemoryEngine(self._conn)

        # =====================================================================
        # 5. INITIALIZE MODEL GATEWAY & REGISTRY
        # =====================================================================
        if model_gateway is not None:
            self._model_gateway = model_gateway
        else:
            registry = ModelRegistry()
            router = ModelRouter(registry=registry)
            self._model_gateway = ModelGateway(
                registry=registry,
                router=router,
                credential_store=self._credential_store,
                config_manager=self._config_mgr,
                trust_authority=self._trust_authority,
            )
            # Register local adapter if available
            try:
                local_raw = LocalReasoningProvider()
                local_adapter = LlamaCppProviderAdapter(local_raw)
                registry.register_provider(local_adapter)
            except Exception as exc:
                logger.info("Local reasoning model not initialized: %s", exc)

            # Prefer the real local Ollama model when Ollama is answering
            # (Prompt 28 Phase 5.1: Skill Forge needs a real model, not the offline stub).
            try:
                import json as _json
                import urllib.request as _urllib

                _opener = _urllib.build_opener(_urllib.ProxyHandler({}))
                with _opener.open("http://127.0.0.1:11434/api/tags", timeout=1.5) as _resp:
                    _json.loads(_resp.read().decode("utf-8", errors="replace"))
                from src.models.adapters.ollama import OllamaProviderAdapter

                _ollama = OllamaProviderAdapter(
                    default_model=os.environ.get("SAGE_MODEL", "").strip() or "qwen3.5:4b"
                )
                registry.register_provider(_ollama)
                for _alias in ("local", "fast", "balanced", "coding"):
                    registry.set_alias(_alias, _ollama.default_model)
                logger.info("Registered OllamaProviderAdapter (%s) from 127.0.0.1:11434", _ollama.default_model)
            except Exception as exc:
                logger.info("Ollama adapter not registered: %s", exc)

            # Ensure an authoritative local offline fallback exists if no weights are resident
            if not registry.list_models():
                from src.models.adapters.offline import LocalOfflineChatProvider
                offline_adapter = LocalOfflineChatProvider()
                registry.register_provider(offline_adapter)
                logger.info("Registered LocalOfflineChatProvider as default baseline model.")

            # Register standard aliases to healthy discovered models
            models = registry.list_models()
            if models:
                first_model_id = models[0].model_id
                for alias in ("fast", "balanced", "reasoning", "coding", "local"):
                    target = registry.resolve_alias(alias)
                    if not target or not registry.get_model(target):
                        registry.set_alias(alias, first_model_id)

        # =====================================================================
        # 6. INITIALIZE REASONING & SUPERVISOR
        # =====================================================================
        self._reasoning_provider = GatewayReasoningProvider(gateway=self._model_gateway)
        self._state_store = StateStore(self._conn)

        from src.tasks import TaskService

        def _publish_task_event(event_type: str, task: Dict[str, Any]) -> None:
            from src.ui.events import get_event_bus

            get_event_bus().emit(
                event_type,
                task_id=str(task.get("id") or ""),
                component="tasks",
                status=str(task.get("state") or ""),
                task=task,
            )

        self._task_service = TaskService(self._conn, event_publisher=_publish_task_event)

        self._tool_broker = ToolBroker(self._trust_authority)
        resolved_forge_dir = Path(forge_data_dir) if forge_data_dir is not None else (
            resolved_db.parent if conn is None else (Path.home() / ".aegis" / "runtime")
        )
        self._forge_store = ForgedSkillStore(resolved_forge_dir)
        register_builtin_tools(self._tool_broker, forge_store=self._forge_store)
        register_document_reader_tools(self._tool_broker)

        self._skill_registry = SkillRegistry()
        register_first_party_skills(self._skill_registry, self._tool_broker)

        # =====================================================================
        # 6B. WINDOWS DESKTOP AUTOMATION & AWARENESS (RESTRICTED MCP & OBSERVER)
        # =====================================================================
        self._desktop_client = desktop_client
        self._desktop_policy: Optional[WindowsDesktopToolPolicy] = None
        self._deterministic_desktop_tools: Optional[DeterministicDesktopTools] = None
        if self._desktop_client is None:
            if windows_mcp_config is None:
                windows_mcp_config = WindowsMCPConfig.load_default()
            if windows_mcp_config.enabled:
                from src.desktop.client import DEFAULT_WATCHER_EXE_PATH

                watcher = DEFAULT_WATCHER_EXE_PATH
                if Path(watcher).is_file():
                    # The observer gives the action adapter its launch/click tools.
                    self._desktop_client = DesktopObserverClient(executable_path=watcher)
                elif windows_mcp_config.executable_path and Path(
                    windows_mcp_config.executable_path
                ).is_file():
                    self._desktop_policy = WindowsDesktopToolPolicy(windows_mcp_config)
                    self._desktop_client = WindowsMCPClient(
                        windows_mcp_config, policy=self._desktop_policy
                    )
                else:
                    logger.warning(
                        "Desktop tools are enabled but neither the watcher nor the "
                        "windows-mcp executable exists; desktop tools stay off."
                    )

        if self._desktop_client is not None:
            config = getattr(self._desktop_client, "_config", None) or windows_mcp_config or WindowsMCPConfig(enabled=True)
            policy = self._desktop_policy or WindowsDesktopToolPolicy(config)
            self._desktop_policy = policy
            if isinstance(self._desktop_client, DesktopObserverClient):
                adapter = DesktopActionAdapter(client=self._desktop_client, policy=policy)
                register_desktop_action_tools(self._tool_broker, adapter, policy)
            self._deterministic_desktop_tools = DeterministicDesktopTools(
                client=self._desktop_client,
                policy=policy,
            )
            if not isinstance(self._desktop_client, DesktopObserverClient):
                register_desktop_tools(
                    self._tool_broker,
                    self._desktop_client,
                    policy,
                    new_document_callback=self._deterministic_desktop_tools.new_document,
                )
            register_deterministic_desktop_tools(
                self._tool_broker, self._deterministic_desktop_tools
            )
            register_desktop_automation_skill(self._skill_registry, self._tool_broker)

        # Typed desktop control (round 4): one long-lived worker, registered at
        # startup so the supervisor and the web UI always share the same one.
        try:
            self._desktop_control_worker = attach_control_worker(self._tool_broker)
        except Exception as exc:
            self._desktop_control_worker = None
            logger.warning("Desktop control worker could not attach: %s", exc)

        # =====================================================================
        # 6C. GENERIC MCP SERVERS (FAIL-CLOSED WHITELIST, DEFAULT HIGH RISK)
        # =====================================================================
        self._mcp_handshake_timeout = mcp_handshake_timeout
        self._mcp_clients: Dict[str, GenericMCPClient] = {}
        self._mcp_server_states: Dict[str, Dict[str, Any]] = {}
        try:
            self._mcp_registry = mcp_registry or MCPRegistry.load(
                example_path=mcp_example_path,
                user_path=mcp_user_path,
                project_root=mcp_project_root,
            )
        except Exception as exc:
            logger.warning("MCP registry load failed: %s", exc)
            self._audit_mcp_failure("registry", type(exc).__name__)
            self._mcp_registry = MCPRegistry()

        cfg_meta = getattr(self._effective_config, "metadata", {}) or {}
        cfg_mcp = cfg_meta.get("mcp") if isinstance(cfg_meta, dict) else None
        if mcp_enabled is not None:
            self._mcp_enabled = bool(mcp_enabled)
        elif isinstance(cfg_mcp, dict) and "enabled" in cfg_mcp:
            self._mcp_enabled = bool(cfg_mcp["enabled"])
        else:
            self._mcp_enabled = bool(self._mcp_registry.list_servers(enabled_only=True))

        for srv_cfg in self._mcp_registry.list_servers():
            self._mcp_server_states[srv_cfg.name] = {
                "name": srv_cfg.name,
                "state": "STOPPED" if srv_cfg.enabled else "DISABLED",
                "enabled": srv_cfg.enabled,
                "read_only": "--read-only" in srv_cfg.args,
                "tool_count": 0,
                "tools": [],
                "reason": None,
            }

        self._supervisor = Supervisor(
            state_store=self._state_store,
            trust_authority=self._trust_authority,
            tool_broker=self._tool_broker,
            skill_registry=self._skill_registry,
            reasoning_provider=self._reasoning_provider,
            model_gateway=self._model_gateway,
            unified_memory=self._memory_engine,
            desktop_control_worker=self._desktop_control_worker,
        )
        cfg_forge = cfg_meta.get("forge") if isinstance(cfg_meta, dict) else None
        if forge_enabled is not None:
            self._forge_enabled = bool(forge_enabled)
        elif isinstance(cfg_forge, dict) and "enabled" in cfg_forge:
            self._forge_enabled = bool(cfg_forge["enabled"])
        else:
            self._forge_enabled = True
        self._supervisor._forge_enabled = self._forge_enabled
        if self._desktop_policy is not None:
            self._supervisor.on_goal_start = self._desktop_policy.begin_task
        self._forge_startup_report: Dict[str, Any] = {"loaded": [], "skipped": []}

        def _local_research(q: str) -> str:
            from src.tools.builtin import research_query_handler
            from src.trust.capability import ResourceScope

            return research_query_handler({"query": q, "top_k": 3}, ResourceScope())

        self._forge_orchestrator = ForgeOrchestrator(
            model_gateway=self._model_gateway,
            research_fn=_local_research,
        )

        # =====================================================================
        # 7. INITIALIZE SCHEDULER & WORKER MANAGER
        # =====================================================================
        self._job_queue = JobQueue(self._conn)
        self._worker_manager = WorkerManager(
            job_queue=self._job_queue,
            supervisor=self._supervisor,
            trust_authority=self._trust_authority,
            config_manager=self._config_mgr,
            memory_engine=self._memory_engine,
            model_gateway=self._model_gateway,
            max_workers=self._num_workers,
        )
        self._scheduler_store = SchedulerStore(self._conn)
        self._scheduler = WorkflowScheduler(
            scheduler_store=self._scheduler_store,
            job_queue=self._job_queue,
            worker_manager=self._worker_manager,
        )

        # =====================================================================
        # 7.5. INITIALIZE CENTRAL BRAIN & MULTI-AGENT REGISTRY
        # =====================================================================
        from src.brain.central_brain import CentralBrain
        from src.brain.registry import AgentRegistry

        self._agent_registry = AgentRegistry(db_conn=self._conn)
        self._central_brain = CentralBrain(
            agent_registry=self._agent_registry,
            model_gateway=self._model_gateway,
            supervisor=self._supervisor,
            memory_engine=self._memory_engine,
            trust_authority=self._trust_authority,
        )

        # =====================================================================
        # 8. INITIALIZE COMMUNICATION GATEWAY & FRIDAY
        # =====================================================================
        admins = set(admin_users) if admin_users else {"admin"}
        self._security_enforcer = SecurityPolicyEnforcer(admin_users=admins)

        self._friday_handler = FridayConversationHandler(
            model_gateway=self._model_gateway,
            memory_engine=self._memory_engine,
            personality_config=self._effective_config.personality_config,
            supervisor=self._supervisor,
            approval_store=self._approval_store,
            central_brain=self._central_brain,
        )

        self._outbound_policy = OutboundPolicyEngine(
            proactive_enabled=self._effective_config.personality_config.proactive_suggestions
        )

        self._comm_gateway = CommunicationGateway(
            security_enforcer=self._security_enforcer,
            friday_handler=self._friday_handler,
            outbound_policy=self._outbound_policy,
            supervisor=self._supervisor,
            approval_store=self._approval_store,
            worker_manager=self._worker_manager,
            job_queue=self._job_queue,
        )

        # =====================================================================
        # 9. REGISTER DEFAULT CHANNELS
        # =====================================================================
        # Telegram adapter (initialised only when a bot token is configured)
        if (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip():
            try:
                tg_adapter = TelegramChannelAdapter()
                self._comm_gateway.register_adapter(tg_adapter)
            except Exception as exc:
                logger.debug("Telegram channel adapter not pre-initialized: %s", exc)
        else:
            logger.debug(
                "Telegram channel adapter not initialized: TELEGRAM_BOT_TOKEN is not set."
            )

        # WhatsApp adapter
        try:
            wa_adapter = WhatsAppChannelAdapter()
            self._comm_gateway.register_adapter(wa_adapter)
        except Exception as exc:
            logger.debug("WhatsApp channel adapter not pre-initialized: %s", exc)

    # =========================================================================
    # PROPERTIES FOR INJECTED SUBSYSTEMS
    # =========================================================================

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    @property
    def config_manager(self) -> SageConfigurationManager:
        return self._config_mgr

    @property
    def trust_authority(self) -> TrustAuthority:
        return self._trust_authority

    @property
    def approval_store(self) -> ApprovalStore:
        return self._approval_store

    @property
    def credential_store(self) -> ModelCredentialStore:
        return self._credential_store

    @property
    def memory_engine(self) -> UnifiedMemoryEngine:
        return self._memory_engine

    @property
    def model_gateway(self) -> ModelGateway:
        return self._model_gateway

    @property
    def task_service(self) -> TaskService:
        return self._task_service

    @property
    def supervisor(self) -> Supervisor:
        return self._supervisor

    @property
    def job_queue(self) -> JobQueue:
        return self._job_queue

    @property
    def worker_manager(self) -> WorkerManager:
        return self._worker_manager

    @property
    def scheduler(self) -> WorkflowScheduler:
        return self._scheduler

    @property
    def communication_gateway(self) -> CommunicationGateway:
        return self._comm_gateway

    @property
    def security_enforcer(self) -> SecurityPolicyEnforcer:
        return self._security_enforcer

    @property
    def friday_handler(self) -> FridayConversationHandler:
        return self._friday_handler

    @property
    def desktop_client(self) -> Optional[Any]:
        return self._desktop_client

    def mcp_status(self) -> List[Dict[str, Any]]:
        """Return status, tool count, and per-tool risk for all configured MCP servers."""
        return [dict(v, tools=list(v.get("tools", []))) for v in self._mcp_server_states.values()]

    @property
    def forge_enabled(self) -> bool:
        return self._forge_enabled

    @property
    def forge_store(self) -> ForgedSkillStore:
        return self._forge_store

    @property
    def forge_orchestrator(self) -> ForgeOrchestrator:
        return self._forge_orchestrator

    def _audit_forge_failure(self, skill_name: str, reason_code: str) -> None:
        try:
            from src.trust.audit import AuditDecision, AuditEventType

            auditor = getattr(self._trust_authority, "_auditor", None)
            if auditor is not None:
                auditor.write(
                    event_type=AuditEventType.AUTHZ_DECISION,
                    actor="sage_runtime",
                    target_entity_type="forged_skill",
                    target_entity_id=skill_name,
                    project_id=None,
                    decision=AuditDecision.DENY,
                    policy_rule_id=reason_code,
                    telemetry={"reason_code": reason_code},
                )
        except Exception as exc:
            logger.warning("Forge failure audit failed: %s", exc)

    def start_forge_install(
        self,
        task_text: str,
        *,
        actor: str = "cli_user",
        progress_cb: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Run Skill Forge synthesis loop and submit approval-gated forge_install task."""
        import json as _json
        from src.manager.models import StepPlan

        if not self._forge_enabled:
            raise RuntimeError("Skill Forge is disabled by configuration.")

        existing = [
            {"name": n, "description": d.description}
            for n, d in sorted(self._tool_broker.list_tools().items())
        ]
        outcome = self._forge_orchestrator.forge_for_task(
            task_text,
            existing,
            progress_cb=progress_cb,
        )
        if not outcome.success or outcome.spec is None or outcome.validation is None:
            return {"outcome": outcome, "task_record": None, "approval_request": None}

        spec = outcome.spec
        task_rec = self._supervisor.submit_goal(goal_text=f"Install forged skill '{spec.name}'")
        step = StepPlan(
            action_name="forge.install",
            tool_name="forge_install",
            arguments={
                "name": spec.name,
                "description": spec.description,
                "input_schema_json": _json.dumps(spec.input_schema),
                "code": spec.code,
                "test_cases_json": _json.dumps([{"args": tc.args, "expected": tc.expected} for tc in spec.test_cases]),
                "validation_summary": f"pure={outcome.validation.pure}, ast_nodes={outcome.validation.ast_nodes}",
                "test_summary": f"{len(outcome.test_results)}/{len(spec.test_cases)} passed",
            },
        )
        self._supervisor.plan_task(task_rec.task_id, [step])
        final_rec = self._supervisor.execute_task(task_rec.task_id, actor=actor)
        pending_reqs = self._approval_store.list_pending(task_id=task_rec.task_id)
        return {
            "outcome": outcome,
            "task_record": final_rec,
            "approval_request": pending_reqs[0] if pending_reqs else None,
        }

    def _audit_mcp_failure(self, server_name: str, reason_code: str) -> None:
        try:
            from src.trust.audit import AuditDecision, AuditEventType

            auditor = getattr(self._trust_authority, "_auditor", None)
            if auditor is not None:
                auditor.write(
                    event_type=AuditEventType.AUTHZ_DECISION,
                    actor="sage_runtime",
                    target_entity_type="mcp_server",
                    target_entity_id=server_name,
                    project_id=None,
                    decision=AuditDecision.DENY,
                    policy_rule_id="MCP_SERVER_STARTUP_FAILED",
                    telemetry={"reason_code": reason_code},
                )
        except Exception as exc:
            logger.warning("MCP failure audit failed: %s", exc)

    @property
    def agent_registry(self) -> Any:
        return self._agent_registry

    @property
    def central_brain(self) -> Any:
        return self._central_brain

    # =========================================================================
    # LIFECYCLE MANAGEMENT
    # =========================================================================

    def start(self) -> None:
        """Start the SAGE application runtime services deterministically."""
        if self._running:
            logger.warning("SAGE Application is already running.")
            return

        logger.info("Starting SAGE Application Runtime...")

        # 0. Start the task service (marks stale active tasks interrupted first)
        try:
            self._task_service.start()
        except Exception as exc:
            logger.warning("Task service failed to start: %s", exc)

        # 1. Start communication adapters (fail-safe: disabled channels don't block boot)
        try:
            self._comm_gateway.initialize_all()
        except Exception as exc:
            logger.warning("Some communication channels failed to initialize: %s", exc)

        # 2. Start desktop MCP client if configured
        if self._desktop_client is not None and not self._desktop_client.is_running:
            try:
                self._desktop_client.start()
            except Exception as exc:
                logger.warning("Windows MCP client failed to start: %s", exc)

        # 2B. Start enabled generic MCP servers (non-fatal if one fails)
        if self._mcp_enabled:
            for srv_cfg in self._mcp_registry.list_servers(enabled_only=True):
                try:
                    client = GenericMCPClient(
                        command=srv_cfg.command,
                        args=srv_cfg.args,
                        env_allow=srv_cfg.env_allow,
                        startup_timeout_seconds=self._mcp_handshake_timeout,
                        request_timeout_seconds=30.0,
                    )
                    client.start()
                    registered = register_mcp_server_tools(self._tool_broker, client, srv_cfg)
                    self._mcp_clients[srv_cfg.name] = client
                    self._mcp_server_states[srv_cfg.name] = {
                        "name": srv_cfg.name,
                        "state": "UP",
                        "enabled": True,
                        "tool_count": len(registered),
                        "tools": [{"name": t.name, "risk": t.risk.value} for t in registered],
                        "reason": None,
                    }
                except Exception as exc:
                    reason = type(exc).__name__
                    logger.warning("MCP server '%s' failed to start: %s", srv_cfg.name, exc)
                    self._audit_mcp_failure(srv_cfg.name, reason)
                    self._mcp_server_states[srv_cfg.name] = {
                        "name": srv_cfg.name,
                        "state": "DOWN",
                        "enabled": True,
                        "tool_count": 0,
                        "tools": [],
                        "reason": reason,
                    }

        # 2C. Re-validate and register previously installed forged skills
        if self._forge_enabled:
            loaded, skipped = register_all_installed(
                self._tool_broker,
                self._forge_store,
                audit_fn=self._audit_forge_failure,
            )
            self._forge_startup_report = {"loaded": loaded, "skipped": skipped}

        # 3. Start background worker threads if configured
        if self._start_workers_on_boot:
            for i in range(self._num_workers):
                try:
                    wid = f"runtime-worker-{i+1}"
                    self._worker_manager.start_worker(worker_id=wid)
                    logger.info("Started background worker: %s", wid)
                except Exception as exc:
                    logger.error("Failed starting background worker %d: %s", i + 1, exc)

        self._running = True
        logger.info("SAGE Application Runtime started successfully.")

    def stop(self, timeout_seconds: float = 5.0) -> None:
        """Gracefully terminate background workers, channels, and close connections."""
        if not self._running and not self._owns_connection:
            return

        logger.info("Stopping SAGE Application Runtime...")

        # 0. Stop the task service (running/queued tasks become interrupted)
        try:
            self._task_service.stop(timeout=timeout_seconds)
        except Exception as exc:
            logger.warning("Error stopping task service: %s", exc)

        # 1. Stop background workers
        try:
            self._worker_manager.stop_all(timeout_seconds=timeout_seconds)
        except Exception as exc:
            logger.warning("Error stopping background workers: %s", exc)

        # 2. Shutdown communication adapters
        try:
            self._comm_gateway.shutdown_all()
        except Exception as exc:
            logger.warning("Error shutting down communication channels: %s", exc)

        # 3. Stop Windows MCP client
        if self._desktop_client is not None:
            try:
                self._desktop_client.stop()
            except Exception as exc:
                logger.warning("Error stopping Windows MCP client: %s", exc)

        # 3B. Stop generic MCP clients
        for srv_name, client in list(self._mcp_clients.items()):
            try:
                client.stop()
            except Exception as exc:
                logger.warning("Error stopping MCP client '%s': %s", srv_name, exc)
            if srv_name in self._mcp_server_states and self._mcp_server_states[srv_name].get("state") == "UP":
                self._mcp_server_states[srv_name]["state"] = "STOPPED"
        self._mcp_clients.clear()

        # 4. Close database connection if owned
        if self._owns_connection and self._conn is not None:
            try:
                self._conn.close()
            except Exception as exc:
                logger.warning("Error closing database connection: %s", exc)

        self._running = False
        logger.info("SAGE Application Runtime stopped.")

    def __enter__(self) -> "SageApplication":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()
