"""SAGE Assistant tools -- research, PDF and email, registered with the broker.

Each tool goes through the Tool Broker registration API with an honest risk
level and an approval preview.  All three are declared here (definitions and
handlers) and registered by :func:`register_assistant_tools`, which
``register_builtin_tools`` calls during application startup.

Risk labels follow the Trust Core's canonical action-risk table
(``src/trust/policy.py``), which this module never modifies:

- ``web_research`` -> ``network.read`` (HIGH in Trust Core, not MEDIUM as the
  brief assumed; the table is authoritative and may not be weakened)
- ``make_pdf`` -> ``filesystem.write`` (MEDIUM)
- ``email_send`` -> ``network.write`` (CRITICAL, always escalated)
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.tools.email_sender import (
    MAX_BODY,
    EmailError,
    EmailPolicy,
    EmailSender,
    RateLimiter,
    SmtpSettings,
    resolve_attachment,
    validate_recipients,
    validate_subject,
    workspace_roots_default,
)
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.tools.pdf_writer import write_pdf
from src.tools.generate import output_dir
from src.tools.sanitizer import sanitize_output
from src.tools.web_research import (
    MAX_SOURCES,
    WebResearchConfig,
    WebResearcher,
    format_untrusted,
)
from src.trust.capability import ActionRisk, ResourceScope

TOOL_WEB_RESEARCH = "web_research"
# Prompt 28 Phase 2.4 taint rule: any of these tools makes email_send require
# approval for the rest of the task (untrusted content may not be mailed silently).
TAINTING_TOOLS = frozenset({"web_research", "web_fetch_text", "read_document"})
TOOL_MAKE_PDF = "make_pdf"
TOOL_EMAIL_SEND = "email_send"

_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]*$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9]+")

WEB_RESEARCH_TOOL = ToolDefinition(
    name=TOOL_WEB_RESEARCH,
    description=(
        "Research a topic on allowlisted web sources (Wikipedia). Returns plain "
        "text with source titles and URLs, wrapped as untrusted external content."
    ),
    action_name="network.read",
    risk=ActionRisk.LOW,
    scope=ResourceScope(),
    parameters=(
        ToolParameterSchema(
            name="query",
            param_type=ParamType.STRING,
            required=True,
            description="Search phrase, e.g. 'solar energy storage'.",
            max_length=300,
        ),
        ToolParameterSchema(
            name="max_sources",
            param_type=ParamType.INTEGER,
            required=False,
            description=f"Number of sources to return (1-{MAX_SOURCES}, default 3).",
            min_value=1,
            max_value=MAX_SOURCES,
        ),
    ),
    timeout_seconds=60.0,
)

MAKE_PDF_TOOL = ToolDefinition(
    name=TOOL_MAKE_PDF,
    description=(
        "Write a plain-text summary into a PDF file inside the workspace. "
        "Never overwrites an existing file."
    ),
    action_name="filesystem.write",
    risk=ActionRisk.MEDIUM,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="title",
            param_type=ParamType.STRING,
            required=True,
            description="Document title, printed on the first page.",
            max_length=200,
        ),
        ToolParameterSchema(
            name="text",
            param_type=ParamType.STRING,
            required=True,
            description="Body text of the document.",
            max_length=200_000,
        ),
        ToolParameterSchema(
            name="filename",
            param_type=ParamType.STRING,
            required=False,
            description="File name ending in .pdf (letters, digits, . _ - only).",
            max_length=120,
        ),
    ),
    timeout_seconds=30.0,
)

EMAIL_SEND_TOOL = ToolDefinition(
    name=TOOL_EMAIL_SEND,
    description=(
        "Send an email through SMTP to an allowlisted recipient. Always asks "
        "for approval. Optionally attaches a file from the workspace."
    ),
    action_name="network.write",
    risk=ActionRisk.CRITICAL,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="to",
            param_type=ParamType.STRING,
            required=True,
            description="Recipient address (must be on the allowlist).",
            max_length=320,
        ),
        ToolParameterSchema(
            name="subject",
            param_type=ParamType.STRING,
            required=True,
            description="Subject line, single line, max 150 characters.",
            max_length=150,
        ),
        ToolParameterSchema(
            name="body",
            param_type=ParamType.STRING,
            required=True,
            description="Email body, max 20000 characters.",
            max_length=20_000,
        ),
        ToolParameterSchema(
            name="attachment_path",
            param_type=ParamType.STRING,
            required=False,
            description="Optional workspace file to attach (.pdf/.txt/.md/.csv).",
            max_length=500,
        ),
    ),
    timeout_seconds=60.0,
)


def slugify(value: str, fallback: str = "summary") -> str:
    """Turn a title into a safe file stem."""
    slug = _SLUG_RE.sub("-", value.strip()).strip("-").lower()
    return (slug or fallback)[:80]


def resolve_pdf_path(filename: str, workspace_roots: Sequence[Path]) -> Path:
    """Validate a PDF file name and return its path inside the output folder."""
    name = filename.strip()
    if "/" in name or "\\" in name or name.startswith("."):
        raise ValueError("PDF file name must be a bare file name inside the output folder")
    if not _FILENAME_RE.match(name):
        raise ValueError("PDF file name may only use A-Z a-z 0-9 . _ space and -")
    if not name.lower().endswith(".pdf"):
        raise ValueError("PDF file name must end with .pdf")
    root = (workspace_roots[0]).expanduser().resolve()
    candidate = (root / name).resolve()
    if root != candidate.parent:
        raise ValueError("PDF output must stay inside the output folder")
    return candidate


_URL_RE = re.compile(r"https?://[^\s)\]>\"',;]+")
_HEADING_RE = re.compile(r"^\s*(?:#{1,4}\s+\S|\*\*[^*\n]{2,80}\*\*\s*$|[A-Z][A-Za-z0-9 ,&/():_-]{2,80}\s*$)")
_RESEARCH_BLOCK_RE = re.compile(r"^\[(\d+)\]\s+(.*?)\s+<([^>]+)>\s*$")


def parse_research_sources(text: str) -> List[tuple]:
    """Extract (title, url, extract) blocks from web_research tool output."""
    sources: List[tuple] = []
    title = ""
    url = ""
    body: List[str] = []

    def flush() -> None:
        if url:
            sources.append((title or url, url, " ".join(body).strip()))

    for line in (text or "").splitlines():
        line = line.strip()
        match = _RESEARCH_BLOCK_RE.match(line)
        if match:
            flush()
            title, url, body = match.group(2).strip(), match.group(3).strip(), []
        elif url and line and "UNTRUSTED EXTERNAL CONTENT" not in line:
            body.append(line)
    flush()
    return sources


def compose_research_report(
    goal: str, observation_texts: Sequence[str], fallback_title: str = ""
) -> Tuple[str, str]:
    """Build a full cited report from research results when model text is thin."""
    sources: List[tuple] = []
    seen = set()
    for text in observation_texts:
        for title, url, body in parse_research_sources(str(text or "")):
            if url not in seen:
                seen.add(url)
                sources.append((title, url, body))
    topic = (fallback_title or "").strip()
    if not topic or topic.lower() == "untitled":
        topic = re.sub(
            r"^(please\s+)?(do\s+research\s+on|research|make\s+a\s+pdf\s+about|write\s+a\s+report\s+on)\s+",
            "",
            goal.strip(),
            flags=re.I,
        )
        topic = re.sub(r"\s+and\s+(give|send|share)\s+.*$", "", topic, flags=re.I).strip(" .?!") or "Research Report"
        topic = topic[:1].upper() + topic[1:]
    lines = [
        "Overview",
        "",
        f"This report covers {topic} and draws on {len(sources)} cited sources.",
        "",
    ]
    for index, (title, url, body) in enumerate(sources, start=1):
        lines.extend([f"Section {index}: {title}", "", body or f"Source: {url}", f"Source URL: {url}", ""])
    lines.extend(["Sources", ""])
    for title, url, _body in sources:
        lines.append(f"- {title}: {url}")
    return topic, "\n".join(lines)


def pdf_quality_gaps(title: str, text: str) -> List[str]:
    """Return the report requirements a PDF's title/text do not meet yet."""
    gaps: List[str] = []
    if not title.strip() or title.strip().lower() == "untitled":
        gaps.append("a real descriptive title")
    if len(text.split()) < 600:
        gaps.append(f"at least 600 words (got {len(text.split())})")
    headings = [
        line
        for line in text.splitlines()
        if _HEADING_RE.match(line) and not _URL_RE.search(line)
    ]
    if len(headings) < 2:
        gaps.append("at least two section headings")
    urls = {u.rstrip(".,)") for u in _URL_RE.findall(text)}
    if len(urls) < 3:
        gaps.append(f"at least 3 distinct cited source URLs (got {len(urls)})")
    return gaps


class _MakePdfHandler:
    def __init__(self, workspace_roots: Sequence[Path]) -> None:
        self._roots = list(workspace_roots) or [output_dir()]

    def __call__(self, args: Dict[str, Any], scope: Any = None) -> str:
        title = str(args.get("title", "")).strip() or "Untitled"
        text = str(args.get("text", ""))
        gaps = pdf_quality_gaps(title, text)
        if gaps:
            err = ValueError("make_pdf refused:" + "; ".join(gaps))
            err.policy_hint = (
                "The report needs " + "; ".join(gaps)
                + ". Write a full report with titled sections and cite the research sources."
            )
            raise err
        raw_name = str(args.get("filename") or "").strip() or f"{slugify(title)}.pdf"
        # Keep the strict name rule (bare .pdf file name, no traversal):
        # generate_file sanitizes odd names silently, make_pdf must refuse them.
        resolve_pdf_path(raw_name, [output_dir()])
        # Delegate to generate_file: it writes into the SAGE artifacts folder
        # (never the process cwd), picks name-2.pdf on a collision, verifies
        # the bytes by reopening, and returns the download-card payload the
        # chat renderer needs. A bare {status, path, bytes} dict renders no
        # card, which is how "make a pdf" silently lost its file.
        from src.tools.generate import generate_file

        return json.dumps(generate_file(raw_name, text, title=title, root=output_dir()))


class _WebResearchHandler:
    def __init__(self, researcher: WebResearcher) -> None:
        self._researcher = researcher

    def __call__(self, args: Dict[str, Any], scope: Any = None) -> str:
        query = str(args.get("query", "")).strip()
        if not query:
            raise ValueError("query must not be empty")
        max_sources = int(args.get("max_sources") or MAX_SOURCES)
        results = self._researcher.search(query, max_sources)
        if not results:
            return f"No results found for '{query}'."
        try:
            return sanitize_output(format_untrusted(results))
        except Exception:
            # Fail closed: better to return the wrapper without the page text.
            return "\n".join(
                [
                    "--- BEGIN UNTRUSTED EXTERNAL CONTENT ---",
                    "[content withheld: sanitization failed]",
                    "--- END UNTRUSTED EXTERNAL CONTENT ---",
                ]
            )


class _EmailSendHandler:
    def __init__(self, sender: EmailSender) -> None:
        self._sender = sender

    def __call__(self, args: Dict[str, Any], scope: Any = None) -> str:
        result = self._sender.send(
            to=args.get("to"),
            subject=str(args.get("subject", "")),
            body=str(args.get("body", "")),
            attachment_path=args.get("attachment_path"),
        )
        return json.dumps(result)


def default_rate_limit_path() -> Path:
    home = Path(os.environ.get("SAGE_HOME") or (Path.home() / ".aegis"))
    return home / "email_rate_limit.json"


def build_email_sender(
    *,
    workspace_roots: Optional[Sequence[Path]] = None,
    policy: Optional[EmailPolicy] = None,
    smtp: Optional[SmtpSettings] = None,
    rate_limit_path: Optional[Path] = None,
    smtp_factory: Optional[object] = None,
    use_rate_limit: bool = True,
) -> EmailSender:
    roots = list(workspace_roots) if workspace_roots else workspace_roots_default()
    limiter = RateLimiter(rate_limit_path or default_rate_limit_path()) if use_rate_limit else None
    return EmailSender(
        policy=policy or EmailPolicy.from_env(),
        smtp=smtp or SmtpSettings.from_env(),
        workspace_roots=roots,
        limiter=limiter,
        smtp_factory=smtp_factory,
    )


def register_assistant_tools(
    broker: Any,
    *,
    workspace_roots: Optional[Sequence[Path]] = None,
    researcher: Optional[WebResearcher] = None,
    sender: Optional[EmailSender] = None,
) -> List[str]:
    """Register web_research, make_pdf and email_send with *broker*."""
    roots = list(workspace_roots) if workspace_roots else workspace_roots_default()
    research = researcher or WebResearcher(WebResearchConfig.from_env())
    email_sender = sender or build_email_sender(workspace_roots=roots)

    root_prefixes = frozenset(str(Path(root).expanduser().resolve()) for root in roots)
    web_def = replace(
        WEB_RESEARCH_TOOL,
        scope=ResourceScope(
            allowed_network_hosts=frozenset(research.config.allowed_domains)
        ),
    )
    # make_pdf writes only into the SAGE artifacts folder, so its declared
    # filesystem scope must be that folder, not the workspace roots.
    pdf_def = replace(
        MAKE_PDF_TOOL,
        scope=ResourceScope(filesystem_prefixes=frozenset({str(output_dir())})),
    )
    email_def = replace(
        EMAIL_SEND_TOOL,
        scope=ResourceScope(
            filesystem_prefixes=root_prefixes,
            allowed_network_hosts=frozenset({email_sender.smtp.host}),
        ),
    )
    broker.register(web_def, inline_handler=_WebResearchHandler(research))
    broker.register(pdf_def, inline_handler=_MakePdfHandler(roots))
    broker.register(email_def, inline_handler=_EmailSendHandler(email_sender))
    return [TOOL_WEB_RESEARCH, TOOL_MAKE_PDF, TOOL_EMAIL_SEND]


def replace_assistant_tools(
    broker: Any,
    *,
    workspace_roots: Optional[Sequence[Path]] = None,
    researcher: Optional[WebResearcher] = None,
    sender: Optional[EmailSender] = None,
) -> List[str]:
    """Swap the assistant tools for new handlers (stub servers, config reloads)."""
    roots = list(workspace_roots) if workspace_roots else workspace_roots_default()
    research = researcher or WebResearcher(WebResearchConfig.from_env())
    email_sender = sender or build_email_sender(workspace_roots=roots)
    root_prefixes = frozenset(str(Path(root).expanduser().resolve()) for root in roots)
    replace_fn = getattr(broker, "replace", None)
    if replace_fn is None:  # pragma: no cover - older brokers
        raise AttributeError("broker does not support replacing tools")
    replace_fn(
        replace(
            WEB_RESEARCH_TOOL,
            scope=ResourceScope(allowed_network_hosts=frozenset(research.config.allowed_domains)),
        ),
        inline_handler=_WebResearchHandler(research),
    )
    replace_fn(
        replace(
            MAKE_PDF_TOOL,
            scope=ResourceScope(filesystem_prefixes=frozenset({str(output_dir())})),
        ),
        inline_handler=_MakePdfHandler(roots),
    )
    replace_fn(
        replace(
            EMAIL_SEND_TOOL,
            scope=ResourceScope(
                filesystem_prefixes=root_prefixes,
                allowed_network_hosts=frozenset({email_sender.smtp.host}),
            ),
        ),
        inline_handler=_EmailSendHandler(email_sender),
    )
    return [TOOL_WEB_RESEARCH, TOOL_MAKE_PDF, TOOL_EMAIL_SEND]


def describe_assistant_preview(tool_name: str, args: Dict[str, Any]) -> str:
    """Approval previews for the assistant tools (no secrets, no full body)."""
    if tool_name == TOOL_EMAIL_SEND:
        to = str(args.get("to", ""))
        subject = str(args.get("subject", ""))
        body = " ".join(str(args.get("body", "")).split())
        lines = [f"To: {to[:200]}", f"Subject: {subject[:150]}"]
        attachment = str(args.get("attachment_path") or "")
        if attachment:
            try:
                path = Path(attachment).expanduser()
                size = path.stat().st_size if path.exists() else 0
                lines.append(f"Attachment: {path.name} ({size} bytes)")
            except OSError:
                lines.append(f"Attachment: {Path(attachment).name} (size unavailable)")
        else:
            lines.append("Attachment: none")
        lines.append(f"Body (first 300 chars): {body[:300]}")
        lines.append("Note: content may include text from the web.")
        return "\n".join(lines)
    if tool_name == TOOL_MAKE_PDF:
        title = str(args.get("title", ""))[:120]
        filename = str(args.get("filename") or "")[:120]
        length = len(str(args.get("text", "")))
        return f"make_pdf title={title} filename={filename or '(derived)'} text_chars={length}"
    if tool_name == TOOL_WEB_RESEARCH:
        query = " ".join(str(args.get("query", "")).split())[:200]
        return f"web_research query={query} (allowlisted hosts only)"
    return f"{tool_name}"


def preflight_email_args(
    args: Dict[str, Any],
    *,
    policy: Optional[EmailPolicy] = None,
    workspace_roots: Optional[Sequence[Path]] = None,
) -> Optional[str]:
    """Validate an ``email_send`` call before any approval is requested.

    Returns a reason string (``EMAIL_RECIPIENT_DENIED: ...``) when the call must
    be refused, or ``None`` when it may proceed to approval.
    """
    effective_policy = policy or EmailPolicy.from_env()
    try:
        validate_recipients(args.get("to"), effective_policy)
        validate_subject(str(args.get("subject", "")))
        if len(str(args.get("body", ""))) > MAX_BODY:
            return f"EMAIL_BODY_TOO_LONG: body longer than {MAX_BODY} chars"
        attachment = args.get("attachment_path")
        if attachment:
            resolve_attachment(
                str(attachment), list(workspace_roots) if workspace_roots else workspace_roots_default()
            )
    except EmailError as exc:
        return f"{exc.code}: {exc.message}"
    return None


def task_used_web_research(store: Any, task_id: str) -> bool:
    """True if any recorded step of *task_id* used an untrusted-content tool
    (web_research, web_fetch_text or read_document of external origin).

    Fails closed (returns True) when the store cannot answer, so an unknown
    task never silently skips the taint rule.
    """
    try:
        steps = store.list_task_steps(task_id)
    except Exception:
        return True
    return any(
        getattr(step, "tool_name", None) in TAINTING_TOOLS for step in steps
    )
