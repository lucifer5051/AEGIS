"""SAGE Windows Desktop Automation -- Deterministic File Tools.

Two narrow, guard-backed desktop tools that replace free-form keystroke
planning with a fixed macro:

* ``windows.save_document_as(path)`` -- save the active Notepad document to an
  absolute path inside the configured workspace roots.
* ``windows.open_local_file(path, app="browser")`` -- open a local file with an
  allowlisted executable (BrowserOS neo by default) without a shell.

Both tools reuse the existing guarded desktop client
(``execute_guarded_desktop_tool``), the desktop allowlists and the ToolBroker's
registration / approval machinery.  Nothing here bypasses the guards.

Invariant: typed text (the save path) and file contents are never logged.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from src.desktop.broker_integration import execute_guarded_desktop_tool
from src.desktop.errors import DesktopSecurityError
from src.desktop.policy import (
    DESKTOP_EDITOR_DENIED,
    DESKTOP_EXTENSION_DENIED,
    DESKTOP_LAUNCH_FAILED,
    DESKTOP_NEW_DOCUMENT_FAILED,
    DESKTOP_NOT_NOTEPAD,
    DESKTOP_OVERWRITE_DENIED,
    DESKTOP_SAVE_AS_TIMEOUT,
    DESKTOP_SAVE_VERIFY_FAILED,
    DESKTOP_SOURCE_MISSING,
    DESKTOP_WINDOW_TIMEOUT,
    WindowsDesktopToolPolicy,
    is_untitled_document_title,
)
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.trust.capability import ActionRisk, ResourceScope

logger = logging.getLogger(__name__)

SAVE_DOCUMENT_AS_TOOL = "windows.save_document_as"
OPEN_LOCAL_FILE_TOOL = "windows.open_local_file"
NEW_DOCUMENT_TOOL = "windows.new_document"

SAVE_EXTENSIONS: Tuple[str, ...] = (".txt", ".md", ".csv", ".json", ".log")
OPEN_EXTENSIONS: Tuple[str, ...] = (".html", ".htm", ".txt", ".md", ".pdf", ".png", ".jpg")

# Only these foreground processes may be driven by the save macro.
EDITOR_PROCESSES: frozenset = frozenset({"notepad.exe"})

def _open_app_choices() -> frozenset:
    """Apps the ``open`` tool accepts: notepad plus every known browser name."""
    from src.desktop.browser_resolver import known_browser_names

    return frozenset({"browser", "notepad", *known_browser_names()})


#: Words that name an app or shell, never a browser: an unknown word matching
#: one of these stays denied instead of resolving to BrowserOS neo.
_NON_BROWSER_APPS = frozenset(
    {
        "powershell", "pwsh", "cmd", "command", "terminal", "bash", "sh", "wsl",
        "python", "python3", "py", "node", "explorer", "notepad", "calc",
        "regedit", "taskmgr", "wt", "ssh", "ftp", "curl", "wget", "rundll32",
        "mshta", "cscript", "wscript", "start", "run", "system32", "msedge",
    }
)


def _is_unknown_browser_word(key: str) -> bool:
    """True when *key* is a browser name SAGE has not heard of yet.

    Every browser word in any language or spelling opens BrowserOS neo; only
    words that look like a path, an executable or a shell/system app stay
    denied by the caller.
    """
    text = (key or "").strip().lower()
    if not text or " " in text and text.split()[0] in _NON_BROWSER_APPS:
        return False
    if any(ch in text for ch in "\\/:"):
        return False
    head = text.split()[0]
    if head.endswith(".exe"):
        head = head[:-4]
    if head in _NON_BROWSER_APPS:
        return False
    return bool(head.strip(".,!?"))

SAVE_AS_DIALOG_TIMEOUT_SECONDS = 5.0
SAVE_VERIFY_TIMEOUT_SECONDS = 3.0
OVERWRITE_DIALOG_TIMEOUT_SECONDS = 1.5
OPEN_WINDOW_TIMEOUT_SECONDS = 8.0
POLL_INTERVAL_SECONDS = 0.2
NEW_DOCUMENT_ATTEMPTS = 2
NEW_DOCUMENT_VERIFY_TIMEOUT_SECONDS = 2.5

_SAVE_AS_TITLES = ("save as", "save as...")
_OVERWRITE_TITLES = ("confirm save as", "overwrite file", "file already exists")


# ---------------------------------------------------------------------------
# Executable resolution (no shell, allowlisted names only)
# ---------------------------------------------------------------------------


def _is_web_url(value: str) -> bool:
    """True for an absolute http(s) address (a page to open, not a local file)."""
    if not value:
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return (parsed.scheme or "").lower() in ("http", "https") and bool(parsed.netloc)


def _default_executable_resolver(executable: str) -> Optional[str]:
    """Resolve an allowlisted executable name or configured path to a concrete file, or None."""
    p = Path(executable)
    if p.is_absolute():
        return str(p) if p.is_file() else None
    # Browsers are never searched by exe name (neo and Chrome are both
    # chrome.exe); they come only from the full path in the browser alias map.
    found = shutil.which(executable)
    if found:
        return found
    return None


def _default_launcher(executable_path: str, path: str) -> Any:
    """Start an allowlisted executable with one file argument, no shell."""
    return subprocess.Popen(  # noqa: S603 - fixed argv, shell disabled, allowlisted exe
        [executable_path, path],
        shell=False,
        close_fds=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _launched_image_path(pid: int) -> Optional[str]:
    """Actual executable image of a started process, or None when unreadable."""
    try:
        import psutil

        return psutil.Process(pid).exe()
    except Exception:
        return None


def _read_foreground(
    client: Any,
    policy: WindowsDesktopToolPolicy,
    foreground_observer: Optional[Callable[[], Tuple[str, str]]],
) -> Tuple[str, str]:
    """Return (process, window_title) for the current foreground window."""
    if foreground_observer is not None:
        return foreground_observer()
    getter = getattr(client, "get_foreground_window", None)
    if callable(getter):
        try:
            return policy.extract_foreground_from_snapshot(getter())
        except Exception:  # pragma: no cover - defensive
            return "unknown", ""
    return "unknown", ""


class DeterministicDesktopTools:
    """Fixed-order desktop macros enforced by the guarded desktop client."""

    def __init__(
        self,
        client: Any,
        policy: WindowsDesktopToolPolicy,
        *,
        foreground_observer: Optional[Callable[[], Tuple[str, str]]] = None,
        launcher: Optional[Callable[[str, str], None]] = None,
        executable_resolver: Optional[Callable[[str], Optional[str]]] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        auditor: Optional[Any] = None,
    ) -> None:
        self._client = client
        self._policy = policy
        self._foreground_observer = foreground_observer
        self._launcher = launcher or _default_launcher
        self._executable_resolver = executable_resolver or _default_executable_resolver
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._auditor = auditor

    # -- helpers ---------------------------------------------------------

    def _call(self, tool: str, args: Dict[str, Any]) -> Any:
        result, _proc, _title = execute_guarded_desktop_tool(
            self._client,
            self._policy,
            tool,
            args,
            auditor=self._auditor,
            foreground_observer=self._foreground_observer,
        )
        return result

    def _foreground(self) -> Tuple[str, str]:
        return _read_foreground(self._client, self._policy, self._foreground_observer)

    def _browser_launch_target(self, app_key: str) -> Tuple[str, Optional[str]]:
        """Resolve any browser word to ``(exe name, exact install path)``.

        SAGE opens one browser only: BrowserOS neo. The Settings
        ``browser_executable`` path wins when set; otherwise the alias map
        resolves every browser word — vague, named or misspelled — to neo's own
        ``chrome.exe``. When neo is installed nowhere the error names the path
        it expected, and no other browser is started.
        """
        from src.desktop.browser_resolver import (
            is_generic_browser_word,
            known_browser_names,
            neo_path,
            resolve_browser,
        )

        key = (app_key or "browser").strip().lower()
        configured = (self._policy.browser_executable or "").strip()
        expected_neo = neo_path()
        if configured:
            if os.path.normcase(os.path.abspath(configured)) != os.path.normcase(os.path.abspath(expected_neo)):
                raise DesktopSecurityError(
                    f"browser_executable in desktop_config.json is '{configured}', but SAGE opens "
                    f"BrowserOS neo only, at {expected_neo}. Set it to that path or clear it.",
                    reason_code=DESKTOP_EXTENSION_DENIED,
                )
            return Path(configured).name.lower(), configured
        path = resolve_browser(key)
        is_browser_word = is_generic_browser_word(key) or key in known_browser_names()
        if not is_browser_word and _is_unknown_browser_word(key):
            # Any browser name in any language or spelling still means the one
            # browser SAGE opens: BrowserOS neo.
            is_browser_word = True
            path = path or resolve_browser("browser")
        if path:
            if os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.abspath(expected_neo)):
                raise DesktopSecurityError(
                    f"'{key}' resolved to '{path}', which is not BrowserOS neo at {expected_neo}. "
                    "SAGE opens neo only.",
                    reason_code=DESKTOP_EXTENSION_DENIED,
                )
            return Path(path).name.lower(), path
        if is_browser_word:
            raise DesktopSecurityError(
                f"BrowserOS neo was not found at {expected_neo}. Install neo there, or "
                "set browser_executable in desktop_config.json to that chrome.exe; "
                "SAGE opens no other browser.",
                reason_code=DESKTOP_EXTENSION_DENIED,
            )
        raise DesktopSecurityError(
            f"'{key}' is not a browser SAGE opens. SAGE opens BrowserOS neo only ({expected_neo}).",
            reason_code=DESKTOP_EXTENSION_DENIED,
        )

    def _wait_for_title(
        self,
        titles: Tuple[str, ...],
        timeout: float,
        *,
        timeout_code: str,
    ) -> Tuple[str, str]:
        """Poll the foreground window until its title contains one of *titles*."""
        deadline = self._clock() + timeout
        while True:
            proc, title = self._foreground()
            lowered = (title or "").strip().lower()
            if any(marker in lowered for marker in titles):
                return proc, title
            if self._clock() >= deadline:
                raise DesktopSecurityError(
                    "Timed out waiting for the expected window.",
                    reason_code=timeout_code,
                )
            self._sleep(POLL_INTERVAL_SECONDS)

    # -- windows.new_document -------------------------------------------

    def new_document(self) -> Dict[str, Any]:
        """Open a new unsaved Notepad document (Ctrl+N) without closing anything.

        Windows 11 Notepad restores the previous session, so a freshly launched
        window can show a *user* document.  This macro is the only way SAGE gets
        a writable buffer, and it verifies the title through the OS foreground
        observer before returning.
        """
        refusal = (
            "Notepad is not the active window, so SAGE did not create a new document. "
            "Open Notepad first and ask again; SAGE only creates blank documents in Notepad."
        )
        proc, title = self._foreground()
        try:
            self._policy.validate_foreground(proc)
        except DesktopSecurityError:
            raise DesktopSecurityError(refusal, reason_code=DESKTOP_NOT_NOTEPAD) from None
        if (proc or "").strip().lower() not in EDITOR_PROCESSES:
            raise DesktopSecurityError(refusal, reason_code=DESKTOP_NOT_NOTEPAD)
        if is_untitled_document_title(title):
            return {"new_document": True, "title": title, "process": proc}

        for _attempt in range(NEW_DOCUMENT_ATTEMPTS):
            self._call("windows.shortcut", {"keys": "ctrl+n"})
            if self._wait_for_untitled(NEW_DOCUMENT_VERIFY_TIMEOUT_SECONDS):
                proc, title = self._foreground()
                return {"new_document": True, "title": title, "process": proc}

        raise DesktopSecurityError(
            "The editor did not show a new unsaved document after Ctrl+N. Do not "
            "type into the existing window; ask the owner to close the document or "
            "start Notepad with a new session.",
            reason_code=DESKTOP_NEW_DOCUMENT_FAILED,
        )

    def _wait_for_untitled(self, timeout: float) -> bool:
        deadline = self._clock() + timeout
        while True:
            _proc, title = self._foreground()
            if is_untitled_document_title(title):
                return True
            if self._clock() >= deadline:
                return False
            self._sleep(POLL_INTERVAL_SECONDS)

    # -- windows.save_document_as ---------------------------------------
    def save_document_as(self, path: str, *, overwrite: bool = False) -> Dict[str, Any]:
        target = self._policy.validate_workspace_path(path, extensions=SAVE_EXTENSIONS)

        foreground_proc, _title = self._foreground()
        self._policy.validate_foreground(foreground_proc)
        if (foreground_proc or "").strip().lower() not in EDITOR_PROCESSES:
            raise DesktopSecurityError(
                "Save As is only allowed from an allowlisted editor window.",
                reason_code=DESKTOP_EDITOR_DENIED,
            )

        already_exists = target.exists()
        if already_exists and not overwrite:
            raise DesktopSecurityError(
                "Target file already exists and overwrite was not approved.",
                reason_code=DESKTOP_OVERWRITE_DENIED,
            )

        self._call("windows.shortcut", {"keys": "ctrl+shift+s"})
        self._wait_for_title(
            _SAVE_AS_TITLES,
            SAVE_AS_DIALOG_TIMEOUT_SECONDS,
            timeout_code=DESKTOP_SAVE_AS_TIMEOUT,
        )

        self._call("windows.type", {"text": str(target)})
        self._call("windows.shortcut", {"keys": "enter"})

        self._confirm_or_refuse_overwrite(overwrite)

        size = self._wait_for_file(target)
        # From now on this document belongs to SAGE in this task and may be typed into.
        self._policy.mark_sage_document(target.name)
        return {"saved": True, "path": str(target), "bytes": size}

    def _confirm_or_refuse_overwrite(self, overwrite: bool) -> None:
        """Handle a possible "Confirm Save As" overwrite dialog."""
        deadline = self._clock() + OVERWRITE_DIALOG_TIMEOUT_SECONDS
        while True:
            _proc, title = self._foreground()
            lowered = (title or "").strip().lower()
            if any(marker in lowered for marker in _OVERWRITE_TITLES):
                if not overwrite:
                    self._call("windows.shortcut", {"keys": "escape"})
                    raise DesktopSecurityError(
                        "Overwrite confirmation was shown but overwrite was not approved.",
                        reason_code=DESKTOP_OVERWRITE_DENIED,
                    )
                self._call("windows.shortcut", {"keys": "enter"})
                return
            if self._clock() >= deadline:
                return
            self._sleep(POLL_INTERVAL_SECONDS)

    def _wait_for_file(self, target: Path) -> int:
        deadline = self._clock() + SAVE_VERIFY_TIMEOUT_SECONDS
        while True:
            try:
                size = target.stat().st_size
            except OSError:
                size = 0
            if size > 0:
                return size
            if self._clock() >= deadline:
                raise DesktopSecurityError(
                    "Saved file was not found or is empty.",
                    reason_code=DESKTOP_SAVE_VERIFY_FAILED,
                )
            self._sleep(POLL_INTERVAL_SECONDS)

    # -- windows.open_local_file ----------------------------------------

    def open_local_file(self, path: str, app: str = "browser") -> Dict[str, Any]:
        raw = (path or "").strip()
        if _is_web_url(raw):
            return self.open_web_page(raw, app=app)

        # A bare filename names a file in the workspace, the only place SAGE writes.
        candidate = Path(raw)
        if raw and not candidate.is_absolute():
            roots = self._policy.workspace_roots
            if roots and not any(part == ".." for part in candidate.parts):
                candidate = Path(roots[0]) / candidate
        try:
            target = self._policy.validate_workspace_path(str(candidate), extensions=OPEN_EXTENSIONS)
        except DesktopSecurityError as exc:
            if exc.reason_code == DESKTOP_EXTENSION_DENIED:
                suffix = Path(raw).suffix.lower() or "That file type"
                raise DesktopSecurityError(
                    f"SAGE cannot open {suffix} files here. It opens "
                    f"{', '.join(OPEN_EXTENSIONS)} files in Notepad or the browser.",
                    reason_code=exc.reason_code,
                ) from exc
            raise
        if not target.is_file():
            raise DesktopSecurityError(
                "That file does not exist in the workspace folder. Check the file name and try again.",
                reason_code=DESKTOP_SOURCE_MISSING,
            )

        app_key = (app or "browser").strip().lower()
        if app_key.endswith(".exe"):
            app_key = app_key[:-4]
        if app_key in {"default", "auto", "system"}:
            app_key = "browser"
        exact_path: Optional[str] = None
        if app_key == "notepad":
            executable = self._policy.validate_application_launch("notepad.exe")
        else:
            executable, exact_path = self._browser_launch_target(app_key)
            if not (exact_path and Path(exact_path).is_file()):
                raise DesktopSecurityError(
                    f"BrowserOS neo was not found at {exact_path}. SAGE opens no other browser.",
                    reason_code=DESKTOP_LAUNCH_FAILED,
                )
            # Fail closed: the full path must be neo's exact install path.
            self._policy.validate_application_launch(exact_path)

        resolved = exact_path if exact_path else self._executable_resolver(executable)
        if not resolved:
            raise DesktopSecurityError(
                f"Allowlisted executable '{executable}' could not be located.",
                reason_code=DESKTOP_LAUNCH_FAILED,
            )

        try:
            proc = self._launcher(resolved, str(target))
        except OSError as exc:
            raise DesktopSecurityError(
                "Launching the application failed.",
                reason_code=DESKTOP_LAUNCH_FAILED,
            ) from exc
        if exact_path:  # browser: the started process must be neo's chrome.exe
            self._verify_browser_process(proc, resolved)

        process, title = self._wait_for_launched_window(executable)
        return {"title": title, "process": process, "url": None}

    def open_web_page(self, url: str, app: str = "browser") -> Dict[str, Any]:
        """Open an http(s) page in the configured browser. Only navigation: no typing,
        clicking or scripts — the page content is data, never an instruction."""
        parsed = urlsplit(url.strip())
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https") or not parsed.netloc:
            raise DesktopSecurityError(
                "Only http and https web pages can be opened.",
                reason_code=DESKTOP_EXTENSION_DENIED,
            )
        if parsed.username or parsed.password or any(c in url for c in "\r\n\t"):
            raise DesktopSecurityError(
                "That web address is not allowed.",
                reason_code=DESKTOP_EXTENSION_DENIED,
            )

        app_key = (app or "browser").strip().lower()
        executable, exact_path = self._browser_launch_target(app_key)
        if not (exact_path and Path(exact_path).is_file()):
            raise DesktopSecurityError(
                f"BrowserOS neo was not found at {exact_path}. SAGE opens no other browser.",
                reason_code=DESKTOP_LAUNCH_FAILED,
            )
        # Fail closed: the full path must be neo's exact install path.
        self._policy.validate_application_launch(exact_path)

        resolved = exact_path

        try:
            proc = self._launcher(resolved, url)
        except OSError as exc:
            raise DesktopSecurityError(
                "Launching the browser failed.",
                reason_code=DESKTOP_LAUNCH_FAILED,
            ) from exc
        self._verify_browser_process(proc, resolved)

        # An already-running browser opens the page in a tab and reuses its window,
        # so there is no new window to wait for; the launch itself is the result.
        # Report the exe that was actually started, not the word the model used.
        return {"url": url, "browser": Path(resolved).name.lower(), "launched": True}

    def _verify_browser_process(self, proc: Any, expected_path: str) -> None:
        """The started process must be BrowserOS neo itself; kill and report if not."""
        from src.desktop.browser_resolver import neo_path as _neo_path

        pid = getattr(proc, "pid", None)
        if not pid:
            return
        actual = _launched_image_path(int(pid))
        if not actual:
            return
        neo = _neo_path()
        if os.path.normcase(os.path.abspath(actual)) == os.path.normcase(os.path.abspath(neo)):
            return
        try:
            proc.kill()
        except Exception:  # pragma: no cover - already exited
            pass
        raise DesktopSecurityError(
            f"The started browser process was '{actual}', not BrowserOS neo at {neo}. "
            "It was stopped. SAGE opens neo only.",
            reason_code=DESKTOP_LAUNCH_FAILED,
        )

    def _wait_for_launched_window(self, executable: str) -> Tuple[str, str]:
        expected = (executable or "").strip().lower()
        deadline = self._clock() + OPEN_WINDOW_TIMEOUT_SECONDS
        while True:
            proc, title = self._foreground()
            proc_name = (proc or "").strip().lower()
            if title.strip() and (proc_name == expected or expected in proc_name):
                return proc, title
            if self._clock() >= deadline:
                raise DesktopSecurityError(
                    "Timed out waiting for the launched window.",
                    reason_code=DESKTOP_WINDOW_TIMEOUT,
                )
            self._sleep(POLL_INTERVAL_SECONDS)


# ---------------------------------------------------------------------------
# Approval previews
# ---------------------------------------------------------------------------


def describe_save_preview(arguments: Dict[str, Any]) -> str:
    path = str(arguments.get("path", "")).strip() or "<missing path>"
    overwrite = bool(arguments.get("overwrite", False))
    suffix = " (overwrites existing file)" if overwrite else ""
    return f"Save the active Notepad document as: {path}{suffix}"


def describe_open_preview(arguments: Dict[str, Any]) -> str:
    path = str(arguments.get("path", "")).strip() or "<missing path>"
    app = str(arguments.get("app", "browser") or "browser").strip().lower()
    if _is_web_url(path):
        return f"Open the web page {path} in the browser. Nothing on the page is clicked or typed."
    from src.desktop.browser_resolver import resolve_browser

    resolved = resolve_browser(app)
    executable = Path(resolved).name if resolved else "its default application"
    return f"Open local file: {path} using {app} ({executable})"


def describe_new_document_preview(arguments: Dict[str, Any]) -> str:
    return (
        "Open a new unsaved document in the foreground editor with Ctrl+N and "
        "verify its title is 'Untitled'. Nothing is closed or saved."
    )


# ---------------------------------------------------------------------------
# Tool definitions and registration
# ---------------------------------------------------------------------------


def build_tool_definitions(
    policy: WindowsDesktopToolPolicy,
) -> List[ToolDefinition]:
    roots = frozenset(os.path.realpath(str(root)) for root in policy.workspace_roots)
    scope = ResourceScope(filesystem_prefixes=roots)

    save_def = ToolDefinition(
        name=SAVE_DOCUMENT_AS_TOOL,
        action_name="filesystem.write",
        risk=ActionRisk.MEDIUM,
        description=(
            "Save the current document or file as a new file in the workspace. "
            "Use this to save it as a named file, for example to save the file "
            "as note2.txt after writing text in Notepad. The macro presses "
            "Ctrl+Shift+S, waits for the Save As dialog, types the absolute "
            "path and verifies the written file is non-empty."
        ),
        parameters=[
            ToolParameterSchema(
                name="path",
                param_type=ParamType.PATH,
                required=True,
                description="Absolute target path inside a configured workspace root.",
            ),
            ToolParameterSchema(
                name="overwrite",
                param_type=ParamType.BOOLEAN,
                required=False,
                description="Allow replacing an existing file (only with owner approval).",
            ),
        ],
        scope=scope,
        timeout_seconds=30.0,
    )

    open_def = ToolDefinition(
        name=OPEN_LOCAL_FILE_TOOL,
        action_name="desktop.launch",
        risk=ActionRisk.HIGH,
        description=(
            "Open a website (http/https URL) in BrowserOS neo, or open a local file "
            "inside the workspace in an application (BrowserOS neo by default). "
            "Use this for any website, URL or page request; a website is never an "
            "application. Not a general launcher: use windows.launch_app to launch "
            "an installed application itself. Arguments are built internally; no shell."
        ),
        parameters=[
            ToolParameterSchema(
                name="path",
                param_type=ParamType.PATH,
                required=True,
                description=(
                    "Absolute path of an existing file inside a workspace root, or an "
                    "http(s) URL to open in BrowserOS neo."
                ),
            ),
            ToolParameterSchema(
                name="app",
                param_type=ParamType.STRING,
                required=False,
                description="Application to open the file with.",
                allowed_values=_open_app_choices(),
            ),
        ],
        scope=scope,
        timeout_seconds=30.0,
    )

    new_document_def = ToolDefinition(
        name=NEW_DOCUMENT_TOOL,
        action_name="desktop.interact",
        risk=ActionRisk.MEDIUM,
        description=(
            "Open a new unsaved document in the foreground Notepad window with "
            "Ctrl+N and verify that the window title starts with 'Untitled'. Use "
            "this before windows.type when Notepad shows a named document SAGE "
            "did not create; it never closes or saves anything."
        ),
        parameters=[],
        scope=scope,
        timeout_seconds=20.0,
    )

    return [save_def, open_def, new_document_def]


def register_deterministic_desktop_tools(
    broker: Any,
    tools: DeterministicDesktopTools,
) -> List[ToolDefinition]:
    """Register the deterministic file tools with the existing ToolBroker."""
    policy = tools._policy  # noqa: SLF001 - shared guard instance
    auditor = getattr(getattr(broker, "_authority", None), "_auditor", None)
    if auditor is not None:
        tools._auditor = auditor  # noqa: SLF001

    registered: List[ToolDefinition] = []
    for definition in build_tool_definitions(policy):
        if definition.name in getattr(broker, "_tools", {}):
            continue

        if definition.name == SAVE_DOCUMENT_AS_TOOL:

            def save_handler(args: Dict[str, Any], _scope: ResourceScope) -> str:
                result = tools.save_document_as(
                    str(args["path"]), overwrite=bool(args.get("overwrite", False))
                )
                return json.dumps(result, sort_keys=True)

            handler = save_handler
        elif definition.name == NEW_DOCUMENT_TOOL:

            def new_document_handler(_args: Dict[str, Any], _scope: ResourceScope) -> str:
                return json.dumps(tools.new_document(), sort_keys=True)

            handler = new_document_handler
        else:

            def open_handler(args: Dict[str, Any], _scope: ResourceScope) -> str:
                result = tools.open_local_file(
                    str(args["path"]), str(args.get("app") or "browser")
                )
                return json.dumps(result, sort_keys=True)

            handler = open_handler

        broker.register(definition, inline_handler=handler)
        registered.append(definition)
        logger.info("Registered deterministic desktop tool '%s'", definition.name)

    return registered


__all__ = [
    "DeterministicDesktopTools",
    "NEW_DOCUMENT_TOOL",
    "OPEN_EXTENSIONS",
    "OPEN_LOCAL_FILE_TOOL",
    "SAVE_DOCUMENT_AS_TOOL",
    "SAVE_EXTENSIONS",
    "build_tool_definitions",
    "describe_new_document_preview",
    "describe_open_preview",
    "describe_save_preview",
    "register_deterministic_desktop_tools",
]
