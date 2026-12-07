"""Child-process sandbox for pure-function forged skills.

IMPORTANT: This sandbox is defence in depth ONLY, NOT a standalone security
boundary. The static AST validator and explicit owner approval are the primary
controls.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

from src.forge.validator import ALLOWED_IMPORTS

MAX_STDOUT_BYTES = 20 * 1024  # 20 KB
DEFAULT_TIMEOUT_SECONDS = 10.0


class ForgeSandboxError(RuntimeError):
    """Raised when a forged skill fails during sandbox execution."""


class ForgeSandboxTimeoutError(ForgeSandboxError):
    """Raised when a forged skill exceeds the sandbox execution timeout."""


_RUNNER_CODE = f"""
import builtins as _b
import json as _json
import sys as _sys

_ALLOWED = {sorted(ALLOWED_IMPORTS)!r}
_real_import = _b.__import__

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = str(name).split(".")[0]
    if level != 0 or root not in _ALLOWED:
        raise ImportError(f"Import '{{name}}' is blocked in Skill Forge sandbox")
    return _real_import(name, globals, locals, fromlist, level)

_SAFE_NAMES = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes", "callable",
    "chr", "complex", "dict", "divmod", "enumerate", "filter", "float", "format",
    "frozenset", "hasattr", "hash", "hex", "int", "isinstance", "issubclass",
    "iter", "len", "list", "map", "max", "min", "next", "object", "oct", "ord",
    "pow", "range", "repr", "reversed", "round", "set", "slice", "sorted", "str",
    "sum", "tuple", "type", "zip",
    "Exception", "ValueError", "TypeError", "KeyError", "IndexError", "RuntimeError",
    "ZeroDivisionError",
)
_safe_builtins = {{k: getattr(_b, k) for k in _SAFE_NAMES if hasattr(_b, k)}}
_safe_builtins["__import__"] = _safe_import

_payload = _json.loads(_sys.stdin.read())
_ns = {{"__builtins__": _safe_builtins, "__name__": "__forged_skill__"}}
exec(_payload["code"], _ns, _ns)
_res = _ns["run"](_payload["args"])
if not isinstance(_res, dict):
    raise TypeError("Forged skill run(args) must return a dict")
_out = _json.dumps({{"ok": True, "result": _res}}, default=str)
_sys.stdout.write(_out[:{MAX_STDOUT_BYTES}])
_sys.stdout.flush()
"""


def _scrubbed_env() -> Dict[str, str]:
    env: Dict[str, str] = {"PATH": str(Path(sys.executable).resolve().parent)}
    for key in ("SystemRoot", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=3.0,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=2.0)
    except Exception:
        pass


def run_in_sandbox(
    code: str,
    args: Dict[str, Any],
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Execute validated pure-function skill code in an isolated child process."""
    payload = json.dumps({"code": code, "args": args})
    with tempfile.TemporaryDirectory(prefix="sage_forge_run_") as tmpdir:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", _RUNNER_CODE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_scrubbed_env(),
            cwd=tmpdir,
        )
        try:
            stdout, stderr = proc.communicate(input=payload, timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            _kill_process_tree(proc)
            raise ForgeSandboxTimeoutError(
                f"Skill execution timed out after {timeout_seconds:.1f}s."
            ) from exc

        if proc.returncode != 0:
            err_msg = (stderr or stdout or "").strip()[:500]
            raise ForgeSandboxError(f"Sandbox execution failed (rc={proc.returncode}): {err_msg}")

        raw_bytes = stdout.encode("utf-8", errors="replace")[:MAX_STDOUT_BYTES]
        data = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
        if not isinstance(data, dict) or not data.get("ok") or not isinstance(data.get("result"), dict):
            raise ForgeSandboxError("Sandbox returned invalid result envelope.")
        return data["result"]
