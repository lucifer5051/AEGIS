"""SAGE Task Service -- one persisted record and one queue lane per request.

Design:
- Every request (chat, WhatsApp, API) becomes one row in ``request_tasks`` (migration
  0011). The row is the single source of truth the UI reads after a reload.
- Lanes: model (exactly 1), desktop (exclusive, 1), tool (up to 3). Tasks in
  the same session run in arrival order. Within a lane, higher priority runs
  first and FIFO breaks ties. A running task is never preempted.
- A scheduler thread dispatches queued tasks and sends a heartbeat for every
  running task. State changes are published through an optional callback so
  the UI can follow them without knowing about this module.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

LANE_MODEL = "model"
LANE_DESKTOP = "desktop"
LANE_TOOL = "tool"
LANES = (LANE_MODEL, LANE_DESKTOP, LANE_TOOL)

SOURCE_CHAT = "chat"
SOURCE_WHATSAPP = "whatsapp"
SOURCE_API = "api"
SOURCES = (SOURCE_CHAT, SOURCE_WHATSAPP, SOURCE_API)

PRIORITY_HIGH = 0
PRIORITY_NORMAL = 1
PRIORITY_BACKGROUND = 2
PRIORITY_LABELS = {PRIORITY_HIGH: "high", PRIORITY_NORMAL: "normal", PRIORITY_BACKGROUND: "background"}

STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_WAITING_APPROVAL = "waiting_approval"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"
STATE_INTERRUPTED = "interrupted"

ACTIVE_STATES = (STATE_QUEUED, STATE_RUNNING, STATE_WAITING_APPROVAL)
TERMINAL_STATES = (STATE_DONE, STATE_FAILED, STATE_CANCELLED, STATE_INTERRUPTED)

ALLOWED_TRANSITIONS: Dict[str, frozenset] = {
    STATE_QUEUED: frozenset({STATE_RUNNING, STATE_CANCELLED, STATE_INTERRUPTED}),
    STATE_RUNNING: frozenset(
        {STATE_WAITING_APPROVAL, STATE_DONE, STATE_FAILED, STATE_CANCELLED, STATE_INTERRUPTED}
    ),
    STATE_WAITING_APPROVAL: frozenset(
        {STATE_RUNNING, STATE_DONE, STATE_FAILED, STATE_CANCELLED, STATE_INTERRUPTED}
    ),
    STATE_DONE: frozenset(),
    STATE_FAILED: frozenset(),
    STATE_CANCELLED: frozenset(),
    STATE_INTERRUPTED: frozenset(),
}

# The model and desktop lanes are fixed by the hardware and by exclusive
# desktop control; only the tool lane is tunable.
DEFAULT_LANE_LIMITS = {LANE_MODEL: 1, LANE_DESKTOP: 1, LANE_TOOL: 3}
FIXED_LANE_LIMITS = {LANE_MODEL: 1, LANE_DESKTOP: 1}

# Heartbeat every 2 seconds; the UI labels a task "stalled" after 6 seconds
# without one (three missed beats). Keep in sync with web/src/lib/tasks.ts.
HEARTBEAT_INTERVAL_SECONDS = 2.0
STALL_AFTER_SECONDS = 6.0

SHORT_CHAT_MAX_CHARS = 280
_LANE_ENV = "SAGE_TASK_LANE_LIMITS"
_SAFE_FAILURE_TEXT = "The task failed before it finished. Nothing else was started."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _plain_sentence(text: str, limit: int = 200) -> str:
    line = " ".join(str(text or "").split())
    if len(line) > limit:
        line = line[: limit - 1].rstrip() + "…"
    return line


def resolve_lane_limits(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    """Read lane sizes from defaults, the env JSON, then explicit overrides."""
    limits = dict(DEFAULT_LANE_LIMITS)
    raw = os.environ.get(_LANE_ENV)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for key, value in parsed.items():
                    if key in LANES:
                        limits[key] = int(value)
        except Exception:
            logger.warning("Ignoring invalid %s; using defaults", _LANE_ENV)
    for key, value in (overrides or {}).items():
        if key in LANES:
            limits[key] = int(value)
    for lane, fixed in FIXED_LANE_LIMITS.items():
        if limits.get(lane) != fixed:
            raise ValueError(f"{lane} lane limit is fixed at {fixed}")
    if not 1 <= limits[LANE_TOOL] <= 8:
        raise ValueError("tool lane limit must be between 1 and 8")
    return limits


def classify_request_priority(
    text: str,
    *,
    source: str = SOURCE_CHAT,
    mode: Optional[str] = None,
    lane: str = LANE_MODEL,
    approval_reply: bool = False,
    background: bool = False,
) -> int:
    """Approval replies and short chat answers first, normal tasks, background last."""
    if background:
        return PRIORITY_BACKGROUND
    if approval_reply or mode == "approval":
        return PRIORITY_HIGH
    if source == SOURCE_CHAT and lane == LANE_MODEL and (mode or "chat") == "chat":
        if len(" ".join((text or "").split())) <= SHORT_CHAT_MAX_CHARS:
            return PRIORITY_HIGH
    return PRIORITY_NORMAL


@dataclass
class TaskRecord:
    task_id: str
    source: str
    session_id: Optional[str]
    lane: str
    priority: int
    text: str
    state: str
    step: str
    result_summary: Optional[str]
    artifact_path: Optional[str]
    error_summary: Optional[str]
    approval_json: Optional[str]
    reply_target: Optional[str]
    created_at: str
    started_at: Optional[str]
    updated_at: str
    heartbeat_at: Optional[str]
    finished_at: Optional[str]
    queue_position: Optional[int] = None
    elapsed_seconds: Optional[int] = None

    def approval(self) -> Optional[Dict[str, Any]]:
        if not self.approval_json:
            return None
        try:
            value = json.loads(self.approval_json)
            return value if isinstance(value, dict) else None
        except Exception:
            return None

    def public(self) -> Dict[str, Any]:
        """Shape sent to the UI. Never contains raw exceptions or tracebacks."""
        return {
            "id": self.task_id,
            "source": self.source,
            "session_id": self.session_id,
            "lane": self.lane,
            "priority": self.priority,
            "priority_label": PRIORITY_LABELS.get(self.priority, "normal"),
            "text": self.text,
            "state": self.state,
            "step": self.step,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "heartbeat_at": self.heartbeat_at,
            "finished_at": self.finished_at,
            "result_summary": self.result_summary,
            "artifact_path": self.artifact_path,
            "error_summary": self.error_summary,
            "approval": self.approval(),
            "queue_position": self.queue_position,
            "elapsed_seconds": self.elapsed_seconds,
        }


class TaskContext:
    """Handle a runner uses to report progress and react to cancellation."""

    def __init__(self, service: "TaskService", task_id: str, cancel_event: threading.Event) -> None:
        self._service = service
        self.task_id = task_id
        self.cancel_event = cancel_event
        self._summary: Optional[str] = None
        self._artifact_path: Optional[str] = None

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def set_step(self, step: str) -> None:
        self._service.set_step(self.task_id, step)

    def set_waiting_approval(self, approval: Optional[Dict[str, Any]], step: Optional[str] = None) -> None:
        self._service.set_waiting_approval(self.task_id, approval, step)

    def clear_waiting_approval(self, step: Optional[str] = None) -> None:
        self._service.clear_waiting_approval(self.task_id, step)

    def set_result(self, summary: Optional[str] = None, artifact_path: Optional[str] = None) -> None:
        if summary is not None:
            self._summary = _plain_sentence(summary, limit=400)
        if artifact_path is not None:
            self._artifact_path = str(artifact_path)
        self._service.set_result(self.task_id, self._summary, self._artifact_path)

    def on_cancel(self, callback: Callable[[], None]) -> None:
        self._service.register_cancel_callback(self.task_id, callback)


class _TaskStore:
    """SQLite access for the request_tasks table; one connection shared with the runtime."""

    _COLUMNS = (
        "task_id, source, session_id, lane, priority, text, state, step, "
        "result_summary, artifact_path, error_summary, approval_json, reply_target, "
        "created_at, started_at, updated_at, heartbeat_at, finished_at"
    )

    def __init__(self, conn: Any, lock: threading.RLock) -> None:
        self._conn = conn
        self._lock = lock

    def _row(self, row: Any) -> TaskRecord:
        return TaskRecord(
            task_id=row[0], source=row[1], session_id=row[2], lane=row[3],
            priority=int(row[4]), text=row[5], state=row[6], step=row[7],
            result_summary=row[8], artifact_path=row[9], error_summary=row[10],
            approval_json=row[11], reply_target=row[12], created_at=row[13],
            started_at=row[14], updated_at=row[15], heartbeat_at=row[16],
            finished_at=row[17],
        )

    def insert(self, record: TaskRecord) -> None:
        with self._lock:
            self._conn.execute(
                f"INSERT INTO request_tasks ({self._COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.task_id, record.source, record.session_id, record.lane, record.priority,
                    record.text, record.state, record.step, record.result_summary,
                    record.artifact_path, record.error_summary, record.approval_json,
                    record.reply_target, record.created_at, record.started_at,
                    record.updated_at, record.heartbeat_at, record.finished_at,
                ),
            )
            self._conn.commit()

    def get(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._COLUMNS} FROM request_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return self._row(row) if row else None

    def update(self, task_id: str, **fields: Any) -> None:
        allowed = {
            "state", "step", "result_summary", "artifact_path", "error_summary",
            "approval_json", "started_at", "updated_at", "heartbeat_at", "finished_at",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        updates["updated_at"] = updates.get("updated_at") or _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._lock:
            self._conn.execute(
                f"UPDATE request_tasks SET {assignments} WHERE task_id = ?",
                (*updates.values(), task_id),
            )
            self._conn.commit()

    def list(
        self,
        *,
        session_id: Optional[str] = None,
        active_only: bool = False,
        limit: int = 50,
    ) -> List[TaskRecord]:
        clauses: List[str] = []
        params: List[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if active_only:
            clauses.append("state IN ('queued', 'running', 'waiting_approval')")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT {self._COLUMNS} FROM request_tasks{where} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row(row) for row in rows]

    def queued_order(self) -> List[TaskRecord]:
        """All queued tasks, highest priority first, FIFO within a priority."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._COLUMNS} FROM request_tasks WHERE state = 'queued' "
                "ORDER BY priority ASC, created_at ASC, rowid ASC"
            ).fetchall()
        return [self._row(row) for row in rows]

    def active_with_seq(self) -> List[Any]:
        """Active tasks plus their insertion sequence, for session ordering and lane counts."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT rowid, {self._COLUMNS} FROM request_tasks "
                "WHERE state IN ('queued', 'running', 'waiting_approval') "
                "ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
        result = []
        for row in rows:
            record = self._row(row[1:])
            result.append((int(row[0]), record))
        return result

    def interrupted_candidates(self) -> List[TaskRecord]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._COLUMNS} FROM request_tasks "
                "WHERE state IN ('queued', 'running', 'waiting_approval') "
                "ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
        return [self._row(row) for row in rows]


class TaskService:
    """Single source of truth for every request SAGE has accepted."""

    def __init__(
        self,
        conn: Any,
        *,
        event_publisher: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        lane_limits: Optional[Dict[str, Any]] = None,
        heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
        poll_interval: float = 0.25,
    ) -> None:
        self._conn = conn
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._store = _TaskStore(conn, self._lock)
        self._publisher = event_publisher
        self._lane_limits = resolve_lane_limits(lane_limits)
        self._heartbeat_interval = max(0.1, float(heartbeat_interval))
        self._poll_interval = max(0.02, float(poll_interval))
        self._contexts: Dict[str, TaskContext] = {}
        self._runners_pending: Dict[str, Callable[[TaskContext], Any]] = {}
        self._cancel_callbacks: Dict[str, List[Callable[[], None]]] = {}
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._last_heartbeat = time.monotonic()
        self._started = False

    # ------------------------------------------------------------- lifecycle

    @property
    def lane_limits(self) -> Dict[str, int]:
        return dict(self._lane_limits)

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._stop_event.clear()
            self._recover_interrupted("SAGE restarted while this task was in progress.")
            self._started = True
            self._thread = threading.Thread(
                target=self._loop, name="sage-task-scheduler", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
        self._stop_event.set()
        for task_id in list(self._contexts.keys()):
            self._signal_cancel(task_id)
        self._recover_interrupted("SAGE stopped while this task was in progress.")
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _recover_interrupted(self, reason: str) -> None:
        for record in self._store.interrupted_candidates():
            was = record.state
            self._store.update(
                record.task_id,
                state=STATE_INTERRUPTED,
                step="Interrupted when SAGE stopped.",
                error_summary=reason,
                approval_json=None,
                finished_at=_now(),
            )
            updated = self._store.get(record.task_id)
            logger.warning("Task %s was %s and is now interrupted", record.task_id, was)
            if updated is not None:
                self._emit("task.interrupted", updated)

    # ---------------------------------------------------------------- events

    def _emit(self, event_type: str, record: TaskRecord) -> None:
        if self._publisher is None:
            return
        try:
            self._publisher(event_type, self.public(record))
        except Exception:
            logger.debug("Task event publish failed", exc_info=True)

    def _with_position(self, record: TaskRecord) -> Dict[str, Any]:
        payload = record.public()
        if record.state == STATE_QUEUED:
            ordered = [t for t in self._store.queued_order() if t.lane == record.lane]
            for index, queued in enumerate(ordered, start=1):
                if queued.task_id == record.task_id:
                    payload["queue_position"] = index
                    break
        if record.started_at and record.state in ACTIVE_STATES:
            try:
                started = datetime.fromisoformat(record.started_at)
                now = datetime.now(timezone.utc)
                payload["elapsed_seconds"] = max(0, int((now - started).total_seconds()))
            except Exception:
                pass
        return payload

    def public(self, record: TaskRecord) -> Dict[str, Any]:
        with self._lock:
            return self._with_position(record)

    # ---------------------------------------------------------------- submit

    def submit(
        self,
        *,
        source: str,
        text: str,
        runner: Callable[[TaskContext], Any],
        session_id: Optional[str] = None,
        lane: str = LANE_MODEL,
        priority: Optional[int] = None,
        reply_target: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if source not in SOURCES:
            raise ValueError(f"unknown task source: {source!r}")
        if lane not in LANES:
            raise ValueError(f"unknown task lane: {lane!r}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("task text is required")
        if len(text) > 32000:
            raise ValueError("task text is too long")
        if priority is None:
            priority = classify_request_priority(text, source=source, lane=lane)
        if int(priority) not in PRIORITY_LABELS:
            raise ValueError(f"unknown task priority: {priority!r}")
        if not callable(runner):
            raise ValueError("a task runner is required")
        task_id = task_id or str(uuid.uuid4())
        now = _now()
        record = TaskRecord(
            task_id=task_id, source=source, session_id=session_id, lane=lane,
            priority=int(priority), text=text, state=STATE_QUEUED, step="Queued",
            result_summary=None, artifact_path=None, error_summary=None,
            approval_json=None, reply_target=reply_target, created_at=now,
            started_at=None, updated_at=now, heartbeat_at=None, finished_at=None,
        )
        event = cancel_event or threading.Event()
        with self._lock:
            self._store.insert(record)
            self._contexts[task_id] = TaskContext(self, task_id, event)
            self._runners_pending[task_id] = runner
            payload = self._with_position(record)
        self._emit("task.created", record)
        with self._condition:
            self._condition.notify_all()
        return payload

    # ----------------------------------------------------------------- reads

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            record = self._store.get(task_id)
            return self._with_position(record) if record else None

    def list(
        self,
        *,
        session_id: Optional[str] = None,
        active_only: bool = False,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            records = self._store.list(session_id=session_id, active_only=active_only, limit=limit)
            return [self._with_position(record) for record in records]

    def active_for_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            active = [t for _, t in self._store.active_with_seq() if t.session_id == session_id]
            if not active:
                return None
            ranked = sorted(
                active,
                key=lambda t: (
                    0 if t.state in (STATE_RUNNING, STATE_WAITING_APPROVAL) else 1,
                    t.created_at,
                ),
            )
            return self._with_position(ranked[0])

    # ---------------------------------------------------------------- runner

    def set_step(self, task_id: str, step: str) -> None:
        sentence = _plain_sentence(step)
        if not sentence:
            return
        with self._lock:
            record = self._store.get(task_id)
            if record is None or record.state in TERMINAL_STATES:
                return
            if record.state == STATE_QUEUED:
                return
            self._store.update(task_id, step=sentence)
            updated = self._store.get(task_id)
        if updated is not None:
            self._emit("task.updated", updated)

    def set_result(self, task_id: str, summary: Optional[str], artifact_path: Optional[str]) -> None:
        with self._lock:
            record = self._store.get(task_id)
            if record is None or record.state in TERMINAL_STATES:
                return
            fields: Dict[str, Any] = {}
            if summary is not None:
                fields["result_summary"] = summary
            if artifact_path is not None:
                fields["artifact_path"] = artifact_path
            if fields:
                self._store.update(task_id, **fields)

    def set_waiting_approval(
        self, task_id: str, approval: Optional[Dict[str, Any]], step: Optional[str] = None
    ) -> None:
        with self._lock:
            record = self._store.get(task_id)
            if record is None or record.state in TERMINAL_STATES:
                return
            if record.state == STATE_QUEUED:
                return
            detail = approval or {}
            action = detail.get("action") or detail.get("tool_name") or "this step"
            target = str(detail.get("target") or "").strip()
            what = f"{action} on {target}" if target else str(action)
            sentence = _plain_sentence(step or f"Waiting for your approval before doing: {what}")
            fields: Dict[str, Any] = {"step": sentence, "approval_json": json.dumps(detail)}
            if record.state != STATE_WAITING_APPROVAL:
                self._assert_transition(record.state, STATE_WAITING_APPROVAL)
                fields["state"] = STATE_WAITING_APPROVAL
            self._store.update(task_id, **fields)
            updated = self._store.get(task_id)
        if updated is not None:
            self._emit("task.updated", updated)

    def clear_waiting_approval(self, task_id: str, step: Optional[str] = None) -> None:
        with self._lock:
            record = self._store.get(task_id)
            if record is None or record.state != STATE_WAITING_APPROVAL:
                return
            self._store.update(
                task_id,
                state=STATE_RUNNING,
                step=_plain_sentence(step or "Continuing."),
                approval_json=None,
            )
            updated = self._store.get(task_id)
        if updated is not None:
            self._emit("task.updated", updated)

    def register_cancel_callback(self, task_id: str, callback: Callable[[], None]) -> None:
        with self._lock:
            self._cancel_callbacks.setdefault(task_id, []).append(callback)

    def _signal_cancel(self, task_id: str) -> None:
        with self._lock:
            ctx = self._contexts.get(task_id)
            callbacks = list(self._cancel_callbacks.get(task_id, ()))
        if ctx is not None:
            ctx.cancel_event.set()
        for callback in callbacks:
            try:
                callback()
            except Exception:
                logger.warning("Cancel callback failed for task %s", task_id, exc_info=True)

    # ---------------------------------------------------------------- cancel

    def cancel(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Cancel a queued or running task. Idempotent on finished tasks."""
        with self._lock:
            record = self._store.get(task_id)
            if record is None:
                return None
            if record.state in TERMINAL_STATES:
                return self._with_position(record)
            self._assert_transition(record.state, STATE_CANCELLED)
            self._store.update(
                task_id,
                state=STATE_CANCELLED,
                step="Stopped by you.",
                approval_json=None,
                error_summary=None,
                finished_at=_now(),
            )
            updated = self._store.get(task_id)
        self._signal_cancel(task_id)
        if updated is not None:
            self._emit("task.cancelled", updated)
        with self._condition:
            self._condition.notify_all()
        return self._with_position(updated) if updated else None

    # -------------------------------------------------------------- scheduler

    @staticmethod
    def _assert_transition(current: str, target: str) -> None:
        if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
            raise ValueError(f"illegal task state transition: {current} -> {target}")

    def _transition(self, task_id: str, target: str, **fields: Any) -> Optional[TaskRecord]:
        with self._lock:
            record = self._store.get(task_id)
            if record is None:
                return None
            if record.state in TERMINAL_STATES:
                return self._store.get(task_id)
            self._assert_transition(record.state, target)
            fields["state"] = target
            self._store.update(task_id, **fields)
            return self._store.get(task_id)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._dispatch_ready()
                self._heartbeat_tick()
            except Exception:
                logger.exception("Task scheduler loop error")
            with self._condition:
                self._condition.wait(timeout=self._poll_interval)

    def _heartbeat_tick(self) -> None:
        now = time.monotonic()
        if now - self._last_heartbeat < self._heartbeat_interval:
            return
        self._last_heartbeat = now
        with self._lock:
            active = [t for _, t in self._store.active_with_seq() if t.state == STATE_RUNNING]
            stamp = _now()
            for record in active:
                self._store.update(record.task_id, heartbeat_at=stamp)
                updated = self._store.get(record.task_id)
                if updated is not None:
                    self._emit("task.heartbeat", updated)

    def _dispatch_ready(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                active = self._store.active_with_seq()
                queued = [t for _, t in active if t.state == STATE_QUEUED]
                if not queued:
                    return
                running_counts = {lane: 0 for lane in LANES}
                for _, record in active:
                    if record.state in (STATE_RUNNING, STATE_WAITING_APPROVAL):
                        running_counts[record.lane] = running_counts.get(record.lane, 0) + 1
                queued.sort(key=lambda t: (t.priority, t.created_at))
                chosen: Optional[TaskRecord] = None
                seq_by_id = {t.task_id: seq for seq, t in active}
                for candidate in queued:
                    if running_counts.get(candidate.lane, 0) >= self._lane_limits[candidate.lane]:
                        continue
                    candidate_seq = seq_by_id.get(candidate.task_id, 0)
                    if candidate.session_id:
                        blocked = any(
                            other.session_id == candidate.session_id
                            and other.task_id != candidate.task_id
                            and seq_by_id.get(other.task_id, 0) < candidate_seq
                            for _, other in active
                        )
                        if blocked:
                            continue
                    chosen = candidate
                    break
                if chosen is None:
                    return
                runner = self._runners_pending.pop(chosen.task_id, None)
                if runner is None:
                    self._store.update(
                        chosen.task_id,
                        state=STATE_FAILED,
                        step="No runner was available for this task.",
                        error_summary=_SAFE_FAILURE_TEXT,
                        finished_at=_now(),
                    )
                    failed = self._store.get(chosen.task_id)
                    if failed is not None:
                        self._emit("task.failed", failed)
                    continue
                self._store.update(
                    chosen.task_id,
                    state=STATE_RUNNING,
                    step="Starting.",
                    started_at=_now(),
                    heartbeat_at=_now(),
                )
                started = self._store.get(chosen.task_id)
            if started is not None:
                self._emit("task.started", started)
            thread = threading.Thread(
                target=self._run_task,
                args=(chosen.task_id, runner),
                name=f"sage-task-{chosen.lane}",
                daemon=True,
            )
            thread.start()

    def _run_task(self, task_id: str, runner: Callable[[TaskContext], Any]) -> None:
        with self._lock:
            ctx = self._contexts.get(task_id)
        if ctx is None:
            return
        try:
            result = runner(ctx)
            if ctx.cancelled:
                return
            if isinstance(result, str) and result.strip():
                ctx.set_result(summary=result)
            with self._lock:
                record = self._store.get(task_id)
                if record is None or record.state in TERMINAL_STATES:
                    return
                has_result = bool(ctx._summary or ctx._artifact_path)
                updated = self._transition(
                    task_id,
                    STATE_DONE,
                    step="Finished.",
                    result_summary=ctx._summary or ("Finished." if not has_result else ctx._summary),
                    artifact_path=ctx._artifact_path,
                    approval_json=None,
                    finished_at=_now(),
                )
            if updated is not None:
                self._emit("task.completed", updated)
        except Exception:
            logger.exception("Task %s failed", task_id)
            if ctx.cancelled:
                return
            with self._lock:
                record = self._store.get(task_id)
                if record is None or record.state in TERMINAL_STATES:
                    return
                failed = self._transition(
                    task_id,
                    STATE_FAILED,
                    step="Could not finish.",
                    error_summary=_SAFE_FAILURE_TEXT,
                    approval_json=None,
                    finished_at=_now(),
                )
            if failed is not None:
                self._emit("task.failed", failed)
        finally:
            with self._lock:
                self._contexts.pop(task_id, None)
                self._cancel_callbacks.pop(task_id, None)
            with self._condition:
                self._condition.notify_all()
