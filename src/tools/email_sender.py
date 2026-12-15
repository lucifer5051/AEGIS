"""SAGE Assistant -- outbound email with a recipient allowlist.

``email_send`` is the only outbound email path.  It is CRITICAL: the Trust Core
always escalates it, and this module refuses disallowed recipients *before* an
approval is ever requested.

Hard rules enforced here:

- Recipients must appear in ``email_allowed_recipients``, which defaults to the
  single address in ``SAGE_OWNER_EMAIL``.  At most three recipients.
- Subject: <= 150 chars, no CR/LF (header injection).  Body: <= 20000 chars.
- Attachment: inside the workspace roots, extension .pdf/.txt/.md/.csv, <= 5 MB.
- At most 10 emails per day, persisted as a counter file.
- Credentials come only from ``SAGE_SMTP_USER`` / ``SAGE_SMTP_PASSWORD``; they
  are never read from config files, never logged and never returned.
"""

from __future__ import annotations

import json
import os
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Set, Tuple

DEFAULT_SMTP_HOST = "smtp.gmail.com"
DEFAULT_SMTP_PORT = 465
MAX_RECIPIENTS = 3
MAX_SUBJECT = 150
MAX_BODY = 20_000
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
ALLOWED_ATTACHMENT_EXTENSIONS = frozenset({".pdf", ".txt", ".md", ".csv"})
DAILY_LIMIT = 10
SMTP_TIMEOUT = 20.0

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


class EmailError(RuntimeError):
    """A refused or failed send, carrying a stable reason code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class EmailPolicy:
    """Recipient allowlist and limits."""

    allowed_recipients: Tuple[str, ...] = ()
    daily_limit: int = DAILY_LIMIT

    @classmethod
    def from_env(cls, env=None) -> "EmailPolicy":
        source = env if env is not None else os.environ
        raw = str(source.get("SAGE_EMAIL_ALLOWED_RECIPIENTS", "") or "").strip()
        if raw:
            addresses = [a.strip().lower() for a in raw.split(",") if a.strip()]
        else:
            owner = str(source.get("SAGE_OWNER_EMAIL", "") or "").strip().lower()
            addresses = [owner] if owner else []
        return cls(allowed_recipients=tuple(dict.fromkeys(addresses)))

    def is_allowed(self, address: str) -> bool:
        return address.strip().lower() in {a.lower() for a in self.allowed_recipients}


def parse_recipients(raw: object) -> List[str]:
    """Split a ``to`` argument into addresses without touching the network."""
    if isinstance(raw, (list, tuple)):
        pieces: Iterable[str] = [str(item) for item in raw]
    else:
        pieces = re.split(r"[,;]", str(raw or ""))
    addresses = [piece.strip() for piece in pieces if piece and piece.strip()]
    return addresses


def validate_recipients(raw: object, policy: EmailPolicy) -> List[str]:
    """Return normalised recipients or raise :class:`EmailError`."""
    if "\n" in str(raw) or "\r" in str(raw):
        raise EmailError("EMAIL_HEADER_INVALID", "recipient list contains a newline")
    addresses = parse_recipients(raw)
    if not addresses:
        raise EmailError("EMAIL_RECIPIENT_INVALID", "no recipient given")
    if len(addresses) > MAX_RECIPIENTS:
        raise EmailError(
            "EMAIL_RECIPIENT_DENIED", f"at most {MAX_RECIPIENTS} recipients are allowed"
        )
    for address in addresses:
        if not _EMAIL_RE.match(address):
            raise EmailError(
                "EMAIL_RECIPIENT_INVALID", f"'{address}' is not a valid email address"
            )
        if not policy.is_allowed(address):
            raise EmailError(
                "EMAIL_RECIPIENT_DENIED",
                f"'{address}' is not on the recipient allowlist",
            )
    return addresses


def validate_subject(subject: str) -> str:
    if "\n" in subject or "\r" in subject:
        raise EmailError("EMAIL_HEADER_INVALID", "subject must not contain newlines")
    if len(subject) > MAX_SUBJECT:
        raise EmailError("EMAIL_HEADER_INVALID", f"subject longer than {MAX_SUBJECT} chars")
    return subject


def resolve_attachment(path_str: str, workspace_roots: Sequence[Path]) -> Path:
    """Resolve an attachment path and confine it to the workspace roots."""
    candidate = Path(path_str).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise EmailError("EMAIL_ATTACHMENT_INVALID", "attachment file not found") from exc
    if not any(
        resolved == root.resolve() or root.resolve() in resolved.parents
        for root in workspace_roots
    ):
        raise EmailError("EMAIL_ATTACHMENT_DENIED", "attachment is outside the workspace")
    if resolved.suffix.lower() not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise EmailError("EMAIL_ATTACHMENT_DENIED", "attachment type is not allowed")
    if resolved.stat().st_size > MAX_ATTACHMENT_BYTES:
        raise EmailError("EMAIL_ATTACHMENT_DENIED", "attachment is larger than 5 MB")
    return resolved


@dataclass
class RateLimiter:
    """Persisted daily counter (one JSON file, date + count)."""

    path: Path
    limit: int = DAILY_LIMIT

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def check_and_increment(self) -> int:
        today = date.today().isoformat()
        data = self._read()
        count = int(data.get("count", 0)) if data.get("date") == today else 0
        if count >= self.limit:
            raise EmailError(
                "EMAIL_RATE_LIMITED",
                f"daily email limit of {self.limit} reached",
            )
        count += 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"date": today, "count": count}), encoding="utf-8"
        )
        return count


@dataclass
class SmtpSettings:
    host: str = DEFAULT_SMTP_HOST
    port: int = DEFAULT_SMTP_PORT

    @classmethod
    def from_env(cls, env=None) -> "SmtpSettings":
        source = env if env is not None else os.environ
        host = str(source.get("SAGE_SMTP_HOST", "") or "").strip() or DEFAULT_SMTP_HOST
        raw_port = str(source.get("SAGE_SMTP_PORT", "") or "").strip()
        try:
            port = int(raw_port) if raw_port else DEFAULT_SMTP_PORT
        except ValueError:
            port = DEFAULT_SMTP_PORT
        return cls(host=host, port=port)


def read_credentials(env=None) -> Tuple[str, str]:
    """Return (user, password) from the environment only."""
    source = env if env is not None else os.environ
    user = str(source.get("SAGE_SMTP_USER", "") or "").strip()
    password = str(source.get("SAGE_SMTP_PASSWORD", "") or "")
    if not user or not password:
        raise EmailError(
            "EMAIL_CREDENTIALS_MISSING",
            "set SAGE_SMTP_USER and SAGE_SMTP_PASSWORD in the environment",
        )
    return user, password


@dataclass
class EmailSender:
    """Sends through SMTP over SSL; ``smtp_factory`` is injectable for tests."""

    policy: EmailPolicy
    smtp: SmtpSettings = field(default_factory=SmtpSettings)
    workspace_roots: Sequence[Path] = field(default_factory=lambda: (Path.cwd(),))
    limiter: Optional[RateLimiter] = None
    smtp_factory: Optional[object] = None
    env: Optional[dict] = None

    def preview(self, to: object, subject: str, body: str, attachment_path: Optional[str]) -> str:
        """Build the approval preview (never includes credentials)."""
        recipients = ", ".join(parse_recipients(to)) or "(none)"
        lines = [
            f"To: {_clip(recipients, 200)}",
            f"Subject: {_clip(subject, MAX_SUBJECT)}",
        ]
        if attachment_path:
            try:
                resolved = resolve_attachment(str(attachment_path), self.workspace_roots)
            except EmailError:
                lines.append(f"Attachment: {_clip(str(attachment_path), 200)} (not usable)")
            else:
                size = resolved.stat().st_size
                lines.append(f"Attachment: {resolved.name} ({size} bytes)")
        else:
            lines.append("Attachment: none")
        lines.append("Body (first 300 chars):")
        lines.append(_clip(" ".join(body.split()), 300))
        lines.append("Note: content may include text from the web.")
        return "\n".join(lines)

    def send(
        self,
        to: object,
        subject: str,
        body: str,
        attachment_path: Optional[str] = None,
    ) -> dict:
        recipients = validate_recipients(to, self.policy)
        subject = validate_subject(subject)
        if len(body) > MAX_BODY:
            raise EmailError("EMAIL_BODY_TOO_LONG", f"body longer than {MAX_BODY} chars")
        attachment: Optional[Path] = None
        if attachment_path:
            attachment = resolve_attachment(str(attachment_path), self.workspace_roots)
        user, password = read_credentials(self.env)
        limiter = self.limiter
        if limiter is not None:
            limiter.check_and_increment()

        message = EmailMessage()
        message["From"] = user
        message["To"] = ", ".join(recipients)
        message["Subject"] = subject
        message.set_content(body)
        if attachment is not None:
            message.add_attachment(
                attachment.read_bytes(),
                maintype="application",
                subtype="octet-stream",
                filename=attachment.name,
            )

        context = ssl.create_default_context()
        try:
            if self.smtp_factory is not None:
                client = self.smtp_factory(self.smtp.host, self.smtp.port)
            else:
                client = smtplib.SMTP_SSL(
                    self.smtp.host,
                    self.smtp.port,
                    context=context,
                    timeout=SMTP_TIMEOUT,
                )
            with client as conn:
                conn.login(user, password)
                conn.send_message(message)
        except EmailError:
            raise
        except (smtplib.SMTPException, OSError) as exc:
            # Never include credentials or the SMTP dialogue in the message.
            raise EmailError(
                "EMAIL_SEND_FAILED", f"{type(exc).__name__} while sending"
            ) from None
        return {
            "status": "sent",
            "recipients": recipients,
            "subject": subject,
            "attachment": attachment.name if attachment else None,
        }


def _clip(value: str, limit: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def workspace_roots_default() -> List[Path]:
    """Workspace roots from ``SAGE_WORKSPACE_ROOTS`` or the current directory."""
    raw = str(os.environ.get("SAGE_WORKSPACE_ROOTS", "") or "").strip()
    if raw:
        return [Path(part).expanduser() for part in raw.split(os.pathsep) if part.strip()]
    return [Path.cwd()]
