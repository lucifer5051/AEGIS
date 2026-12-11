"""propose_change tool (Prompt 28 Phase 5.2).

The agent can write a proposal; it can never approve one. The tool only creates
``proposals/<id>.md`` + ``.json`` and returns the id, so a chat answer can say
"here is what I would change, approve it yourself".
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from src.agent.proposals import ProposalError, ProposalStore
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.tools.sanitizer import sanitize_output
from src.trust.capability import ActionRisk, ResourceScope

TOOL_PROPOSE_CHANGE = "propose_change"

PROPOSE_CHANGE_TOOL = ToolDefinition(
    name=TOOL_PROPOSE_CHANGE,
    description=(
        "Record a proposed change to SAGE's own configuration or skills for the owner "
        "to approve. Writes a proposal file only; it never applies anything."
    ),
    action_name="filesystem.write",
    risk=ActionRisk.LOW,
    scope=ResourceScope(),
    parameters=(
        ToolParameterSchema(
            name="title",
            param_type=ParamType.STRING,
            description="Short title of the change.",
            required=True,
        ),
        ToolParameterSchema(
            name="reason",
            param_type=ParamType.STRING,
            description="Why this change helps, in a sentence or two.",
            required=True,
        ),
        ToolParameterSchema(
            name="kind",
            param_type=ParamType.STRING,
            description="One of: config, skill, docs.",
            required=False,
        ),
        ToolParameterSchema(
            name="target",
            param_type=ParamType.STRING,
            description="File or config key the change touches.",
            required=False,
        ),
        ToolParameterSchema(
            name="before",
            param_type=ParamType.STRING,
            description="Current value or text.",
            required=False,
        ),
        ToolParameterSchema(
            name="after",
            param_type=ParamType.STRING,
            description="Proposed value or text.",
            required=False,
        ),
        ToolParameterSchema(
            name="patch_json",
            param_type=ParamType.STRING,
            description='Config patch as JSON object, e.g. {"autonomy_profile": {"tier": "TIER_2_SUPERVISED"}}.',
            required=False,
        ),
    ),
)


class _ProposeChangeHandler:
    def __init__(self, store: ProposalStore | None = None) -> None:
        self.store = store or ProposalStore()

    def __call__(self, args: Dict[str, Any], scope: Any = None) -> str:
        patch: Dict[str, Any] = {}
        raw_patch = args.get("patch_json")
        if raw_patch:
            try:
                parsed = json.loads(raw_patch) if isinstance(raw_patch, str) else raw_patch
            except json.JSONDecodeError as exc:
                return json.dumps({"ok": False, "error": f"patch_json is not valid JSON: {exc}"})
            if isinstance(parsed, dict):
                patch = parsed
        try:
            prop = self.store.create(
                kind=str(args.get("kind") or ("config" if patch else "docs")),
                title=str(args.get("title", "")),
                reason=str(args.get("reason", "")),
                target=str(args.get("target", "")),
                before=str(args.get("before", "")),
                after=str(args.get("after", "")),
                patch=patch,
                source="agent",
            )
        except ProposalError as exc:
            return json.dumps({"ok": False, "error": str(exc)})
        return json.dumps(
            {
                "ok": True,
                "id": prop.id,
                "kind": prop.kind,
                "status": prop.status,
                "review": f"sage proposals show {prop.id}",
                "approve": f"sage proposals approve {prop.id}",
                "note": "nothing is applied until the owner approves",
            }
        )


def register_propose_change(broker: Any, *, store: ProposalStore | None = None) -> List[str]:
    from dataclasses import replace

    broker.register(
        replace(PROPOSE_CHANGE_TOOL, scope=ResourceScope()),
        inline_handler=_ProposeChangeHandler(store),
    )
    return [TOOL_PROPOSE_CHANGE]


def describe_propose_preview(tool_name: str, args: Dict[str, Any]) -> str:
    return sanitize_output(
        f"propose_change kind={args.get('kind', 'config')} title={str(args.get('title', ''))[:120]!r} "
        "(writes a proposal file only)"
    )
