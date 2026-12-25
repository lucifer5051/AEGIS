"""SAGE Skills Subsystem -- Tool Discovery & Filtering.

Follows the ToolScope efficiency principle:
- Avoids loading the complete tool catalog into LLM prompts.
- Deterministic filtering first (capability, skill bindings, risk threshold).
- Deterministic heuristic relevance scoring.
- Limits results to top-k relevant tools.
"""

from __future__ import annotations

import difflib
import fnmatch
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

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


#: Filler words that describe no capability. They must not score: without this
#: any tool whose description says "the file ... and ... in ..." outranked the
#: tool that actually does the job.
_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "so", "also", "too",
    "in", "on", "at", "to", "for", "of", "with", "by", "from", "into", "onto",
    "is", "are", "was", "were", "be", "been", "being", "am", "do", "does",
    "did", "has", "have", "had", "will", "would", "shall", "should", "can",
    "could", "may", "might", "must", "it", "its", "this", "that", "these",
    "those", "i", "me", "my", "mine", "you", "your", "we", "our", "us", "they",
    "them", "their", "he", "she", "his", "her", "what", "which", "who", "whom",
    "when", "where", "why", "how", "please", "just", "some", "any", "all",
    "not", "no", "yes", "there", "here", "about", "as", "than", "up", "out",
})

#: Shortest token that gets typo tolerance (so "in"/"on" never fuzz-match).
_FUZZY_MIN_LEN = 4
_FUZZY_CUTOFF = 0.90


def _split_tokens(text: str) -> Set[str]:
    raw = {tok for tok in re.findall(r"[a-z0-9]+", text.lower()) if tok}
    return {tok for tok in raw if tok not in _STOPWORDS and (len(tok) > 1 or tok.isdigit())}


def _tokenize(text: str) -> set[str]:
    """Extract lowercased content tokens from text (stopwords and filler removed)."""
    return _split_tokens(text)


def _name_tokens(tool_name: str) -> Set[str]:
    """Tokens of a tool name: ``windows.open_local_file`` -> {windows, open, local, file}."""
    return _split_tokens(tool_name.replace(".", " ").replace("_", " ").replace("-", " "))


def _tokens_match(a: str, b: str) -> bool:
    if a == b:
        return True
    if a + "s" == b or b + "s" == a:
        return True
    if len(a) < _FUZZY_MIN_LEN or len(b) < _FUZZY_MIN_LEN:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= _FUZZY_CUTOFF


def _fuzzy_overlap(intent_tokens: Set[str], target_tokens: Set[str]) -> int:
    """Count target tokens that equal or near-equal (typo) an intent token."""
    matched: Set[str] = set()
    for target in target_tokens:
        if target in intent_tokens:
            matched.add(target)
        elif any(_tokens_match(target, tok) for tok in intent_tokens):
            matched.add(target)
    return len(matched)


def _raw_tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _fuzzy_phrase_in(phrase: str, text: str, text_tokens: Optional[Set[str]] = None) -> bool:
    """Phrase match as a contiguous run of words, tolerant of typos per word.

    Filler words in the phrase are kept, so "read this file" does not match
    "read file contents"; a single-word phrase matches any one text word
    ("broser" matches "browser").
    """
    if _phrase_in(phrase, text):
        return True
    phrase_raw = _raw_tokens(phrase)
    if not phrase_raw:
        return False
    text_raw = _raw_tokens(text)
    width = len(phrase_raw)
    for start in range(len(text_raw) - width + 1):
        if all(_tokens_match(p, text_raw[start + i]) for i, p in enumerate(phrase_raw)):
            return True
    return False


@lru_cache(maxsize=1)
def _browser_words() -> Tuple[str, ...]:
    """Browser words from the alias map (names + vague words). Fail-open to empty."""
    try:
        from src.desktop.browser_resolver import known_browser_names

        data_path = Path(__file__).resolve().parents[2] / "data" / "browser_aliases.json"
        data = json.loads(data_path.read_text(encoding="utf-8"))
        generic = [str(w) for w in (data.get("generic") or []) if str(w).strip()]
        return tuple(sorted({*known_browser_names(), *generic}))
    except Exception:
        return ()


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
        "open website",
        "open the website",
        "open web site",
        "open webpage",
        "open web page",
        "open url",
        "open link",
        "go to site",
        "go to the site",
        "website",
        "webpage",
        "web site",
    ),
    # windows.launch_app: opening an installed desktop application.
    "windows.launch_app": (
        "open app",
        "open the app",
        "open an app",
        "open application",
        "open the application",
        "open program",
        "launch app",
        "launch the app",
        "launch application",
        "start app",
        "start application",
        "kholo",
        "khol do",
        "open karo",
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
    browser: bool = False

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
        text_tokens = _split_tokens(text)
        apps = self._table.get("apps") or {}
        named: List[str] = []
        if isinstance(apps, Mapping):
            for app, aliases in apps.items():
                if isinstance(aliases, (list, tuple)) and any(
                    isinstance(a, str) and _fuzzy_phrase_in(a, text, text_tokens)
                    for a in aliases
                ):
                    named.append(str(app))

        include: List[str] = []
        exclude: set[str] = set()
        browser = self._is_browser_intent(text, text_tokens)
        routes = self._table.get("routes") or []
        if isinstance(routes, list):
            for rule in routes:
                if not isinstance(rule, Mapping):
                    continue
                phrases = rule.get("phrases") or []
                if not any(
                    isinstance(p, str) and _fuzzy_phrase_in(p, text, text_tokens)
                    for p in phrases
                ):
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

        if browser:
            browser_rule = self._table.get("browser") or {}
            if isinstance(browser_rule, Mapping):
                for name in browser_rule.get("include") or []:
                    if isinstance(name, str) and name not in include:
                        include.append(name)
                for name in browser_rule.get("exclude") or []:
                    if isinstance(name, str):
                        exclude.add(name)

        if named and not browser:
            app_rule = self._table.get("app_rule") or {}
            if isinstance(app_rule, Mapping):
                for name in app_rule.get("include") or []:
                    if isinstance(name, str) and name not in include:
                        include.append(name)
                for name in app_rule.get("exclude") or []:
                    if isinstance(name, str):
                        exclude.add(name)
        return IntentRoute(tuple(named), tuple(include), frozenset(exclude), browser)

    def _is_browser_intent(self, text: str, text_tokens: Set[str]) -> bool:
        """True when the request mentions any browser word, website or URL."""
        if re.search(r"https?://|www\.|\b[a-z0-9-]+\.(?:com|org|net|io|dev|ai|in|co)\b", text):
            return True
        # "File Explorer" / "Windows Explorer" is the file manager, not a browser.
        scrubbed = re.sub(r"\b(?:file|windows)\s+explorer\b", " ", text)
        scrubbed_tokens = _split_tokens(scrubbed)
        browser_rule = self._table.get("browser")
        words: List[str] = []
        if isinstance(browser_rule, Mapping):
            words = [w for w in (browser_rule.get("words") or []) if isinstance(w, str)]
        words.extend(_browser_words())
        ambiguous = {"explorer", "internet explorer", "microsoft explorer"}
        for word in words:
            if word in ambiguous and not _phrase_in(word, scrubbed):
                continue
            if _fuzzy_phrase_in(word, scrubbed if scrubbed != text else text, scrubbed_tokens):
                return True
        return False

    @staticmethod
    def _is_excluded(tool_name: str, patterns: frozenset[str]) -> bool:
        """Exact name or glob pattern ("windows.*") exclusion."""
        return any(
            tool_name == pattern or fnmatch.fnmatchcase(tool_name, pattern)
            for pattern in patterns
        )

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

        kept = [tool for tool in ranked if not self._is_excluded(tool.name, route.exclude)]
        by_name = {tool.name: tool for tool in candidates}
        forced: List[ToolDefinition] = []
        for name in route.include:
            tool = by_name.get(name)
            if (
                tool is not None
                and not self._is_excluded(tool.name, route.exclude)
                and tool not in forced
            ):
                forced.append(tool)
        if route.include and not forced:
            # The route names tools this catalog does not register (e.g. a
            # desktop broker without the save tool). Keep the shortlist inside
            # the routed domain rather than leaving it empty.
            domains = {
                name.split(".", 1)[0] for name in route.include if "." in name
            }
            for tool in candidates:
                if tool.name.split(".", 1)[0] not in domains:
                    continue
                if self._is_excluded(tool.name, route.exclude):
                    continue
                if tool not in forced:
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

        # Token overlap with the tool name (what the tool IS, not just prose)
        name_tokens = _name_tokens(tool.name)
        name_overlap = _fuzzy_overlap(intent_tokens, name_tokens)
        score += name_overlap * 12.0

        # Token overlap with description (typo tolerant: "broser" -> browser)
        if tool.description:
            desc_tokens = _tokenize(tool.description)
            desc_overlap = _fuzzy_overlap(intent_tokens, desc_tokens)
            score += desc_overlap * 8.0

        # Token overlap with parameter names
        for param in tool.parameters:
            if any(_tokens_match(param.name.lower(), tok) for tok in intent_tokens):
                score += 4.0

        return score
