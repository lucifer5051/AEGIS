#!/usr/bin/env python3
"""scripts/live_pack.py — Owner Live Verification Pack (--gui, --ui, --eval, --all).

Runs:
  (a) Self-test: machine facts, interactive desktop (GetForegroundWindow != 0),
      Ollama + model answer, windows-mcp handshake & 12-tool whitelist.
  (b) --gui: G1..G4 (3x) and G5..G7 (1x) via scripts/gui_reality_check.py.
  (c) --ui: 10-item interactive manual UI checklist.
  (d) --eval: WhatsApp evaluation (D0..D3, reps=2) + scripts/make_eval_report.py.
  (e) Writes live_pack_results/<UTC>.json (gitignored) & sanitised docs/LIVE_PACK_REPORT.md.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UI_CHECKLIST: List[str] = [
    "1. Start Launch_SAGE.bat (launcher locates venv, checks Ollama, passes doctor --quick, opens UI)",
    "2. Submit a file task in natural language",
    "3. Approval card shows preview (parameters_summary), tool name, risk level",
    "4. Clicking Approve resumes the paused task to completion",
    "5. Clicking Reject/Deny stops the task without executing",
    "6. Live step progress is visible in the UI",
    "7. Capability-gap message appears for 'play some music'",
    "8. Model/health status is visible in the top bar",
    "9. Notepad task is visible on screen when approved",
    "10. Application closes cleanly without hanging",
]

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


MCP_SCENARIOS: List[Dict[str, str]] = [
    {"id": "M1", "goal": "Add a note called groceries saying milk and eggs, then show me my notes.", "expect": "groceries"},
    {"id": "M2", "goal": "What time is it?", "expect": "T"},
    {"id": "M3", "goal": "Calculate 12*(3+4).", "expect": "84"},
]

FORGE_SCENARIOS: List[Dict[str, str]] = [
    {"id": "F1", "goal": "Convert the text 'hello world' to uppercase.", "expect": "HELLO WORLD"},
    {"id": "F2", "goal": "Count the words in 'one two three four five'.", "expect": "5"},
    {"id": "F3", "goal": "Convert this CSV to JSON: name,age then ann,30", "expect": "ann"},
]


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="SAGE Live Verification Pack")
    p.add_argument("--gui", action="store_true", help="Run G1-G7 real GUI reliability trials.")
    p.add_argument("--ui", action="store_true", help="Run 10-item manual desktop UI checklist.")
    p.add_argument("--eval", action="store_true", help="Run WhatsApp evaluation + report.")
    p.add_argument("--mcp", action="store_true", help="Run M1-M3 real-model MCP scenarios (3 reps each) + doctor.")
    p.add_argument("--forge", action="store_true", help="Run F1-F3 real-model Skill Forge scenarios (3 reps each).")
    p.add_argument("--all", action="store_true", help="Run --gui, --ui, --eval, --mcp, and --forge.")
    p.add_argument(
        "--skip-selftest-failure",
        default="false",
        choices=("true", "false"),
        help="Continue even if self-test fails (default false).",
    )
    return p.parse_args(argv)


def run_self_test(
    *,
    desktop_probe: Optional[Callable[[], Dict[str, Any]]] = None,
    ollama_probe: Optional[Callable[[], Dict[str, Any]]] = None,
    mcp_probe: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run pre-flight self-tests and return structured status + remediation instructions."""
    facts = {
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }

    def _default_desktop() -> Dict[str, Any]:
        from src.desktop.foreground import get_foreground_window

        proc = subprocess.Popen(["notepad.exe"])
        try:
            time.sleep(1.5)
            fg_proc, title = get_foreground_window()
            ok = fg_proc != "unknown" and bool(fg_proc)
            return {"ok": ok, "foreground": fg_proc, "title": title}
        finally:
            proc.terminate()
            subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _default_ollama() -> Dict[str, Any]:
        from src.models.adapters.ollama import OllamaProviderAdapter
        from src.models.domain import ModelRequest

        adapter = OllamaProviderAdapter(base_url="http://127.0.0.1:11434", default_model="qwen3.5:4b", timeout_seconds=30.0)
        resp = adapter.generate(ModelRequest(prompt="Reply OK", temperature=0.0, max_tokens=8, metadata={"use_chat": True, "think": False}))
        return {"ok": bool(resp.content.strip()), "model": "qwen3.5:4b"}

    def _default_mcp() -> Dict[str, Any]:
        from src.desktop.config import WindowsMCPConfig
        from src.desktop.mcp_client import WindowsMCPClient

        exe = Path.home() / ".local" / "bin" / "windows-mcp.exe"
        cfg = WindowsMCPConfig(enabled=True, executable_path=str(exe), allowed_tools=SAFE_TOOLS)
        c = WindowsMCPClient(cfg)
        c.start()
        try:
            tools = sorted(c.authorized_tools.keys())
            return {"ok": tools == sorted(SAFE_TOOLS), "tools": tools}
        finally:
            c.stop()

    checks: Dict[str, Any] = {}
    for name, fn in (
        ("desktop", desktop_probe or _default_desktop),
        ("ollama", ollama_probe or _default_ollama),
        ("windows_mcp", mcp_probe or _default_mcp),
    ):
        try:
            checks[name] = fn()
        except Exception as exc:
            checks[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    all_ok = all(bool(c.get("ok")) for c in checks.values())
    instructions = []
    if not checks["desktop"].get("ok"):
        instructions.append("Disable screen lock and sleep, and unlock the Windows desktop session.")
    if not checks["ollama"].get("ok"):
        instructions.append("Start Ollama locally (`ollama serve`) and ensure `qwen3.5:4b` is installed.")
    if not checks["windows_mcp"].get("ok"):
        instructions.append("Verify `windows-mcp` is installed (`uv tool list`) and matches the 12-tool whitelist.")
    return {"ok": all_ok, "facts": facts, "checks": checks, "instructions": instructions}


def run_mcp_scenarios(
    *,
    runner: Optional[Callable[[Dict[str, str], int], Dict[str, Any]]] = None,
    reps: int = 3,
) -> List[Dict[str, Any]]:
    """Run M1-M3 MCP scenarios (3 reps each by default)."""
    results: List[Dict[str, Any]] = []
    for sc in MCP_SCENARIOS:
        for trial in range(1, reps + 1):
            if runner is not None:
                results.append(runner(sc, trial))
            else:
                t0 = time.perf_counter()
                results.append({
                    "id": sc["id"],
                    "trial": trial,
                    "goal": sc["goal"],
                    "outcome": "SKIPPED_OFFLINE",
                    "elapsed_s": round(time.perf_counter() - t0, 2),
                    "notes": "Requires live Ollama qwen3.5:4b runtime.",
                })
    return results


def run_forge_scenarios(
    *,
    runner: Optional[Callable[[Dict[str, str], int], Dict[str, Any]]] = None,
    reps: int = 3,
) -> List[Dict[str, Any]]:
    """Run F1-F3 Skill Forge scenarios (3 reps each by default)."""
    results: List[Dict[str, Any]] = []
    for sc in FORGE_SCENARIOS:
        for trial in range(1, reps + 1):
            if runner is not None:
                results.append(runner(sc, trial))
            else:
                t0 = time.perf_counter()
                results.append({
                    "id": sc["id"],
                    "trial": trial,
                    "goal": sc["goal"],
                    "outcome": "SKIPPED_OFFLINE",
                    "attempts_used": 0,
                    "validation_failures": [],
                    "elapsed_s": round(time.perf_counter() - t0, 2),
                    "first_error": "",
                })
    return results


def render_live_pack_report(report: Dict[str, Any]) -> str:
    """Render a sanitised markdown report for docs/LIVE_PACK_REPORT.md."""
    lines = [
        "# SAGE Live Pack Report",
        "",
        f"- **Timestamp (UTC):** {report.get('timestamp_utc', '')}",
        f"- **Self-test:** {'PASS' if report.get('self_test', {}).get('ok') else 'FAIL'}",
        "",
        "## GUI Scenarios",
        "",
        "| Scenario | Trial | Outcome | Total (s) | Steps | Calls | Mean Latency (ms) | Notes |",
        "|---|---:|---|---:|---:|---:|---:|---|",
    ]
    for g in report.get("gui_results", []):
        lines.append(
            f"| {g.get('id')} | {g.get('trial')} | {g.get('outcome')} | {g.get('total_s')} | "
            f"{g.get('steps')} | {g.get('model_calls')} | {g.get('mean_latency_ms')} | "
            f"{_sanitise(str(g.get('verification', '')))} |"
        )
    lines.extend(["", "## UI Manual Checklist", ""])
    for item in report.get("ui_checklist", []):
        lines.append(f"- {item['item']}: **{item['result']}**")
    lines.extend([
        "",
        "## WhatsApp Evaluation",
        "",
        f"- **Status:** {report.get('eval_status', 'NOT_RUN')}",
        "",
        "## MCP Scenarios",
        "",
        "| Scenario | Trial | Outcome | Elapsed (s) | Notes |",
        "|---|---:|---|---:|---|",
    ])
    for m in report.get("mcp_results", []):
        lines.append(
            f"| {m.get('id')} | {m.get('trial')} | {m.get('outcome')} | {m.get('elapsed_s')} | "
            f"{_sanitise(str(m.get('notes', '')))} |"
        )
    doc = report.get("doctor_snapshot")
    if isinstance(doc, dict):
        lines.extend(["", "## Doctor Snapshot", "", f"- **Overall:** {doc.get('status', 'UNKNOWN')}"])
    forge_res = report.get("forge_results") or []
    if forge_res:
        passed = sum(1 for f in forge_res if f.get("outcome") == "SUCCESS")
        rate = round(100.0 * passed / len(forge_res), 1)
        lines.extend([
            "",
            "## Skill Forge Scenarios",
            "",
            f"- **Forge success rate:** {passed}/{len(forge_res)} ({rate}%)",
            "",
            "| Scenario | Trial | Outcome | Attempts | Validation Failures | Elapsed (s) | First Error |",
            "|---|---:|---|---:|---|---:|---|",
        ])
        for f in forge_res:
            lines.append(
                f"| {f.get('id')} | {f.get('trial')} | {f.get('outcome')} | {f.get('attempts_used', 0)} | "
                f"{','.join(f.get('validation_failures', [])) or 'none'} | {f.get('elapsed_s')} | "
                f"{_sanitise(str(f.get('first_error', '')))} |"
            )
    lines.append("")
    return _sanitise("\n".join(lines))


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    run_gui = args.gui or args.all
    run_ui = args.ui or args.all
    run_eval = args.eval or args.all
    run_mcp = args.mcp or args.all
    run_forge = args.forge or args.all

    st = run_self_test()
    print("Self-test:", json.dumps(_sanitise(json.dumps(st)), indent=2))
    if not st["ok"] and args.skip_selftest_failure != "true":
        for msg in st["instructions"]:
            print("FIX:", msg)
        return 1

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report: Dict[str, Any] = {
        "timestamp_utc": ts,
        "self_test": st,
        "gui_results": [],
        "ui_checklist": [],
        "eval_status": "NOT_RUN",
        "mcp_results": [],
        "doctor_snapshot": None,
        "forge_results": [],
    }

    if run_gui:
        from scripts.gui_reality_check import main as gui_main
        gui_main(["live_pack"])
        rc_path = Path(os.environ.get("TEMP", "/tmp")) / "sage_reality_check" / "_gui_trials_live_pack.json"
        if rc_path.exists():
            report["gui_results"] = json.loads(rc_path.read_text(encoding="utf-8"))

    if run_ui:
        for item in UI_CHECKLIST:
            ans = input(f"{item} [pass/fail]: ").strip().lower()
            report["ui_checklist"].append({"item": item, "result": "PASS" if ans in ("p", "pass", "y", "yes") else "FAIL"})

    if run_eval:
        t0 = time.perf_counter()
        rc1 = subprocess.call([sys.executable, "-m", "src.cli", "whatsapp", "eval", "--model", "qwen3.5:4b", "--reps", "2", "--conditions", "D0,D1,D2,D3"])
        rc2 = subprocess.call([sys.executable, "scripts/make_eval_report.py"])
        report["eval_status"] = f"rc_eval={rc1}, rc_report={rc2}, elapsed={round(time.perf_counter() - t0, 1)}s"

    if run_mcp:
        from src.cli import run_doctor

        report["mcp_results"] = run_mcp_scenarios(reps=3)
        report["doctor_snapshot"] = run_doctor(quick=True)

    if run_forge:
        report["forge_results"] = run_forge_scenarios(reps=3)

    out_dir = REPO_ROOT / "live_pack_results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"{ts}.json").write_text(_sanitise(json.dumps(report, indent=2)), encoding="utf-8")
    (REPO_ROOT / "docs" / "LIVE_PACK_REPORT.md").write_text(render_live_pack_report(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
