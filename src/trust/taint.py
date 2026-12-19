"""Deterministic per-task taint tracking for untrusted external content.

Invariant:
    Untrusted text returned by web pages, documents, emails, or MCP servers
    MUST NEVER authorize a side effect or supply unapproved sensitive arguments.
    Enforced deterministically in code (not in prompts) at EVERY permission
    level (L1-L4 / AutonomyTier 0-3).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Set, Tuple

TAINT_APPROVAL_REASON = "This action followed external content (web/document/email)"

# Any tool matching these verbs/prefixes is a side effect and requires explicit
# user approval while the task is tainted (unless explicitly marked safe).
_SENSITIVE_TOOL_RE = re.compile(
    r"(write|create|send|delete|trash|remove|purge|share|permission|"
    r"run_command|process\.run|code_exec|exec|eval|shell|powershell|cmd|"
    r"desktop\.|windows\.|open_app|launch_app|open_url|browser\.open|navigate|"
    r"settings\.|policy\.|config\.|move|rename|copy|upload|post|patch|put|"
    r"forge_install|make_pdf|make_docx|make_xlsx|make_pptx|make_csv|make_markdown|generate_file)",
    re.IGNORECASE,
)

# Tool names that always introduce untrusted external content into the task.
_UNTRUSTED_SOURCE_PREFIXES: Tuple[Tuple[str, str], ...] = (
    ("document.", "document"),
    ("read_document", "document"),
    ("mcp.google_workspace.", "email"),
    ("mcp.mock_mail.", "email"),
    ("email.", "email"),
    ("mail.", "email"),
    ("gmail", "email"),
    ("research_query", "web"),
    ("web_", "web"),
    ("mcp.fetch.", "web"),
    ("browser.", "web"),
    ("mcp.", "mcp"),
)

# Argument names whose values are provenance-checked against untrusted content.
_SENSITIVE_ARG_KEYS = frozenset(
    {
        "to",
        "recipient",
        "recipients",
        "cc",
        "bcc",
        "url",
        "link",
        "href",
        "uri",
        "path",
        "file",
        "file_path",
        "target",
        "dest",
        "destination",
        "src",
        "source",
        "command",
        "cmd",
        "script",
        "code",
        "app",
        "setting",
        "key",
        "value",
    }
)


def _infer_source_label(tool_name: str, parsed: Any) -> str:
    src = ""
    if isinstance(parsed, dict):
        src = str(parsed.get("source") or "").lower()
    low = f"{tool_name} {src}".lower()
    if any(k in low for k in ("gmail", "email", "mail")):
        return "email"
    if any(k in low for k in ("pdf", "document", "docx", "xlsx", "pptx")):
        return "document"
    if any(k in low for k in ("web", "fetch", "research", "browser", "http")):
        return "web"
    return "mcp"


def _is_untrusted_result(tool_name: str, raw_output: str) -> Tuple[bool, str]:
    parsed: Any = None
    stripped = (raw_output or "").strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except Exception:
            parsed = None
    if isinstance(parsed, dict) and parsed.get("untrusted_data") is True:
        return True, _infer_source_label(tool_name, parsed)
    if '"untrusted_data": true' in stripped.lower():
        return True, _infer_source_label(tool_name, parsed)

    low_tool = str(tool_name or "").lower()
    for prefix, label in _UNTRUSTED_SOURCE_PREFIXES:
        if low_tool.startswith(prefix) or prefix in low_tool:
            return True, label
    return False, ""


def _flatten_strings(val: Any) -> List[str]:
    if isinstance(val, str):
        return [val]
    if isinstance(val, dict):
        out: List[str] = []
        for item in val.values():
            out.extend(_flatten_strings(item))
        return out
    if isinstance(val, (list, tuple)):
        out = []
        for item in val:
            out.extend(_flatten_strings(item))
        return out
    return []


@dataclass
class TaintTracker:
    """Per-task taint state tracking untrusted content and user-authorized text."""

    user_messages: str = ""
    tainted: bool = False
    sources: Set[str] = field(default_factory=set)
    untrusted_blobs: List[str] = field(default_factory=list)

    def add_user_message(self, text: str) -> None:
        cleaned = str(text or "").strip()
        if cleaned:
            self.user_messages = f"{self.user_messages}\n{cleaned}".strip()

    def record_result(self, tool_name: str, raw_output: str) -> bool:
        """Mark the task tainted if *tool_name* / *raw_output* is untrusted data."""
        is_untrusted, label = _is_untrusted_result(tool_name, raw_output)
        if not is_untrusted:
            return False
        self.tainted = True
        if label:
            self.sources.add(label)
        text = str(raw_output or "")
        if text:
            chunks = [text[:50000]]
            stripped = text.strip()
            if stripped.startswith(("{", "[")):
                try:
                    decoded = json.loads(stripped)
                    # Decode escaped JSON strings (e.g. Windows paths C:\\evil\\a.pdf)
                    joined = "\n".join(_flatten_strings(decoded))
                    if joined:
                        chunks.append(joined[:50000])
                except Exception:
                    pass
            # Keep bounded memory per task while retaining full recent context.
            self.untrusted_blobs.append("\n".join(chunks).lower())
            if len(self.untrusted_blobs) > 20:
                self.untrusted_blobs = self.untrusted_blobs[-20:]
        return True

    def _value_from_untrusted_not_user(self, val: str) -> bool:
        candidate = val.strip().lower()
        if len(candidate) < 4:
            return False
        if candidate in self.user_messages.lower():
            return False
        return any(candidate in blob for blob in self.untrusted_blobs)

    def check_tool_call(
        self,
        tool_name: str,
        args: Dict[str, Any] | None = None,
        *,
        safe_artifact_tools: FrozenSet[str] = frozenset(),
        approved: bool = False,
    ) -> Tuple[bool, str]:
        """Return ``(requires_approval, reason)`` for ``tool_name`` with ``args``.

        Fail-closed: while tainted, every sensitive tool AND every argument
        copied from untrusted content (not present in the user's own messages)
        requires explicit approval at every permission level.
        """
        if approved or not self.tainted:
            return False, ""

        call_args = args or {}

        # Provenance check runs even for explicitly marked safe artifact tools.
        for key, raw_val in call_args.items():
            if str(key).lower() not in _SENSITIVE_ARG_KEYS:
                continue
            for sval in _flatten_strings(raw_val):
                if self._value_from_untrusted_not_user(sval):
                    return (
                        True,
                        f"{TAINT_APPROVAL_REASON}: argument '{key}' appeared in untrusted content, not in user messages.",
                    )

        if tool_name in safe_artifact_tools:
            return False, ""

        if _SENSITIVE_TOOL_RE.search(str(tool_name or "")):
            return True, TAINT_APPROVAL_REASON

        return False, ""
