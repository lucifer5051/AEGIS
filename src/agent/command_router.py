"""Deterministic router for clear, unambiguous commands.

Runs before the model planner: if a command is clear (open an app, open a
website, ask which browser profile to use) SAGE builds the step itself instead
of asking a small model to invent a plan. Anything unclear returns ``None`` and
goes to the model planner unchanged.

Routed steps execute through the same Supervisor step loop as model-proposed
steps, so TrustCore, the ToolBroker, the taint check and approval gates all
still apply.

Robustness rules:
- Typos and Hinglish spelling are tolerated ("broser", "accout", "kholo"),
  matched with token similarity against the site/app/browser tables — no
  phrase list of full sentences.
- A website is never an application: a URL or site name routes to
  ``windows.open_local_file`` (which opens BrowserOS neo by full path), never
  to ``windows.launch_app``.
- A request about a browser account or profile is answered by asking the user
  in chat which profile to use. No password, cookie or profile database is
  ever read.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

#: Website words -> URL. Any token in the request close to a key opens that site.
SITE_URLS: Dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "gitlab": "https://gitlab.com",
    "chatgpt": "https://chatgpt.com",
    "whatsapp": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "twitter": "https://x.com",
    "linkedin": "https://www.linkedin.com",
    "reddit": "https://www.reddit.com",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "netflix": "https://www.netflix.com",
    "spotify": "https://open.spotify.com",
    "wikipedia": "https://www.wikipedia.org",
    "stackoverflow": "https://stackoverflow.com",
    "maps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "calendar": "https://calendar.google.com",
    "meet": "https://meet.google.com",
    "zoom": "https://zoom.us",
    "telegram": "https://web.telegram.org",
    "paytm": "https://paytm.com",
    "irctc": "https://www.irctc.co.in",
    "hotstar": "https://www.hotstar.com",
    "quora": "https://www.quora.com",
    "pinterest": "https://www.pinterest.com",
}

#: Installed application exe (allowlist name) -> words the user may type for it.
APP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "notepad.exe": ("notepad", "note pad", "notepad app"),
    "systemsettings.exe": ("settings", "system settings", "windows settings"),
    "explorer.exe": ("file explorer", "windows explorer", "files app"),
}

_OPEN_VERBS_LEADING = (
    "open karo", "chalu karo", "start karo", "go to", "goto", "open", "launch",
    "start", "visit", "browse", "kholo", "khol do", "khol", "chalao", "chala do",
)
_OPEN_VERBS_TRAILING = (
    "khol do", "khol de", "open karo", "chalu karo", "start karo", "chala do",
    "open kardo", "kholna", "kholo", "khol", "chalao",
)
_POLITE_PREFIX = re.compile(
    r"^(?:please|pls|kindly|can you|could you|would you|will you|kya aap|aap|zara|thoda)\s+",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_WWW_RE = re.compile(r"\b(www\.[^\s<>\"']+)", re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"\b((?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|ai|in|co|gov|edu|me|tv|app|xyz|info)(?:/[^\s<>\"']*)?)\b",
    re.IGNORECASE,
)

PROFILE_QUESTION = (
    "BrowserOS neo keeps its own browser profiles. SAGE never reads saved "
    "passwords or cookies. Which profile should I use? Open neo and choose it "
    "in neo's profile picker, or reply with the profile name shown in neo's picker."
)

_FUZZY_CUTOFF = 0.84


@dataclass(frozen=True)
class RoutedCommand:
    """One deterministic outcome: run a tool step, or ask a question."""

    kind: str  # "run" | "ask"
    tool: Optional[str] = None
    arguments: Mapping[str, Any] = field(default_factory=dict)
    question: Optional[str] = None
    follow_up: Optional[str] = None
    reason: str = ""


def _collapse(text: str) -> str:
    """Trim and collapse whitespace while keeping the user's original case."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    return cleaned.strip(" .,!?;:\"'")


def _normalize(text: str) -> str:
    return _collapse(text).lower()


def _fuzzy_token(word: str, token: str) -> bool:
    if word == token:
        return True
    if len(word) < 4 or len(token) < 4:
        return False
    return difflib.SequenceMatcher(None, word, token).ratio() >= _FUZZY_CUTOFF


def _fuzzy_phrase(phrase: str, text: str) -> bool:
    pattern = r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])"
    if re.search(pattern, text):
        return True
    words = phrase.split()
    if len(words) != 1:
        return False
    tokens = re.findall(r"[a-z0-9]+", text)
    return any(_fuzzy_token(words[0], tok) for tok in tokens)


def _split_command(text: str) -> Tuple[Optional[str], str]:
    """Return (open-verb, subject) when the request is an open command."""
    body = text
    while True:
        stripped = _POLITE_PREFIX.sub("", body)
        if stripped == body:
            break
        body = stripped
    lowered = body.lower()
    for verb in _OPEN_VERBS_TRAILING:
        suffix = " " + verb
        if lowered.endswith(suffix):
            return verb, body[: -len(suffix)].strip()
    for verb in _OPEN_VERBS_LEADING:
        if lowered == verb:
            return verb, ""
        if lowered.startswith(verb + " "):
            return verb, body[len(verb) :].strip()
    return None, ""


def _strip_url_tail(url: str) -> str:
    """Drop sentence punctuation without touching case or balanced parentheses."""
    while url and url[-1] in ".,;:!?'\"":
        url = url[:-1]
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return url


def _find_url(text: str) -> Optional[str]:
    match = _URL_RE.search(text)
    if match:
        return _strip_url_tail(match.group(0))
    match = _WWW_RE.search(text)
    if match:
        return "https://" + _strip_url_tail(match.group(1))
    match = _DOMAIN_RE.search(text)
    if match:
        return "https://" + _strip_url_tail(match.group(1))
    return None


def _find_site(text: str) -> Optional[Tuple[str, str]]:
    """Return (site_key, url) for a named website in the request."""
    tokens = re.findall(r"[a-z0-9]+", text)
    for key, url in SITE_URLS.items():
        if any(_fuzzy_token(key, tok) for tok in tokens):
            return key, url
    return None


def _find_app(text: str) -> Optional[str]:
    for exe, aliases in APP_ALIASES.items():
        if any(_fuzzy_phrase(alias, text) for alias in aliases):
            return exe
    return None


def _asks_profile(text: str) -> bool:
    if re.search(r"\b(sign in|log in|login|profile picker|user profile)\b", text):
        return True
    tokens = re.findall(r"[a-z0-9]+", text)
    for key in ("profile", "profiles", "account", "accounts", "user", "users"):
        if any(_fuzzy_token(key, tok) for tok in tokens):
            return True
    return False


def _is_browser_word(text: str) -> bool:
    try:
        from src.skills.discovery import IntentRouter

        return IntentRouter().route(text).browser
    except Exception:
        return False


_OPEN_FILE_RE = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)?open\s+(?P<path>"
    r"(?:[A-Za-z]:[\\/]|\\\\|/|~[\\/])[^\n]+?"
    r"|(?:[\w.-]+[\\/])*[\w-]+(?:\s[\w-]+)*\.(?:txt|md|csv|pdf|docx|xlsx|json|log)"
    r")\s+(?:in|with)\s+(?P<app>notepad(?:\+\+)?)(?:\s+please)?$",
    re.I,
)


def _parse_open_file(text: str) -> Optional[RoutedCommand]:
    match = _OPEN_FILE_RE.match(_collapse(text))
    if match is None:
        return None
    path = match.group("path").strip().strip('"')
    app = match.group("app").lower()
    if app == "notepad++":
        return None
    return RoutedCommand(
        kind="run",
        tool="windows.open_local_file",
        arguments={"path": path, "app": "notepad"},
        reason="Open a local file in Notepad",
    )


def route_clear_command(goal_text: str) -> Optional[RoutedCommand]:
    """Route a clear open/choose-profile command; ``None`` sends it to the model."""
    original = _collapse(goal_text)
    if not original:
        return None

    from src.agent.document_request import parse_document_goal

    document = parse_document_goal(goal_text)
    if document is not None and document.ok:
        return RoutedCommand(
            kind="run",
            tool=document.tool,
            arguments=dict(document.arguments),
            reason=f"Create a {document.label} from the answered text",
        )

    open_file = _parse_open_file(original)
    if open_file is not None:
        return open_file

    text = original.lower()
    wants_profile = _asks_profile(text)
    browser_context = _is_browser_word(text)

    verb, subject = _split_command(original)
    subject_lower = (subject or text).lower()
    if verb is None:
        if wants_profile and browser_context:
            return RoutedCommand(
                kind="ask",
                question=PROFILE_QUESTION,
                reason="User asked which browser account/profile to use",
            )
        return None

    follow_up = PROFILE_QUESTION if wants_profile else None

    # A URL / website name is always a website, never an application.
    url = _find_url(original)
    if url is None:
        site = _find_site(subject_lower)
        if site is not None:
            url = site[1]
    if url is not None:
        return RoutedCommand(
            kind="run",
            tool="windows.open_local_file",
            arguments={"path": url, "app": "browser"},
            follow_up=follow_up,
            reason=f"Open {url} in BrowserOS neo",
        )

    # Installed app named in the subject ("open notepad", "notepad kholo").
    app = _find_app(subject_lower)
    if app is not None:
        return RoutedCommand(
            kind="run",
            tool="windows.launch_app",
            arguments={"app_name": app},
            reason=f"Open {app}",
        )

    if wants_profile and browser_context:
        return RoutedCommand(
            kind="ask",
            question=PROFILE_QUESTION,
            reason="User asked which browser account/profile to use",
        )

    # "open browser" / "chrome kholo" / "edge kholo": BrowserOS neo only.
    if browser_context:
        return RoutedCommand(
            kind="run",
            tool="windows.launch_app",
            arguments={"app_name": "browser"},
            follow_up=follow_up,
            reason="Open BrowserOS neo (the only browser SAGE opens)",
        )
    return None
