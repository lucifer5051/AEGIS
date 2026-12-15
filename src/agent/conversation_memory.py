"""Per-chat context assembly: history budget, rolling summary, relevant facts.

The chat used to send only the newest message, so every turn was a cold start:
no history, no summary, no stored facts. This module builds a stable prompt
from what the chat already knows, inside a fixed token budget:

    [ MEMORY ]        durable facts most relevant to this message (top-k)
    [ SUMMARY ]       rolling summary of everything older than the window
    [ CONVERSATION ]  recent turns, oldest first, newest kept
    [ USER ]          the new message

Layout is fixed so the model's prompt cache stays warm. Nothing here invents
content: every block is either stored text or the user's own words.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Share of the prompt budget each block may use.
HISTORY_SHARE = 0.45
SUMMARY_SHARE = 0.25
FACTS_SHARE = 0.10

#: A chat is summarised once history passes this share of the prompt budget.
SUMMARY_TRIGGER = 0.60

#: Tool output past this many characters is cut before it enters the prompt.
TOOL_OUTPUT_MAX_CHARS = 1200

_CUE = re.compile(
    r"\b(remember|my name is|i prefer|i like|i use|i work|call me|note that|"
    r"always|never|deadline|project)\b",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    """Cheap, deliberately conservative token estimate (≈3 chars per token)."""
    return max(1, len(text or "") // 3)


def truncate_tool_output(text: str, max_chars: int = TOOL_OUTPUT_MAX_CHARS) -> str:
    """Cut long tool output to a readable head and tail with a marked gap."""
    text = text or ""
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.6)
    tail = max_chars - head
    return f"{text[:head]}\n…[{len(text) - max_chars} chars omitted]…\n{text[-tail:]}"


def format_turns(messages: Sequence[Dict[str, str]]) -> str:
    lines: List[str] = []
    for item in messages:
        role = str(item.get("role") or "user").strip().capitalize()
        content = truncate_tool_output(str(item.get("content") or "").strip())
        if content:
            lines.append(f"{role}: {content}")
    return "\n".join(lines)


def history_within_budget(
    messages: Sequence[Dict[str, str]], budget_tokens: int
) -> List[Dict[str, str]]:
    """Newest messages that fit the budget, returned oldest-first."""
    kept: List[Dict[str, str]] = []
    used = 0
    for item in reversed(list(messages)):
        cost = estimate_tokens(str(item.get("content") or ""))
        if kept and used + cost > budget_tokens:
            break
        kept.append(item)
        used += cost
    kept.reverse()
    return kept


def summarise_older(messages: Sequence[Dict[str, str]], keep: int = 6) -> str:
    """Deterministic extractive summary of everything before the kept window.

    No model call: the first sentence of each older turn, attributed, so a long
    chat keeps its gist without another round trip.
    """
    older = list(messages)[:-keep] if len(messages) > keep else []
    lines: List[str] = []
    for item in older:
        role = str(item.get("role") or "user").strip().lower()
        content = str(item.get("content") or "").strip().replace("\n", " ")
        if not content:
            continue
        first = re.split(r"(?<=[.!?])\s", content, maxsplit=1)[0]
        lines.append(f"- {role}: {first[:180]}")
    return "\n".join(lines)


def facts_from_user_text(text: str) -> List[str]:
    """Facts worth memorising from one user message (cue-based, conservative)."""
    text = (text or "").strip()
    if not text or not _CUE.search(text):
        return []
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].strip()
    if len(sentence) < 8 or len(sentence) > 300:
        return []
    return [sentence]


def build_prompt(
    *,
    text: str,
    history: Sequence[Dict[str, str]],
    summary: str = "",
    facts: Sequence[str] = (),
    prompt_budget_tokens: int,
) -> str:
    """Assemble the stable prompt described in the module docstring."""
    facts = [f for f in facts if f][:5]
    summary = (summary or "").strip()

    facts_budget = int(prompt_budget_tokens * FACTS_SHARE)
    summary_budget = int(prompt_budget_tokens * SUMMARY_SHARE)
    history_budget = int(prompt_budget_tokens * HISTORY_SHARE)

    blocks: List[str] = []
    if facts:
        fact_lines: List[str] = []
        used = 0
        for fact in facts:
            cost = estimate_tokens(fact)
            if used + cost > facts_budget:
                break
            fact_lines.append(f"- {fact}")
            used += cost
        if fact_lines:
            blocks.append("[MEMORY]\n" + "\n".join(fact_lines))
    if summary and estimate_tokens(summary) <= summary_budget:
        blocks.append("[SUMMARY]\n" + summary)
    kept = history_within_budget(history, history_budget)
    if kept:
        blocks.append("[CONVERSATION]\n" + format_turns(kept))
    blocks.append("[USER]\n" + (text or ""))
    return "\n\n".join(blocks)


def history_is_long(messages: Sequence[Dict[str, str]], prompt_budget_tokens: int) -> bool:
    """True once the chat history fills SUMMARY_TRIGGER of the prompt budget."""
    used = sum(estimate_tokens(str(m.get("content") or "")) for m in messages)
    return used > prompt_budget_tokens * SUMMARY_TRIGGER


def update_memory(
    registry: Any, session_id: str, messages: Sequence[Dict[str, str]], prompt_budget_tokens: int
) -> Tuple[str, List[str]]:
    """Persist a rolling summary and any new facts once the chat grows long.

    Returns (summary, facts_for_this_turn). Never raises: memory is a benefit,
    not a gate on answering.
    """
    summary = ""
    facts: List[str] = []
    try:
        summary, _covered = registry.get_summary(session_id)
        if history_is_long(messages, prompt_budget_tokens):
            fresh = summarise_older(messages)
            if fresh and fresh != summary:
                if summary:
                    fresh = f"{summary}\n{fresh}"
                max_chars = int(prompt_budget_tokens * SUMMARY_SHARE * 3)
                registry.save_summary(session_id, fresh[-max_chars:], _last_stamp(messages))
                summary = fresh[-max_chars:]
    except Exception:
        logger.debug("Could not update the rolling summary", exc_info=True)
    return summary, facts


def _last_stamp(messages: Sequence[Dict[str, str]]) -> str:
    for item in reversed(list(messages)):
        stamp = item.get("timestamp")
        if stamp:
            return str(stamp)
    return ""


def remember_user_facts(registry: Any, session_id: str, text: str) -> None:
    """Store the durable facts a user message states, if any."""
    try:
        for fact in facts_from_user_text(text):
            registry.add_fact(session_id, fact)
    except Exception:
        logger.debug("Could not store a conversation fact", exc_info=True)
