"""Real WhatsApp connection state for the web Connections page.

Wraps the existing bridge/ Baileys sidecar and the WhatsApp runtime through the
project CLI. Nothing here invents a connected state: every status comes from the
saved session credentials, the child process, or the database.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

MAX_WHATSAPP_CONTACTS = 12
SIMULATION_STATE_KEY = "whatsapp_simulation_mode"
OWNER_JID_STATE_KEY = "owner_jid"

_QR_CHARS = set("▄▀█ ░▒▓")

#: Marker line the sidecar writes to stderr when WhatsApp emits a pairing QR.
_QR_MARKER = "[SAGE_QR_JSON]"

_PYDANTIC_URL = re.compile(r"\s*For further information visit https?://errors\.pydantic\.dev/\S+")


def _plain_error(text: str) -> str:
    """Turn a raw exception dump into one readable line for the Connections page.

    The page once showed "For further information visit
    https://errors.pydantic.dev/..." instead of the actual missing setting, so
    the URL is dropped and the validation message kept.
    """
    cleaned = _PYDANTIC_URL.sub("", text or "")
    parts: List[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("Traceback", "File \"", "pydantic_core", "^")):
            continue
        if line.startswith("Value error,"):
            line = line.split(",", 1)[1].strip()
        elif line.startswith("validation error"):
            line = line.split(" for ", 1)[0].strip()
        if line and line not in parts:
            parts.append(line)
    joined = "; ".join(parts) if parts else cleaned.strip()
    return joined[:500] or "The WhatsApp runtime reported an error without a message."

# Windows: keep the child from opening a console window.
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class WhatsAppConnectionManager:
    """Owns at most one live runtime child and reports its honest state."""

    def __init__(
        self,
        project_root: Path,
        database_path: Path,
        auth_dir: Optional[Path] = None,
    ) -> None:
        self._root = Path(project_root)
        self._db_path = Path(database_path)
        self._auth_dir = Path(auth_dir) if auth_dir else (
            Path.home() / ".aegis" / "channels" / "whatsapp" / "session"
        )
        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._lines: Deque[str] = deque(maxlen=400)
        self._last_error: str = ""
        self._qr_png: str = ""
        self._last_seen: float = time.time()
        self._conn = None
        self._lock = threading.Lock()

    # -- database ---------------------------------------------------------
    def _db(self):
        """Open the encrypted runtime database once through the project helper."""
        if self._conn is None:
            from src.storage.database import initialize_runtime_database

            self._conn = initialize_runtime_database(
                self._db_path, migrations_dir=self._root / "migrations"
            )
        return self._conn

    def simulation_enabled(self) -> bool:
        try:
            with self._db() as conn:
                row = conn.execute(
                    "SELECT value FROM whatsapp_gateway_state WHERE key = ?",
                    (SIMULATION_STATE_KEY,),
                ).fetchone()
            return bool(row) and str(row[0]).lower() in ("1", "true", "yes", "on")
        except Exception:
            return False

    def set_simulation(self, enabled: bool) -> Dict[str, Any]:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO whatsapp_gateway_state (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (SIMULATION_STATE_KEY, "1" if enabled else "0", now),
            )
        return self.status()

    def owner_jid(self) -> str:
        """The owner number saved from the UI, as a canonical JID ('' if unset)."""
        try:
            with self._db() as conn:
                row = conn.execute(
                    "SELECT value FROM whatsapp_gateway_state WHERE key = ?",
                    (OWNER_JID_STATE_KEY,),
                ).fetchone()
        except Exception:
            return ""
        return str(row[0] or "").strip() if row else ""

    def set_owner_number(self, number: str) -> Dict[str, Any]:
        """Save the owner phone number, validated and stored as a JID."""
        from datetime import datetime, timezone

        digits = "".join(ch for ch in str(number or "") if ch.isdigit())
        if not 8 <= len(digits) <= 15:
            self._last_error = ""
            status = self.status()
            status["detail"] = (
                "Enter the owner number with country code, digits only, "
                "8 to 15 digits (for example 919876543210)."
            )
            status["owner_saved"] = False
            return status
        jid = f"{digits}@s.whatsapp.net"
        now = datetime.now(timezone.utc).isoformat()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO whatsapp_gateway_state (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (OWNER_JID_STATE_KEY, jid, now),
            )
        status = self.status()
        status["owner_saved"] = True
        status["detail"] = "Owner number saved. It is never shown in full in the UI."
        return status

    def contacts(self) -> List[Dict[str, Any]]:
        try:
            with self._db() as conn:
                rows = conn.execute(
                    "SELECT contact_jid, label, style_mode, updated_at "
                    "FROM whatsapp_contact_settings ORDER BY updated_at DESC LIMIT ?",
                    (MAX_WHATSAPP_CONTACTS,),
                ).fetchall()
        except Exception:
            return []
        return [
            {
                "jid": _mask_jid(row[0]),
                "label": row[1] or "",
                "style_mode": row[2],
                "updated_at": row[3],
            }
            for row in rows
        ]

    # -- child process ----------------------------------------------------
    def _is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _spawn(self) -> None:
        node = shutil.which("node")
        if node is None:
            raise RuntimeError(
                "Node.js is not installed or not on PATH; the WhatsApp bridge needs "
                "Node 22 or newer to run."
            )
        bridge = self._root / "bridge"
        if not (bridge / "node_modules").is_dir():
            raise RuntimeError(
                "The WhatsApp bridge dependencies are missing. Run "
                f"`npm install` in {bridge} first."
            )
        if node is not None:
            self._lines.append(f"[sage] using node at {node}")

        cmd = [sys.executable, "-m", "src", "whatsapp", "run", "--auth-dir", str(self._auth_dir)]
        owner = self.owner_jid()
        if owner:
            cmd += ["--owner-jid", owner]
        else:
            # Pairing works without an owner number; owner commands stay off
            # until one is entered in the UI.
            self._lines.append(
                "[sage] no owner number set yet; owner commands are off until one is saved"
            )
        self._lines.append("[sage] starting: " + " ".join(cmd))
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        self._proc = subprocess.Popen(
            cmd,
            cwd=str(self._root),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
        self._last_error = ""
        self._reader = threading.Thread(target=self._pump, name="wa-bridge-stdout", daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            text = line.rstrip("\r\n")
            if not text:
                continue
            with self._lock:
                self._lines.append(text)
            self._last_seen = time.time()
            if text.startswith(_QR_MARKER):
                # The bridge emits the QR as a base64 PNG for the UI; the ASCII
                # copy on stderr is already in _lines for the terminal view.
                try:
                    payload = json.loads(text[len(_QR_MARKER):])
                    self._qr_png = str(payload.get("qr_png") or "")
                except Exception:
                    pass
                continue
            lowered = text.lower()
            if "error" in lowered or "refus" in lowered or "traceback" in lowered:
                self._last_error = _plain_error(text)

    def _qr_block(self) -> str:
        """Return the latest contiguous QR / pairing block from the output tail."""
        with self._lock:
            tail = list(self._lines)

        block: List[str] = []
        blocks: List[List[str]] = []
        for line in tail:
            if line and set(line.strip()) and set(line.strip()) <= _QR_CHARS:
                block.append(line)
                continue
            if block:
                blocks.append(block)
                block = []
        if block:
            blocks.append(block)

        candidates = ["\n".join(b) for b in blocks if len(b) >= 3]
        if candidates:
            return candidates[-1]

        for line in reversed(tail):
            digits = "".join(ch for ch in line if ch.isdigit())
            if "pairing" in line.lower() or (len(digits) >= 8 and len(line) < 120):
                return line
        return ""

    def _bridge_status(self) -> str:
        """The bridge state the runtime last wrote to the database."""
        try:
            with self._db() as conn:
                row = conn.execute(
                    "SELECT value FROM whatsapp_gateway_state WHERE key = 'bridge_status'"
                ).fetchone()
            return str(row[0]).upper() if row else ""
        except Exception:
            return ""

    def _check_watchdog(self) -> None:
        """Restart a bridge that is running but has gone silent for 5 minutes."""
        if not self._is_running():
            return
        if time.time() - self._last_seen < 300:
            return
        self._lines.append("[sage] bridge silent for 5 minutes; restarting it")
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
        self._proc = None
        try:
            self._spawn()
        except Exception as exc:
            self._last_error = str(exc)

    # -- public API -------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        simulation = self.simulation_enabled()
        paired = (self._auth_dir / "creds.json").exists()
        running = self._is_running()
        if running:
            self._check_watchdog()

        state: str
        detail = ""
        qr = ""
        qr_png = ""
        if simulation:
            state = "simulation"
            detail = (
                "Simulation mode is ON: incoming and outgoing traffic is simulated "
                "and is never sent to WhatsApp."
            )
        elif running and not paired:
            state = "waiting_for_qr"
            detail = "The bridge is running and waiting for a scan or pairing code."
            qr = self._qr_block()
            with self._lock:
                qr_png = self._qr_png or qr_png
        elif running and paired:
            bridge_status = self._bridge_status()
            if bridge_status in ("", "CONNECTED"):
                state = "connected"
                detail = "The saved session is loaded and the bridge is running."
            else:
                state = "connecting"
                detail = f"The saved session is loaded; the bridge says {bridge_status}."
        elif paired:
            state = "connected"
            detail = "A saved WhatsApp session exists; connect to start receiving messages."
        elif self._last_error:
            state = "error"
            detail = self._last_error
        else:
            state = "not_connected"
            detail = "No WhatsApp session is saved yet."

        with self._lock:
            tail = list(self._lines)[-40:]

        owner = self.owner_jid()
        return {
            "state": state,
            "detail": detail,
            "paired": paired,
            "process_running": running,
            "qr": qr,
            "qr_png": qr_png,
            "simulation": simulation,
            "owner_jid": _mask_jid(owner) if owner else "",
            "owner_set": bool(owner),
            "auth_dir": str(self._auth_dir),
            "log_tail": tail,
            "contacts": self.contacts(),
            "max_contacts": MAX_WHATSAPP_CONTACTS,
            "bridge_ready": (self._root / "bridge" / "node_modules").is_dir(),
            "node_available": shutil.which("node") is not None,
        }

    def connect(self) -> Dict[str, Any]:
        if self._is_running():
            return self.status()
        try:
            self._spawn()
        except Exception as exc:  # cleaned up, never hidden
            self._last_error = _plain_error(str(exc))
            return self.status()

        # Give the runtime a moment to either draw a QR or fail loudly.
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if not self._is_running():
                break
            if self._qr_block() or self._qr_png:
                break
            time.sleep(0.25)
        return self.status()

    def disconnect(self) -> Dict[str, Any]:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self._proc = None
        return self.status()

    def logout(self) -> Dict[str, Any]:
        """Forget this device: stop the bridge and delete the saved session.

        The session directory is per-account (``auth_dir``), so logging out never
        touches another account's credentials.
        """
        self.disconnect()
        removed = False
        if self._auth_dir.exists():
            shutil.rmtree(self._auth_dir, ignore_errors=True)
            removed = not self._auth_dir.exists()
        self._qr_png = ""
        self._last_error = ""
        status = self.status()
        status["detail"] = (
            "This device was unlinked and its saved session deleted. Scan the QR again to relink."
            if removed
            else "No saved session was present."
        )
        return status

    def stop_all(self) -> None:
        try:
            self.disconnect()
        except Exception:
            pass


def _mask_jid(jid: str) -> str:
    """Show enough of a phone JID to recognise it, never the whole number."""
    local = jid.split("@", 1)[0]
    if len(local) <= 4:
        return "****"
    return f"{local[:2]}****{local[-2:]}"
