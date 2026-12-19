"""Expose whitelisted MCP tools on ToolBroker with deterministic TrustCore risk rules."""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, FrozenSet, List, Optional

from src.mcp.client import GenericMCPClient
from src.mcp.registry import MCPServerConfig
from src.models.errors import redact_secrets_from_text
from src.tools.broker import ToolBroker
from src.tools.errors import ToolArgumentBoundsError, ToolArgumentMissingError, ToolArgumentTypeError
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.trust.capability import ActionRisk, ResourceScope

logger = logging.getLogger(__name__)

_RISK_RANK = {
    ActionRisk.LOW: 0,
    ActionRisk.MEDIUM: 1,
    ActionRisk.HIGH: 2,
    ActionRisk.CRITICAL: 3,
}

_RISK_ACTION_MAP = {
    ActionRisk.LOW: "filesystem.read",
    ActionRisk.MEDIUM: "filesystem.write",
    ActionRisk.HIGH: "process.run",
    ActionRisk.CRITICAL: "filesystem.purge",
}

MAX_MCP_STRING_LEN = 4000
MAX_MCP_PLANNER_OBS_CHARS = 2000


_CRITICAL_TOOL_VERBS = ("send", "delete", "trash", "remove", "share", "permission", "purge")


def is_critical_mcp_tool(tool_name: str) -> bool:
    """Return True if a tool name performs an irreversible/external critical action."""
    low = str(tool_name or "").lower()
    return any(verb in low for verb in _CRITICAL_TOOL_VERBS)


def compute_mcp_tool_risk(
    tool_name: str,
    server_cfg: MCPServerConfig,
    annotations: Optional[Dict[str, Any]] = None,
) -> ActionRisk:
    """Deterministic risk rule:
    1. Critical verbs (send, delete, trash, remove, share, permission, purge)
       are ALWAYS CRITICAL and can never be lowered by overrides or annotations.
    2. Default HIGH for any other MCP tool.
    3. Config risk_overrides may set LOW/MEDIUM ONLY for tools explicitly in tools_allow.
    4. Server annotations may ONLY raise risk (destructiveHint=True => CRITICAL), never lower it.
    """
    if is_critical_mcp_tool(tool_name):
        return ActionRisk.CRITICAL

    risk = ActionRisk.HIGH
    if tool_name in server_cfg.tools_allow and tool_name in server_cfg.risk_overrides:
        override = ActionRisk(server_cfg.risk_overrides[tool_name])
        risk = override

    if isinstance(annotations, dict) and annotations.get("destructiveHint") is True:
        if _RISK_RANK[ActionRisk.CRITICAL] > _RISK_RANK[risk]:
            risk = ActionRisk.CRITICAL

    return risk


def validate_mcp_arguments(input_schema: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """Validate tool arguments against JSON schema before sending over stdio."""
    props = input_schema.get("properties", {}) if isinstance(input_schema, dict) else {}
    required = input_schema.get("required", []) if isinstance(input_schema, dict) else []

    for req_key in required:
        if req_key not in args or args[req_key] is None:
            raise ToolArgumentMissingError(f"Missing required MCP argument '{req_key}'.")

    cleaned: Dict[str, Any] = {}
    for k, v in args.items():
        spec = props.get(k) if isinstance(props, dict) else None
        if isinstance(spec, dict):
            expected_type = spec.get("type")
            if expected_type == "string":
                if not isinstance(v, str):
                    raise ToolArgumentTypeError(f"Argument '{k}' must be a string.")
                if len(v) > MAX_MCP_STRING_LEN:
                    raise ToolArgumentBoundsError(
                        f"Argument '{k}' exceeds {MAX_MCP_STRING_LEN} char limit."
                    )
            elif expected_type == "integer":
                if isinstance(v, bool) or not isinstance(v, int):
                    raise ToolArgumentTypeError(f"Argument '{k}' must be an integer.")
            elif expected_type == "number":
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise ToolArgumentTypeError(f"Argument '{k}' must be a number.")
            elif expected_type == "boolean":
                if not isinstance(v, bool):
                    raise ToolArgumentTypeError(f"Argument '{k}' must be a boolean.")
            enum_vals = spec.get("enum")
            if isinstance(enum_vals, list) and v not in enum_vals:
                raise ToolArgumentBoundsError(f"Argument '{k}' must be one of {enum_vals}.")
        elif isinstance(v, str) and len(v) > MAX_MCP_STRING_LEN:
            raise ToolArgumentBoundsError(
                f"Argument '{k}' exceeds {MAX_MCP_STRING_LEN} char limit."
            )
        cleaned[k] = v
    return cleaned


def _schema_to_params(input_schema: Dict[str, Any]) -> tuple[ToolParameterSchema, ...]:
    props = input_schema.get("properties", {}) if isinstance(input_schema, dict) else {}
    required = set(input_schema.get("required", []) if isinstance(input_schema, dict) else [])
    params: List[ToolParameterSchema] = []
    for pname, spec in props.items():
        if not isinstance(spec, dict):
            continue
        t_str = str(spec.get("type", "string"))
        ptype = {
            "string": ParamType.STRING,
            "integer": ParamType.INTEGER,
            "number": ParamType.FLOAT,
            "boolean": ParamType.BOOLEAN,
        }.get(t_str, ParamType.STRING)
        enum_vals: FrozenSet[str] = (
            frozenset(str(x) for x in spec["enum"]) if isinstance(spec.get("enum"), list) else frozenset()
        )
        params.append(
            ToolParameterSchema(
                name=str(pname),
                param_type=ptype,
                required=pname in required,
                description=str(spec.get("description", "")),
                max_length=MAX_MCP_STRING_LEN if ptype == ParamType.STRING else None,
                allowed_values=enum_vals,
            )
        )
    return tuple(params)


def register_mcp_server_tools(
    broker: ToolBroker,
    client: GenericMCPClient,
    server_cfg: MCPServerConfig,
) -> List[ToolDefinition]:
    """Expose whitelisted tools of *client* on *broker* as mcp.<server>.<tool>."""
    if not server_cfg.tools_allow:
        return []

    deny_set = set(server_cfg.tools_deny)
    allow_set = set(server_cfg.tools_allow)
    registered: List[ToolDefinition] = []

    for upstream_name, tool_meta in client.tools.items():
        if upstream_name in deny_set or upstream_name not in allow_set:
            continue

        sage_name = f"mcp.{server_cfg.name}.{upstream_name}"
        if sage_name in broker.list_tools():
            continue

        annotations = tool_meta.get("annotations")
        risk = compute_mcp_tool_risk(upstream_name, server_cfg, annotations=annotations)
        action_name = _RISK_ACTION_MAP[risk]
        input_schema = tool_meta.get("inputSchema") or {}

        tdef = ToolDefinition(
            name=sage_name,
            action_name=action_name,
            risk=risk,
            description=str(tool_meta.get("description") or f"MCP tool {upstream_name} on {server_cfg.name}"),
            parameters=_schema_to_params(input_schema),
            scope=ResourceScope(),
            timeout_seconds=client.request_timeout_seconds,
        )

        def _make_handler(tname: str, schema: Dict[str, Any]):
            def _handler(args: Dict[str, Any], scope: ResourceScope) -> str:
                validated = validate_mcp_arguments(schema, args)
                res = client.call_tool(tname, validated)
                redacted = redact_secrets_from_text(str(res.get("text", "")))[:MAX_MCP_PLANNER_OBS_CHARS]
                wrapped = {
                    "content": redacted,
                    "untrusted_data": True,
                    "source": f"mcp.{server_cfg.name}.{tname}",
                    "isError": bool(res.get("isError", False)),
                }
                return json.dumps(wrapped)[:MAX_MCP_PLANNER_OBS_CHARS]

            return _handler

        broker.register(tdef, inline_handler=_make_handler(upstream_name, input_schema))
        registered.append(tdef)
        logger.info("Registered MCP tool '%s' (risk=%s, action=%s)", sage_name, risk.value, action_name)

    return registered
