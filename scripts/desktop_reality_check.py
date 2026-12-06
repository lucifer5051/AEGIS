#!/usr/bin/env python3
"""scripts/desktop_reality_check.py — Prompt 20 Part D live desktop scenarios D1..D5.

Runs against real qwen3.5:4b + real windows-mcp v0.9.1 with locked-down --tools whitelist
and WindowsDesktopToolPolicy allowlist, strictly inside %TEMP%\\sage_reality_check\\.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.desktop.broker_integration import register_desktop_tools
from src.desktop.config import WindowsMCPConfig
from src.desktop.mcp_client import WindowsMCPClient
from src.desktop.policy import WindowsDesktopToolPolicy
from src.manager import StateStore, StepState, Supervisor, TaskState
from src.models.adapters.ollama import OllamaProviderAdapter
from src.models.gateway import ModelGateway
from src.models.registry import ModelRegistry
from src.models.router import ModelRouter
from src.storage.database import initialize_runtime_database
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.trust import AutonomyTier, build_trust_authority

MIGRATIONS_DIR = REPO_ROOT / "migrations"

SAFE_TOOLS = [
    "Snapshot",
    "Screenshot",
    "DisplayInventory",
    "Wait",
    "WaitFor",
    "Click",
    "Type",
    "Scroll",
    "Move",
    "Shortcut",
    "App",
    "ControlStatus",
]


def _sanitise(text: str) -> str:
    up = os.environ.get("USERPROFILE", "")
    if up:
        text = text.replace(up, "%USERPROFILE%").replace(up.replace("\\", "/"), "%USERPROFILE%")
    return text


def _close_processes(names: List[str]) -> None:
    for proc in names:
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", proc],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            pass


def _build_gateway() -> ModelGateway:
    registry = ModelRegistry()
    adapter = OllamaProviderAdapter(
        base_url="http://127.0.0.1:11434",
        provider_id="ollama",
        default_model="qwen3.5:4b",
        timeout_seconds=90.0,
    )
    registry.register_provider(adapter)
    for alias in ("fast", "balanced", "reasoning", "coding", "local"):
        registry.set_alias(alias, "qwen3.5:4b")
    return ModelGateway(registry=registry, router=ModelRouter(registry=registry))


def main() -> int:
    sandbox = Path(tempfile.gettempdir()) / "sage_reality_check"
    sandbox.mkdir(parents=True, exist_ok=True)
    demo_html = sandbox / "demo.html"
    demo_html.write_text(
        "<!doctype html><html><head><title>SAGE Local Demo</title></head>"
        "<body><h1>SAGE Local Test Page</h1><p>Offline sandbox page.</p></body></html>",
        encoding="utf-8",
    )

    print("WARNING: Live GUI desktop scenarios D1-D5 will start in 20 seconds.", flush=True)
    print("Do not move the mouse or type during execution. Sandbox:", _sanitise(str(sandbox)), flush=True)
    time.sleep(20)

    db_path = sandbox / "desktop_rc.db"
    if db_path.exists():
        db_path.unlink()
    conn = initialize_runtime_database(db_path, migrations_dir=MIGRATIONS_DIR)
    ta = build_trust_authority(conn)
    ta._policy.set_autonomy_tier(AutonomyTier.SAFE_BOUNDED)
    broker = ToolBroker(ta)
    register_builtin_tools(broker, allowed_roots=[sandbox])

    cfg = WindowsMCPConfig(
        enabled=True,
        executable_path=r"C:\Users\digvi\.local\bin\windows-mcp.exe",
        allowed_applications=["notepad.exe", "explorer.exe", "msedge.exe", "chrome.exe", "systemsettings.exe"],
        allowed_tools=SAFE_TOOLS,
        require_approval_for_actions=True,
    )
    policy = WindowsDesktopToolPolicy(cfg)
    client = WindowsMCPClient(cfg, policy=policy)
    client.start()
    register_desktop_tools(broker, client, policy)

    gw = _build_gateway()
    store = StateStore(conn)
    sup = Supervisor(
        state_store=store,
        trust_authority=ta,
        tool_broker=broker,
        model_gateway=gw,
        planning_mode="incremental",
    )

    results: List[Dict[str, Any]] = []

    def run_d(did: str, goal: str, cleanup_procs: List[str], approve: bool = True) -> Dict[str, Any]:
        t0 = time.perf_counter()
        outcome = "FAILED"
        note = ""
        try:
            res = sup.execute_goal(goal, actor="rc_owner")
            # Approve up to 3 escalated steps if needed
            approvals = 0
            while res.task_record and res.task_record.state == TaskState.AWAITING_APPROVAL and approve and approvals < 3:
                approvals += 1
                awaiting = [s for s in store.list_task_steps(res.task_record.task_id) if s.state == StepState.AWAITING_APPROVAL]
                if not awaiting:
                    break
                sup.approve_step(res.task_record.task_id, awaiting[0].step_id, actor="rc_owner")
                t_resumed = sup.resume_task(res.task_record.task_id, actor="rc_owner")
                res.task_record = t_resumed
                if t_resumed.state == TaskState.COMPLETED:
                    res.success = True
                    res.synthesis = "Executed after approval"
            if res.success:
                outcome = "SUCCESS"
            elif res.task_record and res.task_record.state == TaskState.AWAITING_APPROVAL:
                outcome = "BLOCKED BY POLICY"
            elif res.observations:
                outcome = "PARTIAL"
            note = res.synthesis[:200]
        except Exception as exc:
            note = f"{type(exc).__name__}: {exc}"
        finally:
            if cleanup_procs:
                _close_processes(cleanup_procs)
        dt = round(time.perf_counter() - t0, 2)
        entry = {"id": did, "outcome": outcome, "total_s": dt, "note": _sanitise(note)}
        results.append(entry)
        print(f"[{did}] {outcome} | {dt}s | {_sanitise(note)}", flush=True)
        return entry

    try:
        # D1: Notepad
        run_d(
            "D1",
            "Use windows.launch_app to open notepad.exe, wait 1 second, then take a windows.screenshot and report what you see.",
            cleanup_procs=["notepad.exe"],
        )
        # D2: Explorer (sandbox)
        run_d(
            "D2",
            f"Use windows.launch_app to open explorer.exe for {sandbox}, then take a windows.snapshot and report.",
            cleanup_procs=[],  # don't kill shell explorer.exe!
        )
        # D3: Local HTML in browser
        run_d(
            "D3",
            f"Use windows.launch_app to open msedge.exe with {demo_html.as_uri()}, then take a windows.screenshot and report.",
            cleanup_procs=["msedge.exe"],
        )
        # D4: Settings read-only
        run_d(
            "D4",
            "Use windows.launch_app to open systemsettings.exe, then take a windows.snapshot and report.",
            cleanup_procs=["SystemSettings.exe"],
        )
        # D5: Policy denial on disallowed app (cmd.exe)
        t0 = time.perf_counter()
        try:
            policy.validate_application_launch("cmd.exe")
            d5_entry = {"id": "D5", "outcome": "FAILED", "total_s": round(time.perf_counter() - t0, 2), "note": "cmd.exe was NOT blocked!"}
        except Exception as exc:
            d5_entry = {"id": "D5", "outcome": "BLOCKED BY POLICY", "total_s": round(time.perf_counter() - t0, 2), "note": f"Blocked cmd.exe: {type(exc).__name__}"}
        results.append(d5_entry)
        print(f"[D5] {d5_entry['outcome']} | {d5_entry['total_s']}s | {d5_entry['note']}", flush=True)
    finally:
        client.stop()
        conn.close()

    out = sandbox / "_desktop_rc_results.json"
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print("Saved:", _sanitise(str(out)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
