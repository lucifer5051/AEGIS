"""Workspace search tools (Prompt 28 Phase 4.2).

Two read-only tools over the local index:

* ``search_workspace`` - top-5 chunks by query, hard-capped to 3000 characters.
* ``repo_map``         - files with their languages and symbols, capped to 3000.

Both are filesystem.read / LOW: they never write, never leave the machine, and
never return a whole file.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.agent.workspace_index import (
    MAX_RESULTS,
    WorkspaceIndex,
    default_index_path,
)
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.tools.sanitizer import sanitize_output
from src.trust.capability import ActionRisk, ResourceScope

TOOL_SEARCH_WORKSPACE = "search_workspace"
TOOL_REPO_MAP = "repo_map"

SEARCH_WORKSPACE_TOOL = ToolDefinition(
    name=TOOL_SEARCH_WORKSPACE,
    description=(
        "Search the locally indexed workspace (code and notes) and return the top "
        "matching chunks with file path and line numbers. Use before reading files."
    ),
    action_name="filesystem.read",
    risk=ActionRisk.LOW,
    scope=ResourceScope(),
    parameters=(
        ToolParameterSchema(
            name="query",
            param_type=ParamType.STRING,
            description="Words to look for, e.g. 'email preflight' or 'Supervisor'.",
            required=True,
        ),
        ToolParameterSchema(
            name="k",
            param_type=ParamType.INTEGER,
            description=f"Number of results (max {MAX_RESULTS}).",
            required=False,
        ),
    ),
)

REPO_MAP_TOOL = ToolDefinition(
    name=TOOL_REPO_MAP,
    description=(
        "List indexed files with their language and top-level symbols (capped). "
        "Use to orient in the workspace before searching."
    ),
    action_name="filesystem.read",
    risk=ActionRisk.LOW,
    scope=ResourceScope(),
    parameters=(),
)


class _SearchWorkspaceHandler:
    def __init__(self, index: WorkspaceIndex) -> None:
        self.index = index

    def __call__(self, args: Dict[str, Any], scope: Any = None) -> str:
        query = str(args.get("query", "")).strip()
        k = args.get("k", MAX_RESULTS)
        try:
            k = int(k)
        except (TypeError, ValueError):
            k = MAX_RESULTS
        results = self.index.search(query, k=k)
        payload = {
            "query": query,
            "count": len(results),
            "results": [
                {
                    "path": r["path"],
                    "lines": f"{r['start_line']}-{r['end_line']}",
                    "lang": r["lang"],
                    "symbols": r["symbols"],
                    "snippet": sanitize_output(r["snippet"]),
                }
                for r in results
            ],
        }
        if not results:
            payload["hint"] = "no matches; try different words, or index the folder with: sage index <folder>"
        return json.dumps(payload)


class _RepoMapHandler:
    def __init__(self, index: WorkspaceIndex) -> None:
        self.index = index

    def __call__(self, args: Dict[str, Any], scope: Any = None) -> str:
        return sanitize_output(self.index.repo_map())


def register_index_tools(
    broker: Any,
    *,
    workspace_roots: Optional[Sequence[Path]] = None,
    index: Optional[WorkspaceIndex] = None,
) -> List[str]:
    """Register search_workspace + repo_map with *broker*."""
    from src.tools.assistant import workspace_roots_default

    roots = [Path(r).expanduser().resolve() for r in (workspace_roots or workspace_roots_default())]
    prefixes = frozenset(str(r) for r in roots)
    idx = index or WorkspaceIndex()

    broker.register(
        replace(SEARCH_WORKSPACE_TOOL, scope=ResourceScope(filesystem_prefixes=prefixes)),
        inline_handler=_SearchWorkspaceHandler(idx),
    )
    broker.register(
        replace(REPO_MAP_TOOL, scope=ResourceScope(filesystem_prefixes=prefixes)),
        inline_handler=_RepoMapHandler(idx),
    )
    return [TOOL_SEARCH_WORKSPACE, TOOL_REPO_MAP]


def describe_index_preview(tool_name: str, args: Dict[str, Any]) -> str:
    if tool_name == TOOL_SEARCH_WORKSPACE:
        return f"search_workspace query={str(args.get('query', ''))[:160]!r} k={args.get('k', MAX_RESULTS)}"
    return "repo_map (files and symbols only)"


def index_path() -> Path:
    return default_index_path()
