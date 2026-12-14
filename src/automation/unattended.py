"""Unattended mode — SAGE keeps working around the clock, safely.

A plain-Python loop (no new framework) that every 5 minutes:

1. loads its durable checkpoint, so a restart continues instead of restarting;
2. picks up whatever is queued for it from the scheduler store;
3. runs work with a digest-only model input — short summaries of what already
   happened, never the full transcripts — so a 24h run stays inside its budget;
4. never acts on approvals: anything needing approval is queued as pending and
   left for the human, exactly like when the user is at the keyboard but away;
5. stops immediately when the kill switch is set.

State lives in ``unattended_state`` (checkpoint + counters) and
``unattended_events`` (audit trail) on the runtime database connection, so
"resume after restart" and "what did it do overnight" are both answerable.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

#: One loop tick.
TICK_SECONDS = 300
#: Model input cap for a digest (chars): ~1000 tokens.
DIGEST_MAX_CHARS = 3000
#: Longest a single queued item may run before it is marked timed out.
ITEM_TIMEOUT_SECONDS = 600


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UnattendedRunner:
    """Background loop that runs SAGE with nobody at the keyboard."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        task_source: Callable[[], List[Dict[str, Any]]],
        execute_task: Callable[[Dict[str, Any]], str],
        approvals_pending: Callable[[], int],
        tick_seconds: int = TICK_SECONDS,
    ) -> None:
        self._conn = conn
        self._db_path = self._resolve_db_path(conn)
        self._task_source = task_source
        self._execute_task = execute_task
        self._approvals_pending = approvals_pending
        self._tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._loop_conn: Optional[sqlite3.Connection] = None
        self._init_tables()

    @staticmethod
    def _resolve_db_path(conn: sqlite3.Connection) -> Optional[str]:
        try:
            for _, name, path in conn.execute("PRAGMA database_list").fetchall():
                if name == "main" and path:
                    return str(path)
        except sqlite3.Error:
            pass
        return None

    def _db(self) -> sqlite3.Connection:
        """Connection for the calling thread: the loop gets its own, opened
        from the same file, because sqlite objects cannot cross threads."""
        if self._db_path is None:
            return self._conn
        if threading.current_thread() is self._thread:
            if self._loop_conn is None:
                self._loop_conn = sqlite3.connect(self._db_path)
            return self._loop_conn
        return self._conn

    # -- state ------------------------------------------------------------

    def _init_tables(self) -> None:
        with self._lock:
            self._db().execute(
                "CREATE TABLE IF NOT EXISTS unattended_state ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            self._db().execute(
                "CREATE TABLE IF NOT EXISTS unattended_events ("
                "event_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, "
                "kind TEXT NOT NULL, detail TEXT NOT NULL)"
            )
            self._db().commit()

    def _state(self, key: str, default: str = "") -> str:
        row = self._db().execute(
            "SELECT value FROM unattended_state WHERE key = ?", (key,)
        ).fetchone()
        return str(row[0]) if row else default

    def _set_state(self, key: str, value: str) -> None:
        with self._lock:
            self._db().execute(
                "INSERT INTO unattended_state(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, value, _now()),
            )
            self._db().commit()

    def _event(self, kind: str, detail: str) -> None:
        with self._lock:
            self._db().execute(
                "INSERT INTO unattended_events(ts, kind, detail) VALUES (?, ?, ?)",
                (_now(), kind, detail[:2000]),
            )
            self._db().commit()
        logger.info("unattended %s: %s", kind, detail[:200])

    # -- lifecycle ---------------------------------------------------------

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def start(self) -> bool:
        """Start the loop. Returns False when the kill switch is set."""
        if self.kill_switch():
            self._event("start_refused", "kill switch is set")
            return False
        if self.running:
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="sage-unattended", daemon=True)
        self._thread.start()
        self._event("started", f"tick={self._tick_seconds}s")
        return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)
        if self._loop_conn is not None:
            try:
                self._loop_conn.close()
            except sqlite3.Error:
                pass
            self._loop_conn = None
        self._event("stopped", "kill switch or user request")

    def kill_switch(self) -> bool:
        return self._state("kill_switch") == "1"

    def set_kill_switch(self, value: bool) -> None:
        self._set_state("kill_switch", "1" if value else "0")
        if value:
            self._stop.set()

    def status(self) -> Dict[str, Any]:
        row = self._db().execute(
            "SELECT COUNT(*) FROM unattended_events WHERE kind = 'item_done'"
        ).fetchone()
        pending = self._safe_int(self._approvals_pending())
        return {
            "running": self.running,
            "kill_switch": self.kill_switch(),
            "tick_seconds": self._tick_seconds,
            "checkpoint": self._state("checkpoint"),
            "completed_items": int(row[0]) if row else 0,
            "pending_approvals": pending,
            "last_event": self.last_event(),
        }

    def last_event(self) -> Dict[str, str]:
        row = self._db().execute(
            "SELECT ts, kind, detail FROM unattended_events ORDER BY event_id DESC LIMIT 1"
        ).fetchone()
        return {"ts": str(row[0]), "kind": str(row[1]), "detail": str(row[2])} if row else {}

    def events(self, limit: int = 50) -> List[Dict[str, str]]:
        rows = self._db().execute(
            "SELECT ts, kind, detail FROM unattended_events ORDER BY event_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"ts": str(r[0]), "kind": str(r[1]), "detail": str(r[2])} for r in rows]

    @staticmethod
    def _safe_int(value: Any) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    # -- loop ---------------------------------------------------------------

    def _loop(self) -> None:
        checkpoint = self._state("checkpoint")
        self._event("resumed", checkpoint or "no prior checkpoint")
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                self._tick()
            except Exception as exc:
                logger.exception("Unattended tick failed")
                self._event("tick_error", repr(exc))
            elapsed = time.monotonic() - started
            self._stop.wait(max(1.0, self._tick_seconds - elapsed))
        self._event("loop_exit", "stopped cleanly")

    def _tick(self) -> None:
        if self.kill_switch():
            self._event("loop_exit", "kill switch observed")
            self._stop.set()
            return

        # Approvals are never run unattended: the human decides.
        pending = self._safe_int(self._approvals_pending())
        if pending:
            self._event("approvals_queued", f"{pending} approval(s) waiting; nothing auto-run")

        items = list(self._task_source() or [])
        digest: List[str] = []
        tick_started = time.monotonic()
        for item in items:
            if self._stop.is_set() or self.kill_switch():
                break
            if not isinstance(item, dict) or not item.get("id"):
                continue
            try:
                result = self._execute_task(item)
                digest.append(f"{item['id']}: ok — {str(result)[:200]}")
                self._event("item_done", str(item["id"]))
            except Exception as exc:
                digest.append(f"{item['id']}: failed — {exc!r}")
                self._event("item_failed", f"{item['id']}: {exc!r}")
            if time.monotonic() - tick_started > ITEM_TIMEOUT_SECONDS:
                self._event("item_timeout", f"tick budget of {ITEM_TIMEOUT_SECONDS}s reached")
                break

        # Digest-only checkpoint: what was done, never full transcripts.
        checkpoint = _now()
        self._set_state("checkpoint", checkpoint)
        if digest:
            self._set_state(
                "last_digest",
                json.dumps({"ts": checkpoint, "digest": digest[:DIGEST_MAX_CHARS // 200]}),
            )
            self._event("digest", " | ".join(digest)[:DIGEST_MAX_CHARS])
        else:
            self._event("digest", "nothing queued")
