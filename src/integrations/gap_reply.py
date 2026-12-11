"""Structured, honest capability-gap reply (Prompt 28 Phase 1.1).

When the planner finds no suitable tool, SAGE must answer with:
  (a) what the user asked,
  (b) "I can't do this yet because ...",
  (c) the options: use an existing tool another way / connect an integration /
      build a small skill with the Skill Forge (owner's yes required),
  (d) exact setup steps when an integration would solve it.
It never invents a tool result.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

from src.integrations.catalog import Integration, match_integrations_for_task

_OPTIONS_LINE = (
    "Options:\n"
    "  1. Use one of my existing tools in a different way (listed above).\n"
    "  2. Connect an integration (see the exact steps below, or run: sage connect <id>).\n"
    "  3. Build a small skill with the Skill Forge - this needs your explicit yes."
)


def build_gap_reply(
    task_text: str,
    tools_checked: Sequence[str],
    *,
    reason: str = "no_matching_tool",
    integrations: Optional[List[Integration]] = None,
    tool_summaries: Optional[str] = None,
    forge_available: bool = True,
) -> str:
    """Build the structured gap reply. Never echoes secret data; the task text
    is summarised, tool names are always real registered names."""
    lines: List[str] = []
    asked = " ".join(str(task_text or "").split())
    if len(asked) > 160:
        asked = asked[:157] + "..."
    lines.append(f"You asked: {asked or '(no goal text recorded)'}")
    why = {
        "no_matching_tool": "I can't do this yet because I do not have a matching tool for that request yet.",
        "missing_credential": "I can't do this yet because the integration it needs is not connected (missing credential).",
        "missing_connector": "I can't do this yet because the connector for this kind of task is not set up.",
    }.get(reason, f"I can't do this yet because: {reason}.")
    lines.append(why)

    if tool_summaries:
        lines.append(f"What I can do today: {tool_summaries}")
    elif tools_checked:
        lines.append(f"Registered tools checked ({len(tools_checked)}): {', '.join(sorted(tools_checked))}")
    else:
        lines.append("Registered tools checked: 0")

    matches = match_integrations_for_task(integrations or [], task_text or "")
    lines.append(_OPTIONS_LINE)

    if matches:
        lines.append("Setup that would help:")
        for item in matches:
            status_note = (
                "" if item.is_available() else " (PLANNED - not built yet, so this will not solve it today)"
            )
            lines.append(f"  Run: sage connect {item.id}   [{item.name}, status {item.status}{status_note}]")
            if item.is_available():
                for i, step in enumerate(item.setup_steps, 1):
                    lines.append(f"    {i}. {step}")
    else:
        lines.append("No integration in the catalog matches this request yet.")
    if forge_available:
        lines.append(
            "I can try to build a small skill for this with the Skill Forge. Build it? [y/N] "
            "(nothing is installed without your approval)"
        )
    return "\n".join(lines)
