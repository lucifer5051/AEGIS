"""Long-form plain-text writing: sectioned generation saved to a workspace file.

The planner only receives a short task description; the passage itself is
written by plain chat calls, one bounded section at a time, until the requested
line count is reached or the round budget runs out.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, List, Optional

SECTION_LINES = 20
_MIN_LINES = 10
_MAX_ROUNDS = 60

_VERB_RE = re.compile(r"\b(?:write|type|compose|draft|generate|create|prepare|produce)\b", re.I)
_LINES_RE = re.compile(r"\b(\d{1,4})[\s-]*lines?\b", re.I)
_TOPIC_RE = re.compile(r"\b(?:on|about|regarding|covering|explaining)\s+(.+)$", re.I)
_TAIL_RE = re.compile(
    r"\b(?:in\s+(?:notepad(?:\+\+)?|wordpad)|and\s+(?:then\s+)?(?:open|save|show|put|display))\b.*$",
    re.I,
)
_SYSTEM = (
    "You write clear, plain prose. Return only the requested lines of text: "
    "one sentence or short paragraph per line, no headings, no numbering, "
    "no markdown fences, no commentary."
)


@dataclass(frozen=True)
class LongWritingRequest:
    topic: str
    lines: int
    open_with: str = ""
    original: str = ""


@dataclass
class WritingResult:
    text: str
    line_count: int
    rounds: int
    stopped: bool = False


def parse_long_writing_request(message: str) -> Optional[LongWritingRequest]:
    text = " ".join((message or "").split())
    if not text or not _VERB_RE.search(text):
        return None
    match = _LINES_RE.search(text)
    if match is None:
        return None
    try:
        lines = int(match.group(1))
    except ValueError:
        return None
    if lines < _MIN_LINES:
        return None
    rest = text[match.end():]
    # Keep the topic and the "open in notepad" hint separately so neither leaks
    # into the generated text.
    rest = re.sub(
        r"^\s*(?:[-–—:]\s*)?(?:(?:a|an|the)\s+)?(?:lines?\s+)?"
        r"(?:(?:passage|text|essay|article|note|notes|piece|document|story|paragraphs?)\b\s*)?",
        "",
        rest,
        flags=re.I,
    )
    open_with = "notepad" if re.search(r"\bnotepad\b", text, re.I) else ""
    topic_match = _TOPIC_RE.search(rest)
    if topic_match is not None:
        topic = topic_match.group(1)
    else:
        topic = re.sub(r"^(?:about|on|regarding)\b\s*", "", rest, flags=re.I)
    topic = _TAIL_RE.sub("", topic)
    topic = re.sub(r"^(?:and\s+)?(?:write|type|compose|draft|generate|create)\b\s*", "", topic, flags=re.I)
    topic = topic.strip(" .,:;-–—\"'")
    if not topic:
        return None
    return LongWritingRequest(topic=topic, lines=lines, open_with=open_with, original=text)


def write_passage(
    gateway: Any,
    request: LongWritingRequest,
    model_alias: Optional[str] = None,
    model_id: Optional[str] = None,
    on_section: Optional[Callable[[int, int], Optional[bool]]] = None,
) -> WritingResult:
    from src.models.domain import ModelRequest, TaskCategory

    written: List[str] = []
    total_rounds = max(4, math.ceil(request.lines / SECTION_LINES) + 2)
    total_rounds = min(total_rounds, _MAX_ROUNDS)
    total_sections = max(1, math.ceil(request.lines / SECTION_LINES))
    rounds = 0
    stopped = False
    while len(written) < request.lines and rounds < total_rounds:
        section = rounds + 1
        if on_section is not None and on_section(section, total_sections) is False:
            stopped = True
            break
        rounds += 1
        want = min(SECTION_LINES, request.lines - len(written))
        prompt = (
            f"Write {want} more lines continuing a plain-text passage on the topic "
            f"\"{request.topic}\"."
        )
        if written:
            prompt += (
                " Continue directly from the last line and do not repeat anything "
                "already written. Last lines written so far:\n" + "\n".join(written[-3:])
            )
        else:
            prompt += " Start from the beginning."
        request_obj = ModelRequest(
            prompt=prompt,
            system_prompt=_SYSTEM,
            task_category=TaskCategory.GENERAL_CHAT,
            max_tokens=max(1024, want * 70),
            temperature=0.4,
            actor="web-user",
            model_alias=model_alias,
            model_id=model_id,
        )
        response = gateway.generate(request_obj)
        chunk = getattr(response, "content", "") or ""
        fresh = [
            line.strip()
            for line in chunk.replace("\r\n", "\n").split("\n")
            if line.strip() and not line.strip().startswith("```")
        ]
        if not fresh:
            break
        written.extend(fresh)
    text = "\n".join(written)
    return WritingResult(text=text, line_count=len(written), rounds=rounds, stopped=stopped)


def workspace_directory() -> Path:
    """First desktop workspace root, the only place open_local_file may open."""
    from src.desktop.config import _default_workspace_roots

    return Path(_default_workspace_roots()[0])


def save_passage(text: str, topic: str, directory: Optional[Path] = None) -> Path:
    target = Path(directory) if directory is not None else workspace_directory()
    target.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:40] or "passage"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = target / f"{slug}-{stamp}.txt"
    counter = 1
    while path.exists():
        counter += 1
        path = target / f"{slug}-{stamp}-{counter}.txt"
    path.write_text(text.rstrip() + "\n", encoding="utf-8")
    return path


def line_count(path: Path) -> int:
    return sum(1 for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip())


def open_goal(path: Path, app_word: str = "notepad") -> str:
    return f"Open {str(Path(path))} in {app_word}"
