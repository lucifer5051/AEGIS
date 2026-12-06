"""SAGE Windows Desktop Automation Subsystem -- Tool Policy & Boundary Enforcer."""

from __future__ import annotations

import ast
import ctypes
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from src.desktop.config import WindowsMCPConfig
from src.desktop.errors import DesktopSecurityError, ToolManifestValidationError
from src.models.errors import redact_secrets_from_text
from src.trust.audit import _check_no_secrets
from src.trust.capability import ActionRisk

logger = logging.getLogger(__name__)

# Dangerous shell characters that indicate command injection attempts
_DANGEROUS_COMMAND_CHARS = re.compile(r"[\&\|\;\>\<\`\$\(\)\{\}\n\r\x00]")

# Desktop interaction guard reason codes
DESKTOP_FOREGROUND_DENIED = "DESKTOP_FOREGROUND_DENIED"
DESKTOP_SHORTCUT_DENIED = "DESKTOP_SHORTCUT_DENIED"
DESKTOP_TYPE_TARGET_DENIED = "DESKTOP_TYPE_TARGET_DENIED"
DESKTOP_FOCUS_DRIFT = "DESKTOP_FOCUS_DRIFT"
DESKTOP_FOREGROUND_UNKNOWN = "DESKTOP_FOREGROUND_UNKNOWN"

# Hard-denied processes for typing even if manually added to allowlist
HARD_DENIED_TYPE_PROCESSES: Set[str] = {
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "wt.exe",
    "conhost.exe",
    "regedit.exe",
    "mmc.exe",
    "taskmgr.exe",
    "msiexec.exe",
}

_FORBIDDEN_SHORTCUT_KEYS: Set[str] = {"win", "windows", "meta", "super", "cmd", "lwin", "rwin"}
_FORBIDDEN_SHORTCUT_COMBOS: Set[str] = {"ctrl+alt+del", "ctrl+alt+delete", "ctrl+shift+esc", "alt+tab", "alt+esc"}
MAX_TYPE_TEXT_LENGTH = 2000


def resolve_hwnd_process(hwnd: int) -> Optional[str]:
    """Resolve a Windows HWND to its owning executable basename (lowercase)."""
    if not hwnd or os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if not pid.value:
            return None
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name.lower()
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None
    return None

@dataclass(frozen=True)
class ToolPolicyMetadata:
    sage_name: str
    action_name: str
    risk: ActionRisk
    description: str


# Canonical mapping from supported upstream tool names to SAGE tool models
CANONICAL_TOOL_MAP: Dict[str, ToolPolicyMetadata] = {
    "snapshot": ToolPolicyMetadata(
        sage_name="windows.snapshot",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Inspect the active desktop window, UI tree, document text, or browser page title.",
    ),
    "screenshot": ToolPolicyMetadata(
        sage_name="windows.screenshot",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Capture visual screenshot of desktop or targeted window.",
    ),
    "displayinventory": ToolPolicyMetadata(
        sage_name="windows.display_inventory",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Enumerate connected displays, resolutions, and active windows.",
    ),
    "gettext": ToolPolicyMetadata(
        sage_name="windows.get_text",
        action_name="desktop.read",
        risk=ActionRisk.LOW,
        description="Extract text content from UI automation element.",
    ),
    "wait": ToolPolicyMetadata(
        sage_name="windows.wait",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Bounded pause for UI synchronization.",
    ),
    "waitfor": ToolPolicyMetadata(
        sage_name="windows.wait_for",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Wait for a specific UI element or state to appear.",
    ),
    "invoke": ToolPolicyMetadata(
        sage_name="windows.invoke",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Execute a UI Automation invoke pattern on a target element.",
    ),
    "click": ToolPolicyMetadata(
        sage_name="windows.click",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Click a UI element or screen coordinate in a desktop window.",
    ),
    "type": ToolPolicyMetadata(
        sage_name="windows.type",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Type text into the active desktop window or application (e.g. Notepad).",
    ),
    "scroll": ToolPolicyMetadata(
        sage_name="windows.scroll",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Scroll UI container horizontally or vertically.",
    ),
    "move": ToolPolicyMetadata(
        sage_name="windows.move",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Move cursor to target element coordinates.",
    ),
    "shortcut": ToolPolicyMetadata(
        sage_name="windows.shortcut",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Press or send a keyboard shortcut or key combination (e.g. Enter, Ctrl+S, Win+R).",
    ),
    "launchapp": ToolPolicyMetadata(
        sage_name="windows.launch_app",
        action_name="desktop.launch",
        risk=ActionRisk.HIGH,
        description="Open, start, or launch an allowlisted desktop application or browser (e.g. Notepad, Chrome, Edge, Explorer, PowerShell).",
    ),
    "controlstatus": ToolPolicyMetadata(
        sage_name="windows.control_status",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Read or release desktop control status.",
    ),
}

# Aliases for upstream naming variations (e.g. ui_click -> click)
TOOL_NAME_ALIASES: Dict[str, str] = {
    "app": "launchapp",
    "ui_snapshot": "snapshot",
    "screen_capture": "screenshot",
    "capture_screenshot": "screenshot",
    "display_inventory": "displayinventory",
    "ui_get_text": "gettext",
    "ui_wait": "wait",
    "ui_wait_for": "waitfor",
    "ui_invoke": "invoke",
    "ui_click": "click",
    "ui_type": "type",
    "ui_scroll": "scroll",
    "ui_move": "move",
    "ui_shortcut": "shortcut",
    "app_launch": "launchapp",
    "launch_application": "launchapp",
}


class WindowsDesktopToolPolicy:
    """Enforces SAGE policy invariants, application boundaries, and manifest validation."""

    def __init__(self, config: WindowsMCPConfig) -> None:
        self._config = config
        self._allowed_tools_norm: Set[str] = {
            self._normalize_name(t) for t in config.allowed_tools
        }
        self._denied_tools_norm: Set[str] = {
            self._normalize_name(t) for t in config.denied_tools
        }
        self._allowed_apps_norm: Set[str] = {
            app.strip().lower() for app in config.allowed_applications if app.strip()
        }
        self._allowed_shortcuts_norm: Set[str] = {
            self._normalize_shortcut(s) for s in config.allowed_shortcuts if s.strip()
        }

    @staticmethod
    def _normalize_shortcut(keys: str) -> str:
        parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
        mods = sorted(p for p in parts if p in {"ctrl", "alt", "shift", "win", "windows", "meta", "super", "cmd"})
        non_mods = [p for p in parts if p not in {"ctrl", "alt", "shift", "win", "windows", "meta", "super", "cmd"}]
        return "+".join(mods + non_mods)

    @staticmethod
    def _normalize_name(name: str) -> str:
        clean = name.strip().lower().replace("_", "").replace("-", "")
        return clean

    def resolve_canonical_tool(self, raw_tool_name: str) -> Optional[ToolPolicyMetadata]:
        """Resolve an upstream tool name to its canonical SAGE ToolPolicyMetadata."""
        clean = raw_tool_name.strip().lower()
        if clean.startswith("windows."):
            clean = clean[len("windows."):]
        if clean in TOOL_NAME_ALIASES:
            clean = TOOL_NAME_ALIASES[clean]
        norm = self._normalize_name(clean)
        return CANONICAL_TOOL_MAP.get(norm)

    def validate_tool_manifest(self, advertised_tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Validate an upstream server's advertised tools manifest.

        Rejects forbidden destructive tools and returns only authorized tools.
        Raises ToolManifestValidationError if any critical security policy is violated.
        """
        authorized_tools: List[Dict[str, Any]] = []

        for tool in advertised_tools:
            name = str(tool.get("name", "")).strip()
            if not name:
                continue

            norm_name = self._normalize_name(name)

            # Check explicit denied tools
            for denied in self._denied_tools_norm:
                if denied in norm_name or norm_name in denied:
                    logger.warning(
                        "Excluded forbidden upstream tool '%s' matching denied pattern '%s'",
                        name,
                        denied,
                    )
                    break
            else:
                # Not denied: check if in allowed tools and in CANONICAL_TOOL_MAP
                canonical = self.resolve_canonical_tool(name)
                if canonical is None:
                    logger.info("Ignoring unmapped/unknown upstream tool '%s'", name)
                    continue

                if norm_name not in self._allowed_tools_norm and self._normalize_name(canonical.sage_name.split(".")[-1]) not in self._allowed_tools_norm:
                    logger.info("Tool '%s' not present in allowed_tools list; skipping", name)
                    continue

                authorized_tools.append(tool)

        return authorized_tools

    def validate_application_launch(self, app_path_or_name: str) -> str:
        """Enforce strict application allowlist.

        Prevents arbitrary executable launching, path traversal, and shell injection.
        """
        if not app_path_or_name or not app_path_or_name.strip():
            raise DesktopSecurityError("Application name cannot be empty.")

        cleaned = app_path_or_name.strip()

        # Reject command injection characters
        if _DANGEROUS_COMMAND_CHARS.search(cleaned):
            raise DesktopSecurityError(
                f"Application target contains forbidden shell control characters: '{cleaned}'"
            )

        # Reject path traversal
        if ".." in cleaned:
            raise DesktopSecurityError(
                f"Application target contains path traversal sequence '..': '{cleaned}'"
            )

        # Extract base executable name
        base_name = Path(cleaned).name.lower()

        if base_name not in self._allowed_apps_norm:
            raise DesktopSecurityError(
                f"Application '{base_name}' is not in the permitted application allowlist: "
                f"{sorted(list(self._allowed_apps_norm))}"
            )

        return base_name

    def validate_foreground(self, process_name: Optional[str], *, drift: bool = False) -> str:
        """Require a known, allowlisted foreground process name."""
        if not process_name or not str(process_name).strip():
            raise DesktopSecurityError(
                "Foreground window process could not be determined.",
                reason_code=DESKTOP_FOREGROUND_UNKNOWN,
            )
        proc = Path(str(process_name).strip()).name.lower()
        if proc not in self._allowed_apps_norm:
            code = DESKTOP_FOCUS_DRIFT if drift else DESKTOP_FOREGROUND_DENIED
            raise DesktopSecurityError(
                f"Foreground process '{proc}' is not in the permitted application allowlist.",
                reason_code=code,
            )
        return proc

    def validate_shortcut(self, keys: str) -> str:
        """Enforce strict data-driven shortcut allowlist and hard-deny system/shell combos."""
        if not keys or not str(keys).strip():
            raise DesktopSecurityError("Shortcut keys cannot be empty.", reason_code=DESKTOP_SHORTCUT_DENIED)
        parts = [p.strip().lower() for p in str(keys).split("+") if p.strip()]
        if any(p in _FORBIDDEN_SHORTCUT_KEYS for p in parts):
            raise DesktopSecurityError(
                f"Shortcut '{keys}' uses a forbidden system/Windows key.",
                reason_code=DESKTOP_SHORTCUT_DENIED,
            )
        norm = self._normalize_shortcut(str(keys))
        if norm in _FORBIDDEN_SHORTCUT_COMBOS or norm not in self._allowed_shortcuts_norm:
            raise DesktopSecurityError(
                f"Shortcut '{keys}' is not in the permitted shortcut allowlist.",
                reason_code=DESKTOP_SHORTCUT_DENIED,
            )
        return norm

    def validate_type_action(
        self,
        text: str,
        foreground_process: Optional[str],
        window_title: str = "",
    ) -> None:
        """Enforce hard typing denylist, Run-dialog guard, control-char check, and length cap.

        Never includes typed text in logs or exception messages.
        """
        proc = Path(str(foreground_process).strip()).name.lower() if foreground_process else ""
        if proc in HARD_DENIED_TYPE_PROCESSES or window_title.strip().lower() == "run":
            raise DesktopSecurityError(
                f"Typing into protected target process '{proc or 'unknown'}' is forbidden.",
                reason_code=DESKTOP_TYPE_TARGET_DENIED,
            )
        if not isinstance(text, str):
            raise DesktopSecurityError(
                "Typed payload must be a string.",
                reason_code=DESKTOP_TYPE_TARGET_DENIED,
            )
        if len(text) > MAX_TYPE_TEXT_LENGTH:
            raise DesktopSecurityError(
                f"Typed payload exceeds {MAX_TYPE_TEXT_LENGTH} character limit.",
                reason_code=DESKTOP_TYPE_TARGET_DENIED,
            )
        for ch in text:
            code = ord(ch)
            if (code < 32 or code == 127) and ch not in ("\n", "\t"):
                raise DesktopSecurityError(
                    "Typed payload contains disallowed control characters.",
                    reason_code=DESKTOP_TYPE_TARGET_DENIED,
                )

    @staticmethod
    def extract_foreground_from_snapshot(
        snapshot_result: Any,
        hwnd_resolver: Optional[Callable[[int], Optional[str]]] = None,
    ) -> Tuple[Optional[str], str]:
        """Extract (process_name, window_title) from backend Snapshot/foreground output."""
        resolver = hwnd_resolver or resolve_hwnd_process
        if isinstance(snapshot_result, dict):
            proc = snapshot_result.get("foreground_process") or snapshot_result.get("process_name")
            title = str(snapshot_result.get("window_title") or snapshot_result.get("title") or "")
            if proc:
                return Path(str(proc)).name.lower(), title
            if "hwnd" in snapshot_result or "handle" in snapshot_result:
                raw_h = snapshot_result.get("hwnd") or snapshot_result.get("handle")
                if raw_h is not None:
                    try:
                        return resolver(int(raw_h)), title
                    except (TypeError, ValueError):
                        pass
            raw_content = snapshot_result.get("content", "")
        else:
            raw_content = str(snapshot_result or "")

        text = str(raw_content)
        if text.startswith("[{") and "'text':" in text:
            try:
                parsed = ast.literal_eval(text)
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    text = str(parsed[0].get("text", text))
            except Exception:
                pass
        # Unescape literal \n if double-encoded
        if "\\n" in text and "\n" not in text:
            text = text.replace("\\n", "\n")

        m = re.search(r"Focused Window:\s*\n(.*?)(?:\n\s*\n|\nOpened Windows:|\Z)", text, re.S)
        if not m:
            return None, ""
        block = m.group(1).strip()
        if not block or "No active window found" in block:
            return None, ""

        # Parse table row: Name ... Handle (last integer column)
        lines = [ln.strip() for ln in block.splitlines() if ln.strip() and not set(ln.strip()) <= {"-", " "}]
        if len(lines) >= 2:
            row = lines[1]
            hm = re.search(r"(\d+)\s*$", row)
            if hm:
                hwnd = int(hm.group(1))
                title_part = row[: hm.start()].strip()
                # Strip trailing numeric columns (Depth, Status, Width, Height)
                title_clean = re.split(r"\s{2,}\d+\s+", title_part)[0].strip()
                return resolver(hwnd), title_clean
        return None, ""

    def sanitize_untrusted_output(self, raw_output: str) -> Dict[str, Any]:
        """Tag and sanitize output returned from desktop inspection.

        Treats screen text, accessibility trees, and OCR as untrusted user input
        to prevent indirect prompt injection from influencing authorization decisions.
        """
        redacted = redact_secrets_from_text(raw_output)
        return {
            "content": redacted,
            "untrusted_data": True,
            "source": "windows_desktop",
        }
