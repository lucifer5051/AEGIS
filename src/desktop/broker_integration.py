"""SAGE Windows Desktop Automation Subsystem -- Tool Broker Integration.

Registers restricted Windows MCP tools with SAGE's central ToolBroker and TrustCore.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional

from src.desktop.errors import DesktopAutomationError, DesktopSecurityError
from src.desktop.foreground import get_foreground_window
from src.desktop.mcp_client import WindowsMCPClient
from src.desktop.policy import (
    CANONICAL_TOOL_MAP,
    DESKTOP_FOCUS_DRIFT,
    WINDOWS_CONTROL_STEP_POLICY,
    WindowsDesktopToolPolicy,
    resolve_hwnd_process,
)
from src.models.errors import redact_secrets_from_text
from src.tools.broker import ToolBroker
from src.tools.errors import ToolExecutionError, ToolSandboxError
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.trust.audit import AuditDecision, AuditEventType
from src.trust.capability import ActionRisk, ResourceScope

INTERACT_TOOLS = frozenset({
    "windows.click",
    "windows.type",
    "windows.scroll",
    "windows.move",
    "windows.shortcut",
    "windows.invoke",
})

logger = logging.getLogger(__name__)


def build_tool_parameters(sage_name: str) -> List[ToolParameterSchema]:
    """Define deterministic parameter schemas for desktop automation tools."""
    short_name = sage_name.split(".")[-1]

    if short_name == "snapshot":
        return [
            ToolParameterSchema(
                name="target_window",
                param_type=ParamType.STRING,
                required=False,
                description="Optional numeric window handle (hwnd) from display_inventory. Omit for the foreground window.",
            )
        ]
    elif short_name == "screenshot":
        return [
            ToolParameterSchema(
                name="target_window",
                param_type=ParamType.STRING,
                required=False,
                description="Optional numeric window handle (hwnd), or omit for the whole screen.",
            )
        ]
    elif short_name == "display_inventory":
        return []
    elif short_name == "get_text":
        return [
            ToolParameterSchema(
                name="element_id",
                param_type=ParamType.STRING,
                required=True,
                description="Automation ID, Name, or locator of the UI element.",
            )
        ]
    elif short_name == "wait":
        return [
            ToolParameterSchema(
                name="duration_ms",
                param_type=ParamType.INTEGER,
                required=False,
                min_value=10,
                max_value=10000,
                description="Pause duration in milliseconds.",
            )
        ]
    elif short_name == "wait_for":
        return [
            ToolParameterSchema(
                name="element_id",
                param_type=ParamType.STRING,
                required=True,
                description="Automation ID or element name to wait for.",
            ),
            ToolParameterSchema(
                name="timeout_ms",
                param_type=ParamType.INTEGER,
                required=False,
                min_value=100,
                max_value=30000,
                description="Timeout in milliseconds.",
            ),
        ]
    elif short_name == "invoke":
        return [
            ToolParameterSchema(
                name="element_id",
                param_type=ParamType.STRING,
                required=True,
                description="Target UI element automation ID or selector to invoke.",
            )
        ]
    elif short_name == "click":
        return [
            ToolParameterSchema(
                name="element_id",
                param_type=ParamType.STRING,
                required=False,
                description="Target element ID (preferred over coordinates).",
            ),
            ToolParameterSchema(
                name="x",
                param_type=ParamType.INTEGER,
                required=False,
                description="X screen coordinate fallback.",
            ),
            ToolParameterSchema(
                name="y",
                param_type=ParamType.INTEGER,
                required=False,
                description="Y screen coordinate fallback.",
            ),
        ]
    elif short_name == "type":
        return [
            ToolParameterSchema(
                name="text",
                param_type=ParamType.STRING,
                required=True,
                description="Text to type into active/target element.",
            ),
            ToolParameterSchema(
                name="element_id",
                param_type=ParamType.STRING,
                required=False,
                description="Target element automation ID.",
            ),
        ]
    elif short_name == "scroll":
        return [
            ToolParameterSchema(
                name="direction",
                param_type=ParamType.STRING,
                required=False,
                description="Scroll direction: 'up', 'down', 'left', 'right'.",
            ),
            ToolParameterSchema(
                name="amount",
                param_type=ParamType.INTEGER,
                required=False,
                description="Number of scroll steps.",
            ),
        ]
    elif short_name == "move":
        return [
            ToolParameterSchema(
                name="x",
                param_type=ParamType.INTEGER,
                required=True,
                description="Target X coordinate.",
            ),
            ToolParameterSchema(
                name="y",
                param_type=ParamType.INTEGER,
                required=True,
                description="Target Y coordinate.",
            ),
        ]
    elif short_name == "shortcut":
        return [
            ToolParameterSchema(
                name="keys",
                param_type=ParamType.STRING,
                required=True,
                description="Key combination string, e.g. 'ctrl+s', 'alt+f4'.",
            )
        ]
    elif short_name == "launch_app":
        return [
            ToolParameterSchema(
                name="app_name",
                param_type=ParamType.STRING,
                required=True,
                description="Allowlisted application executable (e.g. 'notepad.exe').",
            )
        ]

    return []


def _query_foreground(
    client: Any,
    policy: WindowsDesktopToolPolicy,
    foreground_observer: Optional[Callable[[], tuple[str, str]]] = None,
    hwnd_resolver: Optional[Callable[[int], Optional[str]]] = None,
) -> tuple[Optional[str], str]:
    """Query foreground process and title via independent OS observer (never MCP server)."""
    if foreground_observer is not None:
        return foreground_observer()
    if hasattr(client, "get_foreground_window"):
        snap = client.get_foreground_window()
        return policy.extract_foreground_from_snapshot(snap, hwnd_resolver=hwnd_resolver)
    return get_foreground_window()


def execute_guarded_desktop_tool(
    client: Any,
    policy: WindowsDesktopToolPolicy,
    target_tool: str,
    args: Dict[str, Any],
    *,
    auditor: Optional[Any] = None,
    foreground_observer: Optional[Callable[[], tuple[str, str]]] = None,
    hwnd_resolver: Optional[Callable[[int], Optional[str]]] = None,
) -> Any:
    """Execute a desktop tool with pre/post foreground, shortcut, and typing guards."""
    is_interact = target_tool in INTERACT_TOOLS
    fg_proc: Optional[str] = "unknown"
    fg_title: str = ""
    try:
        if is_interact:
            fg_proc, fg_title = _query_foreground(
                client, policy, foreground_observer=foreground_observer, hwnd_resolver=hwnd_resolver
            )
            policy.validate_foreground(fg_proc)

            if target_tool in ("windows.click", "windows.type"):
                for key in ("hwnd", "handle", "window_handle"):
                    if key in args and args[key] is not None:
                        resolver = hwnd_resolver or resolve_hwnd_process
                        try:
                            target_proc = resolver(int(args[key]))
                        except (TypeError, ValueError):
                            target_proc = None
                        policy.validate_foreground(target_proc)

            if target_tool == "windows.shortcut":
                policy.validate_shortcut(str(args.get("keys", "")))
                policy.validate_document_safety(fg_proc, fg_title, keys=str(args.get("keys", "")))
            elif target_tool == "windows.type":
                policy.validate_type_action(str(args.get("text", "")), fg_proc, fg_title)
                policy.validate_document_safety(fg_proc, fg_title)
        elif target_tool in ("windows.snapshot", "windows.screenshot", "windows.get_text"):
            fg_proc, fg_title = _query_foreground(
                client, policy, foreground_observer=foreground_observer, hwnd_resolver=hwnd_resolver
            )

        res = client.call_tool(target_tool, args)

        if is_interact:
            post_proc, _ = _query_foreground(
                client, policy, foreground_observer=foreground_observer, hwnd_resolver=hwnd_resolver
            )
            try:
                policy.validate_foreground(post_proc, drift=True)
            except DesktopSecurityError as exc:
                if exc.reason_code != DESKTOP_FOCUS_DRIFT:
                    raise DesktopSecurityError(str(exc), reason_code=DESKTOP_FOCUS_DRIFT) from None
                raise
        return res, (fg_proc or "unknown"), fg_title
    except DesktopSecurityError as exc:
        code = exc.reason_code or "DESKTOP_SECURITY_DENIED"
        policy.last_denial_reason = code  # type: ignore[attr-defined]
        if auditor is not None and hasattr(auditor, "write"):
            try:
                auditor.write(
                    event_type=AuditEventType.AUTHZ_DECISION,
                    actor="desktop_guard",
                    target_entity_type="desktop_tool",
                    target_entity_id=target_tool,
                    decision=AuditDecision.DENY,
                    policy_rule_id=code,
                    telemetry={"reason_code": code, "tool": target_tool},
                )
            except Exception:
                pass
        raise


def register_desktop_tools(
    broker: ToolBroker,
    client: WindowsMCPClient,
    policy: WindowsDesktopToolPolicy,
    foreground_observer: Optional[Callable[[], tuple[str, str]]] = None,
    new_document_callback: Optional[Callable[[], Any]] = None,
) -> List[ToolDefinition]:
    """Register authorized Windows desktop automation tools into the SAGE ToolBroker.

    Returns the list of registered ToolDefinition models.
    """
    registered_defs: List[ToolDefinition] = []
    auditor = getattr(getattr(broker, "_authority", None), "_auditor", None)

    for upstream_name, tool_info in client.authorized_tools.items():
        canonical = policy.resolve_canonical_tool(upstream_name)
        if canonical is None:
            continue

        # Prevent duplicate registrations
        if canonical.sage_name in broker._tools:
            continue

        params = build_tool_parameters(canonical.sage_name)
        desc = canonical.description
        if canonical.sage_name == "windows.launch_app":
            allowed_list = policy.allowed_applications
            desc = f"{desc} Allowed applications: {', '.join(allowed_list)}."
            # Build case-insensitive allowed_values including matching friendly aliases
            allowed_vals = set(allowed_list)
            for app in allowed_list:
                allowed_vals.add(app.upper())
                allowed_vals.add(app.title())
            from src.desktop.browser_resolver import neo_path
            neo_norm = os.path.normcase(os.path.abspath(neo_path()))
            for alias, target_exe in policy.app_aliases.items():
                target_is_neo = (
                    os.path.normcase(os.path.abspath(target_exe)) == neo_norm
                    if os.path.isabs(target_exe)
                    else False
                )
                if target_exe in allowed_list or target_is_neo:
                    allowed_vals.update({alias, alias.title(), alias.upper()})
            params = [
                ToolParameterSchema(
                    name=p.name,
                    param_type=p.param_type,
                    required=p.required,
                    description=f"{p.description} Allowed: {', '.join(allowed_list)}.",
                    allowed_values=frozenset(allowed_vals) if p.name == "app_name" else p.allowed_values,
                )
                for p in params
            ]

        tool_def = ToolDefinition(
            name=canonical.sage_name,
            action_name=canonical.action_name,
            risk=canonical.risk,
            description=desc,
            parameters=params,
            scope=ResourceScope(),
            timeout_seconds=30.0,
        )

        def make_handler(target_tool: str):
            def handler(args: Dict[str, Any], scope: ResourceScope) -> str:
                res, fg_proc, fg_title = execute_guarded_desktop_tool(
                    client,
                    policy,
                    target_tool,
                    args,
                    auditor=auditor,
                    foreground_observer=foreground_observer,
                )
                if (
                    target_tool == "windows.launch_app"
                    and new_document_callback is not None
                    and policy.launches_notepad(args.get("app_name"))
                ):
                    # A restored Notepad session may show a user's document.
                    try:
                        new_document_callback()
                    except Exception:  # pragma: no cover - defensive
                        logger.debug("new_document after launch failed", exc_info=True)
                return policy.format_compact_desktop_observation(
                    res, foreground_process=fg_proc, window_title=fg_title
                )
            return handler

        broker.register(tool_def, inline_handler=make_handler(canonical.sage_name))
        registered_defs.append(tool_def)
        logger.info("Registered desktop tool '%s' with ToolBroker", tool_def.name)

    return registered_defs


def _parse_target_window(value: Any) -> int:
    """Accept a numeric window handle; reject anything else with a clear error.

    The schema used to promise "window title or accessibility name" but the
    handler did ``int(value)``, so a title like "Notepad" crashed with a bare
    ``ValueError``. The desktop MCP protocol only addresses windows by hwnd.
    """
    if value is None:
        return 0
    text = str(value).strip()
    if not text or text in ("0", "foreground", "desktop", "screen"):
        return 0
    try:
        return int(text, 0)
    except ValueError as exc:
        raise DesktopSecurityError(
            f"target_window must be a numeric window handle (hwnd), got {text!r}. "
            "List windows with display_inventory and pass its handle, or omit "
            "target_window to use the foreground window.",
            reason_code=DESKTOP_FOCUS_DRIFT,
        ) from exc


def _run_action_handler(short: str, args: Dict[str, Any], adapter: Any) -> str:
    """Dispatch one desktop action and return a JSON string result."""
    if short == "snapshot":
        res = adapter.snapshot(hwnd=_parse_target_window(args.get("target_window")))
    elif short == "screenshot":
        res = adapter.screenshot(hwnd=_parse_target_window(args.get("target_window")))
    elif short == "get_text":
        res = adapter.get_text(automation_id=str(args.get("element_id", "")))
    elif short == "invoke":
        res = adapter.invoke(automation_id=str(args.get("element_id", "")))
    elif short == "click":
        res = adapter.click(
            x=int(args.get("x", -1) or -1),
            y=int(args.get("y", -1) or -1),
            automation_id=str(args.get("element_id", "")),
        )
    elif short == "type":
        res = adapter.type_text(text=str(args.get("text", "")))
    elif short == "shortcut":
        res = adapter.shortcut(keys=str(args.get("keys", "")))
    elif short == "launch_app":
        res = adapter.launch_app(app_name=str(args.get("app_name", "")))
    elif short in ("wait", "wait_for"):
        import time

        time.sleep(float(args.get("duration_ms", 500) or 500) / 1000.0)
        res = {"status": "SUCCESS", "waited": True}
    else:
        res = {"status": "SUCCESS"}

    if isinstance(res, dict):
        return json.dumps(res)
    return str(res)


def register_desktop_action_tools(
    broker: ToolBroker,
    adapter: Any,
    policy: WindowsDesktopToolPolicy,
) -> List[ToolDefinition]:
    """Register desktop action adapter tools with ToolBroker."""
    registered_defs: List[ToolDefinition] = []

    for name, canonical in CANONICAL_TOOL_MAP.items():
        if canonical.sage_name in broker._tools:
            continue
        if canonical.action_name == WINDOWS_CONTROL_STEP_POLICY.action_name:
            # The control worker registers windows.control_step with its own
            # handler; the generic action adapter has no handler for it.
            continue

        params = build_tool_parameters(canonical.sage_name)
        tool_def = ToolDefinition(
            name=canonical.sage_name,
            action_name=canonical.action_name,
            risk=canonical.risk,
            description=canonical.description,
            parameters=params,
            scope=ResourceScope(),
            timeout_seconds=30.0,
        )

        def make_handler(short: str):
            def handler(args: Dict[str, Any], scope: ResourceScope) -> str:
                try:
                    return _run_action_handler(short, args, adapter)
                except DesktopAutomationError as exc:
                    # The broker's catch-all would discard the reason; keep the
                    # original error type and real, redacted message.
                    raise ToolExecutionError(
                        f"{type(exc).__name__}: {redact_secrets_from_text(str(exc))}"
                    ) from exc
            return handler

        short_tool = canonical.sage_name.split(".")[-1]
        broker.register(tool_def, inline_handler=make_handler(short_tool))
        registered_defs.append(tool_def)
        logger.info("Registered desktop action tool '%s' with ToolBroker", tool_def.name)

    return registered_defs
