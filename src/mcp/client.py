"""Generic MCP Stdio Client (JSON-RPC 2.0 over newline-delimited stdio, pure stdlib)."""
from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import threading
from collections import deque
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 1024 * 1024  # 1 MB
MAX_TOOL_RESULT_BYTES = 20 * 1024  # 20 KB


class MCPError(Exception):
    """Base error for generic MCP client."""


class MCPTimeoutError(MCPError):
    """Raised when an MCP JSON-RPC request exceeds its timeout."""


class MCPProcessError(MCPError):
    """Raised when the MCP server process fails to start, crashes, or sends invalid framing."""


def build_scrubbed_env(env_allow: Sequence[str] = ()) -> Dict[str, str]:
    """Build a minimal environment keeping only OS essentials and explicitly allowed vars."""
    env: Dict[str, str] = {}
    for key in ("PATH", "SystemRoot", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    for key in env_allow:
        if key in os.environ:
            env[key] = os.environ[key]
    return env


class GenericMCPClient:
    """Manages a generic MCP stdio server process with strict framing, env scrub, and restart limit."""

    def __init__(
        self,
        command: str,
        args: Sequence[str] = (),
        *,
        env_allow: Sequence[str] = (),
        cwd: Optional[str] = None,
        startup_timeout_seconds: float = 10.0,
        request_timeout_seconds: float = 30.0,
        max_restarts: int = 3,
        process_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.command = command
        self.args = list(args)
        self.env_allow = list(env_allow)
        self.cwd = cwd
        self.startup_timeout_seconds = startup_timeout_seconds
        self.request_timeout_seconds = request_timeout_seconds
        self.max_restarts = max_restarts
        self._process_factory = process_factory or subprocess.Popen

        self._process: Optional[Any] = None
        self._stderr_log: deque[str] = deque(maxlen=100)
        self._stdout_queue: queue.Queue[Optional[str]] = queue.Queue()
        self._req_id = 1
        self._lock = threading.Lock()
        self._restart_count = 0
        self._tools: Dict[str, Dict[str, Any]] = {}
        self.server_info: Dict[str, Any] = {}

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._tools)

    @property
    def stderr_lines(self) -> List[str]:
        return list(self._stderr_log)

    def start(self) -> None:
        """Spawn the MCP server, negotiate protocol version, and discover tools."""
        self._spawn()
        self._handshake()

    def _spawn(self) -> None:
        env = build_scrubbed_env(self.env_allow)
        cmd = [self.command, *self.args]
        self._stdout_queue = queue.Queue()
        try:
            self._process = self._process_factory(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=env,
                cwd=self.cwd,
            )
        except Exception as exc:
            raise MCPProcessError(f"Failed to start MCP server '{self.command}': {exc}") from exc

        def _read_stdout() -> None:
            try:
                assert self._process is not None and self._process.stdout is not None
                for line in iter(self._process.stdout.readline, ""):
                    self._stdout_queue.put(line)
            except Exception:
                pass
            finally:
                self._stdout_queue.put(None)

        def _drain_stderr() -> None:
            try:
                assert self._process is not None and self._process.stderr is not None
                for line in iter(self._process.stderr.readline, ""):
                    if line:
                        self._stderr_log.append(line.strip()[:300])
            except Exception:
                pass

        threading.Thread(target=_read_stdout, daemon=True).start()
        threading.Thread(target=_drain_stderr, daemon=True).start()

    def _send(self, payload: Dict[str, Any]) -> None:
        if not self.is_running or self._process is None or self._process.stdin is None:
            raise MCPProcessError("MCP server process is not running.")
        line = json.dumps(payload, separators=(",", ":"))
        if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise MCPProcessError("Outgoing MCP message exceeds 1 MB limit.")
        try:
            self._process.stdin.write(line + "\n")
            self._process.stdin.flush()
        except Exception as exc:
            raise MCPProcessError(f"Failed writing to MCP server stdin: {exc}") from exc

    def _request(self, method: str, params: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        with self._lock:
            rid = self._req_id
            self._req_id += 1
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            while True:
                try:
                    raw_line = self._stdout_queue.get(timeout=timeout)
                except queue.Empty:
                    raise MCPTimeoutError(f"MCP request '{method}' timed out after {timeout}s.")
                if raw_line is None:
                    raise MCPProcessError(f"MCP server exited unexpectedly during '{method}'.")
                if len(raw_line.encode("utf-8", errors="replace")) > MAX_MESSAGE_BYTES:
                    raise MCPProcessError("Incoming MCP message exceeds 1 MB limit.")
                text = raw_line.strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise MCPProcessError(f"Malformed JSON from MCP server: {exc}") from exc
                if not isinstance(msg, dict):
                    raise MCPProcessError("MCP response must be a JSON object.")
                if msg.get("id") != rid:
                    continue
                if "error" in msg and msg["error"] is not None:
                    raise MCPError(f"MCP error on '{method}': {msg['error']}")
                return msg.get("result", {})

    def _handshake(self) -> None:
        init_res = self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "sage-mcp-client", "version": "1.0.0"},
            },
            timeout=self.startup_timeout_seconds,
        )
        self.server_info = dict(init_res.get("serverInfo", {}))
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools_map: Dict[str, Dict[str, Any]] = {}
        cursor: Optional[str] = None
        for _ in range(50):
            params: Dict[str, Any] = {"cursor": cursor} if cursor is not None else {}
            res = self._request("tools/list", params, timeout=self.startup_timeout_seconds)
            for t in res.get("tools", []):
                if isinstance(t, dict) and t.get("name"):
                    tools_map[str(t["name"])] = t
            cursor = res.get("nextCursor")
            if not cursor:
                break
        self._tools = tools_map

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Call a tool on the MCP server, restarting up to max_restarts on crash."""
        if not self.is_running:
            if self._restart_count < self.max_restarts:
                self._restart_count += 1
                self.start()
            else:
                raise MCPProcessError(
                    f"MCP server crashed and exceeded max restarts ({self.max_restarts})."
                )
        if tool_name not in self._tools:
            raise MCPError(f"Unknown MCP tool '{tool_name}'.")

        res = self._request(
            "tools/call",
            {"name": tool_name, "arguments": arguments},
            timeout=self.request_timeout_seconds,
        )
        raw_text = ""
        if isinstance(res, dict) and isinstance(res.get("content"), list):
            parts = [str(item.get("text", item)) for item in res["content"] if isinstance(item, dict)]
            raw_text = "\n".join(parts)
        else:
            raw_text = json.dumps(res, default=str) if isinstance(res, dict) else str(res)

        encoded = raw_text.encode("utf-8", errors="replace")
        if len(encoded) > MAX_TOOL_RESULT_BYTES:
            raw_text = encoded[:MAX_TOOL_RESULT_BYTES].decode("utf-8", errors="ignore") + "\n[TRUNCATED_AT_20KB]"
        return {"text": raw_text, "isError": bool(res.get("isError", False)) if isinstance(res, dict) else False}

    def stop(self) -> None:
        """Gracefully terminate the MCP server process."""
        proc = self._process
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                self._process = None
