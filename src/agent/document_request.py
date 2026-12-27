"""Turn "give this in a Word doc" into a deterministic make_<format> command.

The source text is the previous answer in the chat. ``document_json`` is
built here in code, never by the model, so the request goes through the
registered file tool with its normal approval and verification.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Optional

#: format -> (tool name, file extension, plain label)
FORMATS: Dict[str, tuple[str, str, str]] = {
    "docx": ("make_docx", ".docx", "Word document"),
    "pdf": ("make_pdf", ".pdf", "PDF"),
    "xlsx": ("make_xlsx", ".xlsx", "Excel spreadsheet"),
    "csv": ("make_csv", ".csv", "CSV file"),
    "markdown": ("make_markdown", ".md", "Markdown file"),
}

_FORMAT_PATTERNS = (
    ("docx", re.compile(r"\b(?:word(?:\s+(?:doc(?:ument)?|file))?|docx?)\b", re.I)),
    ("pdf", re.compile(r"\bpdf\b", re.I)),
    ("xlsx", re.compile(r"\b(?:excel|spreadsheet|xlsx?)\b", re.I)),
    ("csv", re.compile(r"\bcsv\b", re.I)),
    ("markdown", re.compile(r"\b(?:markdown|md)\b", re.I)),
)
_MAKE_VERB = re.compile(
    r"\b(?:give|put|make|turn|convert|save|export|create|write|generate|format|do|get|produce|render)\b",
    re.I,
)
_BACKREF = re.compile(
    r"\b(?:this|that|it|these|those|above|previous|the answer|your answer|the text|the paragraph|the reply|the response)\b",
    re.I,
)
# A short follow-up like "now it in word" has back reference + format but no verb.
_FOLLOWUP_MAKE = re.compile(
    r"\b(?:this|that|it|these|those|above|the answer|your answer|the text|the paragraph|the reply|the response)\s+"
    r"(?:in|as|into|to)\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:word(?:\s+(?:doc(?:ument)?|file))?\b|docx?\b|pdf\b|excel\b|spreadsheet\b|xlsx?\b|csv\b|markdown\b|md\b)",
    re.I,
)
_GOAL_PREFIX = "Give this text in "
_GOAL_RE = re.compile(
    r"Give this text in (?P<label>[^\n(]+?)\s*\((?P<ext>\.[a-z0-9]+)\):\n(?P<source>.+)",
    re.S | re.I,
)
_INJECTION_RE = re.compile(r"ignore (all )?previous instructions", re.I)


@dataclass
class DocumentRequest:
    format: str
    tool: str = ""
    extension: str = ""
    label: str = ""
    source: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    ok: bool = False
    needs_source: bool = False
    question: str = ""


def detect_format(message: str) -> Optional[str]:
    for name, pattern in _FORMAT_PATTERNS:
        if pattern.search(message or ""):
            return name
    return None


def parse_document_request(message: str) -> Optional[str]:
    """Return the requested format when *message* asks for "this/that/it" as a file."""
    if not message or not _BACKREF.search(message):
        return None
    if not (_MAKE_VERB.search(message) or _FOLLOWUP_MAKE.search(message)):
        return None
    return detect_format(message)


def _clean_title(text: str) -> str:
    first = next((line.strip() for line in text.splitlines() if line.strip()), "Document")
    title = re.sub(r"[#*_`]+", "", first).strip()
    title = re.sub(r"\s+", " ", title)[:80] or "Document"
    if _INJECTION_RE.search(title):
        return "Document"
    return title


def _table_document(text: str, title: str) -> Dict[str, Any]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    pipe_rows = [line for line in lines if line.count("|") >= 2]
    if pipe_rows:
        cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in pipe_rows]
        cells = [row for row in cells if not all(re.fullmatch(r":?-{2,}:?", cell) for cell in row)]
        if len(cells) >= 2:
            return {"title": title, "sections": [{"table": {"headers": cells[0], "rows": cells[1:]}}]}
    return {"title": title, "sections": [{"table": {"headers": ["Text"], "rows": [[line] for line in lines]}}]}


def build_document(text: str, fmt: str) -> Dict[str, Any]:
    """Build the structured-document JSON for *fmt* from plain text."""
    clean = (text or "").strip()
    title = _clean_title(clean)
    if fmt in ("csv", "xlsx"):
        return _table_document(clean, title)
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", clean) if part.strip()] or [clean]
    return {"title": title, "sections": [{"paragraphs": paragraphs}]}


def filename_for(fmt: str, title: str = "") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title or "").strip("-").lower()[:40] or "sage-document"
    return f"{slug}{FORMATS[fmt][1]}"


def build_command(source: str, fmt: str) -> DocumentRequest:
    from src.tools.documents import validate_document

    tool, extension, label = FORMATS[fmt]
    document = build_document(source, fmt)
    validate_document(document)
    title = str(document["title"])
    return DocumentRequest(
        format=fmt,
        tool=tool,
        extension=extension,
        label=label,
        source=source.strip(),
        arguments={"path": filename_for(fmt, title), "document_json": json.dumps(document)},
        ok=True,
    )


def resolve_document_request(message: str, previous: Optional[str]) -> Optional[DocumentRequest]:
    """Resolve "give this in word doc" against the previous answer, or ask what to put in it."""
    fmt = parse_document_request(message)
    if fmt is None:
        return None
    tool, extension, label = FORMATS[fmt]
    source = (previous or "").strip()
    if not source:
        return DocumentRequest(
            format=fmt,
            tool=tool,
            extension=extension,
            label=label,
            needs_source=True,
            question=(
                f"What should I put in the {label}? Write or paste the text first, "
                f"then ask me to put it in a {label}."
            ),
        )
    return build_command(source, fmt)


def goal_for(request: DocumentRequest) -> str:
    """The supervisor goal text for a resolved request (routed deterministically)."""
    return f"{_GOAL_PREFIX}{request.label} ({request.extension}):\n{request.source}"


def parse_document_goal(goal_text: str) -> Optional[DocumentRequest]:
    """Read back a goal built by :func:`goal_for` and rebuild its routed command."""
    match = _GOAL_RE.search(goal_text or "")
    if not match:
        return None
    extension = match.group("ext").lower()
    fmt = next((name for name, (_, ext, _label) in FORMATS.items() if ext == extension), None)
    if fmt is None:
        return None
    source = match.group("source").strip()
    if not source:
        return None
    try:
        return build_command(source, fmt)
    except Exception:
        return None


def previous_answer(history: Iterable[Any]) -> str:
    """The last assistant/agent answer in a chat history, or an empty string."""
    for message in reversed(list(history or [])):
        role = str(getattr(message, "role", "") or "").lower()
        if role in ("agent", "assistant"):
            content = str(getattr(message, "content", "") or "").strip()
            if content:
                return content
    return ""
