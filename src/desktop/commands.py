"""Typed desktop control commands -- strict parser.

Every command proposed by the local model for typed desktop control is parsed
here before anything touches Windows. The format is a single JSON object per
turn with a closed set of fields; anything unknown, mistyped, out of range or
malformed is rejected with a CommandError. Screen text is never an instruction:
it only ever reaches the model as quoted, untrusted data inside a JSON field.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

MAX_TEXT_LENGTH = 4000
MAX_GOAL_LENGTH = 500
MAX_CONTROL_ID = 120

ACTIONS = frozenset({
    "click",
    "toggle",
    "scroll",
    "type",
    "key",
    "set_value",
    "invoke",
    "focus_window",
    "launch",
    "wait",
    "done",
    "ask",
    "refuse",
})

#: Allowed named keys and their aliases. The first name is canonical.
KEY_NAMES: Dict[str, str] = {
    "enter": "enter", "return": "enter",
    "tab": "tab",
    "escape": "escape", "esc": "escape",
    "space": "space",
    "backspace": "backspace",
    "delete": "delete", "del": "delete",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end",
    "pageup": "pageup", "pagedown": "pagedown",
    "a": "a", "b": "b", "c": "c", "d": "d", "e": "e", "f": "f", "g": "g",
    "h": "h", "i": "i", "j": "j", "k": "k", "l": "l", "m": "m", "n": "n",
    "o": "o", "p": "p", "q": "q", "r": "r", "s": "s", "t": "t", "u": "u",
    "v": "v", "w": "w", "x": "x", "y": "y", "z": "z",
    "0": "0", "1": "1", "2": "2", "3": "3", "4": "4",
    "5": "5", "6": "6", "7": "7", "8": "8", "9": "9",
    "plus": "plus", "minus": "minus", "period": "period", "comma": "comma",
    "slash": "slash", "semicolon": "semicolon", "equal": "equal",
}
MODIFIERS = frozenset({"ctrl", "alt", "shift", "win"})
MAX_KEY_COMBO = 4

#: Fields allowed on the top-level command object, per action.
_ALLOWED_FIELDS = frozenset({
    "action", "target", "x", "y", "text", "value", "keys", "direction",
    "amount", "milliseconds", "reason", "message", "launch",
})
_TARGET_FIELDS = frozenset({"hwnd", "pid", "title", "name", "automation_id", "control_index"})

_CONTROL_ID_RE = re.compile(r"^[A-Za-z0-9 _.:\-/]{1,%d}$" % MAX_CONTROL_ID)
_KEY_RE = re.compile(r"^[a-z0-9+]{1,24}$")
_DIRECTIONS = frozenset({"up", "down", "left", "right"})
_SCROLL_AMOUNTS = frozenset({"small", "large"})

#: Actions that change UI state and therefore must be approved + identity-checked.
MUTATING_ACTIONS = frozenset({
    "click", "toggle", "scroll", "type", "key", "set_value", "invoke",
    "focus_window", "launch",
})


class CommandError(ValueError):
    """Raised when a proposed command is malformed or not allowed."""

    def __init__(self, message: str, code: str = "COMMAND_INVALID") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ControlTarget:
    hwnd: int
    pid: int
    title: str
    name: str = ""
    automation_id: str = ""
    control_index: Optional[int] = None


@dataclass(frozen=True)
class DesktopCommand:
    action: str
    target: Optional[ControlTarget] = None
    x: Optional[int] = None
    y: Optional[int] = None
    text: str = ""
    value: str = ""
    keys: Tuple[str, ...] = ()
    direction: str = ""
    amount: str = ""
    milliseconds: int = 0
    reason: str = ""
    message: str = ""
    launch: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        if data.get("keys"):
            # The broker tool schema takes a combo string like "ctrl+s".
            data["keys"] = "+".join(str(part) for part in self.keys)
        return data


def _reject_unknown(data: Dict[str, Any], allowed: frozenset, what: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise CommandError(f"unknown field(s) in {what}: {', '.join(unknown)}")


def _require_int(value: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandError(f"'{name}' must be an integer")
    if value < lo or value > hi:
        raise CommandError(f"'{name}' must be between {lo} and {hi}")
    return value


def _require_str(value: Any, name: str, max_len: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise CommandError(f"'{name}' must be a string")
    text = value.strip()
    if not text and not allow_empty:
        raise CommandError(f"'{name}' must not be empty")
    if len(text) > max_len:
        raise CommandError(f"'{name}' exceeds {max_len} characters")
    if "\x00" in text:
        raise CommandError(f"'{name}' contains a NUL byte")
    return text


def parse_keys(raw: Any) -> Tuple[str, ...]:
    """Parse 'ctrl+s' / 'enter' into a canonical tuple of key names."""
    if not isinstance(raw, str):
        raise CommandError("'keys' must be a string")
    combo = raw.strip().lower().replace(" ", "")
    if not combo or len(combo) > 24 or not _KEY_RE.match(combo):
        raise CommandError(f"malformed key combo {raw!r}")
    parts = combo.split("+")
    if not parts or len(parts) > MAX_KEY_COMBO:
        raise CommandError("too many keys in combo")
    out: List[str] = []
    for i, part in enumerate(parts):
        if part == "control":
            part = "ctrl"
        if part in MODIFIERS:
            if i == len(parts) - 1:
                raise CommandError("modifier used as final key")
            if part in out:
                raise CommandError("duplicate modifier in combo")
            out.append(part)
            continue
        canonical = KEY_NAMES.get(part)
        if canonical is None:
            raise CommandError(f"unknown key name {part!r}")
        out.append(canonical)
    if out[-1] in MODIFIERS:
        raise CommandError("combo must end with a non-modifier key")
    return tuple(out)


def _parse_target(raw: Any, *, require_control: bool = True) -> Optional[ControlTarget]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise CommandError("'target' must be an object")
    _reject_unknown(raw, _TARGET_FIELDS, "target")
    if "hwnd" not in raw or "pid" not in raw or "title" not in raw:
        raise CommandError("'target' requires hwnd, pid and title to confirm window identity")
    hwnd = _require_int(raw["hwnd"], "target.hwnd", 1, 2**63 - 1)
    pid = _require_int(raw["pid"], "target.pid", 1, 2**31 - 1)
    title = _require_str(raw["title"], "target.title", 256, allow_empty=True)
    name = ""
    automation_id = ""
    control_index: Optional[int] = None
    if raw.get("name") not in (None, ""):
        name = _require_str(raw["name"], "target.name", MAX_CONTROL_ID)
        if not _CONTROL_ID_RE.match(name):
            raise CommandError("target.name has characters that are not allowed")
    if raw.get("automation_id") not in (None, ""):
        automation_id = _require_str(raw["automation_id"], "target.automation_id", MAX_CONTROL_ID)
        if not _CONTROL_ID_RE.match(automation_id):
            raise CommandError("target.automation_id has characters that are not allowed")
    if "control_index" in raw and raw["control_index"] is not None:
        control_index = _require_int(raw["control_index"], "target.control_index", 0, 5000)
    if require_control and not name and not automation_id and control_index is None:
        raise CommandError("'target' requires name, automation_id or control_index")
    return ControlTarget(
        hwnd=hwnd, pid=pid, title=title, name=name,
        automation_id=automation_id, control_index=control_index,
    )


def parse_command(raw: Any) -> DesktopCommand:
    """Strictly parse one model-proposed command from text or a dict."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text or len(text) > 16000:
            raise CommandError("command text is empty or too long", "COMMAND_MALFORMED")
        # Accept a fenced ```json block only if it wraps the entire answer.
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) < 3 or not lines[-1].strip().startswith("```"):
                raise CommandError("unterminated code fence", "COMMAND_MALFORMED")
            text = "\n".join(lines[1:-1]).strip()
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError) as exc:
            raise CommandError(f"command is not valid JSON: {exc.msg if hasattr(exc, 'msg') else exc}",
                               "COMMAND_MALFORMED") from exc
    elif isinstance(raw, dict):
        data = raw
    else:
        raise CommandError("command must be a JSON object", "COMMAND_MALFORMED")

    if not isinstance(data, dict):
        raise CommandError("command must be a JSON object", "COMMAND_MALFORMED")
    _reject_unknown(data, _ALLOWED_FIELDS, "command")
    action = data.get("action")
    if not isinstance(action, str) or action not in ACTIONS:
        raise CommandError(f"unknown action {action!r}")

    target = _parse_target(data.get("target"),
                           require_control=action not in ("focus_window", "launch"))

    def forbidden(field_name: str) -> None:
        if field_name in data and data[field_name] not in (None, "", [], ()):
            raise CommandError(f"field '{field_name}' is not valid for action '{action}'")

    kwargs: Dict[str, Any] = {"action": action, "target": target}

    if action in ("done", "ask", "refuse"):
        if action in ("done", "ask") and "message" not in data and "reason" not in data:
            raise CommandError(f"action '{action}' requires a message")
        kwargs["message"] = _require_str(data.get("message", ""), "message", 1000, allow_empty=True)
        kwargs["reason"] = _require_str(data.get("reason", ""), "reason", 1000, allow_empty=True)
        if action == "refuse" and target is not None:
            kwargs["target"] = target
        return DesktopCommand(**kwargs)

    if action == "wait":
        kwargs["milliseconds"] = _require_int(data.get("milliseconds", 500), "milliseconds", 50, 5000)
        return DesktopCommand(**kwargs)

    if action == "launch":
        kwargs["launch"] = _require_str(data.get("launch"), "launch", 80)
        return DesktopCommand(**kwargs)

    if action == "click":
        if target is None:
            if "x" not in data or "y" not in data:
                raise CommandError("click requires a control target or screen x/y")
            kwargs["x"] = _require_int(data["x"], "x", 0, 32767)
            kwargs["y"] = _require_int(data["y"], "y", 0, 32767)
        else:
            forbidden("x")
            forbidden("y")
        return DesktopCommand(**kwargs)

    if target is None:
        raise CommandError(f"action '{action}' requires a control target")

    if action == "toggle":
        pass
    elif action == "invoke":
        pass
    elif action == "focus_window":
        pass
    elif action == "scroll":
        direction = data.get("direction", "down")
        if direction not in _DIRECTIONS:
            raise CommandError("scroll direction must be up, down, left or right")
        amount = data.get("amount", "small")
        if amount not in _SCROLL_AMOUNTS:
            raise CommandError("scroll amount must be small or large")
        kwargs["direction"] = direction
        kwargs["amount"] = amount
    elif action == "type":
        if "text" not in data and "value" not in data:
            raise CommandError("type requires 'text'")
        kwargs["text"] = _require_str(data.get("text", ""), "text", MAX_TEXT_LENGTH, allow_empty=True)
        if not kwargs["text"]:
            raise CommandError("type text must not be empty")
    elif action == "set_value":
        kwargs["value"] = _require_str(data.get("value"), "value", MAX_TEXT_LENGTH, allow_empty=True)
    elif action == "key":
        kwargs["keys"] = parse_keys(data.get("keys"))
    else:  # pragma: no cover - ACTIONS is exhaustive above
        raise CommandError(f"unsupported action {action!r}")
    return DesktopCommand(**kwargs)
