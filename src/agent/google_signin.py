"""Google Workspace sign-in and proof checks (read-only, BrowserOS-only)."""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.agent import google_workspace as gw
from src.models.errors import redact_secrets_from_text

logger = logging.getLogger(__name__)

STATE_PATH = Path.home() / ".aegis" / "google_workspace_state.json"
DEFAULT_CREDENTIALS_DIR = gw.DEFAULT_CREDENTIALS_DIR
USER_CONFIG_PATH = gw.USER_CONFIG_PATH
_AUTH_URL = re.compile(r"https://accounts\.google\.com/[^\s\"'<>]+")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

#: One harmless read per service proves the token and API before Connected.
SERVICE_PROBES = (
    ("Gmail", "list_gmail_labels", {}),
    ("Calendar", "list_calendars", {}),
    ("Drive", "list_drive_items", {"page_size": 1}),
    ("Docs", "search_docs", {"query": "trashed = false", "page_size": 1}),
    ("Sheets", "list_spreadsheets", {"max_results": 1}),
)


class SignInError(RuntimeError):
    def __init__(self, message: str, services: Optional[List[str]] = None) -> None:
        super().__init__(message)
        self.services = list(services or [])


_LOCKS = threading.Lock()
_SESSION: Optional[Dict[str, Any]] = None


def read_proof(state_path: Optional[Path] = None) -> Dict[str, Any]:
    path = state_path or STATE_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_proof(
    *,
    email: str,
    services: List[str],
    state: str = "connected",
    last_checked: Optional[str] = None,
    detail: str = "",
    state_path: Optional[Path] = None,
) -> Dict[str, Any]:
    path = state_path or STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    proof = {
        "state": state,
        "email": str(email or "").strip(),
        "services": [str(s) for s in services],
        "last_checked": last_checked or datetime.now(timezone.utc).isoformat(),
        "detail": str(detail or ""),
    }
    path.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    return proof


def clear_proof(state_path: Optional[Path] = None) -> None:
    path = state_path or STATE_PATH
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def token_files(credentials_dir: Path) -> List[Path]:
    if not credentials_dir.is_dir():
        return []
    return sorted((p for p in credentials_dir.glob("*.json") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)


def token_email_for(path: Path) -> str:
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        raw = {}
    if isinstance(raw, dict):
        for key in ("email", "account", "user_email"):
            value = raw.get(key)
            if isinstance(value, str) and _EMAIL.match(value.strip()):
                return value.strip()
    stem = path.stem
    return stem if _EMAIL.match(stem) else ""


def _token_email(credentials_dir: Path) -> str:
    for path in token_files(credentials_dir):
        email = token_email_for(path)
        if email:
            return email
    return ""


def _creds(credentials_dir: Optional[Path] = None) -> Path:
    return Path(credentials_dir) if credentials_dir is not None else gw.credentials_dir()


def _payload(
    state: str,
    detail: str,
    *,
    email: str = "",
    services: Optional[List[str]] = None,
    last_checked: str = "",
    auth_url: str = "",
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "state": state,
        "label": gw.STATE_LABELS.get(state, state),
        "detail": detail,
        "read_only": True,
        "services": list(services or []),
        "email": email,
        "last_checked": last_checked,
        "tool_count": len(gw.CONNECTOR_TOOLS),
    }
    if auth_url:
        data["auth_url"] = auth_url
    return data


def reset_session() -> None:
    global _SESSION
    with _LOCKS:
        session = _SESSION
        _SESSION = None
    if session:
        handle = session.get("handle")
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass


def wait_for_sign_in(timeout: float = 5.0) -> bool:
    with _LOCKS:
        session = _SESSION
        thread = session.get("thread") if session else None
    if thread is None:
        return True
    thread.join(timeout)
    return not thread.is_alive()


def _session_snapshot() -> Optional[Dict[str, Any]]:
    with _LOCKS:
        if not _SESSION:
            return None
        return dict(_SESSION)


def connection_status(
    *,
    config_path: Optional[Path] = None,
    state_path: Optional[Path] = None,
    credentials_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    session = _session_snapshot()
    if session and session.get("state") == "waiting_for_sign_in":
        return _payload(
            "waiting_for_sign_in",
            session.get("detail") or "Finish Google sign-in in BrowserOS neo. This card updates after a harmless read succeeds.",
            auth_url=session.get("auth_url", ""),
        )
    if session and session.get("state") == "error":
        return _payload("error", session.get("detail") or "Google Workspace sign-in failed. Press Connect again.")

    creds = _creds(credentials_dir)
    env = {
        gw.CREDENTIALS_DIR_ENV: str(creds),
        gw.PROOF_PATH_ENV: str(state_path or STATE_PATH),
    }
    state = gw.connector_state(config_path=config_path, env=env)
    if state == "connected":
        proof = read_proof(state_path)
        email = str(proof.get("email") or "") or _token_email(creds)
        return _payload(
            "connected",
            "Connected and verified with a harmless read. Read-only access.",
            email=email,
            services=[str(s) for s in proof.get("services", [])],
            last_checked=str(proof.get("last_checked") or ""),
        )
    if state == "expired":
        return _payload("expired", "Sign-in expired. Press Connect to sign in again.")
    if state == "sign_in_needed":
        return _payload("sign_in_needed", "Press Connect to open Google sign-in in BrowserOS neo.")
    return _payload("not_set_up", "Not set up. Press Connect to configure read-only Google Workspace access.")


def _finish_session(
    session: Dict[str, Any],
    handle: Any,
    state_path: Path,
    credentials_dir: Path,
    timeout: float,
) -> None:
    try:
        result = handle.wait_and_verify(timeout=timeout) or {}
        services = [str(s) for s in result.get("services", [])]
        email = str(result.get("email") or "") or _token_email(credentials_dir)
        if not services:
            raise SignInError("Google Workspace returned no readable data. Enable the five Google APIs, then press Test.")
        proof = write_proof(email=email, services=services, state_path=state_path)
        with _LOCKS:
            if _SESSION is session:
                session.update(
                    state="done",
                    email=proof["email"],
                    services=proof["services"],
                    last_checked=proof["last_checked"],
                )
    except SignInError as exc:
        with _LOCKS:
            if _SESSION is session:
                session.update(state="error", detail=redact_secrets_from_text(str(exc)))
    except Exception:
        logger.debug("Google sign-in verification failed", exc_info=True)
        with _LOCKS:
            if _SESSION is session:
                session.update(state="error", detail="Google Workspace sign-in failed. Press Connect and try again.")
    finally:
        try:
            handle.close()
        except Exception:
            pass


def begin_sign_in(
    *,
    config_path: Optional[Path] = None,
    state_path: Optional[Path] = None,
    credentials_dir: Optional[Path] = None,
    auth_factory: Optional[Callable[..., Any]] = None,
    open_url: Optional[Callable[[str], None]] = None,
    timeout: float = 300.0,
) -> Dict[str, Any]:
    """Enable the entry, get the real Google URL, open it in BrowserOS neo, then verify."""
    global _SESSION
    path = config_path or gw.USER_CONFIG_PATH
    gw.enable_connector(path)
    state_path = state_path or STATE_PATH
    creds = _creds(credentials_dir)
    clear_proof(state_path)
    reset_session()

    factory = auth_factory or (lambda **kwargs: _RealAuthHandle(**kwargs))
    opener = open_url or _open_in_browseros
    try:
        handle = factory(credentials_dir=creds)
        auth_url = handle.start()
        try:
            opener(auth_url)
        except SignInError:
            raise
        except Exception as exc:
            raise SignInError("Open BrowserOS neo, then press Connect again.") from exc
    except SignInError as exc:
        try:
            handle.close()  # type: ignore[possibly-undefined]
        except Exception:
            pass
        return _payload("error", redact_secrets_from_text(str(exc)) or "Press Connect again.")
    except Exception:
        logger.debug("Google sign-in could not start", exc_info=True)
        return _payload("error", "Could not start Google sign-in. Check the three Google variables, then press Connect again.")

    session: Dict[str, Any] = {
        "state": "waiting_for_sign_in",
        "auth_url": auth_url,
        "detail": "Finish Google sign-in in BrowserOS neo. This card updates after a harmless read succeeds.",
        "email": "",
        "services": [],
        "last_checked": "",
        "handle": handle,
        "thread": None,
    }
    thread = threading.Thread(
        target=_finish_session,
        args=(session, handle, state_path, creds, timeout),
        name="sage-google-signin",
        daemon=True,
    )
    session["thread"] = thread
    with _LOCKS:
        _SESSION = session
    result = _payload(
        "waiting_for_sign_in",
        session["detail"],
        auth_url=auth_url,
    )
    thread.start()
    return result


def test_connection(
    *,
    config_path: Optional[Path] = None,
    state_path: Optional[Path] = None,
    credentials_dir: Optional[Path] = None,
    handle_factory: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Run harmless reads against the stored token and update the proven state."""
    path = config_path or gw.USER_CONFIG_PATH
    data = gw.load_user_config(path)
    if gw._find_server(data) is None or not gw._find_server(data).get("enabled"):
        return _payload("not_set_up", "Press Connect first.")
    state_path = state_path or STATE_PATH
    creds = _creds(credentials_dir)
    factory = handle_factory or (lambda **kwargs: _ProbeHandle(**kwargs))
    handle = None
    try:
        handle = factory(credentials_dir=creds)
        services = [str(s) for s in handle.probe_services()]
        email = getattr(handle, "email", "") or _token_email(creds)
        write_proof(email=email, services=services, state_path=state_path)
        return connection_status(config_path=path, state_path=state_path, credentials_dir=creds)
    except SignInError as exc:
        return _payload(
            "error",
            redact_secrets_from_text(str(exc)),
            email=_token_email(creds),
            services=getattr(exc, "services", []),
        )
    except Exception:
        logger.debug("Google Workspace test failed", exc_info=True)
        return _payload("error", "Google Workspace test failed. Check the five Google APIs, then press Test.")
    finally:
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass


def _open_in_browseros(url: str) -> None:
    if not url.startswith("https://accounts.google.com/"):
        raise SignInError("Google sign-in URL was not valid. Press Connect again.")
    from src.mcp.browseros import OPEN_TOOL_CANDIDATES, BrowserOSMCPClient

    client = BrowserOSMCPClient()
    info = client.connect()
    if info.get("state") != "connected":
        raise SignInError("Open BrowserOS neo, then press Connect again.")
    tool = next((name for name in OPEN_TOOL_CANDIDATES if name in client.tools), None)
    if not tool:
        raise SignInError("BrowserOS neo has no open-page tool. Update BrowserOS neo, then press Connect again.")
    try:
        client.call_tool(tool, {"url": url})
    except Exception as exc:
        raise SignInError("Open BrowserOS neo, then press Connect again.") from exc


def _actionable_error(text: str, service: str) -> str:
    low = str(text or "").lower()
    if any(token in low for token in ("has not been used", "accessnotconfigured", "service_disabled", "api has not been used", "enable it", "is disabled")):
        return f"Enable the Google {service} API."
    if any(token in low for token in ("invalid_grant", "revoked", "expired", "invalid_token", "authentication")):
        return "Sign in to Google Workspace again."
    if "insufficient" in low or "scope" in low:
        return f"Grant read-only access to Google {service} again."
    if "not found" in low and service == "Docs":
        return ""
    return f"Google {service} check failed. Press Test again, or check the Google {service} API."


class _WorkspaceProcess:
    """Thin JSON-RPC stdio client for one workspace-mcp sign-in/probe process."""

    def __init__(self, credentials_dir: Path, env: Optional[Dict[str, str]] = None) -> None:
        self.credentials_dir = credentials_dir
        self._env = env
        self._proc: Optional[subprocess.Popen[str]] = None
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._next_id = 0
        self._tmpdir: Optional[str] = None
        self.email = ""
        self.started_at = time.time()

    def _start_process(self) -> None:
        self.credentials_dir.mkdir(parents=True, exist_ok=True)
        self._tmpdir = tempfile.mkdtemp(prefix="sage-google-auth-")
        capture = Path(self._tmpdir) / "browser_url.txt"
        shim = Path(self._tmpdir) / "capture.cmd"
        shim.write_text(f'@echo off\r\necho %~1 > "{capture}"\r\n', encoding="utf-8")
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        env = dict(self._env) if self._env is not None else dict(os.environ)
        env["BROWSER"] = str(shim)
        env["WORKSPACE_MCP_PORT"] = str(port)
        cmd = [shutil.which("uvx") or "uvx", *gw._CONNECTOR_ENTRY["args"]]
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        threading.Thread(target=self._pump, daemon=True).start()
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "sage", "version": "0.1.0"},
            },
            timeout=45,
        )
        self._notify("notifications/initialized", {})

    def _pump(self) -> None:
        assert self._proc and self._proc.stdout
        for line in self._proc.stdout:
            self._queue.put(line)

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            raise SignInError("Google sign-in service is not running. Press Connect again.")
        self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n")
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: Dict[str, Any], timeout: float = 45.0) -> Dict[str, Any]:
        if not self._proc or not self._proc.stdin:
            raise SignInError("Google sign-in service is not running. Press Connect again.")
        self._next_id += 1
        request_id = self._next_id
        self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}) + "\n")
        self._proc.stdin.flush()
        end = time.time() + timeout
        while time.time() < end:
            try:
                line = self._queue.get(timeout=max(0.05, end - time.time()))
            except queue.Empty:
                break
            try:
                message = json.loads(line)
            except Exception:
                continue
            if message.get("id") == request_id:
                return message
        raise SignInError("Google sign-in service did not answer. Press Connect again.")

    def _call_tool(self, name: str, arguments: Dict[str, Any], timeout: float = 45.0) -> tuple[bool, str]:
        response = self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        if response.get("error"):
            return True, str(response["error"])
        result = response.get("result", {})
        text = "\n".join(
            str(item.get("text", ""))
            for item in result.get("content", [])
            if isinstance(item, dict)
        )
        return bool(result.get("isError")), text

    def probe_services(self) -> List[str]:
        tokens = token_files(self.credentials_dir)
        if not tokens:
            raise SignInError("Google sign-in did not finish. Press Connect again.")
        self.email = _token_email(self.credentials_dir)
        passed: List[str] = []
        for service, tool, args in SERVICE_PROBES:
            call_args = dict(args)
            if self.email:
                call_args["user_google_email"] = self.email
            is_error, text = self._call_tool(tool, call_args, timeout=30)
            if is_error or not text.strip():
                detail = _actionable_error(text, service)
                if not detail:
                    continue
                raise SignInError(detail, services=passed)
            low = text.lower()
            if "error" in low and _actionable_error(text, service) != f"Google {service} check failed. Press Test again, or check the Google {service} API.":
                raise SignInError(_actionable_error(text, service), services=passed)
            passed.append(service)
        return passed

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None


class _RealAuthHandle(_WorkspaceProcess):
    def _capture_url(self) -> str:
        if not self._tmpdir:
            return ""
        capture = Path(self._tmpdir) / "browser_url.txt"
        try:
            return capture.read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            return ""

    def start(self) -> str:
        self.started_at = time.time()
        self._start_process()
        email = os.environ.get("USER_GOOGLE_EMAIL", "").strip()
        arguments: Dict[str, Any] = {"service_name": "Google Workspace"}
        if email:
            arguments["user_google_email"] = email
        is_error, text = self._call_tool("start_google_auth", arguments, timeout=45)
        if is_error:
            raise SignInError(_actionable_error(text, "Workspace") if "api" in text.lower() else "Could not start Google sign-in. Check the three Google variables, then press Connect again.")
        match = _AUTH_URL.search(text)
        url = match.group(0).rstrip(").,;") if match else ""
        if not url:
            for _ in range(20):
                url = self._capture_url()
                if url:
                    break
                time.sleep(0.1)
        if not url:
            raise SignInError("Could not get the Google sign-in URL. Press Connect again.")
        return url

    def wait_and_verify(self, timeout: float = 300.0) -> Dict[str, Any]:
        end = time.time() + max(1.0, timeout)
        while time.time() < end:
            if self._proc is not None and self._proc.poll() is not None:
                raise SignInError("Google sign-in window closed before it finished. Press Connect again.")
            fresh = [p for p in token_files(self.credentials_dir) if p.stat().st_mtime >= self.started_at - 2]
            if fresh:
                time.sleep(0.3)
                services = self.probe_services()
                return {"email": self.email or _token_email(self.credentials_dir), "services": services}
            time.sleep(0.4)
        raise SignInError("Sign-in timed out. Press Connect again.")


class _ProbeHandle(_WorkspaceProcess):
    def __init__(self, credentials_dir: Path, env: Optional[Dict[str, str]] = None) -> None:
        super().__init__(credentials_dir, env)
        self._started = False

    def probe_services(self) -> List[str]:
        tokens = token_files(self.credentials_dir)
        if not tokens:
            raise SignInError("Sign in to Google Workspace first. Press Connect.")
        self._start_process()
        self._started = True
        return super().probe_services()

    def close(self) -> None:
        if self._started:
            super().close()
        elif self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
