"""Owner-facing permission levels (Prompt 28 Phase 3.1).

Four levels, mapped ONLY onto the existing Trust Core autonomy tiers
(src/trust is not modified):

    L1 read-only        -> AutonomyTier.SAFE_BOUNDED   (only LOW autonomous)
    L2 ask first        -> AutonomyTier.STRICT_MANUAL  (default)
    L3 trusted workspace-> AutonomyTier.SUPERVISED     (MEDIUM autonomous)
    L4 full automation  -> AutonomyTier.FULL_BOUNDED   (MEDIUM+HIGH autonomous)

CRITICAL actions (email_send, file_delete, code execution...) always require
approval at every level because the tiers escalate risk above their maximum
autonomous level - that is Trust Core behaviour, not something this module
weakens.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from src.trust.policy import AutonomyTier

LEVELS: Dict[int, "PermissionLevel"] = {}


@dataclass(frozen=True)
class PermissionLevel:
    number: int
    name: str
    tier: AutonomyTier
    summary: str
    autonomous_risks: str


_LEVELS = (
    PermissionLevel(1, "Read-only", AutonomyTier.SAFE_BOUNDED,
                    "Read-only actions run; anything that changes state asks.", "LOW"),
    PermissionLevel(2, "Ask first", AutonomyTier.STRICT_MANUAL,
                    "Default: every mutation asks for approval.", "LOW"),
    PermissionLevel(3, "Trusted workspace", AutonomyTier.SUPERVISED,
                    "MEDIUM actions (file writes, document creation, desktop typing) run without asking.",
                    "LOW, MEDIUM"),
    PermissionLevel(4, "Full automation", AutonomyTier.FULL_BOUNDED,
                    "MEDIUM and HIGH actions run; CRITICAL (email_send, deletes, code execution) always asks.",
                    "LOW, MEDIUM, HIGH"),
)
for _lvl in _LEVELS:
    LEVELS[_lvl.number] = _lvl

DEFAULT_LEVEL = 2
MAX_LEVEL = 4


class PermissionLevelError(ValueError):
    pass


def get_level(number: int) -> PermissionLevel:
    try:
        return LEVELS[int(number)]
    except (KeyError, TypeError, ValueError) as exc:
        raise PermissionLevelError(f"unknown permission level {number!r}; use 1-4") from exc


def level_for_tier(tier: AutonomyTier) -> PermissionLevel:
    for lvl in _LEVELS:
        if lvl.tier == tier:
            return lvl
    return LEVELS[DEFAULT_LEVEL]


def level_file_path(data_dir: Optional[Path] = None) -> Path:
    if data_dir is None:
        import os

        root = Path(os.environ.get("SAGE_HOME", Path.home() / ".sage"))
        data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "permission_level.json"


def load_level(data_dir: Optional[Path] = None) -> PermissionLevel:
    try:
        data = json.loads(level_file_path(data_dir).read_text(encoding="utf-8"))
        return get_level(int(data.get("level", DEFAULT_LEVEL)))
    except PermissionLevelError:
        return LEVELS[DEFAULT_LEVEL]
    except Exception:
        return LEVELS[DEFAULT_LEVEL]


def save_level(level: int, data_dir: Optional[Path] = None) -> PermissionLevel:
    lvl = get_level(level)
    path = level_file_path(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"level": lvl.number, "name": lvl.name, "tier": lvl.tier.name}), encoding="utf-8")
    tmp.replace(path)
    return lvl


def level_badge(number: int) -> str:
    lvl = get_level(number)
    return f"Level L{lvl.number} ({lvl.name}) - tier {lvl.tier.name}"


def apply_level_to_authority(authority: object, number: Optional[int] = None) -> PermissionLevel:
    """Point an existing TrustAuthority policy at the saved level's tier.

    src/trust stays untouched: this only calls the public setter the policy
    already exposes. Returns the level that was applied.
    """
    lvl = get_level(number) if number is not None else load_level()
    policy = getattr(authority, "_policy", None) or getattr(authority, "policy", None)
    setter = getattr(policy, "set_autonomy_tier", None)
    if setter is None:
        raise PermissionLevelError("trust policy does not expose set_autonomy_tier")
    setter(lvl.tier)
    return lvl


def require_typed_confirmation(level: int, answer: str) -> bool:
    """L4 requires the owner to type the level name; anything else aborts."""
    lvl = get_level(level)
    return str(answer).strip().upper() == lvl.name.upper().replace(" ", "_")


def format_levels_table() -> str:
    lines = ["L  name                 tier                  autonomous risks", "-" * 72]
    for lvl in _LEVELS:
        lines.append(f"L{lvl.number} {lvl.name:<20} {lvl.tier.name:<21} {lvl.autonomous_risks}")
    return "\n".join(lines)
