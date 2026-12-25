"""SAGE Windows Desktop Automation Subsystem -- Tool Policy & Boundary Enforcer."""

from __future__ import annotations

import ast
import ctypes
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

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

# Deterministic file-tool reason codes
DESKTOP_PATH_DENIED = "DESKTOP_PATH_DENIED"
DESKTOP_EXTENSION_DENIED = "DESKTOP_EXTENSION_DENIED"
DESKTOP_OVERWRITE_DENIED = "DESKTOP_OVERWRITE_DENIED"
DESKTOP_EDITOR_DENIED = "DESKTOP_EDITOR_DENIED"
DESKTOP_SOURCE_MISSING = "DESKTOP_SOURCE_MISSING"
DESKTOP_SAVE_AS_TIMEOUT = "DESKTOP_SAVE_AS_TIMEOUT"
DESKTOP_SAVE_VERIFY_FAILED = "DESKTOP_SAVE_VERIFY_FAILED"
DESKTOP_WINDOW_TIMEOUT = "DESKTOP_WINDOW_TIMEOUT"
DESKTOP_LAUNCH_FAILED = "DESKTOP_LAUNCH_FAILED"

# New-document (protected user document) reason codes
DESKTOP_DOCUMENT_PROTECTED = "DESKTOP_DOCUMENT_PROTECTED"
DESKTOP_NEW_DOCUMENT_FAILED = "DESKTOP_NEW_DOCUMENT_FAILED"
DESKTOP_NOT_NOTEPAD = "DESKTOP_NOT_NOTEPAD"

# Browser real-profile reason codes (Phase 2)
DESKTOP_BROWSER_REAL_PROFILE = "DESKTOP_BROWSER_REAL_PROFILE"
DESKTOP_URL_DENIED = "DESKTOP_URL_DENIED"

#: Editors whose window titles identify a document the user owns.
PROTECTED_DOCUMENT_PROCESSES: Set[str] = {"notepad.exe", "wordpad.exe"}

#: Shortcuts that change document content when sent to a document window.
DOCUMENT_MODIFYING_SHORTCUTS: Set[str] = {
    "ctrl+a",
    "ctrl+x",
    "ctrl+v",
    "ctrl+z",
    "ctrl+y",
    "ctrl+s",
}

#: Window titles of Notepad's own dialogs (not a document the user owns).
_NON_DOCUMENT_WINDOW_TITLES: Set[str] = {
    "save as",
    "save as...",
    "open",
    "confirm save as",
    "notepad",
}

PROTECTED_DOCUMENT_PLACEHOLDER = "[content hidden: protected document]"


def is_untitled_document_title(window_title: str) -> bool:
    """True when *window_title* is an unsaved new document ("Untitled ...")."""
    text = (window_title or "").strip().lstrip("*").strip().lower()
    return text.startswith("untitled")


def is_document_window_title(window_title: str) -> bool:
    """True when *window_title* names a document (Notepad's "<name> - Notepad")."""
    text = (window_title or "").strip().lower()
    if not text or text in _NON_DOCUMENT_WINDOW_TITLES:
        return False
    return text.endswith(" - notepad") or text.endswith(" - wordpad")


def document_name_from_title(window_title: str) -> str:
    """Return the bare file name carried by a "<name> - Notepad" title."""
    text = (window_title or "").strip().lstrip("*").strip()
    for suffix in (" - Notepad", " - WordPad"):
        if text.lower().endswith(suffix.lower()):
            return text[: -len(suffix)].strip()
    return text

# File names the deterministic desktop tools may handle
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._ -]+$")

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


# Typed desktop control (round 4): one guarded UIA action per call.
WINDOWS_CONTROL_STEP_POLICY = ToolPolicyMetadata(
    sage_name="windows.control_step",
    action_name="desktop.control_step",
    risk=ActionRisk.MEDIUM,
    description=("Execute one validated desktop control command (click, toggle, "
                 "type, scroll, key, set value) on a confirmed window, by control "
                 "first with SendInput only as fallback. Password fields are refused."),
)


# Canonical mapping from supported upstream tool names to SAGE tool models
CANONICAL_TOOL_MAP: Dict[str, ToolPolicyMetadata] = {
    "snapshot": ToolPolicyMetadata(
        sage_name="windows.snapshot",
        action_name="desktop.inspect",
        risk=ActionRisk.LOW,
        description="Inspect the active desktop window, UI tree, element ids, document text, or browser page title. Call snapshot first before clicking or typing by element id.",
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
        description="Click a UI element by element_id from snapshot or screen coordinate [x, y] in an allowlisted window.",
    ),
    "type": ToolPolicyMetadata(
        sage_name="windows.type",
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description="Type text into the active allowlisted window or element_id from snapshot (e.g. Notepad).",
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
    "controlstep": WINDOWS_CONTROL_STEP_POLICY,
}


# Aliases for upstream naming variations (e.g. ui_click -> click)
TOOL_NAME_ALIASES: Dict[str, str] = {    "app": "launchapp",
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
        # BrowserOS neo is allowlisted by full path, not by its bare exe name:
        # both neo and Google Chrome are named chrome.exe, so a name-only entry
        # would let either one through. See validate_application_launch. Older
        # configs still list chrome.exe / msedge.exe; they are dropped here so
        # the effective allowlist and every message never name a browser exe.
        from src.desktop.browser_resolver import browser_exe_names, resolve_browser

        self._browser_exe_names: frozenset[str] = browser_exe_names()
        # Configured list decides which foreground windows may be driven.
        self._configured_apps_norm: Set[str] = {
            app.strip().lower() for app in config.allowed_applications if app.strip()
        }
        # Launch allowlist: browser exes are never launchable applications.
        self._allowed_apps_norm: Set[str] = (
            self._configured_apps_norm - self._browser_exe_names
        )
        self._app_aliases: Dict[str, str] = {
            k.strip().lower(): v.strip().lower()
            for k, v in getattr(config, "application_aliases", {}).items()
            if k.strip() and v.strip()
        }
        self._resolve_browser = resolve_browser
        self._allowed_shortcuts_norm: Set[str] = {
            self._normalize_shortcut(s) for s in config.allowed_shortcuts if s.strip()
        }
        self._workspace_roots: List[Path] = [
            Path(str(root)).expanduser()
            for root in getattr(config, "workspace_roots", []) or []
            if str(root).strip()
        ]
        #: Names of documents SAGE created (saved) within the current task.
        self._sage_documents: Set[str] = set()

    # -- new-document rule (protected user documents) --------------------

    def begin_task(self) -> None:
        """Start a new task scope: documents SAGE saved earlier stop being writable."""
        self._sage_documents.clear()

    def mark_sage_document(self, name: str) -> None:
        """Record a document name that SAGE created/saved in this task."""
        text = str(name or "").strip()
        if not text:
            return
        self._sage_documents.add(Path(text).name.lower())
        self._sage_documents.add(text.lstrip("*").strip().lower())

    def is_sage_document(self, window_title: str) -> bool:
        """True when *window_title* names a document SAGE saved in this task."""
        if not self._sage_documents:
            return False
        name = document_name_from_title(window_title).lower()
        if not name:
            return False
        return name in self._sage_documents or Path(name).name in self._sage_documents

    def launches_notepad(self, app_path_or_name: Any) -> bool:
        """True when *app_path_or_name* resolves to notepad.exe."""
        try:
            resolved = self.validate_application_launch(str(app_path_or_name or ""))
        except DesktopSecurityError:
            return False
        return Path(str(resolved)).name.lower() == "notepad.exe"

    def is_protected_document(self, process: Optional[str], window_title: str) -> bool:
        """True when the foreground window shows a user document SAGE must not read."""
        proc = Path(str(process or "").strip().lower()).name
        if proc not in PROTECTED_DOCUMENT_PROCESSES:
            return False
        if is_untitled_document_title(window_title):
            return False
        if self.is_sage_document(window_title):
            return False
        return is_document_window_title(window_title)

    def validate_document_safety(
        self,
        process: Optional[str],
        window_title: str,
        *,
        keys: Optional[str] = None,
    ) -> None:
        """Enforce the new-document rule for content changes in an editor window."""
        proc = Path(str(process or "").strip().lower()).name
        if proc not in PROTECTED_DOCUMENT_PROCESSES:
            return
        if keys is not None and self._normalize_shortcut(keys) not in DOCUMENT_MODIFYING_SHORTCUTS:
            return
        if is_untitled_document_title(window_title) or self.is_sage_document(window_title):
            return
        if not is_document_window_title(window_title):
            return
        error = DesktopSecurityError(
            "The foreground window holds a named document SAGE did not create in this "
            "task. Call windows.new_document to open a new blank document, then type "
            "there.",
            reason_code=DESKTOP_DOCUMENT_PROTECTED,
        )
        error.policy_hint = (
            "Next step: call windows.new_document, then windows.type into the new "
            "document."
        )
        raise error

    @property
    def workspace_roots(self) -> List[str]:
        return [str(root) for root in self._workspace_roots]

    def validate_workspace_path(
        self,
        path: str,
        *,
        extensions: Optional[Sequence[str]] = None,
    ) -> Path:
        """Confine *path* to the configured workspace roots and allowed extensions.

        Rejects relative paths, traversal segments, characters outside
        ``[A-Za-z0-9._ -]`` and extensions outside *extensions* (when given).
        Never echoes the path in the exception message beyond the reason code.
        """
        if not isinstance(path, str) or not path.strip():
            raise DesktopSecurityError(
                "A file path is required.", reason_code=DESKTOP_PATH_DENIED
            )
        raw = path.strip()
        if "\x00" in raw:
            raise DesktopSecurityError(
                "File path contains a null byte.", reason_code=DESKTOP_PATH_DENIED
            )
        candidate = Path(raw)
        if not candidate.is_absolute():
            raise DesktopSecurityError(
                "File path must be absolute.", reason_code=DESKTOP_PATH_DENIED
            )
        if any(part == ".." for part in candidate.parts):
            raise DesktopSecurityError(
                "File path must not contain traversal segments.",
                reason_code=DESKTOP_PATH_DENIED,
            )
        if not SAFE_FILENAME_RE.match(candidate.name):
            raise DesktopSecurityError(
                "File name may only contain letters, digits, dot, underscore, space and dash.",
                reason_code=DESKTOP_PATH_DENIED,
            )
        if extensions is not None:
            allowed = {ext.lower() for ext in extensions}
            if candidate.suffix.lower() not in allowed:
                raise DesktopSecurityError(
                    "File extension is not permitted for this tool.",
                    reason_code=DESKTOP_EXTENSION_DENIED,
                )
        resolved = Path(os.path.realpath(str(candidate)))
        if not self._within_workspace_root(resolved):
            raise DesktopSecurityError(
                "File path is outside the configured workspace roots.",
                reason_code=DESKTOP_PATH_DENIED,
            )
        return candidate

    def _within_workspace_root(self, resolved: Path) -> bool:
        roots = self._workspace_roots or [Path(os.path.realpath(os.getcwd()))]
        target = os.path.normcase(str(resolved))
        for root in roots:
            try:
                root_str = os.path.normcase(os.path.realpath(str(root)))
            except OSError:
                continue
            if target == root_str or target.startswith(root_str.rstrip("\\/") + os.sep):
                return True
        return False

    @property
    def allowed_applications(self) -> List[str]:
        return sorted(self._allowed_apps_norm)

    @property
    def app_aliases(self) -> Dict[str, str]:
        return dict(self._app_aliases)

    @property
    def browser_executable(self) -> str:
        """Configured browser executable (absolute path or allowlisted exe name)."""
        return str(getattr(self._config, "browser_executable", "") or "").strip()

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
        """Resolve data-driven aliases and enforce strict application allowlist.

        Prevents arbitrary executable launching, path traversal, and shell injection.
        """
        if not app_path_or_name or not app_path_or_name.strip():
            raise DesktopSecurityError("Application name cannot be empty.")

        cleaned = app_path_or_name.strip().strip("\"'").strip()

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

        # A full executable path is allowlisted by FULL PATH: BrowserOS neo's
        # exact install path is allowed (Chrome and neo are both chrome.exe, so
        # the name alone cannot tell them apart); any other browser path is
        # refused; a non-browser app is allowed when its exe is allowlisted.
        if Path(cleaned).is_absolute() or "/" in cleaned or "\\" in cleaned:
            from src.desktop.browser_resolver import neo_path

            base = Path(cleaned).name.lower()
            if os.path.normcase(os.path.abspath(cleaned)) == os.path.normcase(os.path.abspath(neo_path())):
                return base
            browser_names = self._browser_exe_names
            if base in browser_names:
                raise DesktopSecurityError(
                    f"Application path '{cleaned}' is not BrowserOS neo ({neo_path()}). "
                    "SAGE opens neo only.",
                    reason_code=DESKTOP_FOREGROUND_DENIED,
                )
            if base in self._allowed_apps_norm:
                return base
            raise DesktopSecurityError(
                f"Application path '{cleaned}' is not in the permitted application "
                f"allowlist: {sorted(self._allowed_apps_norm)}. BrowserOS neo is allowed "
                f"by full path only: {neo_path()}.",
                reason_code=DESKTOP_FOREGROUND_DENIED,
            )

        # Resolve friendly alias (case-insensitive, trims .exe) BEFORE allowlist validation
        lowered = cleaned.lower()
        alias_key = lowered[:-4] if lowered.endswith(".exe") else lowered
        base_name: Optional[str] = None
        if alias_key in self._app_aliases:
            alias_target = self._app_aliases[alias_key]
            if Path(alias_target).is_absolute() or "/" in alias_target or "\\" in alias_target:
                # An alias may point at an absolute executable (neo's install
                # path); the full-path rules above decide it.
                return self.validate_application_launch(alias_target)
            base_name = alias_target
            if base_name.lower() in self._browser_exe_names:
                # An alias to a bare browser exe name still means neo only.
                alias_key = base_name.lower()[:-4] if base_name.lower().endswith(".exe") else base_name.lower()
                base_name = None

        if base_name is None:
            # An allowlisted application (e.g. explorer.exe, the file manager)
            # wins over a browser alias with the same word.
            own_exe = lowered if lowered.endswith(".exe") else f"{lowered}.exe"
            if own_exe in self._allowed_apps_norm:
                return own_exe
            resolved = self._resolve_browser(alias_key)
            if resolved:
                from src.desktop.browser_resolver import neo_path

                if os.path.normcase(os.path.abspath(resolved)) != os.path.normcase(os.path.abspath(neo_path())):
                    raise DesktopSecurityError(
                        f"'{cleaned}' resolved to '{resolved}', which is not BrowserOS neo "
                        f"({neo_path()}). SAGE opens neo only.",
                        reason_code=DESKTOP_FOREGROUND_DENIED,
                    )
                # Allowed by FULL PATH: the neo path itself, whatever its exe name.
                return Path(resolved).name.lower()
            else:
                from src.desktop.browser_resolver import known_browser_names, neo_path

                if alias_key in known_browser_names():
                    raise DesktopSecurityError(
                        f"'{cleaned}' is not installed on this PC. BrowserOS neo must be at "
                        f"{neo_path()}. SAGE opens no other browser.",
                        reason_code=DESKTOP_FOREGROUND_DENIED,
                    )
                base_name = Path(cleaned).name.lower()

        if base_name not in self._allowed_apps_norm:
            from src.desktop.browser_resolver import neo_path

            raise DesktopSecurityError(
                f"Application '{base_name}' is not in the permitted application allowlist: "
                f"{sorted(list(self._allowed_apps_norm))}. BrowserOS neo is allowed by full "
                f"path only: {neo_path()}. Websites open in BrowserOS neo, not as an application.",
                reason_code=DESKTOP_FOREGROUND_DENIED,
            )

        return base_name

    def validate_foreground(self, process_name: Optional[str], *, drift: bool = False) -> str:
        """Require a known, allowlisted foreground process name."""
        if not process_name or not str(process_name).strip() or str(process_name).strip().lower() == "unknown":
            raise DesktopSecurityError(
                "Foreground window process could not be determined.",
                reason_code=DESKTOP_FOREGROUND_UNKNOWN,
            )
        proc = Path(str(process_name).strip()).name.lower()
        if proc not in self._configured_apps_norm:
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

    def format_compact_desktop_observation(
        self,
        raw_result: Any,
        foreground_process: str = "unknown",
        window_title: str = "",
    ) -> str:
        """Format a compact (<=1200 char) untrusted desktop observation for the planner."""
        fg_line = f"Foreground: {window_title or 'unknown'} ({foreground_process or 'unknown'})"

        # A user document SAGE did not create in this task is never read back.
        if self.is_protected_document(foreground_process, window_title):
            body = "\n".join([fg_line, PROTECTED_DOCUMENT_PLACEHOLDER])
            sanitized = self.sanitize_untrusted_output(body)["content"]
            return (
                "--- BEGIN UNTRUSTED SCREEN CONTENT ---\n"
                f"{sanitized}\n"
                "--- END UNTRUSTED SCREEN CONTENT ---"
            )[:1200]

        # Extract raw text from dict or string
        if isinstance(raw_result, dict):
            raw_text = str(raw_result.get("content", raw_result))
        else:
            raw_text = str(raw_result or "")

        if raw_text.startswith("[{") and "'text':" in raw_text:
            try:
                parsed = ast.literal_eval(raw_text)
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    raw_text = str(parsed[0].get("text", raw_text))
            except Exception:
                pass
        if "\\n" in raw_text and "\n" not in raw_text:
            raw_text = raw_text.replace("\\n", "\n")

        elements: List[str] = []
        edit_snippets: List[str] = []

        # Parse structured elements list if present
        if isinstance(raw_result, dict) and isinstance(raw_result.get("elements"), list):
            for idx, el in enumerate(raw_result["elements"][:40]):
                if not isinstance(el, dict):
                    continue
                eid = el.get("id", el.get("label", idx))
                ctype = str(el.get("control_type", el.get("type", "control")))
                label = str(el.get("name", el.get("label_text", "")))[:60]
                elements.append(f'[{eid}] {ctype} "{label}"')
                if ctype.lower() in ("edit", "document", "textbox") and el.get("value"):
                    edit_snippets.append(str(el["value"])[:300])
        else:
            # Parse interactive/text-bearing lines from windows-mcp UI Tree
            for line in raw_text.splitlines():
                if len(elements) >= 40:
                    break
                stripped = line.strip()
                m = re.search(
                    r"(button|edit|document|menuitem|tabitem|listitem|combobox|checkbox|link|text)\s+\"([^\"]*)\"(?:.*?\[(\d+)\])?",
                    stripped,
                    re.I,
                )
                if m:
                    ctype, label, eid = m.group(1), m.group(2)[:60], m.group(3) or str(len(elements))
                    elements.append(f'[{eid}] {ctype} "{label}"')
                    if ctype.lower() in ("edit", "document") and not edit_snippets and label:
                        edit_snippets.append(label[:300])

        lines = [fg_line]
        if elements:
            lines.extend(elements[:40])
        if edit_snippets:
            lines.append(f"FocusedText: {edit_snippets[0][:300]}")
        elif not elements:
            # Fallback compact summary
            compact_raw = re.sub(r"\s+", " ", raw_text).strip()[:400]
            if compact_raw:
                lines.append(f"Summary: {compact_raw}")

        body = "\n".join(lines)[:1050]
        sanitized = self.sanitize_untrusted_output(body)["content"]
        wrapped = (
            "--- BEGIN UNTRUSTED SCREEN CONTENT ---\n"
            f"{sanitized}\n"
            "--- END UNTRUSTED SCREEN CONTENT ---"
        )
        return wrapped[:1200]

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
