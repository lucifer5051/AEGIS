"""Local Windows UI Automation control layer (pure Python, no external agent).

Extends SAGE's desktop tools with a local, typed control surface:

* list open windows (hwnd, pid, process, title, rect)
* read controls through Windows UI Automation (names, ids, types, bounds)
* act by control first (Invoke/Toggle/Value/Scroll/Selection patterns) with
  SendInput only as a fallback
* exclude password fields from reads and refuse to act on them
* confirm window identity (hwnd + pid + title) before every action
* one command per call; all coordinates are physical screen pixels

The module is import-safe on non-Windows machines: UIA parts raise
``UiaUnavailableError`` when comtypes or UIAutomationCore is missing.
"""

from __future__ import annotations

import base64
import ctypes
import io
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.desktop.commands import DesktopCommand, parse_keys
from src.desktop.errors import DesktopSecurityError
from src.desktop.screen_map import ScreenFrame, keys_to_vk, virtual_screen_rect

logger = logging.getLogger(__name__)

DESKTOP_PASSWORD_FIELD_DENIED = "DESKTOP_PASSWORD_FIELD_DENIED"
DESKTOP_WINDOW_IDENTITY_MISMATCH = "DESKTOP_FOCUS_DRIFT"
DESKTOP_CONTROL_NOT_FOUND = "DESKTOP_CONTROL_NOT_FOUND"
DESKTOP_ACTION_UNSUPPORTED = "DESKTOP_ACTION_UNSUPPORTED"
DESKTOP_FOREGROUND_DENIED = "DESKTOP_FOREGROUND_DENIED"

MAX_CONTROLS = 300
UNTRUSTED_TEXT_LIMIT = 120

#: UIA control type ids -> readable names (subset used by common apps).
CONTROL_TYPES: Dict[int, str] = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox", 50003: "ComboBox",
    50004: "Edit", 50005: "Hyperlink", 50006: "Image", 50007: "ListItem",
    50008: "List", 50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar",
    50015: "Slider", 50016: "Spinner", 50017: "StatusBar", 50018: "Tab",
    50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip",
    50023: "Tree", 50024: "TreeItem", 50025: "Custom", 50026: "Group",
    50027: "Thumb", 50028: "DataGrid", 50029: "DataItem", 50030: "Document",
    50031: "SplitButton", 50032: "Window", 50033: "Pane", 50034: "Header",
    50035: "HeaderItem", 50036: "Table", 50037: "TitleBar", 50038: "Separator",
    50039: "SemanticZoom", 50040: "AppBar",
}


class UiaUnavailableError(RuntimeError):
    """Raised when Windows UI Automation cannot be loaded on this machine."""


class PasswordFieldError(DesktopSecurityError):
    """Raised whenever a read or action would touch a password field."""


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    process: str
    rect: Dict[str, int]
    class_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hwnd": self.hwnd, "pid": self.pid, "title": self.title,
            "process": self.process, "rect": dict(self.rect),
            "class_name": self.class_name,
        }


def _clean_text(value: Any, limit: int = UNTRUSTED_TEXT_LIMIT) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    return text[:limit]


def _process_name(pid: int) -> str:
    """Resolve an executable basename for a pid without extra packages."""
    if os.name != "nt" or pid <= 0:
        return ""
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        pass
    return ""


class _Uia:
    """Lazily loaded comtypes UIAutomation singleton."""

    _instance: Optional["_Uia"] = None

    def __init__(self) -> None:
        if os.name != "nt":
            raise UiaUnavailableError("Windows UI Automation is only available on Windows")
        try:
            import comtypes
            import comtypes.client

            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA
        except Exception as exc:  # pragma: no cover - platform dependent
            raise UiaUnavailableError(f"UIAutomationCore unavailable: {exc}") from exc
        self.comtypes = comtypes
        self.UIA = UIA
        self.auto = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)

    @classmethod
    def get(cls) -> "_Uia":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance


def _rect_of(element: Any) -> Dict[str, int]:
    r = element.CurrentBoundingRectangle
    return {"left": int(r.left), "top": int(r.top),
            "width": max(0, int(r.right) - int(r.left)),
            "height": max(0, int(r.bottom) - int(r.top))}


def list_windows() -> List[Dict[str, Any]]:
    """List top-level windows that are visible, titled and non-empty."""
    uia = _Uia.get()
    UIA = uia.UIA
    root = uia.auto.GetRootElement()
    cond = uia.auto.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId, UIA.UIA_WindowControlTypeId)
    found = root.FindAll(UIA.TreeScope_Children, cond)
    windows: List[Dict[str, Any]] = []
    for i in range(found.Length):
        try:
            el = found.GetElement(i)
            if el.CurrentIsOffscreen:
                continue
            title = _clean_text(el.CurrentName, 160)
            used = el.CurrentProcessId
            # Windows 11 desktop host is an implementation detail, not an app.
            if not title or used in (0,) or title in ("Program Manager", "Windows Input Experience"):
                continue
            wins = [w for w in windows if w["hwnd"] == int(el.CurrentNativeWindowHandle)]
            if wins:
                continue
            rect = _rect_of(el)
            if rect["width"] <= 0 or rect["height"] <= 0:
                continue
            windows.append(WindowInfo(
                hwnd=int(el.CurrentNativeWindowHandle), pid=int(used), title=title,
                process=_process_name(int(used)), rect=rect,
                class_name=_clean_text(el.CurrentClassName, 80),
            ).to_dict())
        except Exception:
            continue
    return windows


def _window_element(hwnd: int) -> Any:
    uia = _Uia.get()
    return uia.auto.ElementFromHandle(int(hwnd))


def get_window_identity(hwnd: int) -> Optional[Dict[str, Any]]:
    """Read the live identity of a window (never trusts cached values)."""
    if os.name != "nt" or not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        if not user32.IsWindow(int(hwnd)):
            return None
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        el = _window_element(hwnd)
        title = _clean_text(el.CurrentName, 160) if el is not None else ""
        if not title:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(int(hwnd), buf, 256)
            title = _clean_text(buf.value, 160)
        p = int(pid.value)
        return {"hwnd": int(hwnd), "pid": p, "title": title,
                "process": _process_name(p), "rect": _rect_of(el) if el is not None else {}}
    except Exception:
        return None


def verify_window_identity(expected_hwnd: int, expected_pid: int, expected_title: str) -> Dict[str, Any]:
    """Confirm hwnd+pid+title still match before acting on a window."""
    live = get_window_identity(expected_hwnd)
    if live is None:
        raise DesktopSecurityError(
            f"window {expected_hwnd} no longer exists",
            reason_code=DESKTOP_WINDOW_IDENTITY_MISMATCH,
        )
    if int(live["pid"]) != int(expected_pid) or live["title"] != expected_title:
        raise DesktopSecurityError(
            "window identity changed "
            f"(expected pid={expected_pid} title={expected_title!r}, "
            f"got pid={live['pid']} title={live['title']!r})",
            reason_code=DESKTOP_WINDOW_IDENTITY_MISMATCH,
        )
    return live


def _is_password(el: Any) -> bool:
    try:
        return bool(el.CurrentIsPassword)
    except Exception:
        return False


def read_controls(hwnd: int, max_controls: int = MAX_CONTROLS, max_depth: int = 8) -> List[Dict[str, Any]]:
    """Read the control tree of a window. Password fields are marked, never read."""
    uia = _Uia.get()
    UIA = uia.UIA
    el = _window_element(hwnd)
    if el is None:
        return []
    found = el.FindAll(UIA.TreeScope_Descendants, uia.auto.CreateTrueCondition())
    total = min(found.Length, max_controls)
    controls: List[Dict[str, Any]] = []
    for i in range(total):
        try:
            c = found.GetElement(i)
            password = _is_password(c)
            ctype = CONTROL_TYPES.get(int(c.CurrentControlType), str(int(c.CurrentControlType)))
            entry: Dict[str, Any] = {
                "control_index": i,
                "control_type": ctype,
                "automation_id": _clean_text(c.CurrentAutomationId, 80),
                "name": "" if password else _clean_text(c.CurrentName),
                "enabled": bool(c.CurrentIsEnabled),
                "offscreen": bool(c.CurrentIsOffscreen),
                "is_password": password,
                "rect": _rect_of(c),
            }
            if password:
                entry["redacted"] = True
            controls.append(entry)
        except Exception:
            continue
    return controls


def _find_control(hwnd: int, target: Any) -> Tuple[Any, Dict[str, Any]]:
    """Locate a control by index, automation id or name; refuse password fields."""
    uia = _Uia.get()
    UIA = uia.UIA
    el = _window_element(hwnd)
    if el is None:
        raise DesktopSecurityError("window disappeared", reason_code=DESKTOP_CONTROL_NOT_FOUND)
    found = el.FindAll(UIA.TreeScope_Descendants, uia.auto.CreateTrueCondition())

    chosen = None
    chosen_index = -1

    def snapshot_of(c: Any, idx: int) -> Dict[str, Any]:
        password = _is_password(c)
        return {
            "control_index": idx,
            "control_type": CONTROL_TYPES.get(int(c.CurrentControlType), ""),
            "automation_id": _clean_text(c.CurrentAutomationId, 80),
            "name": "" if password else _clean_text(c.CurrentName),
            "is_password": password,
            "enabled": bool(c.CurrentIsEnabled),
            "rect": _rect_of(c),
        }

    if getattr(target, "control_index", None) is not None:
        idx = int(target.control_index)
        if idx < 0 or idx >= found.Length:
            raise DesktopSecurityError("control index out of range", reason_code=DESKTOP_CONTROL_NOT_FOUND)
        chosen = found.GetElement(idx)
        chosen_index = idx
    elif getattr(target, "automation_id", ""):
        for i in range(found.Length):
            c = found.GetElement(i)
            try:
                if c.CurrentAutomationId == target.automation_id:
                    chosen, chosen_index = c, i
                    break
            except Exception:
                continue
    elif getattr(target, "name", ""):
        for i in range(found.Length):
            c = found.GetElement(i)
            try:
                if _is_password(c):
                    continue
                if _clean_text(c.CurrentName) == target.name or _clean_text(c.CurrentName, 200) == target.name:
                    chosen, chosen_index = c, i
                    break
            except Exception:
                continue
    if chosen is None:
        raise DesktopSecurityError("control not found in window", reason_code=DESKTOP_CONTROL_NOT_FOUND)
    info = snapshot_of(chosen, chosen_index)
    if info["is_password"]:
        raise PasswordFieldError(
            "password fields are excluded from control and cannot be read or changed",
            reason_code=DESKTOP_PASSWORD_FIELD_DENIED,
        )
    if not info["enabled"]:
        raise DesktopSecurityError("control is disabled", reason_code=DESKTOP_ACTION_UNSUPPORTED)
    return chosen, info


# ---------------------------------------------------------------------------
# Patterns (control-first actions)
# ---------------------------------------------------------------------------

def _pattern(element: Any, pattern_id: int, interface: str) -> Optional[Any]:
    uia = _Uia.get()
    UIA = uia.UIA
    try:
        raw = element.GetCurrentPattern(pattern_id)
        if raw is None:
            return None
        iface = getattr(UIA, interface)
        return raw.QueryInterface(iface)
    except Exception:
        return None


def _invoke_pattern(element: Any) -> bool:
    p = _pattern(element, _Uia.get().UIA.UIA_InvokePatternId, "IUIAutomationInvokePattern")
    if p is None:
        return False
    p.Invoke()
    return True


def _toggle_pattern(element: Any) -> bool:
    p = _pattern(element, _Uia.get().UIA.UIA_TogglePatternId, "IUIAutomationTogglePattern")
    if p is None:
        return False
    p.Toggle()
    return True


def _value_pattern(element: Any, value: Optional[str] = None) -> Tuple[bool, str]:
    p = _pattern(element, _Uia.get().UIA.UIA_ValuePatternId, "IUIAutomationValuePattern")
    if p is None:
        return False, ""
    if value is None:
        return True, str(p.CurrentValue or "")
    if bool(p.CurrentIsReadOnly):
        return False, ""
    p.SetValue(value)
    return True, value


def _scroll_pattern(element: Any, direction: str, amount: str) -> bool:
    UIA = _Uia.get().UIA
    p = _pattern(element, UIA.UIA_ScrollPatternId, "IUIAutomationScrollPattern")
    if p is None:
        return False
    amt = UIA.ScrollAmount_Large if amount == "large" else UIA.ScrollAmount_Small
    no = UIA.ScrollAmount_NoAmount
    if direction == "down":
        p.Scroll(no, amt)
    elif direction == "up":
        p.Scroll(no, -amt)
    elif direction == "right":
        p.Scroll(amt, no)
    elif direction == "left":
        p.Scroll(-amt, no)
    return True


# ---------------------------------------------------------------------------
# SendInput fallback (never used when a control pattern works)
# ---------------------------------------------------------------------------

_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", _ULONG_PTR)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", _ULONG_PTR)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort), ("wParamH", ctypes.c_ushort)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000


def _send_inputs(inputs: Sequence[_INPUT]) -> None:
    if not inputs:
        return
    arr = (_INPUT * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise DesktopSecurityError("SendInput was blocked", reason_code=DESKTOP_ACTION_UNSUPPORTED)


def _key_event(vk: int, up: bool) -> _INPUT:
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = _KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    return inp


def send_key_combo(combo: Tuple[str, ...]) -> None:
    mods, final_vk = keys_to_vk(combo)
    events: List[_INPUT] = [_key_event(m, False) for m in mods]
    events.append(_key_event(final_vk, False))
    events.append(_key_event(final_vk, True))
    events.extend(_key_event(m, True) for m in reversed(mods))
    _send_inputs(events)


def _unicode_units(text: str) -> List[int]:
    units: List[int] = []
    for ch in text:
        code = ord(ch)
        if code <= 0xFFFF:
            units.append(code)
        else:
            offset = code - 0x10000
            units.append(0xD800 + (offset >> 10))
            units.append(0xDC00 + (offset & 0x3FF))
    return units


def send_unicode_text(text: str) -> None:
    events: List[_INPUT] = []
    for unit in _unicode_units(text):
        events.append(_INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(
            ki=_KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0))))
        events.append(_INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(
            ki=_KEYBDINPUT(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))))
    _send_inputs(events)


def send_click_at(screen_x: int, screen_y: int) -> None:
    left, top, width, height = virtual_screen_rect()
    nx = int(round((screen_x - left) * 65535 / max(1, width - 1)))
    ny = int(round((screen_y - top) * 65535 / max(1, height - 1)))
    move = _INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=_MOUSEINPUT(
        nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, 0)))
    down = _INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, 0)))
    up = _INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, 0)))
    _send_inputs([move, down, up])


def _wait_foreground(user32: Any, hwnd: int, attempts: int = 10) -> bool:
    for _ in range(attempts):
        if int(user32.GetForegroundWindow()) == hwnd:
            return True
        time.sleep(0.05)
    return int(user32.GetForegroundWindow()) == hwnd


def _focus_window(hwnd: int, expected_pid: int) -> None:
    hwnd = int(hwnd)
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if int(user32.GetForegroundWindow()) == hwnd:
        return
    user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)  # SW_RESTORE / SW_SHOW
    fg = int(user32.GetForegroundWindow())
    fg_thread = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
    target_thread = int(user32.GetWindowThreadProcessId(hwnd, None))
    current_thread = int(kernel32.GetCurrentThreadId())
    attached: List[int] = []
    for thread_id in {fg_thread, target_thread}:
        if thread_id and thread_id != current_thread and \
                user32.AttachThreadInput(current_thread, thread_id, True):
            attached.append(thread_id)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        for thread_id in attached:
            user32.AttachThreadInput(current_thread, thread_id, False)
    if _wait_foreground(user32, hwnd):
        return
    # A background process is refused foreground while another app holds the
    # foreground lock; a synthetic ALT tap releases it the way a real key press does.
    vk_menu = 0x12  # VK_MENU
    keyeventf_keyup = 0x0002
    user32.keybd_event(vk_menu, 0, 0, 0)
    user32.keybd_event(vk_menu, 0, keyeventf_keyup, 0)
    user32.SetForegroundWindow(hwnd)
    if not _wait_foreground(user32, hwnd):
        raise DesktopSecurityError("window could not be brought to the foreground",
                                   reason_code=DESKTOP_FOREGROUND_DENIED)


def _control_center(info: Dict[str, Any]) -> Tuple[int, int]:
    r = info.get("rect") or {}
    return int(r.get("left", 0)) + max(1, int(r.get("width", 0))) // 2, \
        int(r.get("top", 0)) + max(1, int(r.get("height", 0))) // 2


def is_foreground(hwnd: int) -> bool:
    if os.name != "nt":
        return False
    return int(ctypes.windll.user32.GetForegroundWindow()) == int(hwnd)


def capture_window_png(hwnd: int) -> Tuple[bytes, ScreenFrame]:
    """Grab the window rectangle (or virtual screen) as JPEG bytes for vision."""
    from PIL import ImageGrab

    left, top, width, height = virtual_screen_rect()
    bbox = (left, top, left + width, top + height)
    ident = get_window_identity(hwnd) if hwnd else None
    if ident and ident.get("rect"):
        r = ident["rect"]
        if r.get("width", 0) > 0 and r.get("height", 0) > 0:
            bbox = (r["left"], r["top"], r["left"] + r["width"], r["top"] + r["height"])
    img = ImageGrab.grab(bbox=bbox)
    frame = ScreenFrame(img.width, img.height, bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1])
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=72)
    return buf.getvalue(), frame


# ---------------------------------------------------------------------------
# Action entry point (one command per call)
# ---------------------------------------------------------------------------

def execute_command(command: DesktopCommand, frame: Optional[ScreenFrame] = None) -> Dict[str, Any]:
    """Execute one validated DesktopCommand with identity re-check and guards.

    Returns a dict describing what ran (``method`` is 'pattern' or 'sendinput').
    Raises DesktopSecurityError (incl. PasswordFieldError) on refusal.
    """
    action = command.action
    if action == "wait":
        time.sleep(command.milliseconds / 1000.0)
        return {"action": action, "ok": True, "method": "wait"}

    if action == "launch":
        from src.desktop.action_adapter import resolve_allowlisted_executable
        from src.desktop.browser_resolver import is_browser_name, neo_path
        from src.desktop.config import WindowsMCPConfig
        from src.desktop.policy import WindowsDesktopToolPolicy
        import subprocess

        validated = WindowsDesktopToolPolicy(
            WindowsMCPConfig.load_default()
        ).validate_application_launch(command.launch)
        policy_exec = resolve_allowlisted_executable(validated)
        if not policy_exec:
            if is_browser_name(command.launch):
                raise DesktopSecurityError(
                    f"BrowserOS neo was not found at {neo_path()}. SAGE opens no other browser.",
                    reason_code=DESKTOP_ACTION_UNSUPPORTED,
                )
            raise DesktopSecurityError(f"'{command.launch}' is not an installed allowlisted app",
                                       reason_code=DESKTOP_ACTION_UNSUPPORTED)
        proc = subprocess.Popen([policy_exec])
        return {"action": action, "ok": True, "method": "launch", "pid": proc.pid}

    target = command.target
    if target is None:
        raise DesktopSecurityError("action requires a confirmed window target",
                                   reason_code=DESKTOP_WINDOW_IDENTITY_MISMATCH)

    # 1. Confirm window identity immediately before acting.
    verify_window_identity(target.hwnd, target.pid, target.title)
    # 2. Bring the target to the foreground (also blocks acting on a hidden window).
    _focus_window(target.hwnd, target.pid)
    # 3. Re-confirm after focus (focus may have raced a different window).
    verify_window_identity(target.hwnd, target.pid, target.title)

    if action == "focus_window":
        return {"action": action, "ok": True, "method": "foreground"}

    element, info = _find_control(target.hwnd, target)
    method = "pattern"

    if action == "invoke":
        if not _invoke_pattern(element):
            cx, cy = _control_center(info)
            send_click_at(cx, cy)
            method = "sendinput"
    elif action == "click":
        if not _invoke_pattern(element):
            cx, cy = _control_center(info)
            send_click_at(cx, cy)
            method = "sendinput"
    elif action == "toggle":
        if not _toggle_pattern(element):
            cx, cy = _control_center(info)
            send_click_at(cx, cy)
            method = "sendinput"
    elif action == "scroll":
        ok = _scroll_pattern(element, command.direction, command.amount)
        if not ok:
            cx, cy = _control_center(info)
            send_click_at(cx, cy)
            wheel = 120 * (3 if command.amount == "large" else 1)
            bucket = {"up": -wheel, "down": wheel}.get(command.direction, 0)
            if bucket:
                mi = _MOUSEINPUT(0, 0, bucket & 0xFFFFFFFF, 0x0800, 0, 0)  # MOUSEEVENTF_WHEEL
                _send_inputs([_INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])
            elif command.direction in ("left", "right"):
                hwheel = wheel if command.direction == "right" else -wheel
                mi = _MOUSEINPUT(0, 0, hwheel & 0xFFFFFFFF, 0x01000, 0, 0)  # MOUSEEVENTF_HWHEEL
                _send_inputs([_INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=mi))])
            method = "sendinput"
    elif action == "type":
        ok, _ = _value_pattern(element, command.text)
        if not ok:
            element.SetFocus()
            send_unicode_text(command.text)
            method = "sendinput"
    elif action == "set_value":
        ok, _ = _value_pattern(element, command.value)
        if not ok:
            element.SetFocus()
            send_key_combo(("ctrl", "a"))
            send_unicode_text(command.value)
            method = "sendinput"
    elif action == "key":
        element.SetFocus()
        send_key_combo(command.keys)
        method = "sendinput"
    else:
        raise DesktopSecurityError(f"unsupported action '{action}'",
                                   reason_code=DESKTOP_ACTION_UNSUPPORTED)

    return {"action": action, "ok": True, "method": method,
            "control": {k: info[k] for k in ("control_index", "control_type", "automation_id", "name")}}
