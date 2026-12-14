"""SAGE Skills Subsystem -- Tool Discovery & Filtering.

Follows the ToolScope efficiency principle:
- Avoids loading the complete tool catalog into LLM prompts.
- Deterministic filtering first (capability, skill bindings, risk threshold).
- Deterministic heuristic relevance scoring.
- Limits results to top-k relevant tools.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from src.tools.models import ToolDefinition
from src.trust.capability import ActionRisk

#: Deterministic intent routing table (apps, save/open phrases, exclusions).
INTENT_ROUTES_PATH = Path(__file__).resolve().parents[2] / "config" / "intent_routes.json"

# Severity ranking for ActionRisk
_RISK_ORDER = {
    ActionRisk.LOW: 1,
    ActionRisk.MEDIUM: 2,
    ActionRisk.HIGH: 3,
    ActionRisk.CRITICAL: 4,
}


def _tokenize(text: str) -> set[str]:
    """Extract lowercased alphanumeric tokens from text."""
    return set(re.findall(r"[a-z0-9_]+", text.lower()))


#: Natural-language phrases a tool is known by. Owner-tunable, deterministic:
#: each matching phrase adds a fixed bonus so the intended tool outranks
#: generic neighbours (``file_write``, ``windows.type``) for the same wording.
TOOL_INTENT_HINTS: Mapping[str, Tuple[str, ...]] = {
    "windows.save_document_as": (
        "save it as",
        "save the file",
        "save as",
        "save that as",
        "save the document",
    ),
    "windows.open_local_file": (
        "open the file in the browser",
        "open in the browser",
        "open page",
        "open the page",
        "open the file",
    ),
    # generate_file: only for requests that ask to create a file or document,
    # so it never crowds file_list/file_read out of the planner shortlist.
    "generate_file": (
        "create a file",
        "create a document",
        "make a file",
        "make a document",
        "write a file",
        "save a file",
        "generate a file",
        "export as",
        "word file",
        "word document",
        "docx",
        "excel file",
        "excel spreadsheet",
        "xlsx",
        "powerpoint",
        "pptx",
        "pdf file",
        "csv file",
        "markdown file",
    ),
    # file_list: listing requests keep their slot in the shortlist.
    "file_list": (
        "list the files",
        "list files",
        "list file",
        "what files",
        "which files",
        "files here",
        "files in the",
        "files in this",
        "directory listing",
        "show the files",
    ),
}

_INTENT_HINT_BONUS = 40.0

# Tools whose hints are a gate, not a bonus: they only compete for a shortlist
# slot when the request actually asks for that kind of work. generate_file is
# gated so a request that never mentions creating a file cannot push file_list
# or file_read out of the planner shortlist.
_HINT_GATED_TOOLS: frozenset = frozenset({"generate_file"})


def _phrase_in(phrase: str, text: str) -> bool:
    """Whole-word phrase match (so 'edge' does not match 'knowledge')."""
    pattern = r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None


@dataclass(frozen=True)
class IntentRoute:
    """Deterministic routing decision for one intent string."""

    app_names: Tuple[str, ...] = ()
    include: Tuple[str, ...] = ()
    exclude: frozenset[str] = frozenset()

    @property
    def names_app(self) -> bool:
        return bool(self.app_names)


def load_intent_routes(path: Optional[Path] = None) -> Dict[str, object]:
    """Load the routing table; a missing or broken file means no routing."""
    target = Path(path) if path is not None else INTENT_ROUTES_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class IntentRouter:
    """Applies the routing table to a shortlist (no model calls)."""

    def __init__(self, table: Optional[Mapping[str, object]] = None) -> None:
        self._table: Mapping[str, object] = table if table is not None else load_intent_routes()

    def route(self, intent: Optional[str]) -> IntentRoute:
        if not intent or not self._table:
            return IntentRoute()
        text = intent.lower()
        apps = self._table.get("apps") or {}
        named: List[str] = []
        if isinstance(apps, Mapping):
            for app, aliases in apps.items():
                if isinstance(aliases, (list, tuple)) and any(
                    isinstance(a, str) and _phrase_in(a, text) for a in aliases
                ):
                    named.append(str(app))

        include: List[str] = []
        exclude: set[str] = set()
        routes = self._table.get("routes") or []
        if isinstance(routes, list):
            for rule in routes:
                if not isinstance(rule, Mapping):
                    continue
                phrases = rule.get("phrases") or []
                if not any(isinstance(p, str) and _phrase_in(p, text) for p in phrases):
                    continue
                # "prefer" and "include" are the same field (Prompt 27/28 naming).
                preferred = rule.get("prefer")
                if preferred is None:
                    preferred = rule.get("include")
                for name in preferred or []:
                    if isinstance(name, str) and name not in include:
                        include.append(name)
                for name in rule.get("exclude") or []:
                    if isinstance(name, str):
                        exclude.add(name)

        if named:
            app_rule = self._table.get("app_rule") or {}
            if isinstance(app_rule, Mapping):
                for name in app_rule.get("exclude") or []:
                    if isinstance(name, str):
                        exclude.add(name)
        return IntentRoute(tuple(named), tuple(include), frozenset(exclude))

    def apply(
        self,
        ranked: Sequence[ToolDefinition],
        candidates: Sequence[ToolDefinition],
        intent: Optional[str],
        top_k: Optional[int],
    ) -> List[ToolDefinition]:
        route = self.route(intent)
        if not route.names_app and not route.include and not route.exclude:
            return list(ranked)

        kept = [tool for tool in ranked if tool.name not in route.exclude]
        by_name = {tool.name: tool for tool in candidates}
        forced: List[ToolDefinition] = []
        for name in route.include:
            tool = by_name.get(name)
            if tool is not None and tool.name not in route.exclude and tool not in forced:
                forced.append(tool)
        forced_names = {tool.name for tool in forced}
        kept = [tool for tool in kept if tool.name not in forced_names]
        if route.names_app:
            desktop = [t for t in kept if t.name.startswith("windows.")]
            rest = [t for t in kept if not t.name.startswith("windows.")]
            kept = desktop + rest
        ordered = forced + kept
        if top_k is not None and top_k > 0:
            ordered = ordered[:top_k]
        return ordered



class ToolDiscoveryService:
    """Deterministic tool discovery and context reduction service."""

    def __init__(
        self,
        custom_ranker: Optional[Callable[[ToolDefinition, str], float]] = None,
    ) -> None:
        self._custom_ranker = custom_ranker
        self._router = IntentRouter()
        self.last_route = IntentRoute()

    def filter_tools(
        self,
        catalog: Mapping[str, ToolDefinition],
        intent: Optional[str] = None,
        capability: Optional[str] = None,
        allowed_bindings: Optional[Sequence[str]] = None,
        max_risk: Optional[ActionRisk] = None,
        top_k: Optional[int] = None,
        min_score: float = 0.1,
    ) -> List[ToolDefinition]:
        """Filter and rank tools deterministically.

        Steps:
        1. Bound by allowed_bindings if specified.
        2. Filter by capability (action_name) if specified.
        3. Filter by max_risk if specified (fail-closed).
        4. Score tools against intent query deterministically.
        5. Return top_k tools sorted by score DESC, tool_name ASC.

        Args:
            catalog: Complete dictionary of available ToolDefinition instances.
            intent: Optional natural language intent string.
            capability: Optional action_name filter.
            allowed_bindings: Optional explicit tool names allowed by a skill manifest.
            max_risk: Maximum permitted ActionRisk.
            top_k: Maximum number of tools to return.

        Returns:
            Filtered and ordered list of ToolDefinition instances.
        """
        candidates: List[ToolDefinition] = []
        allowed_set = set(allowed_bindings) if allowed_bindings is not None else None

        for name, tool in catalog.items():
            # 1. Allowed bindings constraint
            if allowed_set is not None and name not in allowed_set:
                continue

            # 2. Capability constraint
            if capability is not None and tool.action_name != capability:
                continue

            # 3. Risk filter
            if max_risk is not None:
                tool_sev = _RISK_ORDER.get(tool.risk, 99)
                max_sev = _RISK_ORDER.get(max_risk, 0)
                if tool_sev > max_sev:
                    continue

            candidates.append(tool)

        # 4. Scoring and ranking
        scored: List[Tuple[float, ToolDefinition]] = []
        intent_tokens = _tokenize(intent) if intent else set()

        for tool in candidates:
            if self._custom_ranker is not None and intent:
                score = self._custom_ranker(tool, intent)
            else:
                score = self._calculate_deterministic_score(tool, intent, intent_tokens)
            if score > 0.0:
                if tool.name.startswith("mcp."):
                    score += 0.25
                elif not tool.name.startswith("windows."):
                    score += 0.10
            if score >= min_score:
                scored.append((score, tool))

        # Sort: score DESC, tool.name ASC (deterministic tie-breaking)
        scored.sort(key=lambda item: (-item[0], item[1].name))

        results = [tool for _, tool in scored]
        results = self._router.apply(results, candidates, intent, top_k)
        self.last_route = self._router.route(intent)
        if top_k is not None and top_k > 0:
            results = results[:top_k]

        return results

    def _calculate_deterministic_score(
        self,
        tool: ToolDefinition,
        intent: Optional[str],
        intent_tokens: set[str],
    ) -> float:
        """Compute deterministic relevance score without LLM calls."""
        if not intent:
            return 1.0

        score = 0.0
        tool_name_lower = tool.name.lower()
        intent_lower = intent.lower()

        # Exact name match
        if tool_name_lower == intent_lower:
            score += 100.0
        elif tool_name_lower in intent_lower:
            score += 50.0

        # Declared natural-language phrases ("save it as", "open page.html", ...)
        hint_matched = False
        for phrase in TOOL_INTENT_HINTS.get(tool_name_lower, ()):
            if phrase in intent_lower:
                score += _INTENT_HINT_BONUS
                hint_matched = True
        if tool_name_lower in _HINT_GATED_TOOLS and not hint_matched:
            return 0.0

        # Action name match
        if tool.action_name and tool.action_name.lower() in intent_lower:
            score += 30.0

        # Token overlap with description
        if tool.description:
            desc_tokens = _tokenize(tool.description)
            overlap = len(intent_tokens.intersection(desc_tokens))
            score += overlap * 10.0

        # Token overlap with parameter names
        for param in tool.parameters:
            if param.name.lower() in intent_tokens:
                score += 5.0

        return score
