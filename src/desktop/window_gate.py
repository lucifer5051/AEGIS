"""Changed-window gate.

Detects that a window changed between observe -> act -> observe without
demanding byte-identical screenshots (cursor blink, clock ticks and caret
blinks would always look "different"). A window counts as changed when its
identity (hwnd/pid), title, process, rectangle or control-tree digest differ,
or when the screen-difference ratio exceeds a small threshold.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

#: Fraction of sampled pixels that must differ for an image to count as changed.
PIXEL_CHANGE_THRESHOLD = 0.02
#: Cursor/caret blink affects far less than this fraction of the frame.
_CARET_BLINK_RATIO = 0.005


@dataclass(frozen=True)
class WindowIdentity:
    hwnd: int
    pid: int
    process: str
    title: str
    left: int
    top: int
    width: int
    height: int

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WindowIdentity":
        rect = data.get("rect") or {}
        return cls(
            hwnd=int(data.get("hwnd", 0)),
            pid=int(data.get("pid", 0)),
            process=str(data.get("process", "")),
            title=str(data.get("title", "")),
            left=int(rect.get("left", data.get("left", 0))),
            top=int(rect.get("top", data.get("top", 0))),
            width=int(rect.get("width", data.get("width", 0))),
            height=int(rect.get("height", data.get("height", 0))),
        )


def control_digest(controls: Sequence[Dict[str, Any]]) -> str:
    """Stable digest of the visible control structure (ignores volatile text)."""
    rows: List[str] = []
    for c in controls:
        rect = c.get("rect") or {}
        rows.append("|".join(str(x) for x in (
            c.get("control_type", ""),
            c.get("automation_id", ""),
            c.get("name", "")[:80],
            c.get("enabled", True),
            rect.get("left", ""), rect.get("top", ""),
            rect.get("width", ""), rect.get("height", ""),
        )))
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()[:16]


def snapshot_digest(snapshot: Dict[str, Any]) -> str:
    """Digest of a full observation (identity + controls + optional image)."""
    ident = WindowIdentity.from_dict(snapshot)
    controls = snapshot.get("controls") or []
    payload = {
        "hwnd": ident.hwnd, "pid": ident.pid, "title": ident.title,
        "rect": [ident.left, ident.top, ident.width, ident.height],
        "controls": control_digest(controls),
    }
    if snapshot.get("image_digest"):
        payload["image"] = snapshot["image_digest"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def image_difference_ratio(before_bytes: Optional[bytes], after_bytes: Optional[bytes]) -> float:
    """Return the fraction of sampled pixels that differ between two images."""
    if not before_bytes or not after_bytes:
        return 0.0
    try:
        from io import BytesIO
        from PIL import Image

        a = Image.open(BytesIO(before_bytes)).convert("L")
        b = Image.open(BytesIO(after_bytes)).convert("L")
        if a.size != b.size:
            return 1.0
        a.thumbnail((160, 160))
        b.thumbnail((160, 160))
        pa, pb = list(a.getdata()), list(b.getdata())
        if not pa:
            return 0.0
        diff = sum(1 for x, y in zip(pa, pb) if abs(x - y) > 24)
        return diff / float(len(pa))
    except Exception:
        return 0.0


@dataclass(frozen=True)
class GateResult:
    changed: bool
    reason: str
    identity_changed: bool = False
    pixel_ratio: float = 0.0


def window_changed(
    before: Dict[str, Any],
    after: Dict[str, Any],
    before_image: Optional[bytes] = None,
    after_image: Optional[bytes] = None,
    pixel_threshold: float = PIXEL_CHANGE_THRESHOLD,
) -> GateResult:
    """Decide whether the observed window changed between two observations.

    Identity changes (different hwnd/pid or a vanished/renamed window) are
    always "changed" and are reported separately so the caller can re-confirm
    the target before acting.
    """
    bi = WindowIdentity.from_dict(before)
    ai = WindowIdentity.from_dict(after)
    identity_changed = (
        bi.hwnd != ai.hwnd or bi.pid != ai.pid
        or bi.process != ai.process or bi.title != ai.title
    )
    if identity_changed:
        return GateResult(True, "window identity or title changed", True, 0.0)

    if snapshot_digest(before) != snapshot_digest(after):
        return GateResult(True, "control tree changed", False, 0.0)

    ratio = image_difference_ratio(before_image, after_image)
    if ratio >= pixel_threshold:
        return GateResult(True, f"screen changed by {ratio:.1%} of pixels", False, ratio)
    return GateResult(False, "window unchanged (within tolerance)", False, ratio)
