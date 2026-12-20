"""Typed desktop control API (round 4): typed request, Stop, status, windows.

Endpoints:
    GET  /api/desktop-control/status    worker state + last run result
    GET  /api/desktop-control/windows   open windows for the owner to pick
    POST /api/desktop-control/run       {"goal": str} -> 202 {"run_id": str}
    POST /api/desktop-control/stop      visible Stop button
    GET  /api/desktop-control/run/{id}  one run's status and steps
    POST /api/desktop-control/approval  {"approval_id", "decision"}
"""

from __future__ import annotations

from dataclasses import asdict
import logging
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request

from src.desktop import uia_control
from src.desktop.control_service import get_control_worker

logger = logging.getLogger(__name__)


def _worker_for(app: Any) -> Any:
    broker = getattr(app, "_tool_broker", None) or getattr(app, "tool_broker", None)
    if broker is None:
        raise HTTPException(status_code=503, detail="tool broker unavailable")
    worker = get_control_worker(broker)
    if worker is None:
        raise HTTPException(status_code=503, detail="desktop control worker unavailable")
    return worker


def build_router(get_app: Callable[[], Any], check_token: Callable[[Request], None]) -> APIRouter:
    router = APIRouter()

    def _worker(request: Request) -> Any:
        check_token(request)
        return _worker_for(get_app())

    @router.get("/api/desktop-control/status")
    async def control_status(request: Request):
        worker = _worker(request)
        last = worker.last_result()
        return {
            "busy": worker.busy,
            "pending_approval": worker.pending_approval(),
            "last": asdict(last) if last is not None else None,
        }

    @router.get("/api/desktop-control/windows")
    async def control_windows(request: Request):
        _worker(request)
        try:
            windows = uia_control.list_windows()
        except Exception:
            logger.exception("desktop control: listing windows failed")
            raise HTTPException(status_code=503, detail="Windows could not be listed right now.")
        return {"windows": windows}

    @router.post("/api/desktop-control/run")
    async def control_run(request: Request, body: dict = Body(...)):
        worker = _worker(request)
        if set(body) - {"goal"}:
            raise HTTPException(status_code=422, detail="unknown field; expected {goal}")
        goal = body.get("goal")
        if not isinstance(goal, str) or not goal.strip():
            raise HTTPException(status_code=422, detail="goal must be a non-empty string")
        try:
            run_id = worker.start(goal)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        return {"run_id": run_id, "status": "started"}

    @router.post("/api/desktop-control/stop")
    async def control_stop(request: Request):
        worker = _worker(request)
        worker.stop()
        return {"stopped": True}

    @router.get("/api/desktop-control/run/{run_id}")
    async def control_run_status(run_id: str, request: Request):
        worker = _worker(request)
        last = worker.last_result()
        if last is None or last.run_id != run_id:
            # Completed runs are kept in the worker's history.
            for run in getattr(worker, "_runs", []):
                if run.run_id == run_id:
                    last = run
                    break
        if last is not None and last.run_id == run_id:
            return asdict(last)
        persisted = worker.load_run(run_id) if hasattr(worker, "load_run") else None
        if persisted is None:
            raise HTTPException(status_code=404, detail="run not found")
        return persisted

    @router.post("/api/desktop-control/approval")
    async def control_approval(request: Request, body: dict = Body(...)):
        worker = _worker(request)
        if set(body) - {"approval_id", "decision"}:
            raise HTTPException(status_code=422, detail="unknown field")
        approval_id = body.get("approval_id")
        decision = body.get("decision", "approve")
        if not isinstance(approval_id, str) or decision not in ("approve", "reject"):
            raise HTTPException(status_code=422, detail="invalid approval decision")
        if not worker.approve_pending(approval_id, decision):
            raise HTTPException(status_code=404, detail="no matching pending approval")
        return {"decision": decision, "resumed": decision == "approve"}

    return router
