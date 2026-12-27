"""SAGE UI — FastAPI WebSocket Server.

Endpoints:
    GET  /                      — Serve UI HTML
    WS   /ws                    — Live event stream
    POST /api/chat              — Send message to Friday
    GET  /api/tasks             — List recent tasks (from StateStore)
    GET  /api/task/{id}         — Task detail + steps
    POST /api/task              — Submit a new task to Supervisor
    POST /api/task/{id}/cancel  — Cancel running task
    GET  /api/approvals         — List pending approvals
    POST /api/approval/{id}/approve — Approve (via TrustCore)
    POST /api/approval/{id}/reject  — Reject (via TrustCore)
    GET  /api/status            — System health snapshot

Security:
    - Localhost-only binding (host=127.0.0.1).
    - Simple session token validated on every request (shared secret in env/config).
    - Approval decisions always go through ApprovalStore — never accepted from frontend claims.
    - Sensitive fields (tokens, keys) are never emitted in events or API responses.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src.ui.events import EventType, ExecutionEvent, get_event_bus
from src.ui.routes import build_router, _artifacts_root, _file_card
from src.ui.desktop_control_routes import build_router as build_desktop_control_router

logger = logging.getLogger(__name__)


def _state_value(obj: Any) -> str:
    """Return an enum's value or the plain string of a state field."""
    value = getattr(obj, "value", obj)
    return value if isinstance(value, str) else str(value or "")


_FILE_TOOLS = (
    "generate_file", "generate", "make_pdf", "make_docx", "make_xlsx", "make_markdown", "make_csv",
)


def audit_task_outcome(task_id: str) -> Dict[str, Any]:
    """Check a finished task against what its steps actually did.

    A task state of COMPLETED only says the loop ended; it does not prove the
    file exists or that a denied step was replaced. This reads the steps back:

    - any FAILED / DENIED / CANCELLED step is a problem, named plainly;
    - any file a generate_file step claims to have written must exist and be
      non-empty, otherwise that is reported instead of a success.

    - a step with no outcome, or a COMPLETED step with no result at all, was not
      checked and is reported as a problem;
    - a completed local-file open says "opened the link", never "playing",
      because playback was not checked.

    Returns ``{"problems": [...], "done": [...], "files": [...], "cards": [...]}``
    with human-readable strings.
    """
    problems: List[str] = []
    done: List[str] = []
    files: List[str] = []
    cards: List[Dict[str, Any]] = []
    empty = {"problems": [], "done": [], "files": [], "cards": []}
    try:
        sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
        store = getattr(_sage_app, "_state_store", getattr(sup, "_store", None))
        if store is None:
            return empty
        steps = store.list_task_steps(task_id)
    except Exception:
        logger.debug("Could not audit task %s", task_id, exc_info=True)
        return empty
    steps = list(steps or [])
    if not steps:
        problems.append("no step recorded an outcome.")
    root = _artifacts_root().resolve()
    for step in steps:
        state = _state_value(getattr(step, "state", ""))
        tool = str(getattr(step, "tool_name", "") or "")
        summary = str(getattr(step, "result_summary", "") or "").strip()
        index = getattr(step, "step_index", "?")
        if state in ("FAILED", "DENIED", "CANCELLED", "PENDING", "RUNNING", "SKIPPED"):
            label = tool or str(getattr(step, "action_name", "") or "a step")
            detail = f" ({summary})" if summary else ""
            problems.append(f"step {index} {label} did not run{detail}.")
            continue
        if state == "COMPLETED" and tool in _FILE_TOOLS:
            payload: Dict[str, Any] = {}
            try:
                parsed = json.loads(summary) if summary else None
                if isinstance(parsed, dict):
                    payload = parsed
            except ValueError:
                payload = {}
            args = getattr(step, "arguments", None)
            if not isinstance(args, dict):
                args = {}
            raw_path = payload.get("path") or args.get("path") or args.get("filename") \
                or args.get("output_path") or args.get("target_path")
            if not (isinstance(raw_path, str) and raw_path.strip()):
                problems.append(f"step {index} {tool} finished without reporting a result.")
                continue
            candidate = Path(raw_path.strip())
            if not candidate.is_absolute():
                candidate = root / candidate.name
            candidate = candidate.resolve()
            try:
                candidate.relative_to(root)
                inside = True
            except ValueError:
                inside = False
            if inside and candidate.is_file() and candidate.stat().st_size > 0:
                if candidate.name not in files:
                    files.append(candidate.name)
                    cards.append({
                        "name": candidate.name,
                        "path": str(candidate),
                        "type": candidate.suffix.lstrip(".").lower() or "file",
                        "size_bytes": candidate.stat().st_size,
                        "verified": True,
                        "download_url": str(
                            payload.get("download_url")
                            or f"/api/artifacts/download?name={candidate.name}"
                        ),
                    })
            else:
                problems.append(f"the file {candidate.name} was reported created but is missing or empty.")
            continue
        if state == "COMPLETED":
            line = _plain_step_outcome(step, tool, summary, index, problems)
            if line:
                done.append(line)
            continue
        if state != "AWAITING_APPROVAL":
            problems.append(f"step {index} {tool or 'a step'} has no recorded outcome.")
    return {"problems": problems, "done": done, "files": files, "cards": cards}


def _completion_message(audit: Dict[str, Any]) -> str:
    """Say completed only when every step succeeded and its result was checked."""
    done = list(audit.get("done") or [])
    problems = list(audit.get("problems") or [])
    files = list(audit.get("files") or [])
    cards = list(audit.get("cards") or [])
    if problems:
        parts = []
        parts.append("Done: " + "; ".join(done) + "." if done else "Nothing was completed.")
        parts.append("What failed: " + " ".join(problems))
        text = "Approved, but the task did not finish cleanly. " + " ".join(parts)
        if cards:
            text += "\n\n" + _file_card(cards)
        return text
    joined = "; ".join(done)
    done_text = (" " + joined[:1].upper() + joined[1:] + ".") if joined else ""
    if cards:
        return "Approved and finished." + done_text + " Created " + ", ".join(files) + ".\n\n" + _file_card(cards)
    if files:
        return "Approved and finished." + done_text + " Created " + ", ".join(files) + " — it is on the files card above."
    return "Approved and finished." + done_text


_LOCAL_OPEN_TOOL = "windows.open_local_file"


def _plain_step_outcome(step: Any, tool: str, summary: str, index: Any, problems: List[str]) -> str:
    """One plain line saying what a completed step did, or a problem when nothing was recorded."""
    args = getattr(step, "arguments", None)
    if not isinstance(args, dict):
        args = {}
    if tool == _LOCAL_OPEN_TOOL:
        path = str(args.get("path") or "").strip()
        if not path:
            match = re.search(r"https?://\S+", summary)
            path = match.group(0) if match else ""
        if path.lower().startswith(("http://", "https://")):
            return f"opened the link {path}"
        if path:
            return f"opened {Path(path).name or path}"
        if summary:
            return f"opened {summary.splitlines()[0][:120]}"
        problems.append(f"step {index} {tool} finished without reporting a result.")
        return ""
    if summary:
        return summary.splitlines()[0][:200]
    problems.append(f"step {index} {tool or 'a step'} finished without reporting a result.")
    return ""

# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str
    user_id: str = "ui-user"
    conversation_id: str = "ui-session"


class TaskRequest(BaseModel):
    title: str
    goal: Optional[str] = None


class ApprovalDecision(BaseModel):
    actor: str = "ui-user"


class RejectionDecision(BaseModel):
    actor: str = "ui-user"
    reason: str = ""


# ---------------------------------------------------------------------------
# App and shared state (injected by create_app)
# ---------------------------------------------------------------------------

app: Optional[FastAPI] = None
_sage_app: Any = None   # SageApplication instance
_session_token: str = ""


def create_app(sage_application: Any, session_token: Optional[str] = None) -> FastAPI:
    """Create and configure the FastAPI app bound to a live SageApplication.

    Args:
        sage_application: Running SageApplication instance.
        session_token: Optional pre-shared token; generated if None.
    """
    global app, _sage_app, _session_token

    _sage_app = sage_application
    _session_token = session_token or os.environ.get("SAGE_UI_TOKEN") or secrets.token_urlsafe(32)
    logger.info("SAGE UI session token minted (%d chars); never logged", len(_session_token))

    app = FastAPI(title="SAGE Workstation", docs_url=None, redoc_url=None)

    static_dir = Path(__file__).parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # Built React workstation bundle (web/dist), served from the same origin.
    web_dist = Path(
        os.environ.get("SAGE_WEB_DIST") or (Path(__file__).resolve().parents[2] / "web" / "dist")
    )
    if (web_dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(web_dist / "assets")), name="assets")

    @app.get("/favicon.svg", include_in_schema=False)
    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        """Public brand mark: the browser asks for it on every load, so it is not gated by the token."""
        icon = web_dist / "favicon.svg"
        if icon.is_file():
            return FileResponse(
                str(icon),
                media_type="image/svg+xml",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return Response(status_code=204)

    # -----------------------------------------------------------------------
    # Authentication helper
    # -----------------------------------------------------------------------

    _LOCAL_ORIGINS = {"127.0.0.1", "localhost", "[::1]", "::1"}

    def _reject_foreign_origin(request: Request) -> None:
        """Refuse state-changing requests that a third-party web page initiated.

        Browsers always send Origin on cross-origin writes; a page that is not the
        SAGE UI must never be able to drive the local agent, even with the token.
        """
        origin = request.headers.get("origin")
        if not origin:
            return
        scheme, _, rest = origin.partition("://")
        host = rest.split("/")[0].split(":")[0] if not rest.startswith("[") else rest.split("]")[0] + "]"
        if scheme in ("http", "https") and host in _LOCAL_ORIGINS:
            return
        raise HTTPException(status_code=403, detail="Cross-origin requests are not allowed.")

    def _check_auth(request: Request) -> None:
        """Validate session token from header or query param."""
        _reject_foreign_origin(request)
        token = request.headers.get("X-SAGE-Token") or request.query_params.get("token")
        if token != _session_token:
            raise HTTPException(status_code=401, detail="Unauthorized")

    # -----------------------------------------------------------------------
    # UI
    # -----------------------------------------------------------------------

    def _workstation_html(token: str) -> Optional[HTMLResponse]:
        """Serve the built React bundle with the session token injected."""
        index = web_dist / "index.html"
        if not index.is_file():
            return None
        html = index.read_text(encoding="utf-8")
        injected = (
            "<script>window.__SAGE_TOKEN__="
            + json.dumps(token)
            + ";</script></head>"
        )
        if "</head>" in html:
            html = html.replace("</head>", injected, 1)
        else:  # pragma: no cover - bundle always has a head
            html = injected + html
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/", response_class=HTMLResponse)
    async def serve_ui(request: Request, token: str = Query(default="")):
        # The page is served on loopback without putting the token in the address
        # bar; it is injected into the HTML, and every /api call still needs the
        # token (a foreign origin cannot read this body — no CORS).
        if token and token != _session_token:
            raise HTTPException(status_code=401, detail="Unauthorized")
        bundle = _workstation_html(_session_token)
        if bundle is not None:
            return bundle
        index = Path(__file__).parent / "static" / "index.html"
        if index.exists():
            return FileResponse(str(index))
        return HTMLResponse("<h1>SAGE UI static files missing.</h1>", status_code=500)

    # -----------------------------------------------------------------------
    # Server-Sent Events (SSE) live event stream (100% offline & standard HTTP)
    # -----------------------------------------------------------------------

    @app.get("/api/events")
    async def sse_events_endpoint(request: Request, token: str = Query(default="")):
        if token != _session_token:
            raise HTTPException(status_code=401, detail="Unauthorized")

        bus = get_event_bus()
        q = bus.subscribe()

        async def event_generator():
            init_ev = ExecutionEvent(
                event_type=EventType.RUNTIME_STARTED,
                message="SAGE UI connected",
                component="ui",
                status="connected",
            ).to_dict()
            yield f"data: {json.dumps(init_ev)}\n\n"

            import asyncio
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = q.get_nowait()
                        yield f"data: {json.dumps(payload)}\n\n"
                    except Exception:
                        await asyncio.sleep(0.05)
            except Exception:
                pass
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # -----------------------------------------------------------------------
    # WebSocket live event stream (optional fallback if websockets installed)
    # -----------------------------------------------------------------------

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket, token: str = Query(default="")):
        if token != _session_token:
            await ws.close(code=4001)
            return

        await ws.accept()
        bus = get_event_bus()
        q = bus.subscribe()

        # Emit a "connected" ping so the frontend knows it's live
        await ws.send_text(
            json.dumps(
                ExecutionEvent(
                    event_type=EventType.RUNTIME_STARTED,
                    message="SAGE UI connected",
                    component="ui",
                    status="connected",
                ).to_dict()
            )
        )

        try:
            while True:
                try:
                    payload = q.get_nowait()
                except Exception:
                    # Wait for next event
                    import asyncio
                    await asyncio.sleep(0.05)
                    continue
                await ws.send_text(json.dumps(payload))
        except WebSocketDisconnect:
            pass
        finally:
            bus.unsubscribe(q)

    # -----------------------------------------------------------------------
    # Chat
    # -----------------------------------------------------------------------

    @app.post("/api/chat")
    async def chat(body: ChatRequest, request: Request):
        _check_auth(request)
        if not body.message.strip():
            raise HTTPException(status_code=400, detail="Empty message")

        try:
            from src.communication.domain import (
                ChannelPermissionLevel,
                ChannelPlatform,
                CommunicationContext,
                IncomingMessage,
            )

            ctx = CommunicationContext(
                channel=ChannelPlatform.DESKTOP,
                sender_id=body.user_id,
                conversation_id=body.conversation_id,
                user_id=body.user_id,
                display_name="UI User",
                permissions=[ChannelPermissionLevel.ADMIN],
                session_id=body.conversation_id,
            )
            from uuid import uuid4

            msg = IncomingMessage(
                message_id=str(uuid4()),
                channel=ChannelPlatform.DESKTOP,
                sender_id=body.user_id,
                conversation_id=body.conversation_id,
                text=body.message,
                is_authenticated=True,
            )
            reply = _sage_app.friday_handler.handle_message(ctx, msg)

            bus = get_event_bus()
            bus.emit(
                EventType.CHAT_RESPONSE,
                message=reply,
                component="friday",
                status="ok",
            )
            return {"reply": reply}
        except Exception as exc:
            logger.exception("Chat error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    # -----------------------------------------------------------------------
    # Tasks
    # -----------------------------------------------------------------------

    @app.post("/api/task")
    async def submit_task(body: TaskRequest, request: Request):
        _check_auth(request)
        try:
            from uuid import uuid4
            task_id = str(uuid4())
            rec = _sage_app._state_store.create_task(
                title=body.title or body.goal or "Unnamed task",
                task_id=task_id,
            )
            bus = get_event_bus()
            bus.emit(
                EventType.TASK_CREATED,
                message=f"Task submitted: {rec.title}",
                task_id=rec.task_id,
                component="supervisor",
                status="SUBMITTED",
            )
            return {"task_id": rec.task_id, "status": rec.state.value if hasattr(rec.state, "value") else str(rec.state)}
        except Exception as exc:
            logger.exception("Task submit error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))
    @app.get("/api/tasks")
    async def list_tasks(request: Request, limit: int = Query(default=50)):
        _check_auth(request)
        try:
            tasks = _sage_app._state_store.list_tasks()
            # Apply limit client-side since StateStore doesn't accept it
            tasks = tasks[:limit]
            return {
                "tasks": [
                    {
                        "task_id": t.task_id,
                        "title": t.title,
                        "state": t.state.value if hasattr(t.state, "value") else str(t.state),
                        "created_at": t.created_at,
                        "updated_at": t.updated_at,
                    }
                    for t in tasks
                ]
            }
        except Exception as exc:
            logger.exception("List tasks error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    @app.get("/api/task/{task_id}")
    async def get_task(task_id: str, request: Request):
        _check_auth(request)
        try:
            t = _sage_app._state_store.get_task(task_id)
            if not t:
                raise HTTPException(status_code=404, detail="Task not found")
            steps = _sage_app._state_store.list_task_steps(task_id)
            return {
                "task": {
                    "task_id": t.task_id,
                    "title": t.title,
                    "state": t.state.value if hasattr(t.state, "value") else str(t.state),
                    "created_at": t.created_at,
                    "updated_at": t.updated_at,
                },
                "steps": [
                    {
                        "step_id": s.step_id,
                        "name": getattr(s, "action_name", None) or getattr(s, "name", ""),
                        "action_name": getattr(s, "action_name", None) or getattr(s, "name", ""),
                        "state": s.state.value if hasattr(s.state, "value") else str(s.state),
                        "tool_name": getattr(s, "tool_name", None),
                        "output_summary": getattr(s, "result_summary", None) or getattr(s, "output_summary", None),
                        "result_summary": getattr(s, "result_summary", None) or getattr(s, "output_summary", None),
                    }
                    for s in steps
                ],
            }
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Get task error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))
    @app.post("/api/task/{task_id}/cancel")
    async def cancel_task(task_id: str, request: Request):
        _check_auth(request)
        try:
            from src.manager.models import TaskState
            _sage_app._state_store.transition_task_state(task_id, TaskState.CANCELLED)
            bus = get_event_bus()
            bus.emit(
                EventType.TASK_CANCELLED,
                message=f"Task {task_id} cancelled by UI user",
                task_id=task_id,
                component="ui",
                status="CANCELLED",
            )
            return {"status": "CANCELLED"}
        except Exception as exc:
            logger.exception("Cancel task error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    # -----------------------------------------------------------------------
    # Approvals — always validated through ApprovalStore (TrustCore backend)
    # -----------------------------------------------------------------------

    def _approval_payload(a):
        """Describe a pending approval from the validated step, never from model text."""
        from src.ui.routes import approval_payload as _describe_approval

        payload = _describe_approval(_sage_app, a)
        try:
            # The chat needs the approval's session so its card survives a reload.
            if isinstance(payload, dict) and not payload.get("session_id"):
                sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
                state_store = getattr(_sage_app, "_state_store", getattr(sup, "_store", None))
                task_id = payload.get("task_id") or getattr(a, "task_id", None)
                if state_store is not None and isinstance(task_id, str) and task_id:
                    task = state_store.get_task(task_id)
                    payload["session_id"] = getattr(task, "session_id", None)
        except Exception:
            logger.debug("Could not resolve the approval's chat session", exc_info=True)
        return payload

    def _record_decision_message(task_id, text: str) -> None:
        """Append the approval outcome to the task's chat so the turn visibly ends."""
        try:
            sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
            state_store = getattr(_sage_app, "_state_store", getattr(sup, "_store", None))
            registry = getattr(_sage_app, "agent_registry", None)
            if state_store is None or registry is None or not isinstance(task_id, str):
                return
            task = state_store.get_task(task_id)
            session_id = getattr(task, "session_id", None)
            if not session_id:
                return
            registry.record_message(session_id, role="agent", content=text, task_id=task_id, model_name="supervisor")
        except Exception:
            logger.debug("Could not record approval outcome in the chat", exc_info=True)

    @app.get("/api/approvals")
    async def list_approvals(request: Request):
        _check_auth(request)
        pending = _sage_app.approval_store.list_pending()
        return {"approvals": [_approval_payload(a) for a in pending]}

    _approval_workers: List[Any] = []

    def _wait_for_approval_workers(timeout: float = 15.0) -> None:
        """Wait for background approval resumes to finish."""
        import time as _time

        deadline = _time.time() + timeout
        for worker in list(_approval_workers):
            worker.join(max(0.0, deadline - _time.time()))
        _approval_workers[:] = [w for w in _approval_workers if w.is_alive()]

    app.state.wait_for_approval_workers = _wait_for_approval_workers

    def _task_failure_reason(task_id: Any) -> str:
        try:
            st = getattr(_sage_app, "_state_store", None)
            if st is None or not isinstance(task_id, str) or not task_id:
                return ""
            task = st.get_task(task_id)
            return str(getattr(task, "error_summary", "") or "").strip()
        except Exception:
            logger.debug("Could not read the failure reason for %s", task_id, exc_info=True)
            return ""

    def _approval_outcome(rec: Any, task_state: Optional[str]) -> str:
        if task_state is None:
            return "Approved. The approved step will now run."
        if task_state == "COMPLETED":
            return _completion_message(audit_task_outcome(rec.task_id))
        if task_state == "AWAITING_APPROVAL":
            return "Approved. The next step also needs your approval — see the new card."
        if task_state == "FAILED":
            failure_reason = _task_failure_reason(rec.task_id)
            if failure_reason:
                return f"Approved, but the task then failed: {failure_reason}"
            return (
                "Approved, but the task then failed. The failure reason was not recorded; "
                "check the backend log for details."
            )
        return f"Approved. The task is now {task_state}."

    def _finish_approval_in_background(task_id: str, actor: str, rec: Any, request_id: str) -> None:
        """Resume the approved task off the request thread and report the outcome over SSE."""
        bus = get_event_bus()
        task_state: Optional[str] = None
        try:
            sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
            if sup is not None and isinstance(task_id, str) and task_id:
                t_res = sup.resume_task(task_id, actor=actor)
                task_state = getattr(getattr(t_res, "state", None), "value", None)
            outcome = _approval_outcome(rec, task_state)
        except Exception as exc:
            task_state = "FAILED"
            outcome = f"Approved, but the task could not continue: {exc}"
            logger.exception("Resuming approved task %s failed", task_id)
        _record_decision_message(task_id, outcome)
        if task_state == "FAILED":
            etype = EventType.TASK_FAILED
        elif task_state == "AWAITING_APPROVAL":
            etype = EventType.APPROVAL_REQUIRED
        else:
            etype = EventType.TASK_COMPLETED
        bus.emit(
            etype,
            message=outcome,
            task_id=task_id if isinstance(task_id, str) else None,
            component="supervisor",
            status=str(task_state or ""),
            request_id=request_id,
        )

    @app.post("/api/approval/{request_id}/approve")
    async def approve(request_id: str, body: ApprovalDecision, request: Request):
        _check_auth(request)
        try:
            import asyncio
            import threading

            desktop_resumed = False
            worker = getattr(_sage_app, "_desktop_control_worker", None)
            if worker is not None:
                try:
                    pending = worker.pending_approval()
                    if pending and str(pending.get("approval_id")) == request_id:
                        desktop_resumed = bool(await asyncio.to_thread(worker.approve_pending, request_id, "approve"))
                except Exception:
                    logger.debug("Could not resume desktop control for %s", request_id, exc_info=True)
            if desktop_resumed:
                rec = await asyncio.to_thread(_sage_app.approval_store.get_request, request_id)
            else:
                rec = await asyncio.to_thread(_sage_app.approval_store.approve_request, request_id, actor=body.actor)

            task_id = getattr(rec, "task_id", None)
            sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
            state_store = getattr(_sage_app, "_state_store", getattr(sup, "_store", None))
            awaiting: List[Any] = []
            if not desktop_resumed and sup is not None and state_store is not None and isinstance(task_id, str) and task_id:
                steps = await asyncio.to_thread(state_store.list_task_steps, task_id)
                if isinstance(steps, (list, tuple)):
                    awaiting = [
                        s for s in steps
                        if getattr(getattr(s, "state", None), "value", str(getattr(s, "state", ""))) == "AWAITING_APPROVAL"
                    ]
                    for s in awaiting:
                        await asyncio.to_thread(sup.approve_step, task_id, s.step_id, actor=body.actor)

            bus = get_event_bus()
            bus.emit(
                EventType.APPROVAL_GRANTED,
                message=f"Approval granted for {rec.action_name}",
                task_id=task_id,
                component="trustcore",
                status="APPROVED",
                request_id=request_id,
            )

            if desktop_resumed:
                outcome = "Approved. Continuing the desktop-control step now."
                await asyncio.to_thread(_record_decision_message, task_id, outcome)
                return {"status": rec.status, "task_state": None, "task_id": task_id, "message": outcome}

            if awaiting and isinstance(task_id, str) and task_id:
                bus.emit(
                    EventType.TASK_STARTED,
                    message="Task running",
                    task_id=task_id,
                    component="supervisor",
                    status="EXECUTING",
                )
                thread = threading.Thread(
                    target=_finish_approval_in_background,
                    args=(task_id, body.actor, rec, request_id),
                    daemon=True,
                    name=f"sage-approve-{task_id[:8]}",
                )
                _approval_workers.append(thread)
                thread.start()
                return {
                    "status": rec.status,
                    "task_state": "EXECUTING",
                    "task_id": task_id,
                    "message": "Approved. The task is running.",
                }

            outcome = "Approved. The approved step will now run."
            await asyncio.to_thread(_record_decision_message, task_id, outcome)
            return {"status": rec.status, "task_state": None, "task_id": task_id, "message": outcome}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/tasks/active")
    async def active_tasks(request: Request):
        """Tasks still running or waiting, rebuilt from stored state for a reload."""
        _check_auth(request)
        out: List[Dict[str, Any]] = []
        try:
            sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
            store = getattr(_sage_app, "_state_store", getattr(sup, "_store", None))
            if store is None:
                return {"tasks": out}
            for task in store.list_tasks() or []:
                state = _state_value(getattr(task, "state", ""))
                if state not in ("EXECUTING", "AWAITING_APPROVAL"):
                    continue
                steps: List[Dict[str, Any]] = []
                detail = ""
                try:
                    for step in store.list_task_steps(task.task_id) or []:
                        step_state = _state_value(getattr(step, "state", ""))
                        steps.append(
                            {
                                "index": getattr(step, "step_index", len(steps) + 1),
                                "tool": getattr(step, "tool_name", None) or getattr(step, "action_name", "") or "",
                                "state": step_state,
                            }
                        )
                    checkpoints = store.list_checkpoints(task.task_id) or []
                    if checkpoints:
                        snapshot = getattr(checkpoints[-1], "snapshot", None)
                        if isinstance(snapshot, dict):
                            detail = str(snapshot.get("detail") or "")
                except Exception:
                    logger.debug("Could not read steps for active task %s", task.task_id, exc_info=True)
                out.append(
                    {
                        "task_id": task.task_id,
                        "session_id": getattr(task, "session_id", None),
                        "title": getattr(task, "text", "") or "",
                        "state": state,
                        "step": detail,
                        "started_at": getattr(task, "created_at", "") or "",
                        "steps": steps,
                    }
                )
        except Exception as exc:
            logger.exception("Active tasks error: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))
        return {"tasks": out}

    @app.post("/api/approval/{request_id}/reject")
    async def reject(request_id: str, body: RejectionDecision, request: Request):
        _check_auth(request)
        try:
            import asyncio

            def _do_reject():
                rec = _sage_app.approval_store.reject_request(
                    request_id, actor=body.actor, reason=body.reason
                )
                sup = getattr(_sage_app, "supervisor", getattr(_sage_app, "_supervisor", None))
                state_store = getattr(_sage_app, "_state_store", getattr(sup, "_store", None))
                task_state = None
                if sup is not None and state_store is not None and isinstance(getattr(rec, "task_id", None), str) and rec.task_id:
                    steps = state_store.list_task_steps(rec.task_id)
                    if isinstance(steps, (list, tuple)):
                        for s in steps:
                            if getattr(getattr(s, "state", None), "value", str(getattr(s, "state", ""))) == "AWAITING_APPROVAL":
                                t_res = sup.reject_step(rec.task_id, s.step_id, actor=body.actor, reason=body.reason)
                                task_state = getattr(getattr(t_res, "state", None), "value", None)
                return rec, task_state

            desktop_rejected = False
            worker = getattr(_sage_app, "_desktop_control_worker", None)
            if worker is not None:
                try:
                    pending = worker.pending_approval()
                    if pending and str(pending.get("approval_id")) == request_id:
                        desktop_rejected = bool(await asyncio.to_thread(worker.approve_pending, request_id, "reject"))
                except Exception:
                    logger.debug("Could not reject desktop control for %s", request_id, exc_info=True)
            if desktop_rejected:
                rec = _sage_app.approval_store.get_request(request_id)
                task_state = None
            else:
                rec, task_state = await asyncio.to_thread(_do_reject)
            bus = get_event_bus()
            bus.emit(
                EventType.APPROVAL_REJECTED,
                message=f"Approval rejected for {rec.action_name}",
                task_id=rec.task_id,
                component="trustcore",
                status="REJECTED",
                request_id=request_id,
            )
            outcome = (
                "Rejected — that step was not run. Tell me what to do instead."
                if task_state in (None, "CANCELLED")
                else f"Rejected — that step was not run. The task is now {task_state}."
            )
            await asyncio.to_thread(_record_decision_message, rec.task_id, outcome)
            return {"status": rec.status, "task_state": task_state, "message": outcome}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # -----------------------------------------------------------------------
    # System status
    # -----------------------------------------------------------------------

    @app.get("/api/status")
    async def status(request: Request):
        _check_auth(request)
        return {
            "runtime": "running" if _sage_app.is_running else "stopped",
            "components": {
                "trustcore": "ok",
                "supervisor": "ok",
                "model_gateway": "ok" if _sage_app.model_gateway else "unavailable",
                "memory_engine": "ok" if _sage_app.memory_engine else "unavailable",
                "worker_manager": "ok" if _sage_app.worker_manager else "unavailable",
                "communication_gateway": "ok" if _sage_app.communication_gateway else "unavailable",
            },
        }

    # -----------------------------------------------------------------------
    # Extended workstation API (sessions, streaming chat, subsystems)
    # -----------------------------------------------------------------------

    app.include_router(build_router(lambda: _sage_app, _check_auth))
    app.include_router(build_desktop_control_router(lambda: _sage_app, _check_auth))

    # -----------------------------------------------------------------------
    # SPA fallback — registered last so it never shadows an API route
    # -----------------------------------------------------------------------

    @app.get("/{spa_path:path}", response_class=HTMLResponse)
    async def serve_spa(spa_path: str, request: Request, token: str = Query(default="")):
        """Any non-API path boots the workstation shell (client-side routing)."""
        if spa_path.startswith("api/") or spa_path.split("/")[0] in ("ws", "static", "assets"):
            raise HTTPException(status_code=404, detail="Not found")
        if token and token != _session_token:
            raise HTTPException(status_code=401, detail="Unauthorized")
        bundle = _workstation_html(_session_token)
        if bundle is None:
            raise HTTPException(status_code=404, detail="Workstation bundle is not built.")
        return bundle

    return app
