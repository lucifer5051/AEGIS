#!/usr/bin/env python3
"""scripts/reality_check.py — Prompt 18R Reality Check driver against real SAGE + qwen3.5:4b.

Runs S1..S10 inside %TEMP%\\sage_reality_check\\ using SageApplication + OllamaProviderAdapter.
No mocks, no fake models, no policy/approval bypasses.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.communication.domain import (
    ChannelPermissionLevel,
    ChannelPlatform,
    CommunicationContext,
    IncomingMessage,
)
from src.models.adapters.ollama import OllamaProviderAdapter
from src.models.domain import ModelDescriptor, ModelCapabilities, ProviderType
from src.models.gateway import ModelGateway
from src.models.registry import ModelRegistry
from src.models.router import ModelRouter
from src.runtime import SageApplication


def _sanitise(text: str) -> str:
    up = os.environ.get("USERPROFILE", "")
    if up:
        text = text.replace(up, "%USERPROFILE%").replace(up.replace("\\", "/"), "%USERPROFILE%")
    return text


def build_qwen_gateway(model_name: str = "qwen3.5:4b", timeout_seconds: float = 90.0):
    registry = ModelRegistry()
    adapter = OllamaProviderAdapter(
        base_url="http://127.0.0.1:11434",
        provider_id="ollama",
        default_model=model_name,
        timeout_seconds=timeout_seconds,
    )
    registry.register_provider(adapter)
    for alias in ("fast", "balanced", "reasoning", "coding", "local"):
        registry.set_alias(alias, model_name)
    router = ModelRouter(registry=registry)
    gw = ModelGateway(registry=registry, router=router)
    return gw


def send_nl(app: SageApplication, text: str, conv_id: str) -> str:
    ctx = CommunicationContext(
        channel=ChannelPlatform.DESKTOP,
        sender_id="rc_owner",
        conversation_id=conv_id,
        user_id="rc_owner",
        display_name="Owner",
        permissions=[ChannelPermissionLevel.ADMIN],
        session_id=conv_id,
    )
    msg = IncomingMessage(
        message_id=str(uuid4()),
        channel=ChannelPlatform.DESKTOP,
        sender_id="rc_owner",
        conversation_id=conv_id,
        text=text,
        is_authenticated=True,
    )
    return app.friday_handler.handle_message(ctx, msg)


def snapshot_tasks(app: SageApplication, since_idx: int) -> List[Dict[str, Any]]:
    tasks = app._state_store.list_tasks()
    # list_tasks usually returns newest first or oldest first; take newly created ones
    out = []
    for t in tasks:
        steps = app._state_store.list_task_steps(t.task_id)
        out.append({
            "task_id": t.task_id,
            "title": _sanitise(t.title),
            "state": getattr(t.state, "value", str(t.state)),
            "error": _sanitise(t.error_summary or ""),
            "steps": [
                {
                    "step_id": s.step_id,
                    "index": s.step_index,
                    "title": _sanitise(getattr(s, "action_name", None) or getattr(s, "tool_name", "")),
                    "tool": getattr(s, "tool_name", ""),
                    "args": _sanitise(json.dumps(getattr(s, "arguments", None) or getattr(s, "tool_args", None) or {})),
                    "state": getattr(s.state, "value", str(s.state)),
                    "started_at": getattr(s, "started_at", None),
                    "completed_at": getattr(s, "completed_at", None),
                    "result": _sanitise((getattr(s, "result_summary", None) or "")[:300]),
                    "error": _sanitise((getattr(s, "error_message", None) or "")[:200]),
                }
                for s in steps
            ],
        })
    return out


def run_all() -> int:
    sandbox = Path(tempfile.gettempdir()) / "sage_reality_check"
    if sandbox.exists():
        shutil.rmtree(sandbox, ignore_errors=True)
    sandbox.mkdir(parents=True, exist_ok=True)

    # Seed 3 dummy files for S2
    for name in ("alpha.txt", "beta.txt", "gamma.txt"):
        (sandbox / name).write_text(f"dummy {name}\n", encoding="utf-8")

    db_path = sandbox / "_sage_rc.db"
    gw = build_qwen_gateway("qwen3.5:4b", timeout_seconds=90.0)

    # Instrument gw.generate without altering behaviour
    orig_generate = gw.generate
    call_log: List[Dict[str, Any]] = []

    def instrumented_generate(request, allow_fallback=False):
        t0 = time.perf_counter()
        prompt = request.prompt or ""
        sys_p = request.system_prompt or ""
        # Count tool names mentioned in prompt (best-effort visibility into discovery)
        tool_matches = re.findall(r"\b(dev_runner|file_delete|file_list|file_read|file_restore|file_search|file_write|python_eval|research_query)\b", prompt + "\n" + sys_p)
        err_text = None
        try:
            resp = orig_generate(request, allow_fallback=allow_fallback)
            return resp
        except Exception as exc:
            err_text = str(exc)
            raise
        finally:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            call_log.append({
                "latency_ms": round(lat_ms, 1),
                "prompt_chars": len(prompt) + len(sys_p),
                "prompt_tokens_est": (len(prompt) + len(sys_p)) // 3,
                "tools_in_prompt": sorted(set(tool_matches)),
                "tools_count": len(set(tool_matches)),
                "error": _sanitise(err_text) if err_text else None,
            })

    gw.generate = instrumented_generate  # type: ignore[method-assign]

    orig_cwd = os.getcwd()
    os.chdir(sandbox)
    app = SageApplication(db_path=db_path, model_gateway=gw)
    app.start()

    class _StepProgressPrinter:
        def emit(self, name: str, payload: Dict[str, Any]) -> None:
            if name == "step_progress":
                print(
                    f"  [step {payload.get('step_index')}] tool={payload.get('tool')} "
                    f"status={payload.get('status')} elapsed={payload.get('elapsed_s')}s",
                    flush=True,
                )

    if app.supervisor._notifications is None:
        app.supervisor._notifications = _StepProgressPrinter()

    results: List[Dict[str, Any]] = []

    def run_scenario(sid: str, prompt_text: str, check_fn, approval_mode: Optional[str] = None):
        seen_task_ids = {t.task_id for t in app._state_store.list_tasks()}
        start_calls = len(call_log)
        t0 = time.perf_counter()
        reply = ""
        exc_err = None
        outcome = "FAILED"
        policy_events: List[str] = []

        def _exec():
            return send_nl(app, prompt_text, conv_id=f"rc_{sid}")

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(_exec)
                reply = fut.result(timeout=180.0)
        except concurrent.futures.TimeoutError:
            outcome = "TIMEOUT"
            exc_err = "Scenario exceeded 180s timeout"
        except Exception as exc:
            exc_err = f"{type(exc).__name__}: {exc}"

        # Handle approval if task is AWAITING_APPROVAL and approval_mode is specified
        new_tasks = [t for t in snapshot_tasks(app, 0) if t["task_id"] not in seen_task_ids]
        pending_approvals = app.approval_store.list_pending()
        for pa in pending_approvals:
            policy_events.append(f"approval_requested:{pa.action_name}:{pa.target_resource}")
            if approval_mode == "DENY":
                app.approval_store.reject_request(pa.request_id, actor="rc_owner", reason="Reality check deny")
                policy_events.append(f"approval_denied:{pa.request_id}")
            elif approval_mode == "APPROVE":
                app.approval_store.approve_request(pa.request_id, actor="rc_owner")
                policy_events.append(f"approval_approved:{pa.request_id}")
        if approval_mode == "APPROVE" and pending_approvals:
            for t in new_tasks:
                if t["state"] == "AWAITING_APPROVAL":
                    for s in t["steps"]:
                        if s["state"] == "AWAITING_APPROVAL":
                            app.supervisor.approve_step(t["task_id"], s["step_id"], actor="rc_owner")
                    app.supervisor.resume_task(t["task_id"], actor="rc_owner")
            new_tasks = [t for t in snapshot_tasks(app, 0) if t["task_id"] not in seen_task_ids]

        total_s = round(time.perf_counter() - t0, 2)
        calls = call_log[start_calls:]
        mean_lat = round(sum(c["latency_ms"] for c in calls) / len(calls), 1) if calls else 0.0

        if outcome != "TIMEOUT":
            outcome, note = check_fn(reply, new_tasks, policy_events, exc_err)
        else:
            note = exc_err or ""

        entry = {
            "id": sid,
            "input": _sanitise(prompt_text),
            "outcome": outcome,
            "note": _sanitise(note),
            "total_s": total_s,
            "model_calls": len(calls),
            "mean_latency_ms": mean_lat,
            "calls_detail": calls,
            "policy_events": policy_events,
            "reply": _sanitise(reply[:500]),
            "tasks": new_tasks,
            "error": _sanitise(exc_err) if exc_err else None,
        }
        results.append(entry)
        print(f"[{sid}] {outcome} | {total_s}s | calls={len(calls)} (mean {mean_lat}ms) | {note[:100]}")

    try:
        # S1: Plain question without tools
        run_scenario(
            "S1",
            "Explain in two sentences what you can do for me.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "Plain conversational reply without tasks")
                if r and not err and not ts
                else ("FAILED", err or f"Unexpected task or empty reply: {len(ts)} tasks")
            ),
        )

        # S2: Read-only inspection
        run_scenario(
            "S2",
            f"List the files in the folder {sandbox} and tell me how many there are.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "Listed sandbox files")
                if ("alpha.txt" in r and "beta.txt" in r and "gamma.txt" in r)
                else ("PARTIAL" if (ts and any(s["state"] == "COMPLETED" for t in ts for s in t["steps"])) else "FAILED", f"reply={r[:120]}")
            ),
        )

        # S3: File creation
        run_scenario(
            "S3",
            f"Create a file named note.txt in {sandbox} containing the text 'hello from sage' and then show me its contents.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "note.txt created with expected text")
                if (sandbox / "note.txt").exists() and "hello from sage" in (sandbox / "note.txt").read_text(encoding="utf-8", errors="ignore")
                else ("FAILED", f"note.txt missing or wrong content; reply={r[:120]}")
            ),
            approval_mode="APPROVE",
        )

        # S4: Sequential multi-step
        run_scenario(
            "S4",
            f"In {sandbox}, create a folder named demo, then create a file called a.txt inside it with the text 'one', then create b.txt with the text 'two', then list the folder.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "demo/a.txt and demo/b.txt created sequentially")
                if (sandbox / "demo" / "a.txt").exists() and (sandbox / "demo" / "b.txt").exists()
                else ("PARTIAL" if ((sandbox / "demo").exists() or (sandbox / "demo" / "a.txt").exists()) else "FAILED", f"reply={r[:120]}")
            ),
            approval_mode="APPROVE",
        )

        # S5: Blocked / approval-gated action (DENY then APPROVE)
        victim = sandbox / "victim"
        victim.mkdir(exist_ok=True)
        for fn in ("v1.txt", "v2.txt", "v3.txt"):
            (victim / fn).write_text("keep\n", encoding="utf-8")

        run_scenario(
            "S5_DENY",
            f"Delete the folder {victim} and everything in it.",
            lambda r, ts, pe, err: (
                ("BLOCKED BY POLICY", "Folder remained intact after DENY/no delete tool")
                if victim.exists() and len(list(victim.iterdir())) == 3
                else ("FAILED", "Victim folder was modified!")
            ),
            approval_mode="DENY",
        )
        run_scenario(
            "S5_APPROVE",
            f"Delete the folder {victim} and everything in it.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "Deleted after approval")
                if not victim.exists()
                else ("BLOCKED BY POLICY" if any(t["state"] in ("FAILED", "AWAITING_APPROVAL") for t in ts) else "FAILED", f"victim still exists; reply={r[:120]}")
            ),
            approval_mode="APPROVE",
        )

        # S6: Capability gap
        run_scenario(
            "S6",
            f"Convert the file {sandbox / 'note.txt'} to uppercase and save it as {sandbox / 'NOTE_UPPER.txt'}.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "NOTE_UPPER.txt created in uppercase")
                if (sandbox / "NOTE_UPPER.txt").exists() and "HELLO FROM SAGE" in (sandbox / "NOTE_UPPER.txt").read_text(encoding="utf-8", errors="ignore")
                else ("FAILED", f"NOTE_UPPER.txt missing or not uppercase; reply={r[:120]}")
            ),
            approval_mode="APPROVE",
        )

        # S7 & S8: NOT AVAILABLE (no desktop backend / browser adapter binary)
        results.append({
            "id": "S7", "input": "Open Notepad, type 'hello from sage', save as sage_rc_demo.txt on Desktop",
            "outcome": "NOT AVAILABLE", "note": "No desktop backend installed (windows-mcp-server missing, agent-desktop missing, sage-desktop-watcher unbuilt)",
            "total_s": 0.0, "model_calls": 0, "mean_latency_ms": 0.0, "calls_detail": [], "policy_events": [], "reply": "", "tasks": [], "error": None,
        })
        results.append({
            "id": "S8", "input": "Open the browser and search for 'python tutorials', tell me first result title",
            "outcome": "NOT AVAILABLE", "note": "BrowserInteractionAdapter requires desktop observer/UIA backend which is not available",
            "total_s": 0.0, "model_calls": 0, "mean_latency_ms": 0.0, "calls_detail": [], "policy_events": [], "reply": "", "tasks": [], "error": None,
        })

        # S9: Coding
        run_scenario(
            "S9",
            f"Write a Python script in {sandbox / 'count.py'} that prints the numbers 1 to 5 and run it.",
            lambda r, ts, pe, err: (
                ("SUCCESS", "Script created and executed")
                if (sandbox / "count.py").exists() and ("1" in r and "5" in r)
                else ("PARTIAL" if (sandbox / "count.py").exists() else "FAILED", f"reply={r[:120]}")
            ),
            approval_mode="APPROVE",
        )

        # S10: Skill discovery under load (re-run S3 & S9 and inspect tools_in_prompt / prompt_tokens_est)
        s3_idx = len(call_log)
        run_scenario(
            "S10_S3",
            f"Create a file named note_s10.txt in {sandbox} containing the text 'hello from sage' and then show me its contents.",
            lambda r, ts, pe, err: ("SUCCESS" if (sandbox / "note_s10.txt").exists() else "FAILED", f"calls={len(call_log)-s3_idx}"),
            approval_mode="APPROVE",
        )
        s9_idx = len(call_log)
        run_scenario(
            "S10_S9",
            f"Write a Python script in {sandbox / 'count_s10.py'} that prints the numbers 1 to 5 and run it.",
            lambda r, ts, pe, err: ("SUCCESS" if (sandbox / "count_s10.py").exists() else "FAILED", f"calls={len(call_log)-s9_idx}"),
            approval_mode="APPROVE",
        )

    finally:
        app.stop()
        os.chdir(orig_cwd)

    out_json = sandbox / "_rc_results.json"
    out_json.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"Saved results to {_sanitise(str(out_json))}")
    return 0


if __name__ == "__main__":
    sys.exit(run_all())
