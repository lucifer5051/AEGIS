"""SAGE UI — extended REST API over the existing SAGE runtime.

This module adds the endpoints the web workstation needs on top of the original
FastAPI surface in ``src/ui/server.py``. It never re-implements SAGE logic: every
endpoint reads from, or delegates to, an existing subsystem on ``SageApplication``
(AgentRegistry, StateStore, ModelGateway, ModelDiscoveryService, SkillRegistry,
ApprovalStore, TrustCore, UnifiedMemoryEngine, ToolBroker, WorkflowScheduler).

Security model
--------------
* Every route requires the per-launch session token, supplied as ``X-SAGE-Token``.
  SSE endpoints additionally accept ``?token=`` because EventSource cannot set
  headers. A header token cannot be read by a third-party web page, so there is no
  CSRF surface, and the server additionally refuses cross-origin ``Origin`` values.
* Approvals are granted through ``ApprovalStore`` (TrustCore). The API only relays
  the decision; it never decides whether an action is allowed.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import os
import queue
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.agent.request_brief import (
    PART_SCHEMA,
    UNDERSTANDING_SYSTEM,
    PartCategory,
    RequestBrief,
    RequestPart,
    build_brief,
    compose_reply,
    describe_brief,
    unsupported_message,
)
from src.communication.identity import SAGE_IDENTITY
from src.agent.media_search import play_instruction, resolve_play_request

logger = logging.getLogger("sage.ui.routes")

ACTIONABLE_INTENTS = {"actionable_task", "multi_agent_delegation", "escalation"}

# Cancel flags for in-flight chat streams, keyed by session id. A session may
# have several requests queued at once, so each request keeps its own flag
# instead of the newest overwriting the previous one.
_cancel_flags: Dict[str, List[threading.Event]] = {}
_cancel_lock = threading.Lock()

# A chat turn never hangs forever: conversation replies give up on a silent model,
# task turns allow for planning and tool steps but still stop eventually.
CHAT_TURN_STALL_SECONDS = 60.0
CHAT_TURN_BUDGET_SECONDS = 180.0
CHAT_TASK_STALL_SECONDS = 180.0
CHAT_TASK_BUDGET_SECONDS = 600.0


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _pick(obj: Any, *names: str) -> Any:
    """Return the first present attribute (public property or private backing field)."""
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return None


def _dump(obj: Any) -> Any:
    """Serialize pydantic models, dataclasses, enums and plain objects."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: _dump(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_dump(v) for v in obj]
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump(mode="json")
        except TypeError:  # pydantic v1 style
            return obj.model_dump()
    if hasattr(obj, "dict"):
        try:
            return obj.dict()
        except Exception:  # pragma: no cover - defensive
            pass
    if hasattr(obj, "value") and isinstance(getattr(obj, "value"), (str, int, float)):
        return obj.value
    if hasattr(obj, "__dict__"):
        return {k: _dump(v) for k, v in vars(obj).items() if not k.startswith("_")}
    slots = getattr(type(obj), "__slots__", ())
    if isinstance(slots, str):
        slots = (slots,)
    if slots:
        return {k: _dump(getattr(obj, k, None)) for k in slots if not k.startswith("_")}
    return str(obj)


def _redact(text: Any) -> str:
    """Strip secrets from an error or summary before it reaches the UI."""
    from src.models.errors import redact_secrets_from_text

    return redact_secrets_from_text(str(text or ""))


_FILE_TYPES = ("name", "path", "type", "size_bytes", "verified", "download_url")


def _generated_files(result: Any) -> List[Dict[str, Any]]:
    """Files this turn actually wrote, read from the tool results it produced.

    The chat renders these as download cards, so they come from ``generate_file``
    output and never from model prose: a card for a file that was not written
    would be a dead link.
    """
    files: List[Dict[str, Any]] = []
    for obs in getattr(result, "observations", None) or []:
        tool = str(getattr(obs, "tool_name", ""))
        if tool not in (
            "generate_file", "make_pdf", "make_docx", "make_xlsx", "make_markdown", "make_csv"
        ):
            continue
        if int(getattr(obs, "exit_code", 1) or 0) != 0:
            continue
        try:
            payload = json.loads(str(getattr(obs, "raw_output", "") or ""))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict) or not payload.get("path"):
            continue
        payload = dict(payload)
        payload.setdefault("name", Path(str(payload["path"])).name)
        files.append({key: payload[key] for key in _FILE_TYPES if key in payload})
    return files


def _goal_detail(result: Any) -> Dict[str, Any]:
    """Flatten a supervisor GoalExecutionResult for the chat API.

    GoalExecutionResult uses __slots__, so _dump would degrade it to repr()
    and the failure reason would never reach the chat; read its fields directly.
    """
    task = getattr(result, "task_record", None)
    synthesis = getattr(result, "synthesis", "") or ""
    error = getattr(task, "error_summary", None) or synthesis
    state = getattr(task, "state", None)
    return {
        "ok": bool(getattr(result, "success", False)),
        "synthesis": _redact(synthesis),
        "error": _redact(error),
        "task_id": getattr(task, "task_id", None),
        "state": getattr(state, "value", state),
        "files": _generated_files(result),
    }


def _file_card(files: List[Dict[str, Any]]) -> str:
    """The ```generate-file fence the chat turns into Download/Open cards."""
    return "```generate-file\n" + json.dumps({"files": files}, ensure_ascii=False) + "\n```"


def format_task_summary(detail: Dict[str, Any]) -> str:
    """Turn a task detail dict into a chat sentence that names the real reason."""
    summary = _summary_sentence(detail)
    files = [f for f in (detail.get("files") or []) if isinstance(f, dict) and f.get("name")]
    if not files:
        return summary
    card = _file_card(files)
    return f"{summary}\n\n{card}" if summary else card


def _summary_sentence(detail: Dict[str, Any]) -> str:
    synthesis = str(detail.get("synthesis") or "").strip()
    if not detail.get("ok"):
        reason = str(detail.get("error") or "").strip() or synthesis
        reason = re.sub(
            r"^(?:[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:\s*)+",
            "",
            reason,
        ).strip()
        if reason:
            return f"Task could not complete: {reason}"
        return (
            "Task could not complete: the supervisor reported a failure "
            "without a reason."
        )
    if synthesis:
        return synthesis
    if detail.get("task_id"):
        return f"Task {detail.get('task_id')} finished with state {detail.get('state', 'COMPLETED')}."
    return "Task finished."


def approval_payload(app: Any, approval: Any) -> Dict[str, Any]:
    """Describe one pending approval from its validated step, never from model text."""
    from src.tools.builtin import build_approval_details

    step_info = None
    supervisor = _pick(app, "supervisor", "_supervisor")
    if supervisor is not None and getattr(approval, "task_id", None):
        try:
            step_info = supervisor.describe_approval_request(approval.task_id, approval.request_id)
        except Exception:
            logger.debug("Could not describe approval %s from its step", approval.request_id, exc_info=True)

    if step_info:
        details = build_approval_details(
            step_info["tool_name"],
            step_info["arguments"],
            approval.action_risk_level,
            step_id=step_info["step_id"],
            binding_sha256=step_info.get("binding_sha256"),
            fallback_summary=approval.parameters_summary,
        )
    else:
        details = build_approval_details(
            None,
            {},
            approval.action_risk_level,
            fallback_action=approval.action_name,
            fallback_summary=approval.parameters_summary,
        )

    return {
        "request_id": approval.request_id,
        "task_id": approval.task_id,
        "step_id": details["step_id"],
        "created_at": getattr(approval, "created_at", None),
        "expires_at": approval.expires_at,
        "action_name": approval.action_name,
        "target_resource": approval.target_resource,
        "parameters_summary": approval.parameters_summary,
        "tool_name": details["tool"],
        "action": details["action"],
        "target": details["target"],
        "risk_level": details["risk"],
        "reversible": details["reversible"],
        "undo": details["undo"],
        "binding": details["binding"],
        "details_available": details["available"],
        "parameters": details["arguments"],
    }


def pending_approval_for_task(app: Any, task_id: Any) -> Optional[Dict[str, Any]]:
    """Return the first pending approval raised by *task_id*, if any."""
    store = _pick(app, "approval_store", "_approval_store")
    if store is None or not isinstance(task_id, str) or not task_id:
        return None
    try:
        for approval in store.list_pending():
            if getattr(approval, "task_id", None) == task_id:
                return approval_payload(app, approval)
    except Exception:
        logger.debug("Could not list pending approvals", exc_info=True)
    return None


def pending_desktop_control_approval(app: Any) -> Optional[Dict[str, Any]]:
    """Return the desktop-control worker's waiting approval as a chat card."""
    worker = _pick(app, "_desktop_control_worker", "desktop_control_worker")
    if worker is None:
        return None
    try:
        pending = worker.pending_approval()
    except Exception:
        logger.debug("Could not read desktop control approval", exc_info=True)
        return None
    if not pending or not pending.get("approval_id"):
        return None
    approval_id = str(pending["approval_id"])
    store = _pick(app, "approval_store", "_approval_store")
    try:
        for approval in (store.list_pending() if store is not None else []):
            if getattr(approval, "request_id", None) == approval_id:
                payload = approval_payload(app, approval)
                payload["desktop_control"] = True
                return payload
    except Exception:
        logger.debug("Could not match desktop control approval %s", approval_id, exc_info=True)
    return None


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _title_from(text: str) -> str:
    clean = " ".join(text.split())
    return (clean[:60] + "…") if len(clean) > 60 else (clean or "New Conversation")


def _artifacts_root() -> Path:
    home = os.environ.get("SAGE_HOME") or os.environ.get("AEGIS_HOME")
    base = Path(home) if home else Path.home() / ".aegis"
    root = base / "artifacts"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


def stage_chat_attachments(paths: List[str], workspace: Optional[Path] = None) -> List[str]:
    if not paths:
        return []
    root = (workspace or Path.cwd()).resolve()
    folder = root / "runtime" / "scratch" / "attachments" / uuid.uuid4().hex[:12]
    staged: List[str] = []
    for raw in paths:
        src = Path(str(raw)).expanduser()
        try:
            if not src.is_file():
                continue
            folder.mkdir(parents=True, exist_ok=True)
            dst = folder / src.name
            shutil.copy2(src, dst)
            staged.append(dst.relative_to(root).as_posix())
        except OSError:
            logger.debug("Attachment staging failed for %s", raw, exc_info=True)
    return staged


def chat_text_with_attachments(
    text: str, paths: List[str], workspace: Optional[Path] = None
) -> str:
    staged = stage_chat_attachments(paths, workspace)
    if not staged:
        return text
    return text + "\n\n" + "\n".join(f"[Attached file: {p}]" for p in staged)


class ChatBody(BaseModel):
    text: str = Field(min_length=1, max_length=32000)
    session_id: Optional[str] = None
    agent_id: Optional[str] = "friday"
    model: Optional[str] = None
    mode: str = "chat"  # "chat" | "task"
    attachments: List[str] = Field(default_factory=list)


class SessionCreate(BaseModel):
    agent_id: str = "friday"
    title: Optional[str] = None


class SessionRename(BaseModel):
    title: str = Field(min_length=1, max_length=160)


class SettingsUpdate(BaseModel):
    updates: Dict[str, Any]
    layer: str = "GLOBAL"
    reason: str = "Update from SAGE web UI"


class PermissionLevelUpdate(BaseModel):
    level: int = Field(ge=1, le=4)
    confirm_name: Optional[str] = None


class ArtifactReveal(BaseModel):
    name: str


class MemoryWrite(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    namespace: Optional[str] = "agent:friday"


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------


class WhatsAppSimulationBody(BaseModel):
    enabled: bool


class WhatsAppOwnerBody(BaseModel):
    number: str = Field(min_length=6, max_length=32)


def build_router(get_app: Callable[[], Any], check_token: Callable[[Request], None]) -> APIRouter:
    """Build the extended API router bound to a live SageApplication instance."""
    router = APIRouter()

    # ---------------------------------------------------------------- helpers

    def _registry():
        app = get_app()
        reg = _pick(app, "agent_registry", "_agent_registry")
        if reg is None:
            raise HTTPException(status_code=503, detail="Agent registry is unavailable.")
        return reg

    def _session_or_404(session_id: str):
        session = _registry().get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        return session

    def _message_dict(msg: Any) -> Dict[str, Any]:
        data = _dump(msg)
        if not isinstance(data, dict):
            return {"role": "agent", "content": str(data)}
        return {
            "message_id": data.get("message_id"),
            "session_id": data.get("session_id"),
            "agent_id": data.get("agent_id"),
            "role": data.get("role", "agent"),
            "content": data.get("content", ""),
            "timestamp": data.get("timestamp"),
            "task_id": data.get("task_id"),
            "model_name": data.get("model_name"),
            "tool_calls": data.get("tool_calls") or [],
        }

    def _session_dict(session: Any) -> Dict[str, Any]:
        data = _dump(session)
        return {
            "session_id": data.get("session_id"),
            "agent_id": data.get("agent_id"),
            "title": data.get("title"),
            "created_at": data.get("created_at"),
            "last_activity": data.get("last_activity"),
            "status": data.get("status", "active"),
            "message_count": data.get("message_count", 0),
            "preview": data.get("preview", ""),
            "active_task_id": data.get("active_task_id"),
        }

    # ------------------------------------------------------------- sessions

    @router.get("/api/sessions")
    async def list_sessions(request: Request, agent_id: str = Query(default="friday")):
        check_token(request)
        try:
            sessions = _registry().list_sessions_for_agent(agent_id)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not list sessions: {exc}")
        ordered = sorted(sessions, key=lambda s: getattr(s, "last_activity", "") or "", reverse=True)
        return {"agent_id": agent_id, "sessions": [_session_dict(s) for s in ordered]}

    @router.post("/api/sessions")
    async def create_session(body: SessionCreate, request: Request):
        check_token(request)
        reg = _registry()
        if reg.get_agent(body.agent_id) is None:
            raise HTTPException(status_code=400, detail=f"Unknown agent '{body.agent_id}'.")
        try:
            session = reg.create_session(agent_id=body.agent_id, title=body.title or "New Conversation")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not create session: {exc}")
        return {"session": _session_dict(session)}

    @router.get("/api/sessions/{session_id}")
    async def get_session(session_id: str, request: Request):
        check_token(request)
        session = _session_or_404(session_id)
        try:
            history = _registry().get_session_history(session_id, limit=500)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not read history: {exc}")
        return {
            "session": _session_dict(session),
            "messages": [_message_dict(m) for m in history],
        }

    @router.post("/api/sessions/{session_id}/rename")
    async def rename_session(session_id: str, body: SessionRename, request: Request):
        check_token(request)
        reg = _registry()
        session = _session_or_404(session_id)
        conn = getattr(reg, "_conn", None)
        if conn is None:
            raise HTTPException(status_code=501, detail="This runtime is not backed by SQLite.")
        try:
            conn.execute("UPDATE agent_sessions SET title = ? WHERE session_id = ?", (body.title, session_id))
            conn.commit()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not rename session: {exc}")
        updated = session.model_copy(update={"title": body.title}) if hasattr(session, "model_copy") else session
        try:
            reg._sessions[session_id] = updated  # keep the in-memory view in step
        except Exception:
            logger.debug("In-memory session cache not updatable", exc_info=True)
        return {"session": _session_dict(updated)}

    # --------------------------------------------------------------- models

    @router.get("/api/models")
    async def list_models(request: Request):
        check_token(request)
        from src.models.discovery import discover_all_models

        app = get_app()
        gateway = _pick(app, "model_gateway", "_model_gateway")
        try:
            models = discover_all_models(gateway)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Model discovery failed: {exc}")

        local_ready = [m for m in models if m.get("provider_type") == "local" and m.get("status") == "READY"]
        ollama_ready = [m for m in local_ready if m.get("provider_id") == "ollama"]
        active = "unavailable"
        if ollama_ready:
            active = ollama_ready[0].get("model_id", "unavailable")
        elif local_ready:
            active = local_ready[0].get("model_id", "unavailable")
        return {
            "models": models,
            "counts": {
                "total": len(models),
                "local_ready": len(local_ready),
                "cloud_ready": len([m for m in models if m.get("provider_type") == "cloud" and m.get("status") == "READY"]),
            },
            "active_model": active,
            "ollama_reachable": bool(ollama_ready),
            "checked_at": _iso_now(),
        }

    @router.get("/api/models/routing")
    async def get_model_routing(request: Request):
        check_token(request)
        app = get_app()
        gateway = _pick(app, "model_gateway", "_model_gateway")
        m_router = getattr(gateway, "router", None)
        if m_router is None:
            return {"mappings": {}, "persisted": False}
        m_router.load_task_mappings()
        return {"mappings": m_router.get_task_mappings(), "persisted": True}

    @router.put("/api/models/routing")
    async def put_model_routing(request: Request, body: Dict[str, Any] = Body(...)):
        check_token(request)
        app = get_app()
        gateway = _pick(app, "model_gateway", "_model_gateway")
        m_router = getattr(gateway, "router", None)
        if m_router is None:
            raise HTTPException(status_code=503, detail="Model router is unavailable.")
        mappings = body.get("mappings")
        if not isinstance(mappings, dict):
            raise HTTPException(status_code=422, detail="'mappings' object is required.")
        try:
            for category, target in mappings.items():
                m_router.set_task_mapping(str(category), str(target))
            m_router.save_task_mappings()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return {"mappings": m_router.get_task_mappings(), "saved": True}

    # --------------------------------------------------------------- agents

    @router.get("/api/agents")
    async def list_agents(request: Request):
        check_token(request)
        reg = _registry()
        try:
            agents = reg.list_agents()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not list agents: {exc}")
        return {"agents": [_dump(a) for a in agents]}

    # --------------------------------------------------------------- skills

    @router.get("/api/skills")
    async def list_skills(request: Request):
        check_token(request)
        app = get_app()
        try:
            from src.skills.agent_skills import discover_agent_skills
            from src.skills.marketplace import list_installed_and_available_skills

            registry = _pick(app, "skill_registry", "_skill_registry")
            skills = list_installed_and_available_skills(registry)
            agent_skills = [
                {"name": s.name, "description": s.description}
                for s in discover_agent_skills()
            ]
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not list skills: {exc}")
        return {"skills": _dump(skills), "agent_skills": agent_skills}

    @router.get("/api/skills/agent/{skill_name}")
    async def get_agent_skill(skill_name: str, request: Request):
        check_token(request)
        from src.skills.agent_skills import load_agent_skill

        doc = load_agent_skill(skill_name)
        if doc is None:
            raise HTTPException(status_code=404, detail=f"Agent skill '{skill_name}' not found.")
        return {"name": doc.name, "description": doc.description, "body": doc.body}

    # ------------------------------------------------------------ workflows

    @router.get("/api/workflows")
    async def list_workflows(request: Request):
        check_token(request)
        app = get_app()
        brain = _pick(app, "central_brain", "_central_brain")
        engine = getattr(brain, "delegation_engine", None) if brain else None
        if engine is None:
            raise HTTPException(status_code=503, detail="Delegation engine is unavailable.")
        try:
            delegations = engine.list_delegations()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not list workflows: {exc}")
        return {"workflows": _dump(delegations)}

    # ---------------------------------------------------------------- tasks

    @router.get("/api/tasks/recent")
    async def recent_tasks(request: Request, limit: int = Query(default=25, ge=1, le=200)):
        check_token(request)
        app = get_app()
        store = _pick(app, "_state_store", "state_store")
        if store is None:
            raise HTTPException(status_code=503, detail="State store is unavailable.")
        try:
            tasks = store.list_tasks()[:limit]
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not list tasks: {exc}")
        return {"tasks": [_dump(t) for t in tasks]}

    # ------------------------------------------------------------- artifacts

    @router.get("/api/artifacts")
    async def list_artifacts(request: Request):
        check_token(request)
        root = _artifacts_root()
        items: List[Dict[str, Any]] = []
        try:
            for path in sorted(root.rglob("*"), key=lambda p: p.stat().st_mtime if p.is_file() else 0, reverse=True):
                if not path.is_file():
                    continue
                stat = path.stat()
                items.append(
                    {
                        "name": path.name,
                        "relative_path": str(path.relative_to(root)).replace("\\", "/"),
                        "type": path.suffix.lstrip(".").lower() or "file",
                        "size_bytes": stat.st_size,
                        "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                    }
                )
                if len(items) >= 200:
                    break
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not read artifacts: {exc}")
        return {"root": str(root), "artifacts": items}

    @router.get("/api/artifacts/download")
    async def download_artifact(request: Request, name: str = Query(min_length=1)):
        check_token(request)
        root = _artifacts_root().resolve()
        target = (root / name).resolve()
        if root not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="Artifact not found.")
        from fastapi.responses import FileResponse

        return FileResponse(str(target), filename=target.name)

    @router.post("/api/artifacts/reveal")
    async def reveal_artifact(body: ArtifactReveal, request: Request):
        check_token(request)
        root = _artifacts_root().resolve()
        target = (root / body.name).resolve()
        if root not in target.parents or not target.exists():
            raise HTTPException(status_code=404, detail="Artifact not found.")
        from src.desktop.browser_resolver import BrowserUnavailableError, launch_in_neo

        try:
            if target.suffix.lower() in {".html", ".htm"}:
                launch_in_neo(str(target))
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]  # Windows-only, local app
        except BrowserUnavailableError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not open artifact: {exc}")
        return {"status": "opened", "path": str(target)}

    # ------------------------------------------------- unattended (24h mode)

    @router.get("/api/unattended")
    async def unattended_status(request: Request):
        check_token(request)
        runner = _unattended_runner()
        if runner is None:
            raise HTTPException(status_code=503, detail="Unattended mode is unavailable.")
        return _dump(runner.status())

    @router.post("/api/unattended/start")
    async def unattended_start(request: Request):
        check_token(request)
        runner = _unattended_runner()
        if runner is None:
            raise HTTPException(status_code=503, detail="Unattended mode is unavailable.")
        started = runner.start()
        return _dump(runner.status()) | {"started": started}

    @router.post("/api/unattended/stop")
    async def unattended_stop(request: Request):
        check_token(request)
        runner = _unattended_runner()
        if runner is None:
            raise HTTPException(status_code=503, detail="Unattended mode is unavailable.")
        runner.set_kill_switch(True)
        runner.stop()
        return _dump(runner.status())

    @router.post("/api/unattended/kill-switch")
    async def unattended_kill_switch(request: Request, body: Dict[str, Any] = Body(default={})):
        check_token(request)
        runner = _unattended_runner()
        if runner is None:
            raise HTTPException(status_code=503, detail="Unattended mode is unavailable.")
        runner.set_kill_switch(bool(body.get("value", True)))
        if body.get("value"):
            runner.stop()
        return _dump(runner.status())

    def _unattended_runner():
        """Build (or fetch) the unattended loop wired to the scheduler store."""
        app = get_app()
        runner = getattr(app, "_unattended_runner", None)
        if runner is not None:
            return runner
        conn = _pick(app, "_conn", "db_conn", "_state_db", "state_db") or _scheduler_conn()
        store = _pick(app, "_scheduler_store", "scheduler_store")

        def task_source():
            if store is None or not hasattr(store, "list_schedules"):
                return []
            try:
                schedules = store.list_schedules()
            except Exception:
                return []
            return [
                {"id": s.schedule_id, "kind": "schedule"}
                for s in schedules
                if getattr(s, "status", None) is not None and getattr(s, "enabled", True)
            ][:20]

        def execute_task(item):
            return "handled by scheduler"

        def approvals_pending():
            try:
                return len(getattr(app, "pending_approvals", []) or [])
            except Exception:
                return 0

        if conn is None:
            return None
        from src.automation.unattended import UnattendedRunner

        runner = UnattendedRunner(conn, task_source=task_source, execute_task=execute_task, approvals_pending=approvals_pending)
        try:
            app._unattended_runner = runner
        except Exception:
            pass
        return runner

    def _scheduler_conn():
        try:
            store = _pick(get_app(), "_scheduler_store", "scheduler_store")
            conn = getattr(store, "_conn", None)
            return conn if isinstance(conn, sqlite3.Connection) else None
        except Exception:
            return None

    # ------------------------------------------------------------- schedules

    @router.get("/api/schedules")
    async def list_schedules(request: Request):
        check_token(request)
        app = get_app()
        store = _pick(app, "_scheduler_store", "scheduler_store")
        scheduler = _pick(app, "_scheduler", "scheduler")
        if store is None:
            raise HTTPException(status_code=503, detail="Scheduler store is unavailable.")
        jobs: Any = []
        for name in ("list_schedules", "list_jobs", "list_all"):
            fn = getattr(store, name, None)
            if callable(fn):
                try:
                    jobs = fn()
                    break
                except Exception:
                    logger.debug("scheduler store %s failed", name, exc_info=True)
        running = getattr(scheduler, "is_running", None)
        return {"schedules": _dump(jobs), "scheduler_running": bool(running) if running is not None else None}

    # ---------------------------------------------------------------- memory

    @router.get("/api/memory")
    async def memory(request: Request, q: str = Query(default=""), limit: int = Query(default=25, ge=1, le=200)):
        check_token(request)
        app = get_app()
        engine = _pick(app, "memory_engine", "_memory_engine")
        if engine is None:
            raise HTTPException(status_code=503, detail="Memory engine is unavailable.")
        items: List[Any] = []
        try:
            if q.strip():
                for name in ("search", "query", "retrieve"):
                    fn = getattr(engine, name, None)
                    if callable(fn):
                        try:
                            items = fn(q, limit=limit)
                            break
                        except TypeError:
                            items = fn(q)
                            break
            else:
                store = getattr(engine, "_store", None)
                if store is not None and hasattr(store, "list_recent"):
                    items = store.list_recent(limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Memory query failed: {exc}")
        return {"query": q, "records": _dump(list(items))}

    @router.post("/api/memory")
    async def write_memory(body: MemoryWrite, request: Request):
        check_token(request)
        app = get_app()
        engine = _pick(app, "memory_engine", "_memory_engine")
        store = getattr(engine, "_store", None) if engine else None
        fn = None
        for name in ("record", "store_record", "add_record", "write"):
            candidate = getattr(store, name, None) if store is not None else None
            if callable(candidate):
                fn = candidate
                break
        if fn is None:
            raise HTTPException(status_code=501, detail="This memory backend does not accept direct writes.")
        try:
            written = fn(content=body.content, namespace=body.namespace)
        except TypeError:
            try:
                written = fn(body.content)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"status": "written", "record": _dump(written)}

    # ---------------------------------------------------------- capabilities

    @router.get("/api/capabilities")
    async def capabilities(request: Request):
        check_token(request)
        app = get_app()
        tools: List[Any] = []
        broker = _pick(app, "_tool_broker", "tool_broker")
        if broker is not None:
            for name in ("list_tools", "registered_tools", "list_capabilities"):
                attr = getattr(broker, name, None)
                if callable(attr):
                    try:
                        tools = _dump(attr())
                        break
                    except Exception:
                        logger.debug("tool broker %s failed", name, exc_info=True)
                elif isinstance(attr, dict):
                    tools = [
                        {"name": key, **(_dump(value) if isinstance(value, dict) else {})}
                        for key, value in attr.items()
                    ]
                    break
        mcp = []
        mcp_fn = getattr(app, "mcp_status", None)
        if callable(mcp_fn):
            try:
                mcp = _dump(mcp_fn())
            except Exception:
                logger.debug("mcp_status failed", exc_info=True)
        return {"tools": tools, "tool_count": len(tools), "mcp": mcp}

    @router.get("/api/setup")
    async def setup_report(request: Request):
        check_token(request)
        app = get_app()
        from src.models.discovery import discover_all_models

        gateway = _pick(app, "model_gateway", "_model_gateway")
        try:
            models = discover_all_models(gateway)
        except Exception:
            models = []
        ollama = [m for m in models if m.get("provider_id") == "ollama" and m.get("status") == "READY"]
        cloud_ready = [m for m in models if m.get("provider_type") == "cloud" and m.get("status") == "READY"]
        checks = [
            {
                "id": "backend",
                "label": "Python backend",
                "status": "ok" if getattr(app, "is_running", False) else "warn",
                "detail": "FastAPI is serving this page on 127.0.0.1.",
            },
            {
                "id": "ollama",
                "label": "Ollama daemon",
                "status": "ok" if ollama else "error",
                "detail": (
                    f"{len(ollama)} local model(s) ready."
                    if ollama
                    else "Not reachable on 127.0.0.1:11434. Start Ollama to use local models."
                ),
            },
            {
                "id": "cloud",
                "label": "Cloud model keys",
                "status": "ok" if cloud_ready else "info",
                "detail": f"{len(cloud_ready)} configured." if cloud_ready else "None configured (optional).",
            },
            {
                "id": "trustcore",
                "label": "Trust Core",
                "status": "ok" if _pick(app, "trust_authority", "_trust_authority") else "error",
                "detail": "Every tool call is evaluated by deterministic policy before execution.",
            },
            {
                "id": "approvals",
                "label": "Approval store",
                "status": "ok" if _pick(app, "approval_store", "_approval_store") else "error",
                "detail": "Permission-gated actions wait here for your decision.",
            },
        ]
        return {"checks": checks, "models_ready": len(ollama) + len(cloud_ready)}

    # -------------------------------------------------------------- settings

    @router.get("/api/permissions")
    async def get_permissions(request: Request):
        check_token(request)
        from src.agent import permissions as perm

        app = get_app()
        authority = _pick(app, "trust_authority", "_trust_authority")
        current = perm.load_level()
        tier_name = None
        if authority is not None:
            policy = getattr(authority, "_policy", None) or getattr(authority, "policy", None)
            tier = getattr(policy, "autonomy_tier", None)
            tier_name = getattr(tier, "name", None)
        return {
            "levels": [
                {
                    "level": lvl.number,
                    "name": lvl.name,
                    "summary": lvl.summary,
                    "autonomous_risks": lvl.autonomous_risks,
                }
                for lvl in perm.LEVELS.values()
            ],
            "current": {
                "level": current.number,
                "name": current.name,
                "tier": current.tier.name,
                "applied_tier": tier_name or current.tier.name,
            },
        }

    @router.put("/api/permissions")
    async def update_permissions(body: PermissionLevelUpdate, request: Request):
        check_token(request)
        from src.agent import permissions as perm

        if body.level == perm.MAX_LEVEL and body.level != perm.load_level().number:
            if not perm.require_typed_confirmation(body.level, body.confirm_name or ""):
                raise HTTPException(
                    status_code=400,
                    detail="Switching to L4 full automation requires typing the level name: full_automation",
                )
        lvl = perm.save_level(body.level)
        app = get_app()
        authority = _pick(app, "trust_authority", "_trust_authority")
        if authority is not None:
            perm.apply_level_to_authority(authority, lvl.number)
            logger.info("Permission level set to L%d (%s) from web UI", lvl.number, lvl.name)
        return {"status": "saved", "level": lvl.number, "name": lvl.name, "tier": lvl.tier.name}

    @router.get("/api/settings")
    async def get_settings(request: Request):
        check_token(request)
        app = get_app()
        mgr = _pick(app, "_config_mgr", "config_manager")
        if mgr is None:
            raise HTTPException(status_code=503, detail="Configuration manager is unavailable.")
        try:
            effective = mgr.get_effective_config()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not read configuration: {exc}")
        modes: Any = []
        if hasattr(mgr, "list_modes"):
            try:
                modes = _dump(mgr.list_modes())
            except Exception:
                logger.debug("list_modes failed", exc_info=True)
        return {"config": _dump(effective), "modes": modes}

    @router.put("/api/settings")
    async def update_settings(body: SettingsUpdate, request: Request):
        check_token(request)
        app = get_app()
        mgr = _pick(app, "_config_mgr", "config_manager")
        if mgr is None:
            raise HTTPException(status_code=503, detail="Configuration manager is unavailable.")
        from src.config.models import ConfigurationLayer

        try:
            layer = ConfigurationLayer[body.layer.upper()]
        except KeyError:
            raise HTTPException(status_code=400, detail=f"Unknown configuration layer '{body.layer}'.")
        try:
            resolved = mgr.update_config(body.updates, layer=layer, reason=body.reason, actor="web-user")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"status": "saved", "config": _dump(resolved)}

    # ------------------------------------------------------------------ chat

    def _prepare_chat(body: ChatBody):
        reg = _registry()
        text = chat_text_with_attachments(body.text.strip(), body.attachments)
        agent_id = body.agent_id or "friday"
        session = reg.get_session(body.session_id) if body.session_id else None
        if session is None:
            if reg.get_agent(agent_id) is None:
                raise HTTPException(status_code=400, detail=f"Unknown agent '{agent_id}'.")
            session = reg.create_session(agent_id=agent_id, title=_title_from(text))
        reg.record_message(session.session_id, role="user", content=text)
        try:
            from src.agent import conversation_memory

            conversation_memory.remember_user_facts(reg, session.session_id, text)
        except Exception:
            logger.debug("Fact capture failed", exc_info=True)
        return reg, session, text

    def _classify(text: str) -> str:
        brain = _pick(get_app(), "central_brain", "_central_brain")
        if brain is None:
            return "conversational"
        try:
            result = brain.classify_intent(text)
            return str(getattr(getattr(result, "intent", None), "value", "conversational"))
        except Exception:
            logger.debug("Intent classification failed; treating as conversation", exc_info=True)
            return "conversational"

    def _conversation_request(text: str, model: Optional[str], session_id: Optional[str] = None):
        from src.models.domain import ModelRequest, TaskCategory
        from src.communication.domain import (
            ChannelPermissionLevel,
            ChannelPlatform,
            CommunicationContext,
        )
        from src.agent import conversation_memory

        app = get_app()
        handler = _pick(app, "friday_handler", "_friday_handler")
        ctx = CommunicationContext(
            channel=ChannelPlatform.DESKTOP,
            sender_id="web-user",
            conversation_id="web",
            user_id="web-user",
            display_name="Web User",
            permissions=[ChannelPermissionLevel.ADMIN],
        )
        system_prompt = SAGE_IDENTITY
        if handler is not None:
            try:
                built = handler._build_system_prompt(ctx)
                if built and built.strip():
                    system_prompt = built
            except Exception:
                logger.debug("System prompt build failed", exc_info=True)
        try:
            file_tools = sorted(
                name for name in _tool_names()
                if any(key in name.lower() for key in ("make_", "file", "document", "generate", "open_", "read_", "csv", "pdf", "docx"))
            )[:30]
            if file_tools:
                system_prompt = (
                    system_prompt
                    + "\n\nCapabilities SAGE really has through registered tools: "
                    + ", ".join(file_tools)
                    + ". Never claim you cannot access files, make a Word/PDF/Excel/CSV/Markdown document, or open something a registered tool covers; "
                    "if a tool covers the request, say you will do it instead of refusing."
                )
        except Exception:
            logger.debug("Capability prompt build failed", exc_info=True)
        aliases = {"fast", "balanced", "reasoning", "coding", "local"}

        # The chat used to send only the new message: every turn was a cold
        # start. Build the prompt from this chat's summary, relevant facts and
        # recent turns inside one budget so the model sees the conversation.
        prompt = text
        if session_id:
            try:
                from src.agent.context_window import prompt_token_budget

                reg = _registry()
                history_rows = reg.get_session_history(session_id, limit=40) or []
                history = [
                    {"role": row.role, "content": row.content, "timestamp": row.timestamp}
                    for row in history_rows
                ]
                history = history[:-1] if history and history[-1].get("content") == text else history
                budget = prompt_token_budget()
                summary, _covered = reg.get_summary(session_id)
                facts = reg.search_facts(session_id, text, limit=5)
                prompt = conversation_memory.build_prompt(
                    text=text,
                    history=history,
                    summary=summary,
                    facts=facts,
                    prompt_budget_tokens=budget,
                )
            except Exception:
                logger.debug("Memory prompt build failed; sending the message alone", exc_info=True)
                prompt = text
        return ModelRequest(
            prompt=prompt,
            system_prompt=system_prompt,
            task_category=TaskCategory.GENERAL_CHAT,
            model_alias=model if model in aliases else None,
            model_id=model if model and model not in aliases else None,
        )

    # Follow-up detection: a short correction such as "i said play not just open
    # it" only makes sense against the previous request. Planning such a message
    # on its own produces a bogus new goal (e.g. creating "untitled").
    _FOLLOWUP_MAX_WORDS = 12
    #: Words that point back at the earlier turn instead of naming their own target.
    _FOLLOWUP_BACKREF = re.compile(
        r"\b(same|again|instead|it|that|them|this|those|there|previous|earlier)\b|"
        r"\b(i said|i meant|like i said)\b|^that's not|^thats not",
        re.IGNORECASE,
    )
    #: Short openers that do not name a subject by themselves ("no, shorter").
    _FOLLOWUP_LEAD = re.compile(
        r"^(no|not|nope|yes|yeah|yep|i said|like i said|that's not|thats not|i meant|"
        r"instead|actually|again|also|and|then|too|just|only|plus)\b",
        re.IGNORECASE,
    )
    #: Action verbs, artifact nouns and fillers that carry no subject of their own.
    _NON_SUBJECT = frozenset(
        "make create build generate produce draft write give send show bring bring put "
        "do does did done get got take put use add change turn convert save export "
        "print open play start stop set keep let put run go please kindly can could "
        "would will should me my mine us our i you your the a an to for of on in at "
        "into as as by with from and or but not very more less better shorter longer "
        "smaller bigger again too also just only now ok okay yes yeah no nope this "
        "that these those it its here there one some any all thing things stuff "
        "version copy one pdf pdfs file files document documents report reports "
        "summary list table chart image text answer reply response output".split()
    )
    _FOLLOWUP_TOPIC = re.compile(
        r"\b(about|on|regarding|covering|explaining|comparing|into|around|related\s+to)\s+"
        r"(?!me\b|it\b|that\b|this\b|them\b|those\b|these\b|us\b|here\b|my\b)[a-z0-9]",
        re.IGNORECASE,
    )

    def _norm_msg(value: Any) -> str:
        return " ".join(str(value or "").lower().split())

    def _earlier_user(history: List[Any], text: str) -> List[str]:
        current = _norm_msg(text)
        return [
            _norm_msg(getattr(m, "content", ""))
            for m in history
            if str(getattr(m, "role", "") or "").lower() == "user"
            and _norm_msg(getattr(m, "content", ""))
            and _norm_msg(getattr(m, "content", "")) != current
        ]

    def _names_own_subject(text: str) -> bool:
        if _FOLLOWUP_TOPIC.search(text):
            return True
        tokens = re.findall(r"[a-z0-9']+", text.lower())
        return any(tok not in _NON_SUBJECT and len(tok) > 2 for tok in tokens)

    def _is_followup(text: str, history: List[Any]) -> bool:
        # A first message in a chat can never be a follow-up, and a message that
        # names its own subject stands on its own without the earlier turn.
        if not _earlier_user(history, text):
            return False
        if len(text.split()) > _FOLLOWUP_MAX_WORDS:
            return False
        lowered = text.lower().strip()
        if _FOLLOWUP_BACKREF.search(lowered):
            return True
        lead = _FOLLOWUP_LEAD.match(lowered)
        if not lead:
            return False
        rest = lowered[lead.end():].lstrip(" ,.:")
        return not _names_own_subject(rest)

    def _resolve_followup(text: str, session_id: str) -> str:
        """Rewrite a short follow-up against the previous user request.

        If no earlier user request exists, return the message unchanged.
        """
        try:
            history = _registry().get_session_history(session_id, limit=20) or []
        except Exception:
            logger.debug("Could not read session history for follow-up", exc_info=True)
            return text
        previous = next(
            (str(m.content or "") for m in reversed(history) if str(getattr(m, "role", "") or "") == "user"),
            "",
        )
        if not previous or previous.strip() == text.strip():
            return text
        return f"{previous} — {text}"

    #: A filename with an extension inside a request ("notes.txt", "report.docx").
    _FILE_NAME = re.compile(r"[\w.\-/\\ ]+\.[A-Za-z0-9]{1,8}\b")
    #: Words that mean the user wants a document app, not a written file.
    _EDITOR_WORDS = re.compile(
        r"\b(notepad|editor|word|excel|powerpoint|app|application|programme|program|window)\b",
        re.IGNORECASE,
    )

    def _goal_with_file_hint(text: str) -> str:
        """Steer a create-with-filename request to the file tool, not Notepad.

        ``windows.new_document`` opens a blank, unsaved editor buffer: it cannot
        take the filename, so a request that names a file must be written with
        ``file_write`` instead.
        """
        if re.search(r"https?://", text):
            return text
        from src.agent.document_request import parse_document_goal

        if parse_document_goal(text) is not None:
            return text
        named = _FILE_NAME.search(text)
        if not named or _EDITOR_WORDS.search(text):
            return text
        return (
            f"{text}\n\nWrite the finished content straight to “{named.group(0).strip()}” "
            "with file_write. Do not open an editor or a blank document."
        )

    def _run_task(text: str, session_id: str) -> Dict[str, Any]:
        """Execute an actionable goal through the real supervisor agent loop."""
        app = get_app()
        supervisor = _pick(app, "supervisor", "_supervisor")
        if supervisor is None:
            return {"ok": False, "error": "Supervisor is unavailable in this runtime."}
        store = getattr(supervisor, "_store", None)
        if store is not None:
            # Web chat sessions live in the agent registry; the task table only accepts
            # supervisor sessions, so mirror this one before creating tasks against it.
            try:
                if store.get_session(session_id) is None:
                    store.create_session(session_id=session_id, metadata={"source": "web-ui"})
            except Exception:
                logger.debug("Could not mirror the chat session for the supervisor", exc_info=True)
        try:
            result = supervisor.execute_goal(_goal_with_file_hint(text), actor="web-user", session_id=session_id)
        except Exception as exc:
            logger.exception("Goal execution failed")
            return {"ok": False, "error": _redact(str(exc) or type(exc).__name__)}

        return _goal_detail(result)

    def _summarize_task(detail: Dict[str, Any], approval: Optional[Dict[str, Any]] = None) -> str:
        if approval is not None:
            action = str(approval.get("action") or approval.get("tool_name") or "this step")
            target = str(approval.get("target") or "").strip()
            what = f"{action}: {target}" if target else action
            return f"Waiting for your approval before I continue — {what}."
        return format_task_summary(detail)

    # ------------------------------------------------- request understanding

    _MODEL_ALIASES = {"fast", "balanced", "reasoning", "coding", "local"}

    def _tool_names() -> List[str]:
        """Names of tools that are registered and usable right now."""
        try:
            broker = _pick(get_app(), "_tool_broker", "tool_broker")
            if broker is None:
                return []
            getter = getattr(broker, "registered_tools", None)
            names = getter() if callable(getter) else getter
            return [str(name) for name in (names or []) if str(name)]
        except Exception:
            logger.debug("Could not list registered tools", exc_info=True)
            return []

    def _history_before(session_id: str, text: str) -> List[Any]:
        """Earlier messages, excluding the user turn this request is answering."""
        try:
            history = list(_registry().get_session_history(session_id, limit=24) or [])
        except Exception:
            logger.debug("Could not read chat history", exc_info=True)
            return []
        if history:
            last = history[-1]
            if (
                str(getattr(last, "role", "") or "").lower() == "user"
                and str(getattr(last, "content", "") or "").strip() == text.strip()
            ):
                history = history[:-1]
        return history

    def _make_refiner(gateway: Any, model: Optional[str]):
        """Build the schema-constrained model refiner, or None without a gateway."""
        if gateway is None:
            return None

        def refine(text: str, history_text: Optional[str]) -> str:
            from src.models.domain import ModelRequest, TaskCategory

            prompt = (
                f"Earlier user messages (oldest first):\n{history_text or '(none)'}\n\n"
                f"Request to structure:\n{text}"
            )
            request = ModelRequest(
                prompt=prompt,
                system_prompt=UNDERSTANDING_SYSTEM,
                task_category=TaskCategory.GENERAL_CHAT,
                model_alias=model if model in _MODEL_ALIASES else None,
                model_id=model if model and model not in _MODEL_ALIASES else None,
                max_tokens=900,
                temperature=0.0,
                response_format={"type": "json_object", "schema": PART_SCHEMA},
                actor="web-user",
            )
            response = gateway.generate(request)
            return getattr(response, "content", "") or ""

        return refine

    def _resolve_action_goal(part: RequestPart, text: str, session_id: str, history: List[Any]) -> str:
        goal = (part.goal or part.text).strip()
        try:
            from src.agent.document_request import parse_document_goal

            if parse_document_goal(text) is not None:
                return text
            if _is_followup(text, history):
                resolved = _resolve_followup(text, session_id)
                if resolved and resolved.strip() and resolved.strip() != text.strip():
                    return resolved.strip()
        except Exception:
            logger.debug("Follow-up resolution failed; using the message as given", exc_info=True)
        return goal or text

    def _answer_question_parts(parts: List[RequestPart], gateway: Any, model: Optional[str], text: str) -> str:
        if gateway is None or not parts:
            return ""
        questions = "\n".join(f"- {(p.goal or p.text).strip()}" for p in parts if (p.goal or p.text).strip())
        if not questions:
            return ""
        request = _conversation_request(
            "Answer these parts of the user's request directly and briefly. "
            "Do not mention this instruction.\n" + questions,
            model,
        )
        buffer: List[str] = []
        for chunk in gateway.generate_stream(request):
            delta = getattr(chunk, "content_delta", "") or ""
            if delta:
                buffer.append(delta)
        return "".join(buffer).strip()

    def _task_failed(detail: Dict[str, Any]) -> bool:
        state = str(detail.get("state") or detail.get("status") or "").lower()
        if detail.get("ok") is False:
            return True
        return state in {"failed", "error", "rejected", "blocked", "cancelled"}

    def _failure_note(summary: str) -> str:
        for prefix in ("Task could not complete: ", "Task failed: "):
            if summary.startswith(prefix):
                return summary[len(prefix):]
        return summary

    def _safe_failure_message(exc: Exception) -> str:
        detail = _redact(str(exc) or exc.__class__.__name__).strip()
        first_line = detail.splitlines()[0].strip() if detail else exc.__class__.__name__
        if len(first_line) > 300:
            first_line = first_line[:297] + "..."
        return f"That did not finish: {first_line}"

    def _record_and_finish(
        reply: str,
        *,
        session_id: str,
        emit: Any,
        reg: Any,
        brief: Optional[RequestBrief] = None,
        extra: Optional[Dict[str, Any]] = None,
        model_name: str = "supervisor",
    ) -> None:
        reg.record_message(session_id, role="agent", content=reply, model_name=model_name)
        try:
            from src.agent import conversation_memory
            from src.agent.context_window import prompt_token_budget

            rows = reg.get_session_history(session_id, limit=40) or []
            history = [
                {"role": row.role, "content": row.content, "timestamp": row.timestamp}
                for row in rows
            ]
            conversation_memory.update_memory(
                reg, session_id, history, prompt_token_budget()
            )
        except Exception:
            logger.debug("Rolling summary update failed", exc_info=True)
        payload: Dict[str, Any] = {"text": reply, "model": model_name}
        if brief is not None:
            payload["brief"] = describe_brief(brief)
        if extra:
            payload.update(extra)
        emit("done", payload)

    _DAILY_BRIEF_RE = re.compile(
        r"\b(what needs me today|daily brief(?:ing)?|morning brief|today'?s brief)\b",
        re.IGNORECASE,
    )

    def _collect_daily_brief() -> Dict[str, Any]:
        from pathlib import Path
        from src.manager.briefing import build_daily_brief
        from src.trust.taint import TaintTracker

        app = get_app()
        broker = _pick(app, "_tool_broker", "tool_broker")
        registered = set()
        if broker is not None and hasattr(broker, "list_tools"):
            try:
                listed = broker.list_tools()
                registered = set(listed.keys() if isinstance(listed, dict) else listed)
            except Exception:
                registered = set()

        taint = TaintTracker(user_messages="What needs me today?")
        mail_tool = "mcp.google_workspace.search_gmail_messages"
        events_tool = "mcp.google_workspace.get_events"
        unread_mail: Optional[List[str]] = None
        events_today: Optional[List[str]] = None

        if broker is not None and mail_tool in registered:
            try:
                res = broker.invoke(tool_name=mail_tool, args={"query": "is:unread"}, actor="web-user")
                raw = str(getattr(res, "output", "") or "")
                taint.record_result(mail_tool, raw)
                unread_mail = [line.strip()[:200] for line in raw.splitlines() if line.strip()][:8]
            except Exception:
                unread_mail = None

        if broker is not None and events_tool in registered:
            try:
                res = broker.invoke(tool_name=events_tool, args={}, actor="web-user")
                raw = str(getattr(res, "output", "") or "")
                taint.record_result(events_tool, raw)
                events_today = [line.strip()[:200] for line in raw.splitlines() if line.strip()][:8]
            except Exception:
                events_today = None

        google_enabled = mail_tool in registered or events_tool in registered

        downloads_dir = Path.home() / "Downloads"
        recent_downloads: Optional[List[str]] = None
        if downloads_dir.exists() and downloads_dir.is_dir():
            try:
                files = sorted(
                    (p for p in downloads_dir.iterdir() if p.is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                recent_downloads = [p.name for p in files[:8]]
            except OSError:
                recent_downloads = None
        brief = build_daily_brief(
            unread_mail=unread_mail,
            events_today=events_today,
            recent_downloads=recent_downloads,
        )
        md = brief.render_markdown()
        connector_notice = ""
        if not google_enabled:
            connector_notice = (
                "Google connector is disabled — mail and calendar were not checked."
            )
            md = f"{md}\n\n_{connector_notice}_"
        data = brief.model_dump()
        data["markdown"] = md
        data["google_connector_enabled"] = google_enabled
        data["tainted"] = taint.tainted
        data["untrusted_data"] = taint.tainted
        data["connector_notice"] = connector_notice
        return data

    @router.get("/api/brief/daily")
    def get_daily_brief(request: Request):
        check_token(request)
        return _collect_daily_brief()

    def _run_google_workspace_request(gw_request) -> str:
        """Run the deterministic read-only Google plan; never calls a model."""
        from src.agent import google_workspace as gw
        from src.trust.taint import TaintTracker

        app = get_app()
        broker = _pick(app, "_tool_broker", "tool_broker")
        registered = set()
        if broker is not None and hasattr(broker, "list_tools"):
            try:
                listed = broker.list_tools()
                registered = set(listed.keys() if isinstance(listed, dict) else listed)
            except Exception:
                registered = set()
        if broker is None or not any(
            name.startswith("mcp.google_workspace.") for name in registered
        ):
            _run_google_workspace_request.last_tainted = False
            return gw.not_connected_reply(gw_request)

        taint = TaintTracker(user_messages="Google Workspace read request")

        def _invoke(tool: str, args: Dict[str, Any]) -> str:
            full = f"mcp.google_workspace.{tool}"
            res = broker.invoke(tool_name=full, args=dict(args), actor="web-user")
            raw = str(getattr(res, "output", "") or "")
            taint.record_result(full, raw)
            return raw

        try:
            search_tool = gw.SEARCH_TOOLS[gw_request.service]
            search_args: Dict[str, Any]
            if gw_request.service == "gmail":
                search_args = {"query": gw_request.query}
            else:
                search_args = {"query": gw_request.query} if gw_request.query else {}
            search_output = _invoke(search_tool, search_args)
            read_outputs: List[str] = []
            for step in gw.plan_google_workspace_steps(gw_request, search_output):
                if f"mcp.google_workspace.{step.tool}" not in registered:
                    continue
                try:
                    read_outputs.append(_invoke(step.tool, step.args))
                except Exception:
                    logger.debug("google workspace read failed: %s", step.tool, exc_info=True)
            reply = gw.summarize_results(gw_request, search_output, read_outputs)
        except Exception as exc:
            logger.debug("google workspace request failed", exc_info=True)
            reply = f"{gw_request.label} read failed: {type(exc).__name__}. Try again, or press Connect in Settings."
        _run_google_workspace_request.last_tainted = taint.tainted
        return reply

    # -- Google Workspace connector status (read-only) -------------------

    @router.get("/api/connections/google_workspace")
    def google_workspace_status(request: Request):
        check_token(request)
        from src.agent import google_workspace as gw

        state = gw.connector_state()
        return {
            "state": state,
            "label": gw.STATE_LABELS[state],
            "read_only": True,
            "services": sorted(gw.SERVICE_LABELS.values()),
            "tool_count": len(gw.READ_ONLY_TOOLS),
        }

    @router.post("/api/connections/google_workspace/connect")
    def google_workspace_connect(request: Request):
        check_token(request)
        from src.agent import google_workspace as gw

        gw.enable_connector()
        state = gw.connector_state()
        detail = {
            "not_set_up": "Connector enabled.",
            "sign_in_needed": "Enabled. Start any Google read in chat and the browser sign-in opens.",
            "connected": "Connected. Mail, Calendar, Drive, Docs and Sheets are read-only.",
            "expired": "Saved Google token is expired; a read will re-open sign-in.",
        }[state]
        return {
            "state": state,
            "label": gw.STATE_LABELS[state],
            "detail": detail,
            "read_only": True,
            "services": sorted(gw.SERVICE_LABELS.values()),
            "tool_count": len(gw.READ_ONLY_TOOLS),
        }

    @router.post("/api/connections/google_workspace/disconnect")
    def google_workspace_disconnect(request: Request):
        check_token(request)
        from src.agent import google_workspace as gw

        gw.disable_connector()
        return {
            "state": "not_set_up",
            "label": gw.STATE_LABELS["not_set_up"],
            "detail": "Connector disabled. Saved Google tokens were not deleted.",
            "read_only": True,
            "services": sorted(gw.SERVICE_LABELS.values()),
            "tool_count": len(gw.READ_ONLY_TOOLS),
        }

    @router.post("/api/chat/stream")
    async def chat_stream(body: ChatBody, request: Request):
        check_token(request)
        reg, session, text = _prepare_chat(body)
        session_id = session.session_id

        if _DAILY_BRIEF_RE.search(text or ""):
            brief_data = await asyncio.to_thread(_collect_daily_brief)
            md = brief_data["markdown"]

            async def _brief_stream():
                yield _sse("token", {"text": md})
                yield _sse(
                    "done",
                    {
                        "session_id": session_id,
                        "intent": "daily_brief",
                        "ok": True,
                        "brief": brief_data,
                    },
                )

            return StreamingResponse(_brief_stream(), media_type="text/event-stream")

        # Google Workspace (read-only): a Gmail/Calendar/Drive/Docs/Sheets
        # question runs the connector tools in code. Mail and document text
        # stays untrusted (TaintTracker) and never reaches a model, local or
        # remote fallback, because the reply is composed in code.
        gw_reply = None
        try:
            from src.agent import google_workspace as gw
            from src.trust.taint import TaintTracker

            gw_request = gw.detect_google_workspace_request(text)
        except Exception:  # pragma: no cover - detection never breaks the turn
            logger.debug("google workspace detection failed", exc_info=True)
            gw_request = None
        if gw_request is not None:
            gw_reply = await asyncio.to_thread(_run_google_workspace_request, gw_request)
            reg.record_message(session_id, role="agent", content=gw_reply, model_name="sage")

            async def _google_workspace_stream():
                yield _sse("token", {"text": gw_reply})
                yield _sse(
                    "done",
                    {
                        "session_id": session_id,
                        "intent": "google_workspace",
                        "ok": True,
                        "tainted": getattr(_run_google_workspace_request, "last_tainted", False),
                        "text": gw_reply,
                    },
                )

            return StreamingResponse(_google_workspace_stream(), media_type="text/event-stream")

        # A play request is searched once, here, with yt-dlp (search only), and
        # becomes a single "open this watch URL" action. It never becomes a
        # screen, snapshot or window-control job.
        play = None
        try:
            play = await asyncio.to_thread(resolve_play_request, text)
        except Exception:  # pragma: no cover - resolution never breaks the turn
            logger.debug("play resolution failed", exc_info=True)
        if play is not None:
            if not play.ok:
                raise HTTPException(status_code=422, detail=play.error)
            text = play_instruction(play)
        # "now give this in word doc": resolve "this" to the previous answer and
        # route a deterministic make_<format> step (document_json built in code).
        try:
            from src.agent.document_request import goal_for, previous_answer, resolve_document_request

            doc_request = resolve_document_request(text, previous_answer(_history_before(session_id, text)))
        except Exception:
            logger.debug("document request resolution failed", exc_info=True)
            doc_request = None
        doc_turn = False
        if doc_request is not None:
            if not doc_request.ok:
                reply = doc_request.question
                reg.record_message(session_id, role="agent", content=reply, model_name="sage")

                async def _ask_document_stream():
                    yield _sse("token", {"text": reply})
                    yield _sse("done", {"session_id": session_id, "intent": "question", "ok": True, "text": reply})

                return StreamingResponse(_ask_document_stream(), media_type="text/event-stream")
            text = goal_for(doc_request)
            doc_turn = True
        long_request = None
        if not doc_turn and play is None:
            try:
                from src.agent.long_writing import parse_long_writing_request

                long_request = parse_long_writing_request(text)
            except Exception:
                logger.debug("long writing resolution failed", exc_info=True)
                long_request = None
        cancel = threading.Event()
        with _cancel_lock:
            _cancel_flags.setdefault(session_id, []).append(cancel)

        intent = _classify(text)
        # Provisional understanding (no model call) decides the time budget
        # before the stream starts. The full, model-refined brief is built in
        # the worker and may route differently, but never with less time.
        try:
            provisional = build_brief(
                text,
                history=_history_before(session_id, text),
                tool_names=_tool_names(),
                allow_model=False,
                has_attachments=bool(body.attachments),
            )
        except Exception:
            logger.debug("Provisional understanding failed", exc_info=True)
            provisional = None
        use_task = (
            body.mode == "task"
            or intent in ACTIONABLE_INTENTS
            or bool(
                provisional
                and any(p.actionable and p.available is not False for p in provisional.parts)
            )
        )

        # Desktop-control goals run in their own lane so a long desktop run does
        # not block ordinary chat; the gateway's one-model-call gate still keeps
        # two model calls from overlapping across lanes.
        lane = "model"
        try:
            from src.manager.supervisor import Supervisor

            if Supervisor._is_desktop_control_goal(text) or (
                provisional is not None
                and any(Supervisor._is_desktop_control_goal(p.text or "") for p in provisional.parts)
            ):
                lane = "desktop"
        except Exception:
            logger.debug("lane selection failed", exc_info=True)

        # When the task service is running, every chat turn becomes one persisted
        # task: a second request waits in the session queue instead of starting a
        # second model call, and the UI can show it after a reload.
        task_service = _pick(get_app(), "_task_service", "task_service")
        loop = asyncio.get_running_loop()
        # An asyncio queue fed from the worker thread. Blocking on the queue with
        # asyncio.to_thread leaked the worker on every keep-alive timeout (it kept
        # the item it later pulled), which silently dropped events and, once the
        # shared executor was exhausted, stalled every other request.
        out: "asyncio.Queue" = asyncio.Queue()
        last_event = [time.monotonic()]
        ctx_holder: Dict[str, Any] = {"ctx": None}

        def emit(kind: str, payload: Any) -> None:
            last_event[0] = time.monotonic()
            ctx = ctx_holder["ctx"]
            if ctx is not None:
                try:
                    if kind == "status":
                        step = payload.get("step")
                        if step:
                            ctx.set_step(f"Working on step {step} of {payload.get('of') or '?'}.")
                        elif payload.get("phase") in ("generating", "executing"):
                            ctx.set_step("Working on your request.")
                    elif kind == "approval":
                        ctx.set_waiting_approval(payload)
                    elif kind == "done":
                        ctx.set_result(summary=payload.get("text"))
                except Exception:
                    logger.debug("task progress update failed", exc_info=True)
            loop.call_soon_threadsafe(out.put_nowait, (kind, payload))

        def _run_long_writing(gateway: Any) -> None:
            """Write a long passage in sections, save it, then open the saved file."""
            from src.agent.long_writing import line_count, open_goal, save_passage, write_passage

            if gateway is None:
                _record_and_finish(
                    "The local model is unavailable, so nothing was written.",
                    session_id=session_id,
                    emit=emit,
                    reg=reg,
                )
                return

            def on_section(section: int, total: int) -> Optional[bool]:
                if cancel.is_set():
                    return False
                emit(
                    "status",
                    {
                        "phase": "writing",
                        "intent": "actionable_task",
                        "label": f"Writing section {section} of {total}",
                    },
                )
                return True

            emit("status", {"phase": "writing", "intent": "actionable_task", "label": "Writing"})
            model = body.model
            result = write_passage(
                gateway,
                long_request,
                model_alias=model if model in _MODEL_ALIASES else None,
                model_id=model if model and model not in _MODEL_ALIASES else None,
                on_section=on_section,
            )
            if result.stopped or cancel.is_set():
                emit("error", {"message": "Stopped."})
                return
            if result.line_count == 0:
                _record_and_finish(
                    "The model returned no text, so nothing was saved. Try again.",
                    session_id=session_id,
                    emit=emit,
                    reg=reg,
                )
                return
            path = save_passage(result.text, long_request.topic)
            saved = line_count(path)
            if saved >= long_request.lines:
                note = f"Saved {saved} lines to {path}"
            else:
                note = (
                    f"Saved {saved} lines to {path} — fewer than the {long_request.lines} "
                    "lines you asked for."
                )
            approvals: List[Dict[str, Any]] = []
            task_ids: List[str] = []
            failures: List[str] = []
            open_summary = ""
            if long_request.open_with:
                emit(
                    "status",
                    {
                        "phase": "executing",
                        "intent": "actionable_task",
                        "step": 1,
                        "of": 1,
                        "label": "Opening the file",
                    },
                )
                detail = _run_task(open_goal(path, long_request.open_with), session_id)
                if detail.get("task_id"):
                    task_ids.append(str(detail.get("task_id")))
                approval_payload = None
                if str(detail.get("state") or "") == "AWAITING_APPROVAL":
                    approval_payload = pending_approval_for_task(get_app(), detail.get("task_id"))
                if approval_payload is None:
                    approval_payload = pending_desktop_control_approval(get_app())
                summary = _summarize_task(detail, approval_payload)
                if approval_payload is not None:
                    approvals.append(approval_payload)
                    open_summary = "Opening the file needs your approval."
                    emit("status", {"phase": "waiting_approval", "intent": "actionable_task"})
                    emit("approval", approval_payload)
                elif _task_failed(detail):
                    failures.append(_failure_note(summary))
                else:
                    open_summary = summary
            reply = note
            if open_summary:
                reply += "\n\n" + open_summary
            if failures:
                reply += "\n\n" + "\n".join(failures)
            _record_and_finish(
                reply,
                session_id=session_id,
                emit=emit,
                reg=reg,
                extra={
                    "task_id": task_ids[0] if task_ids else None,
                    "task_ids": task_ids,
                    "approval": approvals[0] if approvals else None,
                    "approvals": approvals,
                    "parts": [],
                },
            )

        async def event_stream():
            model_used = "balanced"

            def worker() -> None:
                nonlocal model_used
                try:
                    gateway = _pick(get_app(), "model_gateway", "_model_gateway")
                    if long_request is not None:
                        _run_long_writing(gateway)
                        return
                    history = _history_before(session_id, text)
                    brief = build_brief(
                        text,
                        history=history,
                        refiner=_make_refiner(gateway, body.model),
                        tool_names=_tool_names(),
                        model_available=gateway is not None,
                        has_attachments=bool(body.attachments),
                    )
                    # A small refiner model sometimes downgrades a clear create
                    # request ("make a pdf ...") into plain conversation, and
                    # the chat model then refuses instead of calling the tool.
                    # When the deterministic brief found an available action
                    # and the model offered no question of its own, keep it.
                    if (
                        provisional is not None
                        and not any(p.actionable for p in brief.parts)
                        and not brief.question
                        and not any(
                            p.category in (PartCategory.QUESTION, PartCategory.LOOKUP)
                            for p in brief.parts
                        )
                        and any(p.actionable and p.available is not False for p in provisional.parts)
                    ):
                        brief = provisional
                    emit("brief", describe_brief(brief))

                    if cancel.is_set():
                        emit("error", {"message": "Stopped."})
                        return

                    # One essential detail missing: ask exactly one question and
                    # run nothing. The next turn carries the user's answer.
                    if brief.question:
                        _record_and_finish(
                            brief.question,
                            session_id=session_id,
                            emit=emit,
                            reg=reg,
                            brief=brief,
                            extra={"question": True},
                            model_name="sage",
                        )
                        return

                    question_parts = [
                        p
                        for p in brief.parts
                        if p.category is PartCategory.QUESTION and p.available is not False
                    ]
                    unsupported = list(brief.unsupported_parts)
                    actions = [p for p in brief.parts if p.actionable and p.available is not False]

                    # Conversation only: keep the streaming answer path.
                    if not actions and not unsupported:
                        if gateway is None:
                            raise RuntimeError("Model gateway is unavailable.")
                        model_request = _conversation_request(text, body.model, session.session_id)
                        buffer: List[str] = []
                        emit("status", {"phase": "generating", "intent": intent})
                        for chunk in gateway.generate_stream(model_request):
                            if cancel.is_set():
                                break
                            delta = getattr(chunk, "content_delta", "") or ""
                            used = getattr(chunk, "model_id", None)
                            if used:
                                model_used = used
                            if delta:
                                buffer.append(delta)
                                emit("token", {"text": delta})
                        reply = "".join(buffer).strip()
                        if cancel.is_set() and not reply:
                            emit("error", {"message": "Stopped."})
                            return
                        if not reply:
                            reply = (
                                "The local model returned an empty answer. Try rephrasing, "
                                "or open Advanced to check the model."
                            )
                            _record_and_finish(
                                reply, session_id=session_id, emit=emit, reg=reg,
                                brief=brief, model_name="sage",
                            )
                            return
                        _record_and_finish(
                            reply, session_id=session_id, emit=emit, reg=reg,
                            brief=brief, model_name=model_used,
                        )
                        return

                    emit("status", {"phase": "executing", "intent": "actionable_task"})
                    completed: List[str] = []
                    failures: List[str] = []
                    approval_payload: Optional[Dict[str, Any]] = None
                    approvals: List[Dict[str, Any]] = []
                    task_ids: List[str] = []
                    limited = actions[:1] if doc_turn else actions[:4]

                    # A creation part with no file or send target is content for
                    # the chat, not a supervisor goal; the model writes it here.
                    # Match a bare "pdf"/"docx" word as well as ".pdf": users
                    # say "make a pdf", not "make a .pdf".
                    content_parts = [
                        p for p in limited
                        if p.category is PartCategory.CREATE and not re.search(
                            r"\b(file|save|export|path|folder)\b|\."
                            r"(?:md|txt|csv|json|html|py|js|ts|docx?|xlsx?|pptx?|pdf)\b"
                            r"|\b(?:md|txt|csv|json|html|py|js|ts|docx?|xlsx?|pptx?|pdf)\b",
                            (p.goal or p.text).lower(),
                        )
                    ]
                    if len(content_parts) == len(limited) and content_parts and gateway is not None:
                        emit("status", {"phase": "answering", "intent": intent})
                        answer = _answer_question_parts(content_parts, gateway, body.model, text)
                        _record_and_finish(
                            answer or "I drafted that, but the model returned nothing. Ask me again.",
                            session_id=session_id,
                            emit=emit,
                            reg=reg,
                            brief=brief,
                            model_name=model_used,
                        )
                        return

                    for index, part in enumerate(limited):
                        if cancel.is_set():
                            break
                        # A resolved play turn is already its final one-step goal:
                        # neither a follow-up anchor nor a re-planned part may
                        # rewrite the watch URL action.
                        if play is not None or doc_turn:
                            goal = text
                        elif len(limited) == 1:
                            goal = _resolve_action_goal(part, text, session_id, history)
                        else:
                            goal = part.goal or part.text
                        emit(
                            "status",
                            {
                                "phase": "executing",
                                "intent": "actionable_task",
                                "step": index + 1,
                                "of": len(limited),
                                "label": part.category.value,
                            },
                        )
                        detail = _run_task(goal, session_id)
                        if detail.get("task_id"):
                            task_ids.append(str(detail.get("task_id")))
                        approval_payload = None
                        if str(detail.get("state") or "") == "AWAITING_APPROVAL":
                            approval_payload = pending_approval_for_task(
                                get_app(), detail.get("task_id")
                            )
                        if approval_payload is None:
                            approval_payload = pending_desktop_control_approval(get_app())
                        summary = _summarize_task(detail, approval_payload)
                        if approval_payload is not None:
                            # Every part of the turn gets its own approval card;
                            # the turn is not stopped at the first one.
                            approvals.append(approval_payload)
                            if not completed or completed[-1] != summary:
                                completed.append(summary)
                            emit("status", {"phase": "waiting_approval", "intent": "actionable_task"})
                            emit("approval", approval_payload)
                            continue
                        if _task_failed(detail):
                            failures.append(_failure_note(summary))
                        else:
                            completed.append(summary)

                    if cancel.is_set():
                        emit("error", {"message": "Stopped."})
                        return

                    answer = ""
                    if question_parts and not approvals and gateway is not None:
                        emit("status", {"phase": "answering", "intent": intent})
                        answer = _answer_question_parts(question_parts, gateway, body.model, text)

                    reply = compose_reply(
                        ([answer] if answer else []) + completed,
                        assumptions=brief.assumptions,
                        failures=failures,
                        unanswered=[unsupported_message(p) for p in unsupported],
                    )
                    _record_and_finish(
                        reply,
                        session_id=session_id,
                        emit=emit,
                        reg=reg,
                        brief=brief,
                        extra={
                            "task_id": task_ids[0] if task_ids else None,
                            "task_ids": task_ids,
                            "approval": approvals[0] if approvals else approval_payload,
                            "approvals": approvals,
                            "parts": len(brief.parts),
                        },
                        model_name="supervisor",
                    )
                except Exception as exc:
                    logger.exception("Chat stream failed")
                    emit("error", {"message": _safe_failure_message(exc)})
                finally:
                    with _cancel_lock:
                        flags = _cancel_flags.get(session_id)
                        if flags is not None:
                            try:
                                flags.remove(cancel)
                            except ValueError:
                                pass
                            if not flags:
                                _cancel_flags.pop(session_id, None)

            task_id: Optional[str] = None
            if task_service is not None:
                def run_in_task(ctx: Any) -> None:
                    ctx_holder["ctx"] = ctx
                    emit("status", {"phase": "running", "task_id": ctx.task_id})
                    try:
                        worker()
                    finally:
                        ctx_holder["ctx"] = None

                try:
                    payload = task_service.submit(
                        source="chat",
                        text=text,
                        runner=run_in_task,
                        session_id=session_id,
                        lane=lane,
                        cancel_event=cancel,
                    )
                    task_id = payload["id"]
                    out.put_nowait(("task", payload))
                except Exception:
                    logger.exception("Task submit failed; running the turn inline")
                    task_id = None
            if task_id is None:
                threading.Thread(target=worker, name="sage-chat-stream", daemon=True).start()

            yield _sse("session", {"session_id": session_id, "agent_id": session.agent_id, "title": session.title})
            started = time.monotonic()
            turn_budget = CHAT_TASK_BUDGET_SECONDS if use_task else CHAT_TURN_BUDGET_SECONDS
            stall_budget = CHAT_TASK_STALL_SECONDS if use_task else CHAT_TURN_STALL_SECONDS
            while True:
                if cancel.is_set():
                    yield _sse("error", {"message": "Stopped."})
                    break
                try:
                    kind, payload = await asyncio.wait_for(out.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        cancel.set()
                        if task_service is not None and task_id:
                            try:
                                task_service.cancel(task_id)
                            except Exception:
                                logger.debug("task cancel on disconnect failed", exc_info=True)
                        break
                    if task_service is not None and task_id:
                        try:
                            current = task_service.get(task_id)
                        except Exception:
                            current = None
                        if current is not None and current.get("state") == "queued":
                            # Waiting in the lane queue is not a silent model: keep the
                            # stream open and show the user their place in line.
                            last_event[0] = time.monotonic()
                            elapsed = time.monotonic() - started
                            if int(elapsed) % 5 == 0:
                                yield _sse(
                                    "status",
                                    {
                                        "phase": "queued",
                                        "task_id": task_id,
                                        "queue_position": current.get("queue_position"),
                                        "elapsed": int(elapsed),
                                    },
                                )
                            yield ": keep-alive\n\n"
                            continue
                    elapsed = time.monotonic() - started
                    silent_for = time.monotonic() - last_event[0]
                    if silent_for > stall_budget or elapsed > turn_budget:
                        cancel.set()
                        if task_service is not None and task_id:
                            try:
                                task_service.cancel(task_id)
                            except Exception:
                                logger.debug("task cancel on timeout failed", exc_info=True)
                        if use_task:
                            reason = (
                                f"This task ran for over {int(turn_budget)} seconds without finishing, "
                                "so I stopped waiting for it."
                            )
                        else:
                            reason = (
                                f"The model did not answer within {int(stall_budget)} seconds, "
                                "so I stopped waiting. Try again, or press Stop."
                            )
                        yield _sse("error", {"message": reason})
                        break
                    if int(elapsed) % 5 == 0:
                        yield _sse("status", {"phase": "executing" if use_task else "generating", "elapsed": int(elapsed)})
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(kind, payload)
                if kind in ("done", "error"):
                    break
            yield _sse("end", {"session_id": session_id})

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
        )

    @router.post("/api/chat/{session_id}/cancel")
    async def cancel_chat(session_id: str, request: Request):
        check_token(request)
        with _cancel_lock:
            flags = list(_cancel_flags.get(session_id, ()))
        for flag in flags:
            flag.set()
        cancelled: List[str] = []
        service = _pick(get_app(), "_task_service", "task_service")
        if service is not None:
            try:
                for task in service.list(session_id=session_id, active_only=True):
                    if service.cancel(task["id"]) is not None:
                        cancelled.append(task["id"])
            except Exception:
                logger.debug("task cancel failed", exc_info=True)
        worker = _pick(get_app(), "_desktop_control_worker", "desktop_control_worker")
        stopped_desktop = False
        if worker is not None and getattr(worker, "busy", False):
            try:
                await asyncio.to_thread(worker.stop)
                stopped_desktop = True
            except Exception:
                logger.debug("desktop control stop failed", exc_info=True)
        if not flags and not cancelled and not stopped_desktop:
            return {"status": "idle"}
        return {"status": "cancelling", "tasks": cancelled}

    # -------------------------------------------------------------- tasks

    def _task_service_or_503():
        service = _pick(get_app(), "_task_service", "task_service")
        if service is None:
            raise HTTPException(status_code=503, detail="Task service is not available.")
        return service

    @router.get("/api/requests")
    async def list_tasks(
        request: Request,
        session_id: Optional[str] = None,
        active_only: bool = False,
        limit: int = 50,
    ):
        check_token(request)
        service = _task_service_or_503()
        return {
            "tasks": service.list(
                session_id=session_id,
                active_only=active_only,
                limit=max(1, min(int(limit), 200)),
            )
        }

    @router.get("/api/requests/{task_id}")
    async def get_task(task_id: str, request: Request):
        check_token(request)
        service = _task_service_or_503()
        record = service.get(task_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Task not found.")
        return record

    @router.post("/api/requests/{task_id}/cancel")
    async def cancel_task(task_id: str, request: Request):
        check_token(request)
        service = _task_service_or_503()
        record = service.cancel(task_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Task not found.")
        return record

    # ------------------------------------------------------------- status

    @router.get("/api/status/detail")
    async def status_detail(request: Request):
        check_token(request)
        app = get_app()
        from src.models.discovery import discover_all_models

        gateway = _pick(app, "model_gateway", "_model_gateway")
        models: List[Dict[str, Any]] = []
        try:
            models = discover_all_models(gateway)
        except Exception:
            logger.debug("discovery failed", exc_info=True)
        ollama_models = [m for m in models if m.get("provider_id") == "ollama" and m.get("status") == "READY"]
        local_models = [m for m in models if m.get("provider_type") == "local" and m.get("status") == "READY"]
        reg = _pick(app, "agent_registry", "_agent_registry")
        agents = []
        try:
            agents = _dump(reg.list_agents()) if reg else []
        except Exception:
            logger.debug("agent listing failed", exc_info=True)
        mcp = []
        mcp_fn = getattr(app, "mcp_status", None)
        if callable(mcp_fn):
            try:
                mcp = _dump(mcp_fn())
            except Exception:
                logger.debug("mcp_status failed", exc_info=True)
        pending = 0
        store = _pick(app, "approval_store", "_approval_store")
        if store is not None:
            try:
                pending = len(store.list_pending())
            except Exception:
                logger.debug("approval listing failed", exc_info=True)
        return {
            "runtime": "running" if getattr(app, "is_running", False) else "stopped",
            "backend": "ok",
            "ollama": "ok" if ollama_models else "offline",
            "active_model": (ollama_models or local_models)[0].get("model_id") if (ollama_models or local_models) else "unavailable",
            "models_ready": len(local_models),
            "agents": agents,
            "agent_count": len(agents),
            "external_integrations": mcp,
            "pending_approvals": pending,
            "checked_at": _iso_now(),
        }

    # ------------------------------------------------------------------
    # Connections - WhatsApp (real bridge state, never simulated as "connected")
    # ------------------------------------------------------------------
    def _whatsapp_manager() -> Any:
        from src.runtime import _default_runtime_db_path
        from src.ui.whatsapp_connections import WhatsAppConnectionManager

        app = get_app()
        manager = getattr(app, "_whatsapp_connection_manager", None)
        if manager is None:
            manager = WhatsAppConnectionManager(
                Path(__file__).resolve().parents[2], _default_runtime_db_path()
            )
            # One manager per app keeps the runtime child's state across requests.
            setattr(app, "_whatsapp_connection_manager", manager)
            atexit.register(manager.stop_all)
        return manager

    @router.get("/api/connections/whatsapp")
    def whatsapp_connection_status() -> Dict[str, Any]:
        try:
            return _whatsapp_manager().status()
        except Exception as exc:
            logger.exception("whatsapp status failed")
            return {"state": "error", "detail": _redact(str(exc)), "contacts": []}

    @router.post("/api/connections/whatsapp/connect")
    def whatsapp_connection_connect() -> Dict[str, Any]:
        try:
            return _whatsapp_manager().connect()
        except Exception as exc:
            return {"state": "error", "detail": _redact(str(exc)), "contacts": []}

    @router.post("/api/connections/whatsapp/disconnect")
    def whatsapp_connection_disconnect() -> Dict[str, Any]:
        try:
            return _whatsapp_manager().disconnect()
        except Exception as exc:
            return {"state": "error", "detail": _redact(str(exc)), "contacts": []}

    @router.post("/api/connections/whatsapp/logout")
    def whatsapp_connection_logout() -> Dict[str, Any]:
        try:
            return _whatsapp_manager().logout()
        except Exception as exc:
            return {"state": "error", "detail": _redact(str(exc)), "contacts": []}

    @router.post("/api/connections/whatsapp/simulation")
    def whatsapp_connection_simulation(body: WhatsAppSimulationBody) -> Dict[str, Any]:
        try:
            return _whatsapp_manager().set_simulation(body.enabled)
        except Exception as exc:
            return {"state": "error", "detail": _redact(str(exc)), "contacts": []}

    @router.post("/api/connections/whatsapp/owner")
    def whatsapp_connection_owner(body: WhatsAppOwnerBody) -> Dict[str, Any]:
        try:
            return _whatsapp_manager().set_owner_number(body.number)
        except Exception as exc:
            return {"state": "error", "detail": _redact(str(exc)), "contacts": []}

    @router.get("/api/connections/browseros")
    def browseros_connection_status() -> Dict[str, Any]:
        from src.mcp.browseros import BrowserOSMCPClient, register_browseros_tools

        client = BrowserOSMCPClient()
        res = client.connect()
        if res.get("state") == "connected":
            app = get_app()
            broker = getattr(app, "_tool_broker", getattr(app, "tool_broker", None))
            if broker is not None:
                register_browseros_tools(broker, client)
        return res

    return router
