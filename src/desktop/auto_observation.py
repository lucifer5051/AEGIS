"""SAGE Windows Desktop Automation -- Automatic post-action observation.

After a *successful* desktop interaction (click, type, shortcut, scroll, move,
invoke, launch, or one of the deterministic file tools) the planner's next
prompt must carry what the screen actually looks like now.  This service runs at
most one follow-up ``windows.snapshot`` per step, through the existing
ToolBroker, and renders its compact observation.

Never snapshots after a denied or failed call.  Never throws: a failed
observation degrades to "no observation" so the goal loop is unaffected.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, FrozenSet, Optional

from src.tools.models import ToolResultStatus

logger = logging.getLogger(__name__)

SNAPSHOT_TOOL = "windows.snapshot"

#: Desktop tools that change on-screen state and therefore need an observation.
INTERACTION_TOOLS: FrozenSet[str] = frozenset(
    {
        "windows.click",
        "windows.type",
        "windows.shortcut",
        "windows.scroll",
        "windows.move",
        "windows.invoke",
        "windows.launch_app",
        "windows.save_document_as",
        "windows.open_local_file",
        "windows.new_document",
    }
)

DEFAULT_MAX_OBSERVATION_CHARS = 600


def is_interaction_tool(tool_name: Optional[str]) -> bool:
    """Return True when *tool_name* is a desktop interaction tool."""
    return (tool_name or "").strip().lower() in INTERACTION_TOOLS


def _is_success(status: Any) -> bool:
    """Accept a ToolResultStatus enum or its string value."""
    value = getattr(status, "value", status)
    return str(value).strip().lower() == ToolResultStatus.SUCCESS.value


class AutoObservationService:
    """One-shot post-action snapshot driver bound to a ToolBroker."""

    def __init__(
        self,
        broker: Any,
        *,
        snapshot_tool: str = SNAPSHOT_TOOL,
        max_per_step: int = 1,
        max_chars: int = DEFAULT_MAX_OBSERVATION_CHARS,
    ) -> None:
        self._broker = broker
        self._snapshot_tool = snapshot_tool
        self._max_per_step = max(0, int(max_per_step))
        self._max_chars = max(80, int(max_chars))
        self._step_counts: Dict[str, int] = {}

    # -- availability ----------------------------------------------------

    def snapshot_available(self) -> bool:
        """True when the desktop snapshot tool is registered with the broker."""
        getter = getattr(self._broker, "get_definition", None)
        if not callable(getter):
            return False
        try:
            getter(self._snapshot_tool)
            return True
        except Exception:
            return False

    # -- observation -----------------------------------------------------

    def observe(
        self,
        *,
        tool_name: str,
        status: Any,
        actor: str,
        project_id: Optional[str] = None,
        step_key: Optional[str] = None,
    ) -> Optional[str]:
        """Run one snapshot for a successful interaction and return its line.

        Returns None when no observation is warranted (non-interaction tool,
        denied/failed call, snapshot unavailable, per-step budget exhausted, or
        the snapshot itself failed).
        """
        if not is_interaction_tool(tool_name):
            return None
        if not _is_success(status):
            return None

        key = step_key or tool_name
        used = self._step_counts.get(key, 0)
        if used >= self._max_per_step:
            return None

        output = self._run_snapshot(actor=actor, project_id=project_id)
        if output is None:
            return None
        self._step_counts[key] = used + 1
        return f"Automatic observation after {tool_name}: {output}"

    def snapshot_final_check(
        self,
        *,
        actor: str,
        project_id: Optional[str] = None,
        step_key: str = "final",
    ) -> Optional[str]:
        """One extra snapshot before a 'final' answer, so it rests on evidence.

        Runs at most once per step key and never throws.
        """
        key = f"final-check:{step_key}"
        if self._step_counts.get(key, 0) >= 1:
            return None
        output = self._run_snapshot(actor=actor, project_id=project_id)
        if output is None:
            return None
        self._step_counts[key] = 1
        return f"Final check observation: {output}"

    def _run_snapshot(self, *, actor: str, project_id: Optional[str]) -> Optional[str]:
        """Invoke one snapshot through the broker; return compact text or None."""
        if not self.snapshot_available():
            return None

        try:
            result = self._broker.invoke(
                tool_name=self._snapshot_tool,
                args={},
                actor=actor,
                project_id=project_id,
            )
        except Exception as exc:  # pragma: no cover - broker never raises
            logger.debug("auto-observation: snapshot invocation failed: %s", type(exc).__name__)
            return None

        if not _is_success(getattr(result, "status", None)):
            logger.debug("auto-observation: snapshot was not successful; skipping")
            return None

        output = str(getattr(result, "output", "") or "").strip()
        if not output:
            return None

        if len(output) > self._max_chars:
            output = output[: self._max_chars].rstrip() + "…"
        return output

    def observe_step(
        self,
        *,
        step_id: str,
        tool_name: str,
        status: Any,
        actor: str,
        project_id: Optional[str] = None,
    ) -> Optional[str]:
        """Observe a plan step, enforcing one snapshot per step id."""
        return self.observe(
            tool_name=tool_name,
            status=status,
            actor=actor,
            project_id=project_id,
            step_key=f"{step_id}:{tool_name}",
        )


__all__ = [
    "AutoObservationService",
    "DEFAULT_MAX_OBSERVATION_CHARS",
    "INTERACTION_TOOLS",
    "SNAPSHOT_TOOL",
    "is_interaction_tool",
]
