"""`sage connect` flow: step-by-step setup guidance for a catalog integration.

Pure stdlib. Secrets are only ever read from environment variables; this
module never writes secrets anywhere. The interactive flow prints the
numbered setup steps, waits for the owner to press Enter after each manual
step, then runs the verify step (a safe local self-check or an env-var
presence check) and reports PASS/FAIL with a fix hint.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Callable, List, Optional

from src.integrations.catalog import Integration

# A self-check that must not run in a test context can be injected instead.
SelfCheckFn = Callable[[str], tuple[bool, str]]


def _self_check_demo_mcp() -> tuple[bool, str]:
    try:
        repo_root = Path(__file__).resolve().parent.parent.parent
        demo = repo_root / "src" / "mcp" / "demo_server.py"
        if not demo.is_file():
            return False, f"missing {demo.name}"
        s = socket.socket()
        s.settimeout(0.5)
        try:
            # The demo server is started by SAGE on demand; presence of the
            # module is the safe offline check.
            return True, "demo server module present"
        finally:
            s.close()
    except Exception as exc:  # pragma: no cover - defensive
        return False, str(exc)


def _self_check_on_path(name: str) -> tuple[bool, str]:
    found = shutil.which(name)
    return (True, found) if found else (False, f"'{name}' not found on PATH")


def _self_check_whatsapp_bridge() -> tuple[bool, str]:
    repo_root = Path(__file__).resolve().parent.parent.parent
    pkg = repo_root / "bridge" / "package.json"
    mods = repo_root / "bridge" / "node_modules"
    if not pkg.is_file():
        return False, "bridge/package.json missing"
    if not mods.is_dir():
        return False, "bridge/node_modules missing (run npm install in bridge/)"
    return True, "bridge installed"


def _self_check_mcp_registry() -> tuple[bool, str]:
    repo_root = Path(__file__).resolve().parent.parent.parent
    reg = repo_root / "config" / "mcp_servers.example.json"
    return (True, "registry config present") if reg.is_file() else (False, f"missing {reg}")


def _self_check_document_tools() -> tuple[bool, str]:
    try:
        import src.tools.assistant  # noqa: F401
        return True, "document tools importable"
    except Exception as exc:
        return False, f"import failed: {exc}"


_SELF_CHECKS = {
    "demo_mcp": lambda: _self_check_demo_mcp(),
    "whatsapp_bridge": lambda: _self_check_whatsapp_bridge(),
    "mcp_registry": lambda: _self_check_mcp_registry(),
    "document_tools": lambda: _self_check_document_tools(),
}


def verify_integration(item: Integration, env: Optional[dict] = None) -> tuple[bool, str, str]:
    """Run the verify step for an integration. Returns (passed, detail, fix_hint).

    Never performs a network call beyond loopback; env checks only look at
    variable NAMES, never print values.
    """
    env = os.environ if env is None else env
    verify = item.verify or {"kind": "none"}
    kind = verify.get("kind", "none")
    if kind == "env_only":
        missing = [n for n in item.required_env if not str(env.get(n, "")).strip()]
        if missing:
            return False, f"missing environment variable(s): {', '.join(missing)}", (
                f"Set the variable(s) in your environment (never in a file SAGE reads), then run: sage connect {item.id}"
            )
        return True, f"all {len(item.required_env)} required environment variable(s) set", ""
    if kind == "self_check":
        name = str(verify.get("self_check", ""))
        if name == "on_path":
            ok, detail = _self_check_on_path(str(verify.get("arg", "")))
            return ok, detail, f"Install '{verify.get('arg', '')}' so it is on PATH."
        fn = _SELF_CHECKS.get(name)
        if fn is None:
            return False, f"unknown self_check '{name}'", "Update the catalog entry."
        ok, detail = fn()
        return ok, detail, f"Re-run: sage connect {item.id}"
    return True, "no verification defined for this integration", ""


def run_connect_flow(
    item: Integration,
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    env: Optional[dict] = None,
    interactive: bool = True,
) -> int:
    """Interactive (or scripted) connect flow. Returns exit code 0/1."""
    output_fn(f"Connecting: {item.name} ({item.id})")
    output_fn(f"What it enables: {item.enables}")
    output_fn(f"Status: {item.status}")
    if item.risk_notes:
        output_fn(f"Risk notes: {item.risk_notes}")
    if item.required_env:
        output_fn(
            "Required environment variable NAMES (values are only read from your environment, never stored): "
            + ", ".join(item.required_env)
        )
    output_fn("")
    if not item.is_available():
        output_fn("This integration is PLANNED: the capability does not exist in SAGE yet.")
        output_fn("Setup steps for the future (informational):")
        for i, step in enumerate(item.setup_steps, 1):
            output_fn(f"  {i}. {step}")
        return 1
    for i, step in enumerate(item.setup_steps, 1):
        output_fn(f"Step {i}/{len(item.setup_steps)}: {step}")
        if interactive:
            input_fn("Press Enter when this step is done (Ctrl+C to abort)...")
    ok, detail, fix = verify_integration(item, env=env)
    output_fn("")
    if ok:
        output_fn(f"PASS: {detail}")
        return 0
    output_fn(f"FAIL: {detail}")
    if fix:
        output_fn(f"Fix hint: {fix}")
    return 1


def disconnect_message(item: Integration) -> str:
    return (
        f"Disconnected (locally): {item.name} ({item.id}).\n"
        "SAGE stores no credentials itself; unset the environment variable(s) "
        f"{', '.join(item.required_env) if item.required_env else '(none)'} to finish, "
        "and remove any MCP registry entry you added."
    )


def run_disconnect(item: Integration, output_fn: Callable[[str], None] = print) -> int:
    output_fn(disconnect_message(item))
    return 0
