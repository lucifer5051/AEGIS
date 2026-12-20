"""Channel adapter for TaskService -- lets WhatsApp submit tasks and read state.

TaskService itself knows nothing about chat or any UI. A channel plugs in here:
it submits a runner, receives task state through ``status`` and can cancel with
``stop``. Commands are owner-only. This module does not touch the WhatsApp
bridge, its pairing or its allowlist.
"""

from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional, Protocol

from src.tasks.service import (
    ACTIVE_STATES,
    LANE_MODEL,
    SOURCE_WHATSAPP,
    STATE_QUEUED,
    TaskContext,
    TaskService,
)

logger = logging.getLogger(__name__)

OWNER_ONLY_MESSAGE = "That command is only available to the owner."


class ChannelTransport(Protocol):
    """Minimal outbound surface a channel must provide."""

    def send(self, reply_target: str, text: str) -> None:  # pragma: no cover - protocol
        ...


class TaskChannelAdapter:
    """Turns inbound channel text into TaskService work and state replies."""

    def __init__(
        self,
        service: TaskService,
        *,
        transport: ChannelTransport,
        owner_id: str,
        runner_factory: Callable[[TaskContext, str], Optional[str]],
        lane: str = LANE_MODEL,
        priority: Optional[int] = None,
    ) -> None:
        if not owner_id:
            raise ValueError("owner_id is required")
        if not callable(runner_factory):
            raise ValueError("runner_factory is required")
        self._service = service
        self._transport = transport
        self._owner_id = str(owner_id)
        self._runner_factory = runner_factory
        self._lane = lane
        self._priority = priority

    def is_owner(self, sender_id: Optional[str]) -> bool:
        return bool(sender_id) and str(sender_id) == self._owner_id

    def handle_owner_text(self, text: str) -> Optional[str]:
        """Owner self-chat entry point (the gateway has already checked owner identity)."""
        return self.handle_message(sender_id=self._owner_id, text=text)

    def _session_for(self, sender_id: str) -> str:
        return f"whatsapp:{sender_id}"

    # ------------------------------------------------------------- commands

    def handle_message(
        self,
        *,
        sender_id: str,
        text: str,
        reply_target: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Optional[str]:
        """Entry point for one inbound message. Returns the reply text, if any."""
        body = (text or "").strip()
        if not body:
            return None
        target = reply_target or sender_id
        command, _, argument = body.partition(" ")
        command = command.lower()
        if command in ("status", "stop"):
            if not self.is_owner(sender_id):
                self._send(target, OWNER_ONLY_MESSAGE)
                return OWNER_ONLY_MESSAGE
            if command == "status":
                reply = self.status_text(session_id or self._session_for(sender_id), all_owners=True)
            else:
                reply = self.stop_task(argument.strip() or None, session_id or self._session_for(sender_id))
            self._send(target, reply)
            return reply
        return self.submit(body, sender_id=sender_id, reply_target=target, session_id=session_id)

    def submit(
        self,
        text: str,
        *,
        sender_id: str,
        reply_target: Optional[str] = None,
        session_id: Optional[str] = None,
        priority: Optional[int] = None,
    ) -> str:
        session = session_id or self._session_for(sender_id)
        target = reply_target or sender_id

        def runner(ctx: TaskContext) -> Optional[str]:
            reply = self._runner_factory(ctx, text)
            if ctx.cancelled:
                return None
            if reply:
                self._send(target, str(reply))
            return str(reply) if reply else None

        priority_value = self._priority if priority is None else priority
        task = self._service.submit(
            source=SOURCE_WHATSAPP,
            text=text,
            runner=runner,
            session_id=session,
            lane=self._lane,
            priority=priority_value,
            reply_target=target,
        )
        position = task.get("queue_position")
        if task.get("state") == STATE_QUEUED:
            note = f"Queued (position {position})." if position else "Queued."
        else:
            note = "Started."
        self._send(target, f"SAGE received your request. {note} Send 'status' to check or 'stop' to cancel.")
        return task["id"]

    # --------------------------------------------------------------- status

    def status_text(self, session_id: Optional[str] = None, *, all_owners: bool = False) -> str:
        tasks = self._service.list(session_id=None if all_owners else session_id, limit=10)
        active = [t for t in tasks if t["state"] in ACTIVE_STATES]
        recent = [t for t in tasks if t["state"] not in ACTIVE_STATES][:3]
        lines: List[str] = []
        if active:
            lines.append("Working on:")
            for task in active:
                lines.append(self._describe(task))
        else:
            lines.append("SAGE is idle.")
        if recent:
            lines.append("Recent:")
            for task in recent:
                lines.append(self._describe(task))
        return "\n".join(lines)

    @staticmethod
    def _describe(task: Dict[str, Optional[object]]) -> str:
        label = str(task.get("state") or "")
        step = str(task.get("step") or "")
        line = f"- [{task.get('id')}] {label}: {step}"
        if task.get("state") == STATE_QUEUED and task.get("queue_position"):
            line += f" (queue position {task.get('queue_position')})"
        return line

    # ----------------------------------------------------------------- stop

    def stop_task(self, task_id: Optional[str], session_id: Optional[str] = None) -> str:
        if task_id:
            task = self._service.get(task_id)
            if task is None:
                return "No task with that id."
            if task["state"] not in ACTIVE_STATES:
                return f"Task is already {task['state']}."
            self._service.cancel(task_id)
            return f"Stopped task {task_id}."
        active = [
            t for t in self._service.list(active_only=True, limit=50)
            if session_id is None or t["session_id"] == session_id
        ]
        if not active:
            return "Nothing is running."
        for task in active:
            self._service.cancel(task["id"])
        return f"Stopped {len(active)} task(s)."

    def _send(self, target: str, text: str) -> None:
        try:
            self._transport.send(target, text)
        except Exception:
            logger.warning("Channel reply failed", exc_info=True)
