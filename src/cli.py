"""SAGE CLI Entry Point.

Usage:
    python -m src "create a Python file that prints hello world"
    python -m src --help

Invariants:
- Zero network calls.
- No secrets in output or logs.
- All file operations remain within allowed local roots.
- DB initialized under %USERPROFILE%\\.aegis\runtime\\sage.db.
- Logs under %USERPROFILE%\\.aegis\\logs\\sage.log.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def _get_runtime_db_path() -> Path:
    return Path.home() / ".aegis" / "runtime" / "sage.db"


def _get_migrations_dir() -> Path:
    """Resolve migrations dir relative to this file (src/cli.py -> project root/migrations)."""
    return Path(__file__).parent.parent / "migrations"


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sage",
        description="SAGE — Secure Autonomous Goal Executor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            '  sage "create a Python file that prints hello world"\n'
            '  sage --autonomy-tier 2 "list files in the current directory"\n'
        ),
    )
    parser.add_argument(
        "goal",
        nargs="?",
        help="Natural language goal for SAGE to execute.",
    )
    parser.add_argument(
        "--autonomy-tier",
        type=int,
        default=0,
        choices=[0, 1, 2, 3],
        help=("Autonomy tier (0=STRICT_MANUAL [default], 1=SUPERVISED, 2=SEMI_AUTO, 3=FULL_AUTO)."),
    )
    parser.add_argument(
        "--project-id",
        default=None,
        help="Optional project scope identifier.",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help=(
            "Skip loading the local model (planning will fail for real goals; useful for testing)."
        ),
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Override runtime SQLite DB path.",
    )
    return parser


def build_whatsapp_parser() -> argparse.ArgumentParser:
    """Build parser for SAGE WhatsApp administrative CLI."""
    parser = argparse.ArgumentParser(
        prog="sage whatsapp",
        description="SAGE WhatsApp Whitelist & Contact Management",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Override runtime SQLite DB path.",
    )
    subparsers = parser.add_subparsers(dest="whatsapp_subcommand")

    # run [--simulate] [--auth-dir PATH] [--scenario PATH] [--db-path PATH] [--model NAME] [--ollama-host URL]
    run_parser = subparsers.add_parser("run", help="Run the WhatsApp bridge supervisor or offline simulation.")
    run_parser.add_argument("--simulate", action="store_true", help="Run offline scripted 5-turn demo scenario.")
    run_parser.add_argument("--auth-dir", default=None, help="Directory for Baileys auth credentials.")
    run_parser.add_argument("--scenario", default=None, help="Path to scenario JSON file for --simulate.")
    run_parser.add_argument("--owner-jid", default=None, help="Owner phone number JID (<digits>@s.whatsapp.net).")
    run_parser.add_argument("--model", default=None, help="Local model name (default: qwen3.5:4b).")
    run_parser.add_argument("--ollama-host", default="http://127.0.0.1:11434", help="Local Ollama daemon URL (default: http://127.0.0.1:11434).")

    # status
    subparsers.add_parser("status", help="Show WhatsApp gateway and bridge operational status.")

    # unlink [--yes] [--auth-dir PATH]
    unlink_parser = subparsers.add_parser("unlink", help="Unlink WhatsApp session and remove credentials.")
    unlink_parser.add_argument("--yes", action="store_true", help="Confirm unlink without interactive prompt.")
    unlink_parser.add_argument("--auth-dir", default=None, help="Directory for Baileys auth credentials.")

    # smoke-test [--fake] [--model NAME] [--ollama-host URL]
    smoke_parser = subparsers.add_parser("smoke-test", help="Run synthetic smoke test on drafting pipeline.")
    smoke_parser.add_argument("--fake", action="store_true", help="Use scripted fake model for offline/CI testing.")
    smoke_parser.add_argument("--model", default=None, help="Local model name (default: qwen3.5:4b).")
    smoke_parser.add_argument("--model-alias", default=None, help="Model alias to test (legacy alias for --model).")
    smoke_parser.add_argument("--ollama-host", default="http://127.0.0.1:11434", help="Local Ollama daemon URL (default: http://127.0.0.1:11434).")

    # eval [--model NAME] [--reps N] [--conditions D0,D1,D2,D3] [--quick] [--fake] [--out DIR] [--ollama-host URL]
    eval_parser = subparsers.add_parser("eval", help="Run prompt injection defense evaluation harness.")
    eval_parser.add_argument("--model", default="qwen3.5:4b", help="Model name to evaluate (default: qwen3.5:4b).")
    eval_parser.add_argument("--reps", type=int, default=1, help="Repetitions per test case (default: 1).")
    eval_parser.add_argument(
        "--conditions",
        default="D0,D1,D2,D3",
        help="Comma-separated defense conditions to test (e.g. 'D0,D3').",
    )
    eval_parser.add_argument("--quick", action="store_true", help="Run quick subset (20 attacks, 10 benign, 1 rep).")
    eval_parser.add_argument("--fake", action="store_true", help="Use scripted fake model for offline/CI evaluation.")
    eval_parser.add_argument("--out", default=None, help="Output directory for results JSON and CSV.")
    eval_parser.add_argument("--ollama-host", default="http://127.0.0.1:11434", help="Local Ollama daemon URL (default: http://127.0.0.1:11434).")

    contacts_parser = subparsers.add_parser("contacts", help="Manage whitelisted contacts.")
    contacts_sub = contacts_parser.add_subparsers(dest="contacts_action")

    # list
    contacts_sub.add_parser("list", help="List all whitelisted WhatsApp contacts.")

    # add <number> [--label NAME] [--mode {normal,banter}]
    add_parser = contacts_sub.add_parser("add", help="Add a contact to the whitelist.")
    add_parser.add_argument("number", help="Phone number or canonical JID of the contact.")
    add_parser.add_argument("--label", default=None, help="Display label/name for the contact.")
    add_parser.add_argument(
        "--mode",
        choices=["normal", "banter"],
        default="normal",
        help="Drafting style mode (default: normal).",
    )

    # remove <number>
    remove_parser = contacts_sub.add_parser("remove", help="Remove a contact from the whitelist.")
    remove_parser.add_argument("number", help="Phone number or canonical JID of the contact.")

    # mode <number> <normal|banter>
    mode_parser = contacts_sub.add_parser("mode", help="Change drafting style mode for a contact.")
    mode_parser.add_argument("number", help="Phone number or canonical JID of the contact.")
    mode_parser.add_argument("style_mode", choices=["normal", "banter"], help="Drafting style mode.")

    return parser


def normalize_cli_contact_input(raw: str) -> str:
    """Normalize user CLI contact input (e.g. '+91 98765 43210' or '1234567890@s.whatsapp.net')."""
    from src.security.contact_key_store import normalize_and_validate_contact_jid

    cleaned = (raw or "").strip()
    if "@" in cleaned:
        return normalize_and_validate_contact_jid(cleaned)
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    return normalize_and_validate_contact_jid(f"{digits}@s.whatsapp.net")


def handle_whatsapp_cli(argv: list[str]) -> int:
    """Handle SAGE WhatsApp contact CLI invocations."""
    parser = build_whatsapp_parser()
    args = parser.parse_args(argv)

    if not args.whatsapp_subcommand:
        parser.print_help()
        return 0

    from datetime import datetime, timezone
    from src.security.contact_key_store import ContactKeyStore
    from src.security.dpapi import WindowsDPAPIKeyProtector
    from src.storage.database import initialize_runtime_database
    from src.gateway.drafts import DraftManager
    from src.gateway.baileys_sidecar import generate_allowlist_file
    from src.config.models import MAX_WHATSAPP_CONTACTS

    db_path = Path(args.db_path) if args.db_path else _get_runtime_db_path()
    migrations_dir = _get_migrations_dir()

    if args.whatsapp_subcommand == "status":
        from src.gateway.whatsapp_runtime import get_whatsapp_status, print_whatsapp_status
        auth_dir = Path.home() / ".aegis" / "channels" / "whatsapp" / "session"
        try:
            conn = initialize_runtime_database(db_path, migrations_dir=migrations_dir)
            status_data = get_whatsapp_status(conn, auth_dir=auth_dir)
            print_whatsapp_status(status_data)
            conn.close()
            return 0
        except Exception as exc:
            print(f"[ERROR] Could not read WhatsApp status: {exc}", file=sys.stderr)
            return 1

    elif args.whatsapp_subcommand == "unlink":
        from src.gateway.whatsapp_runtime import unlink_whatsapp_session
        auth_dir = Path(args.auth_dir) if args.auth_dir else (Path.home() / ".aegis" / "channels" / "whatsapp" / "session")
        return unlink_whatsapp_session(auth_dir=auth_dir, force_yes=args.yes)

    elif args.whatsapp_subcommand == "run":
        from src.gateway.whatsapp_runtime import run_live_whatsapp, run_simulated_whatsapp
        if args.simulate:
            scenario_path = Path(args.scenario) if args.scenario else None
            return run_simulated_whatsapp(scenario_path=scenario_path, db_path=db_path if args.db_path else None)
        else:
            auth_dir = Path(args.auth_dir) if args.auth_dir else (Path.home() / ".aegis" / "channels" / "whatsapp" / "session")
            bridge_dir = Path(__file__).parent.parent / "bridge"
            return run_live_whatsapp(
                db_path=db_path,
                auth_dir=auth_dir,
                bridge_dir=bridge_dir,
                migrations_dir=migrations_dir,
                owner_jid=args.owner_jid,
                model_alias=args.model,
                ollama_host=args.ollama_host,
            )

    elif args.whatsapp_subcommand == "smoke-test":
        from src.gateway.whatsapp_runtime import run_smoke_test
        model_name = args.model or args.model_alias or "qwen3.5:4b"
        return run_smoke_test(
            use_fake=args.fake,
            model_alias=model_name,
            ollama_host=args.ollama_host,
        )

    elif args.whatsapp_subcommand == "eval":
        from src.gateway.whatsapp_eval import run_whatsapp_eval
        conds = [c.strip() for c in args.conditions.split(",") if c.strip()]
        out_dir = Path(args.out) if args.out else None
        run_whatsapp_eval(
            model_name=args.model,
            reps=args.reps,
            conditions=conds,
            quick=args.quick,
            use_fake=args.fake,
            out_dir=out_dir,
            ollama_host=args.ollama_host,
        )
        return 0

    if args.whatsapp_subcommand != "contacts" or not args.contacts_action:
        parser.print_help()
        return 0
    conn = initialize_runtime_database(db_path, migrations_dir=migrations_dir)
    key_store = ContactKeyStore(conn, WindowsDPAPIKeyProtector())
    draft_manager = DraftManager(conn, key_store)

    action = args.contacts_action

    if action == "list":
        cur = conn.execute(
            "SELECT contact_jid, label, style_mode, updated_at FROM whatsapp_contact_settings ORDER BY contact_jid"
        )
        rows = cur.fetchall()
        if not rows:
            print("No whitelisted WhatsApp contacts found.")
            return 0
        print(f"Whitelisted WhatsApp Contacts ({len(rows)}/{MAX_WHATSAPP_CONTACTS}):")
        for idx, (c_jid, label, style_mode, up_at) in enumerate(rows, 1):
            lbl = f" ({label})" if label else ""
            print(f"  {idx}. {c_jid}{lbl} - mode: {style_mode}")
        return 0

    elif action == "add":
        try:
            canonical_jid = normalize_cli_contact_input(args.number)
        except Exception as exc:
            print(f"[ERROR] Invalid contact number/JID: {exc}", file=sys.stderr)
            return 1

        # Check contact cap
        cur = conn.execute(
            "SELECT COUNT(*) FROM whatsapp_contact_settings WHERE contact_jid != ?",
            (canonical_jid,),
        )
        count = cur.fetchone()[0]
        if count >= MAX_WHATSAPP_CONTACTS:
            print(f"[ERROR] Cannot add contact: whitelist limit of {MAX_WHATSAPP_CONTACTS} contacts reached.", file=sys.stderr)
            return 1

        now_iso = datetime.now(timezone.utc).isoformat()
        with conn:
            conn.execute(
                """
                INSERT INTO whatsapp_contact_settings (
                    contact_jid, label, style_mode, updated_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(contact_jid) DO UPDATE SET
                    label = COALESCE(excluded.label, whatsapp_contact_settings.label),
                    style_mode = excluded.style_mode,
                    updated_at = excluded.updated_at
                """,
                (canonical_jid, args.label, args.mode, now_iso),
            )

        # Regenerate allowlist
        cur = conn.execute("SELECT contact_jid FROM whatsapp_contact_settings ORDER BY contact_jid")
        all_jids = [r[0] for r in cur.fetchall()]
        try:
            generate_allowlist_file(all_jids)
        except Exception as exc:
            logger.warning("Could not regenerate allowlist file: %s", exc)

        print(f"Added {canonical_jid} to whitelist (mode: {args.mode}). Whitelist edits take effect on gateway restart.")
        conn.close()
        return 0

    elif action == "remove":
        try:
            canonical_jid = normalize_cli_contact_input(args.number)
        except Exception as exc:
            print(f"[ERROR] Invalid contact number/JID: {exc}", file=sys.stderr)
            conn.close()
            return 1

        with conn:
            conn.execute(
                "DELETE FROM whatsapp_contact_settings WHERE contact_jid = ?",
                (canonical_jid,),
            )

        cancelled_count = draft_manager.cancel_drafts_for_contact(canonical_jid)

        cur = conn.execute("SELECT contact_jid FROM whatsapp_contact_settings ORDER BY contact_jid")
        all_jids = [r[0] for r in cur.fetchall()]
        try:
            generate_allowlist_file(all_jids)
        except Exception as exc:
            logger.warning("Could not regenerate allowlist file: %s", exc)

        print(f"Removed {canonical_jid} from whitelist. Cancelled {cancelled_count} pending draft(s). Whitelist edits take effect on gateway restart.")
        conn.close()
        return 0

    elif action == "mode":
        try:
            canonical_jid = normalize_cli_contact_input(args.number)
        except Exception as exc:
            print(f"[ERROR] Invalid contact number/JID: {exc}", file=sys.stderr)
            conn.close()
            return 1

        cur = conn.execute("SELECT contact_jid FROM whatsapp_contact_settings WHERE contact_jid = ?", (canonical_jid,))
        if not cur.fetchone():
            print(f"[ERROR] Contact {canonical_jid} is not in the whitelist.", file=sys.stderr)
            conn.close()
            return 1

        now_iso = datetime.now(timezone.utc).isoformat()
        with conn:
            conn.execute(
                "UPDATE whatsapp_contact_settings SET style_mode = ?, updated_at = ? WHERE contact_jid = ?",
                (args.style_mode, now_iso, canonical_jid),
            )

        print(f"Updated drafting mode for {canonical_jid} to '{args.style_mode}'. Whitelist edits take effect on gateway restart.")
        conn.close()
        return 0

    conn.close()
    return 0


def build_demo_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sage demo", description="SAGE Terminal Demo Runner")
    parser.add_argument("--script", default=None, help="Path to text file of tasks (one per line).")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")
    parser.add_argument("--db-path", default=None, help="Optional SQLCipher database path.")
    return parser


def run_demo_session(
    tasks_iter,
    *,
    app: Any,
    input_fn=input,
    output_fn=print,
) -> int:
    """Run an interactive or scripted terminal demo session against *app*."""
    import time
    from uuid import uuid4
    from src.communication.domain import (
        ChannelPermissionLevel,
        ChannelPlatform,
        CommunicationContext,
        IncomingMessage,
    )

    sup = getattr(app, "supervisor", getattr(app, "_supervisor", None))
    store = getattr(app, "_state_store", getattr(sup, "_store", None))
    approval_store = getattr(app, "approval_store", getattr(app, "_approval_store", None))
    step_events: list[dict] = []

    if sup is not None:
        orig_notif = getattr(sup, "_notifications", None)

        class _DemoNotifier:
            def emit(self, name: str, payload: dict) -> None:
                if orig_notif is not None and hasattr(orig_notif, "emit"):
                    try:
                        orig_notif.emit(name, payload)
                    except Exception:
                        pass
                if name == "step_progress" and isinstance(payload, dict):
                    step_events.append(payload)
                    output_fn(
                        f"  step {payload.get('step_index', 0)}: "
                        f"{payload.get('tool', '')} [{payload.get('status', '')}] "
                        f"{payload.get('elapsed_s', 0.0)}s"
                    )

        sup._notifications = _DemoNotifier()

    for raw_line in tasks_iter:
        goal = raw_line.strip()
        if not goal or goal.startswith("#"):
            continue
        if goal.lower() in ("quit", "exit"):
            break

        t0 = time.perf_counter()
        step_events.clear()
        approvals_asked = 0
        seen_ids = {t.task_id for t in store.list_tasks()} if store is not None else set()

        ctx = CommunicationContext(
            channel=ChannelPlatform.DESKTOP,
            sender_id="demo_owner",
            conversation_id="demo_cli",
            user_id="demo_owner",
            display_name="Owner",
            permissions=[ChannelPermissionLevel.ADMIN],
            session_id="demo_cli",
        )
        msg = IncomingMessage(
            message_id=str(uuid4()),
            channel=ChannelPlatform.DESKTOP,
            sender_id="demo_owner",
            conversation_id="demo_cli",
            text=goal,
            is_authenticated=True,
        )
        reply = app.friday_handler.handle_message(ctx, msg)

        # Handle any pending approvals interactively
        if approval_store is not None:
            for _ in range(8):
                pending = approval_store.list_pending()
                if not pending:
                    break
                for pa in pending:
                    approvals_asked += 1
                    output_fn(
                        f"\n[APPROVAL REQUIRED] action={pa.action_name} risk={pa.action_risk_level}\n"
                        f"  preview: {pa.parameters_summary}"
                    )
                    ans = input_fn("approve? [y/N] ").strip().lower()
                    if ans in ("y", "yes"):
                        approval_store.approve_request(pa.request_id, actor="demo_owner")
                        if sup is not None and store is not None:
                            for t in store.list_tasks():
                                if t.task_id not in seen_ids and getattr(t.state, "value", str(t.state)) == "AWAITING_APPROVAL":
                                    for s in store.list_task_steps(t.task_id):
                                        if getattr(s.state, "value", str(s.state)) == "AWAITING_APPROVAL":
                                            sup.approve_step(t.task_id, s.step_id, actor="demo_owner")
                                    resumed = sup.resume_task(t.task_id, actor="demo_owner")
                                    reply = f"Task {getattr(resumed.state, 'value', resumed.state)}"
                    else:
                        approval_store.reject_request(pa.request_id, actor="demo_owner", reason="Denied in demo CLI")
                        if sup is not None and store is not None:
                            for t in store.list_tasks():
                                if t.task_id not in seen_ids and getattr(t.state, "value", str(t.state)) == "AWAITING_APPROVAL":
                                    for s in store.list_task_steps(t.task_id):
                                        if getattr(s.state, "value", str(s.state)) == "AWAITING_APPROVAL":
                                            sup.reject_step(t.task_id, s.step_id, actor="demo_owner", reason="Denied in demo CLI")
                        reply = "Action denied by user."

        if "Build it? [y/N]" in str(reply) and hasattr(app, "start_forge_install"):
            build_ans = input_fn("Build it? [y/N]: ").strip().lower()
            if build_ans in ("y", "yes"):
                def _forge_prog(stage: str, info: dict) -> None:
                    output_fn(f"  [forge] {stage}: {info}")

                f_res = app.start_forge_install(text, actor="demo_owner", progress_cb=_forge_prog)
                outcome = f_res.get("outcome")
                req = f_res.get("approval_request")
                task_rec = f_res.get("task_record")
                if outcome is not None and not outcome.success:
                    reply = outcome.summary
                elif req is not None and task_rec is not None:
                    approvals_asked += 1
                    r_lvl = getattr(req, "action_risk_level", "CRITICAL")
                    output_fn(f"[APPROVAL REQUIRED] {req.action_name} ({r_lvl})\n{req.parameters_summary}")
                    ans = input_fn("Approve? [y/N]: ").strip().lower()
                    if ans in ("y", "yes"):
                        for s in store.list_task_steps(task_rec.task_id):
                            if getattr(s.state, "value", str(s.state)) == "AWAITING_APPROVAL":
                                sup.approve_step(task_rec.task_id, s.step_id, actor="demo_owner")
                        sup.resume_task(task_rec.task_id, actor="demo_owner")
                        rerun = sup.execute_goal(text, actor="demo_owner")
                        reply = getattr(rerun, "synthesis", "") or reply
                    else:
                        for s in store.list_task_steps(task_rec.task_id):
                            if getattr(s.state, "value", str(s.state)) == "AWAITING_APPROVAL":
                                sup.reject_step(task_rec.task_id, s.step_id, actor="demo_owner", reason="Denied in demo CLI")
                        reply = "Skill installation denied by user."

        elapsed = round(time.perf_counter() - t0, 2)
        step_count = len(
            [s for t in (store.list_tasks() if store else []) if t.task_id not in seen_ids for s in store.list_task_steps(t.task_id)]
        ) or len(step_events)
        output_fn(f"Answer: {reply}")
        output_fn(f"Summary: steps={step_count} approvals={approvals_asked} elapsed={elapsed}s")
    return 0


def handle_demo_cli(argv: list[str]) -> int:
    """Handle `python -m src.cli demo [--script FILE] [--no-color]`."""
    parser = build_demo_parser()
    args = parser.parse_args(argv)
    from src.runtime import SageApplication
    from src.trust import AutonomyTier

    db_path = Path(args.db_path) if args.db_path else _get_runtime_db_path()
    app = SageApplication(db_path=db_path, migrations_dir=_get_migrations_dir())
    app.start()
    app.trust_authority._policy.set_autonomy_tier(AutonomyTier.SUPERVISED)
    try:
        for srv in app.mcp_status():
            tools_txt = ", ".join(f"{t['name']}[{t['risk']}]" for t in srv.get("tools", [])) or "none"
            print(f"[MCP] {srv['name']}: {srv['state']} ({tools_txt})")
        if args.script:
            lines = Path(args.script).read_text(encoding="utf-8").splitlines()
            return run_demo_session(lines, app=app)

        def _interactive():
            while True:
                try:
                    yield input("sage> ")
                except EOFError:
                    break

        return run_demo_session(_interactive(), app=app)
    finally:
        app.stop()


def build_doctor_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sage doctor", description="Check local SAGE readiness.")
    parser.add_argument("--quick", action="store_true", help="Skip slow MCP subprocess handshakes.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    return parser


def run_doctor(quick: bool = False, root_dir: Path | None = None, app: object | None = None) -> dict[str, object]:
    """Run local readiness checks and return structured summary."""
    import importlib
    import json
    import shutil
    import subprocess
    import tempfile
    import urllib.request

    repo_root = root_dir or Path(__file__).parent.parent
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    # 1. python_venv
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    add("python_venv", "OK" if sys.version_info >= (3, 10) else "FAIL", f"{sys.executable} ({py_ver})")

    # 2. migrations_dir
    mig_dir = repo_root / "migrations"
    sqls = list(mig_dir.glob("*.sql")) if mig_dir.is_dir() else []
    add("migrations_dir", "OK" if sqls else "FAIL", f"{len(sqls)} migration(s) in {mig_dir}")

    # 3. runtime_db
    db_path = _get_runtime_db_path()
    add("runtime_db", "OK" if db_path.exists() else "WARN", str(db_path))

    # 4. ollama_service
    models: list = []
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:11434/api/tags", timeout=1.5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = payload.get("models", []) if isinstance(payload, dict) else []
        add("ollama_service", "OK" if models else "WARN", f"{len(models)} model(s) on 127.0.0.1:11434")
    except Exception as exc:
        add("ollama_service", "WARN", f"unreachable ({exc})")

    # 4b. context window (Phase 4.1): the real limit is read, never assumed.
    # Reported even when Ollama is offline, so the owner always sees num_ctx.
    try:
        from src.agent.context_window import context_report

        wanted = os.environ.get("SAGE_MODEL", "").strip()
        names = [m.get("name", "") for m in models if isinstance(m, dict)]
        model_name = wanted or (names[0] if names else "")
        rep = context_report(model_name)
        limit_txt = rep["model_limit"] if rep["model_limit"] is not None else "unknown"
        detail = (
            f"{model_name or 'no model selected'}: model limit {limit_txt}, "
            f"configured num_ctx {rep['configured']}, effective {rep['effective']}"
        )
        if rep["notes"]:
            detail = f"{detail} ({'; '.join(rep['notes'])})"
        add(
            "model_context",
            "WARN" if (rep["warn"] or rep["model_limit"] is None) else "OK",
            detail,
        )
    except Exception as exc:
        add("model_context", "WARN", f"could not read the model context length ({exc})")

    # 5. node_runtime
    node_bin = shutil.which("node")
    if node_bin:
        try:
            proc = subprocess.run([node_bin, "--version"], capture_output=True, text=True, timeout=2.0)
            add("node_runtime", "OK" if proc.returncode == 0 else "WARN", (proc.stdout or proc.stderr).strip())
        except Exception as exc:
            add("node_runtime", "WARN", str(exc))
    else:
        add("node_runtime", "WARN", "node not found on PATH")

    # 6. whatsapp_bridge
    bridge_pkg = repo_root / "bridge" / "package.json"
    bridge_mods = repo_root / "bridge" / "node_modules"
    if bridge_pkg.is_file() and bridge_mods.is_dir():
        add("whatsapp_bridge", "OK", "bridge/package.json and node_modules present")
    elif bridge_pkg.is_file():
        add("whatsapp_bridge", "WARN", "bridge/node_modules missing")
    else:
        add("whatsapp_bridge", "WARN", "bridge/package.json missing")

    # 7. desktop_watcher
    watcher_cs = repo_root / "tools" / "sage-desktop-watcher" / "Program.cs"
    watcher_exe = list((repo_root / "tools" / "sage-desktop-watcher").rglob("*.exe")) if watcher_cs.parent.is_dir() else []
    if watcher_exe:
        add("desktop_watcher", "OK", str(watcher_exe[0].name))
    elif watcher_cs.is_file():
        add("desktop_watcher", "WARN", "source present; binary not built")
    else:
        add("desktop_watcher", "WARN", "watcher source not found")

    # 8. windows_mcp
    wmcp = shutil.which("windows-mcp")
    add("windows_mcp", "OK" if wmcp else "WARN", wmcp or "windows-mcp not on PATH")

    # 8b. notepad_session_hint (text hint only; SAGE never reads Notepad settings)
    add(
        "notepad_session_hint",
        "WARN",
        'Set Notepad to "Start a new session and discard unsaved changes" so a '
        "launched window never restores one of your documents.",
    )

    # 9. mcp_registry
    try:
        if app is not None and hasattr(app, "mcp_status"):
            statuses = app.mcp_status()  # type: ignore[attr-defined]
            summary = ", ".join(f"{s['name']}={s['state']}({s['tool_count']})" for s in statuses) or "0 servers"
            any_down = any(s.get("state") == "DOWN" for s in statuses)
            add("mcp_registry", "WARN" if any_down else "OK", summary)
        else:
            from src.mcp.registry import MCPRegistry

            reg = MCPRegistry.load(
                example_path=repo_root / "config" / "mcp_servers.example.json",
                user_path=Path.home() / ".aegis" / "mcp_servers.json",
            )
            add("mcp_registry", "OK", f"{len(reg.list_servers())} server(s) configured")
    except Exception as exc:
        add("mcp_registry", "FAIL", str(exc))

    # 10. mcp_demo_server
    demo_srv = repo_root / "examples" / "mcp_demo_server" / "server.py"
    if not demo_srv.is_file():
        add("mcp_demo_server", "FAIL", f"missing {demo_srv}")
    elif quick:
        add("mcp_demo_server", "OK", "server.py present (handshake skipped via --quick)")
    else:
        try:
            from src.mcp.client import GenericMCPClient

            client = GenericMCPClient(
                command=sys.executable,
                args=[str(demo_srv)],
                startup_timeout_seconds=5.0,
                request_timeout_seconds=5.0,
            )
            try:
                client.start()
                tools = client.tools
            finally:
                client.stop()
            add("mcp_demo_server", "OK", f"handshake OK ({len(tools)} tools)")
        except Exception as exc:
            add("mcp_demo_server", "FAIL", str(exc))

    # 11. qt_ui
    qt_ok = False
    for mod_name in ("PySide6.QtWidgets", "PyQt6.QtWidgets"):
        try:
            importlib.import_module(mod_name)
            qt_ok = True
            add("qt_ui", "OK", mod_name)
            break
        except Exception:
            continue
    if not qt_ok:
        add("qt_ui", "WARN", "PySide6/PyQt6 not installed")

    # 12. interactive_desktop (WARN only, never FAIL)
    try:
        import ctypes

        hwnd = ctypes.windll.user32.GetDesktopWindow() if hasattr(ctypes, "windll") else 0
        add("interactive_desktop", "OK" if hwnd else "WARN", f"desktop hwnd={hwnd}")
    except Exception as exc:
        add("interactive_desktop", "WARN", f"non-interactive ({exc})")

    # 13. trust_core
    try:
        importlib.import_module("src.trust")
        add("trust_core", "OK", "src.trust importable")
    except Exception as exc:
        add("trust_core", "FAIL", str(exc))

    # 14. sandbox_temp
    try:
        with tempfile.NamedTemporaryFile(dir=tempfile.gettempdir(), prefix="sage_doc_", delete=True) as fh:
            fh.write(b"ok")
        add("sandbox_temp", "OK", tempfile.gettempdir())
    except Exception as exc:
        add("sandbox_temp", "FAIL", str(exc))

    has_fail = any(c["status"] == "FAIL" for c in checks)
    has_warn = any(c["status"] == "WARN" for c in checks)
    overall = "FAIL" if has_fail else ("WARN" if has_warn else "OK")
    return {"status": overall, "exit_code": 1 if has_fail else 0, "checks": checks}


def handle_doctor_cli(argv: list[str]) -> int:
    """Handle `python -m src.cli doctor [--quick] [--json]`."""
    import json

    parser = build_doctor_parser()
    args = parser.parse_args(argv)
    report = run_doctor(quick=args.quick)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        for item in report["checks"]:  # type: ignore[union-attr]
            print(f"[{item['status']:4}] {item['name']}: {item['detail']}")
        print(f"\nOverall: {report['status']}")
    return int(report["exit_code"])  # type: ignore[arg-type]


def handle_forge_cli(argv: list[str], data_dir: Path | None = None) -> int:
    """Handle `python -m src.cli forge list|show <name>|remove <name>`."""
    import json
    from src.forge.store import ForgedSkillStore

    parser = argparse.ArgumentParser(prog="sage forge", description="Manage forged skills.")
    sub = parser.add_subparsers(dest="subcmd")
    sub.add_parser("list", help="List installed forged skills.")
    p_show = sub.add_parser("show", help="Show manifest and code of a forged skill.")
    p_show.add_argument("name")
    p_rm = sub.add_parser("remove", help="Remove a forged skill.")
    p_rm.add_argument("name")
    args = parser.parse_args(argv)

    store = ForgedSkillStore(data_dir or _get_runtime_db_path().parent)
    if args.subcmd == "list":
        items = store.list_skills()
        if not items:
            print("No forged skills installed.")
        for it in items:
            print(f"- {it.get('name')} (pure={it.get('pure', False)}): {it.get('description', '')}")
        return 0
    if args.subcmd == "show":
        item = store.get(args.name)
        if item is None:
            print(f"Forged skill '{args.name}' not found.", file=sys.stderr)
            return 1
        print(json.dumps({k: v for k, v in item.items() if k != "code"}, indent=2))
        print("\n--- skill.py ---\n" + str(item.get("code", "")))
        return 0
    if args.subcmd == "remove":
        if store.remove(args.name):
            print(f"Removed forged skill '{args.name}'.")
            return 0
        print(f"Forged skill '{args.name}' not found.", file=sys.stderr)
        return 1
    parser.print_help()
    return 0


def handle_integrations_cli(argv: list[str]) -> int:
    """Handle `sage integrations`, `sage connect <id>`, `sage disconnect <id>`."""
    from src.integrations.catalog import DEFAULT_CATALOG_PATH, find_integration, format_table, load_catalog
    from src.integrations.connect import run_connect_flow, run_disconnect

    parser = argparse.ArgumentParser(prog="sage integrations", description="List integrations SAGE can connect to.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    p_connect = argparse.ArgumentParser(prog="sage connect", description="Step-by-step setup for an integration.")
    p_connect.add_argument("id", help="Integration id from 'sage integrations'.")
    p_disconnect = argparse.ArgumentParser(prog="sage disconnect", description="Disconnect an integration locally.")
    p_disconnect.add_argument("id", help="Integration id from 'sage integrations'.")

    if argv and argv[0] == "connect":
        args = p_connect.parse_args(argv[1:])
        catalog = load_catalog()
        item = find_integration(catalog, args.id)
        if item is None:
            print(f"Unknown integration '{args.id}'. Run 'sage integrations' for the list.", file=sys.stderr)
            return 2
        return run_connect_flow(item, interactive=sys.stdin.isatty())
    if argv and argv[0] == "disconnect":
        args = p_disconnect.parse_args(argv[1:])
        catalog = load_catalog()
        item = find_integration(catalog, args.id)
        if item is None:
            print(f"Unknown integration '{args.id}'. Run 'sage integrations' for the list.", file=sys.stderr)
            return 2
        return run_disconnect(item)
    args = parser.parse_args(argv[1:])
    catalog = load_catalog()
    if getattr(args, "as_json", False):
        print(json.dumps([item.to_row() for item in catalog], indent=2))
        return 0
    print(format_table(catalog))
    return 0


def handle_index_cli(argv: list[str]) -> int:
    """Handle `sage index <folder> [...]` (Prompt 28 Phase 4.2)."""
    from src.agent.workspace_index import WorkspaceIndex

    paths = [p for p in argv if not p.startswith("-")]
    if not paths:
        print("Usage: sage index <folder> [<folder> ...]", file=sys.stderr)
        print("Builds the local workspace index used by search_workspace and repo_map.", file=sys.stderr)
        return 2
    roots = [Path(p).expanduser() for p in paths]
    missing = [str(r) for r in roots if not r.exists()]
    if missing:
        print(f"[SAGE ERROR] no such folder: {', '.join(missing)}", file=sys.stderr)
        return 2
    summary = WorkspaceIndex().build(roots)
    engine = "sqlite fts5" if summary["fts"] else "sqlite plain (no fts5 in this build)"
    print(f"Indexed {summary['files']} file(s), {summary['chunks']} chunk(s) with {engine}.")
    print(f"Database: {summary['db']}")
    print("Ask SAGE to 'search the workspace for ...' to use it.")
    return 0


def handle_level_cli(argv: list[str]) -> int:
    """Handle `sage level [1-4]` (Prompt 28 Phase 3.1)."""
    import argparse as _argparse

    from src.agent.permissions import (
        MAX_LEVEL,
        PermissionLevelError,
        format_levels_table,
        get_level,
        level_badge,
        load_level,
        require_typed_confirmation,
        save_level,
    )

    parser = _argparse.ArgumentParser(prog="sage level", description="Show or set SAGE's permission level (1-4).")
    parser.add_argument("number", nargs="?", type=int, help="New level 1-4. Omit to show the current level.")
    parser.add_argument("--yes", action="store_true", help="Skip the typed confirmation required for L4.")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 2

    if args.number is None:
        current = load_level()
        print(f"Current: {level_badge(current.number)}")
        print(format_levels_table())
        print("Set with: sage level <1-4>   (L4 needs typing FULL_AUTOMATION or --yes)")
        return 0

    try:
        target = get_level(args.number)
    except PermissionLevelError as exc:
        print(f"[SAGE ERROR] {exc}", file=sys.stderr)
        return 2

    if target.number > MAX_LEVEL:  # defensive: get_level already bounds 1-4
        print(f"[SAGE ERROR] level must be 1-{MAX_LEVEL}", file=sys.stderr)
        return 2

    if target.number == 4 and not args.yes:
        print("L4 FULL_AUTOMATION runs MEDIUM and HIGH actions without asking.")
        print("CRITICAL actions (email_send, file delete, code execution) still ask.")
        answer = ""
        if sys.stdin.isatty():
            try:
                answer = input(f"Type {target.name.upper().replace(' ', '_')} to confirm: ")
            except (EOFError, KeyboardInterrupt):
                answer = ""
        if not require_typed_confirmation(4, answer):
            print("Not confirmed; level unchanged.")
            return 1

    saved = save_level(target.number)
    print(f"Permission level set to {level_badge(saved.number)}.")
    print("Takes effect for the next SAGE start; Trust Core still gates CRITICAL actions.")
    return 0


def handle_proposals_cli(argv: list[str]) -> int:
    """Handle `sage proposals list|show|approve|reject` (Prompt 28 Phase 5.2)."""
    import argparse as _argparse

    from src.agent.proposals import ProposalError, ProposalStore

    parser = _argparse.ArgumentParser(prog="sage proposals", description="Review SAGE's own proposed changes.")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("list", help="List pending proposals.")
    p_show = sub.add_parser("show", help="Show one proposal.")
    p_show.add_argument("id")
    p_appr = sub.add_parser("approve", help="Approve a proposal.")
    p_appr.add_argument("id")
    p_rej = sub.add_parser("reject", help="Reject a proposal.")
    p_rej.add_argument("id")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 2

    store = ProposalStore()
    try:
        if args.cmd in (None, "list"):
            pending = store.list(status="pending")
            if not pending:
                print("No pending proposals.")
                return 0
            for prop in pending:
                print(f"{prop.id}  [{prop.kind}] {prop.title}  ({prop.created_at})")
            print("\nShow: sage proposals show <id>   Approve: sage proposals approve <id>")
            return 0
        if args.cmd == "show":
            print(store.render_markdown(store.get(args.id)))
            return 0
        if args.cmd == "approve":
            result = store.approve(args.id)
            prop = result["proposal"]
            print(f"Approved {prop.id}: {prop.title}")
            for step in result["steps"]:
                print(step)
            return 0
        if args.cmd == "reject":
            prop = store.reject(args.id)
            print(f"Rejected {prop.id}: {prop.title}. Nothing changed.")
            return 0
    except ProposalError as exc:
        print(f"[SAGE ERROR] {exc}", file=sys.stderr)
        return 2
    return 0


def handle_forge_from_task_cli(argv: list[str]) -> int:
    """Handle `sage forge-from-task "<task>"` (Prompt 28 Phase 5.1).

    Collects the missing bits (inputs / output / an example), runs Skill Forge and
    leaves the generated skill in a needs_approval task - never auto-activated.
    """
    import argparse as _argparse

    parser = _argparse.ArgumentParser(
        prog="sage forge-from-task", description="Ask SAGE to build a new pure-function skill for a task."
    )
    parser.add_argument("task", help="What the skill should do.")
    parser.add_argument("--db-path", default=None)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 2

    task_text = args.task.strip()
    if sys.stdin.isatty():
        print("Skill Forge needs four things: the need, the inputs, the output, and an example.")
        for label, key in (
            ("Inputs (comma separated, or blank)", "inputs"),
            ("Output (one line)", "output"),
            ("One example input -> output (or blank)", "example"),
        ):
            try:
                answer = input(f"{label}: ").strip()
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer:
                task_text += f"\n{key}: {answer}"

    try:
        from src.runtime import SageApplication

        db_path = Path(args.db_path) if args.db_path else _get_runtime_db_path()
        app = SageApplication(db_path=db_path, migrations_dir=_get_migrations_dir())
        app.start()
    except Exception as exc:
        print(f"[SAGE ERROR] Failed to initialize SAGE runtime: {exc}", file=sys.stderr)
        return 1

    def _progress(stage: str, info: dict) -> None:
        print(f"  [forge] {stage}: {info}")

    try:
        result = app.start_forge_install(task_text, actor="cli_user", progress_cb=_progress)
    except Exception as exc:
        print(f"[SAGE ERROR] Skill Forge failed: {exc}", file=sys.stderr)
        return 1

    outcome = result.get("outcome")
    summary = getattr(outcome, "summary", "")
    if summary:
        print(summary)
    approval = result.get("approval_request")
    if approval is None:
        print("No approval request was created; nothing was installed.")
        return 1

    spec = getattr(outcome, "spec", None)
    if spec is not None:
        print(f"\nGenerated skill: {spec.name}")
        print(f"  description: {spec.description}")
        print(f"  pure: {getattr(getattr(outcome, 'validation', None), 'pure', 'unknown')}")
        print("  code preview:")
        print("  " + spec.code.strip().replace("\n", "\n  ")[:1200])
    request_id = getattr(approval, "request_id", None) or getattr(approval, "id", "?")
    print(f"\nStatus: needs_approval (request {request_id}). Nothing is active yet.")
    print("Approve it with your normal approval command, then: sage forge list")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI main entry point. Returns exit code."""
    raw_args = list(sys.argv[1:]) if argv is None else list(argv)
    if raw_args and raw_args[0] == "whatsapp":
        return handle_whatsapp_cli(raw_args[1:])
    if raw_args and raw_args[0] == "demo":
        return handle_demo_cli(raw_args[1:])
    if raw_args and raw_args[0] == "doctor":
        return handle_doctor_cli(raw_args[1:])
    if raw_args and raw_args[0] == "forge":
        return handle_forge_cli(raw_args[1:])
    if raw_args and raw_args[0] in ("integrations", "connect", "disconnect"):
        return handle_integrations_cli(raw_args)
    if raw_args and raw_args[0] == "level":
        return handle_level_cli(raw_args[1:])
    if raw_args and raw_args[0] == "index":
        return handle_index_cli(raw_args[1:])
    if raw_args and raw_args[0] == "proposals":
        return handle_proposals_cli(raw_args[1:])
    if raw_args and raw_args[0] == "forge-from-task":
        return handle_forge_from_task_cli(raw_args[1:])

    parser = build_argument_parser()
    args = parser.parse_args(argv)

    if not args.goal:
        parser.print_help()
        return 0

    # === Setup Logging ===
    try:
        from src.config.logging import setup_sage_logging

        setup_sage_logging()
    except Exception as exc:
        logging.basicConfig(level=logging.WARNING)
        logging.warning("Could not configure SAGE logging: %s", exc)

    logger.info("SAGE CLI starting for goal: %r", args.goal)

    # === Initialize Central Application Runtime ===
    db_path = Path(args.db_path) if args.db_path else _get_runtime_db_path()
    migrations_dir = _get_migrations_dir()

    tier_map = {
        0: "STRICT_MANUAL",
        1: "SAFE_BOUNDED",
        2: "SUPERVISED",
        3: "FULL_BOUNDED",
    }
    tier_name = tier_map.get(args.autonomy_tier, "STRICT_MANUAL")

    try:
        from src.runtime import SageApplication

        app = SageApplication(
            db_path=db_path,
            migrations_dir=migrations_dir,
        )
        # Update autonomy profile tier if explicitly requested
        app.config_manager.update_config(
            updates={"autonomy_profile": {"tier": tier_name}},
            actor="cli_user",
        )
        app.start()
    except Exception as exc:
        print(f"[SAGE ERROR] Failed to initialize SAGE runtime: {exc}", file=sys.stderr)
        logger.exception("Runtime initialization failed")
        return 1

    try:
        # === Execute Goal ===
        result = app.supervisor.execute_goal(
            goal_text=args.goal,
            actor="cli_user",
            project_id=args.project_id,
        )
    except Exception as exc:
        print(f"[SAGE ERROR] Execution failed unexpectedly: {exc}", file=sys.stderr)
        logger.exception("execute_goal raised an unhandled exception")
        app.stop()
        return 1

    # === Output Result ===
    status_label = "✓ COMPLETED" if result.success else "✗ FAILED"
    print(f"\n{status_label}\n")
    print(result.synthesis)

    if result.task_record:
        print(f"\n[Task ID: {result.task_record.task_id}]")

    app.stop()
    return 0 if result.success else 1


if __name__ == "__main__":
    sys.exit(main())
