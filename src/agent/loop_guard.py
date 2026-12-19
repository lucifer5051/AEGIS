"""Small-model reliability primitives (Phase 4).

Provides deterministic, offline-testable helpers:
  - ``select_tools_for_category``: cap tool schemas sent to small models to <= 8.
  - ``cap_tool_result``: persist full tool output on disk, return handle + summary.
  - ``should_compact`` / ``compact_turns``: structured state note at ~60% context.
  - ``LoopGuard``: stop repeated/reworded identical calls and enforce max steps.
  - ``verify_artifact``: check a produced file exists and passes basic integrity.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from src.storage.paths import get_default_cache_dir

MAX_TOOLS_PER_STEP = 8
DEFAULT_COMPACT_RATIO = 0.60
DEFAULT_RESULT_MAX_CHARS = 2000

_CATEGORY_PREFIXES: Dict[str, Tuple[str, ...]] = {
    "mail": ("mcp.google_workspace.", "mcp.mock_mail.", "email.", "mail.", "gmail"),
    "docs": ("document.", "make_pdf", "make_docx", "make_pptx", "make_xlsx", "make_markdown", "generate_file", "read_document"),
    "files": ("file_", "document.", "make_csv", "make_markdown", "mcp.filesystem."),
    "web": ("research_query", "web_", "mcp.fetch.", "browser."),
    "desktop": ("windows.", "desktop.", "open_app", "launch_app", "screen_capture"),
    "code": ("file_read", "file_write", "file_list", "run_command", "git_", "search_"),
}

_STOP_WORDS = frozenset({"the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "is", "it", "this", "that"})


def select_tools_for_category(
    category: str,
    available_tools: Sequence[str],
    *,
    max_tools: int = MAX_TOOLS_PER_STEP,
) -> List[str]:
    """Select at most ``max_tools`` (default 8) tool names matching ``category``."""
    cap = max(1, min(int(max_tools or MAX_TOOLS_PER_STEP), MAX_TOOLS_PER_STEP))
    cat = str(category or "").strip().lower()
    prefixes = _CATEGORY_PREFIXES.get(cat, ())
    seen: Set[str] = set()
    chosen: List[str] = []

    if prefixes:
        for name in available_tools:
            if name in seen:
                continue
            low = name.lower()
            if any(p in low for p in prefixes):
                seen.add(name)
                chosen.append(name)
                if len(chosen) >= cap:
                    return chosen

    # Backfill with remaining tools only if category matched fewer than cap
    for name in available_tools:
        if name not in seen and len(chosen) < cap:
            seen.add(name)
            chosen.append(name)
    return chosen


def cap_tool_result(
    tool_name: str,
    raw_output: str,
    *,
    cache_dir: Optional[Path] = None,
    max_chars: int = DEFAULT_RESULT_MAX_CHARS,
    untrusted_data: bool = True,
) -> Dict[str, Any]:
    """Keep full tool result on disk when oversized; return compact handle + summary."""
    text = str(raw_output or "")
    full_chars = len(text)
    if full_chars <= max_chars:
        return {
            "tool": tool_name,
            "handle": None,
            "summary": text,
            "truncated": False,
            "full_chars": full_chars,
            "untrusted_data": untrusted_data,
        }

    cdir = Path(cache_dir) if cache_dir is not None else (get_default_cache_dir() / "tool_results")
    cdir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(f"{tool_name}|{text}".encode("utf-8")).hexdigest()[:16]
    out_file = cdir / f"{digest}.txt"
    out_file.write_text(text, encoding="utf-8")

    return {
        "tool": tool_name,
        "handle": str(out_file),
        "summary": text[:max_chars],
        "truncated": True,
        "full_chars": full_chars,
        "untrusted_data": untrusted_data,
    }


def should_compact(used_tokens: int, num_ctx: int, *, ratio: float = DEFAULT_COMPACT_RATIO) -> bool:
    """Return True when estimated history usage crosses the compaction threshold."""
    if num_ctx <= 0:
        return False
    return (used_tokens / float(num_ctx)) >= ratio


def compact_turns(
    *,
    goal: str,
    done: Iterable[str] = (),
    pending: Iterable[str] = (),
    facts: Iterable[str] = (),
    files: Iterable[str] = (),
) -> Dict[str, Any]:
    """Build a structured state note dropping raw tool output."""
    return {
        "goal": str(goal or "").strip()[:500],
        "done": [str(x).strip()[:200] for x in done if str(x).strip()][:20],
        "pending": [str(x).strip()[:200] for x in pending if str(x).strip()][:20],
        "facts": [str(x).strip()[:300] for x in facts if str(x).strip()][:20],
        "files": [str(x).strip()[:300] for x in files if str(x).strip()][:20],
    }


def _canonical_fingerprint(tool_name: str, args: Dict[str, Any]) -> str:
    norm_tokens: List[str] = []
    for k in sorted(args.keys()):
        val = args[k]
        if isinstance(val, str):
            words = [w for w in re.findall(r"[a-z0-9]+", val.lower()) if w not in _STOP_WORDS]
            norm_tokens.append(f"{k}={' '.join(sorted(set(words)))}")
        else:
            norm_tokens.append(f"{k}={json.dumps(val, sort_keys=True, default=str)}")
    raw = f"{tool_name.lower()}|{'|'.join(norm_tokens)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class LoopGuard:
    """Stops repeated/reworded identical calls and enforces max steps per task."""

    max_steps: int = 12
    steps_taken: int = 0
    _seen: Dict[str, int] = field(default_factory=dict)

    def check_and_record(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        """Return ``(allowed, reason)``. Fails closed on loops or step ceiling."""
        if self.steps_taken >= self.max_steps:
            return False, f"Reached max steps limit ({self.max_steps})."
        fp = _canonical_fingerprint(tool_name, args or {})
        count = self._seen.get(fp, 0) + 1
        self._seen[fp] = count
        if count >= 2:
            return False, f"Loop detected: repeated or reworded call to '{tool_name}'."
        self.steps_taken += 1
        return True, "ok"

    @staticmethod
    def format_final_message(done: Sequence[str], failed: Sequence[str] = ()) -> str:
        """Always produce a concise closing summary of what succeeded and failed."""
        lines: List[str] = []
        if done:
            lines.append("Done: " + "; ".join(done))
        if failed:
            lines.append("Failed: " + "; ".join(failed))
        if not lines:
            lines.append("No steps completed.")
        return "\n".join(lines)


def verify_artifact(path: str | Path, *, min_bytes: int = 1) -> Tuple[bool, str]:
    """Verify a generated artifact exists, is non-empty, and matches basic header checks."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return False, f"Artifact missing: {p.name}"
    size = p.stat().st_size
    if size < min_bytes:
        return False, f"Artifact empty ({size} bytes): {p.name}"
    ext = p.suffix.lower()
    if ext == ".pdf":
        head = p.read_bytes()[:5]
        if head != b"%PDF-":
            return False, f"Invalid PDF header in {p.name}"
    elif ext in {".docx", ".xlsx", ".pptx"}:
        head = p.read_bytes()[:2]
        if head != b"PK":
            return False, f"Invalid Office ZIP header in {p.name}"
    return True, f"Verified {p.name} ({size} bytes)"
