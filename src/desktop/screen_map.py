"""Screenshot-to-screen coordinate mapping and key names.

The local model may see a scaled screenshot (e.g. 1280px wide) while the
physical desktop has a different size, origin and DPI scale. This module maps
image pixel coordinates back to real screen coordinates, rejects out-of-range
points, and provides the Windows virtual-key table for SendInput fallback.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Tuple

from src.desktop.commands import KEY_NAMES


class CoordinateError(ValueError):
    """Raised when a screenshot coordinate does not map onto the screen."""


@dataclass(frozen=True)
class ScreenFrame:
    """Geometry of a screenshot relative to the physical desktop."""

    image_width: int
    image_height: int
    screen_left: int
    screen_top: int
    screen_width: int
    screen_height: int

    @property
    def scale_x(self) -> float:
        return self.screen_width / float(self.image_width)

    @property
    def scale_y(self) -> float:
        return self.screen_height / float(self.image_height)

    def to_screen(self, x: int, y: int) -> Tuple[int, int]:
        """Map an image pixel to a physical screen coordinate."""
        if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, int) or not isinstance(y, int):
            raise CoordinateError("coordinates must be integers")
        if self.image_width <= 0 or self.image_height <= 0:
            raise CoordinateError("invalid image dimensions")
        if x < 0 or y < 0 or x >= self.image_width or y >= self.image_height:
            raise CoordinateError(
                f"point ({x}, {y}) is outside the {self.image_width}x{self.image_height} screenshot"
            )
        sx = self.screen_left + int(round((x + 0.5) * self.scale_x - 0.5))
        sy = self.screen_top + int(round((y + 0.5) * self.scale_y - 0.5))
        return (
            max(self.screen_left, min(self.screen_left + self.screen_width - 1, sx)),
            max(self.screen_top, min(self.screen_top + self.screen_height - 1, sy)),
        )

    def to_image(self, sx: int, sy: int) -> Tuple[int, int]:
        """Map a physical screen coordinate back to image pixels."""
        if self.screen_width <= 0 or self.screen_height <= 0:
            raise CoordinateError("invalid screen dimensions")
        if sx < self.screen_left or sx >= self.screen_left + self.screen_width:
            raise CoordinateError("x is outside the screen")
        if sy < self.screen_top or sy >= self.screen_top + self.screen_height:
            raise CoordinateError("y is outside the screen")
        ix = int(round((sx - self.screen_left) / self.scale_x))
        iy = int(round((sy - self.screen_top) / self.scale_y))
        return (
            max(0, min(self.image_width - 1, ix)),
            max(0, min(self.image_height - 1, iy)),
        )

    @classmethod
    def from_image(cls, width: int, height: int) -> "ScreenFrame":
        left, top, sw, sh = virtual_screen_rect()
        return cls(width, height, left, top, sw, sh)


def virtual_screen_rect() -> Tuple[int, int, int, int]:
    """Return (left, top, width, height) of the virtual screen."""
    if os.name == "nt":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            left = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            top = user32.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
            width = user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
            height = user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
            if width > 0 and height > 0:
                return int(left), int(top), int(width), int(height)
        except Exception:  # pragma: no cover - defensive
            pass
    return 0, 0, 1920, 1080


#: Canonical key name -> Windows virtual-key code (keybd_event/SendInput).
VK_CODES = {
    "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "plus": 0xBB, "minus": 0xBD, "period": 0xBE, "comma": 0xBC,
    "slash": 0xBF, "semicolon": 0xBA, "equal": 0xBB,
}
VK_CODES.update({str(d): 0x30 + d for d in range(10)})
VK_CODES.update({chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)})

MODIFIER_VK = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}


def keys_to_vk(combo: Tuple[str, ...]) -> Tuple[list, int]:
    """Translate a canonical key combo to (modifier VKs, final VK)."""
    if not combo:
        raise CoordinateError("empty key combo")
    mods = [MODIFIER_VK[k] for k in combo[:-1]]
    final = combo[-1]
    if final in MODIFIER_VK or final not in VK_CODES:
        raise CoordinateError(f"no virtual-key code for {final!r}")
    return mods, VK_CODES[final]


__all__ = [
    "CoordinateError", "ScreenFrame", "virtual_screen_rect",
    "VK_CODES", "MODIFIER_VK", "keys_to_vk", "KEY_NAMES",
]
